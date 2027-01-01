"""국내 세 곳의 지금 호가로, 원화 500만원을 시장가로 샀다가 바로 팔 때의 호가 차이와 밀림(수수료 제외)을 잰다. 약 10초마다 SEC초 동안."""
import json, os, sys, time, urllib.request
import numpy as np
COINS = "BTC ETH XRP SOL DOGE WLD ADA XLM SUI ENA TRX LINK ONDO NEAR USDT".split(); R = {}
def get(u):
    with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0", "Accept": "application/json"}), timeout=8) as r: return json.load(r)
def book(v, c):
    if v == "b": d = get(f"https://api.bithumb.com/v1/orderbook?markets=KRW-{c}")[0]["orderbook_units"]; return [(float(x["ask_price"]), float(x["ask_size"])) for x in d], [(float(x["bid_price"]), float(x["bid_size"])) for x in d]
    d = get(f"https://api.coinone.co.kr/public/v2/orderbook/KRW/{c}?size=15") if v == "c" else get(f"https://api.digitalx.miraeasset.com/v2/orderbook?symbol={c.lower()}_krw")["data"]
    f = lambda y, s: sorted(((float(x["price"]), float(x["qty"])) for x in y), key=lambda z: s * z[0]); return f(d["asks"], 1), f(d["bids"], -1)
def trip(a, b, krw, lim):
    left, q = krw, 0.
    for p, z in a:
        z = z * lim; k = min(left, p * z); q += k / p; left -= k
        if left <= 0: break
    if left > 0: return None
    got, r = 0., q
    for p, z in b:
        k = min(r, z * lim); got += k * p; r -= k
        if r <= 1e-12: break
    return None if r > 1e-9 else 1 - got / krw
end = time.time() + float(os.environ.get("SEC", "1500"))
while time.time() < end:
    t = time.time()
    for v in "bcx":
        for c in COINS:
            try: a, b = book(v, c); R.setdefault((v, c), []).append((1 - b[0][0] / a[0][0], trip(a, b, 5e6, 1.), trip(a, b, 5e6, .1)))
            except Exception as e: R.setdefault((v, c), []).append(None)
    time.sleep(max(0, 10 - time.time() + t))
o = {}
for (v, c), x in R.items():
    y = [z for z in x if z]; med = lambda i: float(np.median([z[i] if z[i] is not None else np.inf for z in y])) if y else float("inf"); o[f"{v}|{c}"] = [med(0), med(1), med(2)]
    print(dict(b="빗썸", c="코인원", x="디지털엑스")[v], c, f"{len(y)}/{len(x)}번 최우선 호가 차이 {med(0) * 1e4:.1f}bp, 500만원 왕복 {med(1) * 1e4:.1f}bp, 보이는 잔량의 10%만 쓰면 {med(2) * 1e4:.1f}bp", flush=True)
json.dump(o, open("spread3.json", "w"))
