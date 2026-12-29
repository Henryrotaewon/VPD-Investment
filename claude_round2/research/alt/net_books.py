"""실제 호가에서 사고파는 비용에 빗썸 출금 수수료까지 뺀 뒤 남는 차익: 옮기는 시간이 0이라고 봐도 남는 것만 센다. python3 net_books.py 기록폴더 수수료.json"""
import glob, gzip, json, sys
from collections import defaultdict
D, FEE = sys.argv[1], json.load(open(sys.argv[2])); CO = dict(u=.001, b=.003)
def lines(p):
    for f in sorted(glob.glob(f"{D}/{p}_*.jsonl.gz")):
        try:
            for l in gzip.open(f, "rt"): yield json.loads(l)
        except (EOFError, ValueError): pass
closed = {k for w in lines("minute") if isinstance(w.get("bithumb_wallet"), dict) for k, v in w["bithumb_wallet"].items() if v != [1, 1]}; T = [m["t"] for m in lines("minute")]; H = (max(T) - min(T)) / 3.6e6
S = defaultdict(lambda: [0, 0, 0., 0., 0]); used = {}
for e in sorted(lines("events"), key=lambda e: e["t"]):
    r, q = FEE.get(e["m"], [.01, 0]) if e["d"] == "bu" else (0., 0.); L, R = ("u", "b") if e["d"] == "ub" else ("b", "u"); net = (1 + e["net"]) * (1 - r) - 1; k = (e["m"], e["d"]); s = S[k]
    if not e["ok"] or net <= 0: continue
    s[0] += 1; s[1] += e["t"] - s[4] > 10_000; s[4] = e["t"]; s[3] = max(s[3], net)
    u = used.setdefault(k, {}); cost = got = left = 0.; b = [list(x) for x in e["b"]]                      # 같은 가격과 잔량은 한 번만 쓴다
    for p, z in e["a"]:
        if u.get(p) == z: continue
        u[p] = z; x = .1 * z
        while x > 0 and b and b[0][0] * (1 - CO[R]) * (1 - r) > p * (1 + CO[L]):
            y = min(x, .1 * b[0][1]); s[2] += y * (b[0][0] * (1 - CO[R]) * (1 - r) - p * (1 + CO[L])); x -= y; b[0][1] -= y * 10
            if b[0][1] <= 1e-12: b.pop(0)
print(f"기록 {H:.1f}시간. 출금 수수료까지 빼고도 남은 적이 있는 (코인, 방향) {sum(v[0] > 0 for v in S.values())}개")
for o, lab in ((1, "빗썸 입출금 열림"), (0, "빗썸 입출금 막힘 (옮길 수 없음)")):
    x = sorted(((v, k) for k, v in S.items() if v[0] and (k[0] not in closed) == bool(o)), key=lambda y: -y[0][2]); print(f"  [{lab}] {len(x)}개, 이익 상한 합계 시간당 {sum(v[2] for v, _ in x) / H:,.0f}원")
    for v, (m, d) in x[:12]: print(f"    {m:8} {'업비트→빗썸' if d == 'ub' else '빗썸→업비트'} 기회 {v[1]}번, 가장 큰 폭 {v[3]:.2%}, 이익 상한 {v[2]:,.0f}원")
