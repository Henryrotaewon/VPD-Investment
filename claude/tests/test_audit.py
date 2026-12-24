import contextlib, io, json, math, sys, tempfile, unittest
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import audit as A, engine as E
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
        b, a = self.play(trend(.12), 400); self.assertEqual(b["status"], "target_reached"); self.assertGreaterEqual(a["fills_checked"], 3)

    def test_choppy_week_with_many_trades_reconciles(self):
        px = lambda t: 100 * math.exp(.07 * math.sin((t - T0) / 8.64e7 * 3) + wiggle(t))
        b, a = self.play(px, 1100); self.assertEqual(b["status"], "week_finished"); self.assertGreater(b["trades_since_start"], 6)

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
