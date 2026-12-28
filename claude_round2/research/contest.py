"""2라운드 일주일 대결을 OKX 1년치 5분봉으로 되풀이해 전략과 배율을 고른다.

- 종목은 그 시각 직전 24시간 거래대금으로 고른다(지금 순위를 과거에 쓰지 않음). 상장폐지 코인은 빠져 있다.
- 배율 한도와 유지증거금률은 지금 OKX 구간표를 과거에도 쓴다.
- 비용: 편도 수수료 0.05% + 원칙 3-2의 추가 0.05% + 호가 밀림(크기와 거래대금에 따라), 펀딩은 8시간 0.02%를 방향과 관계없이 낸다고 본다.
- 앞 60% 기간에서 고르고, 뒤 40%는 확인에만 쓴다.
"""
import glob, json, math, sys, time, urllib.request
import numpy as np
from numba import njit, prange
M5H = 12; HRS = 168
t00 = time.time()
Z = [np.load(f) for f in sorted(glob.glob(sys.argv[1] + "/**/okx_*.npz", recursive=True))]
meta = {}; [meta.update(json.loads(str(z["meta"]))) for z in Z]
names = sorted(meta); names.remove("BTC-USDT-SWAP"); names = ["BTC-USDT-SWAP"] + names; J = len(names)
N = 366 * 288; A = np.full((5, N, J), np.nan, np.float32)
for z in Z:
    for n in json.loads(str(z["meta"])):
        A[:, z[n + "|t"], names.index(n)] = z[n + "|v"].T
O, H, L, C, QV = A
print(f"코인 {J}개, 채워진 비율 {np.isfinite(C).mean():.2f}, {time.time()-t00:.0f}s", flush=True)

# 지금 구간표: 코인마다 최대 12구간 (상한 수량(코인), 최대배율, 유지증거금률)
TI = np.zeros((J, 12, 3)); TI[:, :, 0] = -1
def get(p):
    for k in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request("https://www.okx.com/api/v5/" + p, headers={"User-Agent": "paper-arena-research/2.0"}), timeout=20) as r: d = json.load(r)
            if d["code"] == "0": return d["data"]
        except Exception: pass
        time.sleep(1 + k)
    return []
for i in range(0, J, 3):
    d = get("public/position-tiers?instType=SWAP&tdMode=cross&instFamily=" + ",".join(n[:-5] for n in names[i:i + 3])); time.sleep(.22)
    for n in names[i:i + 3]:
        for q, r in enumerate(sorted((x for x in d if x["instFamily"] == n[:-5]), key=lambda x: int(x["tier"]))[:12]):
            TI[names.index(n), q] = float(r["maxSz"]) * float(meta[n]["ctVal"]), float(r["maxLever"]), float(r["mmr"])
print("구간표 있는 코인", int((TI[:, 0, 0] > 0).sum()), "| 1구간 최대배율 분포", dict(zip(*np.unique(TI[:, 0, 1], return_counts=True))), flush=True)

# 1시간 단위 신호. h시 신호는 h시 정각까지 닫힌 봉만 쓴다
NH = N // M5H; CH = C[M5H - 1::M5H]; VH = np.nansum(QV.reshape(NH, M5H, J), 1)
lr = np.diff(np.log(CH), axis=0, prepend=np.nan)
def roll(x, n, f):
    out = np.full_like(x, np.nan)
    for h in range(n - 1, NH): out[h] = f(x[h - n + 1:h + 1], 0)
    return out
with np.errstate(all="ignore"):
    import warnings; warnings.simplefilter("ignore")
    v = roll(lr, 48, np.std); q24 = np.nan_to_num(roll(VH, 24, np.sum))
    ret = lambda n: np.log(CH) - np.vstack([np.full((n, J), np.nan), np.log(CH[:-n])])
    r = {n: ret(n) for n in (3, 6, 12, 24, 72)}
    z = {n: r[n] / (v * n ** .5) for n in r}
    v[v < .0005] = np.nan
    trend = lambda a, b: np.where(np.sign(z[a]) == np.sign(z[b]), .5 * z[a] + .5 * z[b], 0)
    vr = VH / (q24 / 24)
    SIG = {"추세24/72": trend(24, 72), "추세6/24": trend(6, 24), "추세12/72": trend(12, 72),
           "거래량급증3h": np.where(vr > 3, z[3], 0), "반전6h": -z[6],
           "돌파24h": np.where(np.abs(r[24]) > 0, np.sign(z[24]) * np.where(np.abs(z[24]) > 1.5, 1, 0) * np.minimum(vr, 6), 0)}
rank = (-q24).argsort(1).argsort(1); DV = np.nan_to_num(v * 24 ** .5)
SIG = {k: np.nan_to_num(x).astype(np.float64) for k, x in SIG.items()}
btc24 = np.nan_to_num(r[24][:, 0])


@njit
def tier(TI, j, qty):
    for k in range(12):
        if TI[j, k, 0] < 0: break
        if qty <= TI[j, k, 0]: return TI[j, k, 1], TI[j, k, 2]
    return 0., 1.

@njit
def slip(n, vol): return min(.02, 3e-4 + 8e-4 * math.sqrt(n / 34000.) * math.sqrt(5e7 / max(vol, 1e6)))

@njit
def contest(h0, O, H, L, C, S, OK, Q24, DV, TI, thr, lev, risk, k, take, trail, add, goal, hrs, start):
    """lev: 고정 배율(0이면 risk로 정함), risk: 손절 한 번에 잃을 평가금액 비율. 모두 거래소 구간표 한도 안. (끝 금액 배수, 거래 수, 보유 비율)"""
    W0 = 5e6 / 1346.; w = start; q = e = best = stop = fl = 0.; took = False; hasfl = False; i = -1; nt = 0; held = 0; FEE = .001; mm = .02; lmax = 0.
    b0 = h0 * 12 + 6; b1 = (h0 + hrs) * 12     # 원화를 USDT로 바꿔 옮기는 30분은 거래하지 못함
    vol = 1e8
    for b in range(b0, b1):
        h = b // 12 - 1
        if q == 0 and b % 12 == 0 or (q == 0 and b == b0):
            j = -1; bs = thr
            for x in range(S.shape[1]):
                if OK[h, x] and abs(S[h, x]) >= bs and TI[x, 0, 0] > 0: j = x; bs = abs(S[h, x])
            if j >= 0 and np.isfinite(O[b, j]):
                s = 1. if S[h, j] > 0 else -1.; st = min(.18, max(.01, DV[h, j] * k))
                want = lev if lev > 0 else risk / (st + .004)
                for _ in range(4):
                    ml, mm = tier(TI, j, want * w * W0 / O[b, j]); want = min(want, ml)
                if want >= 1:
                    vol = Q24[h, j]; n = w / (1 / want + FEE); sl = slip(n * W0, vol)
                    e = O[b, j] * (1 + s * sl); q = s * n / e; w -= n * FEE; best = O[b, j]; stop = st; took = False; hasfl = False; i = j; nt += 1; lmax = want
        if q == 0: continue
        held += 1; s = 1. if q > 0 else -1.; o = O[b, i]; c = C[b, i]
        if not np.isfinite(c): continue
        hi, lo = (H[b, i], L[b, i]) if s > 0 else (L[b, i], H[b, i])
        sl = slip(abs(q) * o * W0, vol); w -= abs(q) * o * .0002 / 96
        line = best * (1 - s * stop * (trail if took else 1.))
        if hasfl: line = max(line, fl) if s > 0 else min(line, fl)
        liq = (q * e - w) / (q - (mm + .0005) * abs(q))
        hs = s * (lo - line) <= 0; hl = s * (lo - liq) <= 0
        if hl and not (hs and s * (line - liq) > 0 and s * (o - liq) > 0): return 0., nt, held / (b1 - b0)
        if hs:
            f = (min(line, o) if s > 0 else max(line, o)) * (1 - s * (2 * sl + .0005)); w += q * (f - e) - abs(q) * f * FEE; q = 0.
            if w < .003: return 0., nt, held / (b1 - b0)
            continue
        g = ((goal - w) / q + e) / (1 - s * FEE) / (1 - s * sl)
        if g > 0 and s * (hi - g) >= 0: return goal, nt, held / (b1 - b0)
        if s * (hi - best) > 0: best = hi
        if take > 0 and not took and s * (hi / e - 1) >= take * stop:
            f = e * (1 + s * take * stop) * (1 - s * sl); d = q * .5; w += d * (f - e) - abs(d) * f * FEE; q -= d; took = True; fl = e * (1 + s * .003); hasfl = True
        line = best * (1 - s * stop * (trail if took else 1.))
        if s * (c - line) <= 0:
            f = c * (1 - s * sl); w += q * (f - e) - abs(q) * f * FEE; q = 0.; continue
        if add and not took and b % 12 == 11:                     # 이익 재투자: 처음 정한 배율까지 다시 채움
            eq = w + q * (c - e); have = abs(q) * c
            if eq > 0 and have < .75 * eq * lmax:
                ml, mm2 = tier(TI, i, eq * lmax * W0 / c); n = eq * min(lmax, ml) * .995 - have
                if n > 0:
                    mm = mm2; f = c * (1 + s * slip(n * W0, vol)); dq = s * n / f; w -= n * FEE; e = (e * q + f * dq) / (q + dq); q += dq
    if q != 0:
        s = 1. if q > 0 else -1.; f = C[b1 - 1, i]
        if not np.isfinite(f): f = e
        f *= 1 - s * slip(abs(q) * f * W0, vol); w += q * (f - e) - abs(q) * f * FEE
    return max(w, 0.), nt, held / (b1 - b0)

@njit(parallel=True)
def many(hs, O, H, L, C, S, OK, Q24, DV, TI, thr, lev, risk, k, take, trail, add, goal, hrs, start):
    out = np.zeros((len(hs), 3))
    for a in prange(len(hs)): 
        x, y, u = contest(hs[a], O, H, L, C, S, OK, Q24, DV, TI, thr, lev, risk, k, take, trail, add, goal, hrs, start)
        out[a, 0] = x; out[a, 1] = y; out[a, 2] = u
    return out

starts = np.arange(120, NH - HRS, 6); CUT = int(NH * .6)
SEL = starts + HRS <= CUT; CON = starts >= CUT
START = 1 - .0005 * 2 - 1346 / 5e6 - .0004     # 원화 -> USDT 수수료, 추가 비용, 출금 수수료 1 USDT, 호가 차이
rng = np.random.default_rng(7)
def boot(x, m):                                 # 일주일 덩어리 붓스트랩 표준오차
    y = x[m]; nb = max(1, len(y) // 28); ix = rng.integers(0, len(y) - 28, (400, nb)); return y[(ix[:, :, None] + np.arange(28)).reshape(400, -1)].mean(1).std() * 100
def run(name, sig="추세24/72", thr=2., lev=7., risk=0., k=1.5, take=1., trail=.5, add=True, top=20, minv=2e7, btc=True, goal=2., show=True, S=None):
    S = SIG[sig] if S is None else S
    OK = (rank < top) & (q24 >= minv) & np.isfinite(v)
    if btc: OK = OK & (np.sign(S) == np.sign(btc24)[:, None])
    x = many(starts, O, H, L, C, S, OK, q24, DV, TI, thr, lev, risk, k, take, trail, add, goal, HRS, START); w = x[:, 0]
    d = dict(name=name); out = []
    for lab, m in (("고름", SEL), ("확인", CON)):
        g = w >= goal - 1e-9; d[lab] = [g[m].mean() * 100, (w[m] < .05).mean() * 100, (w[m] < .5).mean() * 100, np.median(w[m]), boot(g, m), np.log(np.maximum(w[m], .05)).mean()]
        out.append(f"{lab} 목표 {d[lab][0]:4.1f}±{d[lab][4]:.0f} 탈락 {d[lab][1]:4.1f} 반토막 {d[lab][2]:4.1f} 중간 {d[lab][3]:.2f}")
    f = np.minimum(starts * 8 // NH, 7); per = " ".join(f"{(w[f == z] >= goal - 1e-9).mean() * 100:.0f}" for z in range(8))
    if show: print(f"{name:44s} | {out[0]} | {out[1]} | 거래 {x[:, 1].mean():4.1f} 보유 {x[:, 2].mean() * 100:3.0f}% | 8구간 {per}", flush=True)
    d["w"] = w; return d

if __name__ == "__main__":
    print(f"준비 {time.time()-t00:.0f}s, 시작점 고름 {SEL.sum()} (독립 약 {SEL.sum()//28}주) 확인 {CON.sum()} (약 {CON.sum()//28}주)", flush=True)
    print("\n[1] 1라운드 규칙 그대로, 배율만")
    for l in (3, 5, 7, 10, 15, 20, 30, 50): run(f"추세24/72 2.0 손절1.5 {l}배", lev=float(l))
    print("\n[2] 손절 한 번에 잃을 비율로 배율을 정함 (거래소 한도 안)")
    for rk in (.15, .25, .35, .5, .65): run(f"추세24/72 2.0 손절1.5 위험 {rk:.0%}", lev=0., risk=rk)
    print("\n[3] 신호 (위험 35%)")
    for sg in SIG:
        for th in ((1.5, 2., 2.5) if "추세" in sg else (2., 3.)): run(f"{sg} {th} 위험35%", sig=sg, thr=th, lev=0., risk=.35)
    print("\n[4] 손절 폭, 이익 확정, 재투자, BTC 방향, 종목 수 (위험 35%)")
    for kk in (.5, .75, 1., 2.): run(f"손절 {kk}", lev=0., risk=.35, k=kk)
    run("이익 확정 없음", lev=0., risk=.35, take=0.); run("확정 2배 거리", lev=0., risk=.35, take=2.); run("재투자 없음", lev=0., risk=.35, add=False)
    run("확정·재투자 없음", lev=0., risk=.35, take=0., add=False); run("BTC 방향 무관", lev=0., risk=.35, btc=False)
    for tp, mv in ((10, 2e7), (40, 2e7), (20, 5e7), (20, 1e8)): run(f"상위 {tp}, {mv/1e6:.0f}백만 달러 이상", lev=0., risk=.35, top=tp, minv=mv)
    print("\n[5] 비교 기준: 방향을 무작위로 (같은 종목·시각)")
    for sd in range(3):
        fl = np.random.default_rng(sd).choice([-1., 1.], SIG["추세24/72"].shape); run(f"무작위 방향 {sd} 위험35%", lev=0., risk=.35, btc=False, S=SIG["추세24/72"] * fl)
    print(f"끝 {time.time()-t00:.0f}s")
