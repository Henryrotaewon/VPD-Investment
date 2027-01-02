"""26차: '이길 때 질 때보다 더 버는 매매'를 작게 나눠 여러 번 반복하면 목표에 더 안정적으로 가는지 (주최자, 2027-01-02 16:54 KST: "그게 그리고 여러번 반복된다면", "복리로 커져서 너무 운에 맡기지 않고 목표에 다가갈 수 있는거야").
손절선 고정, 목표는 손절의 1~3배, 한 번에 거는 위험은 평가금액의 10~50%, 손절 폭은 하루 변동폭의 0.375~1.5배. 닿으면 전량 확정하고 다음 정각에 가장 강한 코인으로(확정한 코인은 24시간 쉼), 불어난 돈 기준으로 다시 연다. 오래 현금이면 봇처럼 조건을 낮춘다.
시작: [1] 라운드 처음부터, [2] 지금 확정해 현금 1.61배(약 807만원)로 136시간. 비교하는 줄은 지금 방식(위험 90%, 따라가는 손절). 고르는 기준은 contest25와 같음. 실행: contest26.py 자료폴더
"""
from pathlib import Path
s = (Path(__file__).parent / "contest25.py").read_text(encoding="utf-8").split("NB = C.shape[0]; HN")[0]; exec(compile(s, "contest25", "exec"))
PM = np.ones((DV.shape[0], C.shape[1])); BT = np.zeros((4, 45)); ts = starts * 12.
@njit(parallel=True)
def run(hs, w, hrs, X, S, TS, O, H, L, C, Q24, DV, TI, risk, cm, PM, BT):
    out = np.zeros((len(hs), 2))
    for k in prange(len(hs)): x = sw(hs[k] * 12 + 3, int((hs[k] + hrs) * 12), w, False, 0, 1., 1., .1, 1., 1., 0., X, S, TS, O, H, L, C, Q24, DV, TI, risk, cm, PM, BT); out[k, 0] = x[0]; out[k, 1] = x[1]
    return out
RR = [("지금 방식: 위험 90%, 손절선 따라감", .9, (0, 0, 0, 0, NO, 1, 1.))] + [(f"위험 {r:.0%}, 손절 {k * 1.5:g}배 변동폭, 목표 {t:g}배", r, (0, 0, 0, 0, NO, 1, 1., 0, t, 24, 0, 0, 1, k)) for r in (.1, .2, .3, .5) for k in (.25, .5, 1.) for t in (1., 1.5, 2., 3.)]
for ti, w0, hrs in (("[1] 라운드 처음부터", W[1]["START"], 168), ("[2] 지금 확정해 현금으로 136시간", 1.61, 136)):
    for cm in (1., 0.):
        print(f"\n{ti}{'' if cm else ', 비용이 하나도 없다면'}\n  칸: 1천만% 탈락% 시작보다 줄어듦% 중간값 평균(배) | 거래 수", flush=True); base = None; good = []
        for nm, r, X in RR:
            x = run(starts, w0, hrs, np.array(tuple(X) + (0,) * (14 - len(X)), float), P0, TS, O, H, L, C, q24, DV, TI, r, cm, PM, BT); w = x[:, 0]; g = (w >= 2 - 1e-9) * 1.; base = g if base is None else base; d = g - base
            c = lambda m: "%4.1f %4.1f %4.1f %.2f %.2f" % (g[m].mean() * 100, (w[m] < .05).mean() * 100, (w[m] < w0).mean() * 100, np.median(w[m]), w[m].mean()); e = [(d[m].mean() * 100, bse(d, ts, m)) for m in (A, B)]; good += [nm] * int(e[0][0] > 2 * e[0][1] and e[1][0] > 2 * e[1][1])
            print(f"  {nm:40s} | 앞 {c(A)} | 뒤 {c(B)} | {x[:, 1].mean():4.1f} | 1천만 " + " ".join("%+5.1f±%.1f" % z for z in e), flush=True)
        print("  두 기간 모두 오차의 두 배 넘게 오른 것:", good, flush=True)
