"""11차: 라운드 내내 현금인 일이 없게, 오래 비면 진입 조건을 스스로 낮추는 장치. 지금 기준(문턱 1.0)에서 몇 시간 뒤에 얼마로 낮출지 고른다. 2027-01-01.
실제 봇은 호가가 얇은 코인을 더 거른다. 과거 호가가 없으므로, 코인마다 하루 단위로 무작위로 거르는 경우(절반, 80%. BTC·ETH·SOL은 빼고)를 따로 본다.
실행: contest11.py 자료폴더
"""
from pathlib import Path
L0 = (Path(__file__).parent / "fastlib.py").read_text(encoding="utf-8")
# S = [지금 방향의 코인, 점수, BTC 방향을 안 볼 때의 코인, 점수]. X = [낮춘 문턱, 낮출 때까지(시간), 지연, 첫 진입, 이미 빈 시간, 보는 간격, BTC 방향을 버릴 때까지(시간)]
L0 = L0.replace('"j = int(S[b - dl, 0]) if abs(S[b - dl, 1]) >= thr else -1\\n"', '"u = (b - last) / 12.; a = 2 if u >= X[6] else 0; y = S[b - dl, a + 1]; j = int(S[b - dl, a]) if abs(y) >= (thr if u < X[1] else X[0]) else -1\\n"').replace('"s = 1. if S[b - dl, 1] > 0 else -1.;"', '"s = 1. if y > 0 else -1.;"')
L0 = L0.replace('PICK = [', 'PICK = [("nt, held / (b1 - b0)", "nt + mi * 1e-5, held / (b1 - b0)"), ("took = False; hasfl = False; i = -1; nt = 0;", "took = False; hasfl = False; i = -1; nt = 0; mi = 0.;"), ("        h = b // 12 - 1\\n", "        h = b // 12 - 1\\n        if q == 0: mi = max(mi, (b - last) // 12)\\n"), ', 1)
exec(compile(L0, "fastlib", "exec"))
T = np.nan_to_num(trend(24, 72)).astype(np.float32); MAJ = np.array([n.split("-")[0] in ("BTC", "ETH", "SOL") for n in G["names"]])
def arr(p, seed=0):
    B_ = BASE
    if p: day = np.arange(NH) // 24; thin = np.random.default_rng(seed).random((day[-1] + 1, J)) < p; thin[:, MAJ] = False; B_ = BASE & ~thin[day]
    return np.hstack([best(T, B_, HB, B24, False), best(T, B_, HB, B24, True)])
NOW = dict(first=0, hrs=156, start=4982623 / 5e6)
def one(P, thr, low, H, H2, cost=1, delay=0, first=3, hrs=168, start=None, idle=0.):
    g = W[cost]; X = np.array([max(low, 1e-6), H, delay, first + delay, idle, 12., H2]); x = g["many"](starts, *(g[q] for q in "OHLC"), P, OK, q24, DV, TI, thr, X, 0., .65, 1.5, 0., .5, True, 2., hrs, g["START"] if start is None else start)
    n = np.floor(x[:, 1]); return np.c_[x[:, 0], n, x[:, 2], np.round((x[:, 1] - n) * 1e5)]
goal = lambda w: (w >= 2 - 1e-9).astype(float); dead = lambda w: (w < .05).astype(float)
cell = lambda w, m: "%4.1f %4.1f %4.1f %.2f" % (goal(w)[m].mean() * 100, dead(w)[m].mean() * 100, (w[m] < .5).mean() * 100, np.median(w[m]))
NO = 9999.; RUNS = [("문턱 1.0 (지금)", 1., 1., NO, NO)] + [(f"{h}시간 비면 {t:g}", 1., t, float(h), NO) for h in (6, 12, 24, 36, 48) for t in (.5, 0.)] + [(f"{h}시간 비면 0, {k}시간 비면 양쪽", 1., 0., float(h), float(k)) for h, k in ((6, 12), (12, 24), (24, 36), (24, 48))] + [(f"{h}시간 비면 바로 양쪽 0", 1., 0., float(h), float(h)) for h in (12, 24)]
def table(title, P, M=ALL, runs=RUNS, **q):
    print(f"\n{title}\n  칸: 1천만% 탈락% 반토막% 중간값(배). 차이는 지금과 같은 시작점끼리 %p", flush=True); base = None
    for nm, *a in runs:
        x = one(P, *a, **q); w = x[:, 0]; base = w if base is None else base; d, k = goal(w) - goal(base), dead(w) - dead(base); t = " ".join("%+5.1f±%.1f" % (d[m].mean() * 100, se(d, m)) for m in (A & M, B & M, M)); mi = x[M, 3]
        print(f"  {nm:24s} | 앞 {cell(w, A & M)} | 뒤 {cell(w, B & M)} | 거래 {x[M, 1].mean():4.1f} 보유 {x[M, 2].mean() * 100:3.0f}% 한 번도 없음 {(x[M, 1] == 0).mean() * 100:.2f}% | 가장 길게 빈 시간 중간 {np.median(mi):3.0f} 95% {np.quantile(mi, .95):3.0f} 최대 {mi.max():3.0f} | 1천만 차이 {t} | 탈락 차이 {k[M].mean() * 100:+4.1f}±{se(k, M):.1f}", flush=True)
P0 = arr(0); print("시험한 설정", len(RUNS) - 1); table("[1] 일주일, 시험용 기준만(50배 이상 코인)", P0); table("[2] 156시간 남음", P0, **NOW)
for p in (.5, .8, .95): table(f"[3] 얇은 호가로 코인의 {p:.0%}가 하루씩 걸러질 때 (BTC·ETH·SOL 제외)", arr(p, 1))
Z0 = np.zeros((N, J), bool); only = BASE & MAJ[None]; PM = np.hstack([best(T, only, HB, B24, False), best(T, only, HB, B24, True)]); table("[4] BTC·ETH·SOL만 남을 때", PM)
table("[5] 비용 두 배", P0, cost=2); table("[6] 진입 5분 늦음", P0, delay=1)
