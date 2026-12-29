"""6차: 최종 승자가 라운드 순위 점수(5·4·3·2·1)로 정해질 때, 목표 금액과 위험 크기를 바꾸면 기대 점수와 1위 확률이 어떻게 달라지는지.

우리 봇의 일주일 결과는 5차와 같은 시험(바이낸스로 기록, 두 한도 중 낮은 쪽)에서 나온 분포다. 상대 네 명은 알 수 없으므로 세 가지 판을 가정한다.
  예비판: 넷 모두 평균 -8%, 표준편차 12% (예비 라운드 4일차 -7.7, -13.8, -23.6%와 3일차 +6.7%를 보고 정한 가정)
  강자판: 셋은 예비판, 한 명은 평균 +20%, 표준편차 20%
  공격판: 넷 모두 우리의 지금 설정(위험 65%, 목표 1,000만원)과 같은 분포를 서로 독립으로
"""
import sys
from pathlib import Path
import numpy as np
SRC5 = (Path(__file__).parent / "contest5.py").read_text(encoding="utf-8").split("def show(")[0]
g5 = {"__name__": "w5", "__file__": __file__}; exec(compile(SRC5, "w5", "exec"), g5); g = g5["world"](*g5["NEW"]); P = g5["P"]
R = np.random.default_rng(11); M = 40000; ix = R.integers(0, len(g["starts"]), M)
RAW = R.standard_normal((M, 4)); IDX = R.integers(0, len(g["starts"]), (M, 4))
base = g["run"]("지금", **P, show=False)["w"]
calm = np.maximum(1 + -.08 + .12 * RAW, 0); strong = calm.copy(); strong[:, 0] = np.maximum(1.2 + .2 * RAW[:, 0], 0); wild = base[IDX]
FIELD = {"예비판": calm, "강자판": strong, "공격판": wild}
def points(w, riv): return 5 - (riv > w[:, None]).sum(1) - .5 * (riv == w[:, None]).sum(1)      # 같으면 반씩
def total(w, field):      # 같은 설정으로 세 라운드: 1·2·3배 점수 합계 1위 확률 (같으면 3라운드 점수)
    n = M // 3; me = np.zeros(n); them = np.zeros((n, 4))
    for r in range(3):
        a, b = w[r * n:(r + 1) * n], field[r * n:(r + 1) * n]; allw = np.c_[a, b] + 1e-9 * R.random((n, 5)); pt = 5 - (-allw).argsort(1).argsort(1); me = me + (r + 1) * pt[:, 0] * (1 + 1e-3 * (r == 2)); them = them + (r + 1) * pt[:, 1:] * (1 + 1e-3 * (r == 2))
    return (me > them.max(1)).mean()
print("%-26s | %-31s | %s" % ("설정", "본전 이상 / 목표 / 반토막 / 중간", " | ".join(f"{k}: 기대점수 1위% 꼴찌% 최종승% (고름/확인 점수)" for k in FIELD)))
sel = g["SEL"][ix]; con = g["CON"][ix]; res = []
for risk in (.65, .5, .35, .25, .15):
    for goal in (2., 1.5, 1.3, 1.2, 1.1):
        w = g["run"]("", **{**P, "risk": risk}, goal=goal, show=False)["w"]; x = w[ix]; t = []
        for k, f in FIELD.items():
            p = points(x, f); t.append("%.2f %3.0f %3.0f %3.0f (%.2f/%.2f)" % (p.mean(), (p >= 4.75).mean() * 100, (p <= 1.25).mean() * 100, total(x, f) * 100, p[sel].mean(), p[con].mean()))
        print("위험 %2.0f%% 목표 %3.0f%%%s | %3.0f %3.0f %3.0f %.2f | %s" % (risk * 100, (goal - 1) * 100, " <지금" if (risk, goal) == (.65, 2.) else "      ", (w >= 1).mean() * 100, (w >= goal - 1e-9).mean() * 100, (w < .5).mean() * 100, np.median(w), " | ".join(t)), flush=True)
S = g["SIG"]["추세24/72"]
for risk, goal in ((.65, 2.), (.35, 1.3), (.35, 1.2), (.25, 1.2)):      # 방향을 무작위로 정해도 같은가
    ws = [g["run"]("", **{**P, "btc": False, "risk": risk}, goal=goal, show=False, S=S * np.random.default_rng(s).choice([-1., 1.], S.shape))["w"] for s in range(4)]
    print("무작위 방향 위험 %.0f%% 목표 %.0f%%" % (risk * 100, (goal - 1) * 100), "기대점수", {k: round(float(np.mean([points(w[ix], f).mean() for w in ws])), 2) for k, f in FIELD.items()}, "본전 이상 %.0f%%" % (np.mean([(w >= 1).mean() for w in ws]) * 100))
