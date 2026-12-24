"""과거 선물 자료로 일주일 대결을 되풀이해 보는 시험.

자료: data.binance.vision USDT 무기한 5분봉. 매일 00시, 12시(UTC)에 새 대결을 시작해 7일 안에 2배(또는 --goal 배)가 되는 비율을 센다.
비용은 실제 엔진과 같음: 수수료 0.10%, 미끄러짐 0.05%와 호가 차이 0.03% (한쪽), 이자 8시간 0.03%, 교차 증거금 청산이면 전액 손실.
신호는 닫힌 1시간봉으로만 만들고 다음 5분봉 시가에 체결한다. 앞 기간(고르는 데 사용)과 뒤 기간(확인용)을 나눠 보여 준다.
한계: 2026-11-30 구간표에 있는 종목만 봐서 그 전에 상장폐지된 코인은 빠짐. 겹치는 7일 구간이라 독립된 표본은 훨씬 적음.
"""
import csv, io, json, sys, time, urllib.error, urllib.request, zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import numpy as np

BASE = "https://data.binance.vision/data/"
STABLE = set("USDC FDUSD TUSD USDP DAI BUSD USDE USD1 XUSD BFUSD EUR GBP TRY PAXG XAUT XAU XAG BTCDOM DEFI ALL".split())
FEE, SLIP, INT5 = .0010, .0008, .0003 / 96
D0, SPLIT, D1 = "2026-07-25", "2026-10-25", "2026-12-23"
day = lambda s: datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
MS0, N = int(day(D0).timestamp() * 1000), int((day(D1) - day(D0)).days + 1) * 288


def get(path):
    for k in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(BASE + path, headers={"User-Agent": "paper-arena-research/1.0"}), timeout=30) as r:
                z = zipfile.ZipFile(io.BytesIO(r.read())); return [x.split(",") for x in z.read(z.namelist()[0]).decode().splitlines() if x[:1].isdigit()]
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
            time.sleep(2 ** k)
        except Exception:
            time.sleep(2 ** k)
    return None


def files(sym, iv, mk="futures/um"):
    out, m = [], day(D0).replace(day=1)
    while m < day("2026-12-01"):
        out.append(f"{mk}/monthly/klines/{sym}/{iv}/{sym}-{iv}-{m:%Y-%m}.zip"); m = (m + timedelta(days=32)).replace(day=1)
    d = day("2026-12-01")
    while d <= day(D1):
        out.append(f"{mk}/daily/klines/{sym}/{iv}/{sym}-{iv}-{d:%Y-%m-%d}.zip"); d += timedelta(days=1)
    return out


def load():
    rules = json.loads((Path(__file__).parents[1] / "futures_rules.json").read_text())["symbols"]
    syms = [s for s in rules if s[:-4] not in STABLE]
    pool = ThreadPoolExecutor(48); t = time.time()
    jobs = [(s, f) for s in syms for f in files(s, "1d", "spot")]
    vol = {}
    for (s, _), r in zip(jobs, pool.map(lambda j: get(j[1]), jobs)):
        for x in r or []:                  # 현물 자료의 시각은 2025년부터 마이크로초
            a = int(x[0]); vol.setdefault(a // 1000 if a > 10 ** 14 else a, {})[s] = float(x[7])
    cand = {"BTCUSDT"}; rank = {}
    for d, x in vol.items():
        rank[d] = [s for s in sorted(x, key=x.get, reverse=True)[:20] if x[s] >= 2e7]; cand |= set(rank[d])
    cand = sorted(cand); print("후보", len(cand), "종목,", len(vol), "일", round(time.time() - t), "초", flush=True)
    A = np.full((5, N, len(cand)), np.nan, np.float64)
    jobs = [(i, f) for i, s in enumerate(cand) for f in files(s, "5m")]
    for (i, _), r in zip(jobs, pool.map(lambda j: get(j[1]), jobs)):
        for x in r or []:
            k = (int(x[0]) - MS0) // 300_000
            if 0 <= k < N: A[:, k, i] = float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[7])
    print("5분봉 준비", round(time.time() - t), "초, 빈 값", round(float(np.isnan(A[3]).mean()), 3), flush=True)
    ok = np.zeros((N // 12, len(cand)), bool)     # 전날(UTC) 현물 거래대금 상위 20개이고 2천만 달러 이상, 실제 엔진의 대상과 같은 기준
    for d, x in rank.items():
        h = (d - MS0) // 3_600_000 + 24
        if 0 <= h < len(ok): ok[h:h + 24, [cand.index(s) for s in x]] = True
    print("하루 평균 대상", round(ok[48:].sum(1).mean(), 1), flush=True)
    return cand, A, ok


def features(A, inuni=None):
    C = A[3][11::12]; H = len(C); lr = np.diff(np.log(C), axis=0, prepend=np.nan)
    cs = lambda n: np.array([np.nanstd(lr[max(0, h - n + 1):h + 1], axis=0) if h >= n else np.full(C.shape[1], np.nan) for h in range(H)])
    ret = lambda n: np.log(C) - np.vstack([np.full((n, C.shape[1]), np.nan), np.log(C[:-n])])
    v = cs(48); qv = A[4].reshape(H, 12, -1).sum(1); q24 = np.array([np.nansum(qv[max(0, h - 23):h + 1], 0) for h in range(H)])
    rank = (-np.nan_to_num(q24)).argsort(1).argsort(1); ok = ((rank < 20) & (q24 > 2e7) if inuni is None else inuni) & np.isfinite(v) & (v > .0005)
    return dict(v=v, ok=ok, r1=ret(1), r6=ret(6), r24=ret(24), r72=ret(72), q24=q24, qv=qv)


def picks(F, btc, kind, minz=.8, volmin=0.0):
    """시간마다 (종목, 방향, 하루 변동성). 없으면 -1."""
    v = F["v"]; z24, z72, z6 = F["r24"] / (v * 24 ** .5), F["r72"] / (v * 72 ** .5), F["r6"] / (v * 6 ** .5)
    b = np.sign(F["r24"][:, btc])[:, None]
    same = np.sign(z24) == np.sign(z72)
    if kind == "trend": s = (.5 * z24 + .5 * z72) * same * (np.sign(z24) == b)
    elif kind == "trend_nobtc": s = (.5 * z24 + .5 * z72) * same
    elif kind == "trend_accel": s = (z6 + z24 + z72) / 3 * same * (np.sign(z6) == np.sign(z24)) * (np.sign(z24) == b)
    elif kind == "trend_vol": s = (.5 * z24 + .5 * z72) * same * (np.sign(z24) == b)
    elif kind == "reversal": s = -(.5 * z24 + .5 * z72) * same
    elif kind == "rev6": s = -z6
    elif kind == "short_only": s = np.minimum((.5 * z24 + .5 * z72) * same, 0)
    elif kind == "long_only": s = np.maximum((.5 * z24 + .5 * z72) * same, 0)
    elif kind == "random":
        g = np.random.default_rng(7); s = g.choice([-1., 1.], v.shape) * (1 + g.random(v.shape))
    elif kind == "surge": s = np.sign(F["r6"]) * (np.abs(z6) > 1.5) * same * (np.sign(z6) == np.sign(z24)) * np.abs(z6)
    s = np.where(F["ok"] & np.isfinite(s), s, 0); dv = np.nan_to_num(v * 24 ** .5)
    s = np.where(np.abs(s) >= minz, s, 0)
    if volmin: s = np.where(dv >= volmin, s, 0)
    score = np.abs(s) * (dv if kind == "trend_vol" else 1)
    j = score.argmax(1); r = np.arange(len(s)); d = np.sign(s[r, j]); return np.where(d != 0, j, -1), d, dv[r, j]


def contest(A, P, h0, lev, k, pyr=.75, lo=.02, hi=.12, goal=2.0, days=7, tp=None):
    O, H, L, C, _ = A; J, Dn, DV = P; w, q, e, best, stop, i, ntr = 1.0, 0.0, 0.0, 0.0, 0.0, -1, 0
    for h in range(h0, h0 + days * 24):
        t = h * 12                                   # 시각 h: 봉 h-1까지 닫힘
        if q == 0 and J[h - 1] >= 0:
            i = J[h - 1]; p = O[t, i]
            if np.isfinite(p):
                s = Dn[h - 1]; e = best = p * (1 + s * SLIP); n = w / (1 / lev + FEE); q = s * n / e; w -= n * FEE; ntr += 1
                stop = min(hi, max(lo, DV[h - 1] * k)) if k else None
        elif q and pyr:
            p = O[t, i]; s = np.sign(q); eq = w + q * (p - e); have = abs(q) * p
            if have < pyr * eq * lev:
                f = p * (1 + s * SLIP); n = (eq - have / lev) / (1 / lev + FEE); dq = s * n / f; e = (e * q + f * dq) / (q + dq); q += dq; w -= n * FEE
        if q == 0: continue
        s = 1 if q > 0 else -1
        o, hh, ll, c = O[t:t + 12, i], H[t:t + 12, i], L[t:t + 12, i], C[t:t + 12, i]
        for m in range(12):
            if not np.isfinite(c[m]): continue
            bad, top = (ll[m], hh[m]) if s > 0 else (hh[m], ll[m]); w -= abs(q) * o[m] * INT5
            line = best * (1 - s * stop) if stop else None
            liq = (q * e - w) / (q - .015 * abs(q)); near = line is not None and s * (line - liq) > 0
            if s * (bad - liq) <= 0:
                out = (min if s > 0 else max)(line, o[m], c[m]) if near else liq
                if s * (out - liq) <= 0: return 0.0, ntr      # 손절 전에, 또는 손절 체결가가 이미 청산가 아래
            x = None
            if line and s * (bad - line) <= 0: x = min(line, o[m], c[m]) if s > 0 else max(line, o[m], c[m])
            else:
                best = max(best, top) if s > 0 else min(best, top)
                if stop and s * (c[m] - best * (1 - s * stop)) <= 0: x = c[m]
            if x is None:
                f = c[m] * (1 - s * SLIP); net = w + q * (f - e) - abs(q) * f * FEE
                if net >= goal: return net, ntr
            else:
                f = x * (1 - s * SLIP); w += q * (f - e) - abs(q) * f * FEE; q = 0.0
                if w <= .005: return 0.0, ntr
                break
    if q: f = C[(h0 + days * 24) * 12 - 1, i] * (1 - np.sign(q) * SLIP); w += q * (f - e) - abs(q) * f * FEE
    return max(w, 0.0), ntr


def main():
    cand, A, uni = load(); F = features(A, uni); btc = cand.index("BTCUSDT"); H = N // 12; sp = (day(SPLIT) - day(D0)).days * 24
    cells = {n: list(range(a, b, 12)) for n, a, b in (("앞", 96, sp - 168), ("뒤", sp, H - 168))}
    print("대결 수", {k: len(v) for k, v in cells.items()}); G = float(sys.argv[1]) if len(sys.argv) > 1 else 2.0
    def row(name, P, **kw):
        nonlocal cells
        o = []
        for c in cells.values():
            r = np.array([contest(A, P, h, **kw) for h in c]); x = r[:, 0]; g = kw.get("goal", 2.0)
            o.append("2배 %4.1f%% | 20%%미만 %4.1f%% | 중간 %.2f | 평균 %.2f | 거래 %4.1f" % ((x >= g).mean() * 100, (x < .2).mean() * 100, np.median(x), x.mean(), r[:, 1].mean()))
        print(f"{name:34s} 앞: {o[0]}   뒤: {o[1]}", flush=True)
    kinds = ["trend", "trend_nobtc", "trend_accel", "trend_vol", "surge", "reversal", "rev6", "short_only", "long_only", "random"]
    PP = {k: picks(F, btc, k) for k in kinds}
    old = dict(cells); Z = {z: picks(F, btc, "trend", z) for z in (.8, 1.6, 1.8, 2.0, 2.2, 2.5)}
    print("== 고른 값 주변, 12시간 간격 시작 (원래 표본)")
    for lev in (5, 3):
        for k, hi in ((1.0, .12), (1.25, .15), (1.5, .18), (1.75, .21)):
            for z in ((.8, 1.8, 2.0, 2.2, 2.5) if k > 1 else (.8,)): row(f"{lev}배 손절 {k} 문턱 {z}", Z[z], lev=lev, k=k, hi=hi)
    cells = {n: [h + 5 for h in v] for n, v in old.items()}
    print("== 시작 시각을 5시간 옮긴 표본")
    for lev in (5, 3):
        for k, hi, z in ((1.0, .12, .8), (1.5, .18, 2.0)):
            row(f"{lev}배 손절 {k} 문턱 {z}", Z[z], lev=lev, k=k, hi=hi); row(f"1.70배 목표 {lev}배 손절 {k} 문턱 {z}", Z[z], lev=lev, k=k, hi=hi, goal=1.7, days=6)
    print("== 겹치지 않는 주 단위")
    for lev, k, hi, z in ((5, 1.0, .12, .8), (5, 1.5, .18, 2.0), (3, 1.0, .12, .8), (3, 1.5, .18, 2.0)):
        out = []
        for off in range(0, 168, 24):
            w = [contest(A, Z[z], h, lev=lev, k=k, hi=hi)[0] for h in range(96 + off, H - 168, 168)]; out.append((sum(x >= 2 for x in w), len(w), sum(x < .2 for x in w)))
        print(f"{lev}배 손절 {k} 문턱 {z} 요일별 (2배, 주 수, 20%미만)", out, flush=True)


if __name__ == "__main__":
    main()
