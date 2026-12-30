"""네 국내 거래소 호가 기록(books4.py)을 정리한다: 비용을 뺀 격차가 얼마나 자주, 오래, 얼마어치 생기는가. python3 four_an.py DATA"""
import glob, gzip, json, sys
from collections import Counter, defaultdict
import numpy as np
D = sys.argv[1]; CO = dict(u=.001, b=.0009, c=.0005, x=.0005); NM = dict(u="업비트", b="빗썸", c="코인원", x="디지털엑스"); UPCLOSED = {"AHT", "CTC", "0G", "CVC", "CC", "WAVES"}      # 공개 자료로 확인한 업비트 막힘(12/28)
def lines(p):
    for f in sorted(glob.glob(f"{D}/**/{p}_*.jsonl.gz", recursive=True)):
        try:
            for l in gzip.open(f, "rt"): yield json.loads(l)
        except (EOFError, ValueError): pass
W = list(lines("wal")); w = W[-1]["w"]; MK = W[-1]["markets"]; TOP = list(lines("top")); T = [x["t"] for x in TOP]; H = len(TOP) * 30 / 3600
print(f"기록 {H:.2f}시간 ({len(TOP)}개), 두 곳 이상 있는 코인 {sum(n > 1 for n in Counter(c for v in MK.values() for c in v).values())}")
px = {m: np.median([x["q"][m][v][0] for x in TOP[-3:] if m in x["q"] for v in x["q"][m]] or [np.nan]) for m in {m for x in TOP[-3:] for m in x["q"]}}
OPEN, FEE = {}, {}                                                    # (거래소, 코인) -> (입금, 출금), (비율, 개수)
if isinstance(w.get("b"), dict):
    for k, v in w["b"]["data"].items(): OPEN["b", k] = (v["deposit_status"] == 1, v["withdrawal_status"] == 1)
if isinstance(w.get("bf"), list):
    for z in w["bf"]:
        if z["networks"]: FEE["b", z["currency"]] = min(((float(n["withdraw_rate"] or 0), float(n["withdraw_fee_quantity"] or 0)) for n in z["networks"]), key=lambda y: y[0] * 5e6 + y[1] * np.nan_to_num(px.get(z["currency"], 0)))
for z in (w.get("c") or {}).get("currencies", []): OPEN["c", z["symbol"].upper()] = (z["deposit_status"] == "normal", z["withdraw_status"] == "normal"); FEE["c", z["symbol"].upper()] = (0., float(z["withdrawal_fee"] or 0))
for z in (w.get("x") or {}).get("data", []):
    k = z["name"].upper(); n = [y for y in z.get("networkList", []) if y["withdrawalStatus"] == "launched"]; OPEN["x", k] = (any(y["depositStatus"] == "launched" for y in z.get("networkList", [])), bool(n)); FEE["x", k] = (0., min([float(y["withdrawalTxFee"] or 0) for y in n] or [0.]))
def fee(v, m):
    if (v, m) in FEE: return FEE[v, m]
    q = [FEE[z, m][1] for z in "cx" if (z, m) in FEE]; return (0., min(q)) if q else (0., 2000 / px.get(m, np.inf))
def can(m, a, z): return (OPEN.get((a, m), (True, m not in UPCLOSED) if a == "u" else (False, False))[1]) and (OPEN.get((z, m), (m not in UPCLOSED, True) if z == "u" else (False, False))[0])
if __name__ == "__main__":
    for v in "bcx": k = [m for m in MK[v]]; print(NM[v], "입출금 모두 열린 코인", sum(all(OPEN.get((v, m), (0, 0))) for m in k), "/", len(k), "| 출금 수수료(원) 10/50/90%", np.nanquantile([FEE[v, m][1] * px.get(m, np.nan) for m in k if (v, m) in FEE], [.1, .5, .9]).round() if any((v, m) in FEE for m in k) else "모름", "비율로 받는 코인", sum(FEE.get((v, m), (0, 0))[0] > 0 for m in k))
    print("\n[호가의 벌어짐: 최우선 호가 기준 중간값 %]")
    for v in "ubcx":
        s = defaultdict(list)
        for x in TOP:
            for m, q in x["q"].items():
                if v in q: s[m].append(q[v][1] / q[v][0] - 1)
        a = np.array([np.median(y) for y in s.values()]) * 100; print(" ", NM[v], np.quantile(a, [.1, .25, .5, .75, .9]).round(2), {m: round(np.median(s[m]) * 100, 3) for m in ("BTC", "ETH", "XRP", "SOL", "USDT", "DOGE") if m in s})
    E = sorted(lines("ev"), key=lambda e: e["t"]); print("\n격차 기록", len(E)); S = defaultdict(lambda: dict(n=0, ep=0, dur=0., last=-1e18, st=0, best=0., prof=0., amt=0., strict=0, sp=0., net=[])); used = {}
    for e in E:
        m, a, z = e["m"], e["d"][0], e["d"][1]
        if e["net"] > .3: continue
        s = S[m, a, z]; t = e["t"]; ok = t - e["ta"] <= 5000 and t - e["tb"] <= 5000; s["n"] += 1; s["strict"] += ok; s["net"].append(e["net"])
        if t - s["last"] > 15_000: s["ep"] += 1; s["st"] = t
        else: s["dur"] += t - s["last"]
        s["last"] = t; r, q0 = fee(a, m); u = used.setdefault((m, a, z), {}); B = [list(y) for y in e["b"]]; ub = used.setdefault((m, a, z, 1), {})
        B = [y for y in B if ub.get(y[0]) != y[1]]; use = []
        for p, sz in e["a"]:                                          # 같은 가격과 잔량은 한 번만 쓴다(갱신 전 재사용 금지). 보이는 잔량의 10%
            if u.get(p) == sz: continue
            c, x = p * (1 + CO[a]), .1 * sz
            while x > 0 and B and B[0][0] * (1 - CO[z]) * (1 - r) > c:
                y = min(x, .1 * B[0][1]); g = y * (B[0][0] * (1 - CO[z]) * (1 - r) - c); s["prof"] += g; s["sp"] += g * ok; s["amt"] += y * p; x -= y; u[p] = sz; ub[B[0][0]] = B[0][1] if B[0][0] not in ub or True else 0; B[0][1] -= y * 10
                if B[0][1] <= 1e-12: B.pop(0)
        s["best"] = max(s["best"], (1 + e["net"]) * (1 - r) - 1)
    print("\n[방향별] 이익 상한 = 보이는 잔량 10%씩 모두 잡고, 비율 출금 수수료를 뺀 원화/시간. 엄격 = 양쪽 호가가 발행된 지 5초 안")
    for a in "ubcx":
        for z in "ubcx":
            k = [(q, s) for q, s in S.items() if q[1] == a and q[2] == z]
            if not k: continue
            f = lambda o: (len([1 for q, s in k if can(q[0], a, z) == o]), sum(s["ep"] for q, s in k if can(q[0], a, z) == o), sum(s["prof"] for q, s in k if can(q[0], a, z) == o) / H, sum(s["sp"] for q, s in k if can(q[0], a, z) == o) / H, sum(s["amt"] for q, s in k if can(q[0], a, z) == o) / H)
            print(f"  {NM[a]:5}에서 사서 {NM[z]:5}에 팖 | 옮길 수 있음: 코인 %d개, 생긴 횟수 %d, 이익 상한 %s원/시간 (엄격 %s), 거래 %s원 | 막힘: 코인 %d개, 횟수 %d, 이익 상한 %s원 (엄격 %s), 거래 %s원" % tuple(f"{y:,.0f}" if i % 5 > 1 else y for o in (True, False) for i, y in enumerate(f(o))))
    for o in (True, False):
        print(f"\n[{'옮길 수 있는' if o else '입출금이 막힌'} 코인 위쪽 25]")
        for (m, a, z), s in sorted(((q, s) for q, s in S.items() if can(*q) == o), key=lambda y: -y[1]["prof"])[:25]:
            r, q0 = fee(a, m); print(f"  {m:8} {NM[a]}→{NM[z]} 횟수 {s['ep']}, 이어진 시간 {s['dur'] / 6e4:.0f}분, 폭 중간 {np.median(s['net']):.2%} 최대 {max(s['net']):.2%}, 이익 상한 {s['prof'] / H:,.0f}원/시간 (엄격 {s['sp'] / H:,.0f}), 거래 {s['amt'] / H:,.0f}원, 출금 {r:.1%}+{q0 * px.get(m, 0):,.0f}원")
    dur = [s["dur"] / max(1, s["ep"]) / 1000 for q, s in S.items() if can(*q)]; print("\n한 번에 이어진 시간(초) 25/50/75/90%", np.quantile(dur, [.25, .5, .75, .9]).round() if dur else "")
