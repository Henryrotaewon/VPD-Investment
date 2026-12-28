"""5차: 바이낸스 선물로 기록할 때. 바이낸스 표(2026-11-30)에 있는 코인만, 배율은 OKX와 바이낸스 표 중 낮은 쪽, 유지증거금률은 높은 쪽. 호가 두께는 4차와 같은 대용 기준."""
import json, sys
from pathlib import Path
import numpy as np
H = Path(__file__).parent; SRC = (H / "contest.py").read_text(encoding="utf-8").split('if __name__ == "__main__":')[0]
sys.path.insert(0, str(H.parent)); P = dict(lev=0., risk=.65, k=1.5, take=0., thr=1.5, top=20)
TAB = '''
import market as MK
TB = np.zeros((J, 14, 3)); TB[:, :, 0] = -1
for a, n in enumerate(names):
    c = MK.contract(n)
    for k, row in enumerate(MK.TABLE[c[0]][:14] if c else []): TB[a, k] = row
INB = TB[:, 0, 0] > 0
print("OKX 코인", J, "중 바이낸스 표에도 있는 것", int(INB.sum()), "| 50배 이상:", int((TI[:, 0, 1] >= 50).sum()), "중", int((INB & (TI[:, 0, 1] >= 50)).sum()), "빠진 것", [names[a][:-10] for a in np.where(~INB & (TI[:, 0, 1] >= 50))[0]])

@njit
def tier2(TI, j, qty, usdt):
    a, b = tier(TI, j, qty)
    for k in range(14):
        if TB[j, k, 0] < 0: break
        if usdt <= TB[j, k, 0]: return min(a, TB[j, k, 1]), max(b, TB[j, k, 2])
    return 0., 1.

@njit
def slip('''
def world(*subs):
    s = SRC
    for a, b in subs:
        assert a in s, a
        s = s.replace(a, b, 1) if a == "\n@njit\ndef slip(" else s.replace(a, b)
    g = {"__name__": "w"}; exec(compile(s, "w", "exec"), g); return g
U = "OK = (rank < top) & (q24 >= minv) & np.isfinite(v)"
OLD = [(U, U + " & (TI[:, 0, 1] >= 50)")]
NEW = [(U, U + " & (TI[:, 0, 1] >= 50) & INB"), ("\n@njit\ndef slip(", TAB), ("tier(TI, j, want * w * W0 / O[b, j])", "tier2(TI, j, want * w * W0 / O[b, j], want * w * W0)"), ("tier(TI, i, eq * lmax * W0 / c)", "tier2(TI, i, eq * lmax * W0 / c, eq * lmax * W0)")]
def show(g, nm, **q):
    w = g["run"](nm, **{**P, **q})["w"]; al = np.ones(len(w), bool)
    print("     전체 목표 %.1f±%.1f 탈락 %.1f±%.1f 반토막 %.1f 중간 %.2f" % ((w >= 2 - 1e-9).mean() * 100, g["boot"](w >= 2 - 1e-9, al), (w < .05).mean() * 100, g["boot"](w < .05, al), (w < .5).mean() * 100, np.median(w))); return w
a = show(world(*OLD), "OKX로 기록 (지난 버전)"); g = world(*NEW); b = show(g, "바이낸스로 기록, 두 한도 중 낮은 쪽"); d = (b >= 2 - 1e-9).astype(float) - (a >= 2 - 1e-9)
print("     차이(같은 시작점) 목표 %+.1f±%.1f" % (d.mean() * 100, g["boot"](d, np.ones(len(d), bool))))
for nm, q in (("위험 50%", dict(risk=.5)), ("위험 80%", dict(risk=.8)), ("문턱 2.0", dict(thr=2.)), ("손절 2.0", dict(k=2.)), ("1라운드 규칙 7배", dict(lev=7., take=1., thr=2.))): show(g, nm, **q)
S = g["SIG"]["추세24/72"]; G = [g["run"]("", **{**P, "btc": False}, show=False, S=S * np.random.default_rng(s).choice([-1., 1.], S.shape)) for s in range(8)]
al = lambda d: (d["w"] >= 2 - 1e-9).mean() * 100
print("무작위 방향 전체 목표 평균 %.1f 범위 %.1f~%.1f" % (np.mean([al(x) for x in G]), min(al(x) for x in G), max(al(x) for x in G)))
rank, q24, v, DV, TI = (g[x] for x in ("rank", "q24", "v", "DV", "TI")); ok = (rank < 20) & (q24 >= 2e7) & np.isfinite(v) & (TI[:, 0, 1] >= 50) & g["INB"] & (np.sign(S) == np.sign(g["btc24"])[:, None]); X = np.where(ok, np.abs(S), 0); j = X.argmax(1); h = np.where(X.max(1) >= 1.5)[0]; st = np.clip(DV[h, j[h]] * 1.5, .01, .18)
L = []
for x, y, s in zip(h, j[h], st):
    w = .65 / (s + .004)
    for _ in range(4): w = min(w, g["tier2"](TI, y, w * 3700 / g["CH"][x, y], w * 3700.)[0])
    L.append(w)
L = np.array(L); print("신호 있는 시간", f"{len(h) / len(S):.0%}", "배율 10/25/50/75/90%", np.quantile(L, [.1, .25, .5, .75, .9]).round(1), "한도에 걸린 비율", f"{(L < .65 / (st + .004) - 1e-6).mean():.0%}")
