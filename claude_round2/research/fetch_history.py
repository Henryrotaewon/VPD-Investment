"""OKX 코인 무기한 선물의 5분봉 1년치를 받아 조각(shard)별로 저장. 거래대금이 있던 날과 그 앞뒤만 받는다.

지금 상장된 종목만 있으므로 상장폐지 코인은 빠진다. 종목은 '그때의' 직전 거래대금으로 고르도록 일봉으로 날짜를 거른다.
"""
import json, sys, time, urllib.request
import numpy as np
B = "https://www.okx.com/api/v5/"; D = 86_400_000; M5 = 300_000
shard, shards, out = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
T1 = 1798416000000                       # 2026-12-28 00:00 UTC
T0 = T1 - 366 * D
last = [0.0]

def get(p):
    for k in range(8):
        w = last[0] + .11 - time.time()    # 초당 9번 이하 (공개 한도 2초 20번)
        if w > 0: time.sleep(w)
        last[0] = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(B + p, headers={"User-Agent": "paper-arena-research/2.0"}), timeout=20) as r: d = json.load(r)
            if d["code"] == "0": return d["data"]
        except Exception as e: err = repr(e)
        time.sleep(1 + 2 * k)
    raise SystemExit("받지 못함 " + p)

ins = sorted((x for x in get("public/instruments?instType=SWAP") if x["settleCcy"] == "USDT" and x["ctType"] == "linear" and x["instCategory"] == "1"), key=lambda x: x["instId"])
save, meta, t = {}, {}, time.time()
for x in ins[shard::shards]:
    n = x["instId"]; daily, after = {}, T1 + D
    while after > T0:
        d = get(f"market/history-candles?instId={n}&bar=1Dutc&limit=300&after={after}")
        if not d: break
        daily.update({int(r[0]): float(r[7]) for r in d}); after = int(d[-1][0])
    want = set()
    for day, v in daily.items():
        if v >= 8e6: want.update(range(day - 4 * D, day + 10 * D, D))
    want = sorted(w for w in want if T0 <= w < T1)
    if not want: continue
    runs, a = [], want[0]
    for p, q in zip(want, want[1:] + [None]):
        if q != p + D: runs.append((a, p + D)); a = q
    rows = {}
    for lo, hi in runs:
        after = hi
        while after > lo:
            d = get(f"market/history-candles?instId={n}&bar=5m&limit=300&after={after}")
            if not d: break
            for r in d:
                if int(r[0]) >= lo: rows[int(r[0])] = (float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7]))
            after = int(d[-1][0])
    if not rows: continue
    k = np.array(sorted(rows)); save[n + "|t"] = ((k - T0) // M5).astype(np.int32); save[n + "|v"] = np.array([rows[i] for i in k], np.float64)
    fr, after = [], T1 + D
    while True:
        d = get(f"public/funding-rate-history?instId={n}&limit=400&after={after}")
        if not d: break
        fr += [(int(r["fundingTime"]), float(r["realizedRate"])) for r in d]; after = int(d[-1]["fundingTime"])
    save[n + "|f"] = np.array(sorted(fr), np.float64)
    meta[n] = dict(lever=x["lever"], ctVal=x["ctVal"], listTime=x["listTime"])
    print(n, len(want), "일", len(k), f"{time.time() - t:.0f}s", flush=True)
np.savez_compressed(out, meta=json.dumps(meta), T0=T0, **save)
print("끝", len(meta), f"{time.time() - t:.0f}s")
