"""국내 현물 세 곳과 OKX 무기한의 1분봉 1년(디지털엑스는 받을 수 있는 만큼). python3 spot1m.py COIN OUT"""
import threading, calendar, csv, io, json, sys, time, urllib.request, zipfile
import numpy as np
from concurrent.futures import ThreadPoolExecutor
coin, out = sys.argv[1], sys.argv[2]; D = 86400; T1 = 1798675200; DAYS = 365; T0 = T1 - DAYS * D; N = DAYS * 1440; last = {}; t00 = time.time()
def new(): return np.full((N, 5), np.nan, np.float64)
def put(X, t, row):
    i = (t - T0) // 60
    if 0 <= i < N: X[i] = row
S = {}; lock = threading.Lock(); SEG = 12
def get(u, gap=.1, js=True):                                                       # 곳마다 초당 10번 안에서 여러 줄로
    h = u.split("/")[2]
    for k in range(8):
        with lock: w = max(last.get(h, 0) + gap, time.time()); last[h] = w
        time.sleep(max(0, w - time.time()))
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0", "Accept": "application/json"}), timeout=30) as r: return json.load(r) if js else r.read()
        except urllib.error.HTTPError as e:
            err = repr(e)
            if e.code == 404: return None
        except Exception as e: err = repr(e)
        time.sleep(1 + k)
    print("못 받음", u, err, flush=True); return None
def page(v, t):
    if v == "b":
        d = get(f"https://api.bithumb.com/v1/candles/minutes/1?market=KRW-{coin}&count=200&to=" + time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t + 32400)))
        return [(calendar.timegm(time.strptime(r["candle_date_time_utc"][:19], "%Y-%m-%dT%H:%M:%S")), (r["opening_price"], r["high_price"], r["low_price"], r["trade_price"], r["candle_acc_trade_price"])) for r in d or []]
    if v == "c":
        d = get(f"https://api.coinone.co.kr/public/v2/chart/KRW/{coin}?interval=1m&timestamp={t * 1000}&size=500"); return [(r["timestamp"] // 1000, tuple(float(r[k]) for k in ("open", "high", "low", "close", "quote_volume"))) for r in (d or {}).get("chart") or []]
    d = get(f"https://api.digitalx.miraeasset.com/v2/candles?symbol={coin.lower()}_krw&interval=1&end={t * 1000}&limit=200"); return [(r["timestamp"] // 1000, tuple(float(r[k]) for k in ("open", "high", "low", "close")) + (float(r.get("volume") or 0) * float(r["close"]),)) for r in (d or {}).get("data") or []]
def seg(v, X, lo, hi):
    t = hi
    while t > lo:
        d = page(v, t)
        if not d: break
        for s, r in d:
            if r[4] > 0: put(X, s, r)
        m = min(x[0] for x in d)
        if m >= t: break
        t = m
for v, nm in (("b", "빗썸"), ("c", "코인원"), ("x", "디지털엑스")):
    X = new(); e = [T0 + (T1 - T0) * i // SEG // 60 * 60 for i in range(SEG + 1)]
    with ThreadPoolExecutor(SEG) as ex: list(ex.map(lambda i: seg(v, X, e[i], e[i + 1]), range(SEG)))
    S[v] = X; k = np.where(np.isfinite(X[:, 0]))[0]; print(coin, nm, len(k), time.strftime("%Y-%m-%d", time.gmtime(T0 + int(k[0]) * 60)) if len(k) else None, f"{time.time() - t00:.0f}s", flush=True)
X = new()
def okx(i):
    d = time.strftime("%Y-%m-%d", time.gmtime(T0 + i * D)); b = get(f"https://static.okx.com/cdn/okex/traderecords/candlesticks/daily/{d.replace('-', '')}/{coin}-USDT-SWAP-candlesticks-{d}.zip", 0, False); return b
with ThreadPoolExecutor(4) as ex:
    for i, b in enumerate(ex.map(okx, range(DAYS))):
        if b:
            z = zipfile.ZipFile(io.BytesIO(b)); rows = list(csv.DictReader(io.TextIOWrapper(z.open(z.namelist()[0]), "utf-8")))
            if i == 0: print(rows[0], flush=True)
            tk = next(k for k, v in rows[0].items() if v and v.replace(".", "").isdigit() and 1.6e12 < float(v) < 2e12)
            for r in rows: put(X, int(float(r[tk])) // 1000, (float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]), float(r.get("vol_quote") or 0)))
S["o"] = X; print(coin, "OKX", np.isfinite(X[:, 0]).mean().round(3), f"{time.time() - t00:.0f}s", flush=True)
np.savez_compressed(out, **{k: v.astype(np.float64) for k, v in S.items()})
