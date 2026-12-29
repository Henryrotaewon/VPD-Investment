"""원칙이 이름을 든 경우마다 계산기를 시험한다. 기대값은 손으로 계산한 숫자다."""
import json, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1]))
from core import Book, Reject, iso, quote

CFG = dict(json.loads((Path(__file__).parents[1] / "settings.json").read_text(encoding="utf-8")), common_leverage_cap=None)
CFG["fees"] = dict(CFG["fees"], okx=dict(swap=.0005))      # 계산기 시험은 거래소 이름과 관계없다
T = 1_800_000_000_000
TIERS = [[10.0, 50.0, .01], [100.0, 20.0, .025]]


def q(bids, asks, t=T, venue="okx", sym="X-USDT-SWAP", seq=1, recv=None):
    return quote(venue, sym, bids, asks, t, recv if recv is not None else t, seq)


def book(usdt=1000.0, venue="okx"):
    b = Book(CFG); b.deposit(T, venue, "USDT", usdt, "시험"); return b


def swap(b, qq, side, qty, now=T, signal=T - 1, lev=10, **k):
    return b.swap(now, qq, side, qty, signal, "시험", tiers=TIERS, tiers_ms=T, lev=lev, **k)


class Fill(unittest.TestCase):
    def test_buys_at_asks_and_sells_at_bids_with_only_ten_percent_of_each_level(self):
        b = book(); r = swap(b, q([(99, 100)], [(100, 10), (101, 100)]), "buy", 3)      # 100에서 1개, 101에서 2개
        self.assertAlmostEqual(r["price"], (100 * 1 + 101 * 2) / 3); self.assertEqual(r["levels"], [[100, 10, 1.0], [101, 100, 2.0]])
        self.assertAlmostEqual(r["fee"], 302 * .0005); self.assertAlmostEqual(r["extra_cost"], 302 * .0005)
        r = swap(b, q([(99, 100)], [(100, 10)], seq=2), "sell", 3, reduce_only=True)
        self.assertEqual(r["price"], 99); self.assertAlmostEqual(r["realized_usdt"], 99 * 3 - 302)
        self.assertAlmostEqual(b.bal("okx", "USDT"), 1000 - 5 - 302 * .001 - 297 * .001); self.assertFalse(b.s["pos"])

    def test_used_size_is_not_reused_until_the_book_refreshes(self):
        b = book(); a = [(100, 50)]
        self.assertAlmostEqual(swap(b, q([(99, 50)], a), "buy", 9)["qty"], 5)
        with self.assertRaises(Reject): swap(b, q([(99, 50)], a), "buy", 4)                     # 같은 호가
        with self.assertRaises(Reject): swap(b, q([(99, 50)], a, t=T + 500, seq=2), "buy", 4, now=T + 500)      # 번호는 바뀌었지만 그 단계 잔량은 그대로
        r = swap(b, q([(99, 50)], [(100, 60)], t=T + 900, seq=3), "buy", 4, now=T + 900); self.assertAlmostEqual(r["qty"], 4)      # 잔량이 새로 표시됨
        r = swap(b, q([(99, 50)], [(100, 60)], t=T + 900, seq=3), "buy", 4, now=T + 900); self.assertAlmostEqual(r["qty"], 2)      # 6개 중 4개를 썼으니 2개만

    def test_common_rule_frees_the_level_when_a_new_book_is_published(self):
        b = Book(dict(CFG, own_limits=dict(reuse_needs_size_change=False))); b.deposit(T, "okx", "USDT", 1000.0, "시험"); a = [(100, 50)]; self.assertAlmostEqual(swap(b, q([(99, 50)], a, t=T + 1), "buy", 5, now=T + 1)["qty"], 5)
        with self.assertRaises(Reject): swap(b, q([(99, 50)], a, t=T + 1), "buy", 1, now=T + 1)                  # 갱신 전에는 안 됨
        self.assertAlmostEqual(swap(b, q([(99, 50)], a, t=T + 500, seq=2), "buy", 4, now=T + 500)["qty"], 4)
        with self.assertRaises(Reject): swap(b, q([(99, 50)], a, t=T + 1), "buy", 1, now=T + 600)                 # 앞서 발행된 호가로 돌아가 쓰지 않음

    def test_old_quote_and_quote_before_signal_are_refused(self):
        b = book(); x = q([(99, 100)], [(100, 100)])
        with self.assertRaises(Reject): swap(b, x, "buy", 1, now=T + 5001)
        with self.assertRaises(Reject): swap(b, x, "buy", 1, now=T + 100, signal=T + 50)
        with self.assertRaises(Reject): swap(book(), x, "buy", 1, now=T + 100, signal=x["recv"])                 # 신호와 같은 순간에 받은 것도 안 됨
        self.assertEqual(swap(b, x, "buy", 1, now=T + 5000)["qty"], 1)

    def test_stale_exchange_time_counts_even_if_received_just_now(self):
        with self.assertRaises(Reject): swap(book(), q([(99, 100)], [(100, 100)], recv=T + 6000), "buy", 1, now=T + 6000, signal=T + 5900)

    def test_limit_price_and_contract_step(self):
        b = book(); r = swap(b, q([(99, 100)], [(100, 10), (102, 100)]), "buy", 5, limit=101, step=.3); self.assertAlmostEqual(r["qty"], .9)


class Money(unittest.TestCase):
    def test_not_enough_balance_leaves_everything_unchanged(self):
        b = Book(CFG); b.deposit(T, "upbit", "KRW", 1000.0, "시험"); before = json.dumps(b.s, sort_keys=True); n = len(b.lines)
        x = q([(99, 1e6)], [(100, 1e6)], venue="upbit", sym="USDT")
        with self.assertRaises(Reject): b.spot(T, x, "buy", 10, "KRW", T - 1, "비용까지 1001원 필요")
        with self.assertRaises(Reject): b.spot(T, x, "sell", 1, "KRW", T - 1, "없는 코인 매도")          # 1-4
        self.assertEqual(json.dumps(b.s, sort_keys=True), before); self.assertEqual(len(b.lines), n)
        b.spot(T, x, "buy", 9.98, "KRW", T - 1, "가능"); self.assertAlmostEqual(b.bal("upbit", "KRW"), 1000 - 998 * 1.001)

    def test_margin_must_cover_position_and_fees(self):
        b = book(100); x = q([(100, 1e6)], [(100.0001, 1e6)])
        with self.assertRaises(Reject): swap(b, x, "buy", 10)                                      # 1000 USDT / 10배 = 100, 수수료까지는 모자람
        self.assertAlmostEqual(b.bal("okx", "USDT"), 100); swap(b, x, "buy", 9.85)

    def test_leverage_above_exchange_limit_or_unknown_limit_is_refused(self):
        b = book(); x = q([(99.9, 1e6)], [(100, 1e6)])
        with self.assertRaises(Reject): swap(b, x, "buy", 1, lev=51)
        with self.assertRaises(Reject): swap(b, x, "buy", 11, lev=21)                             # 10개가 넘으면 한도 20배
        with self.assertRaises(Reject): b.swap(T, x, "buy", 1, T, "한도 모름", lev=2)
        r = swap(b, x, "buy", 1, lev=50); self.assertEqual((r["leverage"], r["exchange_max_leverage"]), (50, 50)); self.assertTrue(r["limit_checked_kst"])

    def test_limit_checked_long_ago_is_refused(self):
        with self.assertRaises(Reject): book().swap(T + 301_000, q([(99.9, 1e6)], [(100, 1e6)], t=T + 301_000), "buy", 1, T, "오래된 한도", tiers=TIERS, tiers_ms=T, lev=2)

    def test_exit_must_use_the_same_quote_source_as_entry(self):
        b = book(); swap(b, q([(99.9, 1e6)], [(100, 1e6)]), "buy", 1); x = dict(q([(99.9, 1e6)], [(100, 1e6)], seq=2), source="other")
        with self.assertRaises(Reject): swap(b, x, "sell", 1, reduce_only=True)

    def test_binance_record_uses_the_worse_of_both_limits(self):
        import market as M
        r = M.merge([[100, 50, .01], [1000, 20, .02]], [[2000, 75, .005], [5000, 25, .015], [20000, 10, .05]], 10)      # 표의 상한은 USDT, 가격 10
        self.assertEqual([x[:3] for x in r], [[100, 50, .01], [200, 20, .02], [500, 20, .02], [1000, 10, .05]]); self.assertEqual(r[0][3]["binance_table"], 75)      # 표 상한 2000개까지여도 OKX 상한 1000개에서 끝
        self.assertEqual(M.contract("PEPE-USDT-SWAP"), ("1000PEPEUSDT", 1000)); self.assertIsNone(M.contract("NOSUCHCOIN-USDT-SWAP")); self.assertIsNone(M.contract("CAT-USDT-SWAP"))      # CATUSDT와 1000CATUSDT가 함께 있어 분명하지 않음

    def test_common_cap_setting_applies_when_set(self):
        b = book(); b.cfg = dict(CFG, common_leverage_cap=5)
        with self.assertRaises(Reject): swap(b, q([(99.9, 1e6)], [(100, 1e6)]), "buy", 1, lev=6)

    def test_money_in_transit_is_locked_and_counted_once(self):
        b = book(1000, "upbit"); b.transfer(T, "upbit", "okx", "USDT", 600, 1, 30)
        self.assertAlmostEqual(b.bal("upbit", "USDT"), 399); self.assertEqual(b.bal("okx", "USDT"), 0)
        with self.assertRaises(Reject): swap(b, q([(99, 1e6)], [(100, 1e6)]), "buy", 1)              # 아직 도착 전
        with self.assertRaises(Reject): b.transfer(T, "upbit", "okx", "USDT", 399, 1, 30)            # 수수료까지 모자람
        self.assertAlmostEqual(b.value_krw(1000, {})[0], 999 * 1000 * .999)
        b.settle(T + 30 * 60_000 - 1); self.assertEqual(b.bal("okx", "USDT"), 0)
        b.settle(T + 30 * 60_000); self.assertEqual(b.bal("okx", "USDT"), 600); b.settle(T + 31 * 60_000); self.assertEqual(b.bal("okx", "USDT"), 600)
        self.assertAlmostEqual(b.value_krw(1000, {})[0], 999 * 1000 * .999)
        with self.assertRaises(Reject): b.transfer(T, "upbit", "okx", "X", 1, 0, 5, open_for_transfer=False)


class Arbitrage(unittest.TestCase):
    def setUp(self):
        self.b = book(1000); self.b.deposit(T, "upbit", "KRW", 1e6, "시험")
        self.buy = lambda x, n: (lambda: self.b.spot(T + 10, x, "buy", n, "KRW", T - 1, "현물 매수"))
        self.short = lambda x, n: (lambda: swap(self.b, x, "sell", n, now=T + 10, lev=5))

    def test_quotes_more_than_two_seconds_apart_are_refused(self):
        a, c = q([(99, 1e4)], [(100, 1e4)], venue="upbit", sym="X"), q([(99, 1e4)], [(100, 1e4)], recv=T + 2001)
        with self.assertRaises(Reject): self.b.pair(T + 10, a, c, self.buy(a, 1), self.short(c, 1))

    def test_circular_example_quotes_received_together_pass_at_the_edges(self):
        """추가 회람 ①의 예: 발행 0초와 3초, 둘 다 4초에 받음, 신호 -1초, 판단 5초. 나이 5초와 2초, 수신 차이 0초라 통과."""
        t = T + 5000; a = q([(990, 1e4)], [(1000, 1e4)], venue="upbit", sym="X", t=T, recv=T + 4000); c = q([(1010, 1e4)], [(1011, 1e4)], t=T + 3000, recv=T + 4000); go = lambda t, a, c: self.b.pair(t, a, c, lambda: self.b.spot(t, a, "buy", 1, "KRW", T - 1000, "현물 매수"), lambda: swap(self.b, c, "sell", 1, now=t, signal=T - 1000, lev=5))
        self.assertEqual(go(t, a, c), 0); r = [x for x in self.b.lines if x["kind"] in ("spot", "swap")]; self.assertEqual([(x["quote"]["exchange_time_kst"], x["quote"]["received_kst"]) for x in r], [(iso(T), iso(T + 4000)), (iso(T + 3000), iso(T + 4000))])
        go(t + 1, dict(a, seq=2), dict(c, seq=2)); self.assertIn("5초보다 오래된", [x["reason"] for x in self.b.lines if x["kind"] == "leg_failed"][-1])      # 5.001초는 안 됨
        self.b.pair(t, a, dict(c, recv=a["recv"] - 2000), lambda: dict(qty=0), lambda: dict(qty=0))                                                              # 수신 차이 정확히 2초는 됨
        with self.assertRaises(Reject): self.b.pair(t, a, dict(c, recv=a["recv"] - 2001), lambda: dict(qty=0), lambda: dict(qty=0))

    def test_one_side_filled_is_unwound_at_the_next_real_quote(self):
        a, c = q([(990, 1e4)], [(1000, 1e4)], venue="upbit", sym="X"), q([(99, 10)], [(100, 10)])      # 선물 쪽은 1개만 쓸 수 있음
        rest = self.b.pair(T + 10, a, c, self.buy(a, 5), self.short(c, 5)); self.assertAlmostEqual(rest, 4)
        krw = self.b.bal("upbit", "KRW"); nx = q([(980, 1e4)], [(1000, 1e4)], venue="upbit", sym="X", t=T + 1000, seq=2)
        r = self.b.spot(T + 1000, nx, "sell", rest, "KRW", T + 11, "한쪽만 체결, 남은 쪽 정리")
        self.assertAlmostEqual(self.b.bal("upbit", "KRW"), krw + 4 * 980 * .999); self.assertAlmostEqual(self.b.bal("upbit", "X"), 1); self.assertEqual(r["price"], 980)

    def test_failed_leg_is_written_down(self):
        a, c = q([(990, 1e4)], [(1000, 1e4)], venue="upbit", sym="X"), q([(99, 1e6)], [(100, 1e6)])
        rest = self.b.pair(T + 10, a, c, self.buy(a, 5), self.short(c, 500)); self.assertEqual(rest, 5); self.assertEqual(self.b.lines[-1]["kind"], "leg_failed")


class Futures(unittest.TestCase):
    def test_liquidation_loses_all_margin_and_stays_zero(self):
        b = book(100); swap(b, q([(100, 1e6)], [(100.0001, 1e6)]), "buy", 9.8); k = "okx|X-USDT-SWAP"
        liq = b.liquidation_price(k); w = b.bal("okx", "USDT"); e = b.s["pos"][k]["entry"]
        self.assertAlmostEqual(w + 9.8 * (liq - e), 9.8 * liq * (.01 + .0005), places=6)              # 지갑 + 미실현손익 = 유지증거금 + 청산 수수료
        self.assertIsNone(b.liquidate_if_needed(T, "okx", {k: liq + .01}, "시험"))
        r = b.liquidate_if_needed(T, "okx", {k: liq - .01}, "시험"); self.assertEqual(r["kind"], "liquidation"); self.assertTrue(b.s["wiped"])
        self.assertEqual(b.bal("okx", "USDT"), 0); self.assertFalse(b.s["pos"]); self.assertEqual(b.value_krw(1300, {})[0], 0)

    def test_short_liquidates_above_entry(self):
        b = book(100); swap(b, q([(100, 1e6)], [(100.0001, 1e6)]), "sell", 9.8); k = "okx|X-USDT-SWAP"; liq = b.liquidation_price(k)
        self.assertGreater(liq, 100); self.assertIsNone(b.liquidate_if_needed(T, "okx", {k: liq - .01}, "시험")); self.assertTrue(b.liquidate_if_needed(T, "okx", {k: liq + .01}, "시험"))

    def test_funding_sign(self):
        b = book(100); b.funding(T, "okx|X", 5, 100, .001, T); self.assertAlmostEqual(b.bal("okx", "USDT"), 99.5)
        b.funding(T, "okx|X", -5, 100, .001, T); self.assertAlmostEqual(b.bal("okx", "USDT"), 100)

    def test_value_is_what_is_left_after_selling_everything(self):
        b = book(100); swap(b, q([(99, 1e6)], [(100, 1e6)]), "buy", 5); w = b.bal("okx", "USDT")
        v, _ = b.value_krw(1000, {"okx|X-USDT-SWAP": q([(110, 1e6)], [(111, 1e6)], seq=2)})
        self.assertAlmostEqual(v, (w + 5 * 10 - 5 * 110 * .001) * 1000 * .999)
        v, _ = b.value_krw(1000, {"okx|X-USDT-SWAP": q([(110, 10), (90, 10)], [(111, 1e6)], seq=3)})      # 10%로는 2개뿐, 나머지 3개는 마지막 가격
        self.assertAlmostEqual(v, (w + (110 + 90 + 3 * 90 - 500) - 470 * .001) * 1000 * .999)

    def test_ledger_lines_are_chained(self):
        b = book(); swap(b, q([(99, 1e6)], [(100, 1e6)]), "buy", 1); self.assertEqual(b.lines[1]["prev"], b.lines[0]["hash"]); self.assertEqual(b.lines[1]["balances"]["okx"]["USDT"], round(b.bal("okx", "USDT"), 10))

    def test_swap_line_carries_liquidation_price_and_maintenance_margin(self):
        b = book(100); k = "okx|X-USDT-SWAP"; r = swap(b, q([(99.99, 1e6)], [(100, 1e6)]), "buy", 9); self.assertEqual(r["liquidation_price"], b.liquidation_price(k)); self.assertAlmostEqual(r["maintenance_margin_usdt"], 9 * 100 * .01)
        r = swap(b, q([(99.99, 1e6)], [(100, 1e6)], seq=2), "sell", 4, reduce_only=True); self.assertEqual(r["liquidation_price"], b.liquidation_price(k)); r = swap(b, q([(99.99, 1e6)], [(100, 1e6)], seq=3), "sell", 5, reduce_only=True); self.assertIsNone(r["liquidation_price"])


class Common(unittest.TestCase):
    def test_common_test_draft_passes_within_one_won(self):
        sys.path.insert(0, str(Path(__file__).parents[1] / "common_test")); import run
        d = json.loads((run.H / "cases.json").read_text(encoding="utf-8")); self.assertEqual(len(d["시험"]), 6)
        for c in d["시험"]:
            with self.subTest(c["이름"]): self.assertEqual(run.one(c, d["규칙"]["환율"])[0], [])


class Rate(unittest.TestCase):
    def test_rate_uses_the_last_closed_candle_and_falls_back_to_bithumb(self):
        import market as M
        at = T + 30_000; c = lambda m, p: dict(candle_date_time_utc=M.time.strftime("%Y-%m-%dT%H:%M:%S", M.time.gmtime(T / 1000 + m * 60)), trade_price=p); mk = M.Live(); urls = []
        def raw(u, **k):
            urls.append(u)
            if "upbit" in u and down: raise M.Gap("끊김")
            return [c(0, 1400), c(-1, 1390), c(-3, 1380)]                     # 0분 봉은 아직 닫히지 않음
        mk.raw = raw; down = False; r = mk.fx(at); self.assertEqual((r["rate"], r["source"].split()[0]), (1390, "upbit")); self.assertEqual(M.iso(T), r["candle_close_kst"])
        down = True; self.assertEqual(mk.fx(at)["source"].split()[0], "bithumb")


if __name__ == "__main__":
    unittest.main()
