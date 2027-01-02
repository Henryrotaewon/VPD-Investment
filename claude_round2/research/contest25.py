"""25차: 수익을 확정하고 다른 코인으로 갈아타기 (주최자 질문, 2027-01-02 16:49 KST). 들고 있는 동안에도 매시 정각에 다른 코인의 점수를 보고, 조건이 맞으면 전량 닫고 바로 새 코인에 불어난 돈 전부를 기준으로(위험 90%) 들어간다.
조건: 가) 가장 강한 다른 코인의 점수가 들고 있는 코인의 지금 점수보다 D 넘게 클 때, 나) 들고 있는 코인의 점수가 약해졌거나(0.5 아래), 사라졌거나(두 추세의 방향이 갈림), 뒤집혔을 때, 다) 이익이 손절 폭의 G배를 넘고 점수 1 이상인 다른 코인이 있을 때. 셋 다 '언제나'와 '이익일 때만', 들어간 지 1시간/6시간 뒤부터로 나눠 본다.
점수와 후보 기준은 봇의 진입 기준과 같다(추세24/72, 거래대금 20위, BTC 방향). 비용은 닫고 여는 양쪽 모두 수수료 0.05% + 추가 0.05% + 밀림.
시작: [1] 라운드 처음부터, [2] 지금 상태(1.625배, 136시간, 손절 폭만큼 이익이 난 과거의 비슷한 순간).
고르는 기준은 돌리기 전에 정함: 앞 60%와 뒤 40% 모두에서, 1,000만원 확률이 유지보다 오차의 두 배 넘게 높고 비용 두 배와 얇은 호가에서도 오르면 넣는다. 실행: contest25.py 자료폴더
"""
from pathlib import Path
import sys, time as tm
s = (Path(__file__).parent / "contest17.py").read_text(encoding="utf-8").split('RUNS = [')[0]; exec(compile(s, "contest17", "exec"))
import math; tier2, slip = G["tier2"], G["slip"]; W0 = 5e6 / 1346.; P0 = arr2(0); TS = T.astype(np.float32)
GN = .92; ZR = np.zeros(9)
@njit
def pred(f, BT):
    """여덟 값과 그 곱들로 [유지할 때 천만 확률, 갈아탈 때 천만 확률, 유지할 때 평균 금액, 갈아탈 때 평균 금액]을 예측한다."""
    v = BT[:, 0].copy(); n = 1
    for a in range(8): v += BT[:, n] * f[a]; n += 1
    for a in range(8):
        for c in range(a, 8): v += BT[:, n] * f[a] * f[c]; n += 1
    return v
@njit
def sw(b0, b1, w, pos, i, s, p, st0, le, lx, back, X, S, TS, O, H, L, C, Q24, DV, TI, risk, cm, PM, BT, fb=-1, fa=0, rec=ZR):
    """X: [가 D(0이면 끔), 나 종류(0 끔, 1 0.5 아래, 2 사라짐, 3 뒤집힘), 나의 행동(0 후보가 있으면 갈아타기, 1 그냥 닫기), 다 G(0이면 끔), 이익 조건(-9 없음, 손절 폭 배수), 가장 짧은 보유 시간, 후보 최소 점수, 예측 이익폭의 몇 배에서 확정, 손절 폭의 몇 배에서 확정, 확정 뒤 같은 코인을 쉬는 시간, 기대값 기준(0 끔, 1 천만 확률로 갈아타기, 2 평균 금액으로 갈아타기, 3 평균 금액으로 현금, 4 평균 금액으로 셋 중 고르기), 여유, 손절선을 진입가에 고정(1)하고 재투자도 끔, 손절 폭 배수(0이면 1)]. fb, fa: 시험용으로 그 시각에 억지로 1 갈아타기, 2 현금"""
    FEE = .001 * cm; last = b0; q = e = best = stop = lmax = 0.; mm = .02; vol = 1e8; n1 = n2 = 0; en = 0.; be = b0; fj = -1; fs = 0.; tg = 0.; ban = -1; bu = 0; f8 = np.zeros(8); SM = X[13] if X[13] > 0 else 1.; fix = X[12] > 0
    if pos:
        h = b0 // 12 - 1; vol = Q24[h, i]; e = p; q = s * le * w / p; best = p * (1 + s * back * st0); stop = st0; lmax = lx; a0, mm = tier2(TI, i, lx * w * W0 / p, lx * w * W0); en = p / (1 + s * GN * st0); be = b0 - 240; tg = X[8] if X[8] > 0 else X[7] * PM[h, i]
    for b in range(b0, b1):
        h = b // 12 - 1; fj = -1
        if q != 0 and b % 12 == 0 and b - be >= X[5] * 12 and np.isfinite(O[b, i]):
            s = 1. if q > 0 else -1.; o = O[b, i]; own = s * TS[b, i]; gain = s * (o / en - 1) / stop
            j = int(S[b, 0]); y = S[b, 1]
            if j == i and y * s > 0: j = int(S[b, 4]); y = S[b, 5]
            ok = j >= 0 and abs(y) >= X[6] and np.isfinite(O[b, j]); go = False
            if gain > X[4]:
                if X[0] > 0 and ok and abs(y) - own >= X[0]: go = True
                weak = (X[1] == 1 and own < .5) or (X[1] == 2 and own <= 0) or (X[1] == 3 and own < 0)
                if weak and (ok or X[2] == 1): go = True
                if X[3] > 0 and ok and gain >= X[3]: go = True
            cash = False
            if (X[10] > 0 or b == fb) and ok:
                f8[0] = min((w + q * (o - e)), 2.); f8[1] = (b1 - b) / 2016.; f8[2] = min(max(gain, -1.5), 6.); f8[3] = min(s * (best / o - 1) / stop, 1.5); f8[4] = min(max(own, -3.), 5.); f8[5] = min(abs(y), 5.); f8[6] = stop * 10; f8[7] = min(.18, max(.01, DV[h, j] * 1.5)) * 10
                if b == fb: rec[:8] = f8; rec[8] = 1.
                if X[10] > 0:
                    v = pred(f8, BT); k = int(X[10])
                    if k == 1: go = v[1] - v[0] > X[11]
                    if k == 2: go = v[3] - v[2] > X[11]
                    if k == 3: cash = f8[0] - v[2] > X[11]
                    if k == 4: go = v[3] - v[2] > X[11] and v[3] >= f8[0]; cash = not go and f8[0] - v[2] > X[11]
            if b == fb: go = fa == 1 and ok; cash = fa == 2
            if cash: f = o * (1 - s * cm * slip(abs(q) * o * W0, vol)); return max(w + q * (f - e) - abs(q) * f * FEE, 0.), n1, n2 + 1
            if go:
                f = o * (1 - s * cm * slip(abs(q) * o * W0, vol)); w += q * (f - e) - abs(q) * f * FEE; q = 0.; n2 += 1; last = b
                if w < .003: return 0., n1, n2
                if ok: fj = j; fs = y
        if q == 0 and (b % 12 == 0 or b == b0):
            u = (b - last) / 12.; a = 2 if u >= 24 else 0; j = int(S[b, a]); y = S[b, a + 1]; th = 1. if u < 12 else 1e-6
            if j >= 0 and j == ban and b < bu: j = int(S[b, a + 4]); y = S[b, a + 5]
            if fj >= 0: j = fj; y = fs; th = 0.
            if j >= 0 and abs(y) >= th and np.isfinite(O[b, j]):
                s = 1. if y > 0 else -1.; st = min(.18, max(.01, DV[h, j] * 1.5 * SM)); want = risk / (st + .004)
                for _ in range(4): ml, mm = tier2(TI, j, want * w * W0 / O[b, j], want * w * W0); want = min(want, ml)
                if want >= .05:
                    vol = Q24[h, j]; n = w / (1 / want + FEE); e = O[b, j] * (1 + s * cm * slip(n * W0, vol)); q = s * n / e; w -= n * FEE; best = O[b, j]; en = best; stop = st; i = j; lmax = want; n1 += 1; be = b; tg = X[8] if X[8] > 0 else X[7] * PM[h, j]
        if q == 0: continue
        last = b; s = 1. if q > 0 else -1.; o = O[b, i]; c = C[b, i]
        if not np.isfinite(c): continue
        hi, lo = (H[b, i], L[b, i]) if s > 0 else (L[b, i], H[b, i]); sl = cm * slip(abs(q) * o * W0, vol); w -= abs(q) * o * .0002 / 96
        line = (en if fix else best) * (1 - s * stop); liq = (q * e - w) / (q - (mm + .0005) * abs(q)); hs = s * (lo - line) <= 0; hl = s * (lo - liq) <= 0
        if hl and not (hs and s * (line - liq) > 0 and s * (o - liq) > 0): return 0., n1, n2
        if hs:
            f = (min(line, o) if s > 0 else max(line, o)) * (1 - s * (2 * sl + .0005 * cm)); w += q * (f - e) - abs(q) * f * FEE; q = 0.
            if w < .003: return 0., n1, n2
            continue
        g = ((2. - w) / q + e) / (1 - s * FEE) / (1 - s * sl)
        tp = en * (1 + s * tg * stop)
        if tg > 0 and s * (hi - tp) >= 0 and not (g > 0 and s * (tp - g) >= 0):
            f = (max(tp, o) if s > 0 else min(tp, o)) * (1 - s * sl); w += q * (f - e) - abs(q) * f * FEE; q = 0.; n2 += 1; ban = i; bu = b + int(X[9] * 12)
            if w >= 2.: return 2., n1, n2
            continue
        if g > 0 and s * (hi - g) >= 0: return 2., n1, n2
        if s * (hi - best) > 0: best = hi
        line = (en if fix else best) * (1 - s * stop)
        if s * (c - line) <= 0: f = c * (1 - s * sl); w += q * (f - e) - abs(q) * f * FEE; q = 0.; continue
        if b % 12 == 11 and not fix:
            eq = w + q * (c - e); have = abs(q) * c
            if eq > 0 and have < .75 * eq * lmax:
                ml, mm2 = tier2(TI, i, eq * lmax * W0 / c, eq * lmax * W0); n = eq * min(lmax, ml) * .995 - have
                if n > 0: mm = mm2; f = c * (1 + s * cm * slip(n * W0, vol)); dq = s * n / f; w -= n * FEE; e = (e * q + f * dq) / (q + dq); q += dq
    if q != 0:
        f = C[b1 - 1, i]
        if not np.isfinite(f): f = e
        f *= 1 - s * cm * slip(abs(q) * f * W0, vol); w += q * (f - e) - abs(q) * f * FEE
    return max(w, 0.), n1, n2
@njit(parallel=True)
def flat(hs, w, X, S, TS, O, H, L, C, Q24, DV, TI, risk, cm, PM, BT, fa=0):
    out = np.zeros((len(hs), 3))
    for k in prange(len(hs)): out[k, 0], out[k, 1], out[k, 2] = sw(hs[k] * 12 + 3, (hs[k] + 168) * 12, w, False, 0, 1., 1., .1, 1., 1., 0., X, S, TS, O, H, L, C, Q24, DV, TI, risk, cm, PM, BT)
    return out
@njit(parallel=True)
def held(E, hrs, w, LE, LX, back, X, S, TS, O, H, L, C, Q24, DV, TI, risk, cm, PM, BT, fa=0):
    out = np.zeros((len(E), 3))
    for k in prange(len(E)): st = E[k, 4]; out[k, 0], out[k, 1], out[k, 2] = sw(int(E[k, 0]), int(E[k, 0]) + int(hrs * 12), w, True, int(E[k, 1]), E[k, 2], E[k, 3], st, LE / st, LX / st, back, X, S, TS, O, H, L, C, Q24, DV, TI, risk, cm, PM, BT, (int(E[k, 0]) + 11) // 12 * 12 if fa > 0 else -1, fa)
    return out
@njit
def events(P, O, H, L, C, DV, GA, HR):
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
            if s * (c / e - 1) / st >= GA:
                k = b * 1000 + j
                if k not in seen: seen.add(k); out.append((float(b + 1), float(j), s, float(c), st, (b + 1 - b0) / 12.))
                break
    return out
@njit(parallel=True)
def forced(hs, at, w, X, S, TS, O, H, L, C, Q24, DV, TI, risk, cm, PM, BT):
    out = np.zeros((len(hs), 10))
    for k in prange(len(hs)): out[k, 0] = sw(hs[k] * 12 + 3, (hs[k] + 168) * 12, w, False, 0, 1., 1., .1, 1., 1., 0., X, S, TS, O, H, L, C, Q24, DV, TI, risk, cm, PM, BT, (hs[k] + at[k]) * 12, 1, out[k, 1:])[0]
    return out
@njit(parallel=True)
def mfe(E, O, H, L, C, n):
    """들어간 뒤 따라가는 손절에 걸리기 전까지 가장 좋았던 이익(손절 폭 배수)과, 손절까지 들고 갔을 때의 이익."""
    out = np.zeros((len(E), 2))
    for k in prange(len(E)):
        b0, j, s, st = int(E[k, 0]), int(E[k, 1]), E[k, 2], E[k, 3]; e = best = last = O[b0, j]
        for b in range(b0, min(b0 + n, C.shape[0])):
            c = C[b, j]
            if not np.isfinite(c): break
            hi, lo = (H[b, j], L[b, j]) if s > 0 else (L[b, j], H[b, j]); line = best * (1 - s * st); last = c
            if s * (lo - line) <= 0: last = line; break
            if s * (hi - best) > 0: best = hi
        out[k, 0] = s * (best / e - 1) / st; out[k, 1] = s * (last / e - 1) / st
    return out
NO = -99.; PC = [("언제나", NO), ("이익일 때만", 0.), ("이익이 손절 폭 절반 넘을 때만", .5)]; HD = [("", 1), (", 6시간 뒤부터", 6)]
RUNS = [("유지 (지금)", (0, 0, 0, 0, NO, 1, 1.))]
RUNS += [(f"점수 차 {d:g} 넘으면, {p}{h}", (d, 0, 0, 0, g, k, 1.)) for d in (.25, .5, 1., 1.5, 2.) for p, g in PC for h, k in HD]
RUNS += [(f"점수 {nm}, {a}, {p}{h}", (0, t, x, 0, g, k, 1.)) for t, nm in ((1, "0.5 아래"), (2, "사라지면"), (3, "뒤집히면")) for x, a in ((0, "갈아타기"), (1, "닫기")) for p, g in PC[:2] for h, k in HD]
RUNS += [(f"이익이 손절 폭 {g:g}배면 다른 코인{nm}", (0, 0, 0, g, NO, 1, m)) for g in (.5, 1., 1.5, 2.) for nm, m in (("", 1.), (" (점수 2 이상)", 2.))]
Z7 = (0, 0, 0, 0, NO, 1, 1.)
RUNS += [(f"예측한 이익폭의 {k:g}배에서 확정, 다음 코인{nm}", Z7 + (k, 0, c)) for k in (.5, .75, 1., 1.5) for nm, c in (("", 24), (" (같은 코인도 됨)", 0))]
RUNS += [(f"변동폭에 맞춘 목표(손절 폭 {k:g}배)에서 확정, 다음 코인{nm}", Z7 + (0, k, c)) for k in (.5, 1., 1.5, 2., 3.) for nm, c in (("", 24), (" (같은 코인도 됨)", 0))]
RUNS += [(f"매시 기대값 비교: {nm}, 여유 {m:g}", Z7 + (0, 0, 0, k, m)) for k, nm in ((1, "천만 확률이 높으면 갈아타기"), (2, "평균 금액이 높으면 갈아타기"), (3, "평균 금액이 지금보다 낮으면 현금"), (4, "평균 금액으로 셋 중 고르기")) for m in (0., .03, .08)]
RUNS += [(f"손절 1 : 목표 {r:g}{nf}{ns}", Z7 + (0, r, 24, 0, 0, f, sm)) for sm, ns in ((1, ''), (.5, ', 손절 폭 절반')) for f, nf in ((1, ', 손절선 고정'), (0, ', 손절선 따라감')) for r in (1., 1.5, 2., 3., 4.) if not (f == 0 and sm == 1 and r in (1., 1.5, 2., 3.))]
def bse(x, t, m, B_=500):
    k = (t // 4032).astype(int); u = np.unique(k); a = np.array([(x * m)[k == y].sum() for y in u]); n = np.array([m[k == y].sum() for y in u]); ix = np.random.default_rng(5).integers(0, len(u), (B_, len(u))); d = n[ix].sum(1); g = d > 0; return (a[ix].sum(1)[g] / d[g]).std() * 100
def table(title, f, t, A_, B2, runs):
    print(f"\n{title} | 앞 {A_.sum()} 뒤 {B2.sum()}\n  칸: 1천만% 탈락% 원금 아래% 중간값 평균(배) | 갈아탄 횟수. 차이는 유지와 같은 시작점끼리 %p", flush=True); base = None; out = []
    for nm, X in runs:
        x = f(np.array(tuple(X) + (0,) * (14 - len(X)), float)); w = x[:, 0]; y = np.array([w >= 2 - 1e-9, w < .05, w < 1.], float); base = (y, w) if base is None else base; d = (y - base[0]) * 1.; dw = w - base[1]; r = []
        for m in (A_, B2): r += [d[0][m].mean() * 100, bse(d[0], t, m), d[1][m].mean() * 100, bse(d[1], t, m), dw[m].mean() * 100, bse(dw, t, m)]
        c = lambda m: "%4.1f %4.1f %4.1f %.2f %.2f" % (y[0][m].mean() * 100, y[1][m].mean() * 100, y[2][m].mean() * 100, np.median(w[m]), w[m].mean()); out.append((r, nm, X))
        print(f"  {nm:36s} | 앞 {c(A_)} | 뒤 {c(B2)} | {x[:, 2].mean():4.1f} | 1천만 {r[0]:+5.1f}±{r[1]:.1f} {r[6]:+5.1f}±{r[7]:.1f} | 탈락 {r[2]:+5.1f}±{r[3]:.1f} {r[8]:+5.1f}±{r[9]:.1f} | 평균 {r[4]:+5.1f}±{r[5]:.1f} {r[10]:+5.1f}±{r[11]:.1f}", flush=True)
    ok = [nm for r, nm, _ in out[1:] if r[0] > 2 * r[1] and r[6] > 2 * r[7]]; bad = sum(r[0] < -2 * r[1] and r[6] < -2 * r[7] for r, _, _ in out[1:]); print("  두 기간 모두 오차의 두 배 넘게 오른 것:", len(ok), "/", len(out) - 1, ok, "| 두 기간 모두 두 배 넘게 내린 것:", bad); return out
ts = starts * 12.; ff = lambda S=P0, cm=1.: (lambda X: flat(starts, W[1]["START"], X, S, TS, O, H, L, C, q24, DV, TI, .9, cm, PM, BT))
NB = C.shape[0]; HN = DV.shape[0]; CB = CUT * 12
# ---- 예측 1: 진입 순간의 값으로 그 매매의 이익폭(손절 폭 배수)을 예측. 앞 기간으로만 맞춘다
def fx(h, j, s, y):
    b = (h + 1) * 12; c = lambda k, n: np.log(np.maximum(C[b - 1, k], 1e-12) / np.maximum(C[np.maximum(b - 1 - n * 12, 0), k], 1e-12)); d = np.maximum(DV[h, j], 1e-4); st = np.clip(DV[h, j] * 1.5, .01, .18)
    f = [np.minimum(np.abs(y), 5), np.log(st), s * c(j, 24) / d, s * c(j, 72) / (d * 1.732), s * c(j, 6) / (d * .5), s * c(HBI, 24) / .025, np.log(np.maximum(q24[h, j], 1e6) / 1e8)]
    f = [np.clip(np.nan_to_num(x), -6, 6) for x in f]; return np.stack([np.ones(len(h))] + f + [f[0] ** 2, f[1] ** 2, f[0] * f[1], f[2] ** 2, f[5] * f[0]], 1)
HBI = np.full(1, [n.split('-')[0] for n in G['names']].index('BTC'))
ev = []
for a in (0, 4):
    b = np.arange(1452, NB - 12, 12); j = P0[b, a].astype(int); y = P0[b, a + 1]; k = (j >= 0) & (np.abs(y) >= 1); b, j, y = b[k], j[k], y[k]; k = np.isfinite(O[b, j]); ev.append(np.stack([b[k], j[k], np.sign(y[k]), np.clip(DV[b[k] // 12 - 1, j[k]] * 1.5, .01, .18), np.abs(y[k])], 1))
EV = np.concatenate(ev); MF = mfe(EV, O, H, L, C, 2016); bb = EV[:, 0]; fa_, fb_ = bb + 2016 <= CB, (bb >= CB) & (bb + 2016 <= NB); FX = fx(EV[:, 0].astype(int) // 12 - 1, EV[:, 1].astype(int), EV[:, 2], EV[:, 4])
def ridge(X_, y_, l=30.): mu, sd = X_.mean(0), X_.std(0) + 1e-9; mu[0], sd[0] = 0, 1; Q = (X_ - mu) / sd; r = l * np.eye(Q.shape[1]); r[0, 0] = 0; c = np.linalg.solve(Q.T @ Q + r, Q.T @ y_); z = c / sd; z[0] = c[0] - (c[1:] * mu[1:] / sd[1:]).sum(); return z
w1 = ridge(FX[fa_], MF[fa_, 0]); p1 = FX @ w1; hh, jj = np.meshgrid(np.arange(121, HN), np.arange(C.shape[1]), indexing="ij"); tt = TS[np.minimum((hh + 1) * 12, NB - 1), jj].ravel()
PM = np.full((HN, C.shape[1]), np.median(MF[fa_, 0])); PM[121:] = np.clip(np.nan_to_num(fx(hh.ravel(), jj.ravel(), np.where(tt >= 0, 1., -1.), tt) @ w1), .2, 6.).reshape(hh.shape)
print("[예측 1] 진입 순간에 예측한 이익폭과 실제 (손절 폭 배수). 신호", fa_.sum(), fb_.sum(), "| 앞 평균 최대 이익폭", MF[fa_, 0].mean().round(2), "중간값", np.median(MF[fa_, 0]).round(2), "손절까지 들고 간 이익", MF[fa_, 1].mean().round(3), "| 뒤", MF[fb_, 0].mean().round(2), np.median(MF[fb_, 0]).round(2), MF[fb_, 1].mean().round(3))
def calib(nm, p, y, m):
    q_ = np.quantile(p[m], [.2, .4, .6, .8]); g = np.digitize(p[m], q_); print(f"  {nm}: 상관 {np.corrcoef(p[m], y[m])[0, 1]:+.3f} | 다섯 묶음 예측/실제:", " ".join("%.3f/%.3f" % (p[m][g == k].mean(), y[m][g == k].mean()) for k in range(5)), flush=True)
calib("앞 (맞춘 기간)", p1, MF[:, 0], fa_); calib("뒤 (처음 보는 기간)", p1, MF[:, 0], fb_)
@njit(parallel=True)
def ratio(E, O, H, L, C, n, R, k, trail, cost):
    """한 번의 매매: 손절 폭 k배(하루 변동폭의 1.5배 기준), 목표는 손절의 R배. 비용을 뺀 손익(손절 폭 배수)과 걸린 시간."""
    out = np.full((len(E), 2), np.nan)
    for m in prange(len(E)):
        b0, j, s, st = int(E[m, 0]), int(E[m, 1]), E[m, 2], min(.18, max(.01, E[m, 3] * k)); e = best = last = O[b0, j]; r = np.nan
        for b in range(b0, min(b0 + n, C.shape[0])):
            c = C[b, j]
            if not np.isfinite(c): break
            hi, lo = (H[b, j], L[b, j]) if s > 0 else (L[b, j], H[b, j]); line = (best if trail else e) * (1 - s * st); tp = e * (1 + s * R * st); last = c
            if s * (lo - line) <= 0: last = min(line, O[b, j]) if s > 0 else max(line, O[b, j]); break
            if R > 0 and s * (hi - tp) >= 0: last = tp; break
            if s * (hi - best) > 0: best = hi
        out[m, 0] = (s * (last / e - 1) - cost) / st; out[m, 1] = (b - b0 + 1) / 12.
    return out
print("\n[승률과 손익비] 매매 한 번 (봇의 진입 신호 그대로, 왕복 비용 0.32% 뺌, 최대 7일). 칸: 이긴 비율 / 본전이 되려면 필요한 비율 / 비용 뒤 평균 손익(손절 한 번의 손실 = 1)±오차 / 평균 시간. 신호는 가장 강한 코인만")
E1 = EV[:len(ev[0])]; m1, m2 = fa_[:len(E1)], fb_[:len(E1)]
for k in (1., .5, .25):
    for tr, nt in ((False, "손절선 고정"), (True, "손절선 따라감")):
        for r in (.5, 1., 1.5, 2., 3., 4., 0.):
            x = ratio(E1, O, H, L, C, 2016, r, k, tr, .0032); v = x[:, 0]; t_ = []
            for z, m in (("앞", m1), ("뒤", m2)): a, b_ = v[m][v[m] > 0].mean(), -v[m][v[m] <= 0].mean(); t_.append("%s %4.1f%% / %4.1f%% / %+.3f±%.3f / %3.0f시간" % (z, (v[m] > 0).mean() * 100, b_ / (a + b_) * 100, v[m].mean(), bse(v, E1[:, 0], m) / 100, x[m, 1].mean()))
            print(f"  손절 {k * 1.5:g}배 변동폭, {nt}, 목표 {'없음' if r == 0 else '%g배' % r}:", " | ".join(t_), flush=True)
# ---- 예측 2: 매시 지금 상태에서 유지할 때와 갈아탈 때의 끝 결과를 예측. 앞 기간의 라운드만으로 맞춘다
BT = np.zeros((4, 45)); X0 = np.array((0, 0, 0, 0, NO, 1, 1., 0, 0, 0, 0, 0, 0, 0), float); W_ = W[1]["START"]; BASE_ = flat(starts, W_, X0, P0, TS, O, H, L, C, q24, DV, TI, .9, 1., PM, BT)[:, 0]
rg = np.random.default_rng(11); hs2 = np.repeat(starts, 16); at = rg.integers(1, 166, len(hs2)); FO = forced(hs2, at, W_, X0, P0, TS, O, H, L, C, q24, DV, TI, .9, 1., PM, BT); ok_ = FO[:, 9] > 0; f8 = FO[:, 1:9]; yh = np.repeat(BASE_, 16); ys = FO[:, 0]
quad = np.stack([np.ones(len(f8))] + [f8[:, a] for a in range(8)] + [f8[:, a] * f8[:, c] for a in range(8) for c in range(a, 8)], 1); ina, inb = ok_ & (hs2 + 168 <= CUT), ok_ & (hs2 >= CUT); g1 = lambda v: (v >= 2 - 1e-9) * 1.
for n_, y_ in enumerate((g1(yh), g1(ys), yh, ys)): BT[n_] = ridge(quad[ina], y_[ina])
PV = quad @ BT.T; print("[예측 2] 매시 상태", ina.sum(), inb.sum(), "| 실제 평균: 유지 천만", g1(yh)[ina].mean().round(3), g1(yh)[inb].mean().round(3), "갈아타기", g1(ys)[ina].mean().round(3), g1(ys)[inb].mean().round(3), "| 평균 금액 유지", yh[ina].mean().round(3), yh[inb].mean().round(3), "갈아타기", ys[ina].mean().round(3), ys[inb].mean().round(3), "현금", f8[ina, 0].mean().round(3), f8[inb, 0].mean().round(3))
for nm, p, y in (("유지할 때 천만 확률", PV[:, 0], g1(yh)), ("유지할 때 평균 금액", PV[:, 2], yh), ("갈아타기가 더 나은 만큼 (천만 확률)", PV[:, 1] - PV[:, 0], g1(ys) - g1(yh)), ("갈아타기가 더 나은 만큼 (평균 금액)", PV[:, 3] - PV[:, 2], ys - yh), ("유지가 현금보다 나은 만큼 (평균 금액)", PV[:, 2] - f8[:, 0], yh - f8[:, 0])): calib(nm + " 앞", p, y, ina); calib(nm + " 뒤", p, y, inb)
wl = np.array([1.622, 136 / 168, .92, .07, 1.40, 2.07, 1.0166, .58]); print("[WLD의 지금 상태를 넣으면] 천만 확률 유지 %.3f 갈아타기 %.3f | 평균 금액 유지 %.3f 갈아타기 %.3f | 현금 1.61" % tuple(pred(wl, BT)))
RUN1 = one(P0, risk=.9)[:, 0]; print("맞춰 보기: contest17의 90%와 1천만%", f"{goal(RUN1)[A].mean() * 100:.1f}/{goal(RUN1)[B].mean() * 100:.1f}", flush=True)
o = table("[1] 라운드 처음부터", ff(), ts, A, B, RUNS)
NOW_ = dict(hrs=136.0, w=1.622, LE=4.834 * .10166, LX=6.15 * .10166, back=.07); E0 = np.array(events(P0, O, H, L, C, DV, GN, NOW_["hrs"])); te = E0[:, 0]; Ae, Be = te <= CUT * 12 - 136 * 12, te >= CUT * 12
fe = lambda S=P0, cm=1., fa=0: (lambda X: held(E0, NOW_["hrs"], NOW_["w"], NOW_["LE"], NOW_["LX"], NOW_["back"], X, S, TS, O, H, L, C, q24, DV, TI, .9, cm, PM, BT, fa))
o2 = table("[2] 지금 상태에서 (비슷한 과거 순간)", fe(), te, Ae, Be, RUNS)
sub = np.array([(lambda b, i, s: (1.0 <= s * TS[b, i] <= 1.9) and abs(P0[b, 1] if not (int(P0[b, 0]) == i) else P0[b, 5]) >= s * TS[b, i] + .4)((int(x[0]) + 11) // 12 * 12, int(x[1]), x[2]) for x in E0])
print("\n[세 선택] 지금 상태에서: 유지, 확정 후 현금, 확정 후 가장 강한 다른 코인 (평가금액 배수, 1.0 = 500만원)")
for nm, m0 in (("전체", np.ones(len(E0), bool)), ("WLD처럼 점수 1~1.9이고 0.4 넘게 강한 다른 코인이 있을 때", sub)):
    for c, fa in (("유지", 0), ("현금", 2), ("갈아타기", 1)):
        w = fe(fa=fa)(X0)[:, 0]; print(f"  {nm} {c}:", " | ".join("%s %d번 1천만 %.1f%% 원금 아래 %.1f%% 탈락 %.1f%% 평균 %.3f 중간값 %.3f 하위 25%% %.3f" % (z, (m & m0).sum(), (w[m & m0] >= 2 - 1e-9).mean() * 100, (w[m & m0] < 1).mean() * 100, (w[m & m0] < .05).mean() * 100, w[m & m0].mean(), np.median(w[m & m0]), np.quantile(w[m & m0], .25)) for z, m in (("앞", Ae), ("뒤", Be))), flush=True)
fa = 0
top = [(nm, X) for _, nm, X in sorted(o[1:], key=lambda z: -z[0][0])[:5]]; top += [(nm, X) for _, nm, X in sorted(o2[1:], key=lambda z: -z[0][0])[:3] if nm not in [t[0] for t in top]]; print("\n앞 기간에서 고른 것:", [t[0] for t in top])
table("[3] 처음부터, 비용 두 배", ff(cm=2.), ts, A, B, RUNS[:1] + top); table("[4] 처음부터, 코인의 80%가 하루씩 얇을 때", ff(arr2(.8)), ts, A, B, RUNS[:1] + top); table("[5] 지금 상태, 비용 두 배", fe(cm=2.), te, Ae, Be, RUNS[:1] + top)
