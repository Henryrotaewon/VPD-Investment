"""국내 원화마켓 전 종목의 1시간봉 3년(2024-01-01부터)과 지금 호가로 잰 500만원 왕복 비용. python3 dom_h.py 조각 전체조각 OUT
업비트와 빗썸. 지금 상장된 종목만 목록에 있으므로, 조각 0은 목록에 없는 이름으로도 옛 봉이 나오는지 물어 상장폐지 종목을 찾아본다."""
import calendar, json, sys, threading, time, urllib.request
import numpy as np
sh, n, out = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]; T0 = calendar.timegm((2024, 1, 1, 0, 0, 0)); T1 = int(time.time()) // 3600 * 3600; N = (T1 - T0) // 3600; HOST = dict(u="https://api.upbit.com/v1/", b="https://api.bithumb.com/v1/"); S = {}; last = {}; t00 = time.time()
def get(v, p, gap=.13):
    for k in range(7):
        w = last.get(v, 0) + gap - time.time()
        if w > 0: time.sleep(w)
        last[v] = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(HOST[v] + p, headers={"User-Agent": "paper-arena-research/2.0", "Accept": "application/json"}), timeout=30) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            err = e.code
            if e.code in (400, 404): return None
        except Exception as e: err = repr(e)[:80]
        time.sleep(.5 + k)
    print("못 받음", v, p[:90], err, flush=True); return None
iso = lambda t, v: time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t + (32400 if v == "b" else 0)))                  # 업비트는 UTC, 빗썸은 한국 시각
def hist(v, m, t1=None):
    X = np.full((N, 5), np.nan, np.float32); t = t1 or T1; got = 0
    while t > T0:
        d = get(v, f"candles/minutes/60?market={m}&count=200&to={iso(t, v)}" + ("Z" if v == "u" else ""))
        if not isinstance(d, list) or not d: break
        for r in d:
            i = (calendar.timegm(time.strptime(r["candle_date_time_utc"][:19], "%Y-%m-%dT%H:%M:%S")) - T0) // 3600
            if 0 <= i < N: X[i] = r["opening_price"], r["high_price"], r["low_price"], r["trade_price"], r["candle_acc_trade_price"]; got += 1
        t2 = calendar.timegm(time.strptime(d[-1]["candle_date_time_utc"][:19], "%Y-%m-%dT%H:%M:%S"))
        if t2 >= t or len(d) < 200: break
        t = t2
    return X, got
MK = {v: sorted((x["market"] for x in get(v, "market/all?isDetails=true") if x["market"].startswith("KRW-"))) for v in HOST}
def work(v, ms, tag=""):
    for m in ms:
        X, got = hist(v, m)
        if got > 24: S[f"{v}|{m[4:]}{tag}"] = X
    print(v, "끝", len(ms), f"{time.time() - t00:.0f}s", flush=True)
def trip(a, b, krw, lim):
    left, q = krw, 0.
    for p, z in a:
        k = min(left, p * z * lim); q += k / p; left -= k
    got, r = 0., q
    for p, z in b:
        k = min(r, z * lim); got += k * p; r -= k
    return np.nan if left > 1 or r > q * 1e-6 else 1 - got / krw
PART = sys.argv[4] if len(sys.argv) > 4 else "hist"                                     # hist 봉, books 호가, gone 상장폐지 찾기
if PART == "books":
    R = {}
    for rep in range(4):
        for v in HOST:
            for a in range(0, len(MK[v]), 50 if v == "u" else 1):
                if v == "b" and rep > 0: break
                for x in get(v, "orderbook?markets=" + ",".join(MK[v][a:a + (50 if v == "u" else 1)]), .12) or []:
                    u = x["orderbook_units"]; A = [(float(y["ask_price"]), float(y["ask_size"])) for y in u if y["ask_price"]]; B = [(float(y["bid_price"]), float(y["bid_size"])) for y in u if y["bid_price"]]
                    if A and B: R.setdefault(f"{v}|{x['market'][4:]}", []).append((1 - B[0][0] / A[0][0], trip(A, B, 5e6, 1.), trip(A, B, 5e6, .1)))
        time.sleep(20)
    json.dump({k: [[float(z) for z in y] for y in x] for k, x in R.items()}, open("dom_books.json", "w")); print("호가", {v: len([k for k in R if k[0] == v]) for v in HOST}, f"{time.time() - t00:.0f}s", flush=True)
if PART == "gone":
    okx = [x["instId"].split("-")[0] for x in json.load(urllib.request.urlopen(urllib.request.Request("https://www.okx.com/api/v5/public/instruments?instType=SWAP", headers={"User-Agent": "paper-arena-research/2.0"}), timeout=30))["data"]]
    OLD = "WEMIX SRM STMX HIFI OCEAN MFT NU REP BTT LUNA XEM STRAX STPT CVC ORBS POLYX MED META GAS LOOM PLA DKA AERGO LAMB SNT GMT CRE TT MOC BORA HUNT TON THETA KMD DAWN HPO WAXP SXP GRS RFR IQ AHT MVL SSX DAD FIRMA BFC HIVE FCT2 OBSR FX QTCON ARDR BTG GTO STORJ EOS WAVES ELF ICX STEEM SBD POWR ONG TFUEL FTM MATIC RNDR KLAY AGIX CTXC KEY OMG LOKA MBL ACM TUSD ZIL KNC MTL BTT AMO COS FNSA ALPACA VIDT".split(); res = {}
    for v in HOST:
        for c in sorted(set(okx) | set(OLD) | {m[4:] for w in HOST for m in MK[w]}):
            if "KRW-" + c in MK[v]: continue
            d = get(v, f"candles/days?market=KRW-{c}&count=1&to={iso(T1, v)}" + ("Z" if v == "u" else ""))
            if isinstance(d, list) and d: res[v, c] = d[0]["candle_date_time_utc"][:10]
    print("목록에 없지만 옛 봉이 나오는 종목", res, flush=True)
    for (v, c), d in res.items():
        t = calendar.timegm(time.strptime(d, "%Y-%m-%d")) + 2 * 86400
        if t > T0: X, got = hist(v, "KRW-" + c, min(t, T1)); S[f"{v}|{c}|상장폐지"] = X
if PART != "hist": np.savez_compressed(out, T0=T0, **S); print("끝", len(S), f"{time.time() - t00:.0f}s"); sys.exit()
th = [threading.Thread(target=work, args=(v, MK[v][sh::n])) for v in HOST]; [t.start() for t in th]; [t.join() for t in th]
print("종목", {v: len(MK[v]) for v in HOST}, "이 조각", len(S), "첫 봉", {k: time.strftime("%F", time.gmtime(T0 + int(np.where(np.isfinite(x[:, 3]))[0][0]) * 3600)) for k, x in list(S.items())[:6]}); np.savez_compressed(out, T0=T0, **S)
