"""급하게 튄 가격의 되돌림(5초에 2% 등)을 실제 호가로 다시 확인한다. python3 flash.py OUT COIN...
1) 1년치 체결로 사건을 찾고 2) 그날의 OKX 400단계 호가 기록으로, 신호 뒤 지연초에 보이는 잔량의 10%씩만 써서 들어가고 T초 뒤 같은 방식으로 나온다. 왕복 수수료 0.2%를 뺀다."""
import multiprocessing, io, json, sys, time, tarfile, urllib.request, zipfile, calendar
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
import numpy as np, pyarrow.csv as pc
out, coins = sys.argv[1], sys.argv[2:]; UA = {"User-Agent": "paper-arena-research/2.0"}; DAYS = 365; E0 = 1798675200 - DAYS * 86400; SIG = ((5, .02), (15, .02), (5, .03)); SIZE = (3700., 11000., 37000.); LAG = (1, 2, 4); TT = (60, 180, 600, 1800)
def raw(u, t=120):
    for k in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=t) as r: return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
        except Exception: pass
        time.sleep(2 + k)
    return None
CT = {x["instId"]: float(x["ctVal"]) for x in json.loads(raw("https://www.okx.com/api/v5/public/instruments?instType=SWAP"))["data"] if x["settleCcy"] == "USDT"}
def day(a):
    c, i = a; d = time.strftime("%Y-%m-%d", time.gmtime(E0 + i * 86400)); b = raw(f"https://static.okx.com/cdn/okex/traderecords/trades/daily/{d.replace('-', '')}/{c}-USDT-SWAP-trades-{d}.zip")
    if not b: return []
    z = zipfile.ZipFile(io.BytesIO(b)); t = pc.read_csv(io.BytesIO(z.read(z.namelist()[0]))); ms = t["created_time"].to_numpy().astype(np.int64); px = t["price"].to_numpy().astype(float); o = np.argsort(ms, kind="stable"); ms, px = ms[o] // 1000, px[o]
    if not len(ms): return []
    s0 = ms[0]; P = np.full(ms[-1] - s0 + 1, np.nan); P[ms - s0] = px; k = np.where(np.isfinite(P), np.arange(len(P)), 0); P = P[np.maximum.accumulate(k)]; ev = []
    for W, k in SIG:
        q = np.zeros(len(P)); q[W:] = P[W:] / P[:-W] - 1; nx = 0
        for t in np.where(np.abs(q) >= k)[0]:
            if t >= nx: ev.append((c, W, k, int(s0 + t), -1 if q[t] > 0 else 1, float(q[t]))); nx = t + 602
    return ev
def walk(lv, n):                                                                     # n USDT를 단계마다 잔량의 10%만 써서
    left, q = n, 0.
    for p, z in lv:
        k = min(left, p * z * .1); q += k / p; left -= k
        if left <= 1e-9: return q
    return None
def back(lv, q):
    got = 0.
    for p, z in lv:
        k = min(q, z * .1); got += k * p; q -= k
        if q <= 1e-12: return got
    return None
def books(a):
    (c, d), ev = a; b = raw(f"https://static.okx.com/cdn/okx/match/orderbook/pro/L2/400lv/daily/{d.replace('-', '')}/{c}-USDT-SWAP-L2orderbook-400lv-{d}.tar.gz", 300)
    if not b: return [dict(e=e, miss=1) for e in ev]
    want = sorted({e[3] + 1 + l for e in ev for l in LAG} | {e[3] + 3 + T for e in ev for T in TT}); snap, A, B, i = {}, {}, {}, 0; ct = CT[f"{c}-USDT-SWAP"]; tf = tarfile.open(fileobj=io.BytesIO(b), mode="r:gz")
    for m in tf:
        if not m.isfile(): continue
        for line in tf.extractfile(m):
            r = json.loads(line); ts = int(r["ts"])
            while i < len(want) and ts > want[i] * 1000:                                 # want[i]초 끝까지 반영된 호가
                snap[want[i]] = (sorted((p, z * ct) for p, z in A.items())[:100], sorted(((p, z * ct) for p, z in B.items()), reverse=True)[:100]); i += 1
            if i >= len(want): break
            if r.get("action") == "snapshot": A, B = {}, {}
            for D, k in ((A, "asks"), (B, "bids")):
                for x in r[k]:
                    p, z = float(x[0]), float(x[1])
                    if z: D[p] = z
                    else: D.pop(p, None)
        break
    o = []
    for e in ev:
        g = {}
        for l in LAG:
            for n in SIZE:
                s = snap.get(e[3] + 1 + l)
                if not s or not s[0] or not s[1]: continue
                for T in TT:
                    x = snap.get(e[3] + 3 + T)
                    if not x or not x[0] or not x[1]: continue
                    if e[4] > 0: q = walk(s[0], n); v = q and back(x[1], q); r = v and v / n - 1
                    else: q = walk(s[1], n); v = q and None if q is None else None; r = None
                    if e[4] < 0 and q:                                               # 숏: q개를 팔아 n을 받고, T초 뒤 q개를 되산다
                        need, left = 0., q
                        for p, z in x[0]:
                            k = min(left, z * .1); need += k * p; left -= k
                            if left <= 1e-12: break
                        r = 1 - need / n if left <= 1e-9 else None
                    g[f"{l}|{n:g}|{T}"] = r
        s = snap.get(e[3] + 3); o.append(dict(e=e, spread=s and s[0] and s[1] and s[0][0][0] / s[1][0][0] - 1, g=g))
    return o
R = []; t0 = time.time()
for c in coins:
    if f"{c}-USDT-SWAP" not in CT: print(c, "없음"); continue
    with ThreadPoolExecutor(3) as ex: ev = [x for y in ex.map(day, [(c, i) for i in range(DAYS)]) for x in y]
    by = {}
    for e in ev: by.setdefault((c, time.strftime("%Y-%m-%d", time.gmtime(e[3]))), []).append(e)
    with ProcessPoolExecutor(4, mp_context=multiprocessing.get_context("fork")) as ex: o = [x for y in ex.map(books, by.items()) for x in y]
    R += o; print(c, "사건", len(ev), "날", len(by), "호가 없음", sum("miss" in x or not x.get("g") for x in o), f"{time.time() - t0:.0f}s", flush=True)
json.dump(R, open(out, "w"))
