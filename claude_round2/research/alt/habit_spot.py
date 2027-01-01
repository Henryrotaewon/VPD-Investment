"""17차 (국내 현물): 주최자의 경험 두 가지를 업비트와 빗썸의 전 종목 1시간봉 3년으로 확인. 2027-01-02.
[1] 전날(아침 9시~9시) 시장보다 많이 빠진 코인을 아침 9시에 사서, 반등하면 바로 팔고 아니면 다음 날 판다.
  나쁜 뉴스는 시세로 알 수 없어 '거래대금이 지난 14일 평균의 2배 아래'를 대용으로 쓴다(뉴스를 본 것이 아님).
  비용: 수수료 왕복(업비트 0.20%, 빗썸 0.18%, 추가 비용 포함) + 지금 호가로 잰 500만원 왕복의 호가 차이와 밀림(보이는 잔량의 10%씩만)을 거래대금에 맞춰 과거에 적용.
[2] 새벽 1~9시가 팔기 좋은가: 8시간 창의 평균 가격을, 그 창을 가운데 둔 24시간의 평균 가격과 비교(오르내리는 추세가 상쇄됨). 24개 시각 모두.
앞 60%에서 고르고 뒤 40%에서 확인. 오차는 날짜 단위. 지금 상장된 종목만 있어, 상장폐지 종목이 빠진 만큼 [1]이 좋게 나온다.
실행: habit_spot.py data"""
import glob, json, sys, time, warnings
import numpy as np
warnings.simplefilter("ignore"); D, T0 = {}, 0
for f in glob.glob(sys.argv[1] + "/**/domh_*.npz", recursive=True):
    z = np.load(f); T0 = int(z["T0"]); D.update({k: z[k] for k in z.files if k != "T0"})
BK = json.load(open(glob.glob(sys.argv[1] + "/**/dom_books.json", recursive=True)[0])); FEE = dict(u=.0020, b=.0018); NM = dict(u="업비트", b="빗썸"); SKIP = set("USDT USDC USD1 USDS PAXG XAUT TUSD DAI USDE".split())
def ffill(C): i = np.where(np.isfinite(C), np.arange(len(C))[:, None], 0); np.maximum.accumulate(i, 0, out=i); return np.take_along_axis(C, i, 0)
def se(x): x = x[np.isfinite(x)]; return x.std() / max(len(x), 1) ** .5
TPS, HOLD = (None, .02, .03, .05, .10), {"다음 날 새벽 1시": 16, "다음 날 아침 8시": 23, "다음 날 아침 9시": 24, "이틀 뒤 9시": 48}
RES = {}
for v in "ub":
    ks = sorted(k for k in D if k[0] == v and k.split("|")[1] not in SKIP); n = min(len(D[k]) for k in ks); n = n // 24 * 24; X = np.stack([D[k][:n] for k in ks], 1).astype(np.float64); O, H, L, C, V = (X[:, :, i] for i in range(5)); K = len(ks); V = np.nan_to_num(V); C = ffill(C); gone = [k for k in ks if k.endswith("상장폐지")]
    O = np.where(np.isfinite(O), O, np.vstack([np.full((1, K), np.nan), C[:-1]])); H = np.where(np.isfinite(H), H, O); age = np.isfinite(C).cumsum(0); print(f"\n===== {NM[v]}{'' if f'{v}|BTC' in ks else ' (비트코인 빠짐)'}: 종목 {K}개 (옛 봉이 남은 상장폐지 {len(gone)}개 {[k.split('|')[1] for k in gone][:30]}), {n // 24}일, 3년 내내 있던 종목 {(age[-1] > n * .99).sum()}개")
    # 호가 비용 모형: 지금 24시간 거래대금과 500만원 왕복 비용의 관계
    v24 = np.cumsum(np.vstack([np.zeros((1, K)), V]), 0); q = []
    for j, k in enumerate(ks):
        b = BK.get(f"{v}|{k.split('|')[1]}")
        if b and v24[n, j] - v24[n - 24, j] > 1e7:
            t = np.array(b, float); y = np.nanmedian(t[:, 2]) if np.isfinite(t[:, 2]).mean() > .5 else np.nan; q.append((v24[n, j] - v24[n - 24, j], np.median(t[:, 0]), np.nanmedian(t[:, 1]), y))
    q = np.array(q); m = np.isfinite(q[:, 3]); p = np.polyfit(np.log(q[m, 0]), np.log(q[m, 3]), 1); cost = lambda val: np.clip(np.exp(p[1]) * np.maximum(val, 1e7) ** p[0], .0005, .1)
    print("  500만원 왕복 호가 비용(잔량 10%씩): " + ", ".join(f"하루 {a}억 {cost(a * 1e8) * 100:.2f}%" for a in (10, 50, 200, 1000)), f"| 잰 종목 {len(q)}, 보이는 호가의 10%로 못 채운 종목 {(~m).sum()}")
    ND = n // 24; d = np.arange(15, ND - 3); h0 = d * 24; val = (v24[h0] - v24[h0 - 24]); av = (v24[h0 - 24] - v24[h0 - 24 * 15]) / 14; r = C[h0 - 1] / C[h0 - 25] - 1; okd = (age[h0 - 1] > 24 * 15) & np.isfinite(r) & np.isfinite(O[h0])
    liq = okd & (val >= 1e9); mk = np.array([np.nanmedian(r[i][liq[i]]) if liq[i].sum() > 9 else np.nan for i in range(len(d))]); ex = r - mk[:, None]; vr = val / np.maximum(av, 1); cst = cost(val) + FEE[v]; e = O[h0]; CUT = int(len(d) * .6); F, B = np.arange(len(d)) < CUT, np.arange(len(d)) >= CUT
    print(f"  하루에 거래대금 10억 넘는 종목 수 중간값 {np.median(liq.sum(1)):.0f}, 50억 {np.median((liq & (val >= 5e9)).sum(1)):.0f}")
    HH = {w: np.stack([H[h0 + i] for i in range(w)]) for w in HOLD.values()}; RT = {}
    for hn, w in HOLD.items():
        end = C[h0 + w - 1] / e - 1; hi = np.nanmax(HH[w], 0) / e - 1
        for tp in TPS: RT[hn, tp] = (end if tp is None else np.where(hi >= tp, tp, end)) - cst
    bounce = np.nanmax(HH[24], 0) / e - 1; gross = C[h0 + 23] / e - 1
    print("  [1-가] 시장보다 더 빠진 정도별, 다음 24시간 (비용 빼기 전 %, 시장 = 그날 거래대금 10억 넘는 종목 평균)")
    mm = np.array([np.nanmean(gross[i][liq[i]]) if liq[i].any() else np.nan for i in range(len(d))])
    for lo, hi_ in ((-9, 9), (.03, .05), (.05, .08), (.08, .12), (.12, .2), (.2, 9)):
        for qn, qf in (("", True), ("거래대금 2배 아래", vr < 2)):
            a = liq & ((ex <= -lo) & (ex > -hi_) if lo > 0 else True) & qf; s = []
            for P in (F, B):
                y = np.array([(gross[i][a[i]].mean(), (gross[i][a[i]] - mm[i]).mean(), (gross[i][a[i]] - cst[i][a[i]]).mean()) for i in np.where(P)[0] if a[i].any()]); s.append(f"{a[P].sum():5d}번 {y[:, 0].mean() * 100:+.2f}±{se(y[:, 0]) * 100:.2f} 시장보다 {y[:, 1].mean() * 100:+.2f}±{se(y[:, 1]) * 100:.2f} 비용 뒤 {y[:, 2].mean() * 100:+.2f} 3%반등 {(bounce[P][a[P]] > .03).mean() * 100:.0f}%" if len(y) > 9 else "적음")
            print(f"    {'모든 종목' if lo < 0 else f'{lo * 100:.0f}~{hi_ * 100:.0f}%p 더 빠짐' if hi_ < 9 else '20%p 넘게 더 빠짐'} {qn:10s} 앞 {s[0]} | 뒤 {s[1]}")
    def strat(ex_, vr_, mk_, RT=RT):
        out = []
        for lo in (.03, .05, .08, .10, .15):
            for lv in (1e9, 5e9):
                for qn, qf in (("", True), (" 거래 2배 아래", vr_ < 2)):
                    for mn, mf in (("", True), (" 시장도 내림", mk_[:, None] < 0)):
                        a = liq & (val >= lv) & (ex_ < -lo) & qf & mf; s = np.where(a, ex_, 9.); od = s.argsort(1)[:, :3]
                        for pk in (1, 3):
                            c = od[:, :pk]; ok = np.take_along_axis(a, c, 1)
                            for key, M in RT.items():
                                y = np.where(ok, np.take_along_axis(M, c, 1), np.nan); z = np.nanmean(y, 1); out.append((f"{lo * 100:.0f}%p 넘게, 하루 {lv / 1e8:.0f}억↑{qn}{mn}, {pk}종목, {'바로 팔기 없음' if key[1] is None else f'{key[1]:.0%} 반등이면 바로'}, 아니면 {key[0]}", z))
        return out
    def stat(z): return [(np.nanmean(z[P]), se(z[P]), np.isfinite(z[P]).sum(), np.mean(z[P][np.isfinite(z[P])] > 0)) for P in (F, B)]
    def summ(t, S):
        q = [(stat(z), nm, z) for nm, z in S]; q = [x for x in q if min(x[0][0][2], x[0][1][2]) >= 30]; p_ = [x for x in q if x[0][0][0] > 2 * x[0][0][1]]; print(f"  {t}: {len(q)}가지(30번 넘는 것) | 앞 플러스 {len([x for x in q if x[0][0][0] > 0])}, 오차 2배 넘게 {len(p_)}, 그중 뒤에서도 2배 넘게 {len([x for x in p_ if x[0][1][0] > 2 * x[0][1][1]])}, 뒤에서도 플러스 {len([x for x in p_ if x[0][1][0] > 0])} | 두 기간 모두 플러스 {len([x for x in q if x[0][0][0] > 0 and x[0][1][0] > 0])} | 평균 {np.mean([x[0][0][0] for x in q]) * 100:+.2f}% / {np.mean([x[0][1][0] for x in q]) * 100:+.2f}%", flush=True); return q
    print("  [1-나] 사고팔기 (비용 뒤, 한 번에 %)"); S = summ("급락 반등", strat(ex, vr, mk)); rl = lambda a: np.roll(a, 60, 0); summ("급락 반등, 호가 비용 없이 수수료만 뺄 때", strat(ex, vr, mk, {k: M + cst - FEE[v] for k, M in RT.items()})); summ("60일 민 신호", strat(np.where(np.isfinite(rl(ex)), rl(ex), 0), vr, mk)); summ("반대로 시장보다 더 오른 것", strat(-ex, vr, mk))
    fm = lambda x: f"    {x[1]:78s} 앞 {x[0][0][0] * 100:+.2f}±{x[0][0][1] * 100:.2f} ({x[0][0][2]}번, 이김 {x[0][0][3]:.0%}) 뒤 {x[0][1][0] * 100:+.2f}±{x[0][1][1] * 100:.2f} ({x[0][1][2]}번, 이김 {x[0][1][3]:.0%})"
    top = sorted(S, key=lambda x: -x[0][0][0] / max(x[0][0][1], 1e-4)); [print(fm(x)) for x in top[:8]]; print("    두 기간의 작은 쪽이 가장 좋은 3개"); two = sorted(S, key=lambda x: -min(x[0][0][0] / max(x[0][0][1], 1e-4), x[0][1][0] / max(x[0][1][1], 1e-4)))[:3]; [print(fm(x)) for x in two]
    for x in (top[0], two[0]): w = np.exp(np.convolve(np.log1p(np.nan_to_num(x[2])), np.ones(7), "valid")); print(f"    일주일 내내 그렇게 하면: 중간 {np.median(w):.2f}배, 95% {np.quantile(w, .95):.2f}배, 최고 {w.max():.2f}배, 두 배 된 주 {(w >= 2).mean() * 100:.1f}% | {x[1][:60]}")
    # [2] 시간대
    lc = np.log(C); day = np.arange(20, ND - 2); print("  [2] 8시간 창의 평균 가격 - 그 창을 가운데 둔 24시간 평균 (%, 한국 시각 시작 시각별). 거래대금 10억 넘는 종목(이틀 전 아침 9시부터 전날 아침 9시까지의 값으로 고름)")
    dv_ = v24[(day - 1) * 24] - v24[(day - 2) * 24]; lq = (dv_ >= 1e9) & (age[day * 24 - 24] > 24 * 15); W = {}
    cl = np.cumsum(np.vstack([np.zeros((1, K)), np.nan_to_num(lc)]), 0)
    def adv(s):                                                                      # 한국 시각 s시부터 8시간. UTC로는 s-9
        a = day * 24 + (s - 9); return (cl[a + 8] - cl[a]) / 8 - (cl[a + 16] - cl[a - 8]) / 24
    btc = ks.index(f"{v}|BTC") if f"{v}|BTC" in ks else 0; cu = int(len(day) * .6); yr = (T0 / 86400 + day).astype("datetime64[D]").astype("datetime64[Y]").astype(int) + 1970
    for s in range(24):
        x = np.where(lq, adv(s), np.nan); x[np.abs(x) > .5] = np.nan; W[s] = (np.nanmean(x, 1), x[:, btc])
    for nm, i in (("종목 평균", 0), ("비트코인", 1)):
        print(f"    {nm}: " + " ".join(f"{s:02d}시 {W[s][i][:cu].mean() * 100:+.3f}/{np.nanmean(W[s][i][cu:]) * 100:+.3f}" for s in range(24))); z = W[1][i]; o_ = np.array([np.nanmean(W[s][i]) for s in range(24)]); print(f"      새벽 1~9시: 앞 {np.nanmean(z[:cu]) * 100:+.3f}±{se(z[:cu]) * 100:.3f}, 뒤 {np.nanmean(z[cu:]) * 100:+.3f}±{se(z[cu:]) * 100:.3f}, 전체 24개 중 {int((o_ > o_[1]).sum()) + 1}위 | 해마다 " + " ".join(f"{y} {np.nanmean(z[yr == y]) * 100:+.3f}±{se(z[yr == y]) * 100:.3f}" for y in np.unique(yr)) + f" | 그 날 이 창이 24시간 평균보다 비쌌던 날 {np.mean(z[np.isfinite(z)] > 0):.0%}")
    hr = np.where(np.repeat(lq, 24, 0), (lc - np.vstack([lc[:1], lc[:-1]]))[day[0] * 24:(day[-1] + 1) * 24], np.nan); hr[np.abs(hr) > .5] = np.nan; em = np.nanmean(hr, 1).reshape(-1, 24); print("    시간마다의 평균 수익률(%, 한국 시각): " + " ".join(f"{(u + 9) % 24:02d}시 {em[:cu, u].mean() * 100:+.3f}/{em[cu:, u].mean() * 100:+.3f}" for u in [(x - 9) % 24 for x in range(24)]))
    eh = lambda a, b: np.stack([em[:, (x - 9) % 24] for x in range(a, b)], 1).sum(1)
    for nm, z in (("아침 6~9시에 오른 폭", eh(6, 9)), ("아침 9~11시에 오른 폭", eh(9, 11))): print(f"      {nm}: 앞 {np.nanmean(z[:cu]) * 100:+.3f}±{se(z[:cu]) * 100:.3f}, 뒤 {np.nanmean(z[cu:]) * 100:+.3f}±{se(z[cu:]) * 100:.3f}")
    def night(lo, hi, a_, b_):                                                       # 새벽 창의 평균 가격 - 앞날과 뒷날 낮 창 평균의 가운데
        q_ = lambda d_, a, b: (cl[d_ * 24 + b - 9] - cl[d_ * 24 + a - 9]) / (b - a); return q_(day, lo, hi) - (q_(day - 1, a_, b_) + q_(day, a_, b_)) / 2
    for nm, w_ in (("새벽 1~9시 - 낮 9~18시", (1, 9, 9, 18)), ("아침 8~9시 - 아침 9~10시(같은 날)", None)):
        x = night(*w_) if w_ else lc[day * 24 - 1] - lc[day * 24]; x = np.where(lq, x, np.nan); x[np.abs(x) > .5] = np.nan; z = np.nanmean(x, 1); y = x[:, btc]; print(f"      {nm}: 종목 평균 앞 {np.nanmean(z[:cu]) * 100:+.3f}±{se(z[:cu]) * 100:.3f} 뒤 {np.nanmean(z[cu:]) * 100:+.3f}±{se(z[cu:]) * 100:.3f} (새벽이 나은 날 {np.mean(z[np.isfinite(z)] > 0):.0%}) | 비트코인 앞 {np.nanmean(y[:cu]) * 100:+.3f}±{se(y[:cu]) * 100:.3f} 뒤 {np.nanmean(y[cu:]) * 100:+.3f}±{se(y[cu:]) * 100:.3f}")
    vs = np.nansum(V[day[0] * 24:(day[-1] + 1) * 24], 1).reshape(-1, 24).sum(0); print(f"    거래대금 비중: 새벽 1~9시 {vs[[(x - 9) % 24 for x in range(1, 9)]].sum() / vs.sum():.0%}, 낮 9~17시 {vs[:8].sum() / vs.sum():.0%}, 저녁 17~1시 {vs[8:16].sum() / vs.sum():.0%}"); RES[v] = (ks, lc, lq, day)
# 해외보다 비싼 정도(프리미엄)의 시간대
Z = [np.load(f) for f in sorted(glob.glob(sys.argv[1] + "/**/okx_*.npz", recursive=True))]
if Z:
    OT = 1766793600; off = (OT - T0) // 3600; print("\n[2-나] 국내 값 - OKX 선물 값 x 국내 USDT 값 (프리미엄, 1년)")
    for v in "ub":
        if f"{v}|USDT" not in D: continue
        ks, lc, _, _ = RES[v]; us = np.log(ffill(D[f"{v}|USDT"].astype(float))[:, 3] if False else ffill(D[f"{v}|USDT"][:, 3:4].astype(float))[:, 0]); P = []
        for z in Z:
            for nme in json.loads(str(z["meta"])):
                k = f"{v}|{nme.split('-')[0]}"
                if k not in ks: continue
                t = z[nme + "|t"]; c = np.full(366 * 288, np.nan); c[t] = z[nme + "|v"][:, 3]; c = np.log(c[11::12]); m = min(len(c), len(lc) - off, len(us) - off); x = np.full(8784, np.nan); x[:m] = lc[off:off + m, ks.index(k)] - c[:m] - us[off:off + m]; md = np.nanmedian(x)
                if not np.isfinite(md): continue
                x -= round(md / np.log(10)) * np.log(10); P.append(np.where(np.abs(x) < .1, x, np.nan))
        P = np.array(P).T; idx = np.nanmean(P, 1); cs = lambda a, b: np.nanmean(idx[a:b]); dd = np.arange(2, 362); R_ = {s: np.array([cs(q * 24 + s - 9, q * 24 + s - 1) - cs(q * 24 + s - 17, q * 24 + s + 7) for q in dd]) for s in range(24)}; cu = 216
        print(f"  {NM[v]} 종목 {P.shape[1]}개: " + " ".join(f"{s:02d}시 {np.nanmean(R_[s][:cu]) * 100:+.3f}/{np.nanmean(R_[s][cu:]) * 100:+.3f}" for s in range(24)) + f" | 새벽 1~9시 오차 ±{se(R_[1]) * 100:.3f}")
    A_ = []
    for z in Z:
        for nme in json.loads(str(z["meta"])):
            c = np.full(366 * 288, np.nan); c[z[nme + "|t"]] = z[nme + "|v"][:, 3]; c = np.log(c[11::12]); A_.append(np.diff(c, prepend=np.nan))
    A_ = np.array(A_).T; A_[np.abs(A_) > .5] = np.nan; m_ = np.nanmean(A_, 1).reshape(-1, 24); cu = 219; print("  OKX 선물 전 종목 평균, 시간마다의 수익률(%): " + " ".join(f"{h:02d}시 {np.nanmean(m_[:cu, (h - 9) % 24]) * 100:+.3f}/{np.nanmean(m_[cu:, (h - 9) % 24]) * 100:+.3f}" for h in range(24)))
    for nm, a, b in (("아침 6~9시", 6, 9), ("아침 9~11시", 9, 11)): z = sum(m_[:, (x - 9) % 24] for x in range(a, b)); print(f"    OKX {nm}에 오른 폭: 앞 {np.nanmean(z[:cu]) * 100:+.3f}±{se(z[:cu]) * 100:.3f}, 뒤 {np.nanmean(z[cu:]) * 100:+.3f}±{se(z[cu:]) * 100:.3f}")
