"""모의 봇 시험. python3 test_paper.py [data]  (data가 있으면 진짜 업비트 일봉에서 시험 계산과 봇 계산이 같은지도 본다)"""
import json, sys, numpy as np, paper
U = [dict(ask_price=101, ask_size=5, bid_price=99, bid_size=5), dict(ask_price=102, ask_size=100, bid_price=98, bid_size=100)]; S = dict(fee=.0005, stop_at=.2, mark_fall=.3)
q, k = paper.walk(U, 101 * 5 + 102, True); assert abs(q - 6) < 1e-9 and abs(k - 607) < 1e-9
q, k = paper.walk(U, 6, False); assert abs(k - (99 * 5 + 98)) < 1e-9
try: paper.walk(U, 1e9, True); assert 0
except SystemExit: pass
big = [dict(ask_price=100.1, ask_size=1e9, bid_price=100., bid_size=1e9)]; a = dict(krw=1e7, btc=0., peak=1e7, stopped=False)
r = paper.step(a, 1., .4, big, S); assert r["한일"] == "삼" and abs(a["btc"] * 100 / 4e6 - 1) < .002 and abs(a["krw"] - (1e7 - 4e6 * 1.0005)) < 5; assert abs(r["평가금액"] - (1e7 - 4e6 * (.0005 + .001))) < 20
assert paper.step(a, 1., .4, big, S)["한일"] == "그대로"
r = paper.step(a, .5, .4, big, S); assert r["한일"] == "팖" and abs(a["btc"] * 100 / 2e6 - 1) < .01
r = paper.step(a, 0., .4, big, S); assert a["btc"] == 0 and r["한일"] == "팖"
a = dict(krw=1e6, btc=1e5, peak=1.1e7, stopped=False); low = [dict(ask_price=70.1, ask_size=1e9, bid_price=70., bid_size=1e9)]; r = paper.step(a, 1., 1., low, S); assert a["stopped"] and a["btc"] == 0 and "멈춤" in r["한일"]; assert paper.step(a, 1., 1., low, S)["목표"] == 0
a = dict(krw=1e7, btc=0., peak=1e7, stopped=False); paper.step(a, 1., 1., big, S); assert a["krw"] >= -1e-6
R = json.load(open(paper.HERE + "/settings.json")); assert R["stop_at"] is None and R["size"] == dict(A=1., B=1., HOLD=1.) and R["mark_fall"] == .3
a = dict(krw=0., btc=1e5, peak=1e7, stopped=False); z = [dict(ask_price=60.1, ask_size=1e9, bid_price=60., bid_size=1e9)]; r = paper.step(a, 1., 1., z, R); assert not a["stopped"] and a["btc"] == 1e5 and r["한도넘음"] == "예" and r["한일"] == "그대로"   # 40% 줄어도 멈추지 않고 표시만
a = dict(krw=1e7, btc=0., peak=1e7, stopped=False); r = paper.step(a, 1., 1., big, R); assert r["한일"] == "삼" and 0 <= a["krw"] < 1 and r["한도넘음"] == ""
print("봇 시험 통과")
if len(sys.argv) > 1:
    import lib, bt1; from bt6 import A; c = bt1.C[bt1.a0:]; full = {"A": A["가. 평균선 넷"](bt1.LC), "B": A["나. 공개된 논문 규칙"](bt1.LC)}; bad = 0; n = 0
    for e in range(len(c) - 2000, len(c), 7):
        t, _ = paper.targets(list(c[e + 1 - 1100:e + 1]))
        for k in "AB": n += 1; bad += abs(t[k] - full[k][bt1.a0 + e]) > 1e-9
    print(f"진짜 일봉에서 시험과 봇의 목표 비중 비교: {n}번 중 다른 것 {bad}"); assert bad == 0
