"""공통 환율을 기준시각의 고정 분봉으로 받는 창구 (추가 회람 ③, 매매원칙 3-4). 설정 clarify.fx_fixed_60s가 켜졌을 때만 쓴다.

원래 분봉은 기준시각 직전에 끝난 업비트 KRW-USDT 1분봉이다. 체결의 환산에는 그것 하나만, 기준시각 뒤 60초까지만 쓴다(get, late).
평가에는 5분 예외가 있다(pick): 원래 분봉을 60초 안에 받지 못하면 이어지는 1분봉 5개 가운데 시간이 가장 빠른 것으로 바로 확정한다.
받는 일은 옆에서 따로 돌아(pool), 기다리는 동안 손절과 청산 점검을 멈추게 하지 않는다. 빗썸은 업비트가 끊겼다는 기록이 남았을 때만 쓴다.
"""
import calendar, time

from core import iso
from market import Gap

MIN = 60_000
GRACE = 60_000          # 기준시각 뒤 이만큼까지 받은 것만 제때 받은 것
SETTLE = 2_000          # 봉이 끝난 직후에는 마지막 체결이 덜 들어온 값일 수 있어 2초 뒤부터 받은 것만 쓴다
OUT_N, OUT_MS = 3, 10_000       # 업비트 장애로 보는 기준의 기본값: 연결 실패나 5xx가 10초 넘게 이어 3번. 우리 봇의 자체 제한이고 공통 계산은 증빙된 서버 오류 1번(1, 0)


def start_of(row):
    return calendar.timegm(time.strptime(row["candle_date_time_utc"][:19], "%Y-%m-%dT%H:%M:%S")) * 1000


class Desk:
    def __init__(self, mk, pool=None, own=None, later=0):
        """later: 평가에서 원래 분봉 대신 쓸 수 있는, 이어지는 1분봉의 수."""
        self.out = ((own or {}).get("fx_outage_failures", OUT_N), (own or {}).get("fx_outage_ms", OUT_MS)); self.mk, self.pool, self.later = mk, pool, later; self.done, self.alts, self.tries, self.next, self.want, self.job = {}, {}, {}, {}, [], None

    def get(self, at):
        """at의 원래 분봉을 이미 받았으면 그 값과 증빙, 아니면 None."""
        return self.done.get(at // MIN * MIN)

    def late(self, at):
        """받긴 했지만 유예 60초를 넘겨 받았는지."""
        return self.done[at // MIN * MIN]["received_ms"] > at + GRACE

    def busy(self, at):
        return bool(self.job) and self.job[0] == at // MIN * MIN

    def limit(self, at):
        """평가에 쓸 분봉을 받을 수 있는 마지막 시각: 다섯 번째 분봉이 끝난 뒤 60초."""
        return at // MIN * MIN + self.later * MIN + GRACE if self.later else at + GRACE

    def pick(self, at, now):
        """기준시각 at의 평가를 지금 확정할 수 있으면 그 분봉, 아니면 None. 원래 분봉이 먼저이고, 60초가 지난 뒤에만 이어지는 분봉 가운데 가장 빠른 것."""
        c = at // MIN * MIN; f = self.done.get(c); end = self.limit(at)
        if f and f["received_ms"] <= end:
            return f
        if now <= at + GRACE or self.waiting(at, at + GRACE, now):
            return None
        ok = [k for k, x in self.alts.get(c, {}).items() if x["received_ms"] <= end]
        return self.alts[c][min(ok)] if ok else None

    def waiting(self, at, end, now):
        """기한 안에 보낸 물음의 답을 아직 못 거뒀을 수 있다."""
        return self.busy(at) and now < end + 10_000

    def outage(self, close):
        t = [x for x in self.tries.get(close, []) if x["venue"] == "upbit"]; bad = []
        for x in reversed(t):
            if not x["outage"]:
                break
            bad.append(x)
        return bad[::-1] if bad and len(bad) >= self.out[0] and bad[0]["ms"] - bad[-1]["ms"] >= self.out[1] else None

    def poke(self, now, closes):
        """끝난 요청을 거두고, 필요한 분봉 가운데 하나를 새로 요청한다. 기다리지 않는다."""
        self.want = list(dict.fromkeys(closes))
        if self.job and self.job[2].done():
            (close, name, f), self.job = self.job, None; self.take(close, name, f.result())
        for c in self.want:
            if self.job:
                return
            if c in self.done or now < max(c + SETTLE, self.next.get(c, 0)):
                continue
            t = self.tries.get(c); name = "bithumb" if now <= max(c + MIN + GRACE, self.limit(c)) and self.outage(c) and t[-1]["venue"] == "upbit" else "upbit"      # 빗썸도 안 되면 업비트에 다시 묻는다
            if self.pool:
                self.job = (c, name, self.pool.submit(self.ask, name, c, now))
            else:
                self.take(c, name, self.ask(name, c, now))
        for d in (self.done, self.alts, self.tries, self.next):          # 하루치만 들고 있는다
            for c in [c for c in d if c < now - 86_400_000 and c not in closes]:
                del d[c]

    def ask(self, name, close, now):
        try:
            return self.mk.krw_candles(name, close, now - close > 150_000)
        except Gap as e:
            return e

    def take(self, close, name, got):
        if isinstance(got, Gap):
            t = self.mk.now(); self.note(close, name, t, str(got), getattr(got, "outage", False)); self.next[close] = t + (5_000 if t < max(close + 2 * MIN, self.limit(close)) else 60_000); return
        rows, recv = got
        try:
            by = {start_of(r): r for r in rows}; [float(r["trade_price"]) for r in rows]
        except (KeyError, TypeError, ValueError) as e:
            self.note(close, name, recv, f"읽을 수 없는 답 {type(e).__name__}", False); self.next[close] = recv + 5_000; return
        for c in dict.fromkeys([close, *self.want]):                     # 다른 분봉을 물은 답에 들어 있어도 받은 것이다
            if c not in self.done and (name == "upbit" or c == close):
                self.fill(c, name, by, recv)
        if close not in self.done:
            gone = any(s >= close for s in by) or (by and recv > close + 5 * MIN)      # 뒤 봉은 있는데 그 봉이 없다: 그 1분 동안 체결이 없었다
            self.note(close, name, recv, "그 1분 동안 체결이 없어 봉이 만들어지지 않음" if gone else "그 분봉이 아직 없음", False)
            self.next[close] = recv + (3_000 if recv < max(close + 2 * MIN, self.limit(close)) else 10 * MIN if gone else 60_000)

    def fill(self, c, name, by, recv):
        """답에 든 봉 가운데 끝난 지 2초가 넘은 것만 쓴다. 이어지는 분봉에는 그 답에 어느 봉이 있었는지도 남겨, 더 빠른 것이 없었음을 보인다."""
        if not by:
            return
        seen = [s for s in range(c - MIN, c + self.later * MIN, MIN) if s in by and recv >= s + MIN + SETTLE]
        if min(by) > c - MIN:                                            # 답이 원래 분봉이 있을 자리까지 거슬러 가지 않으면, 없다는 증거가 못 된다
            return
        for s in seen:
            k = (s + MIN - c) // MIN; more = {} if name == "upbit" else dict(upbit_outage=[dict(at_kst=x["at_kst"], error=x["error"]) for x in self.outage(c) or []])
            if k:
                more.update(later=k, candles_seen_utc=[by[x]["candle_date_time_utc"] for x in seen])
            f = dict(rate=float(by[s]["trade_price"]), source=f"{name} KRW-USDT 1분봉 종가", used=f"이어지는 {k}번째 분봉" if k else "원래 분봉", fixed_close_kst=iso(c), candle_start_kst=iso(s), candle_close_kst=iso(s + MIN), received_kst=iso(recv), received_ms=recv, raw=by[s], **more)
            if not k:
                self.done[c] = f; return
            self.alts.setdefault(c, {}).setdefault(k, f)

    def note(self, close, name, t, error, outage):
        x = self.tries.setdefault(close, []); x.append(dict(venue=name, ms=t, at_kst=iso(t), error=error, outage=outage)); del x[:-12]

    def why(self, at):
        """못 받은 까닭: 마지막 시도 몇 개."""
        return [f"{x['at_kst']} {x['venue']}: {x['error']}" for x in self.tries.get(at // MIN * MIN, [])[-3:]] or ["요청하기 전에 기한이 지남"]
