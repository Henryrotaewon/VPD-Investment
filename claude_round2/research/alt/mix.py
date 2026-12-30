"""격차 거래에 돈의 일부를 떼어 두면 1,000만원 도달 확률이 어떻게 되나. 격차 거래의 일주일 수익률을 고정해 두고, 어느 정도 벌어야 지금 봇만 돌리는 것보다 나은지 본다."""
from pathlib import Path
p = Path(__file__).with_name("spot.py"); s = p.read_text(encoding="utf-8"); __file__ = str(p); a, b = s.index("Z = [np.load"), s.index("KEEP = {}"); c = s[s.index("def finish("):b]
exec(compile(s[:a] + c + s[b:s.index("OKB = lambda")], "mix", "exec")); t = np.arange(1, HRS + 1) / HRS
print("\n칸: 전체 1천만 도달 % / 본전 이상 % / 반토막 % / 순위 점수(상대 3가지)")
for f in (0., .1, .2, .3, .5, .7, 1.):
    for g in (0., .05, .1, .2, .3, .5, 1.):
        if f == 0 and g: continue
        w, d = finish(f * (1 + g) ** t + (1 - f) * fp); pts = [1 + sum(beat(w, d, *z) for z in OPP[o]) for o in OPP]; print(f"  격차 거래에 {f:.0%}, 일주일 +{g:.0%}: {(w >= 2 - 1e-9).mean() * 100:.0f} / {(w >= 1).mean() * 100:.0f} / {(w < .5).mean() * 100:.0f} / " + " ".join(f"{x.mean():.2f}" for x in pts), flush=True)
