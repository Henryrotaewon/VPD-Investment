"""국내 현물 초단타: 1분봉 1년, 롱만. 앞 60%에서 고르고 뒤 40%에서 확인. python3 spot_an.py DIR
신호는 그 분이 끝난 뒤에 알고, 다음 분부터 처음 체결된 봉의 시가에 사서 T분 뒤 처음 체결된 봉의 시가에 판다. 얇은 거래소의 멈춘 가격으로 사고파는 착시를 줄이려고 '다음 실제 체결가'를 쓴다.
비용: 왕복 수수료(추가 0.05%씩 포함) 빗썸 0.18%, 코인원과 디지털엑스 0.10% + 지금 잰 500만원 왕복의 호가 차이와 밀림(코인별 중간값). 과거 호가는 공개 자료가 없어 지금 값을 1년 내내 같다고 봄."""
import glob, json, sys, warnings
import numpy as np
from numba import njit
warnings.simplefilter("ignore"); D = sys.argv[1]; SP = json.load(open(glob.glob(D + "/**/spread3.json", recursive=True)[0])); FEE = dict(b=.0018, c=.0010, x=.0010); NM = dict(b="빗썸", c="코인원", x="디지털엑스"); N = 365 * 1440
F = {f.split("spot_")[-1][:-4]: np.load(f) for f in sorted(glob.glob(D + "/**/spot_*.npz", recursive=True))}; print("코인", list(F))
@njit
def nxt(X, lim):
    v = np.nan; w = 10 ** 9
    for t in range(len(X) - 1, -1, -1):
        if X[t] == X[t]: v = X[t]; w = t
        elif w - t <= lim: X[t] = v
@njit
def ff(X):
    v = np.nan
    for t in range(len(X)):
        if X[t] == X[t]: v = X[t]
        else: X[t] = v
@njit
def run(sig, P, T, cost):
    o = np.zeros((365, 3)); t = 0; n = len(sig)
    while t < n - T - 2:
        if not sig[t]: t += 1; continue
        a, z = P[t + 1], P[t + 1 + T]
        if a == a and z == z: g = z / a - 1; d = t // 1440; o[d, 0] += g - cost; o[d, 1] += 1; o[d, 2] += g
        t += 1 + T
    return o
def prep(z, v):
    X = z[v]; P = X[:, 0].copy(); nxt(P, 5); C = X[:, 3].copy(); ff(C); H, L = np.where(np.isfinite(X[:, 1]), X[:, 1], C), np.where(np.isfinite(X[:, 2]), X[:, 2], C); return P, np.log(C), H, L, np.nan_to_num(X[:, 4])
ret = lambda l, W: np.concatenate([np.full(W, np.nan), l[W:] - l[:-W]])
def roll(x, W): c = np.concatenate([[0.], np.cumsum(np.nan_to_num(x))]); return np.concatenate([np.full(W - 1, np.nan), (c[W:] - c[:-W]) / W])
TT = (1, 3, 5, 10, 30, 60); R = {}
for c, z in F.items():
    o = z["o"][:, 3].copy(); ff(o); lo = np.log(o)
    for v in "bcx":
        if np.isfinite(z[v][:, 0]).sum() < 3000: continue
        sp = SP.get(f"{v}|{c}", [np.inf] * 3); cost = FEE[v] + (sp[1] if np.isfinite(sp[1]) else .01); P, l, H, L, V = prep(z, v); r1 = np.nan_to_num(ret(l, 1)); sd = np.sqrt(np.maximum(roll(r1 * r1, 240), 1e-8)); av = roll(V, 1440); S = {}
        for W in (1, 3, 5, 15, 60):
            q = ret(l, W); zz = q / (sd * W ** .5)
            for k in (4, 7, 12): S[f"{W}분 급등 {k}σ 따라 사기"] = zz >= k; S[f"{W}분 급락 {k}σ 되돌림 사기"] = zz <= -k
            for k in (.01, .02, .04): S[f"{W}분에 {k * 100:g}% 급등 따라 사기"] = q >= k; S[f"{W}분에 {k * 100:g}% 급락 되돌림 사기"] = q <= -k
        from numpy.lib.stride_tricks import sliding_window_view as sw
        for W in (60, 240):
            hi = np.full(N, np.nan); hi[W:] = sw(H, W).max(1)[:-1]; S[f"{W}분 돌파 거래량5배"] = (np.exp(l) > hi) & (V >= 5 * av)
        dev = l - lo; g = roll(dev, 60) - dev                                                 # 해외보다 평소(지난 1시간)에 견줘 싼 정도
        for k in (.002, .003, .005, .01): S[f"해외보다 {k * 100:g}% 늦게 따라올 때 사기"] = g >= k
        qo = ret(lo, 3)
        for k in (.003, .006, .012): S[f"해외가 3분에 {k * 100:g}% 올랐는데 덜 오름"] = (qo >= k) & (ret(l, 3) < .5 * qo)
        for n, s in S.items():
            for T in TT: R.setdefault((v, f"{n}|{T}분"), {})[c] = run(np.asarray(s), P, T, cost)
    print(c, {NM[v]: f"비용 {(FEE[v] + SP.get(f'{v}|{c}', [0, np.inf])[1]) * 100:.2f}%" for v in "bcx"}, flush=True)
def st(X):
    n = X[:, 1].sum()
    if n < 20: return n, np.nan, np.nan, np.nan
    m = X[:, 0].sum() / n; return n, X[:, 2].sum() / n * 1e4, m * 1e4, np.sqrt(((X[:, 0] - m * X[:, 1]) ** 2).sum()) / n * 1e4
for v in "bcx":
    days = np.zeros(365)
    for (a, n), d in R.items():
        if a == v: days += sum(x[:, 1] for x in d.values())
    k = np.where(days > 0)[0]
    if not len(k): print(NM[v], "자료 없음"); continue
    d0, d1 = k[0], k[-1] + 1; cut = d0 + int((d1 - d0) * .6); L = []
    for (a, n), d in R.items():
        if a == v:
            X = sum(d.values()); p, q = st(X[d0:cut]), st(X[cut:d1]); L.append((n, p, q, sum(1 for x in d.values() if x[:, 1].sum() >= 5 and x[:, 0].sum() > 0), len(d)))
    ok = [x for x in L if min(x[1][0], x[2][0]) >= 20]; p = [x for x in ok if x[1][2] > 0]; s2 = [x for x in p if x[1][2] > 2 * x[1][3]]
    print(f"\n### {NM[v]}: {d1 - d0}일(앞 {cut - d0}일, 뒤 {d1 - cut}일), 신호 {len(L)}개 중 두 기간 20번 넘는 것 {len(ok)}개. 앞 순이익 플러스 {len(p)}개, 그중 뒤에서도 {sum(x[2][2] > 0 for x in p)}개 | 앞에서 오차 2배 넘게 {len(s2)}개, 그중 뒤에서도 플러스 {sum(x[2][2] > 0 for x in s2)}개, 뒤에서도 2배 넘게 {sum(x[2][2] > 2 * x[2][3] for x in s2)}개")
    for t, xs in (("앞 기간 순이익 큰 25개", sorted(ok, key=lambda x: -x[1][2])[:25]), ("앞 기간 t값 큰 15개", sorted(ok, key=lambda x: -x[1][2] / x[1][3])[:15])):
        print("  " + t)
        for n, a, b, pos, m in xs: print(f"    {n:40s} | 앞 {a[0] / (cut - d0):6.2f}번/일 총 {a[1]:+7.1f} 순 {a[2]:+7.1f}±{a[3]:.1f} | 뒤 {b[0] / (d1 - cut):6.2f}번/일 총 {b[1]:+7.1f} 순 {b[2]:+7.1f}±{b[3]:.1f} | 플러스인 코인 {pos}/{m}")
