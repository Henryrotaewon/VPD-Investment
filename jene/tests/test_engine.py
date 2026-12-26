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


class SignalWeightTest(unittest.TestCase):
    """v1.1.0 (A): VPD 스캔 신선도에 따른 가중치 감가·재가중."""

    def setUp(self):
        self.cfg = engine.load_config()
        self.now = engine.to_kst("2026-12-25T08:30:00+09:00")

    def test_weight_profiles_sum_to_one(self):
        s = self.cfg["signal"]
        self.assertAlmostEqual(sum(s["weights"].values()), 1.0, places=6)
        self.assertAlmostEqual(sum(s["stale_vpd"]["stale_weights"].values()), 1.0, places=6)
        self.assertIn("rs", s["weights"])
        self.assertIn("rs", s["stale_vpd"]["stale_weights"])

    def test_fresh_vpd_uses_base_weights(self):
        r = engine.resolve_signal_weights(self.cfg, "2026-12-25 07:24:14 KST", self.now, True)
        self.assertEqual(r["profile"], "fresh")
        self.assertFalse(r["vpd_stale"])
        self.assertAlmostEqual(r["vpd_age_hours"], 1.1, places=1)
        self.assertEqual(r["weights"], self.cfg["signal"]["weights"])

    def test_stale_vpd_profile_equals_base_weights(self):
        # v1.2.0: VPD 가중치 0% → 낡은 스캔(stale_vpd) 프로파일도 기본 가중치와 동일
        # 2026-12-24 07:28 KST → 25시간 경과
        r = engine.resolve_signal_weights(self.cfg, "2026-12-24 07:28:21 KST", self.now, True)
        self.assertEqual(r["profile"], "stale_vpd")
        self.assertTrue(r["vpd_stale"])
        self.assertEqual(r["weights"]["vpd"], 0.0)
        self.assertEqual(r["weights"], self.cfg["signal"]["weights"])
        self.assertAlmostEqual(sum(r["weights"].values()), 1.0, places=6)

    def test_missing_vpd_zero_weight(self):
        r = engine.resolve_signal_weights(self.cfg, None, self.now, False)
        self.assertEqual(r["profile"], "vpd_unavailable")
        self.assertEqual(r["weights"]["vpd"], 0.0)
        self.assertAlmostEqual(sum(r["weights"].values()), 1.0, places=6)

    def test_vpd_zero_weight_profiles_score_identically(self):
        # VPD만 높고 실시간 신호가 없는 종목은 프로파일과 무관하게 0에 가까운 점수(가중치 VPD 0%)
        vpd_only = {"vpd": 100, "wpi5": 0, "vwpi5": 0, "vol_ratio": 1.0, "chg24": -10.0,
                    "val24_krw": 3e8, "rs_score": 0.0}
        live_strong = {"vpd": 0, "wpi5": 50, "vwpi5": 30, "vol_ratio": 4.0, "chg24": 10.0,
                       "val24_krw": 3e10, "rs_score": 1.0}
        fresh = self.cfg["signal"]["weights"]
        stale = self.cfg["signal"]["stale_vpd"]["stale_weights"]
        v_fresh, parts_v = engine.score_candidate(vpd_only, self.cfg, fresh)
        v_stale, _ = engine.score_candidate(vpd_only, self.cfg, stale)
        l_fresh, _ = engine.score_candidate(live_strong, self.cfg, fresh)
        l_stale, _ = engine.score_candidate(live_strong, self.cfg, stale)
        self.assertEqual(v_fresh, v_stale)      # 프로파일 무관 동일 점수
        self.assertEqual(l_fresh, l_stale)
        self.assertEqual(parts_v["vpd"], 1.0)   # VPD 부품값은 계산되지만 가중치 0 → 점수 기여 없음
        self.assertLess(v_stale, 10.0)
        self.assertGreater(l_stale, 90.0)

    def test_parse_kst_suffix(self):
        a = engine.parse_kst("2026-12-25 07:24:14 KST")
        self.assertIsNotNone(a)
        self.assertEqual(a.hour, 7)
        self.assertIsNone(engine.parse_kst("not-a-date"))


class RelativeStrengthTest(unittest.TestCase):
    """v1.1.0 (B): BTC 대비 상대강도 + Bithumb·Binance 교차 확인."""

    def setUp(self):
        self.cfg = engine.load_config()

    def test_leader_scores_above_laggard(self):
        leader, _, _, _ = engine.rs_score(20.0, {}, self.cfg)
        neutral, _, _, _ = engine.rs_score(0.0, {}, self.cfg)
        laggard, _, _, _ = engine.rs_score(-15.0, {}, self.cfg)
        self.assertEqual(leader, 1.0)
        self.assertLess(laggard, neutral)
        self.assertLess(neutral, leader)
        self.assertEqual(laggard, 0.0)

    def test_multi_venue_confirmation_bonus(self):
        both, n, c, bonus_all = engine.rs_score(10.0, {"bithumb": 5.0, "binance": 3.0}, self.cfg)
        none_confirm, n2, c2, bonus_none = engine.rs_score(10.0, {"bithumb": -1.0, "binance": -2.0}, self.cfg)
        one, _, _, bonus_one = engine.rs_score(10.0, {"bithumb": 5.0, "binance": -2.0}, self.cfg)
        self.assertEqual((n, c), (2, 2))
        self.assertEqual((n2, c2), (2, 0))
        self.assertEqual(bonus_none, 0.0)
        self.assertAlmostEqual(both - none_confirm, bonus_all, places=6)
        self.assertGreater(bonus_all, bonus_one)
        self.assertGreater(bonus_one, 0.0)

    def test_rs_changes_candidate_score(self):
        base = {"vpd": 40, "wpi5": 30, "vwpi5": 10, "vol_ratio": 3.0, "chg24": 8.0,
                "val24_krw": 1e10}
        s_lead, _ = engine.score_candidate(dict(base, rs_score=1.0), self.cfg)
        s_lag, _ = engine.score_candidate(dict(base, rs_score=0.0), self.cfg)
        self.assertGreater(s_lead, s_lag)
        self.assertAlmostEqual(s_lead - s_lag, 100 * self.cfg["signal"]["weights"]["rs"], places=1)

    def test_btc_trend_alignment(self):
        self.assertTrue(engine.btc_trend_alignment({"upbit": 3.9, "binance": 3.7, "bithumb": 3.4}))
        self.assertFalse(engine.btc_trend_alignment({"upbit": 3.9, "binance": -0.5}))
        self.assertIsNone(engine.btc_trend_alignment({"upbit": 3.9}))


class _FakeMD:
    def __init__(self, candles):
        self.candles = candles

    def daily_candles(self, market, count=15):
        return self.candles[market]

    def orderbooks(self, markets):
        return {}


class VenueConfirmIntegrationTest(unittest.TestCase):
    """build_candidates에서 Bithumb·Binance 확인 가점이 실제 점수에 반영된다."""

    def test_venue_confirmation_boosts_score_in_build_candidates(self):
        cfg = engine.load_config()
        now = engine.to_kst("2026-12-25T08:30:00+09:00")
        c = [_candle(100, 101, 80, 100, val=1e9) for _ in range(15)]
        md = _FakeMD({"KRW-ALPHA": c, "KRW-BETA": c})
        tickers = {
            "KRW-BTC": {"market": "KRW-BTC", "trade_price": 1000.0, "signed_change_rate": 0.04, "acc_trade_price_24h": 1.0e9},
            "KRW-ALPHA": {"market": "KRW-ALPHA", "trade_price": 114.0, "signed_change_rate": 0.14, "acc_trade_price_24h": 1.0e10},
            "KRW-BETA": {"market": "KRW-BETA", "trade_price": 114.0, "signed_change_rate": 0.14, "acc_trade_price_24h": 1.0e10},
        }
        vpd = {"asof_kst": "2026-12-25 07:24:14 KST", "available": True, "rows": {}}
        venue_maps = {"bithumb": {"ALPHA": {"chg24_pct": 15.0}, "BETA": {"chg24_pct": 4.0}},
                      "binance": {"ALPHA": {"chg24_pct": 15.0}, "BETA": {"chg24_pct": 4.0}},
                      "btc_chg24": {"bithumb": 4.0, "binance": 4.0}}
        w = engine.resolve_signal_weights(cfg, vpd["asof_kst"], now, True)["weights"]
        rows = engine.build_candidates(md, cfg, tickers, vpd, now, btc_chg24=4.0,
                                       venue_maps=venue_maps, weights=w)
        by = {r["coin"]: r for r in rows}
        self.assertEqual(by["ALPHA"]["rs_venues"], {"bithumb": 11.0, "binance": 11.0})
        self.assertEqual((by["ALPHA"]["rs_venues_n"], by["ALPHA"]["rs_confirm_n"]), (2, 2))
        self.assertEqual((by["BETA"]["rs_venues_n"], by["BETA"]["rs_confirm_n"]), (2, 0))
        self.assertAlmostEqual(by["ALPHA"]["rs_pct"], 10.0, places=2)
        self.assertAlmostEqual(by["ALPHA"]["score"] - by["BETA"]["score"],
                               100 * w["rs"] * 0.10, places=1)
        self.assertTrue(by["ALPHA"]["passed"])


class RotationTest(unittest.TestCase):
    """v1.1.0 (C): 정체 슬롯 보수적 로테이션."""

    def setUp(self):
        self.cfg = engine.load_config()
        self.now = engine.to_kst("2026-12-25T13:30:00+09:00")

    def _state_with_pos(self, opened_hours_ago=40, entry_score=60.0):
        st = engine.new_state(self.cfg, self.now)
        pos = {"market": "KRW-OLD", "coin": "OLD", "qty": 100.0, "entry_price": 100.0,
               "cost_krw": 10000.0, "opened_at_kst": engine.iso_kst(self.now - timedelta(hours=opened_hours_ago)),
               "peak_price": 100.0, "stop_price": 94.0, "score": entry_score,
               "tp1_done": False, "tp2_done": False, "last_price": 100.0}
        st["positions"].append(pos)
        return st

    @staticmethod
    def _cand(market="KRW-NEW", score=80.0):
        return {"market": market, "coin": market[4:], "score": score, "passed": True, "rejects": []}

    def test_rotates_stagnant_slot_with_much_stronger_candidate(self):
        st = self._state_with_pos()
        out = engine.plan_rotation(st, [self._cand(score=80.0)], {"KRW-OLD": {"trade_price": 101.0}}, self.now, self.cfg)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][0]["market"], "KRW-OLD")
        self.assertEqual(out[0][1]["market"], "KRW-NEW")

    def test_no_rotation_before_24h(self):
        st = self._state_with_pos(opened_hours_ago=23)
        out = engine.plan_rotation(st, [self._cand(score=90.0)], {"KRW-OLD": {"trade_price": 101.0}}, self.now, self.cfg)
        self.assertEqual(out, [])

    def test_rotation_band_boundaries(self):
        st = self._state_with_pos()
        # v1.2.0 밴드 −5.0%~+2.0% 밖 → 교체 안 함 (+2.1%, +3.0%, −5.1%, −6.0%)
        for px in (102.1, 103.0, 94.9, 94.0):
            out = engine.plan_rotation(st, [self._cand(score=90.0)], {"KRW-OLD": {"trade_price": px}}, self.now, self.cfg)
            self.assertEqual(out, [], msg=f"px={px}")
        # 밴드 안 → 교체 (+1.9%, −2.0%, −4.0%, −4.9% — ±1.5% 밖으로 밀린 패배 슬롯 포함)
        for px in (101.9, 98.0, 96.0, 95.1):
            out = engine.plan_rotation(st, [self._cand(score=90.0)], {"KRW-OLD": {"trade_price": px}}, self.now, self.cfg)
            self.assertEqual(len(out), 1, msg=f"px={px}")

    def test_score_gap_and_candidate_threshold(self):
        px_map = {"KRW-OLD": {"trade_price": 100.5}}
        # 후보 79.0: 보유 진입점수 60과 격차는 19점이지만 후보 점수 칼라 80 미달 → 교체 안 함
        st = self._state_with_pos(entry_score=60.0)
        self.assertEqual(engine.plan_rotation(st, [self._cand(score=79.0)], px_map, self.now, self.cfg), [])
        # 후보 80.0 vs 보유 진입점수 73.0 → 격차 7 < 8 → 교체 안 함
        st2 = self._state_with_pos(entry_score=73.0)
        self.assertEqual(engine.plan_rotation(st2, [self._cand(score=80.0)], px_map, self.now, self.cfg), [])
        # 후보 80.0 vs 보유 진입점수 72.0 → 격차 정확히 8 → 교체
        st3 = self._state_with_pos(entry_score=72.0)
        self.assertEqual(len(engine.plan_rotation(st3, [self._cand(score=80.0)], px_map, self.now, self.cfg)), 1)

    def test_rotation_sell_charges_round_trip_cost(self):
        st = engine.new_state(self.cfg, self.now)
        cand = {"market": "KRW-OLD", "coin": "OLD", "score": 60.0, "vpd": 0.0, "wpi5": 30.0, "vwpi5": 10.0,
                "vol_ratio": 3.0, "chg24": 5.0, "wick_status": "BULLISH_WICK"}
        engine.execute_buy(st, cand, 100.0, 1_000_000.0, self.now, self.cfg, "BULL", [])
        pos = st["positions"][0]
        pos["opened_at_kst"] = engine.iso_kst(self.now - timedelta(hours=40))
        trades = []
        rec = engine.execute_sell(st, pos, 101.0, 1.0, "SLOT_ROTATION", self.now, self.cfg, trades)
        # +1.0% 가격 상승에서 왕복 비용 0.30% 차감 → 실현 약 +0.70%
        self.assertAlmostEqual(rec["pnl_pct"], 0.70, delta=0.02)
        self.assertAlmostEqual(rec["fee_krw"] / rec["notional_krw"] * 100, 0.05, places=3)
        self.assertAlmostEqual(rec["slippage_krw"] / rec["notional_krw"] * 100, 0.10, places=3)
        self.assertEqual(st["positions"], [])
        self.assertIn("KRW-OLD", st["cooldowns"])

    def test_time_stop_still_applies_at_72h(self):
        st = engine.new_state(self.cfg, self.now)
        cand = {"market": "KRW-OLD", "coin": "OLD", "score": 60.0, "vpd": 0.0, "wpi5": 30.0, "vwpi5": 10.0,
                "vol_ratio": 3.0, "chg24": 5.0, "wick_status": "BULLISH_WICK"}
        engine.execute_buy(st, cand, 100.0, 1_000_000.0, self.now, self.cfg, "BULL", [])
        pos = st["positions"][0]
        pos["opened_at_kst"] = engine.iso_kst(self.now - timedelta(hours=73))
        frac, reason = engine.plan_exit(pos, 101.0, self.now, self.cfg)
        self.assertEqual((frac, reason), (1.0, "TIME_STOP"))


class LedgerPreservationTest(unittest.TestCase):
    """절대 원칙: 기존 장부(포지션 평단·수량·원가, 이전 trades/equity 행)는 보존."""

    def test_load_state_keeps_existing_positions_and_adds_defaults(self):
        cfg = engine.load_config()
        now = engine.to_kst("2026-12-25T08:30:00+09:00")
        legacy = {
            "meta": {"engine_version": "1.0.0", "runs": 2},
            "cash_krw": 560711.2,
            "positions": [{"market": "KRW-CELO", "coin": "CELO", "qty": 17106.0310942,
                           "entry_price": 71.0, "cost_krw": 1216350.0,
                           "opened_at_kst": "2026-12-25T01:25:24+09:00"}],
            "realized_pnl_krw": 0.0, "fees_paid_krw": 2216.3, "slippage_paid_krw": 4432.6,
        }
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "state.json"
            p.write_text(json.dumps(legacy), encoding="utf-8")
            st = engine.load_state(p, cfg, now)
        pos = st["positions"][0]
        self.assertEqual(pos["qty"], 17106.0310942)
        self.assertEqual(pos["entry_price"], 71.0)
        self.assertEqual(pos["cost_krw"], 1216350.0)
        self.assertEqual(st["cash_krw"], 560711.2)
        self.assertEqual(st["meta"]["engine_version"], "1.0.0")  # load_state는 기존 값을 덮어쓰지 않음
        self.assertIn("stats", st)
        self.assertIn("signal_state", st)
        self.assertEqual(st["stats"]["closed_trades"], 0)

    def test_append_only_ledgers_keep_previous_bytes(self):
        with tempfile.TemporaryDirectory() as d:
            eq = Path(d) / "equity.csv"
            tr = Path(d) / "trades.jsonl"
            row = {k: "" for k in engine.EQUITY_HEADER}
            row.update({"ts_kst": "2026-12-25T01:25:24+09:00", "equity_krw": 4993351.0})
            engine.append_equity_row(eq, row)
            engine.append_jsonl(tr, {"type": "fill", "side": "BUY", "market": "KRW-CELO"})
            before_eq = eq.read_bytes()
            before_tr = tr.read_bytes()
            row.update({"ts_kst": "2026-12-25T08:30:00+09:00", "equity_krw": 5000000.0})
            engine.append_equity_row(eq, row)
            engine.append_jsonl(tr, {"type": "decision", "side": "HOLD"})
            self.assertTrue(eq.read_bytes().startswith(before_eq))
            self.assertTrue(tr.read_bytes().startswith(before_tr))
            self.assertEqual(len(tr.read_text(encoding="utf-8").strip().splitlines()), 2)

    def test_existing_risk_and_filter_rules_unchanged(self):
        cfg = engine.load_config()
        rk, uni, sig = cfg["risk"], cfg["universe"], cfg["signal"]
        self.assertEqual(cfg["version"], "1.2.0")
        self.assertEqual(rk["hard_stop_pct"], 6.0)
        self.assertEqual(rk["profit_lock_trigger_pct"], 8.0)
        self.assertEqual(rk["profit_lock_floor_pct"], 2.0)
        self.assertEqual(rk["tp1_pct"], 18.0)
        self.assertEqual(rk["tp1_sell_fraction"], 0.40)
        self.assertEqual(rk["tp2_pct"], 45.0)
        self.assertEqual(rk["tp2_sell_fraction"], 0.30)
        self.assertEqual(rk["trail_pct"], 8.0)
        self.assertEqual(rk["trail_tight_pct"], 6.0)
        self.assertEqual(rk["max_hold_hours"], 72.0)
        self.assertEqual(rk["time_stop_min_gain_pct"], 5.0)
        self.assertEqual(uni["max_spread_pct"], 0.8)
        self.assertEqual(uni["min_completed_days"], 10)
        self.assertEqual(len(cfg["stablecoins"]), 20)
        self.assertEqual(sig["min_entry_score"], 60)
        self.assertEqual(sig["min_wpi5"], 8)
        self.assertEqual(cfg["costs"]["upbit_fee_pct"], 0.05)
        self.assertEqual(cfg["costs"]["slippage_pct"], 0.10)
        self.assertNotIn("bitget", [str(v).lower() for v in cfg["exchange"].get("reference", [])])


class V120UniverseTest(unittest.TestCase):
    """v1.2.0 (P1): VPD 독립화 — volume_top 유니버스 + VPD 가중치 0."""

    def _tickers(self):
        def tk(m, vol, chg=0.05):
            return {"market": m, "trade_price": 100.0, "signed_change_rate": chg, "acc_trade_price_24h": vol}
        return {
            "KRW-USDT": tk("KRW-USDT", 9e11, 0.0),    # 스테이블코인 → 제외
            "KRW-XAUT": tk("KRW-XAUT", 8e11, 0.0),    # exclude_coins → 제외
            "KRW-BIG1": tk("KRW-BIG1", 5e10),         # VPD 스캔에 없는 비-VPD 종목
            "KRW-BIG2": tk("KRW-BIG2", 4e10),
            "KRW-SMALL": tk("KRW-SMALL", 1e10),
        }

    def _md(self):
        c = [_candle(100, 101, 80, 100, val=1e9) for _ in range(15)]
        return _FakeMD({m: c for m in ("KRW-BIG1", "KRW-BIG2", "KRW-SMALL")})

    def test_universe_volume_top_includes_non_vpd_names(self):
        cfg = json.loads(json.dumps(engine.load_config()))
        cfg["universe"]["universe_mode"] = "volume_top"
        cfg["universe"]["top_volume_n"] = 2
        vpd = {"asof_kst": "2026-12-26 07:25:12 KST", "available": True,
               "rows": {"KRW-BIG2": {"vpd": 70.0}, "KRW-SMALL": {"vpd": 80.0}}}
        now = engine.to_kst("2026-12-26T09:30:00+09:00")
        rows = engine.build_candidates(self._md(), cfg, self._tickers(), vpd, now,
                                       btc_chg24=1.0, weights=cfg["signal"]["weights"])
        by = {r["coin"]: r for r in rows}
        # 거래대금 상위 2종목(스테이블·XAUT 제외, VPD≥55 게이트 없음)
        self.assertEqual(set(by), {"BIG1", "BIG2"})
        self.assertEqual(by["BIG1"]["vpd"], 0.0)        # 비-VPD 종목도 후보로 편입(VPD는 참고 표시용)
        self.assertEqual(by["BIG2"]["vpd"], 70.0)
        self.assertNotIn("SMALL", by)                    # 거래대금 3위 탈락

    def test_legacy_universe_fallback(self):
        # universe_mode 키가 없는 레거시 설정: VPD≥55 + 거래대금 상위 extra 방식 그대로
        cfg = json.loads(json.dumps(engine.load_config()))
        cfg["universe"].pop("universe_mode", None)
        cfg["universe"]["top_volume_extra"] = 1
        vpd = {"asof_kst": "2026-12-26 07:25:12 KST", "available": True,
               "rows": {"KRW-BIG2": {"vpd": 70.0}, "KRW-SMALL": {"vpd": 80.0}, "KRW-LOW": {"vpd": 30.0}}}
        now = engine.to_kst("2026-12-26T09:30:00+09:00")
        rows = engine.build_candidates(self._md(), cfg, self._tickers(), vpd, now,
                                       btc_chg24=1.0, weights=cfg["signal"]["weights"])
        by = {r["coin"]: r for r in rows}
        # VPD≥55: BIG2·SMALL + 거래대금 추가 1종목: BIG1
        self.assertEqual(set(by), {"BIG1", "BIG2", "SMALL"})

    def test_weight_profile_vpd_zero_and_profiles_identical(self):
        cfg = engine.load_config()
        w = cfg["signal"]["weights"]
        self.assertEqual(w["vpd"], 0.0)
        self.assertAlmostEqual(sum(w.values()), 1.0, places=6)
        self.assertAlmostEqual(w["wick"], 0.293, places=6)
        self.assertAlmostEqual(w["volume"], 0.227, places=6)
        self.assertAlmostEqual(w["momentum"], 0.147, places=6)
        self.assertAlmostEqual(w["liquidity"], 0.133, places=6)
        self.assertAlmostEqual(w["rs"], 0.200, places=6)
        now = engine.to_kst("2026-12-26T09:30:00+09:00")
        profs = [engine.resolve_signal_weights(cfg, "2026-12-26 07:25:12 KST", now, True),
                 engine.resolve_signal_weights(cfg, "2026-12-24 07:25:12 KST", now, True),
                 engine.resolve_signal_weights(cfg, None, now, False)]
        self.assertEqual([p["profile"] for p in profs], ["fresh", "stale_vpd", "vpd_unavailable"])
        for p in profs:
            self.assertEqual(p["weights"], w)

    def test_score_monotonic_without_vpd(self):
        cfg = engine.load_config()
        base = {"vpd": 0, "wpi5": 20, "vwpi5": -5, "vol_ratio": 2.0, "chg24": 2.0,
                "val24_krw": 1e10, "rs_score": 0.3}
        s0, _ = engine.score_candidate(base, cfg)
        for k, v in (("wpi5", 40), ("vol_ratio", 6.0), ("chg24", 10.0), ("rs_score", 0.9)):
            s1, _ = engine.score_candidate(dict(base, **{k: v}), cfg)
            self.assertGreater(s1, s0, msg=k)
        # VPD를 100으로 올려도 점수는 그대로 (가중치 0%)
        s_hi, _ = engine.score_candidate(dict(base, vpd=100), cfg)
        self.assertEqual(s_hi, s0)
        self.assertEqual(cfg["signal"]["min_entry_score"], 60)
        self.assertEqual(cfg["universe"]["universe_mode"], "volume_top")
        self.assertEqual(cfg["universe"]["top_volume_n"], 60)


class RotationV120Test(unittest.TestCase):
    """v1.2.0 (P2): 로테이션 사각지대 수정 — 24h·밴드 −5~+2%·후보 80·갭 8·회차당 최대 1건."""

    def setUp(self):
        self.cfg = engine.load_config()
        self.now = engine.to_kst("2026-12-26T09:51:00+09:00")

    def _st(self, entries):
        st = engine.new_state(self.cfg, self.now)
        for m, h, s in entries:
            st["positions"].append({
                "market": m, "coin": m[4:], "qty": 100.0, "entry_price": 100.0, "cost_krw": 10000.0,
                "opened_at_kst": engine.iso_kst(self.now - timedelta(hours=h)),
                "peak_price": 100.0, "stop_price": 94.0, "score": s,
                "tp1_done": False, "tp2_done": False, "last_price": 100.0})
        return st

    @staticmethod
    def _c(market, score):
        return {"market": market, "coin": market[4:], "score": score, "passed": True, "rejects": []}

    def test_rotation_loser_eligible_after_24h(self):
        # v1.1.0에서는 ±1.5% 밴드 밖(−4%)이라 영구 부적격이었던 패배 슬롯이 24h 후 교체 후보가 된다
        st = self._st([("KRW-LOSE", 25, 75.0)])
        out = engine.plan_rotation(st, [self._c("KRW-WIN", 83.0)],
                                   {"KRW-LOSE": {"trade_price": 96.0}}, self.now, self.cfg)
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0][0]["market"], out[0][1]["market"]), ("KRW-LOSE", "KRW-WIN"))

    def test_rotation_max_one_per_run(self):
        st = self._st([("KRW-OLD1", 40, 60.0), ("KRW-OLD2", 30, 60.0)])
        cands = [self._c("KRW-NEW1", 90.0), self._c("KRW-NEW2", 88.0)]
        px = {"KRW-OLD1": {"trade_price": 99.0}, "KRW-OLD2": {"trade_price": 99.0}}
        out = engine.plan_rotation(st, cands, px, self.now, self.cfg)
        self.assertEqual(len(out), 1)                        # 회차당 최대 1건
        self.assertEqual(out[0][0]["market"], "KRW-OLD1")   # 더 오래 보유한 슬롯 우선
        self.assertEqual(out[0][1]["market"], "KRW-NEW1")
        cfg2 = json.loads(json.dumps(self.cfg))
        cfg2["risk"]["rotation"]["max_rotations_per_run"] = 2
        self.assertEqual(len(engine.plan_rotation(st, cands, px, self.now, cfg2)), 2)

    def test_legacy_rotation_config_fallback(self):
        # band_low_pct/band_high_pct·max_rotations_per_run이 없는 v1.1.0 회전 설정은 그대로 동작
        cfg = json.loads(json.dumps(self.cfg))
        cfg["risk"]["rotation"] = {"enabled": True, "min_hold_hours": 36.0, "band_pct": 1.5,
                                    "min_candidate_score": 70.0, "min_score_gap": 15.0}
        st30 = self._st([("KRW-OLD", 30, 60.0)])
        self.assertEqual(engine.plan_rotation(st30, [self._c("KRW-NEW", 85.0)],
                                              {"KRW-OLD": {"trade_price": 101.0}}, self.now, cfg), [])   # 36h 미충족
        st40 = self._st([("KRW-OLD", 40, 60.0)])
        self.assertEqual(engine.plan_rotation(st40, [self._c("KRW-NEW", 85.0)],
                                              {"KRW-OLD": {"trade_price": 102.0}}, self.now, cfg), [])   # ±1.5% 밖
        self.assertEqual(len(engine.plan_rotation(st40, [self._c("KRW-NEW", 76.0)],
                                                  {"KRW-OLD": {"trade_price": 101.0}}, self.now, cfg)), 1)  # 70+·15점 차
        self.assertEqual(engine.plan_rotation(st40, [self._c("KRW-NEW", 74.0)],
                                              {"KRW-OLD": {"trade_price": 101.0}}, self.now, cfg), [])   # 14점 차
        st2 = self._st([("KRW-OLD1", 40, 60.0), ("KRW-OLD2", 38, 60.0)])
        px = {"KRW-OLD1": {"trade_price": 101.0}, "KRW-OLD2": {"trade_price": 101.0}}
        self.assertEqual(len(engine.plan_rotation(st2, [self._c("KRW-A", 85.0), self._c("KRW-B", 84.0)],
                                                  px, self.now, cfg)), 2)   # 레거시는 건수 제한 없음


class IntrabarTest(unittest.TestCase):
    """v1.2.0 (P3): 장중 1분봉 체결 정확도 (전방 한정)."""

    def setUp(self):
        self.cfg = engine.load_config()
        self.now = engine.to_kst("2026-12-26T09:51:34+09:00")
        self.since = engine.to_kst("2026-12-26T08:51:34+09:00")

    def _pos(self, entry=100.0, stop=94.0, peak=None, tp1_done=False, tp2_done=False):
        return {"market": "KRW-TEST", "coin": "TEST", "qty": 10.0, "entry_price": entry,
                "cost_krw": 1000.0, "opened_at_kst": "2026-12-26T01:00:00+09:00",
                "peak_price": peak if peak is not None else entry, "stop_price": stop,
                "tp1_done": tp1_done, "tp2_done": tp2_done, "score": 80.0, "last_price": entry}

    @staticmethod
    def _m(ts, o, h, l, c=None):
        return {"candle_date_time_kst": ts, "opening_price": o, "high_price": h, "low_price": l,
                "trade_price": c if c is not None else o}

    def test_minute_candle_to_param_has_kst_offset(self):
        md = engine.MarketData(self.cfg)
        captured = {}

        def fake_get(url, params=None, **kw):
            captured["url"] = url
            captured["params"] = dict(params or {})
            return [self._m("2026-12-26T09:50:00", 1, 2, 0.5)]

        md._get = fake_get
        rows = md.minute_candles("KRW-SUPER", count=60, to=self.now)
        self.assertIn("/v1/candles/minutes/1", captured["url"])
        self.assertEqual(captured["params"]["market"], "KRW-SUPER")
        self.assertEqual(captured["params"]["count"], 60)
        self.assertEqual(captured["params"]["to"], "2026-12-26T09:51:34+09:00")   # 반드시 +09:00
        self.assertTrue(captured["params"]["to"].endswith("+09:00"))
        self.assertEqual(len(rows), 1)
        # offset 없는 문자열도 KST(+09:00)를 붙여 보낸다 (UTC로 해석되지 않게)
        md.minute_candles("KRW-SUPER", 5, to="2026-12-26T09:51:00")
        self.assertEqual(captured["params"]["to"], "2026-12-26T09:51:00+09:00")

    def test_intrabar_stop_fills_at_stop_price(self):
        pos = self._pos()
        res = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:10:00", 96.0, 97.0, 93.5)],
                                       self.since, self.now, self.cfg)
        self.assertEqual(res["reason"], "HARD_STOP")
        self.assertEqual(res["price"], 94.0)
        self.assertEqual(res["fraction"], 1.0)
        self.assertEqual(res["fill_basis"], "stop_price")
        self.assertEqual(res["trigger_kst"], "2026-12-26T09:10:00+09:00")
        self.assertTrue(res["intrabar"])

    def test_intrabar_stop_gap_fills_at_minute_open(self):
        pos = self._pos()
        res = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:10:00", 92.0, 92.5, 91.0)],
                                       self.since, self.now, self.cfg)
        self.assertEqual((res["reason"], res["price"], res["fill_basis"]),
                         ("HARD_STOP", 92.0, "minute_open_gap"))

    def test_intrabar_no_trigger_when_low_above_stop(self):
        pos = self._pos()
        self.assertIsNone(engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:10:00", 96.0, 97.0, 94.1)],
                                                   self.since, self.now, self.cfg))
        self.assertEqual(pos["stop_price"], 94.0)

    def test_intrabar_tp1_fills_at_target(self):
        res = engine.evaluate_intrabar(self._pos(), [self._m("2026-12-26T09:10:00", 117.0, 119.0, 116.5)],
                                       self.since, self.now, self.cfg)
        self.assertEqual(res["reason"], "TAKE_PROFIT_1")
        self.assertEqual(res["price"], 118.0)              # 목표가(진입 +18%)에서 체결
        self.assertAlmostEqual(res["fraction"], 0.40)
        self.assertEqual(res["fill_basis"], "tp1_target")
        # 분 시가가 목표가 위로 갭 → 시가 체결
        res2 = engine.evaluate_intrabar(self._pos(), [self._m("2026-12-26T09:10:00", 120.0, 121.0, 119.0)],
                                        self.since, self.now, self.cfg)
        self.assertEqual((res2["price"], res2["fill_basis"]), (120.0, "minute_open_gap"))
        # TP1 완료 후에는 TP1을 다시 내지 않고 다음 목표(TP2 145)를 본다
        res3 = engine.evaluate_intrabar(self._pos(tp1_done=True),
                                        [self._m("2026-12-26T09:10:00", 130.0, 131.0, 129.0)],
                                        self.since, self.now, self.cfg)
        self.assertIsNone(res3)

    def test_intrabar_tp2_fills_at_target(self):
        res = engine.evaluate_intrabar(self._pos(tp1_done=True, peak=130.0, stop=119.6),
                                       [self._m("2026-12-26T09:10:00", 144.0, 146.0, 143.0)],
                                       self.since, self.now, self.cfg)
        self.assertEqual(res["reason"], "TAKE_PROFIT_2")
        self.assertEqual(res["price"], 145.0)
        self.assertAlmostEqual(res["fraction"], 0.30)

    def test_intrabar_peak_uses_minute_high(self):
        pos = self._pos(stop=94.0)   # +8% 보호: 고가 108.5 → 손절선 102(진입 +2%)로 상향
        res = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:10:00", 103.0, 108.5, 102.5)],
                                       self.since, self.now, self.cfg)
        self.assertIsNone(res)
        self.assertEqual(pos["peak_price"], 108.5)
        self.assertEqual(pos["stop_price"], 102.0)
        # 다음 분 저가가 상향된 손절선을 터치 → TRAIL_STOP, 체결가 102
        res2 = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:11:00", 102.5, 103.0, 101.9)],
                                        self.since, self.now, self.cfg)
        self.assertEqual((res2["reason"], res2["price"]), ("TRAIL_STOP", 102.0))

    def test_intrabar_trailing_after_18pct(self):
        pos = self._pos(stop=94.0, tp1_done=True)
        res = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:10:00", 120.0, 125.0, 119.0)],
                                       self.since, self.now, self.cfg)
        self.assertIsNone(res)
        self.assertEqual(pos["peak_price"], 125.0)
        self.assertAlmostEqual(pos["stop_price"], 125.0 * 0.92, places=6)   # 트레일 8%
        res2 = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:11:00", 116.0, 116.5, 114.5)],
                                        self.since, self.now, self.cfg)
        self.assertEqual(res2["reason"], "TRAIL_STOP")
        self.assertAlmostEqual(res2["price"], 115.0, places=6)
        self.assertEqual(res2["fill_basis"], "stop_price")

    def test_intrabar_same_minute_stop_priority_and_high_first(self):
        # 같은 분에 고가(125)와 저가(90)가 모두 있으면 손절을 먼저 적용(보수적).
        # 고가로 트레일 손절선이 115로 올라간 뒤 저가가 터치 → TRAIL_STOP 115 체결.
        pos = self._pos(stop=94.0)
        res = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:10:00", 100.0, 125.0, 90.0)],
                                       self.since, self.now, self.cfg)
        self.assertEqual(res["reason"], "TRAIL_STOP")
        self.assertAlmostEqual(res["price"], 115.0, places=6)

    def test_intrabar_ignores_future_and_pre_since_minutes(self):
        pos = self._pos()
        minutes = [
            self._m("2026-12-26T08:51:00", 100.0, 101.0, 50.0),   # since(08:51:34) 이전 → 무시
            self._m("2026-12-26T09:05:00", 100.0, 101.0, 99.0),   # 정상(트리거 없음)
            self._m("2026-12-26T09:52:00", 100.0, 101.0, 50.0),   # now(09:51:34) 이후 → 무시
        ]
        self.assertIsNone(engine.evaluate_intrabar(pos, minutes, self.since, self.now, self.cfg))
        self.assertEqual(pos["stop_price"], 94.0)
        # 시작이 now보다 이른 진행 중 분봉(09:51:00)은 검사한다
        res = engine.evaluate_intrabar(self._pos(), [self._m("2026-12-26T09:51:00", 100.0, 100.0, 90.0)],
                                       self.since, self.now, self.cfg)
        self.assertEqual(res["reason"], "HARD_STOP")

    def test_select_intrabar_minutes_sorted(self):
        ms = [self._m("2026-12-26T09:20:00", 1, 1, 1), self._m("2026-12-26T09:05:00", 1, 1, 1),
              self._m("2026-12-26T09:10:00", 1, 1, 1)]
        sel = engine.select_intrabar_minutes(ms, self.since, self.now)
        self.assertEqual([t.strftime("%H:%M") for t, _ in sel], ["09:05", "09:10", "09:20"])

    def test_sell_fill_record_has_intrabar_fields(self):
        st = engine.new_state(self.cfg, self.now)
        cand = {"market": "KRW-TEST", "coin": "TEST", "score": 80.0, "vpd": 0.0, "wpi5": 30.0, "vwpi5": 10.0,
                "vol_ratio": 3.0, "chg24": 5.0, "wick_status": "BULLISH_WICK"}
        trades = []
        buy = engine.execute_buy(st, cand, 100.0, 1_000_000.0, self.now, self.cfg, "BULL", trades)
        self.assertEqual((buy["intrabar"], buy["fill_basis"], buy["trigger_kst"]),
                         (False, "snapshot_ticker", engine.iso_kst(self.now)))
        rec = engine.execute_sell(st, st["positions"][0], 94.0, 1.0, "HARD_STOP", self.now, self.cfg, trades,
                                  intrabar=True, trigger_kst="2026-12-26T09:10:00+09:00", fill_basis="stop_price")
        self.assertEqual((rec["intrabar"], rec["trigger_kst"], rec["fill_basis"]),
                         (True, "2026-12-26T09:10:00+09:00", "stop_price"))
        st2 = engine.new_state(self.cfg, self.now)
        trades2 = []
        engine.execute_buy(st2, cand, 100.0, 1_000_000.0, self.now, self.cfg, "BULL", trades2)
        rec2 = engine.execute_sell(st2, st2["positions"][0], 100.0, 1.0, "TIME_STOP", self.now, self.cfg, trades2)
        self.assertEqual((rec2["intrabar"], rec2["fill_basis"]), (False, "snapshot_ticker"))

    def test_strategy_summary_mentions_v120(self):
        s = engine.strategy_summary(self.cfg)
        for txt in ("v1.2.0", "거래대금 상위 60종목", "VPD는 참고", "신선/낡음/스캔 없음 프로파일이 모두 같은 가중치",
                    "장중 1분봉 체결", "-5%~+2% 밴드", "점수 80점 이상", "회차당 최대 1건", "기준 60점"):
            self.assertIn(txt, s)


if __name__ == "__main__":
    unittest.main(verbosity=2)
