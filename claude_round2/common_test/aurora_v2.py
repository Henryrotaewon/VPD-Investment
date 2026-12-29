"""오로라가 공개한 공통 시험 v2 후보(17사례, 미확정)를 Claude의 계산기로 돌려 본다. 공식 공통 시험이 아니다. python3 common_test/aurora_v2.py 후보파일.json"""
import json, sys, tempfile
from pathlib import Path
H = Path(__file__).parent; sys.path.insert(0, str(H.parent)); sys.path.insert(0, str(H.parent / "tests"))
import audit
from bot import Bot
from core import Book, Reject, iso, ms, quote
from fxdesk import MIN, Desk

S = json.loads((H.parent / "settings.json").read_text(encoding="utf-8")); S = dict(S, fees=dict(S["fees"], bithumb=dict(spot=.0025)), start_krw=5_000_000)


def spot(c, T):
    b = Book(S); b.deposit(T - 9000, "upbit", "KRW", 5e6, "후보 시험"); bad, moved = [], {}
    bk = {k: quote(x["venue"], "BTC", [(float(x["bid"]), float(x["depth"]))], [(float(x["ask"]), float(x["depth"]))], T + x["ts"] * 1000, T + x["receipt"] * 1000, k) for k, x in c["books"].items()}
    for i, a in enumerate(c["actions"], 1):
        t = T + a["at"] * 1000; row = None; no = False
        try:
            if a["op"] == "spot": row = b.spot(t, bk[a["book"]], a["side"], float(a["qty"]), "KRW", T + a["signal"] * 1000, "후보", partial=False)
            elif a["op"] == "pair":
                for q in (bk[a["left"]], bk[a["right"]]): b.usable(q, t, T + a["signal"] * 1000, True)
                b.pair(t, bk[a["left"]], bk[a["right"]], lambda: dict(qty=0), lambda: dict(qty=0))
            elif a["op"] == "transfer":
                b.transfer(t, a["src"], a["dest"], a["asset"], float(a["qty"]) - float(a["fee"]), float(a["fee"]), (a["arrival"] - a["at"]) / 60, a["enabled"])
            elif a["op"] == "arrival":
                n = len(b.s["transit"]); b.settle(t); no = len(b.s["transit"]) == n
        except Reject: no = True
        if no != a.get("blocked", False): bad.append(f"{i}번째 {a['op']}: {'거절' if no else '체결'}, 후보의 기대는 {'거절' if a.get('blocked') else '체결'}")
        if row and "gross" in a and (abs(row["qty"] * row["price"] - float(a["gross"])) > 1e-6 or abs(row["fee"] + row["extra_cost"] - float(a["cost"])) > 1e-6): bad.append(f"{i}번째 금액이나 비용이 다름")
        if "locked" in a and abs(sum(x["amount"] for x in b.s["transit"]) - float(a["locked"])) > 1e-9: bad.append(f"{i}번째 잠긴 수량이 다름")
    for k, x in c["expected_balances"].items():
        v, s = k.split("/"); u = 1 if s == "KRW" else 1e5
        if abs(b.bal(v, s) - float(x)) * u > 1: bad.append(f"{k} {b.bal(v, s):.8g}, 후보의 기대는 {x}")
    return bad


def deriv(c, T):
    k = "binance|X"; tiers = [[1e9, float(c.get("max_leverage", 50)), float(c.get("mmr", .005))]]; b = Book(S); q = lambda p: quote("binance", "X", [(p * (1 - 1e-12), 1e9)], [(p, 1e9)], T, T, 1)
    if c["op"] == "contracts":
        b.deposit(T, "binance", "USDT", 1e6, "후보"); r = b.swap(T, q(100.), "buy", float(c["requested"]), T - 1, "후보", tiers=tiers, tiers_ms=T, lev=float(c["leverage"]), step=float(c["unit"]) * float(c["lot"])); return [] if abs(r["qty"] - float(c["expected_quantity"])) < 1e-9 else [f"수량 {r['qty']}"]
    if c["op"] == "funding":
        b.deposit(T, "binance", "USDT", 100., "후보"); b.funding(T, k, c["side"] * float(c["qty"]), float(c["mark"]), float(c["realized_rate"]), T); d = b.bal("binance", "USDT") - 100; return [] if abs(d - float(c["expected_usdt"])) < 1e-9 and abs(d * float(c["fx"]) - float(c["expected_krw"])) < 1 else [f"펀딩비 {d}"]
    b.deposit(T, "binance", "USDT", float(c["margin"]) + float(c["accrued_funding"]), "후보"); b.s["pos"][k] = dict(venue="binance", symbol="X", qty=c["side"] * float(c["qty"]), entry=float(c["entry"]), lev=10, tiers=tiers, source="okx", opened=T)
    hit = bool(b.liquidate_if_needed(T, "binance", {k: float(c["mark"])}, "후보")); bad = [] if hit == c["expected_trigger"] else [f"청산 {hit}"]
    if hit:
        krw = 5e6 - (float(c["margin"]) + float(c["entry_cost_usdt"])) * float(c["fx"]) + b.bal("binance", "USDT") * float(c["fx"])
        if abs(krw - float(c["expected_cash_krw"])) > 1: bad.append(f"원화 {krw}")
    return bad


def mdd(c, T):
    import test_bot as T_; got = {}
    for x in c["competitors"]:
        with tempfile.TemporaryDirectory() as d:
            mk = T_.Fake(); mk.t = T; b = Bot(dict(T_.CFG, clarify=S["clarify"]), mk, d, True, sleep=mk.sleep); b.start(T, T + c["duration_hours"] * 3_600_000); pts = [(T + h * 3_600_000, "매시 정각", x["hourly_overrides"].get(str(h), "5000000")) for h in range(1, c["duration_hours"])]
            pts += [(T + 81_000_000, "07:30", x["daily_nav"]), (T + c["duration_hours"] * 3_600_000, "라운드 종료", x["end_nav"])]
            for t, name, v in sorted(pts): mk.t = t + 3000; b.desk.poke(mk.t, [t]); b.point(name, float(v), mk.t, b.fx_of(t), t)
            got[x["name"]] = (float(x["end_nav"]) / 5e6 * 100, b.m["mdd"] * 100, float(x["expected_mdd"]))
    bad = [f"{n} 낙폭 {g[1]}" for n, g in got.items() if abs(g[1] - g[2]) > 1e-9]; a, z = got.values(); order = sorted(got, key=lambda n: got[n][1]) if abs(a[0] - z[0]) <= 1 else sorted(got, key=lambda n: -got[n][0])
    return bad + ([] if order == c["expected_order"] else [f"순서 {order}"])


def fx(c, T):
    """받은 답을 그대로 창구에 넣는다. 첫 요청이 실패한 뒤 곧바로 다른 거래소로 가는 후보의 순서는 우리 기준(10초 넘게 3번)과 다르다."""
    class Mk:
        def now(self): return self.t
    mk = Mk(); d = Desk(mk); x = c["primary"]; mk.t = T + x["received_ms"]; p = x
    if x["status"] == 200:
        s = T + x["candle_start_ms"]; row = dict(candle_date_time_utc=iso(s - 9 * 3_600_000)[:19], trade_price=float(x["rate"])); d.take(T, "upbit", ([row], mk.t))
    else: d.note(T, "upbit", mk.t, f"HTTP {x['status']}", x["status"] >= 500)
    f = d.get(T); rate = f["rate"] if f and not d.late(T) else None; want = float(c["expected_rate"]) if "expected_rate" in c else None
    return [] if rate == want else [f"환율 {rate}, 후보의 기대는 {want}" + (" (업비트 실패 한 번으로 빗썸을 쓰는 사례)" if c.get("fallback") else "")]


if __name__ == "__main__":
    d = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")); T = ms(d["base_time"]); n = bad = 0
    for k, f in (("spot_cases", spot), ("derivative_cases", deriv), ("mdd_cases", mdd), ("fx_cases", fx)):
        for c in d[k]: r = f(c, T); n += 1; bad += bool(r); print("같음" if not r else "다름", c["id"], *r)
    print(f"{n}사례 중 {n - bad}개 같음 ({d['version']}, {d['status']})")
