"""13차-1: 5분봉에서 앞뒤 기간 모두 비용을 뺀 뒤 플러스였던 초단타 네 가지를, 본 전략이 비어 있을 때 기다리지 않고 쓰면 어떻게 되는지 일주일 대결로 본다.
주의: 이 네 가지는 뒤 기간 결과까지 보고 고른 것이라 뒤 기간이 더는 확인용이 아니다. 실제보다 좋게 나온다. 아래는 12차-2 설명. 본 전략이 오래 비었을 때만 작은 크기로 쓰고, 정각 전에 반드시 닫아 정각마다 본 전략이 먼저 본다. 2027-01-01.
신호는 12차-1의 앞 60% 기간에서 하루 3번 넘게 나오는 것 중 고른 '2시간 돌파 + 거래량 3배(문턱 3), 15분 보유, 따라감'. 비용은 왕복 0.2% + 밀림. 봉 안의 순서는 손절이 먼저 닿은 것으로 본다.
실행: contest13.py 자료폴더
"""
from pathlib import Path
s = (Path(__file__).parent / "contest11.py").read_text(encoding="utf-8").split('NO = 9999.')[0]
BLOCK = '''        if q == 0 and X[7] < 900. and b >= busy and S[b, 4] >= 0 and b % 12 >= 1 and b % 12 + X[9] <= 12 and (b - last) >= X[7] * 12:
            j2 = int(S[b, 4]); d2 = 1. if S[b, 5] > 0 else -1.; o2 = O[b, j2]
            if np.isfinite(o2) and w > .01:
                s2 = slip(w * X[8] * W0, Q24[h, j2]); e2 = o2 * (1 + d2 * s2); l2 = o2 * (1 - d2 * X[10] * DV[h, j2] / 9.8); f2 = 0.; c2 = float(o2)
                for bb in range(b, min(b + int(X[9]), b1)):
                    if not np.isfinite(C[bb, j2]): continue
                    lo2 = L[bb, j2] if d2 > 0 else H[bb, j2]
                    if d2 * (lo2 - l2) <= 0:
                        f2 = (min(l2, O[bb, j2]) if d2 > 0 else max(l2, O[bb, j2])) * (1 - d2 * (2 * s2 + .0005)); break
                    c2 = float(C[bb, j2])
                if f2 == 0.: f2 = c2 * (1 - d2 * s2)
                u2 = w * X[8]; w += u2 * d2 * (f2 / e2 - 1) - u2 * FEE * (1 + f2 / e2); w = max(w, 0.); ns += 1; busy = b + int(X[9])
        if q == 0: continue
        held'''
s = s.replace("PICK = [(\"nt, held", "PICK = [(\"        if q == 0: continue\\\\n        held\", BLOCK), (\"nt, held", 1).replace('"nt + mi * 1e-5, held / (b1 - b0)"', '"nt + mi * 1e-5 + ns * 1e-9, held / (b1 - b0)"').replace("nt = 0; mi = 0.;", "nt = 0; mi = 0.; ns = 0; busy = 0;")
s = s.replace("idle, 12., H2])", "idle, 12., H2, HS, size, T3, sl3])").replace("def one(P, thr, low, H, H2, ", "def one(P, thr, low, H, H2, HS=999., size=0., T3=3, sl3=3., ").replace("np.round((x[:, 1] - n) * 1e5)]", "np.round((x[:, 1] - n) * 1e5), np.round((((x[:, 1] - n) * 1e5) - np.floor((x[:, 1] - n) * 12e5 + 1e-6) / 12) * 1e4)]")
exec(compile(s, "contest11", "exec")); NO = 9999.
vr = np.zeros((N, J), np.float32); vr[1:] = QV[:-1] / (q24[HB[1:]] / 288 + 1); vr = np.nan_to_num(vr)
z30 = z(.5)
def pk(Q, thr): q = best(np.nan_to_num(Q).astype(np.float32), BASE, HB, B24, True); q[abs(q[:, 1]) < thr, 0] = -1; return q
SIG = {"지금: 2시간 돌파 3배, 15분": (pk(np.where(vr >= 3, brk(2), 0), 3.), 3, .5), "30분 급등락 5, 55분": (pk(z30, 5.), 11, 1.), "30분 급등락 5 거래량, 55분": (pk(np.where(vr >= 3, z30, 0), 5.), 11, 1.), "2시간 돌파 6, 30분": (pk(brk(2), 6.), 6, 1.), "2시간 돌파 6 거래량, 30분": (pk(np.where(vr >= 3, brk(2), 0), 6.), 6, 1.)}
def table(title, P0, M=ALL, runs=(), **q):
    print(f"\n{title}\n  칸: 1천만% 탈락% 반토막% 중간값(배). 차이는 첫 줄과 같은 시작점끼리 %p", flush=True); base = None
    for nm, a, kw in runs:
        kw = dict(kw); P = np.hstack([P0, SIG[kw.pop("sig", "지금: 2시간 돌파 3배, 15분")][0]])
        x = one(P, *a, **kw, **q); w = x[:, 0]; base = w if base is None else base; d, k = goal(w) - goal(base), dead(w) - dead(base); t = " ".join("%+5.1f±%.1f" % (d[m].mean() * 100, se(d, m)) for m in (A & M, B & M, M))
        print(f"  {nm:34s} | 앞 {cell(w, A & M)} | 뒤 {cell(w, B & M)} | 본 거래 {x[M, 1].mean():4.1f} 초단타 {x[M, 4].mean():5.1f} 보유 {x[M, 2].mean() * 100:3.0f}% | 1천만 차이 {t} | 탈락 차이 {k[M].mean() * 100:+4.1f}±{se(k, M):.1f}", flush=True)
E0, E1 = (1., 1., NO, NO), (1., 0., 12., 24.)
NAMES = list(SIG)
RUNS = [("조건 낮추기만", E1, {}), ("지금 (12시간 뒤 0.5배)", E1, dict(HS=12., size=.5))] + [(f"{n}, 바로 {z_:g}배", E1, dict(HS=0., size=z_, T3=SIG[n][1], sl3=sl, sig=n)) for n in NAMES for z_ in ((.5,) if n == NAMES[0] else (.5, 1., 3., 6., 10.)) for sl in ((3.,) if z_ < 3 else (1., 3.))]
table("[1] 일주일", arr(0), runs=RUNS); table("[2] 코인의 80%가 하루씩 걸러질 때 (본 전략만 거름)", arr(.8, 1), runs=RUNS[:2] + [r for r in RUNS[2:] if "3배" in r[0][-3:] or "10배" in r[0]]); table("[3] 비용 두 배", arr(0), cost=2, runs=RUNS[:2] + [r for r in RUNS[2:] if "3배" in r[0][-3:]])
print("\n[4] 초단타만 쉬지 않고 할 때 (본 전략 없음)")
for n in NAMES:
    PX = np.hstack([arr(0), SIG[n][0]])
    for sl in (1., 3., 99.):
        for z_ in (1., 3., 10.):
            x = one(PX, 99., 99., NO, NO, HS=0., size=z_, T3=SIG[n][1], sl3=sl); w = x[:, 0] / G["START"]
            print(f"  {n:24s} {z_:g}배 손절 {sl:g}σ | 일주일 {x[:, 4].mean():.1f}번 | 평균 (앞 {w[A].mean():.3f} 뒤 {w[B].mean():.3f}) 중간값 (앞 {np.median(w[A]):.3f} 뒤 {np.median(w[B]):.3f}) | 반토막 {(w < .5).mean():.1%} | 1천만 (앞 {(w[A] * G['START'] >= 2).mean():.1%} 뒤 {(w[B] * G['START'] >= 2).mean():.1%})", flush=True)
