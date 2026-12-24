#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""jene/engine.py 단위 검증 (외부 네트워크 없이 순수 함수·상태 전이만 검증)."""
import json
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import engine  # noqa: E402


def _candle(o, h, l, c, val=1.0e9, ts="2026-12-01T09:00:00"):
    return {"opening_price": o, "high_price": h, "low_price": l, "trade_price": c,
            "candle_acc_trade_price": val, "candle_date_time_kst": ts}


class WickTest(unittest.TestCase):
    def test_bullish_wick(self):
        # 아래꼬리가 길고 윗꼬리가 짧은 5봉 → WPI5 >= 20 (BULLISH_WICK)
        cs = [_candle(100, 101, 80, 100)] * 5
        m = engine.wick_metrics(cs)
        self.assertEqual(m["status"], "BULLISH_WICK")
        self.assertGreater(m["wpi5"], 20)
        self.assertGreater(m["vwpi5"], 0)

    def test_bearish_wick(self):
        cs = [_candle(100, 120, 99, 100)] * 5
        m = engine.wick_metrics(cs)
        self.assertEqual(m["status"], "BEARISH_WICK")
        self.assertLess(m["wpi5"], -20)

    def test_neutral_flat(self):
        cs = [_candle(100, 100, 100, 100)] * 5
        m = engine.wick_metrics(cs)
        self.assertEqual(m["status"], "NEUTRAL")
        self.assertEqual(m["wpi5"], 0.0)


class ScoreTest(unittest.TestCase):
    def setUp(self):
        self.cfg = engine.load_config()

    def test_strong_beats_weak(self):
        strong = {"vpd": 90, "wpi5": 45, "vwpi5": 30, "vol_ratio": 5.0, "chg24": 8.0,
                  "val24_krw": 3e10, "chg3": 10.0}
        weak = {"vpd": 20, "wpi5": 5, "vwpi5": -10, "vol_ratio": 1.1, "chg24": -3.0,
                "val24_krw": 4e8, "chg3": -2.0}
        s1, _ = engine.score_candidate(strong, self.cfg)
        s2, _ = engine.score_candidate(weak, self.cfg)
        self.assertGreater(s1, 80)
        self.assertLess(s2, 40)
        self.assertLessEqual(s1, 100.0)
        self.assertGreaterEqual(s2, 0.0)


class AccountingTest(unittest.TestCase):
    def setUp(self):
        self.cfg = engine.load_config()
        self.now = engine.now_kst()
        self.state = engine.new_state(self.cfg, self.now)
        self.cand = {"market": "KRW-TEST", "coin": "TEST", "score": 80.0, "vpd": 70.0, "wpi5": 30.0,
                     "vwpi5": 10.0, "vol_ratio": 3.0, "chg24": 5.0, "chg3": 2.0,
                     "wick_status": "BULLISH_WICK", "spread_pct": 0.2}

    def test_buy_and_sell_roundtrip_cost(self):
        trades = []
        rec = engine.execute_buy(self.state, self.cand, 100.0, 1_000_000.0, self.now, self.cfg, "BULL", trades)
        qty = 1_000_000.0 / (100.0 * 1.0015)
        self.assertAlmostEqual(rec["qty"], round(qty, 8), places=4)
        self.assertAlmostEqual(self.state["cash_krw"], 4_000_000.0, places=2)
        pos = self.state["positions"][0]
        self.assertAlmostEqual(pos["stop_price"], 94.0, places=6)
        # 같은 가격에 전량 매도 → 왕복 비용 약 0.30%
        rec2 = engine.execute_sell(self.state, pos, 100.0, 1.0, "TEST", self.now, self.cfg, trades)
        self.assertAlmostEqual(rec2["pnl_pct"], -0.2996, places=2)
        self.assertEqual(self.state["positions"], [])
        self.assertAlmostEqual(self.state["cash_krw"], 5_000_000.0 - 2995.51, delta=1.0)

    def test_hard_stop(self):
        engine.execute_buy(self.state, self.cand, 100.0, 1_000_000.0, self.now, self.cfg, "BULL", [])
        pos = self.state["positions"][0]
        engine.update_risk_levels(pos, 95.0, self.cfg)
        self.assertIsNone(engine.plan_exit(pos, 95.0, self.now, self.cfg))
        frac, reason = engine.plan_exit(pos, 93.9, self.now, self.cfg)
        self.assertEqual((frac, reason), (1.0, "HARD_STOP"))

    def test_tp1_trailing_and_profit_lock(self):
        engine.execute_buy(self.state, self.cand, 100.0, 1_000_000.0, self.now, self.cfg, "BULL", [])
        pos = self.state["positions"][0]
        # +20% 도달 → 수익보호(102) + 트레일(120*0.92=110.4) + TP1 40%
        engine.update_risk_levels(pos, 120.0, self.cfg)
        self.assertGreaterEqual(pos["stop_price"], 110.0)
        frac, reason = engine.plan_exit(pos, 120.0, self.now, self.cfg)
        self.assertEqual(reason, "TAKE_PROFIT_1")
        self.assertAlmostEqual(frac, 0.40)
        trades = []
        engine.execute_sell(self.state, pos, 120.0, frac, reason, self.now, self.cfg, trades)
        pos["tp1_done"] = True
        self.assertAlmostEqual(pos["qty"], self.state["positions"][0]["qty"])
        self.assertAlmostEqual(pos["qty"], (1_000_000.0 / (100.0 * 1.0015)) * 0.60, places=2)
        # 고점 유지 후 하락 → 트레일 스톱
        engine.update_risk_levels(pos, 118.0, self.cfg)
        self.assertIsNone(engine.plan_exit(pos, 118.0, self.now, self.cfg))
        frac2, reason2 = engine.plan_exit(pos, 110.0, self.now, self.cfg)
        self.assertEqual((frac2, reason2), (1.0, "TRAIL_STOP"))

    def test_time_stop(self):
        engine.execute_buy(self.state, self.cand, 100.0, 1_000_000.0, self.now, self.cfg, "BULL", [])
        pos = self.state["positions"][0]
        pos["opened_at_kst"] = engine.iso_kst(self.now - timedelta(hours=80))
        engine.update_risk_levels(pos, 102.0, self.cfg)       # +2% (< +5%)
        frac, reason = engine.plan_exit(pos, 102.0, self.now, self.cfg)
        self.assertEqual((frac, reason), (1.0, "TIME_STOP"))

    def test_apply_status(self):
        engine.apply_status(self.state, 10_000_000.0, self.now, self.cfg)
        self.assertEqual(self.state["meta"]["status"], "TARGET_REACHED")
        st2 = engine.new_state(self.cfg, self.now)
        engine.apply_status(st2, 0.0, self.now, self.cfg)
        self.assertEqual(st2["meta"]["status"], "ELIMINATED")


class RegimeTest(unittest.TestCase):
    def setUp(self):
        self.cfg = engine.load_config()
        # 오래된 → 최신, 완료 일봉 25개 (완만한 상승)
        self.completed = [_candle(100 + i, 100 + i, 100 + i, 100 + i) for i in range(25)]

    def test_bull(self):
        tick = {"signed_change_rate": 0.02}
        r = engine.compute_btc_regime(self.cfg, 132.0, tick, self.completed)
        self.assertEqual(r["regime"], "BULL")
        self.assertEqual(r["table"]["max_positions"], 4)

    def test_crash(self):
        tick = {"signed_change_rate": -0.07}
        r = engine.compute_btc_regime(self.cfg, 100.0, tick, self.completed)
        self.assertEqual(r["regime"], "CRASH")
        self.assertEqual(r["table"]["max_positions"], 0)

    def test_bear(self):
        # 20일선 아래 + 3일 -5% → BEAR
        tick = {"signed_change_rate": -0.01}
        r = engine.compute_btc_regime(self.cfg, 110.0, tick, self.completed)
        self.assertEqual(r["regime"], "BEAR")


class FileTest(unittest.TestCase):
    def test_atomic_write_json(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "state.json"
            engine.atomic_write_json(p, {"a": 1, "한글": "값"})
            self.assertEqual(json.loads(p.read_text(encoding="utf-8")), {"a": 1, "한글": "값"})
            self.assertEqual([x.name for x in Path(d).iterdir()], ["state.json"])

    def test_equity_header_written_once(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "equity.csv"
            row = {k: "" for k in engine.EQUITY_HEADER}
            row.update({"ts_kst": "t1", "equity_krw": 1})
            engine.append_equity_row(p, row)
            row["ts_kst"] = "t2"
            engine.append_equity_row(p, row)
            lines = p.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 3)
            self.assertTrue(lines[0].startswith("ts_kst,"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
