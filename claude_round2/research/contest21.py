"""21차: 1안(위험 90%)의 1,000만원 확률이 10% 아래로 내려가는 자리. 현금인 평가금액(원금의 배수)과 남은 시간의 표. 20차에서 정한 기준(10%)으로 2안을 켤 시간을 정한다. 실행: contest21.py 자료폴더"""
from pathlib import Path
s = (Path(__file__).parent / "contest17.py").read_text(encoding="utf-8").split('RUNS = [')[0]; exec(compile(s, "contest17", "exec"))
P0 = arr2(0); HR = (4, 8, 12, 18, 24, 30, 36, 48, 60, 72, 96, 120, 140); print("원금의 배수 | 남은 시간", HR, "| 칸: 앞/뒤/전체 %")
for cost in (1, 2):
    print(f"[비용 {cost}배]", flush=True)
    for e in (.2, .3, .4, .5, .6, .7, .8, .9, 1., 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8):
        r = [];
        for h in HR: w = goal(one(P0, risk=.9, first=0, start=e, hrs=h, cost=cost)[:, 0]); r.append("%2.0f/%2.0f/%4.1f" % tuple(w[m].mean() * 100 for m in (A, B, ALL)))
        print(f"  {e:3.1f} | " + " ".join(r), flush=True)
