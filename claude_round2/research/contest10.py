"""10차: 더 빠르고 활발한 진입. 짧은 추세, 돌파, 거래량 급증, 1시간 급등락을 5·15·60분마다 보고, 비트코인과 같은 방향만 / 양쪽 모두, 손절 폭 세 가지로 시험한다. 2027-01-01.
계산(비용, 배율 한도, OKX 유지증거금, 청산)은 9차와 같고, 어느 코인을 언제 들어가는지만 바꾼다. 신호는 들어가기 직전까지 닫힌 5분봉만 쓴다.
많이 시험하므로 앞 60%에서만 고르고 뒤 40%는 확인에만 쓴다. 고른 것만 156시간 남은 상황, 비용 두 배, 5분 늦음, 무작위 방향으로 다시 본다.
실행: contest10.py 자료폴더
"""
from pathlib import Path
import numpy as np, warnings
from numba import njit, prange
warnings.simplefilter("ignore")
src = (Path(__file__).parent / "contest9.py").read_text(encoding="utf-8").split('RUNS = [')[0]
src = src.replace('SUB = [', 'SUB = PICK + [', 1).replace('("if q == 0 and b % 12 == 0 or (q == 0 and b == b0):", "if q == 0 and (b % 12 == dl or b == b0):"), ("j = -1; bs = thr\\n", "j = -1; bs = thr if b - last < X[1] * 12 else X[0]\\n"),', '')
PICK = [("if q == 0 and b % 12 == 0 or (q == 0 and b == b0):", "if q == 0 and (b % int(X[5]) == dl or b == b0):"),
        ("j = -1; bs = thr\n            for x in range(S.shape[1]):\n                if OK[h, x] and abs(S[h, x]) >= bs and TI[x, 0, 0] > 0: j = x; bs = abs(S[h, x])\n", "j = int(S[b - dl, 0]) if abs(S[b - dl, 1]) >= thr else -1\n"),
        ("s = 1. if S[h, j] > 0 else -1.;", "s = 1. if S[b - dl, 1] > 0 else -1.;")]
exec(compile(src, "contest9", "exec"))
O, H, L, C, QV = (G[x] for x in ("O", "H", "L", "C", "QV")); N, J = C.shape
BASE = (rank < 20) & (q24 >= 2e7) & np.isfinite(v) & (TI[:, 0, 1] >= 50) & G["INB"] & (TI[:, 0, 0] > 0)
HB = np.clip(np.arange(N) // 12 - 1, 0, None); LC = np.log(C)                         # 5분봉 b에 들어갈 때 쓰는 마지막 닫힌 1시간봉
def z(n):                                                                            # n시간 수익률 / 변동성. b 직전 봉까지
    k = int(n * 12); out = np.full((N, J), np.nan, np.float32); out[k + 1:] = LC[k:-1] - LC[:-k - 1]; return out / (v[HB] * n ** .5).astype(np.float32)
Z = {n: z(n) for n in (1, 3, 6, 12, 24, 72)}; B24 = np.zeros(N); B24[289:] = LC[288:-1, 0] - LC[:-289, 0]; B24 = np.nan_to_num(B24)
cq = np.vstack([np.zeros((1, J)), np.cumsum(np.nan_to_num(QV), 0, dtype=np.float64)]); v1 = np.zeros((N, J), np.float32); v1[12:] = (cq[12:-1] - cq[:-13]) ; v1 = (v1 / (q24[HB] / 24 + 1)).astype(np.float32)
@njit(parallel=True)
def ext(X, n, hi):                                                                   # b-1 봉을 뺀, 그 앞 n봉의 최고/최저
    out = np.full(X.shape, np.nan, np.float32)
    for j in prange(X.shape[1]):
        for b in range(n + 1, X.shape[0]):
            m = -1e30 if hi else 1e30
            for i in range(b - 1 - n, b - 1):
                y = X[i, j]
                if y == y: m = max(m, y) if hi else min(m, y)
            out[b, j] = m
    return out
PC = np.vstack([np.full((1, J), np.nan, np.float32), C[:-1]])
def brk(n): up_, dn = PC > ext(H, n * 12, True), PC < ext(L, n * 12, False); return np.where(up_, 1., np.where(dn, -1., 0.)).astype(np.float32) * np.minimum(v1, 20)
trend = lambda a, b: np.where(Z[a] * Z[b] > 0, .5 * (Z[a] + Z[b]), 0).astype(np.float32)
@njit(parallel=True)
def best(Q, BASE, HB, B24, both):
    out = np.zeros((Q.shape[0], 2)); out[:, 0] = -1
    for b in prange(Q.shape[0]):
        m = 0.
        for x in range(Q.shape[1]):
            y = Q[b, x]
            if BASE[HB[b], x] and abs(y) > m and (both or y * B24[b] > 0): m = abs(y); out[b, 0] = x; out[b, 1] = y
    return out
SIGS = {"추세24/72": (lambda: trend(24, 72), (0., .5, 1., 1.5, 2.)), "추세12/72": (lambda: trend(12, 72), (.5, 1., 1.5, 2.)), "추세6/24": (lambda: trend(6, 24), (.5, 1., 1.5, 2.)), "추세3/12": (lambda: trend(3, 12), (.5, 1., 1.5, 2.)), "추세1/6": (lambda: trend(1, 6), (.5, 1., 1.5, 2.)),
        "24h돌파+거래량": (lambda: brk(24), (1., 2., 4.)), "6h돌파+거래량": (lambda: brk(6), (1., 2., 4.)), "거래량급증1h": (lambda: np.where(abs(Z[1]) >= 1, np.sign(Z[1]) * np.minimum(v1, 20), 0), (3., 5., 8.)), "1h급등락": (lambda: Z[1], (2., 3., 4.))}
PK = {(nm, both): best(np.nan_to_num(f()).astype(np.float32), BASE, HB, B24, both) for nm, (f, _) in SIGS.items() for both in (False, True)}; print("신호 준비 끝", flush=True)
NOW = dict(first=0, hrs=156, start=4982623 / 5e6)
def one(sig, both, thr, scan, k, cost=1, delay=0, first=3, hrs=168, start=None, flip=None):
    g = W[cost]; P = PK[sig, both]; thr = max(thr, 1e-6)
    if flip is not None: P = P.copy(); P[:, 1] *= np.random.default_rng(flip).choice([-1., 1.], N)
    X = np.array([0., 999., delay, first + delay, 0., scan // 5]); return g["many"](starts, *(g[x] for x in "OHLC"), P, OK, q24, DV, TI, thr, X, 0., .65, k, 0., .5, True, 2., hrs, g["START"] if start is None else start)
goal = lambda w: (w >= 2 - 1e-9).astype(float); dead = lambda w: (w < .05).astype(float)
def cell(w, m): return "%4.1f %4.1f %4.1f %.2f" % (goal(w)[m].mean() * 100, dead(w)[m].mean() * 100, (w[m] < .5).mean() * 100, np.median(w[m]))
def line(nm, x, base, M=ALL):
    w = x[:, 0]; d, k = goal(w) - goal(base), dead(w) - dead(base); t = " ".join("%+5.1f±%.1f" % (d[m].mean() * 100, se(d, m)) for m in (A & M, B & M, M))
    print(f"  {nm:38s} | 앞 {cell(w, A & M)} | 뒤 {cell(w, B & M)} | 거래 {x[M, 1].mean():5.1f} 보유 {x[M, 2].mean() * 100:3.0f}% | 1천만 차이 앞·뒤·전체 {t} | 탈락 차이 {k[M].mean() * 100:+4.1f}±{se(k, M):.1f}", flush=True)
name = lambda s: f"{s[0]} {'양쪽' if s[1] else 'BTC방향'} {s[2]:g} {s[3]}분 손절{s[4]:g}"
NOWSET = ("추세24/72", False, 1.5, 60, 1.5); ALLS = [(nm, both, t, scan, k) for nm, (_, ts) in SIGS.items() for both in (False, True) for t in ts for scan in (60, 15, 5) for k in (1.5, 1., .5)]
R = {s: one(*s) for s in ALLS}; base = R[NOWSET][:, 0]; top = sorted(ALLS, key=lambda s: -goal(R[s][:, 0])[A].mean())
print(f"\n시험한 설정 {len(ALLS)}개 (지금 설정 포함). 칸: 1천만% 탈락% 반토막% 중간값(배)"); line("지금 " + name(NOWSET), R[NOWSET], base)
ga = np.array([goal(R[s][:, 0])[A].mean() * 100 for s in ALLS]); gb = np.array([goal(R[s][:, 0])[B].mean() * 100 for s in ALLS]); print(f"앞과 뒤 도달 확률의 상관 {np.corrcoef(ga, gb)[0, 1]:.2f} | 앞에서 좋았던 20개의 뒤 평균 {np.mean([goal(R[s][:, 0])[B].mean() for s in top[:20]]) * 100:.1f} 전체 평균 {gb.mean():.1f}")
print("\n[1] 앞 60%에서 도달 확률이 높은 30개"); [line(name(s), R[s], base) for s in top[:30]]
print("\n[2] 신호마다 앞 60%에서 가장 나은 것 (양쪽/BTC방향 따로)"); BEST = [next(s for s in top if s[0] == nm and s[1] == both) for nm in SIGS for both in (False, True)]; [line(name(s), R[s], base) for s in BEST]
def avg(f): x = [s for s in ALLS if f(s)]; return " ".join("%.1f" % (np.mean([goal(R[s][:, 0])[m].mean() for s in x]) * 100) for m in (A, B)) + " 거래 %.1f 보유 %.0f%% 탈락 %.1f" % (np.mean([R[s][:, 1].mean() for s in x]), np.mean([R[s][:, 2].mean() for s in x]) * 100, np.mean([dead(R[s][:, 0]).mean() for s in x]) * 100)
print("\n[3] 한 가지만 바꿀 때의 평균 (앞 뒤 도달%)"); [print("  ", lab, avg(f)) for lab, f in [(nm, lambda s, nm=nm: s[0] == nm) for nm in SIGS] + [("BTC방향", lambda s: not s[1]), ("양쪽", lambda s: s[1])] + [(f"{q}분마다", lambda s, q=q: s[3] == q) for q in (60, 15, 5)] + [(f"손절 {q}", lambda s, q=q: s[4] == q) for q in (1.5, 1., .5)]]
active = sorted((s for s in ALLS if goal(R[s][:, 0])[A].mean() * 100 >= goal(base)[A].mean() * 100 - 2 and R[s][:, 1].mean() >= 1.3 * R[NOWSET][:, 1].mean()), key=lambda s: -R[s][:, 1].mean())[:10]
print("\n[4] 앞 60%에서 지금보다 2%p 넘게 나쁘지 않고 거래가 30% 넘게 많은 것, 거래 많은 순"); [line(name(s), R[s], base) for s in active]
SHORT = list(dict.fromkeys([NOWSET] + [("추세24/72", False, t, sc, 1.5) for t in (1., .5, 0.) for sc in (60, 15)] + [("추세24/72", True, t, 60, 1.5) for t in (1.5, .5)] + top[:8] + active[:6]))
for ti, q, M in (("[5] 현금으로 156시간 남음", NOW, ALL), ("[6] 156시간, 지난 10번의 정각에 1.5 신호가 없었던 때만", NOW, quiet), ("[7] 비용 두 배, 일주일", dict(cost=2), ALL), ("[8] 진입 5분 늦음, 일주일", dict(delay=1), ALL)):
    print("\n" + ti); b0 = one(*NOWSET, **q)[:, 0]; [line(name(s), one(*s, **q), b0, M) for s in SHORT]
print("\n[9] 방향을 무작위로 (8번 평균)과 지금 신호의 차이")
for s in SHORT: r = np.mean([goal(one(*s, flip=i)[:, 0]) for i in range(8)], 0); d = goal(R[s][:, 0]) - r; print(f"  {name(s):38s} | 무작위 {r.mean() * 100:.1f} 신호 {goal(R[s][:, 0]).mean() * 100:.1f} 차이 {d.mean() * 100:+.1f}±{se(d, ALL):.1f} 앞 {d[A].mean() * 100:+.1f} 뒤 {d[B].mean() * 100:+.1f}", flush=True)
print("\n[10] 현물처럼 배율 1배, 롱만 (해외 현물이라고 볼 때, 같은 비용)"); g = W[1]
for s in (NOWSET, ("추세6/24", True, 1., 15, 1.5), ("24h돌파+거래량", True, 2., 5, 1.5), ("1h급등락", True, 3., 5, 1.5)):
    P = PK[s[0], s[1]].copy(); P[P[:, 1] < 0, 1] = 0; x = g["many"](starts, *(g[q] for q in "OHLC"), P, OK, q24, DV, TI, s[2], np.array([0., 999., 0, 3, 0., s[3] // 5]), 1., .65, s[4], 0., .5, True, 2., 168, g["START"]); line("1배 롱만 " + name(s), x, base)
print("\n[11] 시험한 전부: 신호, 방향, 문턱, 분, 손절 | 앞 1천만 탈락 | 뒤 1천만 탈락 | 거래 보유")
for s in ALLS: w = R[s][:, 0]; print("  ", name(s), "| %.1f %.1f | %.1f %.1f | %.1f %.0f%%" % (goal(w)[A].mean() * 100, dead(w)[A].mean() * 100, goal(w)[B].mean() * 100, dead(w)[B].mean() * 100, R[s][:, 1].mean(), R[s][:, 2].mean() * 100))
