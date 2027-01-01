"""지금 상위 20개 코인 중 봇의 얇은 호가 기준(잔량 10%로 전체를 닫을 때 평균 0.5% 안)을 통과하는 것이 몇 개인지, 크기를 줄이면 얼마부터 통과하는지. 봇의 계산을 그대로 쓴다."""
import json, sys, time
from pathlib import Path
R = Path(__file__).parents[2]; sys.path.insert(0, str(R))
import strategy as S
from market import Live
import market, core
mk = Live(); p = S.params(json.loads((R / "settings.json").read_text())); eq = 3697.
def walk(lv, n):
    left, cash = n, 0.
    for px, q, *_ in lv:
        k = min(left, q * .1); cash += k * px; left -= k
        if left <= 1e-12: return cash / n
    return None
for rnd in range(3):
    names = [n for n, v in mk.volumes() if v >= p["min_volume"] and n.split("-")[0] not in S.STABLE][:p["universe"]]; vols = dict(mk.volumes()); hours = {n: mk.candles(n, "1H", limit=77) for n in dict.fromkeys(["BTC-USDT-SWAP"] + names)}; b = hours["BTC-USDT-SWAP"]; print("\n시각", time.strftime("%H:%M:%S", time.gmtime(time.time() + 32400)), "BTC 24h %.2f%%" % ((b[-1][4] / b[-25][4] - 1) * 100))
    for n in names:
        try:
            z, dv = S.signal([r for r in hours[n]], p); q = mk.book(n); top = q["asks"][0][0]; ti = mk.tiers(n, top)[0]; own = mk.own_limit(n, ti, top); cap = lambda x: core.Book.tier(own, x)[0]
            lev = S.leverage(S.stop_width(dv, p), cap(0), p); lev = S.leverage(S.stop_width(dv, p), cap(eq * lev / top), p); ok = {}
            for f in (1, .5, .25, .1):
                imp = []
                for k in ("bids", "asks"): t = q[k][0][0]; a = walk(q[k], eq * lev * f / t); imp.append(abs(a / t - 1) * 100 if a else 99)
                ok[f] = round(max(imp), 3)
            print(f"  {n[:-10]:10s} 거래대금 {vols[n] / 1e6:6.0f}백만 최대배율 {cap(0):5.1f} 점수 {z:+.2f} 배율 {lev:5.2f} 밀림%(크기 1,1/2,1/4,1/10) {list(ok.values())} {'통과' if ok[1] <= .5 else '얇음'}")
        except Exception as e: print("  ", n, type(e).__name__, str(e)[:80])
    time.sleep(40)
