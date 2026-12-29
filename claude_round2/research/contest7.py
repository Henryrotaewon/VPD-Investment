"""7차: 6차에서 앞선 '이익이 나면 그 라운드를 잠그는' 방식을 흔들어 본다. 비용 두 배, 진입 5분 지연, 방향 무작위, 아주 잘하는 상대 하나(일주일 평균 +30%, 변동 20%)."""
from pathlib import Path
SRC6 = (Path(__file__).parent / "contest6_finals.py").read_text(encoding="utf-8").split('print("\\n[1]')[0]
def world(*subs):
    s = SRC6
    for a, b in subs: assert a in s, a; s = s.replace(a, b)
    if subs: s = s.replace("; assert np.allclose(old, new, atol=1e-6)", "")
    w = {"__name__": "w6", "__file__": __file__}; exec(compile(s, "contest6", "exec"), w); return w
def strong(w):
    np, rng, M = w["np"], w["rng"], w["M"]; x = np.cumsum(rng.normal(np.log(1.3) / 168, .2 / 168 ** .5, (M, 168)), 1); p = np.exp(np.hstack([np.zeros((M, 1)), x])); w["OPP"]["강자"] = w["OPP"]["조심"][:3] + [(p[:, -1], (1 - p / np.maximum.accumulate(p, 1)).max(1))]
SETS = [("지금 r2-v1: 위험 65%, +100%에서 멈춤", dict(risk=.65, goal=2.))] + [(f"위험 {r:.0%}, +{(go - 1) * 100:.0f}% 잠금", dict(risk=r, goal=go)) for r in (.35, .5, .65) for go in (1.05, 1.1, 1.15, 1.2, 1.25, 1.3)] + [("위험 50%, 손절 폭 2.0, +15% 잠금", dict(risk=.5, k=2., goal=1.15)), ("위험 50%, 손절 폭 2.0, +20% 잠금", dict(risk=.5, k=2., goal=1.2)), ("위험 80%, +20% 잠금", dict(risk=.8, goal=1.2))]
for lab, subs in (("기본", ()), ("비용 두 배", (("FEE = .001", "FEE = .002"), (".0002 / 96", ".0005 / 96"))), ("진입 5분 지연", (("(b % 12 == 0 or b == b0)", "(b % 12 == 1 or b == b0)"),))):
    print(f"\n######## {lab}"); w = world(*subs); strong(w)
    for nm, q in (SETS if lab == "기본" else [s for s in SETS if s[1]["risk"] in (.5, .65) and s[1]["goal"] in (1.1, 1.2, 2.) and "k" not in s[1]]): w["show"](nm, w["sim"](**q))
    if lab == "기본":
        np = w["np"]; print("\n방향 무작위 (여덟 번 평균)")
        for r, go in ((.65, 2.), (.5, 1.1), (.5, 1.2), (.65, 1.1), (.65, 1.2)):
            X = [w["sim"](risk=r, goal=go, S=w["S0"] * np.random.default_rng(s).choice([-1., 1.], w["S0"].shape), btc=False) for s in range(8)]
            P = {o: np.mean([1 + sum(w["beat"](x[:, 0], x[:, 2], *z).mean() for z in w["OPP"][o]) for x in X]) for o in w["OPP"]}
            print(f"  위험 {r:.0%} 잠금 {go}: 중간 {(np.mean([np.median(x[:, 0]) for x in X]) - 1) * 100:+.1f}% 손실 {np.mean([(x[:, 0] < 1).mean() for x in X]) * 100:.1f}% 점수", " ".join(f"{o} {P[o]:.2f}" for o in P))
        print("\n기간 여덟 토막별 손실 확률 (%)")
        f = np.minimum(w["starts"] * 8 // w["NH"], 7)
        for nm in ("지금 r2-v1: 위험 65%, +100%에서 멈춤", "위험 50%, +10% 잠금", "위험 50%, +20% 잠금", "위험 65%, +20% 잠금"): x = w["KEEP"][nm][0][:, 0]; print(f"  {nm}", " ".join(f"{(x[f == z] < 1).mean() * 100:.0f}" for z in range(8)))
