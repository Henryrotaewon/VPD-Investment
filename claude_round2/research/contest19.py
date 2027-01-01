"""19차: WLD가 손절되어 약 450만원(0.89배)이 남았을 때 다음 진입의 위험을 얼마로 할지. 1,000만원까지 2.25배가 필요하다 (주최자 질문, 2027-01-02 08:08 KST).
현금으로 그 금액과 남은 시간에서 시작하는 모든 시작점(4,248번 안팎)에서 비교. 고르는 기준은 18차와 같다: 앞뒤 기간 모두 90%보다 오차의 두 배 넘게 나아야 바꾼다. 실행: contest19.py 자료폴더
"""
from pathlib import Path
s = (Path(__file__).parent / "contest17.py").read_text(encoding="utf-8").split('RUNS = [')[0]; exec(compile(s, "contest17", "exec"))
RUNS = [("90% (지금)", dict(risk=.9))] + [(f"{r:.0%}", dict(risk=r)) for r in (.3, .4, .5, .6, .65, .7, .75, .8, .85, .95)]
RUNS += [(f"{r:.0%}, 원금 1배 넘으면 90%", dict(risk=r, up=1., ur=.9)) for r in (.5, .65)] + [(f"{r:.0%}, 원금 0.6배 아래면 90%", dict(risk=r, low=.6, lr=.9)) for r in (.4, .5, .65)]
g0 = W[1]["START"]; P0 = arr2(0); P8 = arr2(.8); Q = dict(first=0, start=.89)
for h in (140, 96, 48): table(f"[{h}시간 남고 445만원]", P0, RUNS, hrs=h, **Q)
table("[140시간, 비용 두 배]", P0, RUNS, hrs=140, cost=2, **Q); table("[140시간, 코인의 80%가 하루씩 얇을 때]", P8, RUNS, hrs=140, **Q)
