"""네 국내 거래소의 실제 호가로 격차 거래를 본선 규칙대로 해 본다. python3 four_sim.py DATA
규칙: 보이는 잔량 10%와 갱신 전 재사용 금지, 호가 5초(발행 기준), 옮기는 동안 15분 잠금, 공개된 출금 수수료, 음수 잔고 없음, 새 수수료와 추가 0.05%.
[가] 사서 옮긴 뒤 파는 방식: 15분 뒤의 실제 호가로 판다.   [나] 양쪽에 재고와 원화를 두고 동시에 사고판 뒤 옮겨 채우는 방식."""
import sys
from bisect import bisect_left
sys.argv = [sys.argv[0], sys.argv[1]]
from four_an import *
E = sorted(lines("ev"), key=lambda e: e["t"]); HOT = defaultdict(list)
for h in lines("hot"):
    for m, q in h["q"].items():
        for v, y in q.items(): HOT[m, v].append((h["t"], y[2], y[3]))
for e in E:                                                          # 격차가 있던 순간의 호가창도 파는 데 쓴다
    HOT[e["m"], e["d"][1]].append((e["t"], [], e["b"]))
for k in HOT: HOT[k].sort(key=lambda y: y[0])
HT = {k: [y[0] for y in v] for k, v in HOT.items()}; TOP.sort(key=lambda x: x["t"]); TT = [x["t"] for x in TOP]; TEND = TT[-1]; SEG = [t for a, t in zip(TT, TT[1:]) if t - a > 120_000]      # 기록이 끊긴 곳
def mid(m, v, t):
    i = bisect_left(TT, t)
    while i < len(TT) and TT[i] < t + 180_000:
        q = TOP[i]["q"].get(m, {}).get(v)
        if q: return (q[0] + q[1]) / 2
        i += 1
def out(m, v, t, q):
    """t에 도착한 q개를 10초마다 새로 온 매수호가 잔량의 10%씩 판다. 10분 안에 다 못 팔면 남은 것은 마지막 최우선 호가의 5% 아래로 친다."""
    k = (m, v); i = bisect_left(HT.get(k, []), t); got = 0.; seen = {}; last = None; q0 = q
    while i < len(HT.get(k, [])) and HT[k][i] < t + 600_000 and q > q0 * 1e-6:
        for p, z in HOT[k][i][2]:
            u = seen.get(p, (None, 0)); used = u[1] if u[0] == z else 0.; x = min(.1 * z - used, q)
            if x > 0: got += x * p; q -= x; seen[p] = (z, used + x)
            last = last or p
        last = HOT[k][i][2][0][0] if HOT[k][i][2] else last; i += 1
    if last is None or (q > q0 * .05 and i >= len(HT.get(k, []))):      # 호가창 기록이 없으면 30초마다 받은 최우선 매수호가에서 0.3% 아래로 판다
        i = bisect_left(TT, t); w = next((TOP[j]["q"][m][v][0] for j in range(i, min(i + 6, len(TT))) if v in TOP[j]["q"].get(m, {})), None)
        if w is None: return None
        got += q * w * .997; q = 0.; last = w
    return (got + q * last * .95) * (1 - CO[v]), q / q0
def trades(thr, cap=1e6, strict=True):
    """1분마다 (코인, 방향)별로 살 수 있는 만큼(cap까지) 사서 15분 뒤 판다."""
    R = []; used = {}; bucket = {}
    for e in E:
        m, a, z = e["m"], e["d"][0], e["d"][1]; t = e["t"]; r, f = fee(a, m)
        if e["net"] > .3 or not can(m, a, z) or (1 + e["net"]) * (1 - r) - 1 < thr or (strict and t - e["ta"] > 5000) or t > TEND - 960_000: continue
        u = used.setdefault((m, a), {}); b = bucket.setdefault((m, a, z, t // 60000), [0., 0., t, e["net"]])
        for p, sz in e["a"]:
            if e["b"][0][0] * (1 - CO[z]) * (1 - r) / (p * (1 + CO[a])) - 1 < thr: break
            y = u.get(p, (None, 0)); us = y[1] if y[0] == sz else 0.; x = min(.1 * sz - us, (cap - b[0]) / (p * (1 + CO[a])))
            if x > 0: b[0] += x * p * (1 + CO[a]); b[1] += x; u[p] = (sz, us + x)
    for (m, a, z, _), (cost, q, t, n) in bucket.items():
        r, f = fee(a, m); q2 = q * (1 - r) - f
        if cost < 5000 or q2 <= 0: continue
        o = out(m, z, t + 915_000, q2); 
        if not o: continue
        c0, c1 = mid(m, a, t), mid(m, a, t + 915_000); hedge = (c1 / c0 - 1) if c0 and c1 else 0.; R.append((m, a, z, t, cost, o[0] - cost, o[0] - cost - cost * hedge, o[1]))
    return R
if __name__ == "__main__":
    print("\n[가] 사서 옮긴 뒤 15분 뒤 실제 호가로 팔기. 1분에 코인 하나당 100만원까지, 원화가 되돌아오는 비용은 아직 빼지 않음")
    for thr in (.002, .005, .01):
        R = trades(thr); 
        for lab, S in (("전체", R), ("ICNT 빼고", [x for x in R if x[0] != "ICNT"])):
            if S: c = sum(x[4] for x in S); print(f"  문턱 {thr:.1%} {lab}: {len(S)}번, 쓴 돈 {c / H / 1e4:,.0f}만원/시간, 이익 {sum(x[5] for x in S) / H:,.0f}원/시간 ({sum(x[5] for x in S) / c:+.2%}), 코인 가격 변동을 빼면 {sum(x[6] for x in S) / H:,.0f}원 ({sum(x[6] for x in S) / c:+.2%}), 이익 난 것 {np.mean([x[5] > 0 for x in S]):.0%}")
        if thr == .005:
            G = defaultdict(list); [G[x[0], x[1], x[2]].append(x) for x in R]
            for k, S in sorted(G.items(), key=lambda y: -abs(sum(x[6] for x in y[1])))[:25]: c = sum(x[4] for x in S); print(f"     {k[0]:8} {NM[k[1]]}→{NM[k[2]]} {len(S)}번 쓴 돈 {c / 1e4:,.0f}만원 이익 {sum(x[5] for x in S):+,.0f}원 ({sum(x[5] for x in S) / c:+.2%}) 변동 빼면 {sum(x[6] for x in S):+,.0f}원")
