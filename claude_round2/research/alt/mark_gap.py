"""끊긴 정각을 1분봉 종가로 메운 값이 실제 호가로 닫은 값과 얼마나 다른지, 그리고 보류를 낙폭에서 빼면 낙폭이 얼마나 달라지는지."""
import json, sys, time
from pathlib import Path
import numpy as np
H = Path(__file__).resolve().parents[2]; sys.path.insert(0, str(H))
from core import Book
from market import Live
import strategy as S
mk = Live(); CFG = json.loads((H / "settings.json").read_text(encoding="utf-8")); names = [n for n, v in mk.volumes() if v >= 2e7 and n.split("-")[0] not in S.STABLE][:20]; N = 3500 * 7; got = []; end = time.time() + 20 * 60; seen = set()
while time.time() < end:
    m = int(mk.now() // 60_000)
    if m in seen or mk.now() % 60_000 > 8000: time.sleep(.2); continue
    seen.add(m)
    for n in names[m % 2::2]:
        try: q = mk.book(n)
        except Exception as e: continue
        b = Book(CFG)
        for side, k in (("sell", "bids"), ("buy", "asks")):
            qty = N / q[k][0][0]; g, px, _ = b.walk(q, side, qty)
            if not px: continue
            px = (g * px + (qty - g) * q[k][-1][0]) / qty; got.append((n, m * 60_000, side, px, q["recv"] - m * 60_000))
time.sleep(5); D = {}
for n in names:
    try: D[n] = {r[0] + 60_000: r[4] for r in mk.candles(n, "1m", limit=60)}
    except Exception as e: print(n, e)
d = np.array([((D[n][t] / px - 1) if s == "sell" else (1 - D[n][t] / px), late) for n, t, s, px, late in got if t in D.get(n, {})]); x = d[:, 0] * 100      # +면 봉으로 메운 값이 실제보다 좋게 나옴
print(f"[1] 실제 호가 {len(x)}건 (종목 {len(names)}개, 분 {len(seen)}개, 정각 뒤 {np.median(d[:, 1]) / 1000:.1f}초에 받음, 24,500 USDT를 잔량의 10%로 닫을 때)")
print("  봉으로 메운 가격이 좋게 나온 폭 %: 평균 {:.3f} 중간 {:.3f} 10/90% {:.3f}/{:.3f} 절댓값 최대 {:.3f}".format(x.mean(), np.median(x), *np.quantile(x, [.1, .9]), np.abs(x).max())); y = x * 7; print("  7배일 때 평가금액 %p: 평균 {:.2f} 중간 {:.2f} 10/90% {:.2f}/{:.2f} 최대 {:.2f}".format(y.mean(), np.median(y), *np.quantile(y, [.1, .9]), np.abs(y).max()))
root = sys.argv[1]; src = (H / "research" / "alt" / "spot.py").read_text(encoding="utf-8").split('print("\\n[1] 현물만')[0]; G = {"__name__": "g", "__file__": str(H / "research" / "alt" / "spot.py")}; sys.argv = ["spot.py", root]; exec(compile(src, "spot", "exec"), G)
P = G["fp"]; w, full = G["finish"](P); hit = P >= 2; last = np.where(hit.any(1), hit.argmax(1), P.shape[1] - 1); rng = np.random.default_rng(3); T = P.shape[1]
def mdd(keep):
    Q = np.where(np.arange(T)[None] > last[:, None], np.take_along_axis(P, last[:, None], 1), P); Q = np.minimum(Q, 2.); Q = np.where(keep, Q, np.nan); pk = np.fmax.accumulate(np.hstack([np.ones((len(P), 1)), Q]), 1); return np.nanmax(1 - np.hstack([np.ones((len(P), 1)), Q]) / pk, 1)
a0 = mdd(np.ones(P.shape, bool)); print(f"\n[2] 라운드 {len(P)}개의 시간별 경로, 정각만 센 최대 낙폭 중간값 {np.median(a0) * 100:.1f}%")
def show(lab, mk_keep):
    r = np.concatenate([(a0 - mdd(mk_keep())) * 100 for _ in range(10)]); print(f"  {lab}: 낙폭이 작아진 라운드 {(r > .005).mean():.0%}, 줄어든 폭 평균 {r.mean():.2f}%p 90% {np.quantile(r, .9):.2f} 99% {np.quantile(r, .99):.2f} 최대 {r.max():.1f}, 1%p 넘게 줄어든 라운드 {(r > 1).mean():.1%}")
for k in (1, 2, 5, 10, 20):
    def f(k=k): z = np.ones(P.shape, bool); i = np.argsort(rng.random((len(P), T - 1)), 1)[:, :k]; np.put_along_axis(z, i, False, 1); return z
    show(f"정각 {k}개를 아무 데서나 빼면", f)
for k in (3, 6, 12):
    def f(k=k): z = np.ones(P.shape, bool); s = rng.integers(0, T - 1 - k, len(P)); i = s[:, None] + np.arange(k); np.put_along_axis(z, i, False, 1); return z
    show(f"이어진 {k}시간을 빼면", f)
