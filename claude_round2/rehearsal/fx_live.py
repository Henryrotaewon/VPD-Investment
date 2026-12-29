"""고정 분봉 환율 창구를 실제 업비트·빗썸으로 시험한다. 봉이 끝난 뒤 몇 초에 받는지, 그 값이 나중에도 같은지, 업비트가 끊긴 척하면 증빙을 남기고 빗썸으로 가는지, 지난 분봉도 찾는지."""
import sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1]))
from core import iso
from fxdesk import MIN, Desk, start_of
from market import Gap, Live

mk = Live(); mk.now(); ok = True; got = {}
def need(x, m):
    global ok; ok &= bool(x); print(("통과 " if x else "실패 ") + m, flush=True)

d = Desk(mk, pool=ThreadPoolExecutor(1)); end = time.time() + 250; slow = 0
while time.time() < end:
    now = mk.now(); a = time.time(); d.poke(now, [now // MIN * MIN]); slow = max(slow, time.time() - a); f = d.get(now)
    if f: got[now // MIN * MIN] = f
    time.sleep(.5)
for c, f in got.items(): print(iso(c)[11:19], f["rate"], f"끝나고 {(f['received_ms'] - c) / 1000:.1f}초 뒤 받음", f["source"])
need(len(got) >= 4 and all(f["received_ms"] - c < 60_000 for c, f in list(got.items())[1:]), f"분봉 {len(got)}개, 유예 60초 안"); need(slow < .3, f"봇을 붙잡은 시간 최대 {slow * 1000:.0f}ms")
rows, _ = mk.krw_candles("upbit", max(got), False); late = {start_of(r) + MIN: float(r["trade_price"]) for r in rows}; same = [c for c in got if c in late]
need(same and all(late[c] == got[c]["rate"] for c in same), f"나중에 다시 받은 종가와 {len(same)}개 같음")

class Down(Live):
    def krw_candles(self, name, close, late):
        if name == "upbit": g = Gap("업비트가 끊긴 척"); g.outage = True; raise g
        return super().krw_candles(name, close, late)
m2 = Down(); at = m2.now(); d = Desk(m2, pool=ThreadPoolExecutor(1)); at = (at // MIN + 1) * MIN; time.sleep(max(0, (at - m2.now()) / 1000))
while not d.get(at) and m2.now() < at + MIN: d.poke(m2.now(), [at]); time.sleep(.5)
f = d.get(at); need(f and f["source"].startswith("bithumb") and len(f["upbit_outage"]) >= 3 and not d.late(at), f"빗썸으로 넘어감: {f and (f['rate'], f['received_kst'][11:19], [x['at_kst'][11:19] for x in f['upbit_outage']])}")
d = Desk(mk); old = mk.now() // MIN * MIN - 5 * 60 * MIN; d.poke(mk.now(), [old]); f = d.get(old); need(f and f["fixed_close_kst"] == iso(old) and f["candle_close_kst"] == iso(old) and d.late(old), f"다섯 시간 전 분봉도 찾고 늦게 받은 것으로 표시: {f and f['rate']}")
sys.exit(0 if ok else 1)
