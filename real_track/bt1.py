"""[1] 비트코인 하나로: 추세 따라가기(평균선 위면 보유)와 크기 조절이 그냥 들고 있기보다 나은가.  python3 bt1.py data"""
import sys, numpy as np
from lib import *
import lib
d = sys.argv[1]; U = load(d, "up")["BTC"]; B = load(d, "bs"); S = B["BTCUSD"]; fx = fill(B["USDKRW"]); CO = .0010; BAND = .05
O, H, L, C = (U[:, i].copy() for i in range(4)); f = np.where(np.isfinite(C))[0]; a0 = f[0]; miss = [ds(i) for i in range(a0, f[-1] + 1) if not np.isfinite(C[i])]; C = np.where(np.isfinite(C) | (np.arange(len(C)) < a0), C, fill(C)); O = np.where(np.isfinite(O) | (np.arange(len(O)) < a0), O, lag(C))
sc, so = fill(S[:, 3]), S[:, 0]; so = np.where(np.isfinite(so), so, lag(sc)); k = C[a0 + 1] / (sc * fx)[a0 + 1]; LC = np.where(np.arange(len(C)) < a0, sc * fx * k, C)   # 업비트 전의 신호용 가격은 비트스탬프로 이어 붙임
gap = C / (sc * fx) - 1; print("업비트 BTC 첫날", ds(a0), "끝", ds(f[-1]), "빠진 날", len(miss), miss[:5], "| 김치 프리미엄 해마다 중간값(%)", {y: round(float(np.nanmedian(gap[max(di(y), a0):di(y + 1)])) * 100, 1) for y in range(2017, 2027)})
E2 = f[-1] + 1; P = {"참고 2012~2017.9 (달러, 비트스탬프)": (di(2012, 7), di(2017, 10), so, sc, sc), "앞 2017.10~2021": (di(2017, 10), di(2022), O, C, LC), "뒤 2022~2026": (di(2022), E2, O, C, LC), "전체 2017.10~2026": (di(2017, 10), E2, O, C, LC), "논문 나온 뒤 2025.4~2026": (di(2025, 4), E2, O, C, LC)}
def run(nm, W, p, cost=CO, band=BAND, show=True):
    a, b, o, c, _ = P[p]; W = np.nan_to_num(W); E, t, n, cs = sim1(o, c, W, cost, band, a, b)
    return line(nm, E, a, t, n, cs, W[a:b].mean()) if show else stats(E, a)
def vt(lc, tg, n=30): return np.minimum(1, tg / lag(vol(lc, n)))
def cand(lc):
    e, m, dn = lag(ens(lc)), lag(ens(lc, sig_mom)), lag(ens(lc, don)); o = np.ones(len(lc)); R = {"그냥 보유": o, "추세(평균선 넷)": e, "추세(N일 전보다 높음 넷)": m, "추세(신고가 넷)": dn, "추세 셋 모두 평균": (e + m + dn) / 3}
    for tg in (.2, .3, .4, .6): R[f"크기만 조절 {tg:.0%}"] = vt(lc, tg)
    for tg in (.2, .3, .4, .6): R[f"추세 셋 평균 x 크기 {tg:.0%}"] = (e + m + dn) / 3 * vt(lc, tg)
    R["공개된 논문 규칙(신고가 아홉 x 크기 25%)"] = lag(ens(lc, don, (5, 10, 20, 30, 60, 90, 150, 250, 360))) * vt(lc, .25, 90)   # Zarattini 외 2025, 표본 2015~2025.3. 배율 없이 1배까지만
    return R
if __name__ == "__main__":
    K = {}
    for p, (a, b, o, c, lc) in P.items():
        print(f"\n== {p}: {ds(a)}~{ds(b - 1)}, 한쪽 비용 {CO:.2%}"); R = K[p] = cand(lc); st = {}
        for nm, W in R.items(): st[nm] = run(nm, W, p)
        print("  -- 같은 낙폭이 되게 비트코인 일부만 들고 있을 때(고정 비중, 매달 안팎으로 맞춤) 해마다 수익과 비교")
        g = [(w, run("", np.full(len(c), w), p, band=.05, show=False)) for w in np.arange(.02, 1.001, .02)]
        for nm in R:
            if nm == "그냥 보유": continue
            s = st[nm]; w, q = min(g, key=lambda x: abs(x[1]["mdd"] - s["mdd"])); print(f"     {nm:28s} 낙폭 {s['mdd'] * 100:5.1f}%: {s['cagr'] * 100:+6.1f}%  vs 비트코인 {w:3.0%}만 보유 {q['cagr'] * 100:+6.1f}% (낙폭 {q['mdd'] * 100:.1f}%)")
    print("\n== 기간 하나씩(설정 민감도): 해마다 수익% / 최대낙폭%")
    NS = (5, 10, 15, 20, 30, 40, 50, 60, 80, 100, 120, 150, 200, 250)
    for fn, nm in ((sig_ma, "평균선"), (sig_mom, "N일 전"), (don, "신고가")):
        for p in P:
            lc = P[p][4]; print(f"  {nm} {p[:12]:14s} " + " ".join(f"{n}:{(s := run('', lag(fn(lc, n)), p, show=False))['cagr'] * 100:+.0f}/{s['mdd'] * 100:.0f}" for n in NS))
    print("\n== 비용, 바꾸는 문턱(추세 셋 모두 평균)")
    for p in list(P)[1:3]:
        W = K[p]["추세 셋 모두 평균"]; print(f"  {p[:12]} 비용 " + " ".join(f"{c:.2%}:{(s := run('', W, p, cost=c, show=False))['cagr'] * 100:+.1f}/{s['mdd'] * 100:.0f}" for c in (0, .0005, .001, .002, .003, .005)) + " | 문턱 " + " ".join(f"{b:.0%}:{(s := run('', W, p, band=b, show=False))['cagr'] * 100:+.1f}/{s['mdd'] * 100:.0f}" for b in (0., .05, .1, .15, .2, .3)))
    print("\n== 실력인가 우연인가: 같은 신호를 일부러 60일 넘게 민 것 1,000번과 비교 (진짜가 몇 %보다 나은가)")
    rg = np.random.default_rng(1)
    for p in P:
        a, b, o, c, lc = P[p]; out = []
        for nm in ("추세(평균선 넷)", "추세(N일 전보다 높음 넷)", "추세(신고가 넷)", "추세 셋 모두 평균", "크기만 조절 40%", "추세 셋 평균 x 크기 40%", "공개된 논문 규칙(신고가 아홉 x 크기 25%)"):
            W = np.nan_to_num(K[p][nm]); s = run("", W, p, show=False); sh = []
            for _ in range(1000):
                V = W.copy(); V[a:b] = np.roll(W[a:b], rg.integers(60, b - a - 60)); E, *_ = sim1(o, c, V, CO, BAND, a, b); E0 = np.r_[1., E]; r = E0[1:] / E0[:-1] - 1; sh.append((E[-1], (1 - E0 / np.maximum.accumulate(E0)).max(), r.mean() / r.std()))
            sh = np.array(sh); E, *_ = sim1(o, c, W, CO, BAND, a, b); out.append(f"{nm}: 수익 {np.mean(sh[:, 0] < E[-1]):.0%} 낙폭 {np.mean(sh[:, 1] > s['mdd']):.0%} 샤프 {np.mean(sh[:, 2] * 365 ** .5 < s['sh']):.0%}")
        print(f"  {p[:12]} " + " | ".join(out), flush=True)
    print("\n== 아무 때나 시작해 1년·3년 들고 있었다면 (전체 기간, 매일 시작)")
    p = "전체 2017.10~2026"; a, b, o, c, lc = P[p]
    for nm in ("그냥 보유", "추세 셋 모두 평균", "추세 셋 평균 x 크기 40%", "추세 셋 평균 x 크기 20%", "공개된 논문 규칙(신고가 아홉 x 크기 25%)"):
        E, *_ = sim1(o, c, np.nan_to_num(K[p][nm]), CO, BAND, a, b); t = []
        for y in (365, 1095): r = E[y:] / E[:-y] - 1; t.append(f"{y // 365}년: 손실로 끝남 {np.mean(r < 0):.0%}, 나쁜 쪽 5% {np.quantile(r, .05) * 100:+.0f}%, 중간 {np.median(r) * 100:+.0f}%")
        print(f"  {nm:26s} " + " | ".join(t))
