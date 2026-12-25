import contextlib, io, json, math, sys, tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import audit as A, engine as E, futures_check as F
from test_engine import Fake, T0, M, trend, wiggle

E.APPROVED = Path("/nonexistent"); E.CFG["min_score"] = .8; E.CFG["leverage"] = 3.0      # 약한 가짜 추세로도 거래 절차를 시험


class T(unittest.TestCase):
    def run_week(self, price, fut, steps, prem=0.0, missing=()):
        def get(path):
            if any(x in path for x in missing): return None
            if path.startswith("monthly"): return [["0", "4", "0.0001"]]
            day = path[-14:-4]; a = int(datetime.fromisoformat(day + "T00:00:00+00:00").timestamp() * 1000)
            f = (lambda t: prem) if "premium" in path else fut
            return [[str(t)] + [str(x) for x in (f(t), max(f(t), f(t + M)), min(f(t), f(t + M)), f(t + M), 1, t + M - 1, (f(t) + f(t + M)) / 2)] for t in range(a, a + F.DAY, M)]
        with tempfile.TemporaryDirectory() as d:
            d = Path(d); clock = [T0 - 5 * M]; mk = Fake(price, clock); out = []
            for _ in range(steps):
                with contextlib.redirect_stdout(io.StringIO()): E.main(d, mk, lambda: clock[0])
                r = F.check(d, clock[0], get)
                if r:
                    with open(d / "futures_check.jsonl", "a") as h: h.write(json.dumps(r) + "\n")
                    out.append(r)
                clock[0] += 10 * M
            return out, json.loads((d / "briefing.json").read_text())

    def test_same_prices_agree_with_the_ledger_over_several_days(self):
        px = lambda t: 100 * math.exp(.05 * math.sin((t - T0) / 8.64e7 * 3) + wiggle(t))
        out, b = self.run_week(px, px, 500)
        self.assertGreaterEqual(len(out), 3)
        for r in out:
            self.assertEqual(r["issues"], []); self.assertAlmostEqual(r["futures_equity_krw"] + r["funding_paid_krw"], r["ledger_equity_krw"] + r["ledger_interest_krw"], delta=15_000)
        self.assertEqual(b["futures_check"]["through_ms"], out[-1]["through_ms"])

    def test_funding_is_charged_to_longs_and_scales_with_interval(self):
        self.assertAlmostEqual(F.funding_rate({t: [0, 0, 0, 0.0] for t in range(0, 4 * 3_600_000, M)}, 4 * 3_600_000, 4), .00005)
        self.assertAlmostEqual(F.funding_rate({t: [0, 0, 0, .003] for t in range(0, 8 * 3_600_000, M)}, 8 * 3_600_000, 8), .0025)
        out, _ = self.run_week(trend(.02), trend(.02), 160, prem=.003); self.assertGreater(out[0]["funding_paid_krw"], 0)

    def test_screen_observation_is_compared_with_the_spot_minute(self):
        for o in json.loads((Path(F.__file__).with_name("observations.json")).read_text()):
            x = F.compare(o, lambda s, a, b: {a: (.0031, .0032, .0030, .00312)})
            self.assertAlmostEqual(x["futures_vs_spot_close_pct"], .417, places=3); self.assertAlmostEqual(x["funding_8h_actual"], .0001)

    def test_futures_only_crash_and_missing_day_are_reported(self):
        px = trend(.02); crash = lambda t: px(t) * (.6 if T0 + 100 * M < t < T0 + 103 * M else 1)
        out, _ = self.run_week(px, crash, 160); self.assertFalse(out[0]["ok"]); self.assertTrue(any("손절선" in x or "청산가" in x for x in out[0]["issues"]))
        self.assertEqual(self.run_week(px, px, 160, missing=("markPrice",))[0], [])


if __name__ == "__main__":
    unittest.main()
