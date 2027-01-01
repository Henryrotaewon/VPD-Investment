"""16차: 고래와 자금 쏠림 (미결제약정, 큰 주문과 체결 주도, 전체/상위 계정 롱숏, 펀딩비, 강제청산, 거래소 유입)을 본 전략의 거르개, 점수, 일찍 나오기, 독립 신호로 써 본다. 주최자 요청 2027-01-01 22:06.
기준은 지금 봇(r2-v5: 손실 90%, 손절 1.5, 문턱 1.0, 12시간 비면 0, 24시간 비면 양쪽). 같은 시작점끼리 비교, 앞 60%에서 고르고 뒤 40%에서 확인. 게이트 자료(180일)는 그 기간 안에서 다시 60/40으로 나눔.
그 시각에 알 수 있던 값만: OKX 6시간봉은 봉이 끝나고 1시간 뒤, 게이트 1시간봉은 끝나고 1시간 뒤(민감도에서 바로), 펀딩비는 정산 뒤, 거래소 유입은 그날이 끝나고 48시간 뒤(지금 실제로 그만큼 늦음), 체결은 직전 5분봉까지. 자료가 없는 코인과 시각은 지금 방식 그대로.
우연의 크기를 보려고, 신호를 60일 밀어 쓸모없게 만든 것으로 같은 시험을 한 번 더 한다.
실행: whale_an.py data (data/52211060335 과 고래 자료 실행이 있는 폴더)"""
import glob, sys, time
from pathlib import Path
R = Path(__file__).resolve().parents[1]; __file__ = str(R / "contest17.py"); s17 = (R / "contest17.py").read_text(encoding="utf-8").split("RUNS = [(")[0]
s17 = s17.replace('("nt + mi * 1e-5,', '("i = j; nt += 1;", "i = j; nt += 1; nb = b;"), ("mi = 0.;", "mi = 0.; nb = 0;"), ("w -= abs(q) * o * .0002 / 96\\n", "w -= abs(q) * o * .0002 / 96\\n        if X[19] > 0 and b % 12 == dl and b > nb and S[b - dl, 8 + i] * s < 0:\\n            f = o * (1 - s * sl); w += q * (f - e) - abs(q) * f * FEE; q = 0.; continue\\n"),\n        ("nt + mi * 1e-5,', 1)
s17 = s17.replace("risk=.65, k=1.5", "risk=.9, k=1.5, ex=0., thr=1.").replace("up, ur, buf])", "up, ur, buf, ex])").replace("DV, TI, 1., X", "DV, TI, thr, X"); exec(compile(s17, "c17", "exec"))
import numpy as np
D0 = 1766793600; NHr = NH; names = [n.split("-")[0] for n in G["names"]]; ix = {n: j for j, n in enumerate(names)}; HT = D0 + np.arange(NH) * 3600      # HT[h]: h번째 정각
W8, TR, GK = {}, {}, []
for f in sorted(glob.glob(sys.argv[1] + "/**/wstats_*.npz", recursive=True)):
    d = np.load(f, allow_pickle=True); W8.update({k: d[k] for k in d.files if k != "keys"}); GK = __import__("json").loads(str(d["keys"])) or GK
for f in glob.glob(sys.argv[1] + "/**/wtrades_*/**/*.npz", recursive=True) + glob.glob(sys.argv[1] + "/**/wtrades_*/*.npz", recursive=True): d = np.load(f); TR[Path(f).stem] = (int(d["t0"]), d["x"])
print("통계 자료 코인", len({k.split("|")[0] for k in W8 if "|oi" in k}), "게이트", len([k for k in W8 if k.endswith("|g")]), "체결", len(TR), "빠진 코인", [n for n in names if BASE[:, ix[n]].sum() >= 100 and n not in TR])
def asof(t, v, lag):                                                                 # 시각 t에 시작한 값 v를 t+lag부터 쓸 수 있을 때, 매 정각에 아는 마지막 값 (3칸 넘게 오래되면 없음)
    k = np.searchsorted(t + lag, HT, side="right") - 1; out = np.where(k >= 0, v[np.clip(k, 0, None)], np.nan); gap = np.median(np.diff(t)) if len(t) > 2 else 1e9; out[(k < 0) | (HT - (t[np.clip(k, 0, None)] + lag) > 3 * gap)] = np.nan; return out
def zs(x, n):                                                                        # 지난 n시간의 평균과 표준편차로 표준화 (지금 값 포함, 미래 없음)
    m = np.isfinite(x); y = np.where(m, x, 0.); c = lambda a: np.vstack([np.zeros((1, a.shape[1])), np.cumsum(a, 0)]); lo = np.clip(np.arange(1, len(x) + 1) - n, 0, None); hi = np.arange(1, len(x) + 1); S0, S1, S2 = (c(a) for a in (m.astype(float), y, y * y)); k = S0[hi] - S0[lo]; mu = (S1[hi] - S1[lo]) / np.maximum(k, 1); sd = np.sqrt(np.maximum((S2[hi] - S2[lo]) / np.maximum(k, 1) - mu * mu, 1e-18)); z = (x - mu) / sd; z[(k < min(n * .4, 240)) | (sd < 1e-8)] = np.nan; return np.clip(z, -4, 4)
def wide(key, col, lag, f=lambda v: v):
    out = np.full((NH, J), np.nan)
    for n, j in ix.items():
        a = W8.get(f"{n}|{key}")
        if a is not None and len(a) > 50: out[:, j] = asof(np.asarray(a[:, 0], float) / (1000 if a[0, 0] > 1e11 else 1), f(a[:, 1:])[:, None].reshape(len(a), -1)[:, 0] if col is None else f(a[:, col]), lag)
    return out
chg = lambda x, n: np.vstack([np.full((n, x.shape[1]), np.nan), x[n:] - x[:-n]])
msum = lambda x, n: np.vstack([np.full((n - 1, x.shape[1]), np.nan), (lambda c: c[n:] - c[:-n])(np.vstack([np.zeros((1, x.shape[1])), np.cumsum(np.nan_to_num(x), 0)]))])
lg = lambda v: np.log(np.maximum(v, 1e-9)); L6, L1, DIR, ND = 7 * 3600, 7200, {}, {}
# 체결 (1년)
B4 = np.zeros((6, NH, J)); okT = np.zeros(J, bool)
for n, (t0, x) in TR.items():
    if n not in ix: continue
    a = (D0 - t0) // 300; okT[ix[n]] = True
    hh = np.zeros((NH, 6)); q = x[:(len(x) // 12) * 12].reshape(-1, 12, 6).sum(1); o = a // 12                                      # o + h 시간 = h번째 정각에 시작. h 정각에는 h-1 시간까지 안다
    m = min(NH, len(q) - o + 1); hh[:m] = q[o - 1:o - 1 + m]; B4[:, :, ix[n]] = hh.T
B4[:, :, ~okT] = np.nan
for n_ in (1, 4, 12, 24, 72):
    b, s, B1, S1, B2, S2 = (msum(B4[i], n_) for i in range(6)); sk = lambda p, q: np.where(p + q > 0, (p - q) / np.maximum(p + q, 1), np.nan); a = sk(b, s); g1 = sk(B1, S1); g2 = sk(B2, S2); sm = sk(b - B1, s - S1)
    for nm, x in (("체결 주도 쏠림", a), ("큰 주문 쏠림(상위 0.5%)", g1), ("큰 주문 쏠림(10만 달러)", g2), ("큰 주문 - 작은 주문", g1 - sm)): x = x.copy(); x[:, ~okT] = np.nan; DIR[f"{nm} {n_}시간"] = zs(x, 720)
    for nm, x in (("비트코인 체결 주도", a), ("비트코인 큰 주문", g1)): DIR[f"{nm} {n_}시간"] = np.repeat(zs(x[:, :1], 720), J, 1)
    ND[f"큰 주문 비중 {n_}시간"] = zs(np.where(okT, (B1 + S1) / np.maximum(b + s, 1), np.nan), 720)
# OKX 6시간봉 (1년)
oi = wide("oi", 3 if W8["BTC|oi"].shape[1] > 3 else 1, L6, lg); oc = wide("oi", 2, L6, lg)
for n_ in (24, 72, 168): ND[f"미결제약정 변화 {n_}시간"] = zs(chg(oc, n_), 720)
ac, tn, tp = (wide(k, 1, L6, lg) for k in ("ac", "tn", "tp"))
for nm, x in (("전체 계정 롱숏", ac), ("상위 계정 수 롱숏", tn), ("상위 포지션 롱숏", tp)):
    DIR[nm + " 수준"] = zs(x, 720)
    for n_ in (24, 72): DIR[f"{nm} 변화 {n_}시간"] = zs(chg(x, n_), 720)
DIR["상위 포지션 - 전체 계정"] = zs(tp - ac, 720)
# 펀딩비 (게이트 1년)
fu = wide("f", 1, 60); DIR["펀딩비 수준"] = np.clip(fu / 1e-4, -4, 4); DIR["펀딩비 쏠림"] = zs(fu, 720); DIR["펀딩비 변화 24시간"] = zs(chg(fu, 24), 720)
# 시장 전체
for a in ("btc", "eth"):
    d = W8.get(a + "|cm")
    if d is not None:
        nf = d[:, 1] - d[:, 2]
        for n_ in (1, 7): y = np.convolve(np.nan_to_num(nf), np.ones(n_), "full")[:len(nf)]; DIR[f"{a.upper()} 거래소 순유입 {n_}일"] = np.repeat(zs(asof(d[:, 0], y, 3 * 86400)[:, None], 90 * 24), J, 1)
ll = [W8[k] for k in W8 if k.endswith("|ll")]
if ll:
    day = np.arange(D0 - 20 * 86400, D0 + 372 * 86400, 86400); tot = np.zeros(len(day))
    for a in ll: tot += np.interp(day, a[:, 0], a[:, 1])
    for n_ in (1, 3, 7): y = np.r_[np.full(n_, np.nan), np.log(tot[n_:] / tot[:-n_])]; DIR[f"거래소 스테이블 보유 변화 {n_}일"] = np.repeat(zs(asof(day.astype(float), y, 86400)[:, None], 90 * 24), J, 1)
Gd, Gn = {}, {}; c_ = {k: 1 + i for i, k in enumerate(GK[1:])}
def gate(lag):
    Gd.clear(); Gn.clear(); g = lambda k, f=lambda v: v: wide("g", c_[k], lag, f)
    o = g("open_interest", lg); ll_, sl_ = (np.fmax(g(a + "_liq_usd_new"), g(a + "_liq_usd")) for a in ("long", "short")); q = np.nan_to_num(q24)[np.clip(np.arange(NH) - 1, 0, None)]
    for n_ in (1, 4, 24): Gn[f"미결제약정 변화 {n_}시간 (게이트)"] = zs(chg(o, n_), 720); a, b = msum(ll_, n_), msum(sl_, n_); m = np.isfinite(ll_); Gd[f"청산 쏠림(숏 청산 - 롱 청산) {n_}시간"] = np.where(m, zs((b - a) / (q + 1e6), 720), np.nan); Gn[f"청산 총액 {n_}시간"] = np.where(m, zs((b + a) / (q + 1e6), 720), np.nan)
    for nm, k in (("체결 주도 비율", "lsr_taker"), ("전체 계정 롱숏", "lsr_account"), ("상위 포지션 롱숏", "top_lsr_size")): x = g(k, lg); Gd[nm + " 수준 (게이트)"] = zs(x, 720); Gd[nm + " 변화 24시간 (게이트)"] = zs(chg(x, 24), 720)
gate(L1)
for X_ in (DIR, ND, Gd, Gn): [(print("자료 없음", k), X_.pop(k)) for k in list(X_) if not np.isfinite(X_[k]).any()]
print("신호: 1년", len(DIR), "+", len(ND), "| 180일", len(Gd), "+", len(Gn)); HI = np.arange(N) // 12                       # 5분봉 b가 쓰는 정각
cov = lambda F: np.isfinite(F)[1:][BASE[:-1]].mean(); print("자료가 있는 비율(들 수 있는 코인과 시각 중)", {k: f"{cov(v):.0%}" for k, v in list(DIR.items())[::6] + list(Gd.items())[:3]})
SG = np.sign(T)
def forms(nm, F, nd):
    z = np.repeat(F, 12, 0)[:N].astype(np.float32); ok = np.isfinite(z); d = np.nan_to_num(z) * (1 if nd else SG)
    for t, m in ((">0", d > 0), ("<0", d < 0), (">0.5", d > .5), ("<-0.5", d < -.5), (">-1", d > -1), ("<1", d < 1)): yield (f"{nm} | {'크기' if nd else '우리 방향'} {t}일 때만", np.where(m | ~ok, T, 0), None, 0)
    for a in (.5, -.5): yield (f"{nm} | 점수 {a:+g}배", (SG * np.maximum(abs(T) + a * d, 0)).astype(np.float32), None, 0)
    if not nd:
        for t in (1, -1): yield (f"{nm} | {'우리와 반대로' if t > 0 else '우리 쪽으로'} 1.5 넘으면 나오기", T, np.where(ok & (t * z < -1.5), -1, np.where(ok & (t * z > 1.5), 1, 0)), 1)
        for a in (1, -1): yield (f"{nm} | 단독, {'따라' if a > 0 else '반대로'}", np.nan_to_num(a * z).astype(np.float32), None, 2)
def P_of(Q, EX, kind, B_=None):
    B_ = BASE if B_ is None else B_; c = best(Q, B_, HB, B24, True); a = c if kind == 2 else best(Q, B_, HB, B24, False); z = np.zeros((N, 2)); z[:, 0] = -1
    return np.hstack([a, c, z, z, EX.astype(float)]) if EX is not None else np.hstack([a, c, z, z])
def run(item, B_=None, **q): return one(P_of(item[1], item[2], item[3], B_), ex=float(item[3] == 1), **q)[:, 0]
def cuts(F):                                                                         # 자료가 있는 기간의 앞 60%, 뒤 40%
    h = np.where(np.isfinite(F[:, BASE.any(0)]).mean(1) > .2)[0]; lo, hi = max(h[0], 120), h[-1]; c = lo + int((hi - lo) * .6); return (starts >= lo) & (starts + 168 <= c), (starts >= c) & (starts + 168 <= hi + 24)
BASEIT = ("지금", T, None, 0); w0 = run(BASEIT); rows = []; t00 = time.time(); print("지금:", "앞", cell(w0, A), "| 뒤", cell(w0, B), flush=True)
def slide(F, n): k = np.where(np.isfinite(F).any(1))[0]; X_ = F.copy(); X_[k] = np.roll(F[k], n, 0); return X_       # 자료가 있는 기간 안에서 민다
def sweep(DD, NN, shift=0):
    out = []
    for nd, X_ in ((False, DD), (True, NN)):
        for nm, F in X_.items():
            a, b = cuts(F); F = slide(F, shift) if shift else F
            for it in forms(nm, F, nd):
                w = run(it); d = goal(w) - goal(w0); k = dead(w) - dead(w0); out.append((d[a].mean() * 100, se(d, a), d[b].mean() * 100, se(d, b), k[a | b].mean() * 100, it[0], (w[a | b] == g0).mean() * 100, nm, nd))
    return out
g0 = W[1]["START"]
def summ(title, r):
    p = [x for x in r if x[0] > 2 * x[1]]; q = [x for x in p if x[2] > 0]; s_ = [x for x in p if x[2] > 2 * x[3]]; e1 = [x for x in r if x[0] > x[1] and x[2] > x[3]]
    print(f"{title}: 가짓수 {len(r)} | 앞에서 오차 2배 넘게 오른 것 {len(p)}, 그중 뒤에서도 오른 것 {len(q)}, 뒤에서도 2배 넘게 {len(s_)} | 두 기간 모두 오차 1배 넘게 {len(e1)} | 앞 차이와 뒤 차이의 상관 {np.corrcoef([x[0] for x in r], [x[2] for x in r])[0, 1]:+.2f}", flush=True); return s_, e1
import json, os
if not glob.glob(sys.argv[1] + "/**/wsweep_*.json", recursive=True) and not os.environ.get("SH"):                 # 민감도: 게이트 값을 한 시간 늦추지 않고 봉이 끝나자마자 안다고 볼 때
    gate(3600); g = sweep(Gd, Gn); summ("[게이트 180일, 늦춤 없음]", g); [print(f"  {x[5]:58s} 앞 {x[0]:+5.1f}±{x[1]:.1f} 뒤 {x[2]:+5.1f}±{x[3]:.1f} 탈락 {x[4]:+5.1f}") for x in sorted(g, key=lambda x: -x[0])[:15]]; sys.exit()
if os.environ.get("SH"):                                                             # 조각: 신호를 나눠 계산만 하고 저장
    i, n = int(os.environ["SH"]), int(os.environ["NS"]); cut = lambda d, o: {k: d[k] for q, k in enumerate(d) if (q + o) % n == i}
    r = {"y": sweep(cut(DIR, 0), cut(ND, len(DIR))), "g": sweep(cut(Gd, 3), cut(Gn, 7)), "y0": sweep(cut(DIR, 0), cut(ND, len(DIR)), 60 * 24), "g0": sweep(cut(Gd, 3), cut(Gn, 7), 30 * 24)}
    json.dump(r, open(f"wsweep_{i}.json", "w"), default=float, ensure_ascii=False); print(f"조각 {i}: {sum(map(len, r.values()))}번, {time.time() - t00:.0f}s"); sys.exit()
r_ = {k: [] for k in ("y", "g", "y0", "g0")}; [r_[k].extend(v) for f in glob.glob(sys.argv[1] + "/**/wsweep_*.json", recursive=True) for k, v in json.load(open(f)).items()]; y, g = r_["y"], r_["g"]
sy = summ("[1년 자료]", y); sg = summ("[게이트 180일]", g); summ("[1년 자료를 60일 민 것 (쓸모없는 신호)]", r_["y0"]); summ("[게이트를 30일 민 것]", r_["g0"])
fm = lambda x: f"  {x[5]:58s} 앞 {x[0]:+5.1f}±{x[1]:.1f} 뒤 {x[2]:+5.1f}±{x[3]:.1f} 탈락 {x[4]:+5.1f} 거래 없음 {x[6]:.0f}%"
for t, r in (("1년 자료, 앞 기간 상위 25", y), ("게이트, 앞 기간 상위 15", g)): print("\n" + t); [print(fm(x)) for x in sorted(r, key=lambda x: -x[0])[:25 if r is y else 15]]
print("\n신호별 평균 (앞 / 뒤, %p)"); [print(f"  {k:34s} {np.mean([x[0] for x in r if x[7] == k]):+5.1f} {np.mean([x[2] for x in r if x[7] == k]):+5.1f}") for r in (y, g) for k in dict.fromkeys(x[7] for x in r)]
print("\n고른 것: 두 기간 모두 오차 1배 넘게 오른 것 중 앞 기간 상위 10개를 나쁜 조건에서도"); day_ = np.arange(NH) // 24; thin = np.random.default_rng(1).random((day_[-1] + 1, J)) < .8; thin[:, MAJ] = False; B8 = BASE & ~thin[day_]; ALLF = {**DIR, **ND, **Gd, **Gn}
for x in sorted(sy[1] + sg[1], key=lambda x: -x[0])[:10]:
    F = ALLF[x[7]]; a, b = cuts(F); it = next(i for i in forms(x[7], F, x[8]) if i[0] == x[5]); print(fm(x))
    for nm, q, B_ in (("비용 두 배", dict(cost=2), None), ("80% 얇음", {}, B8), ("5분 늦음", dict(delay=1), None), ("154시간, 465만원", dict(first=0, hrs=154, start=.93), None)):
        w, v0 = run(it, B_, **q), run(BASEIT, B_, **q); d = goal(w) - goal(v0); k = dead(w) - dead(v0); print(f"      {nm:16s} 앞 {d[a].mean() * 100:+5.1f}±{se(d, a):.1f} 뒤 {d[b].mean() * 100:+5.1f}±{se(d, b):.1f} 탈락 {k[a | b].mean() * 100:+5.1f}", flush=True)
# 진입 뒤 수익으로도 본다: 지금 봇이 고르는 코인과 방향의 다음 24시간 수익(변동성으로 나눔)과 신호의 상관
pk = best(T, BASE, HB, B24, False)[::12]; h = np.where((pk[:, 0] >= 0) & (np.arange(NH) < NH - 25))[0]; j = pk[h, 0].astype(int); sd = np.sign(pk[h, 1]); O1 = O[::12]; r24 = sd * np.log(O1[h + 24, j] / O1[h, j]) / np.maximum(DV[np.clip(h - 1, 0, None), j], .005); print("\n고른 코인의 다음 24시간 수익과 신호의 상관 (앞 / 뒤, 하루 하나꼴로 본 t값)")
for nm, F in ALLF.items():
    u = F[h, j] * (1 if nm in ND or nm in Gn else sd); m = np.isfinite(u) & np.isfinite(r24); c0 = np.quantile(h[m], .6) if m.any() else 0; z_ = []
    for p in (m & (h < c0), m & (h >= c0)): c = np.corrcoef(u[p], r24[p])[0, 1]; z_.append(f"{c:+.3f} ({c * (p.sum() / 24) ** .5:+.1f})")
    print(f"  {nm:34s} {' '.join(z_)}")
