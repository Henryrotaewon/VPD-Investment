"""2차 연구: 남은 약 104시간, 4,839,769원에서 1위와 1,000만원을 노리는 설정 찾기.

데이터마이닝을 막으려고: 7/25~11/10을 고르는 구간, 11/10~12/23을 떼어 둔 확인 구간으로 나눔. 확인 구간은 후보를 고른 뒤 한 번만 봄.
시도한 설정 수를 함께 찍음. 이웃 설정(문턱, 손절 폭)에서도 버티는지 봄.

1위 확률 모델: 경쟁자 최종 평가금액 = 지금 값 + 정규분포(평균 0, 하루 변동 x √남은 날수). 하루 변동은 1~3일차 성적표의 하루 변화로 추정.
  즈니 1.0672 (하루 12.5%p), Jene 0.9306 (2.1%p), Perplexity 0.8684 (7.9%p), 오로라 0.7735 (8.7%p). 감도: 모두 하루 8%p / 16%p로도 계산.
  우리 결과 x(시작 500만원의 배수)마다 P(1위|x) = Π Φ((x - μi)/σi). 1,000만원에 닿으면 그 자리에서 멈춘다고 봄.
"""
import math, sys, time
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent))
import backtest as B

FEE, SLIP, INT5 = B.FEE, B.SLIP, B.INT5
W0, GOAL, HOURS, DAYS_LEFT = 4_839_769 / 5e6, 2.0, 104, 104 / 24
RIVALS = [(1.0672, .125), (0.9306, .021), (0.8684, .079), (0.7735, .087)]
Phi = np.vectorize(lambda z: .5 * (1 + math.erf(z / 2 ** .5)))


def p_first(x, model="기본"):
    x = np.asarray(x, float); p = np.ones_like(x)
    for mu, s in RIVALS:
        s = {"기본": s, "8%p": .08, "16%p": .16}[model] * DAYS_LEFT ** .5
        p *= Phi((x - mu) / s)
    return p


def contest(A, P, h0, lev=7, k=1.5, pyr=.75, lo=.02, hi=.18, take=1.0, frac=.5, be=.003, trail=.5,
            end_hours=0, behind_lev=None, behind_below=1.07, lock_above=None):
    """end_hours 안쪽에서: 평가금액이 behind_below 아래면 새 진입을 behind_lev 배로, lock_above 이상이면 정리하고 쉼."""
    O, H, L, C, _ = A; J, Dn, DV = P; w, q, e, best, stop, i, ntr, inpos = W0, 0.0, 0.0, 0.0, 0.0, -1, 0, 0
    took = False; floor = None; L0 = lev
    for h in range(h0, h0 + HOURS):
        t = h * 12; late = h0 + HOURS - h <= end_hours
        if late and lock_above and q == 0 and w >= lock_above:
            continue
        if late and lock_above and q:
            p = O[t, i]; eq = w + q * (p - e)
            if np.isfinite(p) and eq >= lock_above:
                f = p * (1 - np.sign(q) * SLIP); w += q * (f - e) - abs(q) * f * FEE; q = 0.0; continue
        if q == 0 and J[h - 1] >= 0:
            i = J[h - 1]; p = O[t, i]
            if np.isfinite(p):
                lev = behind_lev if (late and behind_lev and w < behind_below) else L0
                s = Dn[h - 1]; e = best = p * (1 + s * SLIP); n = w / (1 / lev + FEE); q = s * n / e; w -= n * FEE; ntr += 1
                stop = min(hi, max(lo, DV[h - 1] * k)); took = False; floor = None
        elif q and pyr and not took:
            p = O[t, i]; s = np.sign(q); eq = w + q * (p - e); have = abs(q) * p
            if have < pyr * eq * lev:
                f = p * (1 + s * SLIP); n = (eq - have / lev) / (1 / lev + FEE); dq = s * n / f; e = (e * q + f * dq) / (q + dq); q += dq; w -= n * FEE
        if q == 0: continue
        inpos += 1; s = 1 if q > 0 else -1
        o, hh, ll, c = O[t:t + 12, i], H[t:t + 12, i], L[t:t + 12, i], C[t:t + 12, i]
        for m in range(12):
            if not np.isfinite(c[m]): continue
            bad, top = (ll[m], hh[m]) if s > 0 else (hh[m], ll[m]); w -= abs(q) * o[m] * INT5
            ln = lambda: (lambda x: x if floor is None else (max(x, floor) if s > 0 else min(x, floor)))(best * (1 - s * stop * (trail if took else 1.0)))
            line = ln(); liq = (q * e - w) / (q - .015 * abs(q)); near = s * (line - liq) > 0
            if s * (bad - liq) <= 0:
                out = (min if s > 0 else max)(line, o[m], c[m]) if near else liq
                if s * (out - liq) <= 0: return 0.0, ntr, inpos
            x = None
            if s * (bad - line) <= 0: x = min(line, o[m], c[m]) if s > 0 else max(line, o[m], c[m])
            else:
                best = max(best, top) if s > 0 else min(best, top)
                if take and not took:
                    tp = e * (1 + s * take * stop)
                    if s * (top - tp) >= 0:
                        raw = tp if s * (o[m] - tp) < 0 else o[m]
                        f = raw * (1 - s * SLIP); dq = q * frac; w += dq * (f - e) - abs(dq) * f * FEE; q -= dq; took = True
                        floor = e * (1 + s * be)
                if s * (c[m] - ln()) <= 0: x = c[m]
            if x is None:
                f = c[m] * (1 - s * SLIP); net = w + q * (f - e) - abs(q) * f * FEE
                if net >= GOAL: return net, ntr, inpos
            else:
                f = x * (1 - s * SLIP); w += q * (f - e) - abs(q) * f * FEE; q = 0.0
                if w <= .005: return 0.0, ntr, inpos
                break
    if q: f = C[(h0 + HOURS) * 12 - 1, i] * (1 - np.sign(q) * SLIP); w += q * (f - e) - abs(q) * f * FEE
    return max(w, 0.0), ntr, inpos


t0 = time.time()
cand, A, uni = B.load(); F = B.features(A, uni); btc = cand.index("BTCUSDT"); NH = B.N // 12
C = A[3][11::12]; HH = np.nanmax(A[1].reshape(NH, 12, -1), 1); LL = np.nanmin(A[2].reshape(NH, 12, -1), 1)
hi72 = np.full_like(HH, np.nan); lo72 = np.full_like(LL, np.nan)
for h in range(72, NH):
    hi72[h] = np.nanmax(HH[h - 72:h], 0); lo72[h] = np.nanmin(LL[h - 72:h], 0)
qv = F["qv"]; qavg = np.array([np.nanmean(qv[max(0, h - 24):h], 0) if h else np.full(qv.shape[1], np.nan) for h in range(NH)])
v = F["v"]; z24, z72, z6 = F["r24"] / (v * 24 ** .5), F["r72"] / (v * 72 ** .5), F["r6"] / (v * 6 ** .5)
same = np.sign(z24) == np.sign(z72); bsign = np.sign(F["r24"][:, btc])[:, None]
with np.errstate(all="ignore"):
    RAW = {
        "추세": (.5 * z24 + .5 * z72) * same,
        "돌파72h": np.where(C > hi72, np.abs(z24), np.where(C < lo72, -np.abs(z24), 0.0)),
        "상대강도": (F["r24"] - F["r24"][:, btc:btc + 1]) / (v * 24 ** .5),
        "급변반전6h": -z6,
        "거래량+추세": (.5 * z24 + .5 * z72) * same * (qv > 3 * qavg),
        "가속": (z6 + z24 + z72) / 3 * same * (np.sign(z6) == np.sign(z24)),
    }


def pick(kind, z, btcf):
    s = RAW[kind]
    if btcf: s = s * (np.sign(s) == bsign)
    s = np.where(F["ok"] & np.isfinite(s) & (np.abs(s) >= z), s, 0.0); dv = np.nan_to_num(v * 24 ** .5)
    j = np.abs(s).argmax(1); r = np.arange(len(s)); d = np.sign(s[r, j]); return np.where(d != 0, j, -1), d, dv[r, j]


cut = (B.day("2026-11-10") - B.day(B.D0)).days * 24
SEL = list(range(96, cut - HOURS, 6)); HOLD = list(range(cut, NH - HOURS, 6))
print(f"준비 {time.time() - t0:.0f}초. 고르는 구간 시작 {len(SEL)}번(독립 약 {len(SEL) * 6 // HOURS}), 확인 구간 {len(HOLD)}번(독립 약 {len(HOLD) * 6 // HOURS})", flush=True)


def stats(r):
    x = r[:, 0]
    return dict(goal=(x >= GOAL).mean(), first=p_first(x).mean(), first8=p_first(x, "8%p").mean(), first16=p_first(x, "16%p").mean(),
                ko=(x < .05).mean(), big=(x < W0 * .8).mean(), med=np.median(x) / W0, hold=r[:, 2].mean() / HOURS)


def fmt(s):
    return "1위 %4.1f%% (8%%p %4.1f / 16%%p %4.1f) | 1,000만 %4.1f%% | 탈락 %4.1f%% | 20%%넘게손실 %4.1f%% | 중간 %.2f | 보유 %3.0f%%" % (
        s["first"] * 100, s["first8"] * 100, s["first16"] * 100, s["goal"] * 100, s["ko"] * 100, s["big"] * 100, s["med"], s["hold"] * 100)


PCACHE = {}
def P(kind, z, btcf):
    key = (kind, z, btcf)
    if key not in PCACHE: PCACHE[key] = pick(kind, z, btcf)
    return PCACHE[key]


def run(starts, kind, z, btcf, **kw):
    return stats(np.array([contest(A, P(kind, z, btcf), h, **kw) for h in starts]))


print("== 아무것도 안 함 (현금 유지):", fmt(stats(np.array([[W0, 0, 0]] * 10))), flush=True)
grid = []
for kind, zs in (("추세", (1.5, 2.0, 2.5)), ("돌파72h", (1.0, 2.0)), ("상대강도", (2.0, 3.0)), ("급변반전6h", (2.0, 3.0)),
                 ("거래량+추세", (1.0, 2.0)), ("가속", (1.5, 2.0))):
    for z in zs:
        for btcf in (True, False):
            for k in (1.0, 1.5):
                grid.append((kind, z, btcf, k))
print("== 고르는 구간 (7/25~11/10), 7배, v4 이익 확정. 시도 수", len(grid), flush=True)
res = {}
for g in grid:
    kind, z, btcf, k = g; s = run(SEL, kind, z, btcf, k=k); res[g] = s
    print(f"{kind:8s} 문턱{z} {'BTC같은방향' if btcf else 'BTC무관   '} 손절{k}: {fmt(s)}", flush=True)
base = ("추세", 2.0, True, 1.5)
score = lambda s: s["first"] + s["goal"]
top = sorted(res, key=lambda g: -score(res[g]))[:4]
print("== 고르는 구간 상위 4 (1위 확률 + 1,000만 확률 합 기준):", top, flush=True)
print("== 이웃 설정 점검 (문턱 ±, 손절 ±)", flush=True)
for g in top:
    kind, z, btcf, k = g; nb = [x for x in res if x[0] == kind and x[2] == btcf and x != g]
    print(f"{g}: 자신 {score(res[g]):.3f}, 이웃 평균 {np.mean([score(res[x]) for x in nb]):.3f}, 지금 방식 {score(res[base]):.3f}", flush=True)
print("== 확인 구간 (11/10~12/23), 한 번만", flush=True)
for g in [base] + [x for x in top if x != base]:
    kind, z, btcf, k = g
    print(f"{'지금 ' if g == base else ''}{g}: {fmt(run(HOLD, kind, z, btcf, k=k))}", flush=True)
best = top[0]
print("== 막판 운용 (확인 구간도 함께). 지금 방식과 고르는 구간 1등에 적용", flush=True)
END = [("없음", {}), ("마지막 24h 뒤지면 10배", dict(end_hours=24, behind_lev=10)), ("마지막 24h 뒤지면 15배", dict(end_hours=24, behind_lev=15)),
       ("마지막 36h 뒤지면 10배", dict(end_hours=36, behind_lev=10)), ("마지막 24h 1.4배 넘으면 정리", dict(end_hours=24, lock_above=1.4)),
       ("마지막 24h 뒤지면 10배 + 1.4배 넘으면 정리", dict(end_hours=24, behind_lev=10, lock_above=1.4))]
for g in dict.fromkeys([base, best]):
    kind, z, btcf, k = g
    for name, kw in END:
        a, b = run(SEL, kind, z, btcf, k=k, **kw), run(HOLD, kind, z, btcf, k=k, **kw)
        print(f"{g} {name:24s} 고르는: {fmt(a)}\n{'':60s} 확인: {fmt(b)}", flush=True)
print("== 배율 5/7/10 비교 (지금 신호, 두 구간)", flush=True)
for lev in (5, 7, 10):
    print(f"{lev}배 고르는: {fmt(run(SEL, *base[:3], k=1.5, lev=lev))}\n      확인: {fmt(run(HOLD, *base[:3], k=1.5, lev=lev))}", flush=True)
print(f"끝 {time.time() - t0:.0f}초", flush=True)
