"""실전용 매매법 시험 자료 받기. 공개 시세만 읽고 주문, 계좌, 열쇠를 쓰지 않는다. python3 fetch.py 무엇 OUT.npz
up / bt  업비트, 빗썸 원화마켓 전 종목 일봉(처음부터). 지금 상장된 종목만 나온다
uph      업비트 큰 종목 1시간봉(처음부터)
bn       바이낸스 현물 USDT 전 종목 일봉(2017-08부터, 상장폐지 종목 포함)
fu       바이낸스 USDT 선물 일봉과 펀딩비(큰 종목)
bs       비트스탬프 BTC/USD 일봉(2011년부터)과 원/달러 환율(FRED)
ob       업비트, 빗썸 지금 호가로 잰 왕복 비용"""
import calendar, csv, io, json, re, sys, threading, time, urllib.error, urllib.request, zipfile
from concurrent.futures import ThreadPoolExecutor
import numpy as np
what, out = sys.argv[1], sys.argv[2]; T0 = calendar.timegm((2011, 1, 1, 0, 0, 0)); DAY = 86400; END = calendar.timegm((2027, 1, 1, 0, 0, 0)); ND = (END - T0) // DAY; S = {}; last = {}; lk = threading.Lock(); miss = []
def raw(u, key=None, gap=0., tries=6):
    err = None
    for k in range(tries):
        if key:
            with lk: w = max(0, last.get(key, 0) + gap - time.time()); last[key] = time.time() + w
            time.sleep(w)
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-research/1.0", "Accept": "*/*"}), timeout=40) as r: return r.read()
        except urllib.error.HTTPError as e:
            err = e.code
            if e.code in (400, 404): return None
        except Exception as e: err = repr(e)[:80]
        time.sleep(.5 + k)
    miss.append((u[:120], err)); return None
def js(u, *a): b = raw(u, *a); return json.loads(b) if b else None
HOST = dict(u="https://api.upbit.com/v1/", b="https://api.bithumb.com/v1/")
def iso(t, v): return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t + (32400 if v == "b" else 0))) + ("Z" if v == "u" else "")
ts = lambda s: calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
def candles(v, m, path, step):
    n = (END - T0) // step; X = np.full((n, 5), np.nan); t = END; got = 0
    while t > T0:
        d = js(f"{HOST[v]}candles/{path}?market={m}&count=200&to={iso(t, v)}", v, .13)
        if not isinstance(d, list) or not d: break
        for r in d:
            a = ts(r["candle_date_time_utc"]); i = (a - T0 + (step // 2 if step == DAY else 0)) // step                # 일봉은 한국 9시 = UTC 0시 시작. 빗썸 일봉 시작 시각이 다르면 offs로 따로 본다
            if 0 <= i < n: X[i] = r["opening_price"], r["high_price"], r["low_price"], r["trade_price"], r["candle_acc_trade_price"]; got += 1
        if step == DAY: offs.setdefault(v, {}).setdefault(a % DAY // 3600, 0); offs[v][a % DAY // 3600] += 1
        t2 = ts(d[-1]["candle_date_time_utc"])
        if t2 >= t or len(d) < 2: break
        t = t2
    return X, got
offs = {}
if what in ("up", "bt"):
    v = what[0].replace("u", "u"); ms = sorted(x["market"] for x in js(HOST[v] + "market/all?isDetails=true", v, .13) if x["market"].startswith("KRW-"))
    for m in ms:
        X, g = candles(v, m, "days", DAY)
        if g: S[m[4:]] = X
    print(what, len(ms), len(S), "일봉 시작 시각(UTC)", offs)
if what == "uph":
    for c in "BTC ETH XRP SOL ADA DOGE".split():
        X, g = candles("u", "KRW-" + c, "minutes/60", 3600); S[c] = X; print(c, g, flush=True)
if what == "ob":
    def side(L, krw, buy):
        left, q, got = krw, 0., 0.
        for p, z in L:
            k = min(left, p * z) if buy else min(left, z)
            if buy: q += k / p
            else: got += k * p
            left -= k
        return (q if buy else got) if left <= krw * 1e-9 else np.nan
    R = {}
    for rep in range(30):
        for v in HOST:
            for c in "BTC ETH XRP SOL DOGE ADA USDT LINK TRX BCH".split():
                for x in js(f"{HOST[v]}orderbook?markets=KRW-{c}", v, .13) or []:
                    u = x["orderbook_units"]; A = [(float(y["ask_price"]), float(y["ask_size"])) for y in u if y["ask_price"]]; B = [(float(y["bid_price"]), float(y["bid_size"])) for y in u if y["bid_price"]]
                    if A and B: R.setdefault(f"{v}|{c}", []).append([1 - B[0][0] / A[0][0]] + [1 - side(B, side(A, k, True), False) / k for k in (1e6, 1e7, 5e7, 1e8)])
        time.sleep(30)
    for k, x in R.items(): S[k] = np.array(x); print(k, "벌어짐, 왕복 100만/1천만/5천만/1억 (%)", np.round(np.nanmedian(S[k], 0) * 100, 3), "못 채움", np.isnan(S[k]).mean(0)[1:].round(2))
B3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"; BV = "https://data.binance.vision/"
def ls(prefix, delim="/"):
    o, mk = [], ""
    while True:
        b = raw(f"{B3}?delimiter={delim}&prefix={prefix}&marker={mk}")
        if not b: return o
        x = b.decode(); o += re.findall(r"<Prefix>([^<]+)</Prefix>", x)[1:] if delim and "<CommonPrefixes>" in x else re.findall(r"<Key>([^<]+\.zip)</Key>", x); mk = (re.findall(r"<NextMarker>([^<]+)<", x) or re.findall(r"<Key>([^<]+)</Key>", x)[-1:] or [""])[0]
        if "<IsTruncated>true" not in x: return o
def rows(key):
    b = raw(BV + key)
    if not b: return []
    z = zipfile.ZipFile(io.BytesIO(b)); return [r for r in csv.reader(io.StringIO(z.read(z.namelist()[0]).decode())) if r and r[0][:1].isdigit()]
def klines(base, s):
    X = np.full((ND, 5), np.nan); ks = ls(f"{base}/monthly/klines/{s}/1d/", ""); have = {k[-11:-4] for k in ks}
    if "2026-12" not in have and (not have or max(have) == "2026-11"): ks += [k for k in ls(f"{base}/daily/klines/{s}/1d/{s}-1d-2026-12", "")]
    for k in ks:
        for r in rows(k):
            t = int(r[0]); t = t // 1000000 if t > 1e14 else t // 1000; i = (t - T0) // DAY
            if 0 <= i < ND: X[i] = float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7])
    return X
if what == "bn":
    sy = [p.split("/")[-2] for p in ls("data/spot/monthly/klines/")]; sy = [s for s in sy if s.endswith("USDT")]; print("바이낸스 현물 USDT 종목", len(sy), flush=True)
    with ThreadPoolExecutor(24) as ex:
        for s, X in zip(sy, ex.map(lambda s: klines("data/spot", s), sy)):
            if np.isfinite(X[:, 3]).any(): S[s] = X.astype(np.float64)
if what == "fu":
    sy = [c + "USDT" for c in "BTC ETH XRP SOL BNB DOGE ADA LINK LTC BCH TRX AVAX DOT".split()]
    def one(s):
        X = klines("data/futures/um", s); F = []
        for k in ls(f"data/futures/um/monthly/fundingRate/{s}/", ""): F += [(int(r[0]) // 1000, float(r[2])) for r in rows(k)]
        return X, np.array(sorted(F))
    with ThreadPoolExecutor(8) as ex:
        for s, (X, F) in zip(sy, ex.map(one, sy)): S[s] = X; S[s + "|f"] = F; print(s, np.isfinite(X[:, 3]).sum(), len(F), flush=True)
if what == "bs":
    X = np.full((ND, 5), np.nan); t = T0
    while t < END:
        d = js(f"https://www.bitstamp.net/api/v2/ohlc/btcusd/?step=86400&limit=1000&start={t}", "s", .5); q = d["data"]["ohlc"] if d else []
        for r in q:
            i = (int(r["timestamp"]) - T0) // DAY
            if 0 <= i < ND and float(r["close"]) > 0: X[i] = float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]), float(r["volume"]) * float(r["close"])
        t += 1000 * DAY
    S["BTCUSD"] = X; b = raw("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DEXKOUS"); fx = np.full(ND, np.nan)
    for r in csv.reader(io.StringIO((b or b"").decode())):
        if r and r[0][:2] == "20" and r[1] not in (".", ""):
            i = (calendar.timegm(time.strptime(r[0], "%Y-%m-%d")) - T0) // DAY
            if 0 <= i < ND: fx[i] = float(r[1])
    S["USDKRW"] = fx; print("환율", np.isfinite(fx).sum())
f = {k: time.strftime("%F", time.gmtime(T0 + int(np.where(np.isfinite(x[:, 3]))[0][0]) * (3600 if what == "uph" else DAY))) for k, x in list(S.items()) if x.ndim == 2 and x.shape[1] == 5 and what != "ob" and np.isfinite(x[:, 3]).any()}
print("첫 봉", dict(list(f.items())[:12]), "종목", len(S), "못 받은 것", len(miss), miss[:5]); np.savez_compressed(out, T0=T0, **S)
