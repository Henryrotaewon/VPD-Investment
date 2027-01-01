"""12차-1: 초단타 예비 방안. 5분봉에서 5~55분만 잡는 신호가 비용을 이길 수 있는지 먼저 본다. 거래대금 상위 20개 중 호가가 두꺼운(50배 이상) 코인만, 롱과 숏. 2027-01-01.
5분봉으로는 몇 초~몇 분짜리 움직임, 호가의 줄 서기, 봉 안에서 손절과 이익 확정 중 무엇이 먼저 닿았는지를 볼 수 없다.
신호는 b 직전까지 닫힌 봉으로 만들고 b의 시가에 들어가 T봉 뒤 종가에 나온다. 정각을 넘기지 않는다(정각에는 본 전략이 본다).
"""
from pathlib import Path
exec(compile((Path(__file__).parent / "fastlib.py").read_text(encoding="utf-8"), "fastlib", "exec"))
z5, z15, z30 = z(1 / 12 + 1e-9), z(.25), z(.5); vr = np.zeros((N, J), np.float32); vr[1:] = QV[:-1] / (q24[HB[1:]] / 288 + 1); vr = np.nan_to_num(vr)
SIGS = {"5분 급등락": z5, "15분 급등락": z15, "30분 급등락": z30, "1시간 급등락": Z[1], "2시간 돌파": brk(2) * 1}; mins = np.arange(N) % 12; CUTB = CUT * 12
def pick(Q, both=True): return best(np.nan_to_num(Q).astype(np.float32), BASE, HB, B24, both)
def slp(j, b, n): return np.minimum(.02, 3e-4 + 8e-4 * np.sqrt(n / 34000.) * np.sqrt(5e7 / np.maximum(q24[HB[b], j], 1e6)))
def study(nm, P, thr, T, sg):
    b = np.where((abs(P[:, 1]) >= thr) & (mins >= 1) & (mins + T <= 12) & (np.arange(N) > 1500) & (np.arange(N) + T < N))[0]
    if len(b) < 50: return None
    keep = []; nxt = 0
    for x in b:
        if x >= nxt: keep.append(x); nxt = x + T
    b = np.array(keep); j = P[b, 0].astype(int); s = np.sign(P[b, 1]) * sg; r = s * (C[b + T - 1, j] / O[b, j] - 1); k = np.isfinite(r); b, j, r = b[k], j[k], r[k]; net = r - .002 - 2 * slp(j, b, 3700.); day = b // 288; out = []
    for m in (b < CUTB, b >= CUTB):
        d = np.bincount(day[m], net[m]); c = np.bincount(day[m]); u = c > 0; mu = net[m].mean(); e = np.sqrt(((d[u] - mu * c[u]) ** 2).sum()) / c[u].sum(); out += [r[m].mean() * 1e4, mu * 1e4, e * 1e4, (net[m] > 0).mean() * 100]
    return (nm, thr, T, "따라감" if sg > 0 else "되돌림", len(b) / (N / 288), *out)
R = []
for nm, Q in SIGS.items():
    for vol in (0, 3):
        P = pick(np.where(vr >= vol, Q, 0) if vol else Q)
        for thr in ((2., 3., 5., 8.) if "돌파" not in nm else (1., 3., 6.)):
            for T in (1, 2, 3, 6, 11):
                for sg in (1, -1):
                    x = study(nm + (" 거래량3배" if vol else ""), P, thr, T, sg)
                    if x: R.append(x)
R.sort(key=lambda x: -x[6]); print(f"시험한 신호 {len(R)}개. 값은 bp(0.01%), 순이익은 왕복 0.2%와 밀림을 뺀 것, 크기는 평가금액의 1배")
print("앞 기간에 순이익이 0보다 큰 것", sum(x[6] > 0 for x in R), "그중 뒤 기간에도", sum(x[6] > 0 and x[10] > 0 for x in R), "| 앞에서 오차의 2배를 넘게 이긴 것", sum(x[6] > 2 * x[7] for x in R), "그중 뒤에서도 이긴 것", sum(x[6] > 2 * x[7] and x[10] > 0 for x in R))
fmt = lambda x: f"  {x[0]:18s} {x[1]:g} {x[2] * 5:2d}분 {x[3]} | 하루 {x[4]:5.1f}번 | 앞 총 {x[5]:+6.1f} 순 {x[6]:+6.1f}±{x[7]:.1f} 이김 {x[8]:.0f}% | 뒤 총 {x[9]:+6.1f} 순 {x[10]:+6.1f}±{x[11]:.1f} 이김 {x[12]:.0f}%"
print("\n[1] 앞 기간 순이익이 큰 30개"); [print(fmt(x)) for x in R[:30]]
print("\n[2] 하루 3번 넘게 거래하는 것 중 앞 기간 순이익이 큰 20개"); [print(fmt(x)) for x in [x for x in R if x[4] >= 3][:20]]
print("\n[3] 전부"); [print(fmt(x)) for x in sorted(R, key=lambda x: (x[0], x[3], x[1], x[2]))]
