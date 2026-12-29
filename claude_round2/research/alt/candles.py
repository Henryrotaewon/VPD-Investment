"""현물 시험용 과거 봉. python3 candles.py KIND SHARD SHARDS OUT
 spot5: 업비트 원화마켓 5분봉 1년 (하루 거래대금 50억원이 넘은 날과 그 앞뒤만)   pair1: 업비트와 빗썸 공통 코인의 1분봉 21일"""
import calendar, json, sys, time, urllib.request
import numpy as np
kind, shard, shards, out = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
UP, BI = "https://api.upbit.com/v1/", "https://api.bithumb.com/v1/"; D = 86400; T1 = 1798416000 + D; last = {}
def get(u):
    h = u.split("/")[2]
    for k in range(10):
        w = last.get(h, 0) + .125 - time.time()
        if w > 0: time.sleep(w)
        last[h] = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0", "Accept": "application/json"}), timeout=20) as r: return json.load(r)
        except Exception as e: err = repr(e)
        time.sleep(1 + k)
    raise SystemExit("받지 못함 " + u + err)
sec = lambda r: calendar.timegm(time.strptime(r["candle_date_time_utc"][:19], "%Y-%m-%dT%H:%M:%S"))
to = lambda h, s: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(s)) if h == UP else time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(s + 9 * 3600))
def bars(h, m, unit, lo, hi):
    rows, t = {}, hi
    while t > lo:
        d = get(f"{h}candles/{unit}?market={m}&count=200&to={to(h, t)}")
        if not d: break
        for r in d:
            s = sec(r)
            if lo <= s < hi: rows[s] = (r["opening_price"], r["high_price"], r["low_price"], r["trade_price"], r["candle_acc_trade_price"])
        t2 = min(map(sec, d))
        if t2 >= t: break
        t = t2
    return rows
al = lambda h: {x["market"] for x in get(h + "market/all") if x["market"].startswith("KRW-")}
save, meta, t = {}, [], time.time()
if kind == "spot5":
    T0 = T1 - 366 * D
    for m in sorted(al(UP) - {"KRW-USDT", "KRW-USDC"})[shard::shards]:
        dv = {s: v[4] for s, v in bars(UP, m, "days", T0, T1).items()}; want = set()
        for s, v in dv.items():
            if v >= 5e9: want.update(range(s - 4 * D, s + 9 * D, D))
        want = sorted(w for w in want if T0 <= w < T1); runs = []
        for w in want:
            if runs and runs[-1][1] == w: runs[-1][1] = w + D
            else: runs.append([w, w + D])
        rows = {}
        for a, b in runs: rows.update(bars(UP, m, "minutes/5", a, b))
        if not rows: continue
        k = np.array(sorted(rows)); save[m + "|t"] = ((k - T0) // 300).astype(np.int32); save[m + "|v"] = np.array([rows[i] for i in k], np.float64); meta.append(m); print(m, len(want), "일", len(k), f"{time.time() - t:.0f}s", flush=True)
else:
    T0 = T1 - 21 * D
    for m in sorted(al(UP) & al(BI))[shard::shards]:
        for c, h in (("u", UP), ("b", BI)):
            r = bars(h, m, "minutes/1", T0, T1); k = np.array(sorted(r)); save[f"{m}|{c}t"] = ((k - T0) // 60).astype(np.int32); save[f"{m}|{c}v"] = np.array([r[i][1:] for i in k], np.float64)
        meta.append(m); print(m, f"{time.time() - t:.0f}s", flush=True)
np.savez_compressed(out, meta=json.dumps(meta), T0=T0, **save); print("끝", len(meta), f"{time.time() - t:.0f}s")
