"""[4] 낮은 배율 선물: 롱숏 추세(펀딩 포함)와, 현물 롱 + 선물 숏으로 펀딩 받기.  python3 bt4.py data"""
import sys, numpy as np
from lib import *
d = sys.argv[1]; F = load(d, "fu"); BN = load(d, "bn"); B = load(d, "bs"); END = di(2027); ND = len(B["USDKRW"]); fx = fill(B["USDKRW"]); import lib; T0 = lib.T0; U = load(d, "up")
fund = {}
for s in [k[:-2] for k in F if k.endswith("|f")]:
    f = F[s + "|f"]; x = np.zeros(ND); i = ((f[:, 0] - T0 - 60) // 86400).astype(int); ok = (i >= 0) & (i < ND); np.add.at(x, i[ok], f[ok, 1]); fund[s] = x
print("== 펀딩비 해마다 합(%, 플러스면 롱이 냄)"); [print(f"  {s:9s} " + " ".join(f"{y}:{fund[s][di(y):di(y + 1)].sum() * 100:+.1f}" for y in range(2020, 2027))) for s in fund]
def fut(s, W, a, b, co=.0007, band=.05):                       # 하루 한 번 9시. W는 -2~+2배. 하루 안에서 고가/저가로 청산 근처(증거금 90% 손실)도 본다
    X = F[s]; O, H, L, C = (X[:, i] for i in range(4)); eq = 1.; q = 0.; E = np.ones(b - a); nt = 0; cs = fd = 0.; bad = 0
    for i in range(a, b):
        if np.isfinite(O[i]):
            if i > a and np.isfinite(C[i - 1]): eq += q * (O[i] - C[i - 1])
            w = W[i] if np.isfinite(W[i]) else 0.; cur = q * O[i] / eq
            if abs(w - cur) > band or (w == 0 and q != 0): dq = (w - cur) * eq / O[i]; fe = abs(dq) * O[i] * co; eq -= fe; cs += fe / eq; q += dq; nt += 1
            if eq + q * ((L[i] if q > 0 else H[i]) - O[i]) < .1 * eq: bad += 1
            p = q * O[i] * fund[s][i]; fd += p / eq; eq += q * (C[i] - O[i]) - p
        E[i - a] = max(eq, 1e-6)
    return E, nt, cs, fd, bad
PP = {"앞 2020.7~2021": (di(2020, 7), di(2022)), "뒤 2022~2026": (di(2022), END)}
for s in ("BTCUSDT", "ETHUSDT"):
    C = F[s][:, 3]; sp = fill(BN[s][:, 3]); c = np.where(np.isfinite(C), C, sp); e = lag((ens(c) + ens(c, sig_mom) + ens(c, don)) / 3); sg = lag(vol(c)); vt = lambda t, m: np.minimum(m, t / sg)
    for p, (a, b) in PP.items():
        print(f"\n== {s} {p}")
        for nm, W in {"그냥 롱 1배": np.ones(ND), "추세 롱만 1배": e, "추세 롱숏 1배": 2 * e - 1, "추세 숏만 1배": np.minimum(0, 2 * e - 1), "추세 롱만 x 크기 40%(2배까지)": e * vt(.4, 2), "추세 롱숏 x 크기 40%(2배까지)": (2 * e - 1) * vt(.4, 2), "추세 롱숏 x 크기 20%": (2 * e - 1) * vt(.2, 2)}.items():
            E, nt, cs, fd, bad = fut(s, W, a, b); line(nm, E, a, 0, nt, cs); y = (b - a) / 365.25; print(f"      낸 펀딩 {fd / y * 100:+.1f}%/년, 하루 안에 증거금 90% 넘게 준 날 {bad}")
print("\n== 펀딩 받기: 현물 1 사고 선물 1배 숏. 돈은 현물 2/3 + 증거금 1/3로 나눠 셈(달러 기준). 들어가고 나올 때 현물 0.10% + 선물 0.07%")
for s in ("BTCUSDT", "ETHUSDT"):
    S, X = BN[s], F[s]; cs_, cf = fill(S[:, 3]), fill(X[:, 3]); r = np.zeros(ND); r[1:] = (cs_[1:] / cs_[:-1] - 1) - (cf[1:] / cf[:-1] - 1); r += fund[s]; r = np.nan_to_num(r); f7 = lag(roll(fund[s], 7)) * 365
    for nm, th in (("늘 들고 있기", -9), ("지난 7일 펀딩이 연 3% 넘을 때", .03), ("연 8% 넘을 때", .08)):
        on = np.zeros(ND, bool)
        for i in range(1, ND): on[i] = f7[i] > (th if not on[i - 1] else min(th, 0.)) if np.isfinite(f7[i]) else False
        ch = np.r_[0, np.abs(np.diff(on.astype(int)))]; z = (r * on - ch * .0017) * 2 / 3
        for p, (a, b) in PP.items(): line(f"{s[:3]} {p[:1]} {nm}", np.cumprod(1 + z[a:b]), a, 0, ch[a:b].sum(), (ch[a:b] * .0017 * 2 / 3).sum(), on[a:b].mean())
g = U["USDT"][:, 3] / fx - 1; print("\n업비트 USDT 프리미엄(%): " + " ".join(f"{y}: 중간 {np.nanmedian(x) * 100:+.1f} (5% {np.nanquantile(x, .05) * 100:+.1f}, 95% {np.nanquantile(x, .95) * 100:+.1f})" for y in range(2024, 2027) if np.isfinite(x := g[di(y):di(y + 1)]).any())); print("원/달러 연말: " + " ".join(f"{y}:{fx[di(y + 1) - 1]:.0f}" for y in range(2019, 2027)))
