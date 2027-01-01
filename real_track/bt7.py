"""[7] 두 후보의 크기 정하기: 견딜 낙폭(바꿀 수 있는 숫자) → 넣을 비율. 한 번에 잃는 크기, 김치 프리미엄 몫.  python3 bt7.py data"""
import sys, numpy as np
from lib import *
import bt1, bt6
from bt5 import paths, idx
O, C, LC, L = bt1.O, bt1.C, bt1.LC, bt1.L; END = di(2027); a0 = di(2017, 10); UO = bt6.UO
W = {k: np.nan_to_num(lag(f(LC))) for k, f in bt6.A.items() if k[0] in "가나"}; W["비트코인 그냥 보유"] = np.ones(len(C)); LIM = (.05, .10, .15, .20, .25, .30, .40, .50); T = {}
print("\n\n######## 크기 정하기: 5년 안에 낙폭이 한도를 넘을 확률이 10% 이하가 되는 가장 큰 비율. 미래 수익은 지난 성적의 절반으로 가정(괄호는 그대로/0으로 가정)")
for nm, w in W.items():
    E, *_ = sim1(O, C, w, .001, .05, a0, END); r = np.diff(np.r_[1., E]) / np.r_[1., E][:-1]; res = []
    for k in (.5, 1., 0.): q = r - (1 - k) * r.mean(); g = np.arange(.02, 1.001, .02); q9 = np.array([np.quantile(paths(q, idx, s)[1], .9) for s in g]); res.append([max([0.] + [s for s, v in zip(g, q9) if v <= X]) for X in LIM])
    T[nm] = res[0]; print(f"  {nm}: " + " ".join(f"{X:.0%}→{a:.0%}({b:.0%}/{c:.0%})" for X, a, b, c in zip(LIM, *res)))
print("\n######## 그 비율로 실제 지난 기간을 살았다면 (남은 돈은 원화, 이자 2%)")
for X in (.10, .20, .30):
    for nm, w in W.items():
        s = T[nm][LIM.index(X)]; out = []
        for p, a, b in (("앞 2018~21", di(2018), di(2022)), ("뒤 2022~26", di(2022), END), ("최근 2025.4~", di(2025, 4), END)): E, *_ = sim1(O, C, w * s, .001, .05 * max(s, .2), a, b, .02); q = stats(E, a); out.append(f"{p} 해마다 {q['cagr'] * 100:+.1f}% 낙폭 {q['mdd'] * 100:.1f}% 물속 {q['uw'] / 30.4:.0f}달 가장 나쁜 해 {min(q['yr'].values()) * 100:+.1f}%")
        print(f"  한도 {X:.0%} {nm} {s:.0%} 넣기: " + " | ".join(out))
print("\n######## 한 번에 잃는 크기: 사고판 한 묶음(신호 하나)의 결과, 넣은 돈 전체에 대한 %")
def legs(sg, size):
    o_ = []; on = None
    for i in range(a0, END):
        s = sg[i]
        if s > 0 and on is None: on = i
        if (s == 0 or i == END - 1) and on is not None: o_.append((on, (O[i] / O[on] * .999 / 1.001 - 1) * (size if np.isscalar(size) else size[on]))); on = None
    return o_
for nm, ss, z in (("가", [lag(sig_ma(LC, n)) for n in ENS], 1 / 4), ("나", [lag(don(LC, n)) for n in bt6.P9], np.nan_to_num(lag(np.minimum(1, .25 / vol(LC, 90)))) / 9)):
    for p, a, b in (("앞", a0, di(2022)), ("뒤", di(2022), END)):
        x = np.array([v for s in ss for t, v in legs(s, z) if a <= t < b]); print(f"  {nm} {p}: {len(x)}묶음, 이김 {np.mean(x > 0):.0%}, 평균 이익 {x[x > 0].mean() * 100:+.2f}%, 평균 손실 {x[x < 0].mean() * 100:+.2f}%, 나쁜 5% {np.quantile(x, .05) * 100:+.2f}%, 최악 {x.min() * 100:+.2f}%, 연속으로 진 최대 {max(len(t) for t in ''.join('L' if v < 0 else 'W' for s in ss for q, v in legs(s, z) if a <= q < b).split('W'))}")
print("\n######## 김치 프리미엄 몫: 살 때와 팔 때의 업비트/바이낸스 가격비(앞뒤 30일 평균과의 차이, %)")
ra = np.log(O / UO); m = np.array([np.nanmean(ra[max(0, i - 30):i + 31]) if i > a0 else np.nan for i in range(len(ra))]); dv = (ra - m) * 100
for nm, w in W.items():
    if nm[0] not in "가나": continue
    d = np.r_[0, np.diff(w)]
    for p, a, b in (("앞", di(2018, 4), di(2022)), ("뒤", di(2022), END)):
        u, v = np.clip(d[a:b], 0, None), np.clip(-d[a:b], 0, None); x = dv[a:b]; print(f"  {nm} {p}: 살 때 {np.nansum(u * x) / u.sum():+.2f}, 팔 때 {np.nansum(v * x) / v.sum():+.2f}, 해마다 사고파는 양 {u.sum() / (b - a) * 365:.1f}배 -> 해마다 약 {(np.nansum(v * x) - np.nansum(u * x)) / (b - a) * 365:+.1f}%p")
