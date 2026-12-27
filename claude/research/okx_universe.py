"""OKX를 쓰면 남은 약 99시간에 4,839,769원 -> 1,000만원 확률이 오르는지.

자료: OKX 공개 USDT 무기한 1시간봉(7/25~12/27). 대상 후보는 지금 OKX 24시간 거래대금 상위 90개 (지금 기준으로 골라 과거에 뜬 코인이 더 들어가는 쏠림이 있음, 상장폐지 코인은 빠짐).
매매는 지금 엔진과 같음: 추세 2.0 + BTC 같은 방향, 7배(OKX 종목 최대 배율이 더 낮으면 그만큼), 손절 하루 변동폭 1.5배, 손절 폭만큼 이익이면 절반 확정, 1,000만원 닿는 가격에 정리.
1시간봉이라 한 시간 안의 순서는 모름: 손절을 먼저 따짐. 비용은 지금 가정 그대로(수수료 0.10%, 미끄러짐 0.08%).
OKX로 옮기는 비용: 바이낸스에서 USDT를 한 번 옮긴다고 보고 1 USDT와 1시간(그동안 잠김)을 뺌.
비교: (가) 바이낸스 선물 목록에 있는 코인만, OKX 가격으로 (나) OKX 상위 20 (다) OKX 상위 40 (라) 상위 40이되 하루 거래대금 5천만 달러 이상.
"""
import json, math, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import numpy as np

BASE = "https://www.okx.com/api/v5/"
T0 = int(datetime(2026, 7, 25, tzinfo=timezone.utc).timestamp() * 1000); T1 = int(datetime(2026, 12, 27, 12, tzinfo=timezone.utc).timestamp() * 1000)
NH = (T1 - T0) // 3_600_000
FEE, SLIP, INT1 = .001, .0008, .0003 / 8
W0, GOAL, HOURS = 4_839_769 / 5e6, 2.0, 99
STABLE = set("USDC FDUSD TUSD USDP DAI BUSD USDE USD1 XUSD BFUSD EUR GBP TRY PAXG XAUT XAU XAG".split())
BINANCE = set(json.loads((Path(__file__).parents[1] / "futures_rules.json").read_text())["symbols"])


def get(path):
    for k in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(BASE + path, headers={"User-Agent": "paper-arena-research/1.0"}), timeout=20) as r:
                d = json.load(r)
            if d.get("code") == "0": return d["data"]
        except Exception:
            pass
        time.sleep(1.5 * (k + 1))
    return None


inst = {x["instId"]: x for x in get("public/instruments?instType=SWAP") if x["settleCcy"] == "USDT" and x["ctType"] == "linear"}
tick = [x for x in get("market/tickers?instType=SWAP") if x["instId"] in inst]
vol = lambda x: float(x["volCcy24h"]) * float(x["last"])
names = [x["instId"] for x in sorted(tick, key=lambda x: -vol(x)) if x["instId"].split("-")[0] not in STABLE][:90]
if "BTC-USDT-SWAP" not in names: names = ["BTC-USDT-SWAP"] + names[:-1]
names.remove("BTC-USDT-SWAP"); names = ["BTC-USDT-SWAP"] + names
print("후보", len(names), "개 중 바이낸스 선물에도 있는 것", sum(n.replace("-USDT-SWAP", "USDT") in BINANCE for n in names), flush=True)


def hist(n):
    out, after = {}, T1
    while after > T0:
        d = get(f"market/history-candles?instId={n}&bar=1H&limit=100&after={after}")
        if not d: break
        for r in d: out[int(r[0])] = [float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7])]
        after = int(d[-1][0]); time.sleep(.12)
    return out


t = time.time()
with ThreadPoolExecutor(6) as ex: H = list(ex.map(hist, names))
J = len(names); A = np.full((5, NH, J), np.nan)
for j, h in enumerate(H):
    for ts, v in h.items():
        k = (ts - T0) // 3_600_000
        if 0 <= k < NH: A[:, k, j] = v
print(f"1시간봉 {time.time() - t:.0f}초, 빈 값 {np.isnan(A[3]).mean():.3f}", flush=True)
O, Hi, Lo, C, QV = A
lr = np.diff(np.log(C), axis=0, prepend=np.nan)
v = np.array([np.nanstd(lr[max(0, h - 47):h + 1], 0) if h >= 48 else np.full(J, np.nan) for h in range(NH)])
ret = lambda n: np.log(C) - np.vstack([np.full((n, J), np.nan), np.log(C[:-n])])
r24, r72 = ret(24), ret(72); q24 = np.array([np.nansum(QV[max(0, h - 23):h + 1], 0) for h in range(NH)])
with np.errstate(all="ignore"):
    z24, z72 = r24 / (v * 24 ** .5), r72 / (v * 72 ** .5); same = np.sign(z24) == np.sign(z72)
    S = (.5 * z24 + .5 * z72) * same * (np.sign(z24) == np.sign(r24[:, :1]))
DV = np.nan_to_num(v * 24 ** .5)
maxlev = np.array([float(inst[n]["lever"]) for n in names]); onb = np.array([n.replace("-USDT-SWAP", "USDT") in BINANCE for n in names])


def universe(top, minq, binance_only):
    q = np.where(np.isfinite(q24), q24, 0.0)
    if binance_only: q = np.where(onb, q, 0.0)
    rank = (-q).argsort(1).argsort(1)
    return (rank < top) & (q >= minq) & np.isfinite(v) & (v > .0005)


def contest(h0, ok, lev=7.0, k=1.5, move_cost=True):
    w = W0 - (1350 / 5e6 if move_cost else 0)    # 출금 비용 1 USDT (약 1,350원)
    q = e = best = stop = 0.0; i = -1; took = False; fl = None; start = h0 + (1 if move_cost else 0)
    for h in range(start, h0 + HOURS):
        if q == 0:
            row = np.where(ok[h - 1], np.abs(np.nan_to_num(S[h - 1])), 0.0); j = int(row.argmax())
            if row[j] >= 2.0 and np.isfinite(O[h, j]):
                i = j; L = min(lev, maxlev[j]); s = np.sign(S[h - 1, j]); e = best = O[h, i] * (1 + s * SLIP)
                n = w / (1 / L + FEE); q = s * n / e; w -= n * FEE; stop = min(.18, max(.02, DV[h - 1, j] * k)); took = False; fl = None
            else:
                continue
        s = 1 if q > 0 else -1; o, hh, ll, c = O[h, i], Hi[h, i], Lo[h, i], C[h, i]
        if not np.isfinite(c): continue
        if not np.isfinite(o): o = c
        if not np.isfinite(hh) or not np.isfinite(ll): hh = ll = c
        w -= abs(q) * o * INT1
        line = best * (1 - s * stop * (.5 if took else 1)); line = line if fl is None else (max(line, fl) if s > 0 else min(line, fl))
        bad, top = (ll, hh) if s > 0 else (hh, ll); liq = (q * e - w) / (q - .015 * abs(q))
        if s * (bad - liq) <= 0 and not (s * (line - liq) > 0 and s * ((min if s > 0 else max)(line, o, c) - liq) > 0):
            return 0.0
        if s * (bad - line) <= 0:
            f = (min if s > 0 else max)(line, o, c) * (1 - s * SLIP); w += q * (f - e) - abs(q) * f * FEE; q = 0.0
            if w <= .005: return 0.0
            continue
        best = max(best, top) if s > 0 else min(best, top)
        if not took and s * (top - e * (1 + s * stop)) >= 0:
            tp = e * (1 + s * stop); raw = tp if s * (o - tp) < 0 else o; f = raw * (1 - s * SLIP); dq = q * .5
            w += dq * (f - e) - abs(dq) * f * FEE; q -= dq; took = True; fl = e * 1.003 ** s
        gp = ((GOAL - w) / q + e) / (1 - s * FEE) / (1 - s * SLIP)
        if gp > 0 and s * (top - gp) >= 0: return GOAL
        f = c * (1 - s * SLIP)
        if s * (c - (best * (1 - s * stop * (.5 if took else 1)))) <= 0: w += q * (f - e) - abs(q) * f * FEE; q = 0.0
    if q:
        cc = C[h0:h0 + HOURS, i]; cc = cc[np.isfinite(cc)]
        f = cc[-1] * (1 - np.sign(q) * SLIP); w += q * (f - e) - abs(q) * f * FEE
    return max(w, 0.0)


ctrl = universe(20, 2e7, True)
quiet = [h for h in range(120, NH - HOURS) if not (np.where(ctrl[h - 21:h - 1], np.abs(np.nan_to_num(S[h - 21:h - 1])), 0) >= 2).any() and abs(np.nan_to_num(r24[h - 1, 0])) < .02]
allh = list(range(120, NH - HOURS, 3))
fold = lambda hs: np.minimum(np.array(hs) * 5 // NH, 4)
print(f"시작: 지금과 같은 상황 {len(quiet)}번(독립 약 {len(quiet) // HOURS}), 전체 {len(allh)}번", flush=True)
for nm, ok, mc in (("(가) 바이낸스 목록만, OKX 가격, 이동 없음", ctrl, False), ("(나) OKX 상위 20", universe(20, 2e7, False), True),
                   ("(다) OKX 상위 40", universe(40, 2e7, False), True), ("(라) OKX 상위 40, 하루 5천만 달러 이상", universe(40, 5e7, False), True),
                   ("(마) OKX 상위 60", universe(60, 2e7, False), True)):
    for lab, hs in (("지금 상황", quiet), ("전체", allh)):
        x = np.array([contest(h, ok, move_cost=mc) for h in hs]); f = fold(hs)
        per = [((x[f == z] >= GOAL).mean() * 100 if (f == z).any() else float("nan")) for z in range(5)]
        print(f"{nm:34s} {lab:6s} 1,000만 {(x >= GOAL).mean() * 100:4.1f}% | 탈락 {(x < .05).mean() * 100:4.1f}% | 20%넘게손실 {(x < W0 * .8).mean() * 100:4.1f}% "
              f"| 중간 {np.median(x) / W0:.2f} | 구간별 1,000만 {' '.join(f'{p:.0f}' for p in per)}", flush=True)
