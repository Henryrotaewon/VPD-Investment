"""열린 포지션을 그대로 둘지 닫을지 비교하는 시험 (2026-12-25 13:40 상태).

1) 지금의 추세 점수를 엔진과 같은 식으로 계산해 적는다.
2) 과거에서 비슷한 처지(같은 방향 추세, 고점에서 비슷하게 밀림)를 찾아, 같은 크기의 포지션을 이어 가는 것과
   모두 닫고 v3 규칙(문턱 2.0, 손절 1.5배)으로 다음 신호를 기다리는 것을 남은 155시간 동안 비교한다.
3) 추세 점수가 약해지면 먼저 닫는 규칙이 처음부터 도는 대결에서 나은지 본다.
"""
import inspect, math, sys, time
from pathlib import Path
import numpy as np
sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parents[1])]
import backtest as B, engine as E

src = inspect.getsource(B.contest)
for a, b in (("tp=None):", "tp=None, init=None, S=None, fade=None, half=False):"),
             ("w, q, e, best, stop, i, ntr = 1.0, 0.0, 0.0, 0.0, 0.0, -1, 0", "w, q, e, best, stop, i, ntr = init or (1.0, 0.0, 0.0, 0.0, 0.0, -1, 0)"),
             ("range(h0, h0 + days * 24)", "range(h0, h0 + int(days * 24))"), ("(h0 + days * 24)", "(h0 + int(days * 24))"),
             ("        if q == 0 and J[h - 1] >= 0:", "        if q and fade is not None and (h > h0 or init is None) and np.sign(q) * S[h - 1, i] < fade and np.isfinite(O[t, i]):\n"
              "            f = O[t, i] * (1 - np.sign(q) * SLIP); w += q * (f - e) - abs(q) * f * FEE; q = 0.0\n        if q == 0 and J[h - 1] >= 0:")):
    assert a in src, a
    src = src.replace(a, b)
exec(src, B.__dict__); contest = B.contest

W, NOTIONAL, ENTRY, BEST, STOP = 4963454.57 / 5e6, 25600709 / 5e6, .0030343449 / .003117, .003275 / .003117, .0753720685


def snapshot():
    mk = E.Live(); now = int(time.time() * 1000); rows = []
    for s in dict.fromkeys(mk.universe(E.CFG) + ["PUMPUSDT"]):
        h = [k for k in mk.klines(s, "1h", limit=80) if k["end"] < now]; c = [k["c"] for k in h]; z, dv = E.signal(h)
        rows.append((s, z, dv or 0, *(100 * (c[-1] / c[-1 - n] - 1) for n in (1, 6, 24, 72))))
    print("== 지금 점수", E.iso(now)); print("종목 점수 하루변동성 1h 6h 24h 72h")
    for r in sorted(rows, key=lambda r: -abs(r[1])): print("%-10s %6.2f %.4f %6.2f %6.2f %6.2f %6.2f" % r)
    return next(r for r in rows if r[0] == "PUMPUSDT")


def main():
    z0 = snapshot()[1]; cand, A, uni = B.load(); F = B.features(A, uni); btc = cand.index("BTCUSDT"); H = B.N // 12; sp = (B.day(B.SPLIT) - B.day(B.D0)).days * 24
    v = F["v"]; z24, z72 = F["r24"] / (v * 24 ** .5), F["r72"] / (v * 72 ** .5); S = np.nan_to_num((.5 * z24 + .5 * z72) * (np.sign(z24) == np.sign(z72)))
    P2 = B.picks(F, btc, "trend", 2.0); dv = v * 24 ** .5; bs = np.sign(F["r24"][:, btc])
    hiH, loH = A[1].reshape(H, 12, -1).max(1), A[2].reshape(H, 12, -1).min(1); C = A[3][11::12]
    T = 155; pool = {"앞": [], "뒤": []}
    for h in range(96, H - T - 1):
        for i in range(len(cand)):
            z = S[h - 1, i]; s = np.sign(z)
            if not uni[h - 1, i] or s == 0 or s != bs[h - 1] or not .7 * abs(z0) <= abs(z) <= 1.3 * abs(z0) or i == btc: continue
            ext = np.nanmax(hiH[h - 12:h, i]) if s > 0 else np.nanmin(loH[h - 12:h, i]); back = s * (ext / C[h - 1, i] - 1) / dv[h - 1, i]
            if .4 <= back <= .9 and np.isfinite(A[0][h * 12, i]): pool["앞" if h < sp - T else "뒤"].append((h, i, s))
    print("== 비슷한 처지, 지금 점수 %.2f" % z0, {k: (len(x), "서로 다른 날", len({a[0] // 24 for a in x})) for k, x in pool.items()}, flush=True)
    g = np.random.default_rng(1)
    def init(h, i, s):
        p = A[0][h * 12, i]; q = s * NOTIONAL / p     # 손익 비율을 우리 포지션과 똑같이 맞춤
        return (W, q, p * (1 + s * (ENTRY - 1)), p * (1 + s * (BEST - 1)), STOP, i, 0)
    flat = W + NOTIONAL * (1 - ENTRY) - NOTIONAL * (B.FEE + B.SLIP)
    for name, x in pool.items():
        for side in ("롱과 숏", "롱만"):
            y = [a for a in x if side != "롱만" or a[2] > 0]
            if not y: continue
            y = [y[k] for k in g.choice(len(y), min(700, len(y)), replace=False)]
            for lab, f in (("그대로 둠", lambda h, i, s: contest(A, P2, h, 5, 1.5, hi=.18, days=T / 24, init=init(h, i, s))),
                           ("점수 0.5 아래면 닫음", lambda h, i, s: contest(A, P2, h, 5, 1.5, hi=.18, days=T / 24, init=init(h, i, s), S=S, fade=.5)),
                           ("지금 닫고 새 신호 대기", lambda h, i, s: contest(A, P2, h, 5, 1.5, hi=.18, days=T / 24, init=(flat, 0., 0., 0., 0., -1, 0)))):
                r = np.array([f(*a)[0] for a in y])
                print("%s %-7s %-14s n=%d 2배 %4.1f%% | 원금 미만 %4.1f%% | 20%%미만 %4.1f%% | 중간 %.2f | 평균 %.2f" % (name, side, lab, len(r), (r >= 2).mean() * 100, (r < 1).mean() * 100, (r < .2).mean() * 100, np.median(r), r.mean()), flush=True)
    print("== 처음부터 도는 대결에서 추세가 약해지면 닫기 (5배, 문턱 2.0, 손절 1.5배)")
    for fade in (None, 0, .5, 1.0):
        for n, a, b in (("앞", 96, sp - 168), ("뒤", sp, H - 168)):
            r = np.array([contest(A, P2, h, 5, 1.5, hi=.18, S=S, fade=fade) for h in range(a, b, 12)]); x = r[:, 0]
            print("%s 닫는 점수 %s 2배 %4.1f%% | 20%%미만 %4.1f%% | 중간 %.2f | 평균 %.2f | 거래 %.1f" % (n, fade, (x >= 2).mean() * 100, (x < .2).mean() * 100, np.median(x), x.mean(), r[:, 1].mean()), flush=True)


if __name__ == "__main__":
    main()
