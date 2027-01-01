#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
전략 v1.2 (2027-01-01) 시험 — config 4개 수치와 경계 동작을 실제 engine/strategy 코드로 검증한다.

① universe.max_spread_pct 0.35 → 0.50: 스프레드 0.45%(구 상한 0.35% 에서는 차단) 통과, 0.55% 차단.
   깊이 점검(depth_check)은 그대로 — 스프레드가 통과해도 얕은 책은 DEPTH_THIN.
② perp.long.min_score 70 → 65 · min_wpi5 15 → 10: 점수 65·WPI5 10 경계 통과, 64.9·WPI5 9.9 차단,
   BTC BULL 국면 조건은 그대로.
③ warmup.warmup_hours 24 → 12: 11시간 59분에는 워밍업(2슬롯×20%·최대 40%), 정확히 12시간
   (2027-01-01 21:00 KST)부터 BULL 4슬롯×24%·최대 94% 로 해제. warmup.note 날짜도 1/1 09:00~21:00 KST.
"""
from __future__ import annotations

import sys
import unittest
from datetime import timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
FINALS = HERE.parent
sys.path.insert(0, str(FINALS))
sys.path.insert(0, str(HERE))

from core import make_quote, to_kst, ts_ms  # noqa: E402
import engine as E  # noqa: E402
import strategy as st  # noqa: E402

T0 = to_kst("2027-01-01T09:00:00+09:00")
INST = "X-USDT-SWAP"


class V12ConfigValuesTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()

    def test_v12_four_values(self):
        self.assertAlmostEqual(self.cfg["universe"]["max_spread_pct"], 0.50)
        self.assertAlmostEqual(self.cfg["perp"]["long"]["min_score"], 65.0)
        self.assertAlmostEqual(self.cfg["perp"]["long"]["min_wpi5"], 10.0)
        self.assertEqual(self.cfg["warmup"]["warmup_hours"], 12)

    def test_depth_check_and_warmup_caps_unchanged(self):
        dc = self.cfg["universe"]["depth_check"]
        self.assertTrue(dc["enabled"])
        self.assertAlmostEqual(dc["min_fill_ratio"], 0.99)
        self.assertAlmostEqual(dc["max_impact_pct"], 0.35)
        self.assertEqual(dc["max_age_ms"], 5000)
        w = self.cfg["warmup"]
        self.assertEqual(w["warmup_max_slots"], 2)
        self.assertAlmostEqual(w["warmup_slot_pct"], 0.20)
        self.assertAlmostEqual(w["warmup_max_exposure_pct"], 0.40)
        self.assertIn("2027-01-01 09:00 ~ 2027-01-01 21:00 KST", w["note"])
        self.assertNotIn("2027-01-03", w["note"])

    def test_safety_guards_and_other_limits_unchanged(self):
        g = self.cfg["entry_guards"]
        self.assertTrue(g["quote_5s_order_time_verified"])
        self.assertTrue(g["perp_ctval_unit_verified"])
        lc = self.cfg["perp"]["long"]
        self.assertTrue(lc["enabled"])
        self.assertTrue(lc["require_btc_bull"])
        self.assertAlmostEqual(lc["min_chg24_pct"], 0.0)
        self.assertAlmostEqual(lc["max_chg24_pct"], 20.0)
        self.assertAlmostEqual(lc["min_vol_ratio"], 1.5)
        # 선물 OKX 스프레드 상한(0.15%)은 v1.2 대상 아님 — 그대로
        self.assertAlmostEqual(self.cfg["perp"]["max_spread_pct"], 0.15)


class V12SpotSpreadTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()

    def _gate(self, ask, bid, ask_qty=1_000_000):
        quote = make_quote("upbit", "KRW-X", "spot", [[ask, ask_qty]], [[bid, 1_000_000]],
                           ts_ms(T0), ts_ms(T0), seq=1)
        row = {"market": "KRW-X", "coin": "X", "score": 70.0, "rejects": []}
        fin = st.spot_depth_gate(row, quote, self.cfg, ts_ms(T0), 1_000_000, 5_000_000)
        return row, fin

    def test_spread_0_45_passes_now(self):
        row, fin = self._gate(100.225, 99.775)
        self.assertAlmostEqual(fin["spread_pct"], 0.45, places=3)
        self.assertEqual(row["rejects"], [])
        self.assertTrue(fin["depth_checked"])
        self.assertAlmostEqual(fin["depth_fill_ratio"], 1.0, places=6)
        self.assertAlmostEqual(fin["book_impact_pct"], 0.0, places=6)

    def test_old_limit_0_40_now_passes(self):
        # 구 v1.1 상한 0.35% 로는 막혔을 0.40%
        row, fin = self._gate(100.2, 99.8)
        self.assertAlmostEqual(fin["spread_pct"], 0.40, places=3)
        self.assertEqual(row["rejects"], [])

    def test_spread_0_55_still_rejected(self):
        row, fin = self._gate(100.275, 99.725)
        self.assertAlmostEqual(fin["spread_pct"], 0.55, places=3)
        self.assertEqual(row["rejects"], ["SPREAD_WIDE_FINALS"])

    def test_depth_check_still_blocks_thin_book(self):
        # 스프레드는 0.45% 로 통과해도 잔량이 얕으면 DEPTH_THIN (깊이 점검 유지)
        row, fin = self._gate(100.225, 99.775, ask_qty=5)
        self.assertIn("DEPTH_THIN", row["rejects"])
        self.assertTrue(fin["depth_checked"])
        self.assertLess(fin["depth_fill_ratio"], 0.99)


class _FundingMD:
    def okx_funding_rate(self, inst):
        return {"funding_rate_pct": 0.005, "funding_time_ms": ts_ms(T0),
                "next_funding_time_ms": ts_ms(T0) + 3600_000}


class V12PerpLongThresholdTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.swaps = {}
        self.tickers = {}
        self.oi = {}
        for coin in ("X", "Y"):
            inst = f"{coin}-USDT-SWAP"
            self.swaps[coin] = {"inst_id": inst, "ct_val": 1.0, "lot_sz": 1.0, "min_sz": 1.0}
            self.tickers[inst] = {"last": 10.0, "vol_ccy24h": 1_000_000}   # 24h $10M ≥ $5M
            self.oi[inst] = {"oi_usd": 2_000_000.0}                         # OI $2M ≥ $1M

    @staticmethod
    def _row(score, wpi5, coin="X", chg24=5.0, vol_ratio=1.5):
        return {"passed": True, "rejects": [], "market": f"KRW-{coin}", "coin": coin,
                "score": score, "wpi5": wpi5, "chg24": chg24, "vol_ratio": vol_ratio}

    @staticmethod
    def _quotes():
        out = {}
        for coin in ("X", "Y"):
            inst = f"{coin}-USDT-SWAP"
            out[inst] = make_quote("okx", inst, "swap", [[10.0, 10000]], [[9.999, 10000]],
                                   ts_ms(T0), ts_ms(T0), seq=1)
        return out

    def _build(self, rows, regime="BULL"):
        return st.build_long_candidates_finals(
            self.cfg, rows, self.swaps, self.tickers, self.oi, {"regime": regime},
            self._quotes(), ts_ms(T0), 100.0)

    def test_score_65_and_wpi5_10_boundary_passes(self):
        out = self._build([self._row(65.0, 10.0)])
        self.assertEqual([c["coin"] for c in out], ["X"])
        self.assertEqual(out[0]["side"], "long")
        self.assertEqual(out[0]["okx_inst"], INST)

    def test_relaxed_values_that_v11_rejected_now_pass(self):
        # v1.1 (70점·WPI5 15) 이면 둘 다 탈락했을 값 — v1.2 에서는 통과
        out = self._build([self._row(66.5, 12.0), self._row(85.0, 15.0, coin="Y")])
        self.assertEqual(sorted(c["coin"] for c in out), ["X", "Y"])
        self.assertEqual(sorted((c["coin"], c["score_long"]) for c in out),
                         [("X", 66.5), ("Y", 85.0)])

    def test_score_64_9_rejected(self):
        self.assertEqual(self._build([self._row(64.9, 20.0)]), [])

    def test_wpi5_9_9_rejected(self):
        self.assertEqual(self._build([self._row(80.0, 9.9)]), [])

    def test_other_hard_filters_unchanged(self):
        # chg24 20% 초과 · vol_ratio 1.5 미만 · non-BULL 국면은 그대로 차단
        self.assertEqual(self._build([self._row(80.0, 20.0, chg24=20.1)]), [])
        self.assertEqual(self._build([self._row(80.0, 20.0, vol_ratio=1.49)]), [])
        self.assertEqual(self._build([self._row(80.0, 20.0)], regime="NEUTRAL"), [])

    def test_finish_long_passes_funding_and_depth_intact(self):
        base = self._build([self._row(65.0, 10.0)])
        out = st.finish_long_candidates(_FundingMD(), self.cfg, base, self._quotes(),
                                        ts_ms(T0), 100.0)
        self.assertEqual(len(out), 1)
        self.assertAlmostEqual(out[0]["funding_pct_8h"], 0.005)
        self.assertAlmostEqual(out[0]["spread_pct"], 0.01, places=4)
        self.assertAlmostEqual(out[0]["depth_fill_ratio"], 1.0, places=6)


class V12WarmupBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.state = E.new_state(self.cfg, 1, T0)
        self.bull = dict(self.cfg["btc_regime"]["table"]["BULL"])

    def test_11h59m_still_warmup(self):
        t = T0 + timedelta(hours=11, minutes=59)
        self.assertTrue(E.warmup_active(self.cfg, self.state, t))
        tbl = E.apply_warmup_table(self.cfg, self.state, t, self.bull)
        self.assertEqual((tbl["max_positions"], tbl["slot_pct"], tbl["max_exposure_pct"]),
                         (2, 20.0, 40.0))
        self.assertTrue(tbl.get("warmup_cap_applied"))

    def test_12h00m_21_kst_released_to_bull_table(self):
        t = to_kst("2027-01-01T21:00:00+09:00")
        self.assertEqual(t, T0 + timedelta(hours=12))
        self.assertFalse(E.warmup_active(self.cfg, self.state, t))
        tbl = E.apply_warmup_table(self.cfg, self.state, t, self.bull)
        self.assertEqual(tbl, self.bull)
        self.assertEqual((tbl["max_positions"], tbl["slot_pct"], tbl["max_exposure_pct"]),
                         (4, 24.0, 94.0))

    def test_old_24h_boundary_no_longer_applies(self):
        # v1.1 의 24시간이면 23:59 에도 워밍업이었어야 한다 — 이제는 아니다
        self.assertNotEqual(self.cfg["warmup"]["warmup_hours"], 24)
        self.assertFalse(E.warmup_active(self.cfg, self.state, T0 + timedelta(hours=23, minutes=59)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
