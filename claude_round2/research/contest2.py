"""2차: 1차에서 남은 후보의 조합. 가장 좋은 한 칸이 아니라 요소별 평균으로 고르고, 뒤 40%는 확인에만 쓴다.
점수 = 목표 도달 - 0.5 x 탈락 (2·3라운드를 이어 계산하므로 탈락은 최종 순위도 잃는다). 돌리기 전에 정한 기준."""
import itertools, sys
import numpy as np
from contest import CON, SEL, SIG, boot, run
F = dict(risk=(.5, .6, .7, .8), k=(1., 1.5, 2., 2.5), take=(0., 1., 2.), thr=(1.5, 2.), top=(20, 40))
R = []
for c in itertools.product(*F.values()):
    p = dict(zip(F, c)); d = run("", lev=0., show=False, **p); R.append((p, d))
sc = lambda d, s: d[s][0] - .5 * d[s][1]
print(f"\n조합 {len(R)}가지. 요소별 평균 (고름 | 확인): 목표 / 탈락 / 반토막")
for f, vs in F.items():
    for x in vs:
        g = [d for p, d in R if p[f] == x]; m = lambda s, i: np.mean([d[s][i] for d in g])
        print(f"{f:5s} {x:<4} | {m('고름',0):4.1f} / {m('고름',1):4.1f} / {m('고름',2):4.1f} | {m('확인',0):4.1f} / {m('확인',1):4.1f} / {m('확인',2):4.1f}")
print("\n고름 점수 상위 12 (확인은 참고)")
for p, d in sorted(R, key=lambda x: -sc(x[1], "고름"))[:12]: print(p, f"고름 {d['고름'][0]:.1f}/{d['고름'][1]:.1f}/{d['고름'][2]:.1f} 중간 {d['고름'][3]:.2f} | 확인 {d['확인'][0]:.1f}/{d['확인'][1]:.1f}/{d['확인'][2]:.1f} 중간 {d['확인'][3]:.2f}")
a, b = np.array([sc(d, "고름") for _, d in R]), np.array([sc(d, "확인") for _, d in R]); print(f"고름과 확인 점수의 상관 {np.corrcoef(a, b)[0, 1]:.2f}")
base = run("기준: 고정 7배 (1라운드)", lev=7.)["w"]
print("\n위험 비율별 (손절 1.5, 확정 없음, 문턱 2.0, 상위 40), 7배와의 목표 차이는 같은 시작점끼리")
for rk in (.5, .55, .6, .65, .7, .75, .8, .9):
    d = run(f"위험 {rk:.0%}", lev=0., risk=rk, take=0., top=40); g = (d["w"] >= 2 - 1e-9).astype(float) - (base >= 2 - 1e-9)
    print("      7배 대비 목표", " ".join(f"{n} {g[m].mean()*100:+.1f}±{boot(g, m):.1f}" for n, m in (("고름", SEL), ("확인", CON))))
print("\n무작위 방향 10번 평균 (같은 설정, 위험 65%)")
G = [run("", lev=0., risk=.65, take=0., top=40, btc=False, show=False, S=SIG["추세24/72"] * np.random.default_rng(s).choice([-1., 1.], SIG["추세24/72"].shape)) for s in range(10)]
for s in ("고름", "확인"): print(s, "목표", np.round([d[s][0] for d in G], 1), "평균", np.mean([d[s][0] for d in G]).round(1), "탈락", np.mean([d[s][1] for d in G]).round(1))
