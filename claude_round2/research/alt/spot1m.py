"""국내 현물 세 곳과 OKX 무기한의 1분봉 1년(디지털엑스는 받을 수 있는 만큼). python3 spot1m.py COIN OUT"""
import calendar, csv, io, json, sys, time, urllib.request, zipfile
import numpy as np
from concurrent.futures import ThreadPoolExecutor
coin, out = sys.argv[1], sys.argv[2]; D = 86400; T1 = 1798675200; DAYS = 365; T0 = T1 - DAYS * D; N = DAYS * 1440; last = {}; t00 = time.time()
def get(u, gap=.13, js=True):
    h = u.split("/")[2]
    for k in range(8):
        w = last.get(h, 0) + gap - time.time()
        if w > 0: time.sleep(w)
        last[h] = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0", "Accept": "application/json"}), timeout=30) as r: return json.load(r) if js else r.read()
        except urllib.error.HTTPError as e:
            err = repr(e)
            if e.code == 404: return None
        except Exception as e: err = repr(e)
        time.sleep(1 + k)
    print("못 받음", u, err, flush=True); return None
def new(): return np.full((N, 5), np.nan, np.float64)
def put(X, t, row):
    i = (t - T0) // 60
    if 0 <= i < N: X[i] = row
S = {}
X = new(); t = T1
while t > T0:
    d = get(f"https://api.bithumb.com/v1/candles/minutes/1?market=KRW-{coin}&count=200&to=" + time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t + 32400)))
    if not d: break
    ts = [calendar.timegm(time.strptime(r["candle_date_time_utc"][:19], "%Y-%m-%dT%H:%M:%S")) for r in d]
    for s, r in zip(ts, d): put(X, s, (r["opening_price"], r["high_price"], r["low_price"], r["trade_price"], r["candle_acc_trade_price"]))
    if min(ts) >= t: break
    t = min(ts)
S["b"] = X; print(coin, "빗썸", np.isfinite(X[:, 0]).mean().round(3), f"{time.time() - t00:.0f}s", flush=True)
X = new(); t = T1
while t > T0:
    d = get(f"https://api.coinone.co.kr/public/v2/chart/KRW/{coin}?interval=1m&timestamp={t * 1000}&size=500"); d = d and d.get("chart")
    if not d: break
    ts = [r["timestamp"] // 1000 for r in d]
    for s, r in zip(ts, d):
        if float(r["quote_volume"]) > 0: put(X, s, tuple(float(r[k]) for k in ("open", "high", "low", "close", "quote_volume")))
    if min(ts) >= t: break
    t = min(ts)
S["c"] = X; print(coin, "코인원", np.isfinite(X[:, 0]).mean().round(3), f"{time.time() - t00:.0f}s", flush=True)
X = new(); t = T1
while t > T0:
    d = get(f"https://api.digitalx.miraeasset.com/v2/candles?symbol={coin.lower()}_krw&interval=1&end={t * 1000}&limit=200"); d = d and d.get("data")
    if not d: break
    ts = [r["timestamp"] // 1000 for r in d]
    for s, r in zip(ts, d):
        if float(r.get("volume") or 0) > 0: put(X, s, tuple(float(r[k]) for k in ("open", "high", "low", "close")) + (float(r["volume"]) * float(r["close"]),))
    if min(ts) >= t: break
    t = min(ts)
S["x"] = X; k = np.where(np.isfinite(X[:, 0]))[0]; print(coin, "디지털엑스 첫 봉", time.strftime("%Y-%m-%d", time.gmtime(T0 + int(k[0]) * 60)) if len(k) else None, len(k), f"{time.time() - t00:.0f}s", flush=True)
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
