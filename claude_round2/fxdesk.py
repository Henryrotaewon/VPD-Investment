"""공통 환율을 기준시각의 고정 분봉으로만 받는 창구 (추가 회람 ③). 설정 clarify.fx_fixed_60s가 켜졌을 때만 쓴다.

기준시각 at에 쓸 수 있는 것은 그 직전에 끝난 업비트 KRW-USDT 1분봉 하나뿐이다. 뒤에 나온 봉이나 앞의 봉으로 바꾸지 않는다.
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
    def __init__(self, mk, empty_minute=False, pool=None, own=None):
        self.out = ((own or {}).get("fx_outage_failures", OUT_N), (own or {}).get("fx_outage_ms", OUT_MS)); self.mk, self.empty_minute, self.pool = mk, empty_minute, pool; self.done, self.tries, self.next, self.job = {}, {}, {}, None

    def get(self, at):
        """at의 고정 분봉을 이미 받았으면 그 값과 증빙, 아니면 None."""
        return self.done.get(at // MIN * MIN)

    def late(self, at):
        """받긴 했지만 유예 60초를 넘겨 받았는지."""
        return self.done[at // MIN * MIN]["received_ms"] > at + GRACE

    def busy(self, at):
        return bool(self.job) and self.job[0] == at // MIN * MIN

    def outage(self, close):
        t = [x for x in self.tries.get(close, []) if x["venue"] == "upbit"]; bad = []
        for x in reversed(t):
            if not x["outage"]:
                break
            bad.append(x)
        return bad[::-1] if bad and len(bad) >= self.out[0] and bad[0]["ms"] - bad[-1]["ms"] >= self.out[1] else None

    def poke(self, now, closes):
        """끝난 요청을 거두고, 필요한 분봉 가운데 하나를 새로 요청한다. 기다리지 않는다."""
        if self.job and self.job[2].done():
            (close, name, f), self.job = self.job, None; self.take(close, name, f.result())
        for c in dict.fromkeys(closes):
            if self.job:
                return
            if c in self.done or now < max(c + SETTLE, self.next.get(c, 0)):
                continue
            name = "bithumb" if now <= c + MIN + GRACE and self.outage(c) else "upbit"
            if self.pool:
                self.job = (c, name, self.pool.submit(self.ask, name, c, now))
            else:
                self.take(c, name, self.ask(name, c, now))
        for d in (self.done, self.tries, self.next):                     # 하루치만 들고 있는다
            for c in [c for c in d if c < now - 86_400_000 and c not in closes]:
                del d[c]

    def ask(self, name, close, now):
        try:
            return self.mk.krw_candles(name, close, now - close > 150_000)
        except Gap as e:
            return e

    def take(self, close, name, got):
        if isinstance(got, Gap):
            t = self.mk.now(); self.note(close, name, t, str(got), getattr(got, "outage", False)); self.next[close] = t + (5_000 if t < close + 2 * MIN else 60_000); return
        rows, recv = got
        try:
            by = {start_of(r): r for r in rows}; [float(r["trade_price"]) for r in rows]
        except (KeyError, TypeError, ValueError) as e:
            self.note(close, name, recv, f"읽을 수 없는 답 {type(e).__name__}", False); self.next[close] = recv + 5_000; return
        want = close - MIN; row = by.get(want); more = {}
        if not row and (any(s >= close for s in by) or (by and recv > close + 5 * MIN)):      # 뒤 봉은 있는데 그 봉이 없다: 그 1분 동안 체결이 없었다
            self.note(close, name, recv, "그 1분 동안 체결이 없어 봉이 만들어지지 않음", False); self.next[close] = recv + 10 * MIN
            before = [s for s in by if s < want]
            if not self.empty_minute or not before:
                return
            row = by[max(before)]; more = dict(empty_minute=True, later_candles_utc=[r["candle_date_time_utc"] for r in rows if start_of(r) >= close][-2:])
        if not row:
            self.note(close, name, recv, "그 분봉이 아직 없음", False); self.next[close] = recv + 3_000; return
        if name == "bithumb":
            more["upbit_outage"] = [dict(at_kst=x["at_kst"], error=x["error"]) for x in self.outage(close) or []]
        s = start_of(row)
        self.done[close] = dict(rate=float(row["trade_price"]), source=f"{name} KRW-USDT 1분봉 종가", fixed_close_kst=iso(close), candle_start_kst=iso(s), candle_close_kst=iso(s + MIN), received_kst=iso(recv), received_ms=recv, raw=row, **more)

    def note(self, close, name, t, error, outage):
        x = self.tries.setdefault(close, []); x.append(dict(venue=name, ms=t, at_kst=iso(t), error=error, outage=outage)); del x[:-12]

    def why(self, at):
        """못 받은 까닭: 마지막 시도 몇 개."""
        return [f"{x['at_kst']} {x['venue']}: {x['error']}" for x in self.tries.get(at // MIN * MIN, [])[-3:]] or ["요청하기 전에 유예가 지남"]
