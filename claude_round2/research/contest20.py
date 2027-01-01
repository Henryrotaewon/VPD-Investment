"""20차: 지키는 2안. 손절 뒤 평가금액과 남은 시간마다, 위험 90%를 계속 쓰는 1안과 작게 거는 2안을 비교한다 (주최자 제안, 2027-01-02 08:12 KST).
고르는 기준은 돌리기 전에 정함: 1안의 1,000만원 확률이 10% 이상이면 1안을 유지한다(목표가 먼저). 그 아래인 칸에서만 2안을 보고, 앞뒤 기간 모두에서 다른 참가자의 지금 수준(원금의 95~100%) 이상으로 끝날 확률이 1안보다 오차의 두 배 넘게 높은 것을 고른다.
2안의 두 모양: 작게 계속(위험만 줄임), 목표까지만(작게 걸고 원금의 102%에 닿으면 확정하고 현금). 현금은 아무것도 안 하는 경우.
실행: contest20.py 자료폴더
"""
from pathlib import Path
s = (Path(__file__).parent / "contest17.py").read_text(encoding="utf-8").split('RUNS = [')[0].replace("def one(P, ", "def one(P, tgt=2., ").replace("take, .5, True, 2., hrs", "take, .5, True, tgt, hrs"); exec(compile(s, "contest17", "exec"))
P0 = arr2(0); RS = [("1안 90%", dict(risk=.9))] + [(f"작게 계속 {r:.0%}", dict(risk=r)) for r in (.1, .2, .35, .5, .65)] + [(f"102%까지만 {r:.0%}", dict(risk=r, tgt=1.02)) for r in (.1, .2, .35, .5, .65, .9)]
def grid(EQ, HR, cost=1, P=P0):
    for e in EQ:
        for h in HR:
            base = None; print(f"\n[원금의 {e:g}배, {h}시간 남음, 비용 {cost}배] 칸: 1천만% 탈락% 중간값 | 95% 이상·100% 이상으로 끝남(%) | 차이는 1안과 같은 시작점끼리 (앞, 뒤)", flush=True)
            for nm, kw in RS:
                if "102" in nm and e >= 1.02: continue
                w = one(P, **kw, first=0, start=e, hrs=h, cost=cost)[:, 0]; q = np.array([w >= 2 - 1e-9, w >= .95, w >= 1.], float); base = q if base is None else base; d = q - base
                print(f"  {nm:14s} | {q[0].mean() * 100:4.1f} {dead(w).mean() * 100:4.1f} {np.median(w):.2f} | {q[1].mean() * 100:4.1f} {q[2].mean() * 100:4.1f} | 1천만 " + " ".join("%+5.1f±%.1f" % (d[0][m].mean() * 100, se(d[0], m)) for m in (A, B)) + " | 95% " + " ".join("%+5.1f±%.1f" % (d[1][m].mean() * 100, se(d[1], m)) for m in (A, B)) + " | 100% " + " ".join("%+5.1f±%.1f" % (d[2][m].mean() * 100, se(d[2], m)) for m in (A, B)), flush=True)
grid((.89, .7, .5, .3, .15, .09), (120, 72, 48, 24, 12)); grid((.89, .5), (24, 12), 2)
