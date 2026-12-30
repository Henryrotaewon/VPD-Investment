"""8차: 유지증거금률을 '두 표 가운데 높은 쪽'에서 매매원칙 2-2대로 'OKX 공식 표'로 바꾸면 도달 확률이 달라지는지. 배율 한도는 그대로 낮은 쪽(자체 제한)."""
from pathlib import Path
S5 = (Path(__file__).parent / "contest5.py").read_text(encoding="utf-8").split('a = show(world(')[0]; new5 = S5.replace("max(b, TB[j, k, 2])", "b"); assert new5 != S5; W = []
for lab, src in (("전: 두 표 중 높은 유지증거금률", S5), ("후: OKX 공식 유지증거금률", new5)):
    g5 = {"__name__": "w5", "__file__": __file__}; exec(compile(src, "w5", "exec"), g5); g = g5["world"](*g5["NEW"]); W.append(g5["show"](g, lab))
d = (W[1] >= 2 - 1e-9).astype(float) - (W[0] >= 2 - 1e-9); k = (W[1] < .05).astype(float) - (W[0] < .05); al = g["np"].ones(len(d), bool)
print("차이(같은 시작점) 1천만 %+.2f±%.2f%%p, 탈락 %+.2f±%.2f%%p, 결과가 달라진 시작점 %.2f%%" % (d.mean() * 100, g["boot"](d, al), k.mean() * 100, g["boot"](k, al), (abs(W[1] - W[0]) > 1e-9).mean() * 100))
