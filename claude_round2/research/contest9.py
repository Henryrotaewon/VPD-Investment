"""9차: 진입 점수 문턱(min_score 1.5)을 낮추면 1,000만원 도달 확률이 오르는지. 2027-01-01, 본선 1라운드 중 (봇이 시작부터 현금).
지금 봇의 설정 그대로(추세24/72, BTC 방향, 위험 65%, 손절 1.5, 이익 확정 없음, 상위 20, 두 한도 중 낮은 배율, OKX 공식 유지증거금)이고 문턱만 바꾼다.
- 낮은 문턱 6개와, 포지션 없이 12/24/48시간이 지난 뒤에만 1.0/0.5/0으로 낮추는 9개. 모두 15개를 시험한다.
- 같은 시작점끼리 뺀 차이와 2주 덩어리 붓스트랩 표준오차. 앞 60%와 뒤 40%를 따로 본다.
- [가] 일주일 전체, [나] 지금처럼 증거금을 이미 옮긴 현금으로 156시간(6.5일)이 남았을 때, [다] 그중 지난 10번의 정각에 1.5를 넘은 코인이 없었던 시작점만.
- [라] 비용 두 배, [마] 진입 5분 늦음, [바] 방향을 무작위로 바꿨을 때(기다림의 효과와 방향을 맞히는 효과를 가르려고).
실행: contest9.py 자료폴더 (GitHub Actions의 claude-round2-research.yml, OKX 구간표 조회가 필요)
"""
from pathlib import Path
import numpy as np
S5 = (Path(__file__).parent / "contest5.py").read_text(encoding="utf-8").split('a = show(world(')[0]
S5 = S5.replace("max(b, TB[j, k, 2])", "b"); g5 = {"__name__": "w5", "__file__": __file__}; exec(compile(S5, "w5", "exec"), g5)
# X = [낮춘 문턱, 몇 시간 뒤에 낮출지, 진입 지연(5분봉), 시작 뒤 첫 진입까지(5분봉), 이미 지난 빈 시간]
SUB = [("TI, thr, lev", "TI, thr, X, lev"), ("h0 * 12 + 6", "h0 * 12 + int(X[3])"), ("    vol = 1e8\n", "    vol = 1e8; last = b0 - X[4] * 12.; dl = int(X[2])\n"),
       ("if q == 0 and b % 12 == 0 or (q == 0 and b == b0):", "if q == 0 and (b % 12 == dl or b == b0):"), ("j = -1; bs = thr\n", "j = -1; bs = thr if b - last < X[1] * 12 else X[0]\n"),
       ("        if q == 0: continue\n        held", "        if q == 0: continue\n        last = b; held")]
COST = [("FEE = .001;", "FEE = .002;"), ("return min(.02, 3e-4 + 8e-4 *", "return min(.04, 6e-4 + 16e-4 *")]
W = {1: g5["world"](*g5["NEW"], *SUB)}; W[2] = g5["world"](*g5["NEW"], *SUB, *COST); G = W[1]; W[2]["TI"][:] = G["TI"]      # 구간표는 한 번 읽은 것을 같이 씀
rank, q24, v, DV, TI, btc24, NH = (G[x] for x in ("rank", "q24", "v", "DV", "TI", "btc24", "NH")); S = G["SIG"]["추세24/72"]
OK = (rank < 20) & (q24 >= 2e7) & np.isfinite(v) & (TI[:, 0, 1] >= 50) & G["INB"] & (np.sign(S) == np.sign(btc24)[:, None]) & (TI[:, 0, 0] > 0)
STEP = 2; starts = np.arange(120, NH - 168, STEP); CUT = int(NH * .6); A = starts + 168 <= CUT; B = starts >= CUT; ALL = np.ones(len(starts), bool); BL = 336 // STEP; rng = np.random.default_rng(9)
hit = np.where(OK, abs(S), 0).max(1); up = hit >= 1.5; quiet = np.array([not up[h - 11:h - 1].any() for h in starts])
IX = rng.integers(0, len(starts) - BL, (500, len(starts) // BL))[:, :, None] + np.arange(BL); IX = IX.reshape(500, -1)
def se(x, m): a, n = (x * m)[IX].sum(1), m[IX].sum(1); k = n > 0; return (a[k] / n[k]).std() * 100      # 시간축 전체에서 2주 덩어리를 뽑고 그 안의 해당 시작점만 평균
RUNS = [("문턱 1.5 (지금)", 1.5, 0., 999.)] + [(f"문턱 {t:g}" if t else "문턱 없음", t, 0., 999.) for t in (1.25, 1., .75, .5, .25, 0.)] + [(f"{h}시간 비면 {t:g}", 1.5, t, float(h)) for h in (12, 24, 48) for t in (1., .5, 0.)]
def one(thr, low, wait, cost=1, delay=0, first=3, idle=0., hrs=168, sig=S, start=None):
    g = W[cost]; X = np.array([low, wait, delay, first + delay, idle]); return g["many"](starts, *(g[x] for x in "OHLC"), sig, OK, q24, DV, TI, thr, X, 0., .65, 1.5, 0., .5, True, 2., hrs, g["START"] if start is None else start)
goal = lambda w: (w >= 2 - 1e-9).astype(float); dead = lambda w: (w < .05).astype(float)
def table(title, M, runs=RUNS, **q):
    print(f"\n{title}\n  시작점 앞 {(A & M).sum()} 뒤 {(B & M).sum()} | 칸: 1천만% 탈락% 반토막% 중간값(배) | 차이는 1.5와 같은 시작점끼리, %p", flush=True); base = None
    for nm, thr, low, wait in runs:
        x = one(thr, low, wait, **q); w = x[:, 0]; base = w if base is None else base; d, k = goal(w) - goal(base), dead(w) - dead(base); c = []
        for m in (A & M, B & M): c.append("%4.1f %4.1f %4.1f %.2f" % (goal(w)[m].mean() * 100, dead(w)[m].mean() * 100, (w[m] < .5).mean() * 100, np.median(w[m])))
        t = " ".join("%+5.1f±%.1f" % (d[m].mean() * 100, se(d, m)) for m in (A & M, B & M, M)); y = "%+4.1f±%.1f" % (k[M].mean() * 100, se(k, M))
        print(f"  {nm:14s} | 앞 {c[0]} | 뒤 {c[1]} | 거래 {x[M, 1].mean():4.1f} 보유 {x[M, 2].mean() * 100:3.0f}% 안 들어감 {(x[M, 1] == 0).mean() * 100:3.1f}% | 1천만 차이 앞·뒤·전체 {t} | 탈락 차이 {y}", flush=True)
print("시험한 설정:", len(RUNS) - 1, "| 1.5를 넘는 코인이 있는 정각", f"{up.mean():.0%}", "| 10번 잇달아 없는 시작점", f"{quiet.mean():.0%}", "| 문턱별 진입 가능한 정각", {t: f"{(hit >= max(t, 1e-9)).mean():.0%}" for t in (1.5, 1.25, 1., .75, .5, .25, 0.)})
NOW = dict(first=0, hrs=156, start=4982623 / 5e6)
table("[가] 일주일 전체", ALL); table("[나] 현금으로 156시간 남음", ALL, idle=10., **NOW); table("[다] 156시간 남음, 지난 10번의 정각에 신호가 없었던 때만", quiet, idle=10., **NOW)
table("[라-1] 비용 두 배, 일주일", ALL, cost=2); table("[라-2] 비용 두 배, 156시간·신호 없던 때만", quiet, cost=2, idle=10., **NOW)
table("[마-1] 진입 5분 늦음, 일주일", ALL, delay=1); table("[마-2] 진입 5분 늦음, 156시간·신호 없던 때만", quiet, delay=1, idle=10., **NOW)
print("\n[바] 방향을 무작위로 바꿈 (들어가는 코인과 시각은 같은 기준, 8번 평균). 1천만% / 지금 신호와의 차이")
for nm, thr, low, wait in [RUNS[0], RUNS[2], RUNS[4], RUNS[6]]:
    r = [goal(one(thr, low, wait, sig=S * np.random.default_rng(s).choice([-1., 1.], S.shape))[:, 0]) for s in range(8)]; w = goal(one(thr, low, wait)[:, 0]); m = np.mean(r, 0)
    print(f"  {nm:14s} | 무작위 {m.mean() * 100:.1f} (범위 {min(x.mean() for x in r) * 100:.1f}~{max(x.mean() for x in r) * 100:.1f}) 신호 {w.mean() * 100:.1f} 차이 {(w - m).mean() * 100:+.1f}±{se(w - m, ALL):.1f} | 앞 {(w - m)[A].mean() * 100:+.1f} 뒤 {(w - m)[B].mean() * 100:+.1f}")
