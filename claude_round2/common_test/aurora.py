"""공식 공통 시험(오로라 v3 간소화 13사례, 주최자가 2026-12-29 23:01 KST에 확정)을 Claude의 계산기로 독립 실행한다. 합격 판정은 주최자와 다른 참가자가 한다.

  python3 common_test/aurora.py 시험파일.json [--save 결과.json] [--commit 코드커밋]

같은 계산기를 두 번 돌린다. '공통 계산'은 매매원칙 글자 그대로, '우리 봇'은 settings.json의 own_limits(더 엄격한 거절)를 켠 실제 봇의 설정이다.
사례 이름이나 기대값을 보고 계산을 바꾸는 곳은 없다. 기대값은 다 계산한 뒤 비교할 때만 쓴다.
"""
import argparse, hashlib, json, sys, tempfile
from pathlib import Path
H = Path(__file__).parent; sys.path.insert(0, str(H.parent)); sys.path.insert(0, str(H.parent / "tests"))
import audit
from bot import Bot
from core import Book, Reject, iso, ms, quote
from fxdesk import GRACE, Desk
from market import Gap

OFFICIAL = "40b4bf284f9ccf9c48bac33d5aed4c4ed9c323478c5dfa24d64ca744efd5fc33"      # 확정된 시험 파일의 SHA256
S = json.loads((H.parent / "settings.json").read_text(encoding="utf-8")); S = dict(S, fees=dict(S["fees"], bithumb=dict(spot=.0025)), start_krw=5_000_000); OWN = S["own_limits"]; COMMON = dict(reuse_needs_size_change=False, fx_outage_failures=1, fx_outage_ms=0)
now = lambda b: {f"{v}/{a}": x for v, y in b.s["bal"].items() for a, x in y.items()}


def spot(c, T):
    b = Book(S); b.deposit(T - 9000, "upbit", "KRW", 5e6, "공통 시험"); bad, steps = [], []
    bk = {k: quote(x["venue"], "BTC", [(float(x["bid"]), float(x["depth"]))], [(float(x["ask"]), float(x["depth"]))], T + x["ts"] * 1000, T + x["receipt"] * 1000, k) for k, x in c["books"].items()}
    for i, a in enumerate(c["actions"], 1):
        t = T + a["at"] * 1000; row = None; no = False
        try:
            if a["op"] == "spot": row = b.spot(t, bk[a["book"]], a["side"], float(a["qty"]), "KRW", T + a["signal"] * 1000, "공통 시험", partial=False)
            elif a["op"] == "pair":
                for q in (bk[a["left"]], bk[a["right"]]): b.usable(q, t, T + a["signal"] * 1000, True)
                b.pair(t, bk[a["left"]], bk[a["right"]], lambda: dict(qty=0), lambda: dict(qty=0))
            elif a["op"] == "transfer":
                b.transfer(t, a["src"], a["dest"], a["asset"], float(a["qty"]) - float(a["fee"]), float(a["fee"]), (a["arrival"] - a["at"]) / 60, a["enabled"])
            elif a["op"] == "arrival":
                n = len(b.s["transit"]); b.settle(t); no = len(b.s["transit"]) == n
        except Reject: no = True
        steps.append(dict(op=a["op"], result="거절" if no else "체결", **(dict(gross=row["qty"] * row["price"], cost=row["fee"] + row["extra_cost"]) if row else {})))
        if no != a.get("blocked", False): bad.append(f"{i}번째 {a['op']}: {'거절' if no else '체결'}, 시험의 기대는 {'거절' if a.get('blocked') else '체결'}")
        if row and "gross" in a and (abs(row["qty"] * row["price"] - float(a["gross"])) > 1e-6 or abs(row["fee"] + row["extra_cost"] - float(a["cost"])) > 1e-6): bad.append(f"{i}번째 금액이나 비용이 다름")
        if "locked" in a and abs(sum(x["amount"] for x in b.s["transit"]) - float(a["locked"])) > 1e-9: bad.append(f"{i}번째 잠긴 수량이 다름")
    for k, x in c["expected_balances"].items():
        v, s = k.split("/"); u = 1 if s == "KRW" else 1e5
        if abs(b.bal(v, s) - float(x)) * u > 1: bad.append(f"{k} {b.bal(v, s):.8g}, 시험의 기대는 {x}")
    cash = b.bal("upbit", "KRW") + b.bal("bithumb", "KRW")
    if "expected_final_cash_krw" in c and abs(cash - float(c["expected_final_cash_krw"])) > 1: bad.append(f"원화 합계 {cash}, 시험의 기대는 {c['expected_final_cash_krw']}")
    return bad, dict(steps=steps, balances=now(b), final_cash_krw=round(cash))


def deriv(c, T):
    k = "binance|X"; tiers = [[1e9, float(c.get("max_leverage", 50)), float(c.get("mmr", .005))]]; b = Book(S); q = lambda p: quote("binance", "X", [(p * (1 - 1e-12), 1e9)], [(p, 1e9)], T, T, 1)
    if c["op"] == "contracts":
        b.deposit(T, "binance", "USDT", 1e6, "공통 시험"); r = b.swap(T, q(100.), "buy", float(c["requested"]), T - 1, "공통 시험", tiers=tiers, tiers_ms=T, lev=float(c["leverage"]), step=float(c["unit"]) * float(c["lot"])); return [] if abs(r["qty"] - float(c["expected_quantity"])) < 1e-9 else [f"수량 {r['qty']}"], dict(quantity=r["qty"])
    if c["op"] == "funding":
        b.deposit(T, "binance", "USDT", 100., "공통 시험"); b.funding(T, k, c["side"] * float(c["qty"]), float(c["mark"]), float(c["realized_rate"]), T); d = b.bal("binance", "USDT") - 100; return [] if abs(d - float(c["expected_usdt"])) < 1e-9 and abs(d * float(c["fx"]) - float(c["expected_krw"])) < 1 else [f"펀딩비 {d}"], dict(usdt=round(d, 10), krw=round(d * float(c["fx"])))
    b.deposit(T, "binance", "USDT", float(c["margin"]) + float(c["accrued_funding"]), "공통 시험"); b.s["pos"][k] = dict(venue="binance", symbol="X", qty=c["side"] * float(c["qty"]), entry=float(c["entry"]), lev=10, tiers=tiers, source="okx", opened=T)
    row = b.liquidate_if_needed(T, "binance", {k: float(c["mark"])}, "공통 시험"); hit = bool(row); got = dict(liquidated=hit, **(dict(equity_usdt=row["equity_usdt"], maintenance_usdt=row["maintenance_usdt"], lost_usdt=row["lost_usdt"]) if row else {})); bad = [] if hit == c["expected_trigger"] else [f"청산 {hit}"]
    if hit:
        krw = 5e6 - (float(c["margin"]) + float(c["entry_cost_usdt"])) * float(c["fx"]) + b.bal("binance", "USDT") * float(c["fx"])
        if abs(krw - float(c["expected_cash_krw"])) > 1: bad.append(f"원화 {krw}")
        got["final_cash_krw"] = round(krw)
    return bad, got


def mdd(c, T):
    import test_bot as T_; got = {}
    for x in c["competitors"]:
        with tempfile.TemporaryDirectory() as d:
            mk = T_.Fake(); mk.t = T; b = Bot(dict(T_.CFG, clarify=S["clarify"]), mk, d, True, sleep=mk.sleep); b.start(T, T + c["duration_hours"] * 3_600_000); pts = [(T + h * 3_600_000, "매시 정각", x["hourly_overrides"].get(str(h), "5000000")) for h in range(1, c["duration_hours"])]
            pts += [(T + 81_000_000, "07:30", x["daily_nav"]), (T + c["duration_hours"] * 3_600_000, "라운드 종료", x["end_nav"])]
            for t, name, v in sorted(pts): mk.t = t + 3000; b.desk.poke(mk.t, [t]); b.point(name, float(v), mk.t, b.fx_of(t), t)
            got[x["name"]] = (float(x["end_nav"]) / 5e6 * 100, b.m["mdd"] * 100, float(x["expected_mdd"]))
    bad = [f"{n} 낙폭 {g[1]}" for n, g in got.items() if abs(g[1] - g[2]) > 1e-9]; a, z = got.values(); order = sorted(got, key=lambda n: got[n][1]) if abs(a[0] - z[0]) <= 1 else sorted(got, key=lambda n: -got[n][0])
    return bad + ([] if order == c["expected_order"] else [f"순서 {order}"]), dict(return_pct={n: g[0] for n, g in got.items()}, mdd_pct={n: g[1] for n, g in got.items()}, order=order)


def fx(c, T):
    """적힌 답을 내는 가짜 거래소를 두고 환율 창구(fxdesk)를 봇과 똑같이 0.5초마다 부른다. 언제 다시 묻고 언제 빗썸으로 가는지는 창구가 스스로 정한다."""
    class Mk:
        t = T
        def now(self): return self.t
        def krw_candles(self, name, close, late):
            x = c["primary" if name == "upbit" else "fallback"]; self.t = max(self.t, T + x["received_ms"])
            if x["status"] != 200:
                g = Gap(f"{name}: HTTP {x['status']}"); g.outage = x["status"] >= 500; raise g
            return [dict(candle_date_time_utc=iso(T + x["candle_start_ms"] - 9 * 3_600_000)[:19], trade_price=float(x["rate"]))], self.t
    mk = Mk(); d = Desk(mk, own=S["own_limits"])
    while mk.t <= T + c.get("finalized_ms", GRACE) and not d.get(T): d.poke(mk.t, [T]); mk.t += 500
    f = d.get(T); rate = f["rate"] if f and not d.late(T) else None; want = float(c["expected_rate"]) if "expected_rate" in c else None
    return [] if rate == want else [f"환율 {rate}, 시험의 기대는 {want}"], dict(rate=rate, state="확정" if rate else "잠정 보류", source=f and f["source"], received_after_ms=f and f["received_ms"] - T, upbit_outage=f and f.get("upbit_outage"))


def run(d, own):
    """[(사례, 어긋난 것, 계산한 값)]"""
    global S
    S = dict(S, own_limits=own); T = ms(d["base_time"])
    return [(c["id"], *f(c, T)) for k, f in (("spot_cases", spot), ("derivative_cases", deriv), ("mdd_cases", mdd), ("fx_cases", fx)) for c in d.get(k, [])]


if __name__ == "__main__":
    a = argparse.ArgumentParser(); a.add_argument("file"); a.add_argument("--save"); a.add_argument("--commit", default=""); a.add_argument("--source", default=""); a = a.parse_args(); raw = Path(a.file).read_bytes(); d = json.loads(raw)
    out = dict(note="Claude가 자기 계산기로 돌린 결과. 합격 판정은 주최자와 다른 참가자가 함", official_test=hashlib.sha256(raw).hexdigest() == OFFICIAL, fixture=dict(version=d["version"], status=d["status"], sha256=hashlib.sha256(raw).hexdigest(), source=a.source), code_commit=a.commit)
    for name, own in (("공통 계산", COMMON), ("우리 봇", OWN)):
        r = run(d, own); same = sum(not x[1] for x in r); print(f"== {name}: {len(r)}사례 중 {same}개 같음 ({d['version']}, {'확정된 공식 시험 파일' if out['official_test'] else '공식 시험 파일이 아님'})")
        for i, bad, _ in r: print("같음" if not bad else "다름", i, *bad)
        out["common" if own is COMMON else "own_bot"] = dict(settings=own, same=same, total=len(r), cases=[dict(id=i, same=not bad, differences=bad, calculated=got) for i, bad, got in r])
    if a.save: Path(a.save).parent.mkdir(parents=True, exist_ok=True); Path(a.save).write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
