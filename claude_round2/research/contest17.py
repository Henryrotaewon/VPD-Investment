"""15차: 손절 한 번의 손실(risk)을 65%보다 크게, 또는 돈이 줄었을 때나 마감이 가까울 때만 키우면 1,000만원 확률이 오르는지. 주최자: "목표에 다다를 수 있다면 최대한 공격적으로" (2027-01-01 21:51).
지금 전략(위험 65%, 손절 1.5)과 같은 시작점 4,248번에서 비교. 고르는 기준은 돌리기 전에 정함: 앞 60%에서 1,000만원 확률이 가장 높은 것을 고르고, 뒤 40%에서도 오차의 두 배를 넘게 오르며 비용 두 배, 얇은 호가, 늦은 진입에서도 오르면 적용.
90%(손절 0.5, 1, 1.5)는 14차(contest15)에서 이미 본 값이라 완전히 새로운 확인은 아니다.
배율은 risk / (손절 폭 + 0.4%)이고 거래소 구간표 안. 손절 전에 강제청산 값이 닿으면 탈락으로 계산한다. '청산 여유'는 강제청산이 손절에서 그만큼 더 멀도록 배율을 낮추는 것.
실행: contest17.py 자료폴더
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
        ("        " + L1 + "\n        if s * (c - line)", "        " + L1 + "\n        if hasfl: line = max(line, fl) if s > 0 else min(line, fl)\n        if s * (c - line)"), (L1, L2), ("want = lev if lev > 0 else risk / (st + .004)", "rk = risk; rk = X[13] if w < X[12] else rk; rk = X[15] if (b1 - b) / 12. < X[14] else rk; rk = X[17] if w > X[16] else rk; want = min(rk / (st + .004), 1. / (st + .004 + X[18]))"),
        ("nt + mi * 1e-5, held / (b1 - b0)", "nt + mi * 1e-5 + wn * 1e-9, held / (b1 - b0)")]
s = s.replace('exec(compile(L0, "fastlib", "exec"))', 'L0 = L0.replace("exec(compile(src", "src = src.replace(\'COST = [\', \'SUB = SUB + MORE\\\\nCOST = [\', 1)\\nexec(compile(src", 1); exec(compile(L0, "fastlib", "exec"))')
exec(compile(s, "contest11", "exec")); NO = 9999.
def two(Q, B_, both):                                                                # 가장 강한 것과 둘째
    a = best(Q, B_, HB, B24, both); Q2 = Q.copy(); k = np.where(a[:, 0] >= 0)[0]; Q2[k, a[k, 0].astype(int)] = 0; return a, best(Q2, B_, HB, B24, both)
def arr2(p, seed=1):
    B_ = BASE
    if p: day = np.arange(NH) // 24; thin = np.random.default_rng(seed).random((day[-1] + 1, J)) < p; thin[:, MAJ] = False; B_ = BASE & ~thin[day]
    a, a2 = two(T, B_, False); c, c2 = two(T, B_, True); return np.hstack([a, c, a2, c2])
def one(P, take=0., frac=1., mode=0, be=0., tr=0., tf=1., risk=.65, k=1.5, low=0., lr=.65, late=0., tr2=.65, up=9., ur=.65, buf=0., cost=1, delay=0, first=3, hrs=168, start=None, idle=0.):
    g = W[cost]; X = np.array([1e-6, 12., delay, first + delay, idle, 12., 24., frac, mode, be, tr, tf, low, lr, late, tr2, up, ur, buf]); x = g["many"](starts, *(g[q] for q in "OHLC"), P, OK, q24, DV, TI, 1., X, 0., risk, k, take, .5, True, 2., hrs, g["START"] if start is None else start)
    n = np.floor(x[:, 1]); f = (x[:, 1] - n) * 1e5; return np.c_[x[:, 0], n, x[:, 2], np.round((f - np.floor(f + 1e-5)) * 1e4)]
goal = lambda w: (w >= 2 - 1e-9).astype(float); dead = lambda w: (w < .05).astype(float)
cell = lambda w, m: "%4.1f %4.1f %4.1f %.2f %.2f" % (goal(w)[m].mean() * 100, dead(w)[m].mean() * 100, (w[m] < .5).mean() * 100, np.median(w[m]), w[m].mean())
def table(title, P, runs, M=ALL, **q):
    print(f"\n{title}\n  칸: 1천만% 탈락% 반토막% 중간값 평균(배). 차이는 지금과 같은 시작점끼리 %p", flush=True); base = None; out = []
    for nm, kw in runs:
        x = one(P, **{**kw, **q}); w = x[:, 0]; base = w if base is None else base; d, k = goal(w) - goal(base), dead(w) - dead(base); t = " ".join("%+5.1f±%.1f" % (d[m].mean() * 100, se(d, m)) for m in (A & M, B & M, M)); out.append((d[A & M].mean(), nm, kw))
        print(f"  {nm:32s} | 앞 {cell(w, A & M)} | 뒤 {cell(w, B & M)} | 거래 {x[M, 1].mean():5.1f} 이김 {x[M, 3].sum() / max(x[M, 1].sum(), 1) * 100:3.0f}% 보유 {x[M, 2].mean() * 100:3.0f}% | 이익으로 끝남 {(w[M] > g0).mean() * 100:3.0f}% | 1천만 차이 {t} | 탈락 차이 {k[M].mean() * 100:+5.1f}±{se(k, M):.1f}", flush=True)
    return out
RUNS = [("지금 (위험 65%, 손절 1.5)", {})]
RUNS += [(f"위험 {r:.0%} 손절 {k:g}", dict(risk=r, k=k)) for r in (.65, .7, .75, .8, .85, .9, .95) for k in (1., 1.25, 1.5, 2., 2.5) if not (r == .65 and k == 1.5)]
RUNS += [(f"돈이 {a:g}배 아래면 {r:.0%}", dict(low=a, lr=r)) for a in (.5, .8, 1.) for r in (.8, .9, .95)]
RUNS += [(f"{h}시간 안 남으면 {r:.0%}", dict(late=float(h), tr2=r)) for h in (24, 48, 96) for r in (.8, .9, .95)]
RUNS += [(f"위험 90%, 1.4배 넘으면 {r:.0%}", dict(risk=.9, up=1.4, ur=r)) for r in (.4, .65)] + [(f"위험 90%, 청산 여유 {x:.0%}", dict(risk=.9, buf=x)) for x in (.02, .03, .04)]
g0 = W[1]["START"]; P0 = arr2(0); print("시험한 설정", len(RUNS) - 1); o = table("[1] 일주일 전체", P0, RUNS)
top = [RUNS[0]] + [(nm, kw) for _, nm, kw in sorted(o[1:], key=lambda z: -z[0])[:8]]; top += [r for r in RUNS if r[0] in ("위험 80% 손절 1.5", "위험 85% 손절 1.5", "위험 90% 손절 1.5", "위험 90%, 청산 여유 2%", "위험 90%, 청산 여유 3%") and r not in top]
print("\n앞 기간에서 고른 것:", top[1][0]); P8 = arr2(.8)
table("[2] 비용 두 배", P0, top, cost=2); table("[3] 코인의 80%가 하루씩 얇을 때", P8, top); table("[3-2] 코인의 50%가 하루씩 얇을 때", arr2(.5, 2), top); table("[4] 진입 5분 늦음", P0, top, delay=1)
table("[5] 지금처럼 154시간 남고 평가금액 465만원", P0, top, first=0, hrs=154, start=.93); table("[6] WLD가 손절되어 120시간 남고 170만원", P0, top, first=0, hrs=120, start=.34); table("[7] 비용 두 배, 80% 얇음, 5분 늦음을 함께", P8, top, cost=2, delay=1)
