"""실전용 매매법 시험 공통. 날짜 i의 봉은 한국 아침 9시에 시작해 다음 날 9시에 끝난다.
비중 W[i]는 어제 봉(i-1)까지만 보고 정하고, i일 시가(아침 9시)에 바꾼다. 빚은 없다(비중 합 1 이하)."""
import glob, time, numpy as np
from numba import njit
T0 = None
def load(d, k):
    global T0
    f = glob.glob(f"{d}/**/{k}.npz", recursive=True)[0]; z = np.load(f); T0 = int(z["T0"]); return {n: z[n] for n in z.files if n != "T0"}
def di(y, m=1, d=1): import calendar; return (calendar.timegm((y, m, d, 0, 0, 0)) - T0) // 86400
def ds(i): return time.strftime("%Y-%m-%d", time.gmtime(T0 + int(i) * 86400))
def fill(x):
    x = x.copy(); i = np.where(np.isfinite(x), np.arange(len(x)).reshape(-1, *[1] * (x.ndim - 1)), 0); np.maximum.accumulate(i, 0, out=i); return np.take_along_axis(x, i, 0)
def roll(x, n, f="mean"):                                    # 마지막 값까지 n개. 모자라면 nan
    from numpy.lib.stride_tricks import sliding_window_view as sw
    o = np.full(x.shape, np.nan)
    if len(x) < n: return o
    w = sw(x, n, 0); o[n - 1:] = getattr(np, f)(w, -1); return o
def lag(x): o = np.full_like(x, np.nan); o[1:] = x[:-1]; return o
def vol(c, n=30): r = np.full_like(c, np.nan); r[1:] = np.log(c[1:] / c[:-1]); return roll(r, n, "std") * 365 ** .5
def sig_ma(c, n): m = roll(c, n); return np.where(np.isfinite(m), (c > m) * 1., 0.)
def sig_mom(c, n): o = np.zeros_like(c); o[n:] = c[n:] > c[:-n]; return o
@njit(cache=True)
def don(c, n):                                               # n일 신고가(종가)면 사고, 지난 n일 고저 가운데를 깨면 판다. 멈춤선은 오르기만 한다
    o = np.zeros(len(c)); on = False; st = 0.
    for i in range(n, len(c)):
        w = c[i - n + 1:i + 1]
        if not np.isfinite(w.sum()): on = False; continue
        hi, lo = w.max(), w.min(); mid = (hi + lo) / 2
        if on:
            if c[i] < st: on = False
            else: st = max(st, mid)
        if not on and c[i] >= hi: on = True; st = mid
        o[i] = on
    return o
ENS = (20, 40, 80, 160)
def ens(c, f=sig_ma, ns=ENS): return np.mean([f(c, n) for n in ns], 0)
@njit(cache=True)
def sim1(O, C, W, cost, band, a, b, carry=0.):               # 한 종목. 하루 끝 평가금액, 거래대금 합, 거래 수
    E = np.ones(b - a); cash, q, turn, nt = 1., 0., 0., 0; cst = 0.
    for i in range(a, b):
        cash *= 1 + carry / 365; eq = cash + q * O[i]; w = W[i]; cur = q * O[i] / eq
        if abs(w - cur) > band or (w == 0 and cur > 0) or (w >= .999 and cur < 1 - band):
            d = w * eq - q * O[i]; fee = abs(d) * cost
            if d > 0 and d + fee > cash: d = cash / (1 + cost); fee = d * cost
            q += d / O[i]; cash -= d + fee; turn += abs(d) / eq; cst += fee / eq; nt += 1
        E[i - a] = cash + q * C[i]
    return E, turn, nt, cst
@njit(cache=True)
def simN(O, C, W, cost, band, a, b, hair):                   # 여러 종목. C가 끊긴 종목은 마지막 값에서 hair만큼 깎아 판 것으로 본다. cost[i,k] 한쪽 비용
    K = O.shape[1]; E = np.ones(b - a); cash = 1.; q = np.zeros(K); last = np.zeros(K); turn = 0.; nt = 0; cst = 0.; EX = np.zeros(b - a)
    for i in range(a, b):
        eq = cash
        for k in range(K):
            if q[k] > 0:
                if np.isfinite(O[i, k]): last[k] = O[i, k]; eq += q[k] * O[i, k]
                else: v = q[k] * last[k] * (1 - hair); cash += v; eq += v; q[k] = 0.; nt += 1
        for pas in (0, 1):                                    # 먼저 팔고 나중에 산다
            for k in range(K):
                if not np.isfinite(O[i, k]): continue
                w = W[i, k]; cur = q[k] * O[i, k] / eq
                if (pas == 0) != (w < cur): continue
                if abs(w - cur) > band or (w == 0 and cur > 0):
                    d = w * eq - q[k] * O[i, k]; c = cost[i, k]
                    if d > 0 and d * (1 + c) > cash: d = cash / (1 + c)
                    if d == 0: continue
                    q[k] += d / O[i, k]; cash -= d + abs(d) * c; turn += abs(d) / eq; cst += abs(d) * c / eq; nt += 1
                    if w == 0: q[k] = 0.
        s = cash
        for k in range(K):
            if q[k] > 0: last[k] = C[i, k] if np.isfinite(C[i, k]) else last[k]; s += q[k] * last[k]
        E[i - a] = s; EX[i - a] = 1 - cash / s
    return E, turn, nt, cst, EX
def under(E):                                                 # 가장 오래 본전(직전 최고)을 못 찾은 날 수
    pk = np.maximum.accumulate(E); best = cur = 0
    for x in E < pk * (1 - 1e-9): cur = cur + 1 if x else 0; best = max(best, cur)
    return best
def stats(E, a=0):
    E0 = np.r_[1., E]; r = E0[1:] / E0[:-1] - 1; y = len(E) / 365.25; pk = np.maximum.accumulate(E0); yr = [int(ds(a + i)[:4]) for i in range(0, len(E))]; yy = {}
    for k in sorted(set(yr)): ix = [i for i, v in enumerate(yr) if v == k]; yy[k] = E0[ix[-1] + 1] / E0[ix[0]] - 1
    return dict(cagr=E0[-1] ** (1 / y) - 1 if E0[-1] > 0 else -1, mdd=(1 - E0 / pk).max(), sh=r.mean() / max(r.std(), 1e-12) * 365 ** .5, uw=under(E0), yr=yy, mult=E0[-1])
def line(nm, E, a, turn=None, nt=None, cst=None, ex=None):
    s = stats(E, a); y = len(E) / 365.25; print(f"  {nm:38s} 해마다 {s['cagr'] * 100:+6.1f}%  최대낙폭 {s['mdd'] * 100:5.1f}%  샤프 {s['sh']:5.2f}  본전 못 찾은 {s['uw'] / 30.4:4.0f}달" + (f"  거래 {nt / y:4.0f}번/년 회전 {turn / y:5.1f} 비용 {cst / y * 100:4.1f}%/년" if nt is not None else "") + (f"  평균비중 {ex * 100:3.0f}%" if ex is not None else "") + "  " + " ".join(f"{str(k)[2:]}:{v * 100:+.0f}" for k, v in s["yr"].items()), flush=True); return s
