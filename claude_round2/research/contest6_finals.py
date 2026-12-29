"""6차: 순위 점수제(본선 1·2·3라운드, 2026-12-28 최종 합의안)에서 배율과 위험 크기를 다시 본다. 5차와 같은 코인, 비용, 한도.

- 라운드마다 500만원으로 새로 시작하므로 탈락해도 그 라운드에서만 잃는다. 점수는 순위에 비례하므로 '상대 한 명을 이길 확률'이 중요하다.
- 상대 네 명은 알 수 없어 세 가지로 가정한다: 조심(일주일 변동 약 5%), 섞임(5%, 5%, 15%, 25%), 공격(모두 지금 전략만큼 크게 검). 기대수익은 모두 비용만큼 약간 마이너스.
- 앞 60%(고름)와 뒤 40%(확인)를 따로 적는다. 최대 낙폭은 5분봉의 불리한 끝, 1시간마다, 하루 한 번(07:30 KST)의 세 가지 주기로 잰다.
"""
import json, sys
from pathlib import Path
import numpy as np
from numba import njit, prange
SRC5 = (Path(__file__).parent / "contest5.py").read_text(encoding="utf-8").split("def show(")[0]
G5 = {"__name__": "c5", "__file__": __file__}; exec(compile(SRC5, "contest5", "exec"), G5); g = G5["world"](*G5["NEW"])
tier, tier2, slip, NH, HRS, START = (g[k] for k in ("tier", "tier2", "slip", "NH", "HRS", "START"))
W0 = 5e6 / 1346.


@njit
def one(h0, O, H, L, C, S, OK, Q24, DV, TI, thr, lev, risk, k, take, trail, goal):
    """contest.py의 contest와 같은 계산에 최대 낙폭과 끝까지 간 값을 더한다. 목표에 닿으면 정리하고 끝까지 쉰다."""
    w = START; q = e = best = stop = fl = 0.; took = False; hasfl = False; i = -1; nt = 0; FEE = .001; mm = .02; lmax = 0.; hit = 0.
    b0 = h0 * 12 + 6; b1 = (h0 + HRS) * 12; vol = 1e8; pk = ph = pd = 1.; dd = dh = dy = 1 - w
    for b in range(b0, b1):
        h = b // 12 - 1
        if q == 0 and (b % 12 == 0 or b == b0):
            j = -1; bs = thr
            for x in range(S.shape[1]):
                if OK[h, x] and abs(S[h, x]) >= bs and TI[x, 0, 0] > 0: j = x; bs = abs(S[h, x])
            if j >= 0 and np.isfinite(O[b, j]):
                s = 1. if S[h, j] > 0 else -1.; st = min(.18, max(.01, DV[h, j] * k)); want = lev if lev > 0 else risk / (st + .004)
                for _ in range(4):
                    ml, mm = tier2(TI, j, want * w * W0 / O[b, j], want * w * W0); want = min(want, ml)
                if want > 0:                                          # 위험을 작게 잡으면 1배 아래도 연다 (남는 돈은 현금)
                    vol = Q24[h, j]; n = w / (1 / want + FEE) if want >= 1 else w * want; sl = slip(n * W0, vol)
                    e = O[b, j] * (1 + s * sl); q = s * n / e; w -= n * FEE; best = O[b, j]; stop = st; took = False; hasfl = False; i = j; nt += 1; lmax = want
        if q != 0:
            s = 1. if q > 0 else -1.; o = O[b, i]; c = C[b, i]
            if np.isfinite(c):
                hi, lo = (H[b, i], L[b, i]) if s > 0 else (L[b, i], H[b, i]); sl = slip(abs(q) * o * W0, vol); w -= abs(q) * o * .0002 / 96
                line = best * (1 - s * stop * (trail if took else 1.))
                if hasfl: line = max(line, fl) if s > 0 else min(line, fl)
                liq = (q * e - w) / (q - (mm + .0005) * abs(q)); hs = s * (lo - line) <= 0; hl = s * (lo - liq) <= 0 and (liq > 0 or s < 0)
                g_ = ((goal - w) / q + e) / (1 - s * FEE) / (1 - s * sl)
                if hl and not (hs and s * (line - liq) > 0 and s * (o - liq) > 0): return 0., nt, 1., 1., 1., hit
                if hs:
                    f = (min(line, o) if s > 0 else max(line, o)) * (1 - s * (2 * sl + .0005)); w += q * (f - e) - abs(q) * f * FEE; q = 0.; dd = max(dd, 1 - w / pk)
                    if w < .003: return 0., nt, 1., 1., 1., hit
                elif g_ > 0 and s * (hi - g_) >= 0:
                    dd = max(dd, 1 - (w + q * (lo - e)) / pk); return goal, nt, dd, dh, dy, 1.
                else:
                    dd = max(dd, 1 - (w + q * (lo - e)) / pk); pk = max(pk, w + q * (hi - e))
                    if s * (hi - best) > 0: best = hi
                    if take > 0 and not took and s * (hi / e - 1) >= take * stop:
                        f = e * (1 + s * take * stop) * (1 - s * sl); d = q * .5; w += d * (f - e) - abs(d) * f * FEE; q -= d; took = True; fl = e * (1 + s * .003); hasfl = True
                    line = best * (1 - s * stop * (trail if took else 1.))
                    if s * (c - line) <= 0:
                        f = c * (1 - s * sl); w += q * (f - e) - abs(q) * f * FEE; q = 0.; dd = max(dd, 1 - w / pk)
                    elif not took and b % 12 == 11:
                        eq = w + q * (c - e); have = abs(q) * c
                        if eq > 0 and have < .75 * eq * lmax:
                            ml, mm2 = tier2(TI, i, eq * lmax * W0 / c, eq * lmax * W0); n = eq * min(lmax, ml) * .995 - have
                            if n > 0: mm = mm2; f = c * (1 + s * slip(n * W0, vol)); dq = s * n / f; w -= n * FEE; e = (e * q + f * dq) / (q + dq); q += dq
        eq = w + (q * (C[b, i] - e) if q != 0 and np.isfinite(C[b, i]) else 0.); pk = max(pk, eq)
        if b % 12 == 11: ph = max(ph, eq); dh = max(dh, 1 - eq / ph)
        if b % 288 == 269: pd = max(pd, eq); dy = max(dy, 1 - eq / pd)      # 22:30 UTC = 07:30 KST
    if q != 0:
        s = 1. if q > 0 else -1.; f = C[b1 - 1, i]
        if not np.isfinite(f): f = e
        f *= 1 - s * slip(abs(q) * f * W0, vol); w += q * (f - e) - abs(q) * f * FEE
    w = max(w, 0.); return w, nt, max(dd, 1 - w / pk), max(dh, 1 - w / ph), max(dy, 1 - w / pd), hit


@njit(parallel=True)
def many(hs, O, H, L, C, S, OK, Q24, DV, TI, thr, lev, risk, k, take, trail, goal):
    out = np.zeros((len(hs), 6))
    for a in prange(len(hs)): out[a] = np.array(one(hs[a], O, H, L, C, S, OK, Q24, DV, TI, thr, lev, risk, k, take, trail, goal))
    return out


O, H, L, C, TI, DV, q24, v, rank, btc24, starts, SEL, CON = (g[x] for x in ("O", "H", "L", "C", "TI", "DV", "q24", "v", "rank", "btc24", "starts", "SEL", "CON"))
S0 = g["SIG"]["추세24/72"]; BASE = (rank < 20) & (q24 >= 2e7) & np.isfinite(v) & (TI[:, 0, 1] >= 50) & g["INB"]
def sim(risk=.65, lev=0., k=1.5, thr=1.5, take=0., goal=2., S=S0, btc=True):
    return many(starts, O, H, L, C, S, BASE & (np.sign(S) == np.sign(btc24)[:, None]) if btc else BASE, q24, DV, TI, thr, lev, risk, k, take, .5, goal)

# 5차와 같은 답을 내는지 먼저 확인한다
old = g["run"]("5차 r2-v1", **G5["P"], show=False)["w"]; new = sim()[:, 0]; print("5차와 같은 결과:", np.allclose(old, new, atol=1e-9), f"최대 차이 {np.abs(old - new).max():.2e}"); assert np.allclose(old, new, atol=1e-6)

rng = np.random.default_rng(11); M = 4000
def walk(vol):
    """일주일 변동이 vol인 상대: 1시간마다 움직이는 (끝 배수, 최대 낙폭). 평균은 비용만큼 약간 마이너스."""
    x = np.cumsum(rng.normal(-vol ** 2 / 336 - .005 / 168, vol / 168 ** .5, (M, 168)), 1); p = np.exp(np.hstack([np.zeros((M, 1)), x])); return p[:, -1], (1 - p / np.maximum.accumulate(p, 1)).max(1)
base = sim(); NOW = lambda: (lambda j: (base[j, 0], base[j, 2]))(rng.integers(0, len(base), M))
OPP = {"조심": [walk(.05) for _ in range(4)], "섞임": [walk(x) for x in (.05, .05, .15, .25)], "공격": [NOW() for _ in range(4)]}
def beat(w, d, W, D):
    """(시작점, 상대 표본) 가운데 앞서는 몫. 1%p 이내면 낙폭이 작은 쪽."""
    out = np.zeros(len(w))
    for a in range(len(w)): x = w[a] - W; out[a] = np.where(np.abs(x) <= .01, (d[a] < D) + .5 * (d[a] == D), x > 0).mean()
    return out
PTS = np.array([[5, 4, 3, 2, 1], [10, 8, 6, 4, 2], [15, 12, 9, 6, 3]])
def champion(x, opp, m, n=40000):
    """세 라운드를 서로 독립으로 뽑아 최종 1위가 될 확률. 라운드 순위는 '앞선 상대 수'로 정하고 합계가 같으면 3라운드 점수."""
    ix = np.where(m)[0]; T = np.zeros((n, 5)); last = None; r = np.random.default_rng(5)
    for p in PTS:
        a = ix[r.integers(0, len(ix), n)]; w = [x[a, 0]] + [o[0][r.integers(0, M, n)] for o in opp]; j = [r.integers(0, M, n) for _ in opp]; w = [x[a, 0]] + [o[0][k] for o, k in zip(opp, j)]; d = [x[a, 2]] + [o[1][k] for o, k in zip(opp, j)]
        W, D = np.array(w).T, np.array(d).T; dif = W[:, :, None] - W[:, None, :]; win = np.where(np.abs(dif) <= .01, D[:, :, None] < D[:, None, :], dif > 0).sum(2) + r.random((n, 5)) * 1e-3
        last = p[(-win).argsort(1).argsort(1)]; T += last
    T += last * 1e-3 + r.random((n, 5)) * 1e-6; return (T.argmax(1) == 0).mean() * 100
ALL = np.ones(len(starts), bool); boot = g["boot"]; KEEP = {}
def show(nm, x):
    w, d = x[:, 0], x[:, 2]; pts = {o: 1 + sum(beat(w, d, *z) for z in OPP[o]) for o in OPP}; KEEP[nm] = (x, pts)
    print(f"\n{nm} | 거래 {x[:, 1].mean():.1f}")
    for lab, m in (("고름", SEL), ("확인", CON), ("전체", ALL)):
        b = " ".join(f"{o} {pts[o][m].mean():.2f}±{boot(pts[o], m) / 100:.2f}" for o in OPP)
        print(f"  {lab} 1천만 {(w[m] >= 2 - 1e-9).mean() * 100:4.1f}% 중간 {(np.median(w[m]) - 1) * 100:+6.1f}% 평균 {(w[m].mean() - 1) * 100:+5.1f}% 손실 {(w[m] < 1).mean() * 100:4.1f}%±{boot(w < 1, m):.0f} 반토막 {(w[m] < .5).mean() * 100:4.1f}% 탈락 {(w[m] < .05).mean() * 100:3.1f}% 낙폭중간 {np.median(d[m]) * 100:4.1f}% 낙폭90% {np.quantile(d[m], .9) * 100:4.1f}% | 1라운드 점수(1~5) {b}")
    print("  최종 1위 확률 " + " ".join(f"{o} {champion(x, OPP[o], ALL):.0f}%" for o in OPP))

print(f"\n시작점 {len(starts)}개, 고름 {SEL.sum()} 확인 {CON.sum()} | 상대 가정의 일주일 수익률 10/50/90%:", {o: [np.round((np.quantile(z[0], [.1, .5, .9]) - 1) * 100).astype(int).tolist() for z in OPP[o]] for o in OPP})
print("\n[1] 위험 크기 (손절 한 번에 잃을 비율), 1천만원에서 멈춤")
for r in (.05, .1, .15, .2, .25, .35, .5, .65, .8): show(f"위험 {r:.0%}" + (" = 지금 r2-v1" if r == .65 else ""), sim(risk=r))
print("\n[2] 1천만원에 닿아도 멈추지 않음")
for r in (.35, .65): show(f"위험 {r:.0%}, 멈춤 없음", sim(risk=r, goal=1e9))
print("\n[3] 이익이 나면 그 라운드를 일찍 잠금")
for r in (.15, .25, .35, .5, .65):
    for go in (1.1, 1.2, 1.3, 1.5): show(f"위험 {r:.0%}, +{(go - 1) * 100:.0f}%에서 잠금", sim(risk=r, goal=go))
print("\n[4] 절반 이익 확정, 손절 폭")
for r in (.25, .35, .65): show(f"위험 {r:.0%}, 절반 확정", sim(risk=r, take=1.))
for r, k in ((.25, 1.), (.25, 2.), (.35, 1.), (.35, 2.), (.65, 1.), (.65, 2.)): show(f"위험 {r:.0%}, 손절 폭 {k}", sim(risk=r, k=k))
print("\n[5] 지금 전략과의 차이 (같은 시작점, 1라운드 점수)")
for nm, (x, p) in KEEP.items(): print(f"  {nm:26s}", " ".join(f"{o} {(p[o] - KEEP['위험 65% = 지금 r2-v1'][1][o]).mean():+.2f}±{boot(p[o] - KEEP['위험 65% = 지금 r2-v1'][1][o], ALL) / 100:.2f}" for o in OPP))
print("\n[6] 방향을 무작위로 (비교 기준, 여덟 번 평균)")
for r, go in ((.25, 2.), (.35, 2.), (.65, 2.), (.35, 1.2)):
    X = [sim(risk=r, goal=go, S=S0 * np.random.default_rng(s).choice([-1., 1.], S0.shape), btc=False) for s in range(8)]
    print(f"  위험 {r:.0%} 잠금 {go}: 1천만 {np.mean([(x[:, 0] >= 2 - 1e-9).mean() for x in X]) * 100:.1f}% 중간 {(np.mean([np.median(x[:, 0]) for x in X]) - 1) * 100:+.1f}% 손실 {np.mean([(x[:, 0] < 1).mean() for x in X]) * 100:.1f}%")
print("\n[7] 최대 낙폭을 재는 주기에 따른 차이 (중간값): 5분봉의 불리한 끝 / 1시간마다 / 하루 한 번 07:30")
for r in (.15, .35, .65): x = sim(risk=r); print(f"  위험 {r:.0%}", " / ".join(f"{np.median(x[:, c]) * 100:.1f}%" for c in (2, 3, 4)), f"| 하루 한 번이 5분보다 5%p 넘게 작은 경우 {(x[:, 2] - x[:, 4] > .05).mean() * 100:.0f}%")
