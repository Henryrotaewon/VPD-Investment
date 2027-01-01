"""[6] 확인: 원화 성적이 달러보다 좋은 까닭, 일주일에 한 번만 봐도 되는가, 이자·하루 중 저점까지 넣으면, 오차는 얼마나 큰가.  python3 bt6.py data"""
import sys, numpy as np
from lib import *
import bt1
d = sys.argv[1]; X = load(d, "bn")["BTCUSDT"]; US, UO = fill(X[:, 3]), X[:, 0]; UO = np.where(np.isfinite(UO), UO, lag(US)); END = di(2027); KO, KC, LC = bt1.O, bt1.C, bt1.LC; BS = bt1.sc; UL = np.where(np.isfinite(X[:, 3]) | (np.arange(len(US)) > di(2018)), US, BS)
P9 = (5, 10, 20, 30, 60, 90, 150, 250, 360); A = {"가. 평균선 넷": lambda c: ens(c), "셋 모두 평균": lambda c: (ens(c) + ens(c, sig_mom) + ens(c, don)) / 3, "나. 공개된 논문 규칙": lambda c: ens(c, don, P9) * np.nan_to_num(np.minimum(1, .25 / vol(c, 90)))}
PP = {"앞 2018.1~2021": (di(2018), di(2022)), "뒤 2022~2026": (di(2022), END), "논문 뒤 2025.4~": (di(2025, 4), END)}
def go(W, o, c, a, b, co=.001, band=.05, carry=0.): return sim1(o, c, np.nan_to_num(W), co, band, a, b, carry)
if __name__ == "__main__":
  print("== [가] 신호와 체결을 원화(업비트), 달러(바이낸스)로 바꿔 가며. 한쪽 비용 0.10%")
  for nm, f in A.items():
      sk, su = lag(f(LC)), lag(f(UL))
      for p, (a, b) in PP.items():
          for t, W, o, c in (("원화신호 원화체결", sk, KO, KC), ("달러신호 원화체결", su, KO, KC), ("원화신호 달러체결", sk, UO, US), ("달러신호 달러체결", su, UO, US)): E, tu, n, cs = go(W, o, c, a, b); line(f"{nm} {p[:1]} {t}", E, a, tu, n, cs, np.nanmean(W[a:b]))
      print(f"   두 신호가 다른 날 {np.mean(np.abs(sk - su)[di(2022):END] > .01):.0%}")
  for t, o, c in (("원화", KO, KC), ("달러", UO, US)):
      for p, (a, b) in PP.items(): E, *_ = go(np.ones(len(c)), o, c, a, b); line(f"그냥 보유 {t} {p[:3]}", E, a)
  print("\n== [나] 달러 신호, 달러 체결에서 그냥 민 신호와 비교(1,000번), 그리고 고정 비중과의 차이 오차(60일 토막 섞기 4,000번)")
  rg = np.random.default_rng(3)
  for nm, f in A.items():
      for t, s, o, c in (("원화", lag(f(LC)), KO, KC), ("달러", lag(f(UL)), UO, US)):
          for p, (a, b) in PP.items():
              E, *_ = go(s, o, c, a, b); r = np.diff(np.log(np.r_[1, E])); W = np.nan_to_num(s); w = W[a:b].mean(); E2, *_ = go(np.full(len(c), w), o, c, a, b); r2 = np.diff(np.log(np.r_[1, E2])); sh = []
              for _ in range(1000): V = W.copy(); V[a:b] = np.roll(W[a:b], rg.integers(60, b - a - 60)); sh.append(go(V, o, c, a, b)[0][-1])
              dd = (r - r2) * 365.25; n = len(dd); ix = ((rg.integers(0, n, (4000, n // 60 + 1, 1)) + np.arange(60)) % n).reshape(4000, -1)[:, :n]; m = dd[ix].mean(1)
              print(f"  {nm} {t} {p[:4]}: 민 신호 {np.mean(np.array(sh) < E[-1]):.0%}보다 나음 | 같은 평균 비중({w:.0%}) 고정보다 해마다 {dd.mean() * 100:+.1f}%p, 90% 범위 {np.quantile(m, .05) * 100:+.1f}~{np.quantile(m, .95) * 100:+.1f}, 0 아래일 확률 {np.mean(m < 0):.1%}", flush=True)
  print("\n== [다] 일주일에 한 번만 보기(요일 일곱 가지), 원화. 해마다%/낙폭%")
  for nm, f in A.items():
      s = np.nan_to_num(lag(f(LC)))
      for p, (a, b) in PP.items():
          o_ = []
          for w in range(7): V = s.copy(); m = (np.arange(len(s)) % 7) != w; ii = np.where(m, 0, np.arange(len(s))); V = s[np.maximum.accumulate(ii)]; q = stats(go(V, KO, KC, a, b)[0], a); o_.append(f"{q['cagr'] * 100:+.0f}/{q['mdd'] * 100:.0f}")
          q = stats(go(s, KO, KC, a, b)[0], a); print(f"  {nm} {p[:4]} 매일 {q['cagr'] * 100:+.0f}/{q['mdd'] * 100:.0f} | 주 1회 " + " ".join(o_))
  print("\n== [라] 놀고 있는 원화에 이자 2%, 비용 두 배, 하루 중 저점 낙폭, 가장 나쁜 하루·한 달 (원화)")
  L = bt1.L
  for nm, f in list(A.items()) + [("그냥 보유", lambda c: np.ones(len(c)))]:
      s = np.nan_to_num(lag(f(LC)))
      for p, (a, b) in PP.items():
          E, *_ = go(s, KO, KC, a, b); Ei, *_ = go(s, KO, KC, a, b, carry=.02); E3, *_ = go(s, KO, KC, a, b, co=.002); E0 = np.r_[1., E]; r = E0[1:] / E0[:-1] - 1; lo = E0[:-1] * (1 + s[a:b] * (L[a:b] / KO[a:b] - 1)); pk = np.maximum.accumulate(E0)[:-1]; m = E0[30:] / E0[:-30] - 1
          print(f"  {nm} {p[:4]} 기본 {stats(E)['cagr'] * 100:+.1f} 이자 {stats(Ei)['cagr'] * 100:+.1f} 비용두배 {stats(E3)['cagr'] * 100:+.1f} | 낙폭 종가 {stats(E)['mdd'] * 100:.1f} 저점 {(1 - lo / pk).max() * 100:.1f} | 최악 하루 {r.min() * 100:.1f} 한 달 {m.min() * 100:.1f} | 사고판 횟수 가운데 이긴 달 비율 {np.mean(m[::30] > 0):.0%}")
