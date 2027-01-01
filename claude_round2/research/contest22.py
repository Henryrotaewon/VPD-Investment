"""22차: 2안(지키는 방식)을 전체 라운드에 넣어 본다. 현금일 때 남은 시간이 표의 시간(1안의 1,000만원 확률이 10%가 되는 시간, 21차)보다 짧으면 2안: 원금의 102% 이상이면 새로 들어가지 않고 지키고, 아래면 들어가되 102%를 넘고 그 금액에서도 1안이 10% 아래인 시간이면 전량 확정하고 지킨다. 시간이 넉넉히 남아 1안이 다시 10%를 넘으면 1,000만원으로 돌아간다. 크기는 1안 그대로(위험 90%)와 작은 것을 함께 본다.
기준(돌리기 전에 정함): 1,000만원 확률이 두 기간 모두 오차의 두 배 안에서 1안과 같거나 2%p 넘게 줄지 않고, 95% 이상으로 끝날 확률이 두 기간 모두 오차의 두 배 넘게 오르면 넣는다. 실행: contest22.py 자료폴더
"""
from pathlib import Path
s = (Path(__file__).parent / "contest17.py").read_text(encoding="utf-8").split('RUNS = [')[0]
OLD = "        if b % 12 == dl: ban = -1\\n"; assert OLD in s
NEW = OLD + "        nx = (len(X) - 21) // 2\\n        if q == 0 and X[19] > 0:\\n            gd = (b1 - b) / 12. <= np.interp(w, X[21:21 + nx], X[21 + nx:])\\n            if gd and w >= X[19]: return w, 0., 0.\\n"
HOLD = "        if X[19] > 0 and (gd or X[20] > 0):\\n            lf = (b1 - b) / 12.; x = w + q * (o * (1 - s * sl) - e) - abs(q) * o * FEE\\n            if x >= X[19] and lf <= np.interp(x, X[21:21 + nx], X[21 + nx:]): return x, 0., 0.\\n            g = ((X[19] - w) / q + e) / (1 - s * FEE) / (1 - s * sl)\\n            if x < X[19] and lf <= np.interp(X[19], X[21:21 + nx], X[21 + nx:]) and g > 0 and s * (hi - g) >= 0: return X[19], 0., 0.\\n"
s = s.replace(OLD, NEW, 1).replace("fast = False; ban = -1; wn = 0;", "fast = False; ban = -1; gd = False; wn = 0;", 1).replace("MORE = [", 'MORE = [("        g = ((goal - w)", "' + HOLD + '        g = ((goal - w)"), ', 1)
s = s.replace("def one(P, ", "def one(P, gt=0., al=0., GE=(0., 9.), GH=(0., 0.), ").replace("up, ur, buf])", "up, ur, buf, gt, al, *GE, *GH])").replace("rk = X[17] if w > X[16] else rk;", "rk = X[17] if (w > X[16] and X[16] > 0) or (gd and X[16] < 0) else rk;"); exec(compile(s, "contest17", "exec"))
TH = [x.split(":") for x in open(Path(__file__).parent / "guard.txt").read().split()]; GE, GH = (tuple(float(x[i]) for x in TH) for i in (0, 1)); print("2안을 켜는 표 (원금의 배수:남은 시간)", dict(zip(GE, GH)))
on = dict(risk=.9, gt=1.02, GE=GE, GH=GH); RUNS = [("1안만", dict(risk=.9)), ("2안 함께, 크기 그대로", on)] + [(f"2안 함께, 켜지면 위험 {r:.0%}", dict(on, up=-1., ur=r)) for r in (.35, .5, .65)] + [("2안 함께, 들고 있던 거래에도", dict(on, al=1.)), ("2안 함께, 시간 절반", dict(on, GH=tuple(x / 2 for x in GH))), ("2안 함께, 시간 두 배", dict(on, GH=tuple(x * 2 for x in GH)))]
P0 = arr2(0)
def table2(title, P, **q):
    print(f"\n{title}\n  칸(앞/뒤): 1천만% | 95% 이상% | 100% 이상% | 탈락% | 중간값. 차이는 1안만과 같은 시작점끼리", flush=True); base = None
    for nm, kw in RUNS:
        w = one(P, **{**kw, **q})[:, 0]; y = np.array([w >= 2 - 1e-9, w >= .95, w >= 1., w < .05], float); base = y if base is None else base; d = y - base
        print(f"  {nm:22s} | " + " | ".join("%4.1f/%4.1f" % (v[A].mean() * 100, v[B].mean() * 100) for v in y) + " | %.2f/%.2f" % (np.median(w[A]), np.median(w[B])) + " | 1천만 " + " ".join("%+5.1f±%.1f" % (d[0][m].mean() * 100, se(d[0], m)) for m in (A, B)) + " | 95% " + " ".join("%+5.1f±%.1f" % (d[1][m].mean() * 100, se(d[1], m)) for m in (A, B)) + " | 100% " + " ".join("%+5.1f±%.1f" % (d[2][m].mean() * 100, se(d[2], m)) for m in (A, B)), flush=True)
table2("[1] 일주일 전체", P0); table2("[2] 445만원, 140시간", P0, first=0, start=.89, hrs=140); table2("[3] 445만원, 72시간", P0, first=0, start=.89, hrs=72); table2("[4] 200만원, 72시간", P0, first=0, start=.4, hrs=72); table2("[5] 600만원, 48시간", P0, first=0, start=1.2, hrs=48); table2("[6] 일주일, 비용 두 배", P0, cost=2); table2("[7] 일주일, 코인의 80%가 하루씩 얇을 때", arr2(.8)); table2("[8] 일주일, 5분 늦음", P0, delay=1)
