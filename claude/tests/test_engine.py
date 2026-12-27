import json, math, sys, tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine as E
E.APPROVED = Path("/nonexistent"); E.CFG["min_score"] = .8; E.CFG["leverage"] = 3.0      # 약한 가짜 추세로도 거래 절차를 시험

T0 = 1_800_000_000_000 // 3_600_000 * 3_600_000 + 5 * 60_000
M = 60_000


class Fake:
    """가격 함수 하나로 움직이는 가짜 거래소."""
    def __init__(self, price, clock, down=False):
        self.price, self.clock, self.down, self.calls = price, clock, down, []

    def usdtkrw(self):
        if self.down: raise E.DataGap("down")
        return 1400.0, {"upbit": 1400.0, "bithumb": 1400.0}, []

    def universe(self, cfg): return ["BTCUSDT"]

    def margin_ok(self, sym): return getattr(self, "margin", True)

    def klines(self, sym, interval, start_ms=None, limit=100):
        self.calls.append(interval)
        w = M if interval == "1m" else 60 * M
        t = start_ms if start_ms is not None else (self.clock[0] // w - limit + 1) * w
        t = -(-t // w) * w; out = []
        while t <= self.clock[0] and len(out) < limit:
            a, b = self.price(t), self.price(t + w)
            out.append(dict(t=t, o=a, h=max(a, b), l=min(a, b), c=b, end=t + w - 1)); t += w
        return out

    def book(self, sym):
        self.calls.append("book"); p = self.price(self.clock[0])
        return dict(asks=[(p * 1.0001, 1e9)], bids=[(p * .9999, 1e9)])


def wiggle(t, amp=.003): return amp * math.sin(t / 3.6e6 * 2.1)
def trend(rate): return lambda t: 100 * math.exp(rate * (t - T0) / 86_400_000 + wiggle(t))


class T(unittest.TestCase):
    def go(self, price, steps, gap=10):
        clock = [T0]; mk = Fake(price, clock); s = None; tr = []
        for _ in range(steps):
            a, _n = E.step(s, mk, lambda: clock[0]); s = json.loads(json.dumps(a.s)); tr += a.new_trades
            clock[0] += gap * M
        return s, tr, mk

    def test_uptrend_long_reaches_target_and_stops_trading(self):
        s, tr, _ = self.go(trend(.12), 900)
        self.assertEqual(s["status"], "target_reached"); self.assertGreaterEqual(s["wallet_krw"], 1e7 * .99)
        self.assertEqual(tr[0]["side"], "long"); self.assertIsNone(s["position"])

    def test_downtrend_goes_short(self):
        old, E.CFG["take_at"] = E.CFG["take_at"], None       # 목표에 닿는 절차만 본다 (이익 확정은 아래 시험)
        try: s, tr, _ = self.go(trend(-.12), 900)
        finally: E.CFG["take_at"] = old
        self.assertEqual(tr[0]["side"], "short"); self.assertEqual(s["status"], "target_reached")

    def test_entry_pays_ask_plus_slippage_after_signal(self):
        s, tr, mk = self.go(trend(.12), 1)
        p = mk.price(T0)
        self.assertAlmostEqual(tr[0]["price_usdt"], p * 1.0001 * 1.0005, places=6)
        self.assertLess(mk.calls.index("1h"), mk.calls.index("book"))
        self.assertAlmostEqual(s["wallet_krw"], 5e6 - 5e6 * .001 / (1 / 3 + .001), delta=60)

    def test_leverage_cap(self):
        s, _, _ = self.go(trend(.12), 1); p = s["position"]
        self.assertLessEqual(p["qty"] * p["mark"] * 1400 / 5e6, 3.01)

    def test_limit_is_checked_before_opening(self):
        clock = [T0]; mk = Fake(trend(.12), clock); mk.margin = False
        self.assertIsNone(E.step(None, mk, lambda: clock[0])[0].s["position"])       # 마진 거래가 안 되면 열지 않음
        with tempfile.TemporaryDirectory() as d:
            old, E.LIMITS = E.LIMITS, Path(d) / "limits.json"; E.CFG["leverage"] = 5.0
            try:
                for cap, want in ((2, 2), (5, 5), (20, 5)):
                    E.LIMITS.write_text(json.dumps({"BTCUSDT": {"max_leverage": cap}}))
                    self.assertEqual(E.max_leverage("BTCUSDT", E.CFG), want)
                self.assertEqual(E.max_leverage("SOLUSDT", E.CFG), 5)                    # 표를 근거로 5배
                self.assertEqual(E.max_leverage("SOLUSDT", E.CFG, 1e12), 0); self.assertEqual(E.max_leverage("PUMPUSDT", E.CFG, 8e6), 4)
                self.assertTrue(E.limit_source("SOLUSDT").startswith("table"))
            finally:
                E.LIMITS = old; E.CFG["leverage"] = 3.0
            self.assertTrue(E.limit_source("PUMPUSDT").startswith("screen"))

    def test_position_opened_at_5x_is_never_added_to_beyond_the_verified_cap(self):
        a = self.acct(); self.assertEqual(a.s["position"]["lev"], 5)
        clock = [T0 + 60 * M]; mk = Fake(lambda t: 100.0, clock)
        n = E.step(a.s, mk, lambda: clock[0])[0].new_trades
        self.assertEqual(n, [])

    def acct(self, qty_sign=1, stop=.05):
        a = E.Account(E.Account.fresh(T0, 1400.0))
        a.buy_or_short(T0, "BTCUSDT", qty_sign * 25e6 / 1400 / 100, 100.0, stop, "t"); return a

    def bar(self, i, o, h, l, c): return dict(t=T0 + i * M, o=o, h=h, l=l, c=c, end=T0 + i * M + M - 1)

    def test_stop_uses_level_before_the_bar_and_gap_fills_at_open(self):
        old, E.CFG["take_at"] = E.CFG["take_at"], None       # 이익 확정 없이 손절선만 본다 (110이면 확정 뒤 같은 분에 나감)
        try: a = self.acct()
        finally: E.CFG["take_at"] = old
        a.replay([self.bar(0, 100, 110, 104, 105)])     # 같은 봉의 고가로 손절선을 올려 되팔지 않는다
        self.assertIsNotNone(a.s["position"])
        a.replay([self.bar(1, 90, 91, 89, 90)])                          # 손절선 104.5 아래에서 시작 -> 시가 체결
        self.assertAlmostEqual(a.new_trades[-1]["price_usdt"], 90 * .9995)

    def test_stop_never_fills_better_than_open_or_close(self):
        a = self.acct(); a.replay([self.bar(0, 100, 100, 88, 92)])        # 손절선 95, 그 분 종가 92 -> 92로 체결
        self.assertAlmostEqual(a.new_trades[-1]["price_usdt"], 92 * .9995)
        a = self.acct(-1); a.replay([self.bar(0, 100, 112, 100, 107)])
        self.assertAlmostEqual(a.new_trades[-1]["price_usdt"], 107 * 1.0005)

    def test_spike_then_reversal_inside_one_minute_exits_at_close(self):
        a = self.acct(); a.replay([self.bar(0, 100, 120, 99, 101)])
        self.assertAlmostEqual(a.new_trades[-1]["price_usdt"], 101 * .9995)

    def test_entry_minute_crash_is_not_skipped(self):
        a = self.acct(); a.s["position"]["checked_ms"] = T0 + 30_000
        a.replay([self.bar(0, 100, 130, 80, 94)])
        self.assertAlmostEqual(a.new_trades[-1]["price_usdt"], 94 * .9995)

    def test_entry_is_valued_at_the_bid_not_at_our_fill(self):
        s, tr, mk = self.go(trend(.12), 1)
        self.assertAlmostEqual(s["position"]["mark"], mk.price(T0) * .9999)

    def test_long_and_short_liquidation(self):
        for sgn, bar in ((1, self.bar(0, 100, 100, 80, 80)), (-1, self.bar(0, 100, 125, 100, 125))):
            a = self.acct(sgn, .5); a.replay([bar])
            self.assertEqual(a.new_trades[-1]["reason"], "강제청산"); self.assertEqual(a.s["wallet_krw"], 0)
        a = self.acct(1, .5); a.replay([self.bar(0, 100, 100, 81, 81)])       # 5배 롱: 청산은 약 -19.6%
        self.assertIsNotNone(a.s["position"])

    def test_raising_the_limit_does_not_enlarge_an_open_3x_position(self):
        clock = [T0]; mk = Fake(lambda t: 100 * math.exp(.001 * (t - T0) / 8.64e7 + wiggle(t)), clock)
        a = E.Account(E.Account.fresh(T0, 1400.0)); a.buy_or_short(T0, "BTCUSDT", 14.9e6 / 1400 / 100, 100.0, .5, "t", lev=3.0)
        with tempfile.TemporaryDirectory() as d:
            old, E.LIMITS = E.LIMITS, Path(d) / "l.json"; E.LIMITS.write_text('{"BTCUSDT": {"max_leverage": 20}}')
            try:
                E.CFG["leverage"] = 5.0; clock[0] += 60 * M; self.assertEqual(E.step(a.s, mk, lambda: clock[0])[0].new_trades, [])
            finally: E.LIMITS = old; E.CFG["leverage"] = 3.0

    def test_weak_trend_is_ignored_at_the_live_threshold(self):
        E.CFG["min_score"] = 2.0
        try: self.assertEqual(self.go(trend(.004), 1)[1], []); self.assertEqual(len(self.go(trend(.12), 1)[1]), 1)
        finally: E.CFG["min_score"] = .8

    def test_stop_fill_beyond_liquidation_counts_as_liquidation(self):
        a = self.acct(1, .18); a.replay([self.bar(0, 100, 100, 81.9, 81.9), self.bar(1, 79, 79, 78, 78)])
        self.assertEqual((a.new_trades[-1]["reason"], a.s["wallet_krw"]), ("강제청산", 0)) if a.new_trades[-1]["price_usdt"] < 81 else self.assertEqual(a.new_trades[-1]["reason"], "추적 손절")
        b = self.acct(1, .18); b.replay([self.bar(0, 79, 79, 78, 78)])
        self.assertEqual((b.new_trades[-1]["reason"], b.s["wallet_krw"]), ("강제청산", 0))

    def test_opening_fits_margin_plus_fee(self):
        s, tr, _ = self.go(trend(.12), 1); t = tr[0]; n = t["qty"] * t["price_usdt"] * 1400
        self.assertLessEqual(n / 3 + n * .001, 5e6 + 1); self.assertGreater(n / 3 + n * .001, 5e6 * .999)

    def test_tiers(self):
        self.assertEqual(E.tier("PUMPUSDT", 11_000)[0], 75); self.assertEqual(E.tier("PUMPUSDT", 6e6)[:2], (5, .1))
        self.assertEqual(E.tier("PUMPUSDT", 1e12)[0], 0); self.assertEqual(E.max_leverage("NOPEUSDT", E.CFG), 0)

    def test_gap_through_zero_eliminates(self):
        a = self.acct(1, .5); a.replay([self.bar(0, 70, 70, 70, 70)])
        self.assertEqual(a.s["wallet_krw"], 0); E.finish(a, T0); self.assertEqual(a.s["status"], "eliminated")

    def test_flat_round_trip_loses_costs_only(self):
        a = self.acct(); a.close(T0, 100.0, "x")
        self.assertAlmostEqual(a.s["wallet_krw"], 5e6 - 25e6 * (.001 + .0005 + .001), delta=20)

    def test_week_end_closes(self):
        s, _, _ = self.go(lambda t: 100 * math.exp(.002 * (t - T0) / 8.64e7 + wiggle(t, .004)), 1100)
        self.assertEqual(s["status"], "week_finished"); self.assertIsNone(s["position"])

    def test_sparse_and_frequent_runs_catch_the_same_stop(self):
        px = lambda t: 100 * math.exp((.12 * (t - T0) / 8.64e7 + wiggle(t)) if t < T0 + 300 * M else -.2)
        x = [next(t for t in self.go(px, n, g)[1] if t["action"] == "close") for n, g in ((60, 10), (6, 100))]
        self.assertEqual(x[0]["time_kst"], x[1]["time_kst"]); self.assertEqual(x[0]["reason"], x[1]["reason"])

    def test_profit_take_halves_and_tightens_the_stop(self):
        a = self.acct(); q = a.s["position"]["qty"]; w0 = a.s["wallet_krw"]   # 손절 폭 5% -> 5% 오르면 절반 확정, 나머지는 2.5% 추적
        a.replay([self.bar(0, 100, 101, 99.5, 100.8)]); self.assertEqual(len(a.new_trades), 1)
        a.replay([self.bar(1, 100.8, 105.5, 100.8, 105.2)])
        t = a.new_trades[-1]; p = a.s["position"]
        self.assertEqual((t["action"], t["side"]), ("reduce", "long")); self.assertAlmostEqual(t["price_usdt"], 105 * .9995)
        self.assertAlmostEqual(p["qty"], q / 2); self.assertAlmostEqual(p["floor"], 100.3); self.assertAlmostEqual(E.Account.line(p), 105.5 * .975)
        self.assertGreater(a.s["wallet_krw"], w0 + 25e6 / 2 * .045)
        a.replay([self.bar(2, 105, 105, 102, 102.5)])                    # 예전 손절선 100.2보다 먼저 102.86 근처에서 나감
        t = a.new_trades[-1]; self.assertEqual((t["action"], t["reason"]), ("close", "추적 손절"))
        self.assertAlmostEqual(t["price_usdt"], 102.5 * .9995)
        self.assertGreater(a.s["wallet_krw"], 5e6 * 1.15)

    def test_breakeven_floor_binds_when_the_trailing_stop_is_wider(self):
        old, E.CFG["trail_after"] = E.CFG["trail_after"], 1.0
        try:
            a = self.acct(); a.replay([self.bar(0, 100, 105.2, 100, 105)])
            self.assertEqual(a.new_trades[-1]["action"], "reduce"); self.assertAlmostEqual(E.Account.line(a.s["position"]), 100.3)
            a.replay([self.bar(1, 102, 102, 100.2, 100.5)])
            t = a.new_trades[-1]; self.assertEqual((t["action"], t["reason"]), ("close", "본전 손절"))
            self.assertAlmostEqual(t["price_usdt"], 100.3 * .9995); self.assertGreater(a.s["wallet_krw"], 5e6)
        finally: E.CFG["trail_after"] = old

    def test_profit_take_gap_fills_at_open_and_short_mirrors(self):
        a = self.acct(); a.replay([self.bar(0, 106, 107, 105.5, 106.5)])
        self.assertAlmostEqual(a.new_trades[-1]["price_usdt"], 106 * .9995)
        a = self.acct(-1); a.replay([self.bar(0, 100, 100.2, 94.8, 95.2)])
        t = a.new_trades[-1]; self.assertEqual((t["action"], t["side"]), ("reduce", "short"))
        self.assertAlmostEqual(t["price_usdt"], 95 * 1.0005); self.assertAlmostEqual(a.s["position"]["floor"], 99.7)
        a.replay([self.bar(1, 95.5, 97.6, 95.5, 97)]); self.assertEqual(a.new_trades[-1]["action"], "close")

    def test_stop_comes_before_profit_take_in_the_same_minute(self):
        a = self.acct(); a.replay([self.bar(0, 100, 106, 94, 101)])         # 손절선 95가 같은 분에 먼저 닿았다고 본다
        self.assertEqual([t["action"] for t in a.new_trades], ["open", "close"])

    def test_no_refill_after_profit_is_taken(self):
        a = self.acct(); a.replay([self.bar(0, 100, 105.2, 100, 105.1)]); n = len(a.new_trades); self.assertEqual(n, 2)
        clock = [T0 + 60 * M]; mk = Fake(lambda t: 105.1, clock)
        self.assertEqual(E.step(a.s, mk, lambda: clock[0])[0].new_trades, [])
        self.assertEqual(len(a.new_trades), n)

    def test_positions_without_the_rule_keep_the_old_stop(self):
        old, E.CFG["take_at"] = E.CFG["take_at"], None
        try: a = self.acct()
        finally: E.CFG["take_at"] = old
        a.replay([self.bar(0, 100, 106, 100, 105.9)]); self.assertEqual([t["action"] for t in a.new_trades], ["open"])
        self.assertAlmostEqual(E.Account.line(a.s["position"]), 106 * .95)

    def lock_case(self, price, left_h):
        a = self.acct(); a.s["position"]["checked_ms"] = T0 + 60 * M
        a.s["end_ms"] = T0 + 60 * M + int(left_h * 3.6e6); a.s["last_signal_hour"] = None
        clock = [T0 + 60 * M]; mk = Fake(lambda t: price, clock)
        return E.step(a.s, mk, lambda: clock[0])[0], mk, clock

    def test_lead_is_locked_in_the_last_day(self):
        self.with_rivals(None)
        b, mk, clock = self.lock_case(112.0, 20)          # 5배 롱이 +12% -> 평가금액 약 800만원, 1.5배 넘음
        t = b.new_trades[-1]; self.assertEqual((t["action"], t["reason"][:6]), ("close", "선두 지키기"))
        self.assertAlmostEqual(t["price_usdt"], 112 * .9999 * .9995); self.assertTrue(b.s["locked"]); self.assertIsNone(b.s["position"])
        self.assertNotIn("book", mk.calls[mk.calls.index("book") + 1:])          # 정리한 뒤 새로 열지 않음
        clock[0] += 70 * M; c = E.step(b.s, mk, lambda: clock[0])[0]; self.assertEqual(c.new_trades, []); self.assertIsNone(c.s["position"])

    def test_no_lock_before_the_last_day_or_below_the_bar(self):
        self.with_rivals(None)
        for price, left in ((112.0, 30), (104.0, 20)):
            b, _, _ = self.lock_case(price, left)
            self.assertNotIn("선두 지키기", " ".join(t["reason"] for t in b.new_trades)); self.assertIsNotNone(b.s["position"])

    def with_rivals(self, rows):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup); f = Path(d.name) / "r.json"
        if rows is not None:
            f.write_text(json.dumps(dict(stale_hours=24, rivals=rows)))
        old, E.RIVALS = E.RIVALS, f; self.addCleanup(setattr, E, "RIVALS", old)

    def rival(self, pct, hours_ago):
        t = datetime.fromtimestamp((T0 + 60 * M) / 1000 - hours_ago * 3600, timezone.utc).isoformat()
        return dict(name="r", return_pct=pct, read_at=t, source="test")

    def test_lock_waits_while_a_fresh_rival_is_ahead(self):
        self.with_rivals([self.rival(80.0, 2), self.rival(10.0, 2)])          # 우리 약 +60%, 경쟁자 +80%
        b, _, _ = self.lock_case(112.0, 20)
        self.assertNotIn("선두 지키기", " ".join(t["reason"] for t in b.new_trades)); self.assertIsNotNone(b.s["position"])
        self.assertTrue(b.s["lock_check"]["rival_ahead"])

    def test_lock_uses_fixed_rule_when_rivals_are_behind_stale_or_missing(self):
        for rows in ([self.rival(20.0, 2)], [self.rival(80.0, 30)], None):
            self.with_rivals(rows); b, _, _ = self.lock_case(112.0, 20)
            self.assertEqual(b.new_trades[-1]["reason"][:6], "선두 지키기", rows); self.assertIsNone(b.s["position"])

    def test_resting_lead_resumes_when_a_rival_moves_ahead(self):
        self.with_rivals([self.rival(80.0, 2)])
        a = E.Account(E.Account.fresh(T0, 1400.0)); a.s["wallet_krw"] = 8e6; a.s["locked"] = True
        a.s["end_ms"] = T0 + 60 * M + 20 * 3_600_000
        clock = [T0 + 60 * M]; mk = Fake(trend(.12), clock)
        b = E.step(a.s, mk, lambda: clock[0])[0]
        self.assertFalse(b.s["locked"]); self.assertIn("1h", mk.calls)                 # 다시 신호를 봄

    def test_data_gap_keeps_ledger_and_no_start_without_prices(self):
        with tempfile.TemporaryDirectory() as d:
            clock = [T0]; mk = Fake(trend(.12), clock, down=True); d = Path(d)
            self.assertEqual(E.main(d, mk, lambda: clock[0]), 1); self.assertFalse((d / "state.json").exists())
            mk.down = False; E.main(d, mk, lambda: clock[0]); before = (d / "state.json").read_bytes()
            mk.down = True; clock[0] += 10 * M; self.assertEqual(E.main(d, mk, lambda: clock[0]), 0)
            self.assertEqual(before, (d / "state.json").read_bytes())
            b = json.loads((d / "briefing.json").read_text())
            self.assertIn("실패", b["data_gap"])
            for k in "updated_at started_at equity_krw cumulative_return_pct cash_krw positions strategy_summary trades_since_start status".split():
                self.assertIn(k, b)


if __name__ == "__main__":
    unittest.main()
