"""남은 기간(12월 27일 14:40 ~ 1월 1일 01:26, 약 106시간)에 4,839,769원에서 1,000만원(2.07배)에 닿을 가능성을 설정별로 비교.

자료와 비용은 backtest.py와 같음 (선물 5분봉 7/25~12/23, 수수료 0.10%, 미끄러짐 0.08%, 이자, 교차 증거금 청산이면 전액 손실, 배율 5배).
6시간마다 새로 시작. 앞 기간(7~10월)과 뒤 기간(10~12월)을 나눠 봄. 106시간 구간은 겹치므로 독립된 표본은 앞 약 20개, 뒤 약 13개뿐.
"""
import sys
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent))
import backtest as B

FEE, SLIP, INT5 = B.FEE, B.SLIP, B.INT5
W0, GOAL, HOURS = 4_839_769 / 5e6, 2.0, 106


def contest(A, P, h0, lev=5, k=1.5, pyr=.75, lo=.02, hi=.18, take=None, frac=.5, be=.003, trail=1.0, refill_after_take=False):
    O, H, L, C, _ = A; J, Dn, DV = P; w, q, e, best, stop, i, ntr, inpos = W0, 0.0, 0.0, 0.0, 0.0, -1, 0, 0
    took = False; floor = None
    for h in range(h0, h0 + HOURS):
        t = h * 12
        if q == 0 and J[h - 1] >= 0:
            i = J[h - 1]; p = O[t, i]
            if np.isfinite(p):
                s = Dn[h - 1]; e = best = p * (1 + s * SLIP); n = w / (1 / lev + FEE); q = s * n / e; w -= n * FEE; ntr += 1
                stop = min(hi, max(lo, DV[h - 1] * k)); took = False; floor = None
        elif q and pyr and (refill_after_take or not took):
            p = O[t, i]; s = np.sign(q); eq = w + q * (p - e); have = abs(q) * p
            if have < pyr * eq * lev:
                f = p * (1 + s * SLIP); n = (eq - have / lev) / (1 / lev + FEE); dq = s * n / f; e = (e * q + f * dq) / (q + dq); q += dq; w -= n * FEE
        if q == 0: continue
        inpos += 1
        s = 1 if q > 0 else -1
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


cand, A, uni = B.load(); F = B.features(A, uni); btc = cand.index("BTCUSDT"); H = B.N // 12; sp = (B.day(B.SPLIT) - B.day(B.D0)).days * 24
PS = {}
for kind in ("trend", "trend_nobtc"):
    for z in ((2.0, 1.5, 1.0, 0.5) if __name__ == "__main__" else (2.0,)):
        PS[kind, z] = B.picks(F, btc, kind, z)
TAKES = {"v4": dict(take=1.0, trail=.5), "확정없음": {}, "v4+재투자": dict(take=1.0, trail=.5, refill_after_take=True)}
starts = [list(range(96, sp - HOURS, 6)), list(range(sp, H - HOURS, 6))]


def row(name, P, **kw):
    out = []
    for c in starts:
        r = np.array([contest(A, P, h, **kw) for h in c]); x = r[:, 0]; g = x >= GOAL; n = len(x)
        se = (g.mean() * (1 - g.mean()) / max(1, n * 6 / HOURS)) ** .5 * 100      # 겹침을 감안한 대략의 표준오차
        out.append("목표 %4.1f%%(±%2.0f) | 20%%넘게 손실 %4.1f%% | 탈락 %4.1f%% | 중간 %.3f | 보유 %3.0f%% | 거래 %.1f" % (
            g.mean() * 100, se, (x < W0 * .8).mean() * 100, (x < .05).mean() * 100, np.median(x) / W0, r[:, 2].mean() / HOURS * 100, r[:, 1].mean()))
    print(f"{name:34s} 앞: {out[0]}   뒤: {out[1]}", flush=True)


print("시작 수", [len(c) for c in starts], "(6시간 간격, 106시간 구간)", flush=True)
for k in ((1.5, 1.0) if __name__ == "__main__" else ()):
    for (kind, z), P in PS.items():
        for tn, kw in TAKES.items():
            row(f"{'BTC같은방향' if kind == 'trend' else 'BTC조건없음'} 문턱{z} 손절{k} {tn}", P, k=k, **kw)
