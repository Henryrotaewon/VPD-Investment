"""4차: 호가가 두꺼운 코인만 쓸 때. 과거 호가가 없어, 지금 OKX가 50배 이상을 허용하는 코인(호가 시험에서 두꺼웠던 코인과 일치)으로 대신한다.
이 분류는 지금 기준이라 과거에도 두꺼웠다는 보장은 없다."""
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
A = ("OK = (rank < top) & (q24 >= minv) & np.isfinite(v)", "OK = (rank < top) & (q24 >= minv) & np.isfinite(v) & (TI[:, 0, 1] >= 50)")
g = world(A); run = g["run"]; al = np.ones(len(g["starts"]), bool)
for nm, q in (("두꺼운 코인만, 상위 20 안", {}), ("두꺼운 코인만, 상위 40 안", dict(top=40)), ("상위 40, 1천만 달러 이상", dict(top=40, minv=1e7)), ("상위 40, 위험 50%", dict(top=40, risk=.5)), ("상위 40, 위험 80%", dict(top=40, risk=.8)), ("상위 40, 문턱 1.0", dict(top=40, thr=1.)), ("상위 40, 문턱 2.0", dict(top=40, thr=2.)), ("상위 40, 손절 1.0", dict(top=40, k=1.)), ("상위 40, 손절 2.0", dict(top=40, k=2.))):
    w = run(nm, **{**P, **q})["w"]
    print("     전체 목표 %.1f±%.1f 탈락 %.1f±%.1f 반토막 %.1f 중간 %.2f" % ((w >= 2 - 1e-9).mean() * 100, g["boot"](w >= 2 - 1e-9, al), (w < .05).mean() * 100, g["boot"](w < .05, al), (w < .5).mean() * 100, np.median(w)))
S, rank, q24, v, DV, TI = (g[x] for x in ("SIG", "rank", "q24", "v", "DV", "TI")); S = S["추세24/72"]
ok = (rank < 40) & (q24 >= 2e7) & np.isfinite(v) & (TI[:, 0, 1] >= 50) & (np.sign(S) == np.sign(g["btc24"])[:, None]); X = np.where(ok, np.abs(S), 0); j = X.argmax(1); h = np.where(X.max(1) >= 1.5)[0]; st = np.clip(DV[h, j[h]] * 1.5, .01, .18)
print("신호 있는 시간", f"{len(h) / len(S):.0%}", "배율 10/25/50/75/90%", np.quantile(np.minimum(.65 / (st + .004), TI[j[h], 0, 1]), [.1, .25, .5, .75, .9]).round(1))
G = [run("", **{**P, "top": 40, "btc": False}, show=False, S=S * np.random.default_rng(s).choice([-1., 1.], S.shape)) for s in range(8)]
for s in ("고름", "확인"): print("무작위 방향", s, "목표 평균", np.mean([d[s][0] for d in G]).round(1), "범위", np.min([d[s][0] for d in G]).round(1), np.max([d[s][0] for d in G]).round(1), "탈락", np.mean([d[s][1] for d in G]).round(1))
