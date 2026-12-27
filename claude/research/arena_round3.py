"""3차 연구: 지금 상황(현금, 20시간 넘게 신호 없음, 조용한 BTC, 약 100시간 남음)에서 1위 확률을 가장 높이는 운용 규칙.

조건부 시작: 7/25~12/26 중 (a) 지금 규칙(추세 2.0, BTC 같은 방향)으로 직전 20시간 신호가 없고 (b) BTC 24시간 변동이 ±2% 안인 시각에서, 현금 4,839,769원으로 시작.
1위 확률: 경쟁자 최종 = 최신 값 + 정규분포. 최신 값 즈니 1.0672(12/27 07:28, 더 새 값 없음), Jene 0.9441(20:38), Perplexity 0.8662(20:45), 오로라 0.7735(07:32).
  하루 변동은 1~3일차 성적표에서 추정(즈니 12.5%p, Jene 2.1, Perplexity 7.9, 오로라 8.7). 감도: 모두 8%p, 모두 16%p, 즈니 +15% 앞서감.
검증: 2차 연구의 확인 구간(11/10~12/23)은 이미 봤으므로 새것이 아님. 대신 시간순 5구간으로 나눠 구간마다 지금 규칙을 이기는지 셈. 12/24~26 자료를 새로 붙임.
"""
import math, sys, time
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent))
import backtest as B
B.D1 = "2026-12-26"; B.N = int((B.day(B.D1) - B.day(B.D0)).days + 1) * 288

FEE, SLIP, INT5 = B.FEE, B.SLIP, B.INT5
W0, GOAL, HOURS = 4_839_769 / 5e6, 2.0, 100
Phi = np.vectorize(lambda z: .5 * (1 + math.erf(z / 2 ** .5)))
MODELS = {"기본": [(1.0672, .125), (0.9441, .021), (0.8662, .079), (0.7735, .087)],
          "모두8%p": [(1.0672, .08), (0.9441, .08), (0.8662, .08), (0.7735, .08)],
          "모두16%p": [(1.0672, .16), (0.9441, .16), (0.8662, .16), (0.7735, .16)],
          "즈니+15%": [(1.15, .125), (0.9441, .021), (0.8662, .079), (0.7735, .087)]}


def p_first(x, m="기본"):
    x = np.asarray(x, float); p = np.ones_like(x)
    for mu, s in MODELS[m]:
        p *= Phi((x - mu) / (s * (HOURS / 24) ** .5))
    return p


t0 = time.time()
cand, A, uni = B.load(); F = B.features(A, uni); btc = cand.index("BTCUSDT"); NH = B.N // 12
v = F["v"]; z24, z72, z6 = F["r24"] / (v * 24 ** .5), F["r72"] / (v * 72 ** .5), F["r6"] / (v * 6 ** .5)
same = np.sign(z24) == np.sign(z72); bs = np.sign(F["r24"][:, btc])[:, None]
with np.errstate(all="ignore"):
    RAW = {"추세BTC": (.5 * z24 + .5 * z72) * same * (np.sign(z24) == bs),
           "추세": (.5 * z24 + .5 * z72) * same,
           "상대강도BTC": ((F["r24"] - F["r24"][:, btc:btc + 1]) / (v * 24 ** .5)),
           "반전6h": -z6}
    RAW["상대강도BTC"] = RAW["상대강도BTC"] * (np.sign(RAW["상대강도BTC"]) == bs)
S = {k: np.where(F["ok"] & np.isfinite(x), x, 0.0) for k, x in RAW.items()}
DV = np.nan_to_num(v * 24 ** .5)
base_has = (np.abs(S["추세BTC"]) >= 2.0).any(1)
btc24 = np.abs(F["r24"][:, btc])
starts = [h for h in range(100, NH - HOURS) if not base_has[h - 21:h - 1].any() and btc24[h - 1] < .02]
starts = starts[::2]
edges = [B.day(d) for d in ("2026-07-25", "2026-08-25", "2026-09-25", "2026-10-25", "2026-11-25", "2026-12-27")]
fold = np.searchsorted([(e - edges[0]).days * 24 for e in edges[1:]], starts, side="right")
print(f"준비 {time.time() - t0:.0f}초. 조건부 시작 {len(starts)}번 (2시간 간격, 구간별 {np.bincount(fold, minlength=5).tolist()}), 독립 약 {len(starts) * 2 // HOURS}개", flush=True)


def contest(h0, kind="추세BTC", z=2.0, floor=None, T=24, force_left=None, lev=7, k=1.5, take=1.0, trail=.5,
            late_left=0, behind_lev=None, behind_below=1.07, lock_above=None, cash0=20):
    O, H, L, C, _ = A; Sk = S[kind]; w, q, e, best, stop, i, ntr, inpos = W0, 0.0, 0.0, 0.0, 0.0, -1, 0, 0
    took = False; fl = None; cash = cash0; L0 = lev
    for h in range(h0, h0 + HOURS):
        t = h * 12; left = h0 + HOURS - h; late = left <= late_left
        if late and lock_above and q == 0 and w >= lock_above: continue
        if late and lock_above and q:
            p = O[t, i]; eq = w + q * (p - e)
            if np.isfinite(p) and eq >= lock_above:
                f = p * (1 - np.sign(q) * SLIP); w += q * (f - e) - abs(q) * f * FEE; q = 0.0; cash = 0; continue
        if q == 0:
            zmin = z if floor is None else max(floor, z - (z - floor) * min(1.0, cash / T))
            if force_left is not None and left <= force_left: zmin = 1e-9
            row = np.abs(Sk[h - 1]); j = int(row.argmax())
            if row[j] >= zmin and row[j] > 0 and np.isfinite(O[t, j]):
                i = j; lev = behind_lev if (late and behind_lev and w < behind_below) else L0
                s = np.sign(Sk[h - 1, j]); p = O[t, i]; e = best = p * (1 + s * SLIP); n = w / (1 / lev + FEE); q = s * n / e; w -= n * FEE; ntr += 1
                stop = min(.18, max(.02, DV[h - 1, j] * k)); took = False; fl = None
            else:
                cash += 1; continue
        elif not took:
            p = O[t, i]; s = np.sign(q); eq = w + q * (p - e); have = abs(q) * p
            if have < .75 * eq * lev:
                f = p * (1 + s * SLIP); n = (eq - have / lev) / (1 / lev + FEE); dq = s * n / f; e = (e * q + f * dq) / (q + dq); q += dq; w -= n * FEE
        inpos += 1; s = 1 if q > 0 else -1
        o, hh, ll, c = O[t:t + 12, i], H[t:t + 12, i], L[t:t + 12, i], C[t:t + 12, i]
        for m in range(12):
            if not np.isfinite(c[m]): continue
            bad, top = (ll[m], hh[m]) if s > 0 else (hh[m], ll[m]); w -= abs(q) * o[m] * INT5
            ln = lambda: (lambda x: x if fl is None else (max(x, fl) if s > 0 else min(x, fl)))(best * (1 - s * stop * (trail if took else 1.0)))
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
                        f = raw * (1 - s * SLIP); dq = q * .5; w += dq * (f - e) - abs(dq) * f * FEE; q -= dq; took = True; fl = e * 1.003 ** s
                if s * (c[m] - ln()) <= 0: x = c[m]
            if x is None:
                f = c[m] * (1 - s * SLIP); net = w + q * (f - e) - abs(q) * f * FEE
                if net >= GOAL: return net, ntr, inpos
            else:
                f = x * (1 - s * SLIP); w += q * (f - e) - abs(q) * f * FEE; q = 0.0; cash = 0
                if w <= .005: return 0.0, ntr, inpos
                break
    if q: f = C[(h0 + HOURS) * 12 - 1, i] * (1 - np.sign(q) * SLIP); w += q * (f - e) - abs(q) * f * FEE
    return max(w, 0.0), ntr, inpos


def evaluate(name, **kw):
    r = np.array([contest(h, **kw) for h in starts]); x = r[:, 0]
    pf = {m: p_first(x, m) for m in MODELS}
    per = [pf["기본"][fold == f].mean() for f in range(5)]
    out = dict(name=name, first=pf["기본"].mean(), m8=pf["모두8%p"].mean(), m16=pf["모두16%p"].mean(), zn=pf["즈니+15%"].mean(),
               goal=(x >= GOAL).mean(), ko=(x < .05).mean(), big=(x < W0 * .8).mean(), never=(r[:, 1] == 0).mean(),
               hold=r[:, 2].mean() / HOURS, per=per, pf=pf["기본"])
    return out


def show(o, base=None):
    wins = "" if base is None else " | 지금보다 나은 구간 %d/5 (차이 %+.1f%%p, 쌍별 표준오차 %.1f%%p)" % (
        sum(a > b for a, b in zip(o["per"], base["per"])), (o["first"] - base["first"]) * 100,
        np.std(o["pf"] - base["pf"]) / (len(starts) * 2 / HOURS) ** .5 * 100)
    print(f"{o['name']:38s} 1위 {o['first'] * 100:4.1f}% (8%p {o['m8'] * 100:4.1f} / 16%p {o['m16'] * 100:4.1f} / 즈니+15 {o['zn'] * 100:4.1f}) "
          f"| 1,000만 {o['goal'] * 100:4.1f}% | 탈락 {o['ko'] * 100:4.1f}% | 20%넘게손실 {o['big'] * 100:4.1f}% | 끝까지 현금 {o['never'] * 100:4.1f}% | 보유 {o['hold'] * 100:3.0f}% "
          f"| 구간별 1위 {' '.join(f'{p * 100:.0f}' for p in o['per'])}{wins}", flush=True)


cash = dict(name="현금 유지", first=p_first(np.full(5, W0)).mean(), m8=p_first(np.full(5, W0), "모두8%p").mean(), m16=p_first(np.full(5, W0), "모두16%p").mean(),
            zn=p_first(np.full(5, W0), "즈니+15%").mean(), goal=0, ko=0, big=0, never=1, hold=0, per=[p_first(np.full(5, W0)).mean()] * 5, pf=np.full(len(starts), p_first(np.full(1, W0))[0]))
show(cash)
base = evaluate("지금 규칙 (추세BTC 2.0, 7배)"); show(base)
V = []
for kind in ("추세BTC", "추세", "상대강도BTC"):
    for floor in (1.5, 1.0, 0.5):
        for T in (24, 48):
            V.append((f"{kind} 문턱이 {T}h에 걸쳐 2.0→{floor}", dict(kind=kind, floor=floor, T=T)))
for kind in ("추세BTC", "추세"):
    for fl in (72, 48, 24):
        V.append((f"{kind} 남은 {fl}h부터 가장 강한 것 진입", dict(kind=kind, force_left=fl)))
V.append(("추세BTC 바로 가장 강한 것 진입", dict(kind="추세BTC", force_left=1000)))
V.append(("추세 바로 가장 강한 것 진입", dict(kind="추세", force_left=1000)))
V.append(("반전6h 문턱 2.0", dict(kind="반전6h", z=2.0)))
V.append(("반전6h 문턱 2.0→1.0 (24h)", dict(kind="반전6h", z=2.0, floor=1.0, T=24)))
print("== 진입 문턱 정책 (시도 수", len(V), ")", flush=True)
R = {}
for n, kw in V:
    R[n] = (evaluate(n, **kw), kw); show(R[n][0], base)
good = sorted(R, key=lambda n: -R[n][0]["first"])[:3]
print("== 상위 3에 배율·막판 규칙 덧붙임", flush=True)
for n in [None] + good:
    kw0 = {} if n is None else R[n][1]; nm = "지금 규칙" if n is None else n
    for tag, extra in (("배율5", dict(lev=5)), ("배율10", dict(lev=10)), ("남은36h 뒤지면 10배", dict(late_left=36, behind_lev=10)),
                       ("남은24h 1.3배 넘으면 정리", dict(late_left=24, lock_above=1.3)), ("남은24h 1.5배 넘으면 정리", dict(late_left=24, lock_above=1.5)),
                       ("뒤지면 10배 + 1.3배 넘으면 정리", dict(late_left=36, behind_lev=10, lock_above=1.3)), ("손절 1.0", dict(k=1.0)), ("이익확정 없음", dict(take=None))):
        show(evaluate(f"{nm} + {tag}", **kw0, **extra), base)
print(f"끝 {time.time() - t0:.0f}초", flush=True)
