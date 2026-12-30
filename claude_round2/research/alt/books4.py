"""업비트, 빗썸, 코인원, 디지털엑스 원화마켓의 실제 호가를 약 2초마다 받아, 새 수수료(2026-12-30 확정)로 비용을 뺀 뒤에도 남는 격차를 적는다. 거래하지 않고 재기만 한다.

  python3 books4.py OUTDIR SECONDS
비용(편도, 추가 0.05% 포함): 업비트 0.10%, 빗썸 0.09%, 코인원 0.05%, 디지털엑스 0.05%.
코인원과 디지털엑스는 전 종목의 최우선 호가를 먼저 보고, 격차가 있어 보이는 코인만 호가창을 다시 받아 확인한다. 봇이 실제로 할 수 있는 순서와 같다.
ev_*: 비용을 빼고 0보다 나은 순간(양쪽 단계, 발행시각, 수신시각). top_*: 30초마다 전 코인의 최우선 호가와 OKX 선물. hot_*: 최근 40분 안에 격차가 있던 코인의 호가창(10초마다). wal_*: 입출금 상태와 수수료.
"""
import gzip, json, sys, time, urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True); end = time.time() + int(sys.argv[2])
COST = dict(u=.001, b=.0009, c=.0005, x=.0005); H = dict(u="https://api.upbit.com/v1/", b="https://api.bithumb.com/v1/", c="https://api.coinone.co.kr/public/v2/", x="https://api.digitalx.miraeasset.com/v2/")
def get(url, timeout=6):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "paper-arena-research/2.0", "Accept": "application/json"}), timeout=timeout) as r: return json.load(r), time.time() * 1000
def markets():
    a = {v: {x["market"][4:] for x in get(H[v] + "market/all")[0] if x["market"].startswith("KRW-")} for v in "ub"}
    a["c"] = {x["target_currency"].upper() for x in get(H["c"] + "markets/KRW")[0]["markets"] if x["trade_status"] == 1 and not x["maintenance_status"]}; a["x"] = {x["baseCurrency"].upper() for x in get(H["x"] + "currencyPairs")[0]["data"] if x["status"] == "launched" and x["quoteCurrency"] == "krw"}; return a
def wallets():
    w = {}
    for k, u in dict(b="https://api.bithumb.com/public/assetsstatus/ALL", bf="https://api.bithumb.com/v2/fee/inout/ALL", c=H["c"] + "currencies", x=H["x"] + "currencies").items():
        try: w[k] = get(u, 15)[0]
        except Exception as e: w[k] = repr(e)[:100]
    return w
A = markets(); N = Counter(c for v in A.values() for c in v); M = {v: sorted(c for c in A[v] if N[c] > 1) for v in A}; print({v: (len(A[v]), len(M[v])) for v in A}, "두 곳 이상", sum(n > 1 for n in N.values()), flush=True)
pool = ThreadPoolExecutor(40); stamp = time.strftime("%m%d_%H%M", time.gmtime()); F = {k: gzip.open(out / f"{k}_{stamp}.jsonl.gz", "at") for k in ("ev", "top", "hot", "wal")}
def put(k, d): F[k].write(json.dumps(d, separators=(",", ":")) + "\n")
def batch(v, ms): d, t = get(H[v] + "orderbook?markets=" + ",".join("KRW-" + m for m in ms)); return {x["market"][4:]: (x["timestamp"], round(t), [[u["ask_price"], u["ask_size"]] for u in x["orderbook_units"][:15] if u["ask_price"]], [[u["bid_price"], u["bid_size"]] for u in x["orderbook_units"][:15] if u["bid_price"]]) for x in d}
def book(v, m):
    d, t = get(H["c"] + f"orderbook/KRW/{m}?size=15" if v == "c" else H["x"] + f"orderbook?symbol={m.lower()}_krw", 4); d = d["data"] if v == "x" else d; f = lambda y, s: sorted(([float(x["price"]), float(x["qty"])] for x in y), key=lambda z: s * z[0])[:15]
    return int(d["timestamp"]), round(t), f(d["asks"], 1), f(d["bids"], -1)
def tick(v):
    if v == "c":
        d, t = get(H["c"] + "ticker_new/KRW?additional_data=false"); return {x["target_currency"].upper(): (x["timestamp"], round(t), [[float(y["price"]), float(y["qty"])] for y in x["best_asks"]], [[float(y["price"]), float(y["qty"])] for y in x["best_bids"]]) for x in d["tickers"]}
    d, t = get(H["x"] + "tickers"); return {x["symbol"][:-4].upper(): (0, round(t), [[float(x["bestAskPrice"]), 0.]] if x.get("bestAskPrice") else [], [[float(x["bestBidPrice"]), 0.]] if x.get("bestBidPrice") else []) for x in d["data"] if x["symbol"].endswith("_krw")}
WL = wallets(); put("wal", dict(t=time.time() * 1000, markets={v: sorted(a) for v, a in A.items()}, w=WL)); RATE = {z["currency"]: min((float(n["withdraw_rate"] or 0) for n in z["networks"]), default=0.) for z in WL["bf"]} if isinstance(WL.get("bf"), list) else {}      # 빗썸은 많은 코인에 출금액의 1%를 받는다
n = 0; err = Counter(); last = lasth = 0; seen = {}; hot = {}; hits = Counter(); V = "ubcx"; msg = {}
def pairs(B):
    for m in N:
        if N[m] < 2: continue
        for a in V:
            q = B[a].get(m)
            if not q or not q[2]: continue
            for z in V:
                r = B[z].get(m) if z != a else None
                if r and r[3]:
                    ask, bid = q[2][0][0], r[3][0][0]
                    if ask > 0: yield m, a, z, bid * (1 - COST[z]) / (ask * (1 + COST[a])) - 1
while time.time() < end:
    t0 = time.time(); B = {v: {} for v in V}; fs = [(v, pool.submit(batch, v, M[v][i:i + 60])) for v in "ub" for i in range(0, len(M[v]), 60)] + [(v, pool.submit(tick, v)) for v in "cx"]
    for v, f in fs:
        try: B[v].update({m: q for m, q in f.result().items() if m in A[v]})
        except Exception as e: err[v] += 1; msg[v] = repr(e)[:120]
    n += 1; T = {v: dict(B[v]) for v in B}; cand = sorted(((g, m, a, z) for m, a, z, g in pairs(B) if .0002 < g < .3), reverse=True); need = []                                 # 코인원 초당 20번, 디지털엑스 초당 50번 한도 안에서
    for g, m, a, z in cand:
        for v in (a, z):
            if v in "cx" and (v, m) not in need and sum(k[0] == v for k in need) < 24: need.append((v, m))
    now = time.time(); ishot = now - lasth > 10
    if isgot := ishot:
        lasth = now; H40 = [m for m, t in sorted(hot.items(), key=lambda x: -x[1]) if now - t < 2400][:45]
        for m in H40:
            for v in "cx":
                if m in A[v] and (v, m) not in need: need.append((v, m))
    gs = {k: pool.submit(book, *k) for k in need}; full = {}
    for (v, m), f in gs.items():
        try: full[v, m] = f.result()
        except Exception as e: err[v + "호가"] += 1; msg[v + "호가"] = repr(e)[:120]
    for (v, m), q in full.items(): B[v][m] = q
    now = time.time() * 1000
    for g, m, a, z in cand:
        p, q = B[a].get(m), B[z].get(m)
        if any(v in "cx" and (v, m) not in full for v in (a, z)) or not p[2] or not q[3]: continue
        ask, bid = p[2][0][0], q[3][0][0]; net = bid * (1 - COST[z]) / (ask * (1 + COST[a])) - 1
        if net <= 0: continue
        hits[a + z] += 1; gain = net - (RATE.get(m, .01) if a == "b" else 0.)
        if gain > .001 and min(p[2][0][0] * p[2][0][1], q[3][0][0] * q[3][0][1]) > 1e5: hot[m] = time.time()      # 출금 수수료를 빼고도 남고 10만원어치는 보이는 것만 호가창을 계속 본다
        sig = (ask, p[2][0][1], bid, q[3][0][1]); k = (m, a, z)
        if seen.get(k) == sig: continue
        seen[k] = sig; lim = bid * (1 - COST[z]) / (1 + COST[a]); fl = ask * (1 + COST[a]) / (1 - COST[z])
        put("ev", dict(t=round(now), m=m, d=a + z, net=round(net, 6), ta=p[0], ra=p[1], tb=q[0], rb=q[1], a=[x for x in p[2] if x[0] < lim], b=[x for x in q[3] if x[0] > fl]))
    if isgot and H40: put("hot", dict(t=round(now), q={m: {v: (B[v][m][0], B[v][m][1], B[v][m][2][:10], B[v][m][3][:10]) for v in V if m in B[v] and (v in "ub" or (v, m) in full)} for m in H40}))
    if now - last > 30_000:
        last = now
        try: o = {x["instId"][:-10]: (float(x["bidPx"]), float(x["askPx"])) for x in get("https://www.okx.com/api/v5/market/tickers?instType=SWAP")[0]["data"] if x["instId"].endswith("-USDT-SWAP") and x["bidPx"] and x["askPx"]}
        except Exception: o = {}
        put("top", dict(t=round(now), q={m: {v: (T[v][m][3][0][0], T[v][m][2][0][0]) for v in V if m in T[v] and T[v][m][2] and T[v][m][3]} for m in N if N[m] > 1}, o=o))
    if n % 200 == 0: print(time.strftime("%H:%M:%S"), "바퀴", n, f"{(time.time() - t0):.1f}s", "실패", dict(err), "격차", dict(hits), "코인", len(hot), flush=True); [f.flush() for f in F.values()]
    time.sleep(max(0, 2 - (time.time() - t0)))
[f.close() for f in F.values()]; print("끝", n, "실패", dict(err), msg, "격차", dict(hits), "코인", len(hot))
