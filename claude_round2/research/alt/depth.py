"""업비트 원화마켓에서 500만원어치를 보이는 잔량의 10%로 한 번에 살 때와 팔 때, 중간값보다 얼마나 불리한지. 거래대금에 따라 정리한다."""
import json, sys, time, urllib.request
import numpy as np
def get(u): return json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0"}), timeout=10))
U = "https://api.upbit.com/v1/"; M = sorted(x["market"] for x in get(U + "market/all") if x["market"].startswith("KRW-") and x["market"] not in ("KRW-USDT", "KRW-USDC")); vol = {}
for i in range(0, len(M), 80): vol.update({x["market"]: x["acc_trade_price_24h"] for x in get(U + "ticker?markets=" + ",".join(M[i:i + 80]))})
def walk(lv, p, s, mid, sg):
    left, cash, got = 5e6, 0., 0.
    for x in lv:
        n = min(left, x[p] * x[s] * .1); cash += n; got += n / x[p]; left -= n
        if left <= 0: break
    return (sg * (cash / got / mid - 1), left / 5e6) if got else (np.nan, 1.)
R = {m: [] for m in M}
for k in range(12):
    for i in range(0, len(M), 60):
        for x in get(U + "orderbook?markets=" + ",".join(M[i:i + 60])):
            u = x["orderbook_units"]; mid = (u[0]["ask_price"] + u[0]["bid_price"]) / 2; a, la = walk(u, "ask_price", "ask_size", mid, 1); b, lb = walk(u, "bid_price", "bid_size", mid, -1); R[x["market"]].append(((u[0]["ask_price"] / u[0]["bid_price"] - 1) / 2, a, b, la, lb))
        time.sleep(.15)
    time.sleep(15)
rows = [(vol[m], *np.nanmean(r, 0)) for m, r in R.items() if r]; rows.sort(reverse=True); X = np.array(rows)
print("코인", len(X)); print("거래대금(억원) | 코인 수 | 반호가 % | 살 때 % | 팔 때 % | 한 번에 못 채운 비율")
for lo, hi in ((3000, 1e9), (1000, 3000), (300, 1000), (100, 300), (50, 100), (20, 50), (0, 20)):
    q = X[(X[:, 0] >= lo * 1e8) & (X[:, 0] < hi * 1e8)]
    if len(q): print(f"{lo}~ | {len(q)} |", " | ".join(f"{a * 100:.3f}" for a in np.median(q[:, 1:], 0)))
g = X[X[:, 0] > 2e9]; A = np.c_[np.ones(len(g)), np.log(g[:, 0] / 1e10)]; y = np.log((g[:, 2] + g[:, 3]) / 2); c = np.linalg.lstsq(A, y, rcond=None)[0]; print("맞춤: 밀림 = %.5f * (거래대금/100억)^%.3f, 남은 흩어짐 %.2f" % (np.exp(c[0]), c[1], (y - A @ c).std())); print("상위 25개", [(m[4:], round(vol[m] / 1e8), *(np.nanmean(R[m], 0)[:3] * 100).round(3)) for m in sorted(M, key=lambda m: -vol[m])[:25]])
