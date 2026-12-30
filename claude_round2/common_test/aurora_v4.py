"""공식 간소화 공통 시험 v4의 보완 5묶음(delta_cases)을 Claude의 계산기로 돌린다. v3에서 바뀌지 않은 10사례는 제출한 결과(results/v3_lean_result.json)를 그대로 쓴다. 합격 판정은 주최자와 다른 참가자가 한다.

  python3 common_test/aurora_v4.py 시험파일.json [--save 결과.json] [--commit 코드커밋] [--source 주소]

매매, 원장, 환율, 낙폭은 실제 봇이 쓰는 코드(core.Book, fxdesk.Desk, bot.Bot)로 계산하고, 기대값은 비교할 때만 쓴다. 봇에 없는 것은 여기서만 계산하고 결과 파일의 not_in_bot에 적는다.
환율 묶음은 두 번 돌린다. '시험 입력만'은 적힌 분봉만 보여 주고, '둘레 분봉을 더함'은 업비트 기록이라면 함께 보일 분봉을 더한다. 봇은 그 자리를 업비트 기록이 지나간 것을 봐야 확정하기 때문이다.
"""
import argparse, hashlib, json, sys, tempfile, time
from pathlib import Path
import aurora
from aurora import S, Bot, Book, Desk, ms, quote
OFFICIAL = "17a8c85c8df55d98b25d3c40a5b8d898d693c129137f787ac4f11c32cfc87b90"; BOT = json.loads((Path(__file__).parents[1] / "settings.json").read_text(encoding="utf-8")); F, MIN = float, 60_000


class Check:
    """계산한 값과 기대값을 나란히 적는다."""
    def __init__(self): self.bad, self.got = [], {}
    def __call__(self, name, value, want, tol=1e-6):
        same = value == want if isinstance(value, (bool, str)) else value is not None and abs(value - F(want)) <= tol
        self.got[name] = dict(calculated=round(value, 10) if isinstance(value, float) else value, expected=want, same=same)
        if not same: self.bad.append(f"{name}: {value}, 시험의 기대는 {want}")


def fees(c, T):
    k = Check(); n = F(c["notional"]); mine = {}
    for r in c["rows"]:
        kind = "swap" if "perp" in r["kind"] else "spot"; b = Book(dict(BOT, fees={**BOT["fees"], r["venue"]: {kind: F(r["official_rate"])}})); b.deposit(T - 9, r["venue"], r["quote"], 10 * n, "공통 시험"); q = quote(r["venue"], "SYNTH", [(n / 100 * .999, 1e6)], [(n / 100, 1e6)], T, T, 1); nm = f"{r['venue']} {kind}"
        x = b.spot(T, q, "buy", 100, r["quote"], T - 1, "공통 시험") if kind == "spot" else b.swap(T, q, "buy", 100, T - 1, "공통 시험", tiers=[[1e9, 50, .01]], tiers_ms=T, lev=5)
        k(nm + " 수수료", x["fee"], r["expected_standard"]); k(nm + " 합계", x["fee"] + x["extra_cost"], r["expected_total"]); own = BOT["fees"].get(r["venue"], {}).get(kind); mine[nm] = "봇에서 쓰지 않음" if own is None else own
    return k, dict(rates_in_bot_settings=mine), ["시험에 적힌 요율을 넣어 계산함. 봇 설정에 있는 요율은 rates_in_bot_settings"]


def transfer(c, T):
    k = Check(); t = lambda s: T + round(s * 1000); b = Book(dict(BOT, fees={**BOT["fees"], "bithumb": dict(spot=.0004)})); buy, sell, qty = F(c["buy_price_krw"]), F(c["sell_price_krw"]), F(c["qty"]); f = F(c["unavailable_usdt_fee"]) / F(c["asset_usdt_price"]); mins = (c["arrival_seconds"] - c["depart_seconds"]) / 60
    b.deposit(t(-9), "upbit", "KRW", 5e6, "공통 시험"); b.spot(t(2), quote("upbit", "BTC", [(buy - 1, F(c["depth"]))], [(buy, F(c["depth"]))], t(0), t(1), 1), "buy", qty, "KRW", t(-1), "공통 시험"); b.transfer(t(c["depart_seconds"]), "upbit", "bithumb", "BTC", qty - f, f, mins)
    k("출금 수수료(코인)", f, c["expected_fee_asset"], 1e-9); k("전송 시간(분)", mins, "15"); k("잠긴 수량", sum(x["amount"] for x in b.s["transit"]), c["expected_locked"], 1e-9); b.settle(t(c["early_arrival_seconds"])); k("1초 전에는 쓸 수 없음", b.bal("bithumb", "BTC") == 0, True); b.settle(t(c["arrival_seconds"])); k("도착한 수량", b.bal("bithumb", "BTC"), c["expected_locked"], 1e-9)
    a = c["arrival_seconds"]; r = b.spot(t(a + 2), quote("bithumb", "BTC", [(sell, F(c["depth"]))], [(sell + 1, F(c["depth"]))], t(a), t(a + 1), 2), "sell", b.bal("bithumb", "BTC"), "KRW", t(a - 1), "공통 시험")
    k("판 금액", r["qty"] * r["price"], c["expected_sell_gross"]); k("판 비용", r["fee"] + r["extra_cost"], c["expected_sell_cost"]); k("보낸 곳 원화", b.bal("upbit", "KRW"), c["expected_source_cash"]); k("받은 곳 원화", b.bal("bithumb", "KRW"), c["expected_destination_cash"]); cash = b.bal("upbit", "KRW") + b.bal("bithumb", "KRW"); k("원화 합계", cash, c["expected_final_cash_krw"], 1); k("손익", cash - 5e6, c["expected_pnl_krw"], 1)
    z = Book(BOT); z.deposit(T, "upbit", "BTC", qty, "공통 시험"); z.transfer(T, "upbit", "bithumb", "BTC", qty - F(c["official_zero_fee"]), F(c["official_zero_fee"]), 15); z.settle(T + 15 * MIN); k("공식값 0일 때 도착 수량", z.bal("bithumb", "BTC"), c["expected_net_if_official_zero"], 1e-9)
    return k, {}, ["2 USDT를 코인 수량으로 바꾸는 계산은 이 시험 코드에만 있음. 봇은 업비트에서 바이낸스로 USDT만 옮기고 확인한 공식값 0 USDT를 씀"]


def margin(c, T):
    k = Check(); key = "binance|X"; mark = {key: F(c["mark"])}
    for nm, rate, keep, hit in (("공통값 2.5%", c["fallback_rate"], c["expected_fallback_maintenance"], c["expected_fallback_trigger"]), ("공식값", c["official_mmr"], c["expected_official_maintenance"], c["expected_official_trigger"])):
        b = Book(BOT); b.deposit(T, "binance", "USDT", F(c["margin"]), "공통 시험"); b.s["pos"][key] = dict(venue="binance", symbol="X", qty=F(c["qty"]), entry=F(c["entry"]), lev=F(c["leverage"]), tiers=[[1e9, F(c["max_leverage"]), F(rate)]], source="okx", opened=T)
        k(nm + " 유지증거금과 청산 준비금", b.maintenance("binance", mark), str(F(keep) + F(c["expected_reserve"]))); k(nm + " 평가 증거금", b.bal("binance", "USDT") + b.upnl("binance", mark), c["expected_equity"]); k(nm + " 청산", bool(b.liquidate_if_needed(T, "binance", mark, "공통 시험")), hit)
    at = lambda s: c["official_mmr"] if ms(s) >= ms(c["effective"]) else c["fallback_rate"]; k("바뀌기 1초 전 비율", F(at(c["before_effective"])), c["expected_rate_before"]); k("다음 날 09:00 비율", F(at(c["effective"])), c["expected_rate_after"])
    return k, {}, ["2.5% 대체값과 다음 날 09:00 전환은 이 시험 코드에만 있음. 봇은 유지증거금 구간표를 확인하지 못한 상품은 거래하지 않음"]


def select(s, T, context):
    """봇이 하듯 0.5초마다 환율 창구를 부른다. 분봉은 시험에 적힌 수신시각부터 보인다. 돌려주는 값: 확정한 분봉, 확정한 때(초), 더한 분봉."""
    add = {-1: 1300.} if context and s["name"] == "valuation-earliest-successor" else {7: 1700.} if context and s["name"] == "valuation-all-five-missing-prior" else {}      # 기준 바로 앞 분봉 / 기준 7분 뒤에 끝나는 분봉. 값은 답과 겹치지 않게 임의로 정함
    class Mk:
        t = T
        def now(self): return self.t
        def krw_candles(self, name, close, late):
            see = {o: F(r) for x in s["steps"] if self.t >= T + x["receive_s"] * 1000 for o, r in zip(x["offsets"], x["rates"])}; see.update({o: r for o, r in add.items() if self.t >= T + max(o, 0) * MIN})
            return [dict(candle_date_time_utc=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(T / 1000 + (o - 1) * 60)), trade_price=r) for o, r in sorted(see.items(), reverse=True)], self.t
    mk = Mk(); d = Desk(mk, own=BOT["own_limits"], later=BOT["clarify"]["fx_eval_next_candles"]); f = None
    while not f and mk.t < T + 12 * MIN: mk.t += 500; late = mk.t > (T + MIN if s["mode"] == "execution" else d.limit(T)); d.poke(mk.t, [T], {T} if late else ()); f = (d.pick_fill if s["mode"] == "execution" else d.pick)(T, mk.t)
    return f, (mk.t - T) / 1000, add


def fx(c, T):
    k = Check(); got = {}; amt = F(c["settlement_amount_usdt"])
    for s in c["scenarios"]:
        e = s["steps"][-1]; row = {}
        for lab, ctx in (("시험 입력만", False), ("둘레 분봉을 더함", True)):
            f, at, add = select(s, T, ctx); row[lab] = dict(settled=bool(f), rate=f and f["rate"], used=f and f["used"], krw=f and round(f["rate"] * amt), settled_after_s=at if f else None, fixture_step_s=e["receive_s"], same=bool(f) and f["rate"] == F(e["expected_rate"]) and abs(f["rate"] * amt - F(e["expected_krw"])) <= 1, **(dict(added_candles={f"기준 {o:+d}번째": r for o, r in add.items()}) if add else {}))
            if ctx and not add: del row[lab]
        got[s["name"]] = row; last = list(row.values())[-1]; k(s["name"], last["rate"], e["expected_rate"], 1e-9)
    alone = sum(r["시험 입력만"]["same"] for r in got.values())
    return k, dict(scenarios=got, same_with_fixture_only=alone, scenarios_total=len(got)), [f"네 장면 중 {alone}개는 시험 입력만으로 같음. 나머지는 봇이 업비트 기록에서 그 자리의 앞뒤 분봉을 봐야 확정하므로 분봉을 더해야 같음. 확정한 때는 settled_after_s에 적음"]


def mdd(c, T):
    import test_bot as TB; k = Check(); bad, got = aurora.mdd(c["rank_case"], T); H = 60 * MIN
    for n, v in got["mdd_pct"].items(): k(f"순위 사례 {n} 낙폭", v, next(x["expected_mdd"] for x in c["rank_case"]["competitors"] if x["name"] == n), 1e-9)
    k("순위 사례 순서", " ".join(got["order"]), " ".join(c["rank_case"]["expected_order"])); p = c["pending_case"]
    with tempfile.TemporaryDirectory() as d:
        mk = TB.Fake(); mk.t = T; b = Bot(dict(TB.CFG, clarify=BOT["clarify"]), mk, d, True, sleep=mk.sleep); b.start(T, T + p["duration_hours"] * H); rows = []
        for o in p["observations"][1:]:
            at = T + o["offset_h"] * H; mk.t = at + 3000
            if o["fx"] is None: mk.empty = tuple(at + i * MIN for i in range(-1, 5))      # 원래 분봉과 이어지는 5개가 없음
            b.desk.poke(mk.t, [at]); f = b.fx_of(at); b.point("라운드 종료" if o["kind"] == "end" else "매시 정각", F(o["nav_krw"]), mk.t, f, at); rows.append(dict(kind=o["kind"], first_status=f.get("status", "확정")))
        before = b.m["mdd"] * 100
        for _ in range(40):
            if not b.m["wait"]: break
            mk.t += 16_000; b.settle_fx(mk.t)
        k("환율이 늦은 평가까지 넣은 낙폭", b.m["mdd"] * 100, p["expected_mdd_pct"], 1e-9); k("남은 대기", len(b.m["wait"]), "0")
    return k, dict(rows=rows, mdd_before_settlement_pct=before), ["잠정 평가는 환율이 확정된 뒤 낙폭에 들어감(확정 전에는 mdd_before_settlement_pct)"]


if __name__ == "__main__":
    a = argparse.ArgumentParser(); a.add_argument("file"); a.add_argument("--save"); a.add_argument("--commit", default=""); a.add_argument("--source", default=""); a = a.parse_args(); raw = Path(a.file).read_bytes(); sha = hashlib.sha256(raw).hexdigest()
    if sha != OFFICIAL: raise SystemExit(f"공식 v4 시험 파일이 아님: {sha}")
    d = json.loads(raw); T = ms(d["base_time"]); cases = []
    for c in d["delta_cases"]:
        k, more, notes = dict(fee_table=fees, transfer=transfer, margin=margin, fx_selection=fx, mdd=mdd)[c["op"]](c, T); cases.append(dict(id=c["id"], same=not k.bad, differences=k.bad, notes=notes, values=k.got, **more)); print("같음" if not k.bad else "다름", c["id"], *k.bad, "|", *notes)
    n = sum(x["same"] for x in cases); print(f"보완 {len(cases)}묶음 중 {n}개 같음")
    out = dict(note="Claude가 자기 계산기로 돌린 보완 5묶음의 결과. 합격 판정은 주최자와 다른 참가자가 함. v3에서 바뀌지 않은 10사례는 v3_lean_result.json", fixture=dict(version=d["version"], sha256=sha, sha256_matches_official=True, source=a.source), code_commit=a.commit, same=n, total=len(cases),
               needs_context=["v4-fx-final-selection: 네 장면 중 두 장면은 시험에 없는 둘레 분봉을 더했을 때 같음. 앞선 분봉을 쓰는 장면은 시험(361초)보다 늦게 확정함"], not_in_bot=["출금 2 USDT 대체값", "유지증거금 2.5% 대체값", "다음 날 09:00 공식값 전환"], cases=cases)
    if a.save: Path(a.save).write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    sys.exit(n != len(cases))
