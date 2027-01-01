"""10차~12차가 같이 쓰는 준비: 9차의 계산에 5분봉 신호 배열을 넣는다. contest10.py의 앞부분과 같다."""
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
