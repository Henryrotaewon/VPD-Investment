"""코인을 실제로 옮기며 하는 업비트와 빗썸 차익매매를 1분봉 21일로 이어 본다. 분봉의 마지막 체결가끼리라 동시 호가가 아니고, 업비트 쪽 입출금이 열려 있었는지는 알 수 없다.

한쪽에서 싸게 사서 옮기고(T분 잠금, 출금 수수료), 도착한 뒤 그때 가격으로 판다. 다음에는 반대쪽으로 싼 코인을 사서 돌아온다.
비용: 업비트 0.1%, 빗썸 0.3%(수수료+추가), 양쪽 밀림 h. 최근 10분 거래대금이 양쪽 모두 3천만원 넘는 코인만.
"""
import glob, json, sys, urllib.request, warnings
import numpy as np
warnings.simplefilter("ignore"); root = sys.argv[1]; T = 21 * 1440
def get(u): return json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0"}), timeout=15))
Z = [np.load(f) for f in sorted(glob.glob(root + "/**/pair1_*.npz", recursive=True))]; names = [m for z in Z for m in json.loads(str(z["meta"]))]; J = len(names)
P = np.full((2, T, J), np.nan, np.float32); V = np.zeros((2, T, J), np.float32); j = 0
for z in Z:
    for m in json.loads(str(z["meta"])):
        for a, c in enumerate("ub" if z[f"{m}|ut"].size and z[f"{m}|bt"].size else ""): t = z[f"{m}|{c}t"]; P[a, t, j] = z[f"{m}|{c}v"][:, 2]; V[a, t, j] = z[f"{m}|{c}v"][:, 3]
        j += 1
def ff(X, n):                                                        # 최근 n분 안의 마지막 체결가
    i = np.where(np.isfinite(X), np.arange(T)[:, None], -10 ** 6); np.maximum.accumulate(i, 0, out=i); return np.where(np.arange(T)[:, None] - i <= n, np.take_along_axis(X, np.maximum(i, 0), 0), np.nan)
Q = np.stack([ff(P[0], 3), ff(P[1], 3)]); cv = np.cumsum(V, 1, dtype=np.float64); v10 = cv.copy(); v10[:, 10:] -= cv[:, :-10]; liq = (v10 > 3e7).all(0) & (np.abs(Q[1] / Q[0] - 1) < .03)      # 3% 넘게 벌어진 것은 입출금이 막힌 코인으로 보고 뺀다
fee = np.full(J, np.nan); rate = np.zeros(J); px = np.nanmedian(P[1], 0)
try:
    d = get("https://api.bithumb.com/v2/fee/inout/ALL"); print("빗썸 수수료 답의 모양:", json.dumps(d, ensure_ascii=False)[:300])
    for x in (d if isinstance(d, list) else d.get("data", [])):
        c = "KRW-" + str(x.get("currency"))
        if c in names and x["networks"]:                          # 빗썸은 많은 코인에 출금액의 1%를 받는다. 500만원어치를 옮길 때 가장 싼 네트워크
            k = names.index(c); rate[k], fee[k] = min(((float(n["withdraw_rate"] or 0), float(n["withdraw_fee_quantity"] or 0)) for n in x["networks"]), key=lambda y: y[0] * 5e6 + y[1] * np.nan_to_num(px[k]))
except Exception as e: print("빗썸 수수료를 받지 못함", repr(e)[:200])
try: w = {("KRW-" + k): (v["deposit_status"], v["withdrawal_status"]) for k, v in get("https://api.bithumb.com/public/assetsstatus/ALL")["data"].items()}
except Exception: w = {}
opn = np.array([w.get(n, (1, 1)) == (1, 1) for n in names]); feek = np.nan_to_num(fee * px, nan=3000.); FX = (np.full(J, 2000.), feek); RT = (np.zeros(J), rate)      # 업비트 출금 수수료는 모두 2,000원으로 가정(확인 못 함)
print(f"공통 코인 {J}개, 지금 빗썸 입출금이 열린 코인 {opn.sum()}개, 출금 수수료를 아는 코인 {np.isfinite(fee).sum()}개, 1%를 받는 코인 {(rate > 0).sum()}개")
G = Q[1] / Q[0] - 1                                                 # 빗썸이 비싸면 +
big = np.abs(G) > .008; age = np.zeros((T, J), np.int32)             # 같은 방향으로 0.8% 넘게 벌어진 채 이어진 시간
sg = np.sign(G)
for t in range(1, T): age[t] = np.where(big[t] & (sg[t] == sg[t - 1]), age[t - 1] + 1, 0)
g = big & liq; print(f"0.8% 넘게 벌어진 (코인, 분) {g.sum() / 21:,.0f}/일, 그중 6시간 넘게 이어진 것 {(g & (age > 360)).sum() / g.sum():.0%}, 1시간 안 {(g & (age <= 60)).sum() / g.sum():.0%}")
for h in (10, 30, 60):
    a = g[:-h]; r = (G[h:] / G[:-h])[a]; r = r[np.isfinite(r)]; f = a & (age[:-h] <= 60); r2 = (G[h:] / G[:-h])[f]; r2 = r2[np.isfinite(r2)]; print(f"  {h}분 뒤 남은 격차(중간값): 전체 {np.median(r):.0%}, 생긴 지 1시간 안 {np.median(r2):.0%}")
CO = (.001, .003)
def loop(s, Tm, h, ok, thr=.004, days=7):
    W, L, t, n, wins = 5e6, 0, s, 0, 0; end = s + days * 1440; use = {}
    while t < end - Tm - 5:
        A, B = Q[L, t], Q[1 - L, t]; e = B * (1 - h) * (1 - CO[1 - L]) / (A * (1 + h) * (1 + CO[L])) * (1 - RT[L]) - 1 - FX[L] / W; e = np.where(ok[t], e, -1); k = int(np.nanargmax(np.nan_to_num(e, nan=-1.)))
        if e[k] > thr:
            q = W / (A[k] * (1 + h) * (1 + CO[L])); u = t + 1 + Tm
            while u < min(end, T) - 1 and not np.isfinite(Q[1 - L, u, k]): u += 1
            p = Q[1 - L, u, k]
            if not np.isfinite(p): p = B[k] * .97
            W2 = q * (1 - RT[L][k]) * p * (1 - h) * (1 - CO[1 - L]) - FX[L][k]; wins += W2 > W; W = W2; use[k] = use.get(k, 0) + 1; n += 1; L = 1 - L; t = u + 1; continue
        # 이쪽에서 살 것이 없고 반대쪽에 큰 것이 있으면 격차가 없는 코인(XRP)으로 돈만 옮긴다: 약 0.5%
        e2 = A * (1 - h) * (1 - CO[L]) / (B * (1 + h) * (1 + CO[1 - L])) * (1 - RT[1 - L]) - 1 - FX[1 - L] / W; e2 = np.where(ok[t], e2, -1)
        if np.nanmax(np.nan_to_num(e2, nan=-1.)) > thr + .006: W = W * (1 - .0045 - h) - 500; L = 1 - L; t += Tm + 1; continue
        t += 1
    return W / 5e6, n, wins / max(n, 1), use
S = range(120, T - 7 * 1440, 360)
print("\n일주일 라운드(6시간마다 다시 시작, 21일이라 서로 겹치지 않는 주는 3개뿐)")
for lab, base in (("빗썸이 지금 열린 코인 전부", liq & opn), ("벌어진 지 1시간 안인 것만", liq & opn & (age <= 60)), ("벌어진 지 10분 안인 것만", liq & opn & (age <= 10))):
    for Tm, h in ((10, .0015), (30, .0015), (60, .0015), (30, .003)):
        R = [loop(s, Tm, h, base) for s in S]; w = np.array([r[0] for r in R]); use = {}
        for r in R:
            for k, x in r[3].items(): use[names[k][4:]] = use.get(names[k][4:], 0) + x
        print(f"{lab} | 전송 {Tm}분 밀림 {h:.2%} | 중간 {(np.median(w) - 1) * 100:+.1f}% 최저 {(w.min() - 1) * 100:+.1f}% 최고 {(w.max() - 1) * 100:+.1f}% | 옮긴 횟수 {np.mean([r[1] for r in R]):.0f} 이익으로 끝난 비율 {np.mean([r[2] for r in R]):.0%} | 많이 쓴 코인 {sorted(use.items(), key=lambda x: -x[1])[:6]}", flush=True)
print("\n[옮기지 않고 미리 산 재고로만] 코인 하나를 반씩 나눠 들고, 벌어지면 비싼 쪽에서 팔고 싼 쪽에서 사고, 반대로 벌어지면 되돌린다. 코인값 변동은 뺀 차익만")
out = []
for k in range(J):
    if liq[:, k].mean() < .3: continue
    side, pnl, n = 0, 0., 0                                          # side: 재고가 몰린 쪽 (+1 업비트에 원화, -1 빗썸에 원화)
    x = G[:, k]
    for t in np.where(liq[:, k] & np.isfinite(x))[0]:
        if x[t] > .007 and side != 1: pnl += (x[t] - .007) * (.25 if side == 0 else .5); side = 1; n += 1       # 비용 0.4% + 밀림 0.3%
        elif x[t] < -.007 and side != -1: pnl += (-x[t] - .007) * (.25 if side == 0 else .5); side = -1; n += 1
    v = V[0, :, k].sum(); out.append((pnl / 3 - (np.nanmean(np.abs(x[-60:])) * .5 / 3 if side else 0), n, names[k][4:]))
out.sort(reverse=True); print(f"코인 {len(out)}개, 일주일 차익(평가금액의 %): 상위 {[(c, round(a * 100, 2), n) for a, n, c in out[:10]]} 중간 {np.median([a for a, *_ in out]) * 100:.2f}%")
