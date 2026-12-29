"""코인을 옮기지 않고 양쪽에 미리 둔 재고로만 하는 차익: 1분마다 받은 실제 최우선 호가로 본다. python3 inv_books.py 기록폴더
한쪽에서 팔고 다른 쪽에서 산 뒤, 나중에 반대로 되돌려야 이익이 확정된다. 한 바퀴 비용은 0.8%(업비트 0.1%와 빗썸 0.3%를 두 번)."""
import glob, gzip, json, sys
import numpy as np
D = sys.argv[1]; G = {}; T = []
for f in sorted(glob.glob(f"{D}/minute_*.jsonl.gz")):
    try:
        for l in gzip.open(f, "rt"):
            m = json.loads(l)
            if "q" not in m: continue
            T.append(m["t"])
            for c, (bu, au, bb, ab, *_) in m["q"].items(): G.setdefault(c, []).append((bu / ab * .999 / 1.003, bb / au * .997 / 1.001, m["t"]))
    except (EOFError, ValueError): pass
H = (T[-1] - T[0]) / 3.6e6; out = []
for c, x in G.items():
    x = np.array(x)
    if len(x) < 10: continue
    a, b = np.log(x[:, 0]), np.log(x[:, 1]); best = max(np.max(np.maximum.accumulate(a)[:-1] + b[1:]), np.max(np.maximum.accumulate(b)[:-1] + a[1:]))      # 뒤를 다 알고 고른 가장 좋은 한 바퀴
    pr = 0.; s = 0; ea = np.median(a[:15]); n = 0                       # 실제로 할 수 있는 규칙: 첫 15분의 보통 격차에서 비용보다 크게 벗어나면 하고, 되돌아오면 푼다
    p0 = 0.
    for k in range(15, len(a)):
        if s == 0 and a[k] - np.median(a[:k]) > .006: s, p0 = 1, a[k]
        elif s == 0 and b[k] - np.median(b[:k]) > .006: s, p0 = -1, b[k]
        elif s and p0 + (b if s > 0 else a)[k] > 0.001: pr += p0 + (b if s > 0 else a)[k]; s = 0; n += 1
    out.append((best, pr, n, s, c))
b = np.array([o[0] for o in out]); pr = np.array([o[1] for o in out]); print(f"기록 {H:.1f}시간, 코인 {len(out)}개")
print(f"뒤를 다 알고 골라도 한 바퀴에 이익이 나는 코인 {(b > 0).sum()}개, 0.3% 넘는 코인 {(b > .003).sum()}개"); print("  큰 순서:", [(o[4], round(o[0] * 100, 2)) for o in sorted(out, reverse=True)[:10]])
print(f"규칙대로 하면: 끝낸 바퀴 {sum(o[2] for o in out)}번, 끝내지 못하고 남은 것 {sum(o[3] != 0 for o in out)}개, 코인 하나에 넣은 금액 기준 이익 합계 {pr.sum() * 100:.2f}% -> 모든 코인에 고르게 나누면 {pr.mean() / 4 * 100:.4f}% (현금과 재고가 네 몫)")
