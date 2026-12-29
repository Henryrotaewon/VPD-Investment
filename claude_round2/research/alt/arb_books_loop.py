"""실제 호가로 이어 본 전송 차익: 싼 쪽에서 규칙대로 사서(잔량 10%, 나눠서) 옮기고 도착한 뒤 최우선 호가에서 밀림을 빼고 판다. python3 arb_books_loop.py 기록폴더
업비트 쪽 입출금이 열려 있었는지는 확인하지 못한다. 빗썸은 공개 현황으로 막힌 코인을 뺀다."""
import glob, gzip, json, sys
from collections import Counter, defaultdict
import numpy as np
D = sys.argv[1]; FEE = json.load(open(sys.argv[2])); CO = dict(u=.001, b=.003)
def lines(p):
    for f in sorted(glob.glob(f"{D}/{p}_*.jsonl.gz")):
        try:
            for l in gzip.open(f, "rt"): yield json.loads(l)
        except (EOFError, ValueError): pass
ev = sorted((e for e in lines("events") if e["net"] > 0 and e["ok"]), key=lambda e: e["t"]); mi = list(lines("minute")); closed = {k for w in mi if isinstance(w.get("bithumb_wallet"), dict) for k, v in w["bithumb_wallet"].items() if v != [1, 1]}; mi = [m for m in mi if "q" in m]
MT = np.array([m["t"] for m in mi]); E = np.array([e["t"] for e in ev]); H = (MT[-1] - MT[0]) / 3.6e6
print(f"기록 {H:.1f}시간, 비용을 뺀 뒤에도 남는 순간 {len(ev)}")
gap = defaultdict(list)
for m in mi:
    for c, q in m["q"].items(): gap[c].append((q[2] + q[3]) / (q[0] + q[1]) - 1)
big = {c: (np.mean(x), np.std(x), np.mean(np.sign(x) == np.sign(np.mean(x)))) for c, x in gap.items() if abs(np.mean(x)) > .005 and c not in closed}
print(f"평균 격차가 0.5% 넘는 코인 {len(big)}개 (빗썸 입출금 열린 것만), 빗썸이 싼 것 {sum(v[0] < 0 for v in big.values())}개. 격차가 줄곧 같은 방향인 코인 {sum(v[2] > .98 for v in big.values())}개")
def bid(c, v, t):
    i = np.searchsorted(MT, t)
    while i < len(mi):
        q = mi[i]["q"].get(c)
        if q: return (q[0] if v == "u" else q[2]), MT[i]
        i += 1
    return None, None
def rt(c, L): return FEE.get(c, [.01, 0])[0] if L == "b" else 0.      # 빗썸에서 나갈 때 비율 수수료
def net(e, L): return (1 + e["net"]) * (1 - rt(e["m"], L)) - 1
def run(s, end, Tm, h, L, only=None, maxgap=.03, thr=.003, fee=3000.):
    W, t, n, win, use, idle = 5e6, s, 0, 0, Counter(), 0
    while t < end:
        i = np.searchsorted(E, t); d = "ub" if L == "u" else "bu"; best = None; last = -1
        while i < len(ev) and E[i] < end:                             # 12초 안에 보이는 것 가운데 가장 나은 코인을 고른다
            e = ev[i]
            if best and E[i] > last: break
            if e["d"] == d and e["m"] not in closed and thr < net(e, L) < maxgap and (only is None or e["m"] in only):
                if best is None: last = E[i] + 12_000
                if best is None or net(e, L) > net(best, L): best = e
            i += 1
        if best is None: break
        c, cash, q, t0 = best["m"], W, 0., best["t"]; j = np.searchsorted(E, t0); seen = {}; tt = t0
        while j < len(ev) and E[j] < t0 + 60_000 and cash > 5000:       # 1분 동안 갱신되는 호가에서 10%씩
            e = ev[j]; j += 1
            if e["m"] != c or e["d"] != d or net(e, L) < thr: continue
            for p, z in e["a"]:
                if e["b"][0][0] * (1 - CO["b" if L == "u" else "u"]) / (p * (1 + CO[L])) * (1 - rt(c, L)) - 1 < thr: break
                x = 0. if seen.get(p, (None, 0))[0] != z else seen[p][1]; k = min(.1 * z - x, cash / (p * (1 + CO[L])))
                if k > 0: cash -= k * p * (1 + CO[L]); q += k; seen[p] = (z, x + k)
            tt = e["t"]
        if q <= 0: t = t0 + 60_000; continue
        dst = "b" if L == "u" else "u"; p, ta = bid(c, dst, tt + Tm * 60_000)
        if p is None: p, ta = bid(c, dst, MT[-2])[0] or 0, MT[-1]
        got = q * (1 - rt(c, L)) * p * (1 - h) * (1 - CO[dst]) - (fee if L == "u" else FEE.get(c, [0, 0])[1] * p); W2 = got + cash; win += got > W - cash; n += 1; use[c] += 1; W = W2; t = ta + 30_000; L = dst      # 다 못 쓴 돈은 편하게 같이 옮겨진 것으로 본다(유리한 쪽)
    return W / 5e6 - 1, n, win, use
span = MT[-1] - MT[0]; days = span / 8.64e7
for lab, only in (("모든 코인 (격차 3% 미만)", None),):
    for Tm in (5, 10, 30, 60):
        for h in (.0015, .003):
            R = [run(MT[0] + k * 6e5, MT[-1] - Tm * 6e4, Tm, h, L) for L in "ub" for k in range(3)]; w = [r[0] for r in R]; u = sum((r[3] for r in R), Counter())
            print(f"{lab} 전송 {Tm}분 밀림 {h:.2%}: {H:.1f}시간 동안 {np.min(w) * 100:+.1f}~{np.max(w) * 100:+.1f}% (평균 {np.mean(w) * 100:+.1f}%), 옮김 {np.mean([r[1] for r in R]):.1f}번, 이익 {sum(r[2] for r in R) / max(1, sum(r[1] for r in R)):.0%}, 한 번에 {np.mean([(1 + r[0]) ** (1 / max(r[1], 1)) - 1 for r in R]) * 100:+.2f}% | {u.most_common(6)}")
