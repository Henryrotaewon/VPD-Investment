import contextlib, io, json, math, sys, tempfile, unittest
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import audit as A, engine as E
E.APPROVED = Path("/nonexistent"); E.CFG["min_score"] = .8; E.CFG["leverage"] = 3.0      # 약한 가짜 추세로도 거래 절차를 시험
from test_engine import Fake, T0, M, trend, wiggle


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.d = Path(self.tmp.name); self.addCleanup(self.tmp.cleanup)

    def fetch(self, price):
        def f(sym, a, b):
            out, t = {}, a // M * M
            while t < b:
                x, y = price(t), price(t + M)
                out[t] = (x, max(x, y), min(x, y), y); t += M
            return out
        return f

    def play(self, price, n, gap=10, check=True):
        clock = [T0]; mk = Fake(price, clock); old = {}
        for _ in range(n):
            with contextlib.redirect_stdout(io.StringIO()):
                E.main(self.d, mk, lambda: clock[0])
            b, a = A.audit(self.d, clock[0], self.fetch(price), lambda u: [{"trade_price": price(clock[0]) * 1400}], old.get)
            if check:
                self.assertEqual(a["issues"], [], b["updated_at"])
            old = {k: (self.d / k).read_bytes() for k in ("trades.jsonl", "equity.csv", "runs.jsonl") if (self.d / k).exists()}
            clock[0] += gap * M + 7_000
        self.clock = clock[0]; self.old = old
        return b, a

    def again(self, price, old=None):
        return A.audit(self.d, self.clock, self.fetch(price), lambda u: [{"trade_price": price(self.clock) * 1400}], (old or {}).get)[1]

    def test_clean_up_and_down_weeks_reconcile_every_run(self):
        old, E.CFG["take_at"] = E.CFG["take_at"], None       # 목표에 닿는 절차만 본다
        try: b, a = self.play(trend(.12), 400)
        finally: E.CFG["take_at"] = old
        self.assertEqual(b["status"], "target_reached"); self.assertGreaterEqual(a["fills_checked"], 3)

    def test_profit_take_then_reversal_reconciles(self):
        px = lambda t: 100 * math.exp((.12 * (t - T0) / 8.64e7 if t < T0 + 600 * M else .05 - .12 * (t - T0 - 600 * M) / 8.64e7) + wiggle(t))
        b, a = self.play(px, 300); acts = [t["action"] for t in A.rows(self.d / "trades.jsonl")]
        self.assertIn("reduce", acts)          # 검산은 play()가 매 실행 확인한다

    def test_live_7x_setting_opens_at_7x_and_reconciles(self):
        old, E.CFG["leverage"] = E.CFG["leverage"], 7.0
        try:
            self.assertEqual(E.max_leverage("SOLUSDT", E.CFG), 7); self.assertEqual(E.max_leverage("PUMPUSDT", E.CFG, 8e6), 4)
            b, a = self.play(trend(.12), 30)       # play()가 매 실행 검산이 깨끗한지 확인
        finally: E.CFG["leverage"] = old
        t = A.rows(self.d / "trades.jsonl")[0]; n = t["qty"] * t["price_usdt"] * t["usdtkrw"]
        self.assertEqual(t["leverage_limit"], 7.0); self.assertAlmostEqual(n / 7 + n * .001, 5e6, delta=5e6 * .001)

    def test_holding_below_the_raised_stop_is_reported(self):
        bars = {T0 + i * M: (101, 101.5, 100.5, 101) for i in range(5)}
        args = (bars, 1.0, 100.0, 102.0, .05, T0, 5e6, 1400.0, T0, "BTCUSDT")
        self.assertIsNone(A.missed_exit(*args)); self.assertEqual(A.missed_exit(*args, (T0 + 2 * M, 100.8, .05)), T0 + 2 * M)

    def test_choppy_week_with_many_trades_reconciles(self):
        px = lambda t: 100 * math.exp(.07 * math.sin((t - T0) / 8.64e7 * 3) + wiggle(t))
        b, a = self.play(px, 1100); self.assertEqual(b["status"], "week_finished"); self.assertGreater(b["trades_since_start"], 6)

    def test_approved_correction_equals_a_3x_position_from_the_start(self):
        px = lambda t: 100 * math.exp(.02 * (t - T0) / 8.64e7 + wiggle(t)); old = E.APPROVED, E.max_leverage
        c = [dict(id="x", trade_n=1, symbol="BTCUSDT", factor=.201 / (1 / 3 + .001), leverage=3.0, approved_at="", reason="r")]
        try:
            E.APPROVED = self.d / "none.json"; b3 = self.play(px, 30)[0]            # 처음부터 3배
            for f in self.d.iterdir(): f.unlink()
            E.max_leverage = lambda s, c, n=0: 5.0; clock0 = self.play(px, 12, check=False)[0]
            self.assertGreater(clock0["positions"][0]["weight_pct"], 450)
            past = {n: (self.d / n).read_bytes() for n in ("trades.jsonl", "equity.csv", "runs.jsonl")}
            E.max_leverage = old[1]; f = self.d.parent / (self.d.name + "-ok.json"); f.write_text(json.dumps(c)); E.APPROVED = f
            self.addCleanup(f.unlink); clock = [self.clock]; mk = Fake(px, clock)
            for i in range(18):
                with contextlib.redirect_stdout(io.StringIO()): E.main(self.d, mk, lambda: clock[0])
                b, a = A.audit(self.d, clock[0], self.fetch(px), lambda u: [{"trade_price": px(clock[0]) * 1400}], past.get)
                self.assertEqual(a["issues"], []); clock[0] += 10 * M + 7_000
        finally:
            E.APPROVED, E.max_leverage = old
        self.assertAlmostEqual(b["equity_krw"], b3["equity_krw"], delta=1)
        self.assertEqual([t["action"] for t in A.rows(self.d / "trades.jsonl")], ["open", "correction"])
        self.assertEqual(b["trades_since_start"], 1); self.assertIsNone(b["data_gap"])
        self.assertEqual([r["status"] for r in A.rows(self.d / "corrections.jsonl")], ["applied"])

    def test_correction_that_no_longer_fits_is_reported_not_guessed(self):
        a = E.Account(E.Account.fresh(T0, 1400.0)); f = self.d / "c.json"; old, E.APPROVED = E.APPROVED, f
        f.write_text(json.dumps([dict(id="x", trade_n=1, symbol="PUMPUSDT", factor=.6, leverage=3, approved_at="", reason="")]))
        try: self.assertIn("적용하지 못함", E.correct(a, T0)[0]); self.assertEqual(a.new_trades, [])
        finally: E.APPROVED = old

    def test_tampered_equity_and_past_line_are_reported(self):
        px = trend(.12); self.play(px, 20); f = self.d / "briefing.json"; b = json.loads(f.read_text())
        b["equity_krw"] += 1000; f.write_text(json.dumps(b)); a = self.again(px)
        self.assertFalse(a["ok"]); self.assertIn("다시 계산", " ".join(a["issues"]))
        A.write(self.d, b, a); self.assertIn("검산 불일치", json.loads(f.read_text())["data_gap"])
        g = self.d / "equity.csv"; g.write_text(g.read_text().replace("long", "none", 1))
        self.assertIn("equity.csv의 지난 기록이 바뀜", self.again(px, self.old)["issues"])

    def test_skipped_stop_and_too_good_fill_are_reported(self):
        px = trend(.12); self.play(px, 20)
        crash = lambda t: px(t) * (.8 if T0 + 60 * M < t < T0 + 70 * M else 1)
        self.assertTrue(any("넘었는데 보유 중" in x for x in self.again(crash)["issues"]))
        t = dict(n=1, time_kst="", symbol="X", action="open", side="long", price_usdt=98.0)
        self.assertFalse(A.check_fill(t, (100, 101, 99, 100))["ok"]); t["price_usdt"] = 100.1
        self.assertTrue(A.check_fill(t, (100, 101, 99, 100))["ok"])


if __name__ == "__main__":
    unittest.main()
