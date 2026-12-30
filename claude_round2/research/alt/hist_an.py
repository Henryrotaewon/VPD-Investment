"""업비트와 빗썸 격차 1년(15분 평균 체결가): 재고를 양쪽에 두고 동시에 사고판 뒤 코인과 원화를 15분에 옮겨 채우는 방식이 새 비용에서 얼마나 자주, 얼마나 남았을까.
입출금이 그때 열려 있었는지는 알 수 없어 넉넉한 쪽(모두 열림)과 조심한 쪽(지금 막힌 코인과 3% 넘는 격차 제외)을 함께 낸다."""
import glob, json, sys, time, urllib.request, warnings
import numpy as np
warnings.simplefilter("ignore"); Z = [np.load(f) for f in sorted(glob.glob(sys.argv[1] + "/**/hist_*.npz", recursive=True))]; print("조각", len(Z)); names = [m for z in Z for m in json.loads(str(z["meta"]))]; J = len(names); T0 = int(Z[0]["T0"]); t0s = {int(z["T0"]) for z in Z}
g = lambda k: np.stack([z[f"{m}|{k}"] for z in Z for m in json.loads(str(z["meta"]))], 1).astype(np.float64)
mn = max(t0s); al = []                                                # 작업마다 시작 시각이 15분쯤 다를 수 있어 맞춘다
U, B, VU, VB = [], [], [], []
for z in Z:
    o = (mn - int(z["T0"])) // 900
    for m in json.loads(str(z["meta"])):
        for L, k in ((U, "up"), (B, "bp"), (VU, "uv"), (VB, "bv")): x = z[f"{m}|{k}"].astype(np.float64); L.append(np.r_[x[o:], np.full(o, np.nan)] if o else x)
U, B, VU, VB = (np.stack(x, 1) for x in (U, B, VU, VB)); N = len(U); T0 = mn; VU, VB = np.nan_to_num(VU), np.nan_to_num(VB); hour = lambda i: time.strftime("%m-%d %H:%M", time.gmtime(T0 + i * 900 + 32400))
get = lambda u: json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0"}), timeout=15))
F = {x["currency"]: x["networks"] for x in get("https://api.bithumb.com/v2/fee/inout/ALL")}; w = get("https://api.bithumb.com/public/assetsstatus/ALL")["data"]; R = np.array([min((float(n["withdraw_rate"] or 0) for n in F.get(m, [])), default=.01) for m in names]); SHUT = np.array([m in {"AHT", "CTC", "0G", "CVC", "CC", "WAVES", "KAVA"} or (w.get(m, {}).get("deposit_status"), w.get(m, {}).get("withdrawal_status")) != (1, 1) for m in names])
S, RET, CA, CB = .001, .0025, .001, .0009; ok = (VU > 3e6) & (VB > 3e6) & np.isfinite(U) & np.isfinite(B)
bu = np.where(ok, U * (1 - CA - S) * (1 - R) / (B * (1 + CB + S)) - 1 - RET, -1.); ub = np.where(ok, B * (1 - CB - S) / (U * (1 + CA + S)) - 1 - RET - .0004, -1.); gap = np.where(ok, U / B - 1, np.nan)      # 빗썸→업비트, 업비트→빗썸. 한 바퀴에 남는 비율(되돌아오는 원화 비용까지)
print(f"코인 {J}개, {N / 96:.0f}일 ({hour(0)} ~ {hour(N - 1)}), 1% 받는 코인 {(R > 0).sum()}개, 지금 막힌 코인 {SHUT.sum()}개")
best = np.maximum(bu, ub)
for nm, M in (("모두 열렸다고 볼 때", np.zeros((N, J), bool)), ("막힌 코인과 3% 넘는 격차 제외", SHUT[None] | (np.abs(np.nan_to_num(gap)) > .03))):
    x = np.where(M, -1, best); d = x.max(1); print(f"\n[{nm}] 15분 가운데 0.3% 넘게 남는 코인이 하나라도 있던 비율 {(d > .003).mean():.0%}, 0.5% {(d > .005).mean():.0%}, 1% {(d > .01).mean():.0%}")
    mo = (np.arange(N) // (96 * 30)); print("  30일마다 0.5% 넘는 비율:", [f"{(d[mo == k] > .005).mean():.0%}" for k in range(mo.max() + 1)])
    # 이어진 구간: 6시간 안에 다시 나오면 한 번
    ep = []
    for j in range(J):
        i = np.flatnonzero(x[:, j] > .005)
        if len(i) == 0: continue
        cut = np.flatnonzero(np.diff(i) > 24); st = np.r_[0, cut + 1]; en = np.r_[cut, len(i) - 1]
        for a, b in zip(st, en): k = i[a:b + 1]; ep.append((x[k, j].sum(), len(k), names[j], k[0], k[-1], np.median(x[k, j]), np.median(np.minimum(VU[k, j], VB[k, j])), "빗썸→업비트" if bu[k[0], j] > ub[k[0], j] else "업비트→빗썸", np.isfinite(U[:max(1, k[0] - 96 * 4), j]).any()))
    long = [e for e in ep if e[1] >= 16]; print(f"  4시간 넘게 이어진 구간 {len(long)}번. 큰 순서 (합, 15분 수, 코인, 시작~끝, 중간 폭, 얇은 쪽 15분 거래대금 백만원, 방향, 그 전에 업비트 거래가 있었나)")
    for e in sorted(long, reverse=True)[:45]: print(f"   {e[0]:.2f} {e[1]:4} {e[2]:8} {hour(e[3])}~{hour(e[4])} {e[5]:.1%} {e[6] / 1e6:,.0f} {e[7]} {'기존' if e[8] else '새 상장'}")
rng = np.arange(96, N - 673, 24)
def week(M, cap, hedge, thr=.004, top=3, frac=1.):
    """일주일을 이어 돌린다. 직전 15분에 thr 넘게 남던 코인 가운데 큰 순서로 top개를 고르고, 재고가 옮겨진 다음 15분부터 사고판다. 한 번에 도는 돈은 전체의 절반, 코인마다 얇은 쪽 15분 거래대금의 cap까지."""
    X = np.where(M, -1, best); C = np.where(bu > ub, U, B); out = np.zeros(len(rng)); act = np.zeros(len(rng))
    lr = np.zeros((N, J)); lr[1:] = np.nan_to_num(np.log(C[1:] / C[:-1])); lr = np.clip(lr, -.5, .5); q = np.minimum(VU, VB); sel = np.argsort(-X, 1)[:, :top]
    for a, s in enumerate(rng):
        W = 1.; prev = {}
        for i in range(s, s + 672):
            left = .5 * W; pr = 0.; new = {}
            for j in sel[i - 1]:
                if X[i - 1, j] <= thr or left <= 0: break
                if j in prev:                                          # 앞 칸에서 이미 고른 코인만 재고가 도착해 있다
                    k = min(left, cap * q[i, j] / 5e6)
                    if X[i, j] > -1: pr += k * X[i, j]; left -= k; act[a] += 1
                if not hedge: pr += min(.5 * W / top, cap * q[i - 1, j] / 5e6 * 2) * lr[i, j]
                new[j] = 1
            for j in new:
                if j not in prev: pr -= .5 * W / top * .002            # 새로 재고를 만드는 비용
            prev = new; W = max(.01, W + pr)
            if W >= 2: break
        out[a] = W
    return out, act / 672
print("\n[일주일씩 이어 돌리기] 5백만원, 얇은 쪽 15분 거래대금의 5%까지")
for nm, M in (("모두 열림", np.zeros((N, J), bool)), ("막힌 코인·3% 초과 제외", SHUT[None] | (np.abs(np.nan_to_num(gap)) > .03))):
    for cap in (.02, .05):
        for hedge in (True, False):
            o, a = week(M, cap, hedge); print(f"  {nm} 상한 {cap:.0%} {'코인 가격 변동 없음(막았다고 볼 때)' if hedge else '코인 가격 변동 포함'}: 2배 {(o >= 2).mean():.0%} 중간 {np.median(o) - 1:+.1%} 평균 {o.mean() - 1:+.1%} 10/90% {np.quantile(o, .1) - 1:+.1%}/{np.quantile(o, .9) - 1:+.1%} | 최근 90일 2배 {(o[-360:] >= 2).mean():.0%} 중간 {np.median(o[-360:]) - 1:+.1%}", flush=True)
NEW = np.zeros((N, J), bool)
for j in range(J):
    i = np.flatnonzero(np.isfinite(U[:, j]))
    if len(i) and i[0] > 96: NEW[i[0]:i[0] + 288, j] = True               # 업비트에 새로 상장된 뒤 사흘
cl = SHUT[None] | (np.abs(np.nan_to_num(gap)) > .05); print("\n[더 까다롭게 고를 때] 5% 넘는 격차와 막힌 코인 제외, 상한 5%")
for nm, M in (("모든 코인", cl), ("업비트 새 상장 사흘만", cl | ~NEW)):
    for thr in (.004, .008, .012):
        for hedge in (True, False): o, a = week(M, .05, hedge, thr=thr, top=1); print(f"  {nm} 문턱 {thr:.1%} {'변동 없음' if hedge else '변동 포함'}: 2배 {(o >= 2).mean():.1%} 중간 {np.median(o) - 1:+.1%} 평균 {o.mean() - 1:+.1%} 10/90/99% {np.quantile(o, .1) - 1:+.1%}/{np.quantile(o, .9) - 1:+.1%}/{np.quantile(o, .99) - 1:+.1%} | 거래한 주 {(a > 0).mean():.0%}, 그 주의 평균 {o[a > 0].mean() - 1 if (a > 0).any() else 0:+.1%}", flush=True)
print("\n[업비트에 새로 상장된 코인: 상장 뒤 날짜별 빗썸→업비트로 남는 폭의 중간값과 0.5% 넘은 비율]")
for j in range(J):
    i = np.flatnonzero(np.isfinite(U[:, j]))
    if len(i) and i[0] > 96 and np.isfinite(B[:i[0], j]).any():
        s = i[0]; print(f"  {names[j]:8} {hour(s)}", " | ".join(f"{lab} {np.median(x):+.1%} {(x > .005).mean():.0%}" for lab, lo, hi in (("첫날", 0, 96), ("2~3일", 96, 288), ("4~7일", 288, 672), ("8~14일", 672, 1344)) for x in [bu[s + lo:s + hi, j][bu[s + lo:s + hi, j] > -1]] if len(x)))
