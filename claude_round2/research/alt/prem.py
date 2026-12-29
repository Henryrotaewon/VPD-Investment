"""분봉으로만 본 차익매매. 동시 호가가 아니라 봉의 마지막 체결가끼리의 비교라, 실제로 잡을 수 있는 기회보다 많고 크게 나온다.

[가] 업비트와 빗썸 현물 (1분봉 21일): 비용을 빼고 남는 분이 얼마나 되는지, 다음 분에도 남는지.
[나] 업비트 현물 매수 + OKX 선물 매도 (5분봉 1년): 벌어진 값이 좁혀질 때까지 들고 있기, 펀딩비 포함. 태원에게 OKX 계정이 없고 2-2 선물 예외도 차익매매에는 못 쓰므로 참고용.
"""
import calendar, glob, json, sys, time, urllib.request, warnings
import numpy as np
warnings.simplefilter("ignore"); root = sys.argv[1]
CU, CB = .001, .003                                                # 편도 비용: 업비트, 빗썸
Z = [np.load(f) for f in sorted(glob.glob(root + "/**/pair1_*.npz", recursive=True))]; T = 21 * 1440; rows = []; allnet = []
for z in Z:
    for m in json.loads(str(z["meta"])):
        if not (z[f"{m}|ut"].size and z[f"{m}|bt"].size): continue
        U, B = np.full(T, np.nan), np.full(T, np.nan); VU, VB = np.zeros(T), np.zeros(T)
        for X, W, c in ((U, VU, "u"), (B, VB, "b")): t = z[f"{m}|{c}t"]; X[t] = z[f"{m}|{c}v"][:, 2]; W[t] = z[f"{m}|{c}v"][:, 3]
        both = np.isfinite(U) & np.isfinite(B)
        if both.sum() < 200: continue
        ub, bu = B * (1 - CB) / (U * (1 + CU)) - 1, U * (1 - CU) / (B * (1 + CB)) - 1; net = np.where(both, np.fmax(ub, bu), np.nan); d = np.where(ub > bu, 1, -1); g = net > 0
        cap = .1 * np.minimum(VU, VB); nx = g[:-1] & (net[1:] > 0) & (d[1:] == d[:-1]); alive = g[:-1] & both[1:]; pnl = np.nansum(np.where(g, net * cap, 0)) / 21
        rows.append((m[4:], both.mean(), g.sum() / 21, np.nanmedian(net[g]) if g.any() else 0, nx.sum() / max(alive.sum(), 1), pnl, (VU.sum() + VB.sum()) / 21 / 1e8, (d[g] == 1).mean() if g.any() else 0, np.nanmedian(np.abs(U / B - 1))))
rows.sort(key=lambda r: -r[5]); print(f"[가] 공통 코인 {len(rows)}개, 21일. 기회 = 두 거래소 모두 체결이 있던 분에 비용(왕복 0.4%)을 빼고 남은 분")
print("하루 기회(분) 합계 %.0f, 코인마다 하루 중간값 %.1f분, 하루 한 번 이상인 코인 %d개" % (sum(r[2] for r in rows), np.median([r[2] for r in rows]), sum(r[2] >= 1 for r in rows)))
print("두 거래소 가격 차이의 중간값(코인들의 중간) %.3f%%" % (np.median([r[8] for r in rows]) * 100))
print("그 분 거래대금의 10%%를 모두 잡았을 때 하루 이익 합계(원) %.0f, 상위 10개가 %.0f%%" % (sum(r[5] for r in rows), 100 * sum(r[5] for r in rows[:10]) / max(1, sum(r[5] for r in rows))))
print("코인 | 둘 다 체결된 분 | 하루 기회(분) | 남는 폭 중간 % | 다음 분에도 남음 | 하루 이익(원, 상한) | 하루 거래대금(억) | 업비트에서 사는 쪽 비율")
for r in rows[:25]: print(f"{r[0]:8s} {r[1]:.0%} {r[2]:6.1f} {r[3] * 100:.2f} {r[4]:.0%} {r[5]:9.0f} {r[6]:7.0f} {r[7]:.0%}")

D = 86400; ZO = [np.load(f) for f in sorted(glob.glob(root + "/**/okx_*.npz", recursive=True))]; ZU = [np.load(f) for f in sorted(glob.glob(root + "/**/spot5_*.npz", recursive=True))]; N = 366 * 288; T0 = int(ZO[0]["T0"]) // 1000
def get(u):
    for k in range(8):
        try: return json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0"}), timeout=20))
        except Exception: time.sleep(1 + k)
    raise SystemExit(u)
FX = np.full(N, np.nan); t = T0 + N * 300
while t > T0:
    d = get("https://api.upbit.com/v1/candles/minutes/5?market=KRW-USDT&count=200&to=" + time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))); s = [calendar.timegm(time.strptime(r["candle_date_time_utc"], "%Y-%m-%dT%H:%M:%S")) for r in d]
    if not d or min(s) >= t: break
    for a, r in zip(s, d):
        if T0 <= a < T0 + N * 300: FX[(a - T0) // 300] = r["trade_price"]
    t = min(s); time.sleep(.12)
i = np.where(np.isfinite(FX), np.arange(N), 0); FX = FX[np.maximum.accumulate(i)]
up = {n[4:]: z for z in ZU for n in json.loads(str(z["meta"]))}; ok = {n.split("-")[0]: z for z in ZO for n in json.loads(str(z["meta"]))}; res = []; ep = []
for c in sorted(set(up) & set(ok)):
    P, S = np.full(N, np.nan), np.full(N, np.nan); a = up[c][f"KRW-{c}|t"] + 288; k = a < N; P[a[k]] = up[c][f"KRW-{c}|v"][k, 3]; VV = np.zeros(N); VV[a[k]] = up[c][f"KRW-{c}|v"][k, 4]; n = f"{c}-USDT-SWAP"; S[ok[c][n + "|t"]] = ok[c][n + "|v"][:, 3]
    p = P / (S * FX) - 1; good = np.isfinite(p) & (VV > 5e6)
    if good.sum() < 2000 or abs(np.nanmedian(p)) > .2: continue
    p[~good] = np.nan; p -= 0; F = ok[c][n + "|f"]; ft, fr = ((F[:, 0] / 1000 - T0) // 300).astype(int), F[:, 1]; res.append((c, np.nanstd(p), np.nanmean(p)))
    # 규칙: 업비트가 최근 하루 중간값보다 x 싸면 사고 선물을 팔아, 그 중간값으로 돌아오거나 48시간이 지나면 닫음
    q = p[good.nonzero()[0]]; tt = good.nonzero()[0]; b = 0
    med = np.array([np.nan if j < 60 else np.median(q[max(0, j - 288):j]) for j in range(0, len(q), 6)]).repeat(6)[:len(q)]
    while b < len(q) - 2:
        if q[b] < med[b] - .012:
            e = b + 1; x = e
            while x < len(q) - 1 and q[x] < med[b] - .001 and tt[x] - tt[e] < 576: x += 1
            fund = fr[(ft > tt[e]) & (ft <= tt[x])].sum() if len(fr) else 0; ep.append((tt[e], tt[x] - tt[e], q[x] - q[e], fund, c)); b = x + 1
        else: b += 1
print(f"\n[나] 업비트 현물과 OKX 선물이 모두 있는 코인 {len(res)}개, 1년. 코인별 프리미엄 표준편차 중간값 {np.median([r[1] for r in res]) * 100:.2f}%")
E = np.array([(a, b, c, d) for a, b, c, d, _ in ep]); cost = .004 + .004      # 네 번의 수수료·추가 비용 0.4% + 업비트 밀림 왕복 0.4%(나눠 체결) + 선물은 작아 뺌
print(f"업비트가 1.2% 넘게 싸진 경우 {len(E)}번 (일주일에 {len(E) / 52:.0f}번), 다음 봉에 들어가 되돌아올 때까지: 폭 평균 {E[:, 2].mean() * 100:.2f}%, 펀딩 평균 {E[:, 3].mean() * 100:.3f}%, 비용 {cost * 100:.1f}% 뺀 뒤 평균 {(E[:, 2] + E[:, 3] - cost).mean() * 100:+.2f}%, 이익으로 끝남 {(E[:, 2] + E[:, 3] > cost).mean():.0%}, 보유 중간값 {np.median(E[:, 1]) / 12:.1f}시간")
from collections import Counter; print("많이 나온 코인", Counter(e[4] for e in ep).most_common(12))
wk = []                                                             # 한 번에 하나, 돈의 65%를 현물로 (나머지는 선물 증거금)
for s in range(5 * 288, N - 7 * 288, 72):
    w, busy = 1., 0
    for a, b, g, f in E[np.argsort(E[:, 0])]:
        if s <= a < s + 7 * 288 - 12 and a >= busy: w *= 1 + .65 * (g + f - cost); busy = a + b
    wk.append(w)
wk = np.array(wk); cut = int(len(wk) * .6); print("일주일 라운드로 이어 붙이면: " + ", ".join(f"{l} 중간 {(np.median(x) - 1) * 100:+.2f}% 평균 {(x.mean() - 1) * 100:+.2f}% 10%/90% {(np.quantile(x, .1) - 1) * 100:+.1f}/{(np.quantile(x, .9) - 1) * 100:+.1f}%" for l, x in (("앞 60%", wk[:cut]), ("뒤 40%", wk[cut:]))))
fund = []; 
for z in ZO:
    for n in json.loads(str(z["meta"])):
        F = z[n + "|f"]
        if len(F): fund.append((n, F))
g = np.zeros((366 * 3 + 9, len(fund)));
for j, (n, F) in enumerate(fund):
    d8 = ((F[:, 0] / 1000 - T0) // 28800).astype(int); k = (d8 >= 0) & (d8 < len(g)); np.add.at(g[:, j], d8[k], F[k, 1])
c = np.cumsum(g, 0); past = c[9:-21] - c[:-30]; fut = c[30:] - c[9:-21]; top = past.argmax(1); r = fut[np.arange(len(top)), top]; print(f"펀딩비만 받기(최근 3일 펀딩이 가장 높던 코인, 일주일): 중간 {np.median(r) * 100:+.2f}% 평균 {r.mean() * 100:+.2f}% (돈의 약 65%만 쓰고 왕복 비용 0.4%와 밀림을 빼기 전, 업비트에 없는 코인도 포함)")
