"""14차: 이익이 나면 빨리 확정하는 방식을 본 전략에 넣어 본다 (주최자 제안, 2027-01-01). 지금 전략(문턱 1.0, 12시간 비면 0, 24시간 비면 양쪽, 손절 1.5, 위험 65%, 확정 없음)과 같은 시작점끼리 비교.
확정 거리는 손절 폭의 배수다. 위험이 65%라, 배수 t에서 전량 확정하면 평가금액이 약 65% x t 늘어난다(0.15 -> 약 10%, 1 -> 약 65%).
확정은 5분봉의 고가/저가가 닿으면 그 값에서 밀림을 빼고 체결된 것으로 본다. 같은 봉에서 손절도 닿으면 손절이 먼저다. 확정한 뒤 다음 정각을 기다리거나(정각), 다음 5분봉에서 바로 찾거나(바로), 바로 찾되 방금 닫은 코인은 다음 정각까지 빼는(바로 다른 코인) 세 가지.
실행: contest15.py 자료폴더
"""
from pathlib import Path
s = (Path(__file__).parent / "contest11.py").read_text(encoding="utf-8").split('def one(')[0]
# X 7 확정 비율, 8 다시 찾기(0 정각, 1 바로, 2 바로 다른 코인), 9 본전 손절로 당길 이익(손절 폭 배수), 10 손절을 좁힐 이익, 11 좁힌 배수. 신호 4~7열은 둘째로 강한 코인
L1 = "line = best * (1 - s * stop * (trail if took else 1.))"; L2 = "line = best * (1 - s * stop * (trail if took else (X[11] if tight else 1.)))"
MORE = [("        if q == 0 and (b % int(X[5]) == dl or b == b0):", "        if b % 12 == dl: ban = -1\n        if q == 0 and (b % int(X[5]) == dl or b == b0 or fast):\n            fast = False"),
        ("y = S[b - dl, a + 1]; j = int(S[b - dl, a]) if", "a = a + 4 if int(S[b - dl, a]) == ban else a; y = S[b - dl, a + 1]; j = int(S[b - dl, a]) if"),
        ("took = False; hasfl = False; i = -1; nt = 0;", "took = False; hasfl = False; i = -1; nt = 0; fast = False; ban = -1; wn = 0; we = 0.; tight = False;"),
        ("w -= n * FEE; best = O[b, j]; stop = st;", "we = w; w -= n * FEE; best = O[b, j]; tight = False; stop = st;"),
        ("abs(q) * f * FEE; q = 0.\n", "abs(q) * f * FEE; q = 0.; wn += w > we\n"), ("abs(q) * f * FEE; q = 0.; continue", "abs(q) * f * FEE; q = 0.; wn += w > we; continue"),
        ("d = q * .5; w += d * (f - e) - abs(d) * f * FEE; q -= d; took = True; fl = e * (1 + s * .003); hasfl = True", "d = q * X[7]; w += d * (f - e) - abs(d) * f * FEE; q -= d; took = True; fl = e * (1 + s * .003); hasfl = True\n            if X[7] == 1.:\n                q = 0.; wn += w > we; fast = X[8] > 0; ban = i if X[8] == 2. else -1; continue"),
        ("        if take > 0 and not took and", "        gn = s * (best / e - 1)\n        if X[9] > 0 and gn >= X[9] * stop: fl = e * (1 + s * .003); hasfl = True\n        if X[10] > 0 and gn >= X[10] * stop: tight = True\n        if take > 0 and not took and"),
        ("        " + L1 + "\n        if s * (c - line)", "        " + L1 + "\n        if hasfl: line = max(line, fl) if s > 0 else min(line, fl)\n        if s * (c - line)"), (L1, L2), ("nt + mi * 1e-5, held / (b1 - b0)", "nt + mi * 1e-5 + wn * 1e-9, held / (b1 - b0)")]
s = s.replace('exec(compile(L0, "fastlib", "exec"))', 'L0 = L0.replace("exec(compile(src", "src = src.replace(\'COST = [\', \'SUB = SUB + MORE\\\\nCOST = [\', 1)\\nexec(compile(src", 1); exec(compile(L0, "fastlib", "exec"))')
exec(compile(s, "contest11", "exec")); NO = 9999.
def two(Q, B_, both):                                                                # 가장 강한 것과 둘째
    a = best(Q, B_, HB, B24, both); Q2 = Q.copy(); k = np.where(a[:, 0] >= 0)[0]; Q2[k, a[k, 0].astype(int)] = 0; return a, best(Q2, B_, HB, B24, both)
def arr2(p, seed=1):
    B_ = BASE
    if p: day = np.arange(NH) // 24; thin = np.random.default_rng(seed).random((day[-1] + 1, J)) < p; thin[:, MAJ] = False; B_ = BASE & ~thin[day]
    a, a2 = two(T, B_, False); c, c2 = two(T, B_, True); return np.hstack([a, c, a2, c2])
def one(P, take=0., frac=1., mode=0, be=0., tr=0., tf=1., risk=.65, k=1.5, cost=1, delay=0, first=3, hrs=168, start=None, idle=0.):
    g = W[cost]; X = np.array([1e-6, 12., delay, first + delay, idle, 12., 24., frac, mode, be, tr, tf]); x = g["many"](starts, *(g[q] for q in "OHLC"), P, OK, q24, DV, TI, 1., X, 0., risk, k, take, .5, True, 2., hrs, g["START"] if start is None else start)
    n = np.floor(x[:, 1]); f = (x[:, 1] - n) * 1e5; return np.c_[x[:, 0], n, x[:, 2], np.round((f - np.floor(f + 1e-5)) * 1e4)]
goal = lambda w: (w >= 2 - 1e-9).astype(float); dead = lambda w: (w < .05).astype(float)
cell = lambda w, m: "%4.1f %4.1f %4.1f %.2f %.2f" % (goal(w)[m].mean() * 100, dead(w)[m].mean() * 100, (w[m] < .5).mean() * 100, np.median(w[m]), w[m].mean())
MD = ("정각", "바로", "바로 다른 코인"); RUNS = [("지금 (확정 없음)", {})]
RUNS += [(f"{t:g}배에서 전량 확정, {MD[m]}", dict(take=t, mode=m)) for t in (.08, .15, .3, .5, .75, 1., 1.5) for m in (0, 1, 2)]
RUNS += [(f"{t:g}배에서 절반 확정", dict(take=t, frac=.5)) for t in (.15, .3, .5, .75, 1., 1.5)]
RUNS += [(f"{t:g}배 이익이면 본전 손절", dict(be=t)) for t in (.15, .3, .5, 1.)] + [(f"{t:g}배 이익이면 손절 {f:g}로 좁힘", dict(tr=t, tf=f)) for t in (.3, .5, 1.) for f in (.5, .25)]
RUNS += [(f"위험 {r:.0%} 손절 {k:g}" + (f" {t:g}배 전량 {MD[m]}" if t else ""), dict(risk=r, k=k, take=t, mode=m)) for r in (.25, .4, .65, .9) for k in (.5, 1., 1.5) for t, m in ((0., 0), (.5, 1), (1., 1)) if not (r == .65 and k == 1.5)]
def table(title, P, runs, M=ALL, **q):
    print(f"\n{title}\n  칸: 1천만% 탈락% 반토막% 중간값 평균(배). 차이는 지금과 같은 시작점끼리 %p", flush=True); base = None; out = []
    for nm, kw in runs:
        x = one(P, **{**kw, **q}); w = x[:, 0]; base = w if base is None else base; d, k = goal(w) - goal(base), dead(w) - dead(base); t = " ".join("%+5.1f±%.1f" % (d[m].mean() * 100, se(d, m)) for m in (A & M, B & M, M)); out.append((d[A & M].mean(), nm, kw))
        print(f"  {nm:32s} | 앞 {cell(w, A & M)} | 뒤 {cell(w, B & M)} | 거래 {x[M, 1].mean():5.1f} 이김 {x[M, 3].sum() / max(x[M, 1].sum(), 1) * 100:3.0f}% 보유 {x[M, 2].mean() * 100:3.0f}% | 이익으로 끝남 {(w[M] > g0).mean() * 100:3.0f}% | 1천만 차이 {t} | 탈락 차이 {k[M].mean() * 100:+5.1f}±{se(k, M):.1f}", flush=True)
    return out
g0 = W[1]["START"]; P0 = arr2(0); print("시험한 설정", len(RUNS) - 1); o = table("[1] 일주일 전체", P0, RUNS)
top = [RUNS[0]] + [(nm, kw) for _, nm, kw in sorted(o[1:], key=lambda z: -z[0])[:8]]; fast = [r for r in RUNS if r[0].startswith(("0.15배에서 전량", "0.3배에서 전량", "0.5배에서 전량", "1배에서 전량")) and r not in top]
table("[2] 비용 두 배: 앞 기간 1천만 확률이 높은 8개와 빠른 확정", P0, top + fast, cost=2); table("[3] 코인의 80%가 하루씩 얇을 때", arr2(.8), top + fast); table("[4] 156시간 남음", P0, top + fast, **NOW); table("[5] 진입 5분 늦음", P0, top, delay=1)
