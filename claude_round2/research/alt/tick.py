"""초 단위 초단타 시험 1단계. OKX 무기한의 공개 체결 자료 1년을 1초로 줄이고, 신호마다 날짜별 순이익 합과 횟수를 낸다. python3 tick.py COIN OUT [BTC파일]
신호는 그 초가 끝난 뒤에 알고, 2초 뒤의 첫 매수 체결가(=매도호가)에 사서 T초 뒤 첫 매도 체결가(=매수호가)에 판다. 숏은 반대. 그래서 호가 차이가 들어 있다.
비용: 왕복 0.2% + 밀림 0.02%. 크기에 따른 추가 밀림과 펀딩비는 넣지 않음. 한 코인에서 한 번에 하나만."""
import io, json, sys, time, urllib.request, zipfile
from concurrent.futures import ThreadPoolExecutor
import numpy as np, pyarrow.csv as pc
from numba import njit
coin, out = sys.argv[1], sys.argv[2]; DAYS = 365; T0 = 1798675200 - DAYS * 86400; N = DAYS * 86400; COST = .0022      # 2025-12-31 ~ 2026-12-30 (UTC)
def day(i):
    d = time.strftime("%Y-%m-%d", time.gmtime(T0 + i * 86400)); u = f"https://static.okx.com/cdn/okex/traderecords/trades/daily/{d.replace('-', '')}/{coin}-USDT-SWAP-trades-{d}.zip"
    for k in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0"}), timeout=90) as r: b = r.read()
            z = zipfile.ZipFile(io.BytesIO(b)); t = pc.read_csv(io.BytesIO(z.read(z.namelist()[0]))); return i, t["created_time"].to_numpy().astype(np.int64), t["price"].to_numpy().astype(np.float64), t["size"].to_numpy().astype(np.float64), np.array(t["side"].to_numpy(zero_copy_only=False) == "buy")
        except urllib.error.HTTPError as e:
            if e.code == 404: return i, None, None, None, None
        except Exception as e: err = e
        time.sleep(2 + k)
    print("못 받음", d, flush=True); return i, None, None, None, None
LP = np.full(N, np.nan, np.float32); A = LP.copy(); B_ = LP.copy(); VB = np.zeros(N, np.float32); VS = np.zeros(N, np.float32); t00 = time.time(); got = 0
@njit
def fill(ms, px, sz, buy, t0, LP, A, B_, VB, VS):
    for k in range(len(ms)):
        s = ms[k] // 1000 - t0
        if s < 0 or s >= len(LP): continue
        LP[s] = px[k]
        if buy[k]:
            VB[s] += sz[k] * px[k]
            if A[s] != A[s]: A[s] = px[k]
        else:
            VS[s] += sz[k] * px[k]
            if B_[s] != B_[s]: B_[s] = px[k]
with ThreadPoolExecutor(4) as ex:
    for a in range(0, DAYS, 8):
        for i, ms, px, sz, buy in ex.map(day, range(a, min(a + 8, DAYS))):
            if ms is not None:
                o = np.argsort(ms, kind="stable"); fill(ms[o], px[o], sz[o], buy[o], T0, LP, A, B_, VB, VS); got += 1
print(coin, "받은 날", got, f"{time.time() - t00:.0f}s", flush=True)
@njit
def nxt(X, lim):                                                                     # t 이후 lim초 안의 첫 체결가
    v = np.float32(np.nan); w = 10 ** 9
    for t in range(len(X) - 1, -1, -1):
        if X[t] == X[t]: v = X[t]; w = t
        elif w - t <= lim: X[t] = v
@njit
def ff(X):
    v = np.float32(np.nan)
    for t in range(len(X)):
        if X[t] == X[t]: v = X[t]
        else: X[t] = v
nxt(A, 30); nxt(B_, 30); ff(LP); L = np.log(LP)
m = L[59::60].astype(np.float64); r = np.diff(m, prepend=np.nan); r = np.nan_to_num(r); c1, c2 = np.cumsum(r), np.cumsum(r * r); K = 240; sd = np.full(len(m), np.nan); sd[K:] = np.sqrt(np.maximum((c2[K:] - c2[:-K]) / K - ((c1[K:] - c1[:-K]) / K) ** 2, 1e-12)); sd = np.maximum(sd, 2e-4)
SD = np.full(N, np.nan, np.float32); SD[60:] = np.repeat(sd, 60)[:-60]                # 지난 4시간의 1분 변동성, 직전에 끝난 분까지
V = VB + VS; cv, cb = np.concatenate([[0.], np.cumsum(V, dtype=np.float64)]), np.concatenate([[0.], np.cumsum(VB, dtype=np.float64)]); AV = np.zeros(N, np.float32); AV[86400:] = (cv[86400:-1] - cv[:-86401]) / 86400
ret = lambda X, W: np.concatenate([np.full(W, np.nan, np.float32), X[W:] - X[:-W]])
win = lambda c, W: np.concatenate([np.zeros(W - 1), c[W:] - c[:-W]])
@njit
def run(sig, A, B_, T, cost, nd):
    o = np.zeros((nd, 3)); t = 0; n = len(sig)
    while t < n - T - 40:
        s = sig[t]
        if s == 0: t += 1; continue
        e = t + 2; x = e + T; a = A[e] if s > 0 else B_[e]; z = B_[x] if s > 0 else A[x]
        if a == a and z == z and a > 0:
            g = s * (z / a - 1); d = t // 86400; o[d, 0] += g; o[d, 1] += 1; o[d, 2] += g > cost
        t = x
    return o
TT = (5, 10, 30, 60, 180, 600, 1800); R = {}
def go(name, sig, TS=TT):
    for s, nm in ((1, "따라감"), (-1, "되돌림")):
        for T in TS: R[f"{name}|{T}|{nm}"] = run((sig * s).astype(np.int8), A, B_, T, COST, DAYS)
for W in (5, 15, 60, 300):
    q = ret(L, W); zz = q / (SD * (W / 60) ** .5); big = win(cv, W) >= 5 * AV * W
    for k in (5, 8, 12, 20):
        s = np.where(np.abs(zz) >= k, np.sign(q), 0); s[~np.isfinite(zz)] = 0; go(f"{W}초 급등락 {k}σ", s)
        if k in (5, 12): go(f"{W}초 급등락 {k}σ 거래량5배", np.where(big, s, 0))
    for k in (.01, .02, .04):
        s = np.where(np.abs(q) >= k, np.sign(q), 0); go(f"{W}초에 {k * 100:g}% 급등락", np.nan_to_num(s))
for W in (10, 60, 300):
    v, b = win(cv, W), win(cb, W); im = np.where(v > 0, 2 * b / np.maximum(v, 1e-9) - 1, 0)
    for k in (5, 20): go(f"{W}초 한쪽 체결 거래량{k}배", np.where((v >= k * AV * W) & (AV > 0) & (np.abs(im) >= .6), np.sign(im), 0))
if len(sys.argv) > 3 and coin != "BTC":
    z = np.load(sys.argv[3]); LB, SB = z["L"], z["SD"]
    for W in (3, 10, 30):
        q = ret(LB, W); own = ret(L, W); zz = np.nan_to_num(q / (SB * (W / 60) ** .5))
        for k in (6, 10, 15): go(f"비트코인이 {W}초에 {k}σ, 이 코인은 덜 움직임", np.where((np.abs(zz) >= k) & (np.sign(q) * own < .3 * np.abs(q)), np.sign(q), 0), (5, 10, 30, 60, 180))
if coin == "BTC": np.savez_compressed("btc.npz", L=L, SD=SD)
sp = np.nanmedian((A / B_ - 1)[::97]); np.savez_compressed(out, names=json.dumps(list(R)), R=np.stack(list(R.values())).astype(np.float32), spread=sp); print(coin, "신호", len(R), f"호가 차이 중간값 {sp * 1e4:.2f}bp {time.time() - t00:.0f}s")
