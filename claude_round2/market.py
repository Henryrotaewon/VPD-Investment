"""공개 시세만 읽는다. OKX 무기한 선물(호가, 표시가격, 펀딩, 계약 규칙, 배율 한도)과 업비트 KRW-USDT. 키가 없고 주문을 내지 않는다."""
import json, time, urllib.request

from core import Reject, quote

OKX = "https://www.okx.com/api/v5/"
UPBIT = "https://api.upbit.com/v1/"


class Gap(Exception):
    """자료가 끊김. 이때는 거래하지 않는다."""


class Live:
    def __init__(self):
        self.offset, self.synced, self._inst, self._inst_at = 0.0, 0.0, {}, 0.0

    def raw(self, url, tries=2, timeout=8):
        err = None
        for i in range(tries):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "paper-arena/2.0", "Accept": "application/json"}), timeout=timeout) as r:
                    return json.load(r)
            except Exception as e:
                err = f"{url.split('/')[2]}: {type(e).__name__} {getattr(e, 'code', '')}".strip(); time.sleep(.3 * (i + 1))
        raise Gap(err)

    def okx(self, path, **k):
        d = self.raw(OKX + path, **k)
        if d.get("code") != "0":
            raise Gap(f"OKX {path.split('?')[0]}: {d.get('code')} {d.get('msg')}")
        return d["data"]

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
    def instruments(self):
        """코인(instCategory 1) USDT 무기한 계약 규칙. 한 시간마다 새로 받는다."""
        if time.time() - self._inst_at > 3600:
            self._inst = {x["instId"]: dict(ct=float(x["ctVal"]) * float(x["ctMult"]), lot=float(x["lotSz"]), min=float(x["minSz"]), lever=float(x["lever"]))
                          for x in self.okx("public/instruments?instType=SWAP")
                          if x["settleCcy"] == "USDT" and x["ctType"] == "linear" and x["instCategory"] == "1" and x["state"] == "live" and x.get("ruleType", "normal") == "normal"}
            self._inst_at = time.time()
        return self._inst

    def book(self, sym, sz=400):
        d = self.okx(f"market/books?instId={sym}&sz={sz}"); recv = self.now(); ct = self.instruments()[sym]["ct"]; k = d[0]
        lv = lambda s: [(float(x[0]), float(x[1]) * ct) for x in k[s] if float(x[1]) > 0]
        return quote("okx", sym, lv("bids"), lv("asks"), int(k["ts"]), recv, k.get("seqId"))

    def tiers(self, sym):
        """이 계약의 배율 구간표: [(상한 수량(코인), 최대 배율, 유지증거금률)], 받은 시각. 계약별 최대 배율도 넘지 않는다."""
        d = [x for x in self.okx(f"public/position-tiers?instType=SWAP&tdMode=cross&instFamily={sym[:-5]}") if x["instFamily"] == sym[:-5]]
        i = self.instruments()[sym]
        t = [[float(x["maxSz"]) * i["ct"], min(float(x["maxLever"]), i["lever"]), float(x["mmr"])] for x in sorted(d, key=lambda x: int(x["tier"]))]
        if not t:
            raise Gap(f"{sym} 배율 구간표 없음")
        return t, self.now()

    def mark(self, sym):
        d = self.okx(f"public/mark-price?instType=SWAP&instId={sym}")[0]
        return float(d["markPx"]), int(d["ts"])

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

    def next_funding(self, sym):
        d = self.okx(f"public/funding-rate?instId={sym}")[0]
        return int(d["fundingTime"]), float(d["fundingRate"])

    def funding_history(self, sym, since):
        return {int(x["fundingTime"]): float(x["realizedRate"]) for x in self.okx(f"public/funding-rate-history?instId={sym}&limit=100") if int(x["fundingTime"]) >= since}

    def volumes(self):
        """코인 USDT 무기한의 24시간 거래대금(USDT), 큰 것부터."""
        ok = self.instruments()
        v = [(x["instId"], float(x["volCcy24h"]) * float(x["last"])) for x in self.okx("market/tickers?instType=SWAP") if x["instId"] in ok and x["last"]]
        return sorted(v, key=lambda x: -x[1])

    # ---- 업비트 KRW-USDT
    def usdt_book(self):
        d = self.raw(UPBIT + "orderbook?markets=KRW-USDT")[0]; u = d["orderbook_units"]
        return quote("upbit", "USDT", [(float(x["bid_price"]), float(x["bid_size"])) for x in u], [(float(x["ask_price"]), float(x["ask_size"])) for x in u],
                     int(d["timestamp"]), self.now(), None)

    def fx(self):
        q = self.usdt_book()
        return (q["bids"][0][0] + q["asks"][0][0]) / 2, q["ts"]
