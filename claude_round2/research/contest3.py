"""3차: 고른 설정 그대로와, 비용이 더 들거나 진입이 늦을 때의 결과, 실제로 쓰게 되는 배율 분포."""
import sys
from pathlib import Path
import numpy as np
SRC = (Path(__file__).parent / "contest.py").read_text(encoding="utf-8").split('if __name__ == "__main__":')[0]
P = dict(lev=0., risk=.65, k=1.5, take=0., thr=1.5, top=20)
def world(*subs):
    s = SRC
    for a, b in subs:
        assert a in s, a
        s = s.replace(a, b)
    g = {"__name__": "w"}; exec(compile(s, "w", "exec"), g); return g
g = world(); run = g["run"]
print("[A] 고른 설정과 옆 설정")
W = {}
for nm, q in (("고른 설정", {}), ("위험 60%", dict(risk=.6)), ("위험 70%", dict(risk=.7)), ("손절 1.25", dict(k=1.25)), ("손절 1.75", dict(k=1.75)), ("문턱 1.25", dict(thr=1.25)), ("문턱 1.75", dict(thr=1.75)), ("상위 30", dict(top=30)), ("상위 40", dict(top=40)), ("재투자 없음", dict(add=False)), ("BTC 무관", dict(btc=False))):
    W[nm] = run(nm, **{**P, **q})["w"]
w = W["고른 설정"]
b7 = run("1라운드 규칙 7배", lev=7.)["w"]
print("전체 기간 고른 설정: 목표 %.1f 탈락 %.1f 반토막(탈락 포함) %.1f 끝 금액 10/25/50/75%% %s" % ((w >= 2 - 1e-9).mean() * 100, (w < .05).mean() * 100, (w < .5).mean() * 100, np.quantile(w, [.1, .25, .5, .75]).round(2)))
al = np.ones(len(w), bool); print("전체 표준오차: 목표 ±%.1f 탈락 ±%.1f" % (g["boot"](w >= 2 - 1e-9, al), g["boot"](w < .05, al)))
S, rank, q24, v, DV, TI = (g[x] for x in ("SIG", "rank", "q24", "v", "DV", "TI")); S = S["추세24/72"]
ok = (rank < 20) & (q24 >= 2e7) & np.isfinite(v) & (np.sign(S) == np.sign(g["btc24"])[:, None]); A = np.where(ok, np.abs(S), 0); j = A.argmax(1); h = np.where(A.max(1) >= 1.5)[0]; st = np.clip(DV[h, j[h]] * 1.5, .01, .18)
L = np.minimum(.65 / (st + .004), TI[j[h], 0, 1]); print("신호가 있는 시간", f"{len(h) / len(S):.0%}", "| 배율 10/25/50/75/90%", np.quantile(L, [.1, .25, .5, .75, .9]).round(1), "| 거래소 한도에 걸린 비율", f"{(L >= TI[j[h], 0, 1] - 1e-9).mean():.0%}")
print("\n[B] 나쁜 가정")
for nm, sub in (("호가 밀림 2배", [("return min(.02, 3e-4 + 8e-4", "return min(.04, 6e-4 + 16e-4")]), ("펀딩 8시간 0.05%", [(".0002 / 96", ".0005 / 96")]), ("진입 5분 늦음", [("q == 0 and b % 12 == 0", "q == 0 and b % 12 == 1"), ("h = b // 12 - 1\n", "h = (b - 1) // 12 - 1\n")]),
                ("셋 다", [("return min(.02, 3e-4 + 8e-4", "return min(.04, 6e-4 + 16e-4"), (".0002 / 96", ".0005 / 96"), ("q == 0 and b % 12 == 0", "q == 0 and b % 12 == 1"), ("h = b // 12 - 1\n", "h = (b - 1) // 12 - 1\n")])):
    world(*sub)["run"](nm, **P)
