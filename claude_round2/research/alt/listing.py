"""새로 원화마켓에 올라온 코인의 두 거래소 가격 차이: 21일 1분봉에서 한쪽 거래가 새로 시작된 코인만 골라, 싼 쪽에서 사서 15분 뒤 비싼 쪽에서 팔 때 남는 폭을 시간대별로 본다.
분봉의 마지막 체결가라 동시 호가가 아니고, 그때 입출금이 열려 있었는지는 모른다."""
import glob, json, sys, urllib.request
import numpy as np
T = 21 * 1440; F = {x["currency"]: x["networks"] for x in json.load(urllib.request.urlopen(urllib.request.Request("https://api.bithumb.com/v2/fee/inout/ALL", headers={"User-Agent": "paper-arena-research/2.0"}), timeout=15))}; ALL = []
for f in sorted(glob.glob(sys.argv[1] + "/**/pair1_*.npz", recursive=True)):
    z = np.load(f)
    for m in json.loads(str(z["meta"])):
        if not (z[f"{m}|ut"].size and z[f"{m}|bt"].size): continue
        P = {}; V = {}
        for c in "ub":
            p = np.full(T, np.nan); v = np.zeros(T); t = z[f"{m}|{c}t"]; d = z[f"{m}|{c}v"]; p[t] = d[:, 2]; v[t] = d[:, 3]; i = np.where(np.isfinite(p), np.arange(T), -9999); i = np.maximum.accumulate(i); P[c] = np.where(np.arange(T) - i <= 3, p[np.maximum(i, 0)], np.nan); V[c] = v
        s = {c: int(z[f"{m}|{c}t"].min()) for c in "ub"}; new = max(s, key=s.get)
        if s[new] < 1440: continue
        r = min((float(n["withdraw_rate"] or 0) for n in F.get(m[4:], [])), default=.01); a = s[new]; h = 15
        bu = P["u"][h:] * .999 * .9985 * (1 - r) / (P["b"][:-h] * 1.003 * 1.0015) - 1; ub = P["b"][h:] * .997 * .9985 / (P["u"][:-h] * 1.001 * 1.0015) - 1; gap = P["b"] / P["u"] - 1; row = []
        for lo, hi in ((0, 2), (2, 6), (6, 12), (12, 24), (24, 72)):
            x, y, g = (q[a + lo * 60:min(a + hi * 60, T - h)] for q in (bu, ub, gap)); vol = min(V["u"][a + lo * 60:a + hi * 60].sum(), V["b"][a + lo * 60:a + hi * 60].sum()) / 1e8
            row.append(None if np.isfinite(g).sum() < 10 else (np.nanmedian(g), np.nanmean(x), np.nanmean(y), vol))
        ALL.append((m, new, a, row))
print(f"21일 동안 한쪽 원화마켓이 새로 시작된 코인 {len(ALL)}개. 칸: 빗썸이 비싼 정도 / 빗썸→업비트 평균 / 업비트→빗썸 평균 / 작은 쪽 거래대금(억)")
for m, new, a, row in ALL: print(f"{m[4:]:8} {'업비트' if new == 'u' else '빗썸'} 새로 시작 ({a / 1440:.1f}일째)", " | ".join("없음" if x is None else f"{x[0]:+.1%} / {x[1]:+.1%} / {x[2]:+.1%} / {x[3]:,.0f}" for x in row))
for k, lab in enumerate(("0~2시간", "2~6시간", "6~12시간", "12~24시간", "24~72시간")):
    x = np.array([max(r[k][1], r[k][2]) for *_, r in ALL if r[k]]); print(lab, len(x), "개, 더 나은 방향의 평균 이익이 1% 넘는 코인", (x > .01).sum(), "중간값 %.2f%%" % (np.median(x) * 100) if len(x) else "")
