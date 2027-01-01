"""[5] 견딜 수 있는 낙폭을 정하면 얼마를 넣을까. 실제 성적을 60일 토막으로 섞어 5년짜리 미래 4,000개를 만든다(앞으로는 수익이 절반이거나 0일 때도).  python3 bt5.py data"""
import sys, numpy as np
from numba import njit, prange
from lib import *
import bt1
a, b, O, C, lc = bt1.P["전체 2017.10~2026"]; K = bt1.cand(lc); rg = np.random.default_rng(7); H = 1826; NB = 4000
idx = np.concatenate([(rg.integers(0, b - a, (NB, H // 60 + 1, 1)) + np.arange(60)) % (b - a)], -1).reshape(NB, -1)[:, :H]
@njit(parallel=True)
def paths(r, idx, s):
    n, h = idx.shape; M = np.empty(n); D = np.empty(n)
    for i in prange(n):
        e = pk = 1.; dd = 0.
        for j in range(h):
            e *= 1 + s * r[idx[i, j]]; pk = max(pk, e); dd = max(dd, 1 - e / pk)
        M[i] = e; D[i] = dd
    return M, D
if __name__ == "__main__":
  for nm in ("그냥 보유", "추세 셋 모두 평균", "추세 셋 평균 x 크기 60%", "추세 셋 평균 x 크기 40%", "추세 셋 평균 x 크기 20%", "공개된 논문 규칙(신고가 아홉 x 크기 25%)"):
      E, *_ = sim1(O, C, np.nan_to_num(K[nm]), bt1.CO, bt1.BAND, a, b); E0 = np.r_[1., E]; r = E0[1:] / E0[:-1] - 1; print(f"\n== {nm}")
      for t, k in (("지난 성적 그대로", 1.), ("수익이 절반이면", .5), ("수익이 0이면", 0.)):
          q = r - (1 - k) * r.mean(); ro = []
          for s in (.1, .2, .3, .4, .5, .6, .8, 1.): M, D = paths(q, idx, s); ro.append((s, np.median(M) ** .2 - 1, np.mean(M < 1), np.median(D), np.quantile(D, .9), D))
          print(f"  {t:10s} " + " | ".join(f"{s:.0%}넣기: 해마다 {g * 100:+.0f}% 5년뒤손실 {l:.0%} 낙폭 중간 {m * 100:.0f} 나쁜10% {q9 * 100:.0f}" for s, g, l, m, q9, _ in ro)); g = np.arange(.02, 1.001, .02)
          big = [max([0] + [s for s in g if np.quantile(paths(q, idx, s)[1], .9) <= X]) for X in (.1, .15, .2, .3, .4, .5)]; print("      5년 동안 낙폭이 이 선을 넘을 확률을 10% 아래로: " + " ".join(f"{X:.0%}→{s:.0%}" for X, s in zip((.1, .15, .2, .3, .4, .5), big)))
