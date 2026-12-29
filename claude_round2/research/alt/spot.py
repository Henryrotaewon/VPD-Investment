"""현물 추세매매와 섞기 시험. 업비트 원화 5분봉 1년으로 일주일 라운드를 6시간마다 다시 시작한다. 지금 봇(r2-v1 선물)은 contest6_finals.py와 같은 계산.

- 현물은 배율 1배, 롱만, 시작하자마자 거래(옮길 필요 없음). 편도 수수료 0.05% + 추가 0.05% + 밀림.
- 밀림은 2026-12-29에 잰 업비트 호가에서: 500만원을 보이는 잔량의 10%로 한 번에 살 때 약 0.44% x (거래대금/100억)^-0.09, BTC·ETH·XRP 0.08%. '나눠 체결'은 그 절반으로 본다.
- 앞 60%에서 고르고 뒤 40%로 확인. 상장폐지 코인은 없다.
"""
import glob, json, sys, time, warnings
from pathlib import Path
import numpy as np
warnings.simplefilter("ignore"); t00 = time.time(); H0 = Path(__file__).parents[1]; root = sys.argv[1]
sys.argv = ["x", root]; SRC = (H0 / "contest6_finals.py").read_text(encoding="utf-8").split('print(f"\\n시작점 {len(starts)}개')[0]
F = {"__name__": "f", "__file__": str(H0 / "contest6_finals.py")}; exec(compile(SRC, "finals", "exec"), F)
from numba import njit, prange
NH, HRS, starts, SEL, CON, OPP, beat, champion, boot, M = (F[k] for k in ("NH", "HRS", "starts", "SEL", "CON", "OPP", "beat", "champion", "boot", "M")); ALL = np.ones(len(starts), bool); N = NH * 12
Z = [np.load(f) for f in sorted(glob.glob(root + "/**/spot5_*.npz", recursive=True))]; names = sorted(n for z in Z for n in json.loads(str(z["meta"]))); names.remove("KRW-BTC"); names = ["KRW-BTC"] + names; J = len(names)
A = np.full((5, N, J), np.nan, np.float32); off = 288                       # 업비트 자료는 하루 늦게 시작한다
for z in Z:
    for n in json.loads(str(z["meta"])):
        t = z[n + "|t"] + off; k = t < N; A[:, t[k], names.index(n)] = z[n + "|v"][k].T
O, H, L, C, V = A; V = np.nan_to_num(V)
# 체결이 없던 5분은 봉이 없다: 최근 하루 안의 마지막 종가로 채우고 거래대금 0
idx = np.where(np.isfinite(C), np.arange(N)[:, None], 0); np.maximum.accumulate(idx, 0, out=idx); fresh = np.arange(N)[:, None] - idx < 288; fill = np.where(fresh, np.take_along_axis(C, idx, 0), np.nan)
for X in (O, H, L, C): X[...] = np.where(np.isfinite(X), X, fill)
CH = C[11::12]; HH = H.reshape(NH, 12, J).max(1); VH = V.reshape(NH, 12, J).sum(1); lr = np.diff(np.log(CH), axis=0, prepend=np.nan)
cs = lambda x: np.cumsum(np.nan_to_num(x.astype(np.float64)), 0)
def rsum(x, n): c = cs(x); o = c.copy(); o[n:] = c[n:] - c[:-n]; o[:n - 1] = np.nan; return o
m1, m2, cnt = rsum(lr, 48), rsum(lr ** 2, 48), rsum(np.isfinite(lr), 48); v = np.where(cnt > 40, np.sqrt(np.maximum(m2 / cnt - (m1 / cnt) ** 2, 0)), np.nan); v[v < .0005] = np.nan; q24 = np.nan_to_num(rsum(VH, 24))
ret = lambda n: np.log(CH) - np.vstack([np.full((n, J), np.nan), np.log(CH[:-n])]); r = {n: ret(n) for n in (1, 3, 6, 12, 24, 72)}; z_ = {n: r[n] / (v * n ** .5) for n in r}; vr = VH / (q24 / 24 + 1); v3 = rsum(VH, 3) / (q24 / 8 + 1)
trend = lambda a, b: np.where((z_[a] > 0) & (z_[b] > 0), .5 * z_[a] + .5 * z_[b], 0)
hi24 = np.vstack([np.full((24, J), np.nan), np.lib.stride_tricks.sliding_window_view(HH, 24, 0).max(-1)[:-1]])
SIG = {"추세24/72": trend(24, 72), "추세6/24": trend(6, 24), "추세12/72": trend(12, 72), "급등3h+거래량": np.where((v3 > 2.5) & (z_[3] > 0), z_[3], 0), "24h 신고가+거래량": np.where((CH > hi24) & (vr > 2.5), z_[24].clip(.1), 0), "눌림6h(72h 상승중)": np.where((z_[72] > 1) & (z_[6] < 0), -z_[6], 0)}
SIG = {k: np.nan_to_num(x) for k, x in SIG.items()}; btc = np.nan_to_num(r[24][:, 0]); DV = np.nan_to_num(v * 24 ** .5); rank = (-q24).argsort(1).argsort(1)
BIG = np.array([n in ("KRW-BTC", "KRW-ETH", "KRW-XRP") for n in names]); SL = np.where(BIG, .0008, np.clip(.0044 * np.maximum(q24 / 1e10, 1e-3) ** -.09, .001, .02))
print(f"업비트 코인 {J}개, 준비 {time.time() - t00:.0f}s | 하루 거래대금 50억원 넘는 코인 수(중간값) {np.median((q24 > 5e9).sum(1)):.0f}", flush=True)

@njit
def spot(h0, O, H, L, C, S, OK, DV, SL, sm, thr, k, take, hrs, path):
    w = 1.; q = e = best = st = fl = last = 0.; i = -1; nt = 0; held = 0; took = False
    for b in range(h0 * 12, (h0 + hrs) * 12):
        h = b // 12 - 1
        if q == 0 and b % 12 == 0:
            j = -1; bs = thr
            for x in range(S.shape[1]):
                if OK[h, x] and S[h, x] >= bs: j = x; bs = S[h, x]
            if j >= 0 and np.isfinite(O[b, j]):
                sl = SL[h, j] * sm; e = O[b, j] * (1 + sl); q = w / (e * 1.001); w = 0.; best = O[b, j]; st = min(.25, max(.015, DV[h, j] * k)); i = j; last = e; nt += 1; took = False; fl = 0.
        if q > 0:
            held += 1; c = C[b, i]
            if not np.isfinite(c): c = last      # 하루 넘게 체결이 없거나 기록이 끊긴 날
            last = c; line = max(best * (1 - st), fl)
            if L[b, i] <= line:
                f = min(line, O[b, i]) * (1 - sl * 1.5); w += q * f * .999; q = 0.
            else:
                if H[b, i] > best: best = H[b, i]
                if take > 0 and not took and H[b, i] >= e * (1 + take * st): f = e * (1 + take * st) * (1 - sl); w += q * .5 * f * .999; q *= .5; took = True; fl = e * 1.004
        if b % 12 == 11: path[(b - h0 * 12) // 12] = w + (q * last * (1 - sl) * .999 if q > 0 else 0.)
    return nt, held / (hrs * 12.)
@njit(parallel=True)
def spots(hs, O, H, L, C, S, OK, DV, SL, sm, thr, k, take, hrs):
    P = np.ones((len(hs), hrs)); X = np.zeros((len(hs), 2))
    for a in prange(len(hs)): x = spot(hs[a], O, H, L, C, S, OK, DV, SL, sm, thr, k, take, hrs, P[a]); X[a, 0] = x[0]; X[a, 1] = x[1]
    return P, X

def finish(P, goal=2., lock=None):
    """시간별 평가금액 -> (끝 배수, 최대 낙폭). goal에 닿으면 그 시각에 멈춘다."""
    hit = P >= goal; a = np.where(hit.any(1), hit.argmax(1), P.shape[1] - 1); Q = np.where(np.arange(P.shape[1])[None] > a[:, None], np.take_along_axis(P, a[:, None], 1), P); w = np.where(hit.any(1), goal, Q[:, -1]); Q = np.hstack([np.ones((len(P), 1)), np.minimum(Q, goal)])
    return w, (1 - Q / np.maximum.accumulate(Q, 1)).max(1)
KEEP = {}
def show(nm, P, extra="", goal=2.):
    w, d = finish(P, goal); pts = {o: 1 + sum(beat(w, d, *z) for z in OPP[o]) for o in OPP}; KEEP[nm] = (w, d, pts); out = []
    for lab, m in (("고름", SEL), ("확인", CON), ("전체", ALL)):
        out.append(f"{lab} 1천만 {(w[m] >= 2 - 1e-9).mean() * 100:.1f}±{boot(w >= 2 - 1e-9, m):.1f} 본전 {(w[m] >= 1).mean() * 100:.0f} 반토막 {(w[m] < .5).mean() * 100:.0f} 탈락 {(w[m] < .05).mean() * 100:.0f} 중간 {(np.median(w[m]) - 1) * 100:+.1f}% 평균 {(w[m].mean() - 1) * 100:+.1f}% 점수 " + "/".join(f"{pts[o][m].mean():.2f}" for o in OPP))
    e = "/".join(f"{boot(pts[o], ALL) / 100:.2f}" for o in OPP); print(f"{nm} {extra}\n   " + "\n   ".join(out) + f" (±{e})", flush=True); return w, d, pts

# 선물 쪽: contest6_finals의 one을 시간별 평가금액까지 돌려주게 바꿔 쓴다
src = SRC[SRC.index("@njit\ndef one("):SRC.index("O, H, L, C, TI, DV")]; reps = [("take, trail, goal):\n    \"\"\"contest.py", "take, trail, goal, path):\n    \"\"\"contest.py"), ("        if b % 12 == 11: ph = max(ph, eq)", "        if b % 12 == 11: path[(b + 1 - h0 * 12) // 12 - 1] = eq\n        if q != 0: path[-1] += 1.\n        if b % 12 == 11: ph = max(ph, eq)"),
    ("thr, lev, risk, k, take, trail, goal):\n    out = np.zeros((len(hs), 6))", "thr, lev, risk, k, take, trail, goal, P):\n    out = np.zeros((len(hs), 6))"), ("risk, k, take, trail, goal))\n    return out", "risk, k, take, trail, goal, P[a]))\n    return out")]
for a, b in reps: assert src.count(a) == 1, a; src = src.replace(a, b)
G = dict(F); exec(compile(src, "paths", "exec"), G)
def fut(risk=.65, goal=1e9, S=F["S0"], thr=1.5):
    P = np.zeros((len(starts), HRS + 1)); G["many"](starts, F["O"], F["H"], F["L"], F["C"], S, F["BASE"] & (np.sign(S) == np.sign(F["btc24"])[:, None]), F["q24"], F["DV"], F["TI"], thr, 0., risk, 1.5, 0., .5, goal, P); return P[:, :-1], P[:, -1] / (HRS * 12)
# 탈락하면 경로가 0으로 남는다. 첫 시간 전 30분은 USDT를 옮기는 시간
fp, fh = fut(); fp[:, 0] = np.where(fp[:, 0] == 0, F["START"], fp[:, 0])
print(f"[0] 지금 봇 (선물 r2-v1, 시간별 경로로 다시 계산) 보유 시간 비율 {fh.mean():.0%}"); show("지금 봇", fp)
x = F["sim"](); print("    5분 안에서 목표를 보는 원래 계산:", f"1천만 {(x[:, 0] >= 2 - 1e-9).mean() * 100:.1f}% 본전 {(x[:, 0] >= 1).mean() * 100:.0f}% 반토막 {(x[:, 0] < .5).mean() * 100:.0f}%")
OKB = lambda mv, top: (q24 >= mv) & (rank < top) & np.isfinite(v)
def sp(sig="추세24/72", thr=1.5, k=1.5, take=0., mv=5e9, top=30, b=True, sm=.5, rnd=None):
    S = SIG[sig]; OK = OKB(mv, top)
    if rnd is not None: S = np.where(OK & (S >= thr), 0, 0) + (np.random.default_rng(rnd).random(S.shape) * (S.max(1) >= thr)[:, None] + thr)
    if b: OK = OK & (btc > 0)[:, None]
    P, X = spots(starts, O, H, L, C, S.astype(np.float64), OK, DV, SL, sm, thr, k, take, HRS); return P, X
def line(nm, **q): P, X = sp(**q); show(nm, P, f"| 거래 {X[:, 0].mean():.1f} 보유 {X[:, 1].mean():.0%}"); return P, X
print("\n[1] 현물만: 신호와 문턱 (나눠 체결)")
R = {}
for s in SIG:
    for th in (1.5, 2.5): R[(s, th)] = line(f"현물 {s} {th}", sig=s, thr=th)[0]
print("\n[2] 현물만: 손절 폭, 비트코인 방향, 종목 수, 한 번에 체결")
for k in (.75, 2.5, 4.): line(f"현물 추세24/72 손절 {k}", k=k)
line("현물 추세24/72 비트코인 방향 무관", b=False); line("현물 추세24/72 거래대금 100억 이상", mv=1e10); line("현물 추세24/72 거래대금 20억 이상", mv=2e9, top=60); line("현물 추세24/72 한 번에 체결", sm=1.); line("현물 추세24/72 절반 확정", take=1.)
hold = np.array([C[s * 12:(s + HRS) * 12, 0][11::12] / O[s * 12, 0] * (1 - .0018) ** 2 for s in starts]); show("비트코인 사서 들고 있기", np.nan_to_num(hold, nan=1.)); show("현금 그대로", np.ones((len(starts), HRS)))
best = max(R, key=lambda q: np.mean([KEEP[f"현물 {q[0]} {q[1]}"][2][o][SEL].mean() for o in OPP])); print("고름 구간에서 점수가 가장 높은 현물:", best); sP = R[best]
print("\n[3] 섞기: 돈을 나눠 두 전략을 함께 (합계가 1천만원이면 멈춤)")
for f in (.25, .5, .75): show(f"현물 {f:.0%} + 선물 {1 - f:.0%}", f * sP + (1 - f) * fp); show(f"현금 {f:.0%} + 선물 {1 - f:.0%}", f + (1 - f) * fp)
print("\n[4] 선물 신호가 없는 시간에 현물 신호가 있는가")
S0 = F["S0"]; fs = (np.where(F["BASE"] & (np.sign(S0) == np.sign(F["btc24"])[:, None]), np.abs(S0), 0).max(1) >= 1.5); hrs = np.arange(120, NH - 1)
for s in SIG: g = (np.where(OKB(5e9, 30) & (btc > 0)[:, None], SIG[s], 0).max(1) >= 1.5); print(f"  {s}: 선물 신호 없는 시간 {(~fs[hrs]).mean():.0%}, 그때 현물 신호 있음 {g[hrs][~fs[hrs]].mean():.0%}")
print("\n[5] 라운드마다 확실한 이익 x%를 얹으면 (차익매매 수익이 이만큼일 때). 돈의 절반을 쓴다고 보면 두 배로 읽는다")
for a in (.002, .005, .01, .02, .03, .05): show(f"변동 없이 +{a:.1%}", np.ones((len(starts), HRS)) * (1 + a * np.arange(1, HRS + 1) / HRS))
for a in (.005, .01, .02, .05): show(f"지금 봇 + {a:.1%}", fp * (1 + a * np.arange(1, HRS + 1) / HRS))
print("\n[6] 시장 국면별 (시작 시점 비트코인 72시간 수익률과 변동)")
b72 = np.nan_to_num(r[72][:, 0])[starts - 1]; bv = np.nan_to_num(v[:, 0])[starts - 1]
for nm, m in (("비트코인 72h +3% 이상", b72 > .03), ("-3%~+3%", np.abs(b72) <= .03), ("-3% 이하", b72 < -.03), ("변동 작음(아래 1/3)", bv < np.quantile(bv, .33)), ("변동 큼(위 1/3)", bv > np.quantile(bv, .67))):
    print(f"  {nm} ({m.sum()}번)", " | ".join(f"{k}: 1천만 {(KEEP[k][0][m] >= 2 - 1e-9).mean() * 100:.0f}% 본전 {(KEEP[k][0][m] >= 1).mean() * 100:.0f}% 중간 {(np.median(KEEP[k][0][m]) - 1) * 100:+.1f}% 점수 " + "/".join(f"{KEEP[k][2][o][m].mean():.2f}" for o in OPP) for k in ("지금 봇", f"현물 {best[0]} {best[1]}", "현금 그대로")))
print("\n[7] 최종 1위 확률 (세 라운드 같은 전략)")
for k in ("지금 봇", f"현물 {best[0]} {best[1]}", "현금 그대로", "변동 없이 +1.0%", "변동 없이 +3.0%", "현물 50% + 선물 50%"): w, d, _ = KEEP[k]; print(f"  {k}", " ".join(f"{o} {champion(np.c_[w, w, d], OPP[o], ALL):.0f}%" for o in OPP))
print("\n[8] 순위 차이별 선택 (앞 라운드는 지금 봇으로 치렀다고 보고, 1위 경쟁자와의 점수 차이로 나눔). 칸은 최종 1위 확률")
RG = np.random.default_rng(8); NS = 200000; cho = ("지금 봇", "현금 50% + 선물 50%", "현금 그대로", "변동 없이 +1.0%", "변동 없이 +3.0%")
def rk(W, D):                                                        # 5명의 점수(1~5). 1%p 안이면 낙폭이 작은 쪽이 위
    s = np.ones(W.shape)
    for i in range(5):
        for j in range(5):
            if i != j: d = W[:, i] - W[:, j]; s[:, i] += np.where(np.abs(d) <= .01, D[:, i] < D[:, j], d > 0)
    return s
def draw(k, o):
    w, d, _ = KEEP[k]; t = RG.integers(0, len(w), NS); return np.stack([w[t]] + [z[0][t] for z in OPP[o]], 1), np.stack([d[t]] + [z[1][t] for z in OPP[o]], 1)
for o in OPP:
    p1, p2 = rk(*draw("지금 봇", o)), rk(*draw("지금 봇", o)); base = p1 + 2 * p2; lead = base[:, 0] - base[:, 1:].max(1); l1 = p1[:, 0] - p1[:, 1:].max(1)
    print(f"  경쟁자 {o} | 3라운드 직전")
    p3 = {k: rk(*draw(k, o)) for k in cho}
    for lo, hi in ((-13, -9), (-8, -5), (-4, -2), (-1, 1), (2, 4), (5, 9)):
        m = (lead >= lo) & (lead <= hi)
        if m.sum() < 300: continue
        out = []
        for k in cho: f = base + 3 * p3[k]; f = f + p3[k] * 1e-3; out.append(f"{k} {(f[m, 0] > f[m, 1:].max(1)).mean() * 100:.0f}")
        print(f"    차이 {lo:+d}~{hi:+d}점 ({m.mean():.0%})", " | ".join(out))
    print(f"  경쟁자 {o} | 2라운드 직전 (2와 3을 같은 방식으로)")
    q2 = {k: rk(*draw(k, o)) for k in cho}
    for x in (-4, -3, -2, -1, 1): 
        m = l1 == x
        if m.sum() < 300: continue
        out = []
        for k in cho: f = p1 + 2 * q2[k] + 3.001 * p3[k]; out.append(f"{k} {(f[m, 0] > f[m, 1:].max(1)).mean() * 100:.0f}")
        print(f"    차이 {x:+d}점 ({m.mean():.0%})", " | ".join(out))
np.savez_compressed("spot_paths.npz", fp=fp, sP=sP, starts=starts); print(f"끝 {time.time() - t00:.0f}s")
