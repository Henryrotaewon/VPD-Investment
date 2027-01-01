"""18차: 라운드 중 +50%인 지금 확정할지 유지할지. 시작점이 아니라 '지금 상태'에서 비교한다 (주최자 질문, 2027-01-02 08:04 KST).
지금 상태(2027-01-02 08:01 KST 장부): 평가금액 1.5046배, WLD 숏, 평가금액 대비 5.29배(재투자 상한 6.15배), 손절 폭 10.17%, 현재가는 가장 좋았던 값에서 손절 폭의 0.215배 되돌림, 처음 진입가에서 손절 폭의 0.78배 이익, 144.9시간 남음.
비슷한 순간: 같은 전략(추세24/72, 문턱 1, BTC 방향)의 과거 진입이 손절되기 전에 처음으로 손절 폭의 0.78배 이익에 닿은 5분봉. 거기에 지금의 평가금액, 남은 시간, 손절 폭 대비 배율과 되돌림을 그대로 놓고, 그 뒤 실제 시세로 선택지를 같은 순간끼리 비교한다. 코인마다 변동성이 달라 거리는 모두 손절 폭 배수로 맞춘다.
다음 진입은 r2-v5 그대로(위험 90%, 12시간 비면 문턱 0, 24시간 비면 양쪽). 비용, 밀림, 구간표는 contest.py와 같다.
고르는 기준은 돌리기 전에 정함: 앞 60%와 뒤 40% 모두에서 1,000만원 확률이 유지보다 오차의 두 배 넘게 높을 때만 바꾼다.
'동전' 표는 들고 있는 방향과 다음 진입 방향을 무작위로 뒤집은 것: 방향을 맞히는 힘이 없다고 볼 때의 값.
실행: contest18.py 자료폴더
"""
from pathlib import Path
s = (Path(__file__).parent / "contest17.py").read_text(encoding="utf-8").split('RUNS = [')[0]; exec(compile(s, "contest17", "exec"))
tier2, slip = G["tier2"], G["slip"]; import math
W0 = 5e6 / 1357.
@njit
def cond(b0, i, s, p, st0, w, le, lx, back, hrs, act, frac, tm, lock, tp, ban_h, addmul, reinv, O, H, L, C, S, Q24, DV, TI, risk, cm):
    """act 0 유지, 1 지금 전량 확정 뒤 다시, 2 지금 전량 확정하고 멈춤. frac 지금 닫을 비율, tm 추적 거리 배수, lock 손절되어도 남길 평가금액(배수, 0이면 없음), tp 이 평가금액에 닿으면 전량 확정 뒤 다시 찾기, ban_h 닫은 코인을 다시 안 사는 시간, addmul 지금 더 늘릴 배율 배수, reinv 재투자"""
    FEE = .001 * cm; b1 = b0 + int(hrs * 12); h = b0 // 12 - 1; vol = Q24[h, i]; e = p; q = s * le * w / p; best = p * (1 + s * back * st0); stop = st0; lmax = lx; a0, mm = tier2(TI, i, lx * w * W0 / p, lx * w * W0); first = True; last = b0; ban = -1; bt = b0; low = w
    if addmul > 1:
        lmax = min(lx * addmul, a0); n = w * lmax - abs(q) * p
        if n > 0: f = p * (1 + s * cm * slip(n * W0, vol)); dq = s * n / f; w -= n * FEE; e = (e * q + f * dq) / (q + dq); q += dq
    if act > 0: frac = 1.
    if frac > 0:
        d = q * frac; f = p * (1 - s * cm * slip(abs(d) * p * W0, vol)); w += d * (f - e) - abs(d) * f * FEE; q -= d
        if frac >= 1: q = 0.; ban = i; bt = b0 + int(ban_h * 12)
    if act == 2: return w, w
    for b in range(b0, b1):
        h = b // 12 - 1
        if q == 0 and b % 12 == 0:
            u = (b - last) / 12.; a = 2 if u >= 24 else 0
            if b < bt and int(S[b, a]) == ban: a += 4
            j = int(S[b, a]); y = S[b, a + 1]
            if j >= 0 and abs(y) >= (1. if u < 12 else 1e-6) and np.isfinite(O[b, j]):
                s = 1. if y > 0 else -1.; st = min(.18, max(.01, DV[h, j] * 1.5)); want = risk / (st + .004)
                for _ in range(4): ml, mm = tier2(TI, j, want * w * W0 / O[b, j], want * w * W0); want = min(want, ml)
                if want >= 1:
                    vol = Q24[h, j]; n = w / (1 / want + FEE); e = O[b, j] * (1 + s * cm * slip(n * W0, vol)); q = s * n / e; w -= n * FEE; best = O[b, j]; stop = st; i = j; lmax = want; first = False
        if q == 0: continue
        last = b; s = 1. if q > 0 else -1.; o = O[b, i]; c = C[b, i]
        if not np.isfinite(c): continue
        hi, lo = (H[b, i], L[b, i]) if s > 0 else (L[b, i], H[b, i]); sl = cm * slip(abs(q) * o * W0, vol); w -= abs(q) * o * .0002 / 96
        k = tm if first else 1.; line = best * (1 - s * stop * k)
        if first and lock > 0: x = (lock - w) / q + e; line = max(line, x) if s > 0 else min(line, x)
        liq = (q * e - w) / (q - (mm + .0005) * abs(q)); hs = s * (lo - line) <= 0; hl = s * (lo - liq) <= 0
        if hl and not (hs and s * (line - liq) > 0 and s * (o - liq) > 0): return 0., 0.
        if hs:
            f = (min(line, o) if s > 0 else max(line, o)) * (1 - s * (2 * sl + .0005 * cm)); w += q * (f - e) - abs(q) * f * FEE; q = 0.; low = min(low, w); ban = i if first else -1; bt = b + int(ban_h * 12)
            if w < .003: return 0., 0.
            continue
        for gl in (tp, 2.):
            if gl <= 0 or (gl == tp and not first): continue
            g = ((gl - w) / q + e) / (1 - s * FEE) / (1 - s * sl)
            if g > 0 and s * (hi - g) >= 0:
                if gl == 2.: return 2., low
                w = gl; q = 0.; ban = i; bt = b + int(ban_h * 12); break
        if q == 0: continue
        if s * (hi - best) > 0: best = hi
        line = best * (1 - s * stop * k)
        if first and lock > 0: x = (lock - w) / q + e; line = max(line, x) if s > 0 else min(line, x)
        if s * (c - line) <= 0:
            f = c * (1 - s * sl); w += q * (f - e) - abs(q) * f * FEE; q = 0.; low = min(low, w); ban = i if first else -1; bt = b + int(ban_h * 12); continue
        if (reinv or not first) and b % 12 == 11:
            eq = w + q * (c - e); have = abs(q) * c
            if eq > 0 and have < .75 * eq * lmax:
                ml, mm2 = tier2(TI, i, eq * lmax * W0 / c, eq * lmax * W0); n = eq * min(lmax, ml) * .995 - have
                if n > 0: mm = mm2; f = c * (1 + s * cm * slip(n * W0, vol)); dq = s * n / f; w -= n * FEE; e = (e * q + f * dq) / (q + dq); q += dq
    if q != 0:
        f = C[b1 - 1, i]
        if not np.isfinite(f): f = e
        f *= 1 - s * cm * slip(abs(q) * f * W0, vol); w += q * (f - e) - abs(q) * f * FEE
    return max(w, 0.), low
@njit(parallel=True)
def allc(E, hrs, w, LE, LX, back, X, O, H, L, C, S, Q24, DV, TI, risk, cm):
    out = np.zeros(len(E))
    for a in prange(len(E)):
        st = E[a, 4]; out[a] = cond(int(E[a, 0]), int(E[a, 1]), E[a, 2], E[a, 3], st, w, LE / st, LX / st, back, hrs, int(X[0]), X[1], X[2], X[3], X[4], X[5], X[6], X[7] > 0, O, H, L, C, S, Q24, DV, TI, risk, cm)[0]
    return out
@njit
def events(P, O, H, L, C, DV, J0, GA, lo_, hi_, strict, HR):
    out = []; seen = set()
    for b0 in range(1452, C.shape[0] - int(HR * 12) - 12, 12):
        j = int(P[b0, 0])
        if j < 0 or abs(P[b0, 1]) < 1 or not np.isfinite(O[b0, j]): continue
        s = 1. if P[b0, 1] > 0 else -1.; st = min(.18, max(.01, DV[b0 // 12 - 1, j] * 1.5)); e = O[b0, j]; best = e
        for b in range(b0, min(b0 + 168 * 12, C.shape[0] - int(HR * 12) - 12)):
            c = C[b, j]
            if not np.isfinite(c): break
            hi, lo = (H[b, j], L[b, j]) if s > 0 else (L[b, j], H[b, j])
            if s * (lo - best * (1 - s * stop_(st))) <= 0: break
            if s * (hi - best) > 0: best = hi
            g = s * (c / e - 1) / st; r = s * (best - c) / c / st
            if (g >= GA if not strict else (lo_ <= g <= hi_ and .12 <= r <= .32)):
                k = b * 1000 + j
                if k not in seen: seen.add(k); out.append((float(b + 1), float(j), s, float(c), st, (b + 1 - b0) / 12.))
                break
    return out
@njit
def stop_(x): return x
WN, HRN, LE, LX, BK = 1.5046, 144.9, 5.29 * .10166, 6.15 * .10166, .215
P0 = arr2(0); EV = {nm: np.array(events(P0, O, H, L, C, DV, 0, .78, .6, .95, strict, HRN)) for nm, strict in (("첫 도달", False), ("되돌림까지 비슷", True))}
NO = 0.
# act, frac, tm, lock, tp, ban_h, addmul, reinv
RUNS = [("유지 (지금)", (0, 0, 1, 0, 0, 0, 1, 1)), ("전량 확정, 다음 정각부터 다시", (1, 1, 1, 0, 0, 0, 1, 1)), ("전량 확정, 같은 코인 24시간 제외", (1, 1, 1, 0, 0, 24, 1, 1)), ("절반 확정, 나머지 유지", (0, .5, 1, 0, 0, 0, 1, 0)), ("3분의 1 확정, 나머지 유지", (0, .333, 1, 0, 0, 0, 1, 0)),
        ("손절 거리 4분의 3", (0, 0, .75, 0, 0, 0, 1, 1)), ("손절 거리 절반", (0, 0, .5, 0, 0, 0, 1, 1)), ("손절 거리 3분의 1", (0, 0, .333, 0, 0, 0, 1, 1)), ("500만원은 남게 손절", (0, 0, 1, 1., 0, 0, 1, 1)), ("600만원은 남게 손절", (0, 0, 1, 1.2, 0, 0, 1, 1)),
        ("유지, 이익 재투자만 끔", (0, 0, 1, 0, 0, 0, 1, 0)), ("지금 1.38배로 늘림 (위험 90%)", (0, 0, 1, 0, 0, 0, .9 / .65, 1)), ("175%에서 확정 뒤 다시", (0, 0, 1, 0, 1.75, 0, 1, 1)), ("확정하고 라운드 멈춤", (2, 1, 1, 0, 0, 0, 1, 1))]
def bse(x, t, m, B_=500):                                                             # 2주 덩어리
    k = (t // (336 * 12)).astype(int); u = np.unique(k); a = np.array([(x * m)[k == y].sum() for y in u]); n = np.array([m[k == y].sum() for y in u]); ix = np.random.default_rng(5).integers(0, len(u), (B_, len(u))); d = n[ix].sum(1); g = d > 0; return (a[ix].sum(1)[g] / d[g]).std() * 100
def show(title, E, flip=0, cm=1, runs=RUNS, M=None, hrs=HRN, w=WN):
    c0, c1 = CUT * 12 - int(hrs * 12), CUT * 12; t = E[:, 0]; A_, B2 = t <= c0, t >= c1; g = W[1]; res = []
    print(f"\n{title} | 순간 앞 {A_.sum()} 뒤 {B2.sum()} (2주 덩어리 {len(np.unique(t[A_] // 4032))}/{len(np.unique(t[B2] // 4032))})\n  칸: 1천만% 탈락% 500만원 아래% 중간값 평균(배). 차이는 유지와 같은 순간끼리 %p", flush=True); base = None
    for nm, X in runs:
        r = []
        for f in range(max(flip, 1)):
            E2, S_ = E.copy(), P0
            if flip: rg = np.random.default_rng(f); E2[:, 2] *= rg.choice([-1., 1.], len(E)); S_ = P0.copy(); S_[:, 1::2] *= rg.choice([-1., 1.], (len(P0), 1))
            r.append(allc(E2, hrs, w, LE, LX, BK, np.array(X, float), *(g[x] for x in "OHLC"), S_, q24, DV, TI, .9, float(cm)))
        r = np.array(r); G_, D_, U_ = (r >= 2 - 1e-9).mean(0), (r < .05).mean(0), (r < 1.).mean(0); base = (G_, D_) if base is None else base; cell_ = lambda m: "%4.1f %4.1f %4.1f %.2f %.2f" % (G_[m].mean() * 100, D_[m].mean() * 100, U_[m].mean() * 100, np.median(r[:, m]), r[:, m].mean())
        al = A_ | B2; print(f"  {nm:26s} | 앞 {cell_(A_)} | 뒤 {cell_(B2)} | 1천만 차이 " + " ".join("%+5.1f±%.1f" % ((G_ - base[0])[m].mean() * 100, bse(G_ - base[0], t, m)) for m in (A_, B2, al)) + " | 탈락 차이 %+5.1f±%.1f" % ((D_ - base[1])[al].mean() * 100, bse(D_ - base[1], t, al)) + " | 전체 %4.1f±%.1f" % (G_[al].mean() * 100, bse(G_, t, al)), flush=True)
E0, E1 = EV["첫 도달"], EV["되돌림까지 비슷"]; print("순간 수", len(E0), len(E1), "| 숏 비율", f"{(E0[:, 2] < 0).mean():.0%}", "| 진입 뒤 시간 중간", np.median(E0[:, 5]), "| 손절 폭 중간", np.median(E0[:, 4]).round(3))
show("[1] 비슷한 순간, 실제 시세", E0); show("[2] 동전 (방향을 무작위로 8번)", E0, flip=8); show("[3] 되돌림까지 비슷한 순간만", E1); show("[4] 숏이었던 순간만", E0[E0[:, 2] < 0]); show("[5] 손절 폭 7~14%였던 순간만", E0[(E0[:, 4] > .07) & (E0[:, 4] < .14)]); show("[6] 진입 뒤 24시간 안에 닿은 순간만", E0[E0[:, 5] <= 24]); show("[7] 비용 두 배", E0, cm=2)
