"""23차: 헤지하면 더 안정적인가 (주최자 질문, 2027-01-02 08:17 KST). 코인 포지션에 BTC나 ETH 반대 포지션을 붙이거나, 가장 강한 코인 롱 + 가장 약한 코인 숏으로 짝을 짓는다.
모든 방식에서 '손절 한 번에 잃는 비율'(위험)을 똑같이 맞춰 비교한다. 헤지하면 합친 가격의 흔들림이 줄어 손절 폭이 좁아지고 그만큼 배율이 커지므로, 같은 위험의 헤지 없는 거래보다 나아야만 쓸모가 있다.
두 다리의 수수료, 추가 비용, 밀림, 펀딩(8시간 0.02%씩), 증거금을 모두 낸다. 손절과 강제청산은 5분봉 종가로 본다(두 코인의 봉 안 순서를 모르므로 헤지 없는 것도 같은 방식으로 다시 계산). 실행: contest23.py 자료폴더
"""
from pathlib import Path
s = (Path(__file__).parent / "contest17.py").read_text(encoding="utf-8").split('RUNS = [')[0]; exec(compile(s, "contest17", "exec"))
import math; tier2, slip = G["tier2"], G["slip"]; W0 = 5e6 / 1346.; CHL = np.log(G['CH']); HR1 = np.nan_to_num(np.diff(CHL, axis=0, prepend=CHL[:1])).astype(np.float64); BT = 0; ET = [n.split("-")[0] for n in G["names"]].index("ETH") if "ETH-USDT-SWAP" in G["names"] else 1
P0 = arr2(0)[:, :4]; XS = np.nan_to_num(.5 * (Z[24] + Z[72])).astype(np.float32)
@njit(parallel=True)
def ends(Q, BASE, HB):                                                                # 가장 강한 것과 가장 약한 것
    out = np.zeros((Q.shape[0], 4)); out[:, 0] = -1; out[:, 2] = -1
    for b in prange(Q.shape[0]):
        hi, lo = -1e9, 1e9
        for x in range(Q.shape[1]):
            if BASE[HB[b], x] and Q[b, x] != 0:
                if Q[b, x] > hi: hi = Q[b, x]; out[b, 0] = x; out[b, 1] = hi
                if Q[b, x] < lo: lo = Q[b, x]; out[b, 2] = x; out[b, 3] = lo
    return out
PR = ends(XS, BASE, HB)
@njit
def week(h0, hrs, w, goal, mode, hg, risk, cm, P, PR, O, C, HR1, Q24, TI, ET):
    """mode 0 코인만, 1 BTC 반대, 2 ETH 반대, 3 강한 것 롱 + 약한 것 숏. hg 베타로 맞춘 크기의 배수(3은 금액 비율)"""
    FEE = .001 * cm; b0 = h0 * 12 + 3; b1 = (h0 + hrs) * 12; last = b0; qa = qb = ea = eb = pa = pb = 0.; i = k = -1; best = W = lm = ia = ib = 0.; nt = 0; mm = .02
    for b in range(b0, b1):
        h = b // 12 - 1
        if qa == 0 and (b % 12 == 0 or b == b0):
            u = (b - last) / 12.; sb = 0.
            if mode < 3:
                a = 2 if u >= 24 else 0; i = int(P[b, a]); y = P[b, a + 1]; ok = i >= 0 and abs(y) >= (1. if u < 12 else 1e-6); sa = 1. if y > 0 else -1.; k = -1
                if mode > 0 and ok: k = 0 if mode == 1 else ET; k = -1 if k == i else k; sb = -sa
            else:
                i, k = int(PR[b, 0]), int(PR[b, 2]); ok = i >= 0 and k >= 0 and i != k and PR[b, 1] - PR[b, 3] >= (2. if u < 12 else 1e-6); sa, sb = 1., -1.
            if ok and np.isfinite(O[b, i]) and (k < 0 or np.isfinite(O[b, k])):
                x = HR1[h - 47:h + 1, i]; r = 0.
                if k >= 0:
                    z = HR1[h - 47:h + 1, k]; vz = z.var(); r = hg if mode == 3 else hg * max(0., ((x - x.mean()) * (z - z.mean())).mean() / vz) if vz > 0 else 0.
                    d = sa * x + r * sb * z; sd = d.std() * 24 ** .5
                else: sd = x.std() * 24 ** .5
                st = min(.18 * (1 + r), max(.01, 1.5 * sd)); want = risk / (st + .004 * (1 + r))
                for _ in range(4):
                    ml, mm = tier2(TI, i, want * w * W0 / O[b, i], want * w * W0); ok2 = ml >= 1
                    if r > 0:
                        m2, mb = tier2(TI, k, want * r * w * W0 / O[b, k], want * r * w * W0); ok2 = ok2 and m2 >= 1; cap = 1. / (1. / max(ml, 1.) + r / max(m2, 1.)); mm = max(mm, mb)
                    else: cap = ml
                    want = min(want, cap * .97)
                if ok2 and want >= .3:
                    n = want * w; fa = O[b, i] * (1 + sa * cm * slip(n * W0, Q24[h, i])); qa = sa * n / fa; ea = fa; w -= n * FEE; qb = 0.; pb = 1.
                    if r > 0: fb = O[b, k] * (1 + sb * cm * slip(n * r * W0, Q24[h, k])); qb = sb * n * r / fb; eb = fb; w -= n * r * FEE; pb = O[b, k]
                    ia, ib, R, W, best, lm, pa = O[b, i], pb, r, st, 0., want, O[b, i]; nt += 1
        if qa == 0: continue
        last = b
        if np.isfinite(C[b, i]): pa = C[b, i]
        if qb != 0 and np.isfinite(C[b, k]): pb = C[b, k]
        na, nb = abs(qa) * pa, abs(qb) * pb; w -= (na + nb) * .0002 / 96; eq = w + qa * (pa - ea) + (qb * (pb - eb) if qb != 0 else 0.)
        if eq <= (mm + .0005) * (na + nb): return 0., nt
        cl = na * (FEE + cm * slip(na * W0, Q24[h, i])) + (nb * (FEE + cm * slip(nb * W0, Q24[h, k])) if nb > 0 else 0.); sa = 1. if qa > 0 else -1.; rr = sa * (pa / ia - 1) + ((1. if qb > 0 else -1.) * R * (pb / ib - 1) if qb != 0 else 0.)
        if eq - cl >= goal: return goal, nt
        best = max(best, rr)
        if rr <= best - W or b == b1 - 1:
            w = eq - cl; qa = qb = 0.
            if w < .003: return 0., nt
            continue
        if b % 12 == 11 and na < .75 * eq * lm:
            g = eq * lm * .995 / na - 1; n = na * g; f = pa * (1 + sa * cm * slip(n * W0, Q24[h, i])); dq = sa * n / f; ea = (ea * qa + f * dq) / (qa + dq); qa += dq; w -= n * FEE
            if qb != 0: n = nb * g; s2 = 1. if qb > 0 else -1.; f = pb * (1 + s2 * cm * slip(n * W0, Q24[h, k])); dq = s2 * n / f; eb = (eb * qb + f * dq) / (qb + dq); qb += dq; w -= n * FEE
    return max(w, 0.), nt
@njit(parallel=True)
def weeks(hs, hrs, w, goal, mode, hg, risk, cm, P, PR, O, C, HR1, Q24, TI, ET):
    out = np.zeros((len(hs), 2))
    for a in prange(len(hs)): out[a, 0], out[a, 1] = week(hs[a], hrs, w, goal, mode, hg, risk, cm, P, PR, O, C, HR1, Q24, TI, ET)
    return out
MODES = [("헤지 없음", 0, 0.)] + [(f"BTC 반대 {x:.0%}", 1, x) for x in (.5, 1.)] + [(f"ETH 반대 {x:.0%}", 2, x) for x in (.5, 1.)] + [("강한 것 롱 + 약한 것 숏", 3, 1.)]
def show(title, hrs, w0, tgt, RK, cm=1.):
    print(f"\n{title}\n  칸(앞/뒤): 목표 도달% | 원금 95% 이상% | 반토막% | 탈락% | 중간값 | 거래 수. 차이는 같은 위험의 헤지 없음과 같은 시작점끼리 (도달, 95% 이상, 반토막)", flush=True)
    for rk in RK:
        base = None
        for nm, md, hg in MODES:
            x = weeks(starts, hrs, w0, tgt, md, hg, rk, cm, P0, PR, O, C, HR1, q24, TI, ET); w = x[:, 0]; y = np.array([w >= tgt - 1e-9, w >= .95, w < .5, w < .05], float); base = y if base is None else base; d = y - base
            print(f"  위험 {rk:.0%} {nm:14s} | " + " | ".join("%4.1f/%4.1f" % (v[A].mean() * 100, v[B].mean() * 100) for v in y) + " | %.2f/%.2f | %.1f" % (np.median(w[A]), np.median(w[B]), x[:, 1].mean()) + "".join(" | " + " ".join("%+5.1f±%.1f" % (d[q][m].mean() * 100, se(d[q], m)) for m in (A, B)) for q in range(3)), flush=True)
show("[1] 일주일, 목표 1,000만원", 168, W[1]["START"], 2., (.35, .65, .9)); show("[2] 445만원, 140시간, 목표 1,000만원", 140, .89, 2., (.35, .65, .9)); show("[3] 445만원, 24시간, 목표 510만원", 24, .89, 1.02, (.2, .35, .65, .9)); show("[4] 일주일, 목표 1,000만원, 비용 두 배", 168, W[1]["START"], 2., (.65, .9), 2.)
