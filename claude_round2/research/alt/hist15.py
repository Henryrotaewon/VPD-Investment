"""업비트와 빗썸 공통 원화 코인의 15분봉 1년: 15분 동안의 평균 체결가(거래대금/거래량)와 거래대금. python3 hist15.py SHARD SHARDS OUT"""
import calendar, json, sys, time, urllib.request
import numpy as np
shard, shards, out = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]; H = dict(u="https://api.upbit.com/v1/", b="https://api.bithumb.com/v1/"); D = 86400; T1 = int(time.time()) // 900 * 900; N = 365 * 96; T0 = T1 - N * 900; last = {}
def get(u):
    h = u.split("/")[2]
    for k in range(10):
        w = last.get(h, 0) + .115 - time.time()
        if w > 0: time.sleep(w)
        last[h] = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0", "Accept": "application/json"}), timeout=20) as r: return json.load(r)
        except Exception as e: err = repr(e)
        time.sleep(1 + k)
    raise SystemExit("받지 못함 " + u + err)
sec = lambda r: calendar.timegm(time.strptime(r["candle_date_time_utc"][:19], "%Y-%m-%dT%H:%M:%S"))
to = lambda v, s: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(s)) if v == "u" else time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(s + 9 * 3600))
al = {v: {x["market"] for x in get(H[v] + "market/all") if x["market"].startswith("KRW-")} for v in H}; save, meta, t00 = {}, [], time.time()
for m in sorted(al["u"] & al["b"])[shard::shards]:
    for v in "ub":
        P, V, t = np.full(N, np.nan, np.float32), np.zeros(N, np.float32), T1
        while t > T0:
            d = get(f"{H[v]}candles/minutes/15?market={m}&count=200&to={to(v, t)}")
            if not d: break
            for r in d:
                i = (sec(r) - T0) // 900
                if 0 <= i < N and r["candle_acc_trade_volume"]: P[i] = r["candle_acc_trade_price"] / r["candle_acc_trade_volume"]; V[i] = r["candle_acc_trade_price"]
            t2 = min(map(sec, d))
            if t2 >= t: break
            t = t2
        save[f"{m[4:]}|{v}p"], save[f"{m[4:]}|{v}v"] = P, V
    meta.append(m[4:]); print(m, f"{time.time() - t00:.0f}s", flush=True)
np.savez_compressed(out, meta=json.dumps(meta), T0=T0, **save); print("끝", len(meta))
