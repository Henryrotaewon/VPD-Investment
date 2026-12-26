"""이익 확정 규칙(v4) 시험.

1) 실제 PUMP 거래(12월 25일 01:26 ~ 27일 01:13)를 바이낸스 현물 1분봉으로 실제 엔진의 replay()에 다시 넣어, 지금 규칙과 바꾼 규칙의 결과를 비교
2) backtest.py와 같은 자료(선물 5분봉, 7~12월)로 일주일 대결을 되풀이해 이익 확정 설정별 결과를 비교
"""
import json, sys, urllib.request
from pathlib import Path
import numpy as np
sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import engine as E, backtest as B

# ---------------------------------------------------------------- 1) PUMP 거래 다시 넣기
OPEN_MS = 1798129587000          # 2026-12-25 01:26:27 KST (거래 1번)
END_MS = 1798301640000 + 60_000  # 2026-12-27 01:14 KST
QTY, ENTRY, FX = 6092917.624395656, 0.003034344855309971, 1345.5


def pump_bars():
    out, t = [], OPEN_MS // 60_000 * 60_000
    while t < END_MS:
        u = f"https://data-api.binance.vision/api/v3/klines?symbol=PUMPUSDT&interval=1m&startTime={t}&limit=1000"
        k = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/1.0"}), timeout=30))
        if not k: break
        out += [dict(t=x[0], o=float(x[1]), h=float(x[2]), l=float(x[3]), c=float(x[4]), end=x[6]) for x in k if x[0] < END_MS]
        t = k[-1][0] + 60_000
    return out


def pump(bars, **cfg):
    c = dict(E.CFG, **cfg); a = E.Account(E.Account.fresh(OPEN_MS, FX, c), c)
    a.s["started_ms"], a.s["end_ms"] = 1798129573882, 1798734373882
    a.buy_or_short(OPEN_MS, "PUMPUSDT", QTY, ENTRY, .075, "PUMP 다시 넣기", lev=5.0)
    a.s["position"]["checked_ms"] = OPEN_MS
    a.replay(bars)
    eq = a.equity() if a.s["position"] else a.s["wallet_krw"]
    peak = max(b["h"] for b in bars)
    return eq, [(t["time_kst"][5:16], t["action"], round(t["price_usdt"], 7), t["reason"]) for t in a.new_trades[1:]], peak


try:
    bars = pump_bars(); print("PUMP 1분봉", len(bars), "개, 최고가", max(b["h"] for b in bars), flush=True)
    for name, kw in (("지금 규칙(v3, 손절 7.5%)", dict(take_at=None)),
                     ("0.5배에 절반 확정 + 본전 손절", dict(take_at=.5)),
                     ("0.75배에 절반 확정 + 본전 손절", dict(take_at=.75)),
                     ("1배에 절반 확정 + 본전 손절", dict(take_at=1.0)),
                     ("0.5배에 절반, 이후 손절 폭 절반", dict(take_at=.5, trail_after=.5)),
                     ("0.75배에 절반, 이후 손절 폭 절반", dict(take_at=.75, trail_after=.5)),
                     ("1배에 절반, 이후 손절 폭 절반", dict(take_at=1.0, trail_after=.5))):
        eq, tr, _ = pump(bars, **kw)
        print(f"PUMP {name:28s} 끝 평가 {eq:,.0f}원 ({(eq / 5e6 - 1) * 100:+.2f}%)", tr, flush=True)
except Exception as x:
    print("PUMP 다시 넣기 실패:", type(x).__name__, x, flush=True)

# ---------------------------------------------------------------- 2) 일주일 대결 되풀이
FEE, SLIP, INT5 = B.FEE, B.SLIP, B.INT5


def contest(A, P, h0, lev, k, pyr=.75, lo=.02, hi=.18, goal=2.0, days=7, take=None, frac=.5, be=.003, trail=1.0, w0=1.0):
    O, H, L, C, _ = A; J, Dn, DV = P; w, q, e, best, stop, i, ntr = w0, 0.0, 0.0, 0.0, 0.0, -1, 0
    took = False; floor = None
    for h in range(h0, h0 + days * 24):
        t = h * 12
        if q == 0 and J[h - 1] >= 0:
            i = J[h - 1]; p = O[t, i]
            if np.isfinite(p):
                s = Dn[h - 1]; e = best = p * (1 + s * SLIP); n = w / (1 / lev + FEE); q = s * n / e; w -= n * FEE; ntr += 1
                stop = min(hi, max(lo, DV[h - 1] * k)); took = False; floor = None
        elif q and pyr and not took:
            p = O[t, i]; s = np.sign(q); eq = w + q * (p - e); have = abs(q) * p
            if have < pyr * eq * lev:
                f = p * (1 + s * SLIP); n = (eq - have / lev) / (1 / lev + FEE); dq = s * n / f; e = (e * q + f * dq) / (q + dq); q += dq; w -= n * FEE
        if q == 0: continue
        s = 1 if q > 0 else -1
        o, hh, ll, c = O[t:t + 12, i], H[t:t + 12, i], L[t:t + 12, i], C[t:t + 12, i]
        for m in range(12):
            if not np.isfinite(c[m]): continue
            bad, top = (ll[m], hh[m]) if s > 0 else (hh[m], ll[m]); w -= abs(q) * o[m] * INT5
            ln = lambda: (lambda x: x if floor is None else (max(x, floor) if s > 0 else min(x, floor)))(best * (1 - s * stop * (trail if took else 1.0)))
            line = ln(); liq = (q * e - w) / (q - .015 * abs(q)); near = s * (line - liq) > 0
            if s * (bad - liq) <= 0:
                out = (min if s > 0 else max)(line, o[m], c[m]) if near else liq
                if s * (out - liq) <= 0: return 0.0, ntr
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
                if net >= goal: return net, ntr
            else:
                f = x * (1 - s * SLIP); w += q * (f - e) - abs(q) * f * FEE; q = 0.0
                if w <= .005: return 0.0, ntr
                break
    if q: f = C[(h0 + days * 24) * 12 - 1, i] * (1 - np.sign(q) * SLIP); w += q * (f - e) - abs(q) * f * FEE
    return max(w, 0.0), ntr


cand, A, uni = B.load(); F = B.features(A, uni); btc = cand.index("BTCUSDT"); H = B.N // 12; sp = (B.day(B.SPLIT) - B.day(B.D0)).days * 24
P = B.picks(F, btc, "trend", 2.0)


def run(name, days, goal, w0, **kw):
    out = []
    for a, b in ((96, sp - 24 * days), (sp, H - 24 * days)):
        r = np.array([contest(A, P, h, 5, 1.5, days=days, goal=goal, w0=w0, **kw)[0] for h in range(a, b, 12)])
        out.append("목표 %4.1f%% | 20%%넘게 손실 %4.1f%% | 손실 %4.1f%% | 중간 %.3f | 평균 %.3f" % (
            (r >= goal).mean() * 100, (r < w0 * .8).mean() * 100, (r < w0 * .999).mean() * 100, np.median(r), r.mean()))
    print(f"{name:26s} 앞: {out[0]}   뒤: {out[1]}", flush=True)


V = [("지금 규칙", {}), ("본전 손절만 (0.5배 뒤)", dict(take=.5, frac=0.0))]
for t in (.5, .75, 1.0):
    for tr in (1.0, .5):
        V.append((f"{t}배에 절반, 이후 손절x{tr}", dict(take=t, trail=tr)))
V.append(("0.5배에 1/3, 이후 손절x1", dict(take=.5, frac=1 / 3)))
for days, goal, w0, lab in ((7, 2.0, 1.0, "7일 대결, 2배 목표"), (4, 2.0, 0.968, "남은 4일, 4,839,769원에서 1,000만원 목표")):
    print("==", lab, flush=True)
    for n, kw in V: run(n, days, goal, w0, **kw)
