"""17차 (선물): 주최자의 현물 경험 두 가지를 본 봇(r2-v5)에 써 본다. 2027-01-02 06:05 요청. "검증된 것은 아니야. 유용할 것 같으면 한번 검증해봐"
[1] 하루 동안 시장보다 많이 빠진 코인을 롱 (다음 날 반등에 바로 팔기 / 다음 날 팔기). 나쁜 뉴스는 시세로 알 수 없어 '거래대금이 평소의 2배를 넘지 않음'을 대용으로 씀 (뉴스를 본 것이 아님).
[2] 시간대를 가려 들어가거나 나오기. 24개 시작 시각을 모두 돌려, 새벽 1시가 특별한지 본다.
지금 전략과 같은 시작점끼리 비교, 앞 60%에서 고르고 뒤 40%에서 확인. [1]은 신호를 60일 민 것으로 우연의 크기를 잰다. OKX 1년, 상장폐지 코인은 빠져 있음.
실행: habit_fut.py data"""
import sys, time
from pathlib import Path
SRC = (Path(__file__).resolve().parent / "whale_an.py").read_text(encoding="utf-8").split("import numpy as np\nD0 =")[0]
SRC = SRC.replace("S[b - dl, 8 + i] * s < 0:", "(S[b - dl, 8 + i] == 9 or S[b - dl, 8 + i] * s < 0) and (X[19] < 2 or s * (o - e) > 0) or X[20] > 0 and b - nb >= X[20] * 12:").replace("if X[19] > 0 and b % 12 == dl and b > nb and", "if b % 12 == dl and b > nb and X[19] > 0 and")
SRC = SRC.replace('"up, ur, buf, ex])")', '"up, ur, buf, ex, mh])")').replace("ex=0., thr=1.", "ex=0., mh=0., thr=1."); exec(compile(SRC, "w", "exec"))
import numpy as np
KST = (np.arange(NH) + 9) % 24; t00 = time.time(); HI = np.arange(N) // 12; CH_ = C[11::12]; VH_ = np.nansum(QV.reshape(NH, 12, J), 1)
prev = lambda X_: np.vstack([np.full((1, X_.shape[1]), np.nan), X_[:-1]])                                                  # 정각 h에는 h-1 시간봉까지 안다
LCH = np.log(CH_); r24 = prev(LCH - np.vstack([np.full((24, J), np.nan), LCH[:-24]])); dv = prev(np.where(DV > 0, DV, np.nan)); el = np.vstack([np.zeros((1, J), bool), BASE[:-1]])
mk = np.array([np.nanmedian(r24[h][el[h]]) if el[h].sum() >= 5 else np.nan for h in range(NH)]); ex = r24 - mk[:, None]; E = np.where(np.isfinite(ex), ex / dv, np.nan)
cv = np.cumsum(np.vstack([np.zeros((1, J)), VH_]), 0); v24 = np.full((NH, J), np.nan); v24[24:] = (cv[24:] - cv[:-24])[:NH - 24]; av = np.full((NH, J), np.nan); k14 = 24 * 14; av[k14 + 24:] = (cv[k14:NH - 24] - cv[:NH - 24 - k14]) / 14; VR = v24 / np.maximum(av, 1)
quiet = VR < 2; nine = KST[:, None] == 9; down = mk[:, None] < 0
full = lambda F: np.repeat(F, 12, 0)[:N].astype(np.float32)
def P_of(Q, EX=None, both=False, B_=None, fill=None):
    B_ = BASE if B_ is None else B_; c = best(Q, B_, HB, B24, True); a = c if both else best(Q, B_, HB, B24, False); z = np.zeros((N, 2)); z[:, 0] = -1
    if fill is not None: f = best(fill, B_, HB, B24, True); f[:, 1] = np.sign(f[:, 1]) * 5; a = np.where((a[:, 1:] ** 2 < 1) & (f[:, :1] >= 0), f, a); c = np.where((c[:, 1:] ** 2 < 1e-9) & (f[:, :1] >= 0), f, c)
    return np.hstack([a, c, z, z] + ([full(EX).astype(float)] if EX is not None else [np.zeros((N, J))]))
def run(it, B_=None, **q): return one(P_of(it[1], it[2], it[3], B_, it[4]), **{**it[5], **q})
w0 = run(("지금", T, None, False, None, {}))[:, 0]; print("지금: 앞", cell(w0, A), "| 뒤", cell(w0, B))
def rebound(E, sg=1):
    for x in (1., 1.5, 2., 3.):
        for vn, vf in (("", True), (", 거래대금 2배 아래", quiet)):
            for mn, mf in (("", True), (", 시장도 내린 날", down)):
                for tn, tf in (("매시", True), ("아침 9시", nine)):
                    Q = full(np.where((E < -x) & vf & mf & tf, sg * np.minimum(-E, 20), 0))
                    for en, q in (("되밀림 손절만", {}), ("24시간 뒤 팔기", dict(mh=24.)), ("손절 폭 0.25배 반등이면 바로, 아니면 24시간", dict(take=.25, mh=24.)), ("0.5배 반등, 아니면 24시간", dict(take=.5, mh=24.)), ("1배 반등, 아니면 48시간", dict(take=1., mh=48.))): yield (f"{'롱' if sg > 0 else '숏'} 단독 {x:g}배 넘게 더 빠짐{vn}{mn}, {tn} | {en}", Q, None, True, None, q)
def mixed(E):
    for x in (1., 1.5, 2., 3.):
        for vn, vf in (("", True), (", 거래대금 2배 아래", quiet)): yield (f"본 전략 자리가 없을 때만 롱, {x:g}배{vn}", T, None, False, full(np.where((E < -x) & vf, np.minimum(-E, 20), 0)), {}); yield (f"{x:g}배 넘게 더 빠진 코인은 숏 안 함{vn}", np.where((full(np.nan_to_num(E)) < -x) & full(np.broadcast_to(vf, E.shape)).astype(bool) & (T < 0), 0, T).astype(np.float32), None, False, None, {})
    z = full(np.clip(np.nan_to_num(E), -4, 4))
    for a in (-.5, -.25, .25, .5): yield (f"점수에 상대 등락 x {a:+g}", (np.sign(T) * np.maximum(abs(T) + a * np.sign(T) * z, 0)).astype(np.float32), None, False, None, {})
def sweep(gen):
    out = []
    for it in gen: x = run(it); w = x[:, 0]; d, k = goal(w) - goal(w0), dead(w) - dead(w0); out.append((d[A].mean() * 100, se(d, A), d[B].mean() * 100, se(d, B), k.mean() * 100, it[0], goal(w)[A].mean() * 100, goal(w)[B].mean() * 100, x[:, 1].mean(), it))
    return out
def summ(t, r): p = [x for x in r if x[0] > 2 * x[1]]; print(f"{t}: {len(r)}가지 | 앞에서 오차 2배 넘게 오름 {len(p)}, 그중 뒤에서도 2배 넘게 {len([x for x in p if x[2] > 2 * x[3]])} | 두 기간 모두 오차 1배 넘게 {len([x for x in r if x[0] > x[1] and x[2] > x[3]])} | 평균 {np.mean([x[0] for x in r]):+.1f} / {np.mean([x[2] for x in r]):+.1f}", flush=True)
fm = lambda x: f"  {x[5]:70s} 1천만 {x[6]:4.1f} / {x[7]:4.1f} | 차이 앞 {x[0]:+5.1f}±{x[1]:.1f} 뒤 {x[2]:+5.1f}±{x[3]:.1f} 탈락 {x[4]:+5.1f} 거래 {x[8]:.1f}"
# 사건으로 보기: 시장보다 많이 빠진 뒤 24시간
O1 = O[::12]; H24 = np.full((NH, J), np.nan); R1 = np.full((NH, J), np.nan); R1[:-24] = np.log(O1[24:] / O1[:-24]); hh = np.nanmax(H.reshape(NH, 12, J), 1); H24[:-24] = np.nanmax(np.stack([hh[i:NH - 24 + i] for i in range(24)]), 0) / O1[:-24] - 1; CUTH = int(NH * .6); mR = np.array([np.nanmean(R1[h][el[h]]) if el[h].any() else np.nan for h in range(NH)])
print("\n[1-가] 아침 9시에 본 코인들의 다음 24시간 (비용 빼기 전, %). 시장 = 같은 시각 들 수 있는 코인의 평균. 오차는 날짜 단위")
for x in (-99, 1., 1.5, 2., 3.):
    for vn, vf in (("", True), ("거래대금 2배 아래", quiet)):
        m = el & (E < -x if x > 0 else np.isfinite(E)) & vf & nine & np.isfinite(R1); s = []
        for p in (slice(0, CUTH), slice(CUTH, NH)):
            dd = [(R1[h][m[h]].mean(), (R1[h][m[h]] - mR[h]).mean(), m[h].sum()) for h in range(*p.indices(NH)) if m[h].any()]; d = np.array(dd)
            s.append(f"{int(d[:, 2].sum()):4d}번 {d[:, 0].mean() * 100:+.2f}±{d[:, 0].std() / len(d) ** .5 * 100:.2f} 시장보다 {d[:, 1].mean() * 100:+.2f}±{d[:, 1].std() / len(d) ** .5 * 100:.2f} 3% 넘게 반등한 적 {(H24[p][m[p]] > .03).mean() * 100:.0f}%" if len(d) > 4 else "적음")
        print(f"  {'모든 코인' if x < 0 else f'{x:g}배 넘게 더 빠짐'} {vn:16s} 앞 {s[0]} | 뒤 {s[1]}")
a1, m1 = sweep(rebound(E)), sweep(mixed(E)); print("\n[1-나] 봇에 쓰기"); summ("급락 반등 롱 단독", a1); summ("본 전략에 섞기", m1); summ("반대로, 더 빠진 코인 숏", sweep(rebound(E, -1)))
E0 = np.roll(E, 60 * 24, 0); summ("60일 민 신호, 단독", sweep(rebound(E0))); summ("60일 민 신호, 섞기", sweep(mixed(E0)))
print("단독 앞 기간 상위 8"); [print(fm(x)) for x in sorted(a1, key=lambda x: -x[0])[:8]]; print("섞기 전부"); [print(fm(x)) for x in sorted(m1, key=lambda x: -x[0])]
best_ = sorted(a1 + m1, key=lambda x: -min(x[0] / max(x[1], .1), x[2] / max(x[3], .1)))[:3]; print("두 기간이 고른 셋을 비용 두 배, 80% 얇음에서"); day_ = np.arange(NH) // 24; th = np.random.default_rng(1).random((day_[-1] + 1, J)) < .8; th[:, MAJ] = False; B8 = BASE & ~th[day_]; now_ = ("지금", T, None, False, None, {})
for x in best_:
    print(fm(x))
    for nm, q, B_ in (("비용 두 배", dict(cost=2), None), ("80% 얇음", {}, B8)): d = goal(run(x[9], B_, **q)[:, 0]) - goal(run(now_, B_, **q)[:, 0]); print(f"      {nm} 앞 {d[A].mean() * 100:+.1f}±{se(d, A):.1f} 뒤 {d[B].mean() * 100:+.1f}±{se(d, B):.1f}")
# [2] 시간대
kb = KST[HI]
def win(s, n): return ((kb - s) % 24) < n
def timing():
    for s in range(24): yield (f"들어가기 {s:02d}시부터 8시간만", np.where(win(s, 8)[:, None], T, 0).astype(np.float32), None, False, None, {})
    for s in range(24): yield (f"들어가기 {s:02d}시부터 8시간은 빼고", np.where(win(s, 8)[:, None], 0, T).astype(np.float32), None, False, None, {})
    for nm, v, q in (("이익이면 나오기", 9, dict(ex=2.)), ("무조건 나오기", 9, dict(ex=1.)), ("롱이 이익이면 나오기", -1, dict(ex=2.))):
        for s in range(24): yield (f"매일 {s:02d}시에 {nm}", T, np.where(KST[:, None] == s, v, 0) * np.ones((1, J)), False, None, q)
t_ = sweep(timing()); print("\n[2] 시간대를 가리기 (한국 시각)"); summ("시간대", t_)
for a, nm in ((0, "8시간만 들어가기"), (24, "8시간은 빼기"), (48, "그 시각에 이익이면 나오기"), (72, "그 시각에 무조건 나오기"), (96, "그 시각에 롱이 이익이면 나오기")):
    g = t_[a:a + 24]; f_ = np.array([x[0] for x in g]); l_ = np.array([x[2] for x in g]); print(f"  {nm}: 앞·뒤 상관 {np.corrcoef(f_, l_)[0, 1]:+.2f} | 시작 시각별 차이(앞/뒤) " + " ".join(f"{s:02d}시 {f_[s]:+.1f}/{l_[s]:+.1f}" for s in range(24)))
print("앞 기간 상위 8"); [print(fm(x)) for x in sorted(t_, key=lambda x: -x[0])[:8]]
q_ = [x for x in t_ if x[0] > x[1] and x[2] > x[3]]; print("두 기간 모두 오차 1배 넘게", len(q_)); [print(fm(x)) for x in q_]
print(f"{time.time() - t00:.0f}s")
