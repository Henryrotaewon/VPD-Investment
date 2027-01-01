"""flash.py 결과를 합친다. 수수료 왕복 0.2%를 뺀 순이익(bp). python3 flash_an.py DIR"""
import glob, json, sys
import numpy as np
R = [x for f in glob.glob(sys.argv[1] + "/**/flash_*.json", recursive=True) for x in json.load(open(f))]; E0 = 1798675200 - 365 * 86400; CUT = E0 + int(365 * .6) * 86400
OLD = set("BTC ETH SOL XRP DOGE NEAR HYPE WLD ZEC PEPE TRUMP UNI STRK SUI ADA".split())
def st(v):
    if len(v) < 5: return f"{len(v):4d}번      -      "
    d = {}; 
    for t, x in v: d.setdefault(t // 86400, []).append(x)
    a = np.array([x for _, x in v]); m = a.mean(); e = np.sqrt(sum((sum(x) - m * len(x)) ** 2 for x in d.values())) / len(a); return f"{len(a):4d}번 {m * 1e4:+7.1f}±{e * 1e4:5.1f} 중간 {np.median(a) * 1e4:+6.0f} 최악 {a.min() * 100:+5.1f}% 이김 {(a > 0).mean():3.0%}"
for W, k in ((5, .02), (15, .02), (5, .03)):
    X = [x for x in R if x["e"][1] == W and x["e"][2] == k]; ok = [x for x in X if x.get("g")]
    sp = [x["spread"] for x in ok if x.get("spread")]; print(f"\n### {W}초에 {k * 100:g}% 튄 뒤 되돌림: 사건 {len(X)}, 호가 있음 {len(ok)}, 2초 뒤 호가 차이 중간값 {np.median(sp) * 1e4 if sp else 0:.1f}bp")
    for l in (1, 2, 4):
        for n in (3700, 11000, 37000):
            for T in (60, 180, 600, 1800):
                if l != 2 and (n != 3700 or T != 600): continue
                v = [(x["e"][3], x["g"][f"{l}|{n:g}|{T}"] - .002, x["e"][0]) for x in ok if x["g"].get(f"{l}|{n:g}|{T}") is not None]; q = lambda f: st([(t, r) for t, r, c in v if f(t, c)])
                print(f"  지연 {l}초 {n:6d}달러 {T:4d}초 | 앞 {q(lambda t, c: t < CUT)} | 뒤 {q(lambda t, c: t >= CUT)} | 첫 15개 {q(lambda t, c: c in OLD)} | 새 코인 {q(lambda t, c: c not in OLD)}")
