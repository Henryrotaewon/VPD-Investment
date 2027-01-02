"""24차: 신호가 나면 바로 사지 않고 유리한 가격에 걸어 두고 기다리기 (주최자 제안, 2027-01-02 11:20 KST). 숏은 거울처럼 뒤집는다.
거는 자리: 신호가보다 1~3틱 아래, 0.1~2% 아래, 20이평선(5분봉, 15분봉, 1시간봉)이 아래에 있으면 그 값, 지난 24시간 거래대금이 가장 두꺼운 가격대(3% 안)의 아래쪽 끝.
매매원칙 2-1, 3-1: 체결은 그 뒤에 받은 실제 호가로만, 수수료는 모두 시장가 요율. 그래서 '사는 데 드는 평균가가 건 값 이하가 된 순간'에 산 것으로 본다(가격이 건 값보다 밀림 폭만큼 더 내려와야 체결). 지정가 요율(0.02%)에 한 틱 지나가면 체결되는 실제 거래소식 계산은 참고로 따로 본다. 줄 서는 순서는 봉 자료로 알 수 없다.
기다려도 안 오면: 시장가로 들어가거나(시장가), 포기하고 다음 정각의 신호를 다시 본다(포기).
손절은 따로 본다: 손절선에 닿은 뒤 유리한 값을 기다리고, 시간이 지나거나 더 나빠지면 시장가.
고르는 기준은 돌리기 전에 정함: 앞 60%와 뒤 40% 모두에서 1,000만원 확률이 지금보다 오차의 두 배 넘게 높고, 비용 두 배와 얇은 호가에서도 오르면 넣는다. 실행: contest24.py 자료폴더
"""
from pathlib import Path
s = (Path(__file__).parent / "contest17.py").read_text(encoding="utf-8").split('RUNS = [')[0]; exec(compile(s, "contest17", "exec"))
import math; tier2, slip, CHH = G["tier2"], G["slip"], G["CH"]; W0 = 5e6 / 1346.; P0 = arr2(0)[:, :4]
ins = {x["instId"]: float(x["tickSz"]) for x in G["get"]("public/instruments?instType=SWAP") if x.get("tickSz")}; TK = np.array([ins.get(n, 0.) for n in G["names"]]); print("틱을 아는 코인", int((TK > 0).sum()), "/", J)
@njit
def spot(b, j, s, p, mode, a, C, QV, TK):
    """걸 값. 0이면 기다릴 자리가 없어 바로 산다"""
    if mode == 1: return p - s * a * TK[j]
    if mode == 2: return p * (1 - s * a)
    if mode == 3:                                                                     # a: 봉 길이(5분봉 수)
        t = 0.
        for i in range(20):
            x = C[b - 1 - int(i * a), j]
            if not np.isfinite(x): return 0.
            t += x
        t /= 20; return t if s * (p - t) > 0 else 0.
    if mode == 4:
        v = np.zeros(13)
        for i in range(b - 288, b):
            x = C[i, j]
            if np.isfinite(x):
                k = int(math.floor(s * (p - x) / p / .0025))
                if 0 <= k < 12: v[k] += QV[i, j]
        k = int(np.argmax(v[:12])); return p * (1 - s * .0025 * (k + 1)) if v[k] > 0 else 0.
    return 0.
@njit
def week(h0, hrs, w, mode, a, T, fb, sm, sa, sT, sx, risk, cm, mk, dl, S, O, H, L, C, QV, Q24, DV, TI, TK):
    """mode/a 걸 자리, T 기다릴 5분봉 수, fb 1 시장가 0 포기. sm 1이면 손절선에서 sa틱(음수면 비율) 유리한 값을 sT봉 기다리고 sx만큼 더 나빠지면 시장가. mk 1이면 지정가 요율과 한 틱 지나감"""
    FEE = .001 * cm; b0 = h0 * 12 + 3; b1 = (h0 + hrs) * 12; last = b0; q = e = best = stop = lmax = 0.; i = -1; mm = .02; vol = 1e8; pd = False; lim = 0.; pe = 0; ps = 0.; pst = 0.; pj = -1; hold = 0; sl0 = 0.; n1 = n2 = 0; wt = -1; wl = 0.; wx = 0.
    for b in range(b0, b1):
        h = b // 12 - 1; fresh = False
        if q == 0:
            if not pd and (b % 12 == dl or b == b0):
                u = (b - last) / 12.; c0 = 2 if u >= 24 else 0; j = int(S[b - dl, c0]); y = S[b - dl, c0 + 1]
                if j >= 0 and abs(y) >= (1. if u < 12 else 1e-6) and np.isfinite(O[b, j]):
                    ps = 1. if y > 0 else -1.; pj = j; pst = min(.18, max(.01, DV[h, j] * 1.5)); pd = True; lim = spot(b, j, ps, O[b, j], mode, a, C, QV, TK) if mode > 0 else 0.; pe = b + T; n1 += 1
            if pd:
                j = pj; o = O[b, j]
                if not np.isfinite(o): continue
                want = risk / (pst + .004)
                for _ in range(4): ml, mm = tier2(TI, j, want * w * W0 / o, want * w * W0); want = min(want, ml)
                if want < 1: pd = False; continue
                sl = cm * slip(w * want * W0, Q24[h, j]); f = 0.; fee = FEE
                if lim <= 0 or (b >= pe and fb == 1): f = o * (1 + ps * sl)
                elif b >= pe:
                    pd = False
                    if b % 12 != dl: continue
                    u = (b - last) / 12.; c0 = 2 if u >= 24 else 0; j = int(S[b - dl, c0]); y = S[b - dl, c0 + 1]     # 포기한 정각에 바로 다시 본다
                    if j < 0 or abs(y) < (1. if u < 12 else 1e-6) or not np.isfinite(O[b, j]): continue
                    ps = 1. if y > 0 else -1.; pj = j; pst = min(.18, max(.01, DV[h, j] * 1.5)); pd = True; o = O[b, j]; lim = spot(b, j, ps, o, mode, a, C, QV, TK); pe = b + T; n1 += 1; want = risk / (pst + .004)
                    for _ in range(4): ml, mm = tier2(TI, j, want * w * W0 / o, want * w * W0); want = min(want, ml)
                    if want < 1: pd = False; continue
                    sl = cm * slip(w * want * W0, Q24[h, j])
                    if lim <= 0: f = o * (1 + ps * sl)
                if f == 0.:
                    lo = L[b, j] if ps > 0 else H[b, j]
                    if mk:
                        if np.isfinite(lo) and ps * (lo - (lim - ps * TK[j])) <= 0: f = lim; fee = .0007; fresh = True; n2 += 1
                    elif ps * (o * (1 + ps * sl) - lim) <= 0: f = o * (1 + ps * sl); n2 += 1
                    elif np.isfinite(lo) and ps * (lo * (1 + ps * sl) - lim) <= 0: f = lim; fresh = True; n2 += 1
                if f == 0.: continue
                vol = Q24[h, j]; n = w / (1 / want + fee); e = f; q = ps * n / e; w -= n * fee; best = f if fresh else o; stop = pst; i = j; lmax = want; pd = False; wt = -1
        if q == 0: continue
        last = b; s = 1. if q > 0 else -1.; o = O[b, i]; c = C[b, i]
        if not np.isfinite(c): continue
        hi, lo = (H[b, i], L[b, i]) if s > 0 else (L[b, i], H[b, i]); sl = cm * slip(abs(q) * o * W0, vol); w -= abs(q) * o * .0002 / 96
        if fresh: hi = f if s * (f - c) > 0 else c                                         # 체결 전의 고점은 쓰지 않는다
        line = best * (1 - s * stop); liq = (q * e - w) / (q - (mm + .0005) * abs(q)); hs = s * (lo - line) <= 0 and wt < 0; hl = s * (lo - liq) <= 0
        if hl and not (hs and sm == 0 and s * (line - liq) > 0 and s * (o - liq) > 0) and not (wt >= 0 and s * (wx - liq) > 0 and s * (o - liq) > 0): return 0., n1, n2
        if wt >= 0:                                                                    # 손절선에 닿은 뒤 기다리는 중
            f = 0.; fee = FEE
            if s * (lo - wx) <= 0: f = (min(wx, o) if s > 0 else max(wx, o)) * (1 - s * (2 * sl + .0005 * cm))
            elif s * (hi * (1 - s * sl) - wl) >= 0: f = wl
            elif b - wt >= sT or b == b1 - 1: f = c * (1 - s * (2 * sl + .0005 * cm))
            if f > 0:
                w += q * (f - e) - abs(q) * f * FEE; q = 0.; wt = -1
                if w < .003: return 0., n1, n2
            continue
        if hs:
            x = min(line, o) if s > 0 else max(line, o)
            if sm == 0:
                f = x * (1 - s * (2 * sl + .0005 * cm)); w += q * (f - e) - abs(q) * f * FEE; q = 0.
                if w < .003: return 0., n1, n2
            else:
                wt = b; wl = x + s * (sa * TK[i] if sa > 0 else -sa * x); wx = x * (1 - s * sx)
                if s * (lo - wx) <= 0:                                                     # 손절선에 닿은 봉 안에서 이미 더 밀림
                    f = wx * (1 - s * (2 * sl + .0005 * cm)); w += q * (f - e) - abs(q) * f * FEE; q = 0.; wt = -1
                    if w < .003: return 0., n1, n2
            continue
        g = ((2. - w) / q + e) / (1 - s * FEE) / (1 - s * sl)
        if g > 0 and s * (hi - g) >= 0: return 2., n1, n2
        if s * (hi - best) > 0: best = hi
        line = best * (1 - s * stop)
        if s * (c - line) <= 0:
            if sm == 0: f = c * (1 - s * sl); w += q * (f - e) - abs(q) * f * FEE; q = 0.
            else: wt = b; wl = c + s * (sa * TK[i] if sa > 0 else -sa * c); wx = c * (1 - s * sx)
            continue
        if b % 12 == 11:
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
def weeks(hs, hrs, w, mode, a, T, fb, sm, sa, sT, sx, risk, cm, mk, dl, S, O, H, L, C, QV, Q24, DV, TI, TK):
    out = np.zeros((len(hs), 3))
    for k in prange(len(hs)): out[k, 0], out[k, 1], out[k, 2] = week(hs[k], hrs, w, mode, a, T, fb, sm, sa, sT, sx, risk, cm, mk, dl, S, O, H, L, C, QV, Q24, DV, TI, TK)
    return out
def one24(mode=0, a=0., T=12, fb=1, sm=0, sa=0., sT=1, sx=.01, cm=1., mk=0, S=None): return weeks(starts, 168, W[1]["START"], mode, float(a), T, fb, sm, float(sa), sT, float(sx), .9, float(cm), mk, 0, P0 if S is None else S, O, H, L, C, QV, q24, DV, TI, TK)
PL = [(f"{k}틱", 1, k) for k in (1, 2, 3, 5)] + [(f"{x:.1%}", 2, x) for x in (.001, .0025, .005, .01, .02)] + [(f"20이평 {n}", 3, k) for n, k in (("5분봉", 1), ("15분봉", 3), ("1시간봉", 12))] + [("두꺼운 매물대 아래", 4, 0)]
TM = [("5분", 1), ("15분", 3), ("1시간", 12), ("4시간", 48)]
E0 = [("지금 (바로 시장가)", {})]; EN = E0 + [(f"{nm}, {t} 뒤 {'시장가' if fb else '포기'}", dict(mode=m, a=a, T=T, fb=fb)) for nm, m, a in PL for t, T in TM for fb in (1, 0)]
ST = E0 + [("손절 5분 늦게 시장가 (기준)", dict(sm=1, sa=-9., sT=1, sx=.9))] + [(f"손절 {nm} 위, {t} 대기, {x:.1%} 더 밀리면 시장가", dict(sm=1, sa=a, sT=T, sx=x)) for nm, a in (("1틱", 1), ("3틱", 3), ("0.3%", -.003), ("1%", -.01)) for t, T in (("5분", 1), ("30분", 6), ("2시간", 24)) for x in (.005, .02)]
def table(title, runs, **q):
    print(f"\n{title}\n  칸: 1천만% 탈락% 중간값 평균(배) | 건 것 중 그 값에 산 비율. 차이는 지금과 같은 시작점끼리 %p", flush=True); base = None; out = []
    for nm, kw in runs:
        x = one24(**{**kw, **q}); w = x[:, 0]; base = w if base is None else base; d, k, v = goal(w) - goal(base), dead(w) - dead(base), (w - base)
        da, db = d[A].mean() * 100, d[B].mean() * 100; sa_, sb_ = se(d, A), se(d, B); out.append((da / max(sa_, 1e-9), da, db, sa_, sb_, nm, kw))
        print(f"  {nm:34s} | 앞 {cell(w, A)} | 뒤 {cell(w, B)} | {x[:, 2].sum() / max(x[:, 1].sum(), 1) * 100:3.0f}% | 1천만 {da:+5.1f}±{sa_:.1f} {db:+5.1f}±{sb_:.1f} | 탈락 {k.mean() * 100:+5.1f}±{se(k, ALL):.1f} | 평균 {v[A].mean() * 100:+5.1f}±{se(v, A):.1f} {v[B].mean() * 100:+5.1f}±{se(v, B):.1f}", flush=True)
    ok = [z[5] for z in out[1:] if z[1] > 2 * z[3] and z[2] > 2 * z[4]]; print("  두 기간 모두 오차의 두 배를 넘은 것:", len(ok), "/", len(out) - 1, ok); return out
print("맞춰 보기: 지금 전략 (contest17의 90%)", cell(np.minimum(one(P0 if False else arr2(0), risk=.9)[:, 0], 9), A))
# 놓친 거래: 신호가 난 정각마다, 건 값에 왔는지와 그 뒤 24시간의 움직임
h_ = np.arange(1452, N - 600, 12); j_ = P0[h_, 0].astype(int); y_ = P0[h_, 1]; m_ = (j_ >= 0) & (abs(y_) >= 1) & np.isfinite(O[h_, j_]) & np.isfinite(C[h_ + 287, j_]); h_, j_, y_ = h_[m_], j_[m_], y_[m_]; s_ = np.sign(y_); p_ = O[h_, j_]; r_ = s_ * (C[h_ + 287, j_] / p_ - 1) * 100
print(f"\n[놓친 거래] 신호 {len(h_)}번, 뒤 24시간 평균 움직임 {r_.mean():+.2f}%. 칸: 그 값이 온 비율 | 온 것의 24시간 (신호가 기준) | 안 온 것의 24시간 | 온 것을 그 값에 샀을 때 | 모두 바로 샀을 때")
for nm, m, a in PL:
    lm = np.array([spot(b, j, s, p, m, float(a), C, QV, TK) for b, j, s, p in zip(h_, j_, s_, p_)])
    for t, T_ in TM[:3]:
        ex = np.array([np.nanmin(s * np.array([L[x, j] if s > 0 else H[x, j] for x in range(b, b + T_)])) for b, j, s in zip(h_, j_, s_)]); g = lm > 0; hit = g & (ex <= s_ * lm * (1 - s_ * 6e-4)); ms = g & ~hit; gain = s_ * (C[h_ + 287, j_] / np.where(g, lm, 1) - 1) * 100
        print(f"  {nm:14s} {t:4s} | {hit.sum() / max(g.sum(), 1) * 100:3.0f}% | {r_[hit].mean():+5.2f}% | {r_[ms].mean():+5.2f}% | {gain[hit].mean():+5.2f}% | {r_[g].mean() - .06:+5.2f}%", flush=True)
print("\n시험한 설정", len(EN) - 1, "+ 손절", len(ST) - 1); o1 = table("[1] 살 때 기다리기", EN); o2 = table("[2] 손절할 때 기다리기", ST)
top = E0 + [(z[5], z[6]) for z in sorted(o1[1:], key=lambda z: -z[1])[:6]] + [(nm, kw) for nm, kw in EN[1:] if nm in ("1틱, 5분 뒤 시장가", "3틱, 15분 뒤 시장가", "0.2%, 15분 뒤 시장가")]; print("\n앞 기간에서 가장 높은 것:", top[1][0])
table("[3] 비용 두 배", top, cm=2.); table("[4] 코인의 80%가 하루씩 얇을 때", top, S=arr2(.8)[:, :4]); table("[5] 참고: 지정가 요율 0.02%, 한 틱 지나가면 체결로 볼 때", top, mk=1)
