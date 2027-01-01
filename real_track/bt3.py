"""[3] 변동성 돌파(국내에 널리 알려진 방법)와, 추세 신호를 보는 시각·늦은 체결에 얼마나 흔들리는가.  python3 bt3.py data"""
import sys, numpy as np
from lib import *
d = sys.argv[1]; U = load(d, "up"); END = di(2027); P = {"앞": (di(2018), di(2022)), "뒤": (di(2022), END)}
print("== 변동성 돌파: 오늘 시가 + k x 어제 고저폭을 넘으면 그 값에 사서 다음 날 9시에 판다. 비용은 한쪽마다. 칸은 해마다%/최대낙폭%")
for c in ("BTC", "ETH", "XRP"):
    X = U[c]; O, H, L, C = (X[:, i] for i in range(4)); rg_, m5 = lag(H - L), lag(sig_ma(C, 5)); up = lag(ens(C)) >= .5; no = np.r_[O[1:], C[-1]]
    for p, (a, b) in P.items():
        for fn, flt in (("거름 없음", np.ones(len(C), bool)), ("5일선 위", m5 == 1), ("추세 위", up)):
            s = []
            for co in (0., .0005, .0010, .0020):
                for k in (.3, .5, .7):
                    t = O + k * rg_; hit = (H >= t) & flt & np.isfinite(t) & np.isfinite(no); r = np.where(hit, no / np.maximum(t, O) * (1 - co) / (1 + co) - 1, 0)[a:b]; q = stats(np.cumprod(1 + r), a); s.append(f"{q['cagr'] * 100:+.0f}/{q['mdd'] * 100:.0f}({hit[a:b].mean() * 365:.0f})" if k == .5 else f"{q['cagr'] * 100:+.0f}/{q['mdd'] * 100:.0f}")
            print(f"  {c} {p} {fn:6s} " + " | ".join(f"비용 {co:.2%} k.3/.5/.7: " + " ".join(s[i * 3:i * 3 + 3]) for i, co in enumerate((0, .0005, .001, .002))))
UH = load(d, "uph")
def run(c, off, late, a, b, co=.001, tg=None):                # off시에 하루가 시작하는 봉을 다시 만들고, 신호 뒤 late시간 뒤에 체결
    X = UH[c]; n = len(X) // 24 - 2; cl = fill(X[:, 3]); op = np.where(np.isfinite(X[:, 0]), X[:, 0], np.r_[np.nan, cl[:-1]]); ix = np.arange(n) * 24 + off; Cd = cl[ix + 23]; Ox = op[ix + late]; e = (ens(Cd) + ens(Cd, sig_mom) + ens(Cd, don)) / 3
    if tg: e = e * np.nan_to_num(np.minimum(1, tg / vol(Cd)))
    Cx = np.r_[Ox[1:], Cd[-1]]; b = min(b, n); E, t, m, cs = sim1(Ox, Cx, np.nan_to_num(lag(e)), co, .05, a, b); return stats(E, a)
print("\n== 추세 셋 평균: 하루를 몇 시에 끊느냐(한국 시각), 그리고 늦게 체결하면. 해마다%/최대낙폭%")
for c in ("BTC", "ETH"):
    for p, (a, b) in {"앞": (di(2018, 4), di(2022)), "뒤": (di(2022), END)}.items():
        r = [run(c, o, 0, a, b) for o in range(24)]; g = np.array([x["cagr"] for x in r]) * 100; m = np.array([x["mdd"] for x in r]) * 100
        print(f"  {c} {p} 24개 시각: 해마다 최저 {g.min():+.1f} 중간 {np.median(g):+.1f} 최고 {g.max():+.1f}, 낙폭 {m.min():.0f}~{m.max():.0f} | 9시 {g[0]:+.1f}, 21시 {g[12]:+.1f} | 늦은 체결 " + " ".join(f"{h}시간:{(s := run(c, 0, h, a, b))['cagr'] * 100:+.1f}/{s['mdd'] * 100:.0f}" for h in (0, 1, 3, 6, 12, 23)))
