"""공개 시세만 읽는다. OKX 무기한 선물(호가, 표시가격, 펀딩, 계약 규칙, 배율 한도)과 업비트 KRW-USDT. 키가 없고 주문을 내지 않는다.

원칙 2-2의 선물 예외: 바이낸스 USDT 무기한 선물 매매로 기록하고, 호가·계약 단위·표시가격·펀딩·배율 한도·유지증거금·청산 기준은 처음부터 끝까지 OKX의 같은 코인 선물에서 받는다.
바이낸스에는 접속하지 않는다. 어떤 코인이 바이낸스 선물에 있는지는 binance_table.json(2026-11-30 기준 공개 표)으로만 안다. 그 표의 배율은 진입 크기를 줄이는 자체 제한으로만 쓰고, 유지증거금과 청산에는 쓰지 않는다.
"""
import calendar, functools, json, subprocess, time, urllib.request
from pathlib import Path

from core import Reject, iso, ms, quote

OKX = "https://www.okx.com/api/v5/"
UPBIT, BITHUMB = "https://api.upbit.com/v1/", "https://api.bithumb.com/v1/"
UPBIT_WALLET = "https://ccx.upbit.com/api/v1/status/wallet"      # upbit.com 고객센터 '입출금 현황' 화면이 읽는 공개 자료
VENUE, SOURCE = "binance", "okx"
HERE = Path(__file__).parent
_T = json.loads(Path(__file__).with_name("binance_table.json").read_text(encoding="utf-8")); TABLE, TABLE_DATE = _T["symbols"], _T["as_of"]


def contract(sym):
    """OKX 종목 -> (바이낸스 계약 이름, 계약 하나가 나타내는 코인 수). 표에 없거나 어느 계약인지 분명하지 않으면 None."""
    c = sym.split("-")[0]
    hit = [(f"{pre}{c}USDT", m) for pre, m in (("", 1), ("1000", 1000), ("1M", 1_000_000), ("1000000", 1_000_000)) if f"{pre}{c}USDT" in TABLE]
    return hit[0] if len(hit) == 1 else None


def merge(okx, table, px):
    """진입할 때만 거는 자체 배율 제한: [상한 수량(코인), 두 표 가운데 낮은 배율, OKX 공식 유지증거금률, 근거]. 바이낸스 표의 유지증거금률은 쓰지 않는다. 어느 한쪽 표를 넘는 크기는 열지 않는다."""
    a, b = okx, [[u / px, lev] for u, lev, *_ in table]; at = lambda t, q: next((r for r in t if q <= r[0] * (1 + 1e-12)), None); out = []
    for hi in sorted({r[0] for r in a} | {r[0] for r in b}):
        x, y = at(a, hi), at(b, hi)
        if x and y:
            out.append([hi, min(x[1], y[1]), x[2], dict(okx_live=x[1], binance_table=y[1], binance_table_date=TABLE_DATE)])
    return out


def before(name, sec):
    """1분봉 조회의 to 값(그 시각 전에 시작한 봉까지). 업비트는 UTC에 Z를 붙이고, 빗썸은 Z를 받지 않고 한국 시각으로 읽는다."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(sec)) if name == "upbit" else time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(sec + 9 * 3600))


class Gap(Exception):
    """자료가 끊김. 이때는 거래하지 않는다."""


def parsed(f):
    """거래소의 답이 약속한 모양이 아니면 프로그램을 멈추지 않고 '자료가 끊김'으로 다룬다."""
    @functools.wraps(f)
    def g(*a, **k):
        try:
            return f(*a, **k)
        except (KeyError, IndexError, TypeError, ValueError) as e:
            raise Gap(f"{f.__name__}: 읽을 수 없는 답 {type(e).__name__} {e}")
    return g


class Live:
    def __init__(self):
        self.offset, self.synced, self._inst, self._inst_at = 0.0, 0.0, {}, 0.0

    def raw(self, url, tries=2, timeout=5):
        err = None
        for i in range(tries):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "paper-arena/2.0", "Accept": "application/json"}), timeout=timeout) as r:
                    return json.load(r)
            except Exception as e:
                err = f"{url.split('/')[2]}: {type(e).__name__} {getattr(e, 'code', '')}".strip(); time.sleep(.3 * (i + 1)); down = getattr(e, "code", 599) >= 500
        g = Gap(err); g.outage = down                                # 연결 실패나 5xx만 거래소 장애로 본다. 4xx는 요청 쪽 문제
        raise g

    def okx(self, path, **k):
        d = self.raw(OKX + path, **k)
        if d.get("code") != "0":
            raise Gap(f"OKX {path.split('?')[0]}: {d.get('code')} {d.get('msg')}")
        return d["data"]

    @parsed
    def now(self):
        """OKX 서버 시각에 맞춘 지금(ms). 호가 나이를 거래소 시각으로 재기 위해서다."""
        if time.time() - self.synced > 600:
            best = None
            try:
                for _ in range(3):
                    a = time.time(); t = int(self.okx("public/time")[0]["ts"]); b = time.time()
                    if best is None or b - a < best[0]:
                        best = (b - a, t - (a + b) / 2 * 1000)
            except Gap:
                if not self.synced:
                    raise
            if best:
                self.offset, self.synced = best[1], time.time()
        return int(time.time() * 1000 + self.offset)

    # ---- OKX 선물
    @parsed
    def instruments(self):
        """코인(instCategory 1) USDT 무기한 계약 규칙. 한 시간마다 새로 받는다."""
        if time.time() - self._inst_at > 3600:
            self._inst = {x["instId"]: dict(ct=float(x["ctVal"]) * float(x["ctMult"]), lot=float(x["lotSz"]), min=float(x["minSz"]), lever=float(x["lever"]))
                          for x in self.okx("public/instruments?instType=SWAP")
                          if x["settleCcy"] == "USDT" and x["ctType"] == "linear" and x["instCategory"] == "1" and x["state"] == "live" and x.get("ruleType", "normal") == "normal" and contract(x["instId"])}
            self._inst_at = time.time()
        return self._inst

    @parsed
    def book(self, sym, sz=400):
        d = self.okx(f"market/books?instId={sym}&sz={sz}"); recv = self.now(); ct = self.instruments()[sym]["ct"]; k = d[0]
        lv = lambda s: [(float(x[0]), float(x[1]) * ct) for x in k[s] if float(x[1]) > 0]
        name, mult = contract(sym)
        return quote(VENUE, name, lv("bids"), lv("asks"), int(k["ts"]), recv, k.get("seqId"), SOURCE, sym, mult)

    @parsed
    def tiers(self, sym, px=None):
        """지금 받은 OKX 공식 교차 구간표 [상한 수량(코인), 최대 배율, 유지증거금률]들과 확인한 시각. 유지증거금과 청산은 이 표만 쓴다 (2-2, 3-3)."""
        d = [x for x in self.okx(f"public/position-tiers?instType=SWAP&tdMode=cross&instFamily={sym[:-5]}") if x["instFamily"] == sym[:-5]]
        i = self.instruments()[sym]
        t = [[float(x["maxSz"]) * i["ct"], min(float(x["maxLever"]), i["lever"]), float(x["mmr"])] for x in sorted(d, key=lambda x: int(x["tier"]))]
        if not t:
            raise Gap(f"{sym} 배율 구간표 없음")
        return t, self.now()

    def own_limit(self, sym, tiers, px):
        """우리 봇이 스스로 거는 진입 한도: OKX 한도와 바이낸스 공개 표 가운데 낮은 배율. 바이낸스 표는 2026-11-30 것이라 지금 값인지 확인하지 못한다."""
        return merge(tiers, TABLE[contract(sym)[0]], px)

    @parsed
    def mark(self, sym):
        d = self.okx(f"public/mark-price?instType=SWAP&instId={sym}")[0]
        return float(d["markPx"]), int(d["ts"])

    @parsed
    def candles(self, sym, bar, since=None, limit=100, mark=False):
        """닫힌 봉만, 오래된 것부터. since(ms) 이후 전부 또는 최근 limit개."""
        path, out, after = ("market/history-mark-price-candles" if mark else "market/history-candles"), {}, ""
        while True:
            recent = path.replace("history-", "") if not after else path
            d = self.okx(f"{recent}?instId={sym}&bar={bar}&limit=100" + (f"&after={after}" if after else ""))
            for r in d:
                if r[-1] == "1":
                    out[int(r[0])] = tuple(float(x) for x in r[1:5]) + ((float(r[7]),) if not mark else ())
            if not d or (since is not None and int(d[-1][0]) <= since) or (since is None and len(out) >= limit):
                break
            after = d[-1][0]
        rows = [(t, *out[t]) for t in sorted(out) if since is None or t >= since]
        return rows if since is not None else rows[-limit:]

    @parsed
    def next_funding(self, sym):
        d = self.okx(f"public/funding-rate?instId={sym}")[0]
        return int(d["fundingTime"]), float(d["fundingRate"])

    @parsed
    def funding_history(self, sym, since):
        return {int(x["fundingTime"]): float(x["realizedRate"]) for x in self.okx(f"public/funding-rate-history?instId={sym}&limit=100") if int(x["fundingTime"]) >= since}

    @parsed
    def volumes(self):
        """코인 USDT 무기한의 24시간 거래대금(USDT), 큰 것부터."""
        ok = self.instruments()
        v = [(x["instId"], float(x["volCcy24h"]) * float(x["last"])) for x in self.okx("market/tickers?instType=SWAP") if x["instId"] in ok and x["last"]]
        return sorted(v, key=lambda x: -x[1])

    # ---- 전송 경로 (1-5)
    @parsed
    def upbit_wallet(self):
        """업비트 공식 누리집의 입출금 현황이 쓰는 공개 자료에서 USDT와 트론(TRX) 지갑의 상태. 키가 필요 없다. 네트워크별 상태는 나뉘어 있지 않아 둘을 함께 본다."""
        d = {x["currency"]: x for x in self.raw(UPBIT_WALLET)}; return {c: dict(wallet_state=d[c]["wallet_state"], block_state=d[c].get("block_state")) for c in ("USDT", "TRX")}

    def route_note(self):
        """사람이 그날 확인해 main에 올린 기록(route_check.json). 작업이 켜진 뒤에 올린 것도 읽도록 저장소의 main에서 새로 받고, 안 되면 옆에 있는 파일을 쓴다."""
        g = lambda *a: subprocess.run(["git", "-C", str(HERE), *a], capture_output=True, text=True, timeout=25)
        try:
            for _ in range(3):                                         # 옆에서 새 코드를 확인하는 fetch와 겹치면 잠깐 뒤에 다시
                if g("fetch", "-q", "--depth", "1", "origin", "+main:refs/remotes/origin/main").returncode == 0:
                    break
                time.sleep(1)
            x = g("show", "refs/remotes/origin/main:claude_round2/route_check.json")
            if x.returncode == 0:
                return json.loads(x.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        try:
            return json.loads((HERE / "route_check.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def route_open(self, src, dst, asset, network, amount=0.0):
        """이 경로로 지금 보내도 되는지. 업비트 출금은 스스로 읽고, 바이낸스 입금은 접속할 수 없으므로 그날의 확인 기록이 있어야 한다. dict(ok, why, evidence)."""
        now = self.now(); why = []; ev = dict(checked_kst=iso(now), route=f"{src} -> {dst} {asset} {network}")
        try:
            w = ev["upbit"] = self.upbit_wallet()
            why += [f"업비트 {c} 출금이 막힘 ({x['wallet_state']})" for c, x in w.items() if x["wallet_state"] not in ("working", "withdraw_only")]
        except Gap as e:
            w = None; ev["upbit"] = f"읽지 못함: {e}"
        n = ev["note"] = next((x for x in reversed(self.route_note().get("checks", [])) if (x["from"], x["to"], x["asset"], x["network"]) == (src, dst, asset, network)), None)
        if not n:
            why.append("입출금 확인 기록이 없음")
        else:
            if not ms(n["checked_kst"]) <= now <= ms(n["valid_until_kst"]):
                why.append(f"입출금 확인 기록의 기한이 아님 ({n['checked_kst']} ~ {n['valid_until_kst']})")
            if n["deposit_open"] is not True:
                why.append("받는 쪽 입금이 열려 있다는 확인이 없음")
            if w is None and n["withdraw_open"] is not True:
                why.append("업비트 출금 상태를 읽지 못했고 확인 기록도 없음")
            if amount and amount < max(n["min_withdraw"], n["min_deposit"]):
                why.append(f"최소 수량 미달: {amount} < {max(n['min_withdraw'], n['min_deposit'])}")
        return dict(ok=not why, why=why, evidence=ev)

    # ---- 업비트 KRW-USDT
    @parsed
    def usdt_book(self):
        d = self.raw(UPBIT + "orderbook?markets=KRW-USDT")[0]; u = d["orderbook_units"]
        return quote("upbit", "USDT", [(float(x["bid_price"]), float(x["bid_size"])) for x in u], [(float(x["ask_price"]), float(x["ask_size"])) for x in u],
                     int(d["timestamp"]), self.now(), None)

    def krw_candles(self, name, close, late):
        """KRW-USDT 1분봉 원본과 받은 시각(ms). late면 close(끝난 시각) 앞뒤의 지난 봉을 받는다(뒤로 5개까지). 어느 봉을 쓸지는 fxdesk가 정한다."""
        q = "&count=12&to=" + before(name, close // 1000 + 360) if late else "&count=5"
        d = self.raw(f"{UPBIT if name == 'upbit' else BITHUMB}candles/minutes/1?market=KRW-USDT{q}", tries=1, timeout=5)
        return d, int(time.time() * 1000 + self.offset)

    def fx(self, at):
        """공통 환율: at(ms) 직전에 끝난 업비트 KRW-USDT 1분봉 종가, 업비트가 끊기면 빗썸 (3-4). 거래가 없던 분은 봉이 없으므로 그 앞의 마지막 봉을 쓴다."""
        late = time.time() * 1000 + self.offset - at > 90_000; m = at // 60_000 * 60; err = []
        for name, base in (("upbit", UPBIT), ("bithumb", BITHUMB)):
            to = "&to=" + before(name, m) if late else ""
            try:
                rows = [(calendar.timegm(time.strptime(x["candle_date_time_utc"][:19], "%Y-%m-%dT%H:%M:%S")) * 1000 + 60_000, float(x["trade_price"]))
                        for x in self.raw(f"{base}candles/minutes/1?market=KRW-USDT&count=5{to}")]
                rows = [x for x in rows if x[0] <= at]
                if rows:
                    t, p = max(rows); return dict(rate=p, source=f"{name} KRW-USDT 1분봉 종가", candle_close_kst=iso(t))
                err.append(f"{name}: 닫힌 봉 없음")
            except (Gap, KeyError, TypeError, ValueError) as e:
                err.append(str(e))
        raise Gap("환율 " + ", ".join(err))
