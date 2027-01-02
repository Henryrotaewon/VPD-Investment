"""27차: 이익이 줄어든 지금(1.33배, 고점 1.62배에서 밀림, 131시간) 버틸지, 손절선을 당겨 원금을 지킬지, 갈아탈지 (주최자, 2027-01-02 21:36 KST: "그럼 이제 어떻게 할거야? 수익 확정안하고 그냥 버텨?").
과거의 비슷한 순간: 봇의 신호로 들어가 손절 폭의 0.85~1.3배까지 벌었다가, 고점에서 손절 폭의 0.42배가 밀린 첫 순간. 그 코인을 지금 WLD처럼 들고 있다고 놓고 끝까지 돌린다. 새로 여는 거래에는 봇의 2안(guard)도 켠다.
방식: 유지 / 평가금액(닫는 비용 뺀 것)이 정한 금액에 닿으면 닫고 다음 정각부터 봇의 규칙대로 / 지금 닫고 가장 강한 다른 코인 / 점수가 약해지거나 뒤집히면 닫거나 갈아타기 / 둘을 함께.
고르는 기준은 돌리기 전에 정함: 두 기간 모두에서 1,000만원 확률이 유지보다 오차의 두 배 넘게 낮지 않고 두 기간 평균도 2%p 넘게 낮지 않으며, 500만원 아래로 끝날 확률이나 탈락이 두 기간 모두 줄고 다른 하나가 오차의 두 배 넘게 늘지 않으면 통과. 비용 두 배에서도 같은 방향이어야 함. 여럿이면 앞 기간에서 500만원 아래가 가장 많이 준 것. 실행: contest27.py 자료폴더
"""
from pathlib import Path
s = (Path(__file__).parent / "contest25.py").read_text(encoding="utf-8").split("NB = C.shape[0]; HN")[0]
def R(a, b, n=1):
    global s
    assert a in s, a; s = s.replace(a, b, n)
R("fix = X[12] > 0\n", "fix = X[12] > 0; FL = X[14] if pos else 0.; first = pos\n")
R("        h = b // 12 - 1; fj = -1\n", "        h = b // 12 - 1; fj = -1; left = (b1 - b) / 12.\n        if q == 0 and w >= 1.018 and left <= np.interp(w, GX, GH): return w, n1, n2\n")
R("n1 += 1; be = b;", "n1 += 1; first = False; FL = X[15] if w > X[15] * 1.1 else 0.; be = b;")
R("want = risk / (st + .004)", "want = (X[16] if X[16] > 0 else risk) / (st + .004)")
R("        if hs:\n", "        if hs and X[17] > 0 and first:\n            f = (min(line, o) if s > 0 else max(line, o)) * (1 - s * (2 * sl + .0005 * cm)); return max(w + q * (f - e) - abs(q) * f * FEE, 0.), n1, n2 + 1\n        if hs:\n")
R("liq = (q * e - w)", "fp = e + (FL + abs(q) * o * (FEE + sl) - w) / q if FL > 0 else 0.; line = (max(line, fp) if s > 0 else min(line, fp)) if FL > 0 else line; liq = (q * e - w)")
R("        line = (en if fix else best) * (1 - s * stop)\n        if s * (c - line) <= 0:", """        line = (en if fix else best) * (1 - s * stop)
        if not first:
            v = w + q * (c - e) - abs(q) * c * (FEE + sl)
            if v >= 1.018 and left <= np.interp(v, GX, GH): return v, n1, n2
        if s * (c - line) <= 0:""")
R("        if s * (c - line) <= 0:", "        if s * (c - line) <= 0 and X[17] > 0 and first: f = c * (1 - s * sl); return max(w + q * (f - e) - abs(q) * f * FEE, 0.), n1, n2 + 1\n        if s * (c - line) <= 0:")
R("GN = .92; ZR", "GN = .588; GX = np.array([.3, .4, .5, .6, .7, .8, .9, 1., 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.8, 2.]); GH = np.array([168, 88, 53, 37, 30, 23, 18, 14, 10, 7.5, 5.5, 3.8, 3, 2, 1, 0.]); ZR")
exec(compile(s, "contest25", "exec")); PM = np.ones((DV.shape[0], C.shape[1])); BT = np.zeros((4, 45))
@njit
def fell(P, O, H, L, C, DV, HR, PK0, PK1, PB):
    out = []; seen = set()
    for b0 in range(1452, C.shape[0] - int(HR * 12) - 12, 12):
        j = int(P[b0, 0])
        if j < 0 or abs(P[b0, 1]) < 1 or not np.isfinite(O[b0, j]): continue
        s = 1. if P[b0, 1] > 0 else -1.; st = min(.18, max(.01, DV[b0 // 12 - 1, j] * 1.5)); e = O[b0, j]; best = e
        for b in range(b0, min(b0 + 2016, C.shape[0] - int(HR * 12) - 12)):
            c = C[b, j]
            if not np.isfinite(c): break
            hi, lo = (H[b, j], L[b, j]) if s > 0 else (L[b, j], H[b, j])
            if s * (lo - best * (1 - s * st)) <= 0: break
            if s * (hi - best) > 0: best = hi
            pk = s * (best / e - 1) / st
            if pk > PK1: break
            if pk >= PK0 and s * (best / c - 1) / st >= PB and s * (c / e - 1) / st >= .3:
                k = b * 1000 + j
                if k not in seen: seen.add(k); out.append((float(b + 1), float(j), s, float(c), st, (b + 1 - b0) / 12.))
                break
    return out
W_, HRS, LE, LX, BACK = 1.34, 131.3, 6.06 * .10166, 6.15 * .10166, .416; E0 = np.array(fell(P0, O, H, L, C, DV, HRS, .85, 1.3, .41)); te = E0[:, 0]; Ae, Be = te <= CUT * 12 - HRS * 12, te >= CUT * 12
Z0 = [0, 0, 0, 0, NO, 1, 1., 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
def V(**k): x = list(Z0); [x.__setitem__(int(a[1:]), b) for a, b in k.items()]; return np.array(x, float)
RUN = [("유지 (지금)", V(), 0)] + [(f"평가금액 {round(f * 500)}만원에서 지키기", V(x14=f * .998), 0) for f in (.95, 1.02, 1.05, 1.1, 1.15, 1.2, 1.25)] + [("지금 닫고 가장 강한 다른 코인", V(), 1), ("지금 닫고 현금", V(), 2)]
RUN += [(f"점수 {n}, {a}", V(x1=t, x2=x), 0) for t, n in ((1, "0.5 아래면"), (2, "사라지면"), (3, "뒤집히면")) for x, a in ((0, "갈아타기"), (1, "닫기"))]
RUN += [(f"다른 코인이 {d:g}점 넘게 강하면 갈아타기", V(x0=d), 0) for d in (.5, 1.)]
RUN += [(f"{round(f * 500)}만원에서 지키기 + 점수 {n}", V(x14=f * .998, x1=t, x2=x), 0) for f in (1.02, 1.1) for t, x, n in ((2, 0, "사라지면 갈아타기"), (3, 0, "뒤집히면 갈아타기"))] + [(f"지금 갈아타고 새 거래도 {round(f * 500)}만원에서 지키기", V(x15=f * .998), 1) for f in (1.02, 1.1)]
RUN += [(f"{round(f * 500)}만원에서 지키고 그 뒤 위험 {r:.0%}", V(x14=f * .998, x16=r), 0) for f in (1.02, 1.1) for r in (.3, .5)] + [(f"{round(f * 500)}만원에서 지키고 라운드 끝까지 쉼", V(x14=f * .998, x17=1), 0) for f in (1.02, 1.1)] + [("지금 닫고 다른 코인, 위험 50%", V(x16=.5), 1)]
def show(title, m0, cm):
    A1, B1 = Ae & m0, Be & m0; print(f"\n{title} | 앞 {A1.sum()} 뒤 {B1.sum()} (서로 다른 2주 묶음 {len(np.unique(te[A1] // 4032))}, {len(np.unique(te[B1] // 4032))})\n  칸: 1천만% 500만 아래% 탈락% 평균(만원) 중간값(만원) | 유지와의 차이 %p ± 오차", flush=True); base = None; ok = {}
    for nm, X, fa in RUN:
        w = held(E0, HRS, W_, LE, LX, BACK, X, P0, TS, O, H, L, C, q24, DV, TI, .9, cm, PM, BT, fa)[:, 0]; y = np.array([w >= 2 - 1e-9, w < .998, w < .05], float); base = y if base is None else base; d = y - base
        z = [[(d[i][m].mean() * 100, bse(d[i], te, m)) for i in range(3)] for m in (A1, B1)]; c = lambda m: "%4.1f %4.1f %4.1f %4.0f %4.0f" % (y[0][m].mean() * 100, y[1][m].mean() * 100, y[2][m].mean() * 100, w[m].mean() * 501, np.median(w[m]) * 501)
        g = all(q[0][0] >= -2 * q[0][1] for q in z) and (z[0][0][0] + z[1][0][0]) / 2 >= -2 and any(all(q[i][0] < 0 for q in z) and all(q[3 - i][0] <= 2 * q[3 - i][1] for q in z) for i in (1, 2)); ok[nm] = g
        print(f"  {nm:36s} | 앞 {c(A1)} | 뒤 {c(B1)} | 1천만 " + " ".join("%+.1f±%.1f" % q[0] for q in z) + " | 500만 아래 " + " ".join("%+.1f±%.1f" % q[1] for q in z) + " | 탈락 " + " ".join("%+.1f±%.1f" % q[2] for q in z) + (" <- 통과" if g and base is not y else ""), flush=True)
    return ok
al = np.ones(len(E0), bool); own = np.array([x[2] * TS[int(x[0]) // 12 * 12, int(x[1])] for x in E0]); print("비슷한 순간", len(E0), "| 들어간 뒤 지난 시간 중간값", np.median(E0[:, 5]), "| 그때 점수", np.quantile(own, [.1, .5, .9]).round(2))
show("[1] 지금 상태", al, 1.); show("[2] 비용 두 배", al, 2.); show("[3] 그때 점수가 0.7~1.6인 때만 (WLD 1.14)", (own >= .7) & (own <= 1.6), 1.); show("[4] 들어간 지 12시간 넘은 때만", E0[:, 5] >= 12, 1.)
