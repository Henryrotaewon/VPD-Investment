"""초 단위 초단타 시험 2단계: 코인을 합쳐 앞 60% 기간에서 고르고 뒤 40%에서 확인. python3 tick_an.py DIR"""
import glob, json, sys
import numpy as np
PRE = sys.argv[2] if len(sys.argv) > 2 else "tick_"; F = sorted(glob.glob(sys.argv[1] + f"/**/{PRE}*.npz", recursive=True)); D, cs = {}, []
for f in F:
    z = np.load(f); c = f.split("/")[-1].split(PRE)[-1][:-4]; cs.append((c, float(z["spread"]) * 1e4))
    for n, r in zip(json.loads(str(z["names"])), z["R"]): D.setdefault(n, {})[c] = r
print("코인", ", ".join(f"{c}({s:.1f}bp)" for c, s in cs)); COST = .0022; CUT = int(365 * .6)
def st(X):
    n = X[:, 1].sum(); 
    if n < 20: return n, np.nan, np.nan, np.nan, np.nan
    g = X[:, 0].sum() / n; e = np.sqrt(((X[:, 0] - g * X[:, 1]) ** 2).sum()) / n; return n, g * 1e4, (g - COST) * 1e4, e * 1e4, X[:, 2].sum() / n * 100
L = []
for n, d in D.items():
    X = sum(d.values()).astype(float); a, b = st(X[:CUT]), st(X[CUT:]); pos = sum(1 for c in d.values() if c[:, 1].sum() >= 10 and c[:, 0].sum() / c[:, 1].sum() > COST); L.append((n, a, b, pos))
ok = [x for x in L if x[1][0] >= 20 and x[2][0] >= 20]; p = [x for x in ok if x[1][2] > 0]; s2 = [x for x in p if x[1][2] > 2 * x[1][3]]
print(f"신호 {len(L)}개, 두 기간 모두 20번 넘게 나온 것 {len(ok)}개. 값은 bp(0.01%), 순이익은 왕복 0.2%와 밀림 0.02%를 뺀 것\n앞 기간 순이익 플러스 {len(p)}개, 그중 뒤에서도 플러스 {sum(x[2][2] > 0 for x in p)}개 | 앞에서 오차의 2배 넘게 플러스 {len(s2)}개, 그중 뒤에서도 플러스 {sum(x[2][2] > 0 for x in s2)}개, 뒤에서도 2배 넘게 {sum(x[2][2] > 2 * x[2][3] for x in s2)}개")
def show(t, xs):
    print("\n" + t)
    for n, a, b, pos in xs: print(f"  {n:44s} | 앞 {a[0] / CUT:6.2f}번/일 총 {a[1]:+7.1f} 순 {a[2]:+7.1f}±{a[3]:.1f} 이김 {a[4]:3.0f}% | 뒤 {b[0] / (365 - CUT):6.2f}번/일 총 {b[1]:+7.1f} 순 {b[2]:+7.1f}±{b[3]:.1f} 이김 {b[4]:3.0f}% | 플러스인 코인 {pos}/{len(cs)}")
PICK = ["5초에 2% 급등락|600|되돌림", "5초에 4% 급등락|10|되돌림", "60초에 4% 급등락|600|되돌림", "15초에 2% 급등락|1800|되돌림", "15초에 2% 급등락|600|되돌림", "300초 급등락 12σ|180|되돌림"]; show("[0] 첫 15개 코인의 앞 기간에서 고르고 뒤에서도 플러스였던 것", [x for x in L if x[0] in PICK]); show("[1] 앞 기간 순이익 큰 30개", sorted(ok, key=lambda x: -x[1][2])[:30]); show("[2] 앞 기간 t값 큰 20개", sorted(ok, key=lambda x: -x[1][2] / x[1][3])[:20]); show("[3] 하루 3번 넘는 것 중 앞 기간 순이익 큰 20개", sorted([x for x in ok if x[1][0] / CUT > 3], key=lambda x: -x[1][2])[:20]); show("[4] 비용 전 총이익이 두 기간 모두 오차의 3배 넘는 것", sorted([x for x in ok if min(x[1][1] / x[1][3], x[2][1] / x[2][3]) > 3], key=lambda x: -x[1][1])[:30]); show("[5] 전부", ok)
