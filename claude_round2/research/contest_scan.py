"""지금 들고 있는 코인과 다른 코인의 점수를 봇의 진입 기준 그대로 견준다. 시세만 읽고 거래하지 않는다. 실행: contest_scan.py (자료 폴더는 쓰지 않음)"""
import json, sys, time, math
from pathlib import Path
H = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(H)); import market as MK, strategy as S
p = S.params(json.loads((H / "settings.json").read_text(encoding="utf-8"))); mk = MK.Live(); mk.now(); HOLD, EQ = "WLD-USDT-SWAP", 6000.
names = [n for n, v in mk.volumes() if v >= p["min_volume"] and n.split("-")[0] not in S.STABLE][:p["universe"]]; hours = {}
for n in dict.fromkeys(["BTC-USDT-SWAP", HOLD] + names):
    r = mk.candles(n, "1H", limit=p["slow"] + 5); hours[n] = r; time.sleep(.1)
b = hours["BTC-USDT-SWAP"]; btc = math.log(b[-1][4] / b[-25][4]); print(time.strftime("%F %H:%M UTC", time.gmtime()), f"BTC 24시간 {btc * 100:+.2f}%", "후보", len(names), "WLD 20위 안:", HOLD in names)
for n, r in sorted(hours.items(), key=lambda x: -abs(S.signal(x[1], p)[0])):
    z, dv = S.signal(r, p); c = [x[4] for x in r]; v = (dv or 0) / 24 ** .5; f, g = (math.log(c[-1] / c[-1 - k]) / (v * k ** .5) if v else 0 for k in (24, 72)); bad = []
    st = S.stop_width(dv, p) if dv else 0; lev = .9 / (st + .004)
    try:
        q = mk.book(n)
        for k in ("bids", "asks"):
            top = q[k][0][0]; left = EQ * lev / top; cash = got = 0.
            for px, sz in [(x[0], x[1]) for x in q[k]]:
                a = min(left - got, sz * .1); got += a; cash += a * px
                if got >= left * (1 - 1e-9): break
            bad.append(abs(cash / got / top - 1) if got >= left * (1 - 1e-9) else 1.)
    except Exception as e: bad = [repr(e)[:40]]
    print(f"{n[:-10]:8s} 점수 {z:+.2f} (24h {f:+.2f} 72h {g:+.2f}) 손절폭 {st:.3f} 배율 {lev:.1f} BTC방향 {'같음' if z * btc > 0 else '다름'} 밀림 {bad} {'<- 들고 있음' if n == HOLD else ''}")
