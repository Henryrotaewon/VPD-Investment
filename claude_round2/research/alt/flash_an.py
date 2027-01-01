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
import collections, time
c, m = collections.Counter(), collections.Counter()
for x in R:
    e = x["e"]; k = "파일 없음" if "miss" in x else "그 시각 호가 없음" if not x["g"] else "있음"; c[time.strftime("%Y-%m", time.gmtime(e[3])), k] += 1
    if k != "있음": m[e[0], time.strftime("%Y-%m-%d", time.gmtime(e[3])), k] += 1
print("\n호가 자료:", {f"{a} {b}": n for (a, b), n in sorted(c.items())}); print("많이 빠진 날:", m.most_common(20))
for W, k in ((5, .02), (15, .02)):
    X = [x for x in R if x["e"][1] == W and x["e"][2] == k and x.get("g") and x["g"].get("2|3700|600") is not None]; d = collections.defaultdict(list)
    for x in X: d[x["e"][0]].append(x["g"]["2|3700|600"] - .002)
    print(f"\n{W}초 {k:.0%}: 코인별 (횟수, 평균bp)", sorted(((c, len(v), round(np.mean(v) * 1e4)) for c, v in d.items()), key=lambda z: -z[1])[:30])
    q = collections.defaultdict(list)
    for x in X: q[time.strftime("%Y-%m", time.gmtime(x["e"][3]))].append(x["g"]["2|3700|600"] - .002)
    print("달별", {a: (len(v), round(np.mean(v) * 1e4)) for a, v in sorted(q.items())}); L_, S_ = [x["g"]["2|3700|600"] - .002 for x in X if x["e"][4] > 0], [x["g"]["2|3700|600"] - .002 for x in X if x["e"][4] < 0]; print("급락 뒤 롱", len(L_), round(np.mean(L_) * 1e4), "급등 뒤 숏", len(S_), round(np.mean(S_) * 1e4))
    a = np.sort([x["g"]["2|3700|600"] - .002 for x in X]); print("상위 5%를 빼면", round(a[:int(len(a) * .95)].mean() * 1e4), "하위 5%를 빼면", round(a[int(len(a) * .05):].mean() * 1e4))
