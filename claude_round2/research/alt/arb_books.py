"""모은 실제 호가로 업비트와 빗썸 사이 차익을 계산한다. python3 arb_books.py 기록폴더
규칙: 단계마다 보이는 잔량의 10%, 잔량 표시가 그대로인 단계는 다시 쓰지 않음, 수신시각 차이 2초, 각 호가 5초(발행시각 기준도), 확정 수수료와 편도 0.05%."""
import glob, gzip, json, sys
from collections import defaultdict
import numpy as np
D = sys.argv[1]; COST = dict(u=.001, b=.003); START = 5e6
def lines(p):
    for f in sorted(glob.glob(f"{D}/{p}_*.jsonl.gz")):
        try:
            for l in gzip.open(f, "rt"): yield json.loads(l)
        except (EOFError, ValueError): pass
ev = [e for e in lines("events")]; mi = [m for m in lines("minute")]; wal = [m for m in mi if "bithumb_wallet" in m]; mi = [m for m in mi if "q" in m]; hours = len(mi) / 60
closed = {k for w in wal if isinstance(w["bithumb_wallet"], dict) for k, v in w["bithumb_wallet"].items() if v != [1, 1]}
print(f"기록 {hours:.1f}시간, 코인 {len(mi[0]['q'])}개, 적은 순간 {len(ev)}, 빗썸 입출금이 막힌 코인 {len(closed & set(mi[0]['q']))}개")
def fill(e, used, cap=1e18, coins=1e18):
    """이 순간에 규칙 안에서 채울 수 있는 (산 원화, 판 원화, 코인 수). used: (거래소, 가격) -> (보인 잔량, 쓴 양)"""
    cb, cs = (COST["u"], COST["b"]) if e["d"] == "ub" else (COST["b"], COST["u"]); vb, vs = ("u", "b") if e["d"] == "ub" else ("b", "u"); free = []
    for v, lv, side in ((vb, e["a"], "a"), (vs, e["b"], "b")):
        r = []
        for p, z in lv: k = (e["m"], v, side, p); s, x = used.get(k, (None, 0.)); r.append([p, .1 * z - (x if s == z else 0.), z, k])
        free.append(r)
    A, B = free; i = j = 0; spent = got = q = 0.
    while i < len(A) and j < len(B) and A[i][0] * (1 + cb) < B[j][0] * (1 - cs):
        n = min(A[i][1], B[j][1], (cap - spent) / (A[i][0] * (1 + cb)), coins - q)
        if n > 0:
            spent += n * A[i][0] * (1 + cb); got += n * B[j][0] * (1 - cs); q += n
            for L in (A[i], B[j]): s, x = used.get(L[3], (None, 0.)); used[L[3]] = (L[2], (x if s == L[2] else 0.) + n); L[1] -= n
        if spent >= cap - 1 or q >= coins * (1 - 1e-12): break
        if A[i][1] <= 1e-12: i += 1
        elif B[j][1] <= 1e-12: j += 1
        elif n <= 0: break
    return spent, got, q
for lab, ok in (("발행시각까지 5초 안", lambda e: e["ok"]), ("수신시각만 봄 (얇은 코인의 오래된 호가 포함)", lambda e: True)):
    pos = [e for e in ev if e["net"] > 0 and ok(e)]; last, eps = {}, defaultdict(list); used = {}; tot = defaultdict(lambda: [0., 0., 0]); big = 0
    for e in pos:
        k = (e["m"], e["d"])
        if k not in last or e["t"] - last[k] > 30_000: eps[k].append([e["t"], e["t"], e["net"]])
        else: eps[k][-1][1] = e["t"]; eps[k][-1][2] = max(eps[k][-1][2], e["net"])
        last[k] = e["t"]; s, g, q = fill(e, used)
        if s: tot[k][0] += g - s; tot[k][1] += s; tot[k][2] += 1
    n = sum(map(len, eps.values())); P = sum(x[0] for x in tot.values()); S = sum(x[1] for x in tot.values()); du = [(b - a) / 1000 for x in eps.values() for a, b, _ in x]; mx = [c for x in eps.values() for *_, c in x]
    print(f"\n[{lab}] 0보다 나은 순간 {len(pos)}, 기회 {n}번 (하루 {n / hours * 24:.0f}번), 코인 {len({k[0] for k in eps})}개")
    if not n: continue
    print(f"  지속 시간 중간 {np.median(du):.0f}초 90% {np.quantile(du, .9):.0f}초 | 가장 좋았던 순간의 폭 중간 {np.median(mx) * 100:.2f}% 90% {np.quantile(mx, .9) * 100:.2f}%")
    print(f"  재고와 원화가 두 거래소에 끝없이 있다고 볼 때의 상한: 이익 {P:,.0f}원, 산 금액 {S:,.0f}원 -> 하루 {P / hours * 24:,.0f}원, 일주일 {P / hours * 168 / START * 100:.2f}% (500만원 기준)")
    for k, x in sorted(tot.items(), key=lambda z: -z[1][0])[:12]: print(f"    {k[0]:8s} {'업비트→빗썸' if k[1] == 'ub' else '빗썸→업비트'} 이익 {x[0]:9,.0f}원 산 금액 {x[1]:12,.0f} 체결 {x[2]:4d} 기회 {len(eps[k])}번 {'(빗썸 입출금 막힘)' if k[0] in closed else ''}")
