"""[2] 여러 코인: 거래대금 상위 코인을 추세로, 또는 강한 코인 고르기. 바이낸스는 상장폐지 코인 포함, 업비트는 지금 상장된 코인만(좋게 나옴).  python3 bt2.py data"""
import sys, re, numpy as np
from lib import *
d = sys.argv[1]; OUTK = set("USDC BUSD TUSD USDP PAX DAI FDUSD UST USTC USD1 USDS USDE XUSD BFUSD RLUSD USDSB SUSD AEUR EUR GBP AUD TRY BRL RUB UAH NGN ZAR IDRT BIDR BVND PAXG XAUT WBTC WBETH BETH BNSOL USDT EURI U KRW USDF SYRUPUSDT".split())
def panel(Z, strip):
    ks = sorted(k for k in Z if k[len(k) - 4:] == "USDT" or not strip); nm = [k[:-4] if strip else k for k in ks]; ok = [i for i, c in enumerate(nm) if c not in OUTK and not (strip and re.search(r".(UP|DOWN|BULL|BEAR)$", c) and c not in ("JUP", "SYRUP"))]
    X = np.stack([Z[ks[i]] for i in ok], 1); return [nm[i] for i in ok], X[:, :, 0].copy(), X[:, :, 3].copy(), np.nan_to_num(X[:, :, 4])
cut = []
def holes(O, C):                                              # 중간에 빠진 날만 메우고, 상장폐지 뒤는 빈 채로 둔다
    for k in range(C.shape[1]):
        f = np.where(np.isfinite(C[:, k]))[0]
        if len(f):                                            # 이름은 같고 다른 코인이 된 것(LUNA 등): 하루 사이 3배 넘게 튀면 거기서 사라진 것으로 본다
            cc = fill(C[:, k]); j = [i for i in f[1:] if np.isfinite(O[i, k]) and not 1 / 3 < O[i, k] / cc[i - 1] < 3]
            if j: cut.append(k); C[j[0]:, k] = O[j[0]:, k] = np.nan; f = f[f < j[0]]
        if len(f): s = slice(f[0], f[-1] + 1); c = fill(C[s, k]); o = O[s, k].copy(); m = ~np.isfinite(o); o[m] = lag(c)[m]; C[s, k], O[s, k] = c, o
    return O, C
def go(title, nm, O, C, V, cst, hair, P, btc):
    n, K = C.shape; print("끊은 종목", [nm[k] for k in cut]); cut.clear(); print(f"\n##### {title}: 종목 {K}개, 도중에 사라진 종목 {(~np.isfinite(C[-3])&np.isfinite(C).any(0)).sum()}개, 한쪽 비용 {cst}"); v30 = lag(roll(V, 30)); age = np.isfinite(C).cumsum(0); el = (lag(age.astype(float)) > 170) & np.isfinite(O); v30 = np.where(el, v30, -1)
    e = lag(np.stack([(ens(C[:, k]) + ens(C[:, k], sig_mom) + ens(C[:, k], don)) / 3 for k in range(K)], 1)); e = np.nan_to_num(e); sg = lag(vol(C)); b = nm.index("BTC"); eb = e[:, b]; cm = np.where(np.isin(nm, ["BTC", "ETH"]), cst[0], cst[1]); CM = np.broadcast_to(cm, C.shape).copy()
    def top(N):                                               # 월요일마다 다시 고른다
        M = np.zeros(C.shape, bool); cur = None
        for i in range(n):
            if i % 7 == 0 or cur is None: r = np.argsort(-v30[i])[:N]; cur = r[v30[i][r] > 0]
            M[i, cur] = True
        return M & el
    R = {}; one = np.zeros(C.shape); one[:, b] = 1; R["BTC 그냥 보유"] = one; eth = nm.index("ETH"); x = np.zeros(C.shape); x[:, [b, eth]] = .5; R["BTC+ETH 반반 보유"] = x; R["BTC 추세"] = one * eb[:, None]; R["BTC+ETH 추세"] = x * e
    vt = lambda tg: np.nan_to_num(np.minimum(1, tg / sg)); R["BTC+ETH 추세 x 크기 40%"] = x * e * vt(.4)
    for N in (5, 10, 20):
        M = top(N); R[f"상위 {N} 그냥 보유"] = M / N; R[f"상위 {N} 추세"] = M * e / N; R[f"상위 {N} 추세 x 크기 40%"] = M * e * vt(.4) / N; R[f"상위 {N} 추세 x BTC 추세"] = M * e * (eb[:, None] >= .5) / N
    M = top(20)
    for lb in (14, 30, 90):
        mo = np.full(C.shape, -9.); mo[lb + 1:] = C[lb:-1] / C[:-lb - 1] - 1; mo = np.where(M & np.isfinite(mo), mo, -9); W = np.zeros(C.shape); cur = []
        for i in range(n):
            if i % 7 == 0: r = np.argsort(-mo[i])[:3]; cur = r[mo[i][r] > 0]
            W[i, cur] = 1 / 3
        R[f"상위 20 중 {lb}일 강한 3개, BTC 추세일 때"] = W * el * (eb[:, None] >= .5)
    for p, (a, z) in P.items():
        print(f"\n== {p}: {ds(a)}~{ds(z - 1)}, 고를 수 있는 코인 수 {el[a].sum()}→{el[z - 2].sum()}")
        for t, W in R.items(): use = (W[a:z] > 0).any(0); E, tu, nt, cs, ex = simN(O[:, use], C[:, use], W[:, use].astype(float), CM[:, use], .05 if W[a:z].max() > .3 else .02, a, z, hair); line(t, E, a, tu, nt, cs, ex.mean())
load(d, "bs"); END = di(2027)
nm, O, C, V = panel(load(d, "bn"), True); O, C = holes(O, C); go("바이낸스 현물(상장폐지 포함, 달러)", nm, O, C, V, (.0015, .0025), .2, {"앞 2018.4~2021": (di(2018, 4), di(2022)), "뒤 2022~2026": (di(2022), END)}, None)
nm, O, C, V = panel(load(d, "up"), False); O, C = holes(O, C); go("업비트(지금 상장된 코인만, 원화)", nm, O, C, V, (.0010, .0030), .2, {"앞 2018.4~2021": (di(2018, 4), di(2022)), "뒤 2022~2026": (di(2022), END)}, None)
