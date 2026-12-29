"""빗썸의 공개 출금 수수료와 입출금 현황, 그리고 지금 업비트와 빗썸의 가격 차이."""
import json, urllib.request
import numpy as np
def get(u): return json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0"}), timeout=15))
F = {x["currency"]: x["networks"] for x in get("https://api.bithumb.com/v2/fee/inout/ALL")}; W = {k: (v["deposit_status"], v["withdrawal_status"]) for k, v in get("https://api.bithumb.com/public/assetsstatus/ALL")["data"].items()}
A = {h: {x["market"][4:] for x in get(f"https://api.{h}.com/v1/market/all") if x["market"].startswith("KRW-")} for h in ("upbit", "bithumb")}; M = sorted(A["upbit"] & A["bithumb"]); Q = {}
for h in A:
    for i in range(0, len(M), 60):
        for x in get(f"https://api.{h}.com/v1/orderbook?markets=" + ",".join("KRW-" + m for m in M[i:i + 60])): u = x["orderbook_units"][0]; Q[h, x["market"][4:]] = (u["bid_price"], u["ask_price"])
V = {x["market"][4:]: x["acc_trade_price_24h"] for x in get("https://api.upbit.com/v1/ticker?markets=" + ",".join("KRW-" + m for m in M))}
print("코인 수", len(M), "수수료 항목", len(F), "예:", json.dumps(F.get("UNI")), json.dumps(F.get("MMT")), json.dumps(F.get("CC")), json.dumps(F.get("XRP")))
rows = []
for m in M:
    if ("upbit", m) not in Q or ("bithumb", m) not in Q: continue
    (a, b), (c, d) = Q["upbit", m], Q["bithumb", m]; fee = [float(n["withdraw_fee_quantity"]) * c for n in F.get(m, []) if n["withdraw_fee_quantity"]]; rows.append((m, ((c + d) / (a + b) - 1) * 100, min(fee) if fee else np.nan, V.get(m, 0) / 1e8, W.get(m)))
g = np.array([r[1] for r in rows]); f = np.array([r[2] for r in rows]); print("격차 % 10/25/50/75/90:", np.quantile(g, [.1, .25, .5, .75, .9]).round(2), "| 수수료를 아는 코인", np.isfinite(f).sum(), "원화 수수료 10/50/90:", np.nanquantile(f, [.1, .5, .9]).round())
print("코인 격차% 빗썸 출금수수료(원) 500만원 기준% 업비트 거래대금(억) (입금,출금)")
for r in sorted(rows, key=lambda r: -r[3])[:60]: print(f"{r[0]} {r[1]:+.2f} {r[2]:.0f} {r[2] / 5e4:.2f} {r[3]:.0f} {r[4]}")
