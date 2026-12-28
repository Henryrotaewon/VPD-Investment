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
        self.assertEqual(cfg["version"], "1.3.2")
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


class RotationCapGuardV131Test(unittest.TestCase):
    """v1.3.1: 로테이션은 슬롯이 정확히 가득 찼을 때만(len == max_pos) — 국면 하향으로 상한 초과 보유면 미발동."""

    def setUp(self):
        self.cfg = engine.load_config()
        self.now = engine.to_kst("2026-12-28T09:38:45+09:00")

    def test_rotation_allowed_exact_cap_only(self):
        self.assertTrue(engine.rotation_allowed(3, 3))     # NEUTRAL 3슬롯 · 보유 3 — 정상 로테이션
        self.assertTrue(engine.rotation_allowed(4, 4))     # BULL 4슬롯 · 보유 4
        self.assertFalse(engine.rotation_allowed(4, 3))    # NEUTRAL로 하향된 오버캡 4>3 — 매도해도 교체 불가 → 차단
        self.assertFalse(engine.rotation_allowed(3, 2))    # BEAR 2슬롯 · 보유 3 — 차단
        self.assertFalse(engine.rotation_allowed(2, 3))    # 여유 슬롯 — 일반 진입 루프가 채움(로테이션 대상 아님)
        self.assertFalse(engine.rotation_allowed(0, 3))

    def test_over_cap_stagnant_position_not_rotated_but_plan_still_pure(self):
        # plan_rotation은 순수 함수로 그대로 동작하지만(4종목 테스트용), run_cycle은 정확히 가득 찼을 때만 호출한다.
        st = engine.new_state(self.cfg, self.now)
        for i, (sc, hrs) in enumerate(zip((76.2, 67.9, 67.9, 67.4), (40, 36, 36, 36))):
            st["positions"].append({
                "market": f"KRW-P{i}", "coin": f"P{i}", "qty": 100.0, "entry_price": 100.0, "cost_krw": 10000.0,
                "opened_at_kst": engine.iso_kst(self.now - timedelta(hours=hrs)),
                "peak_price": 100.0, "stop_price": 94.0, "score": sc,
                "tp1_done": False, "tp2_done": False, "last_price": 100.0})
        px = {p["market"]: {"trade_price": 95.2} for p in st["positions"]}   # −4.8% 밴드 안
        cand = [{"market": "KRW-VTHO", "coin": "VTHO", "score": 88.5, "passed": True, "rejects": []}]
        pairs = engine.plan_rotation(st, cand, px, self.now, self.cfg)
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0][0]["coin"], "P0")
        # NEUTRAL(max 3) · 보유 4 = 오버캡 → 가드가 막는다(교체 매수 불가 상태의 매도 방지)
        self.assertFalse(engine.rotation_allowed(len(st["positions"]), 3))
        self.assertTrue(engine.rotation_allowed(len(st["positions"]), 4))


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

    def test_intrabar_stop_close_confirm_fills_at_minute_close(self):
        # v1.3.0 H7: 1분봉 종가 확인 손절 — 종가 93.8 ≤ 손절선 94 → 그 종가에 체결
        pos = self._pos()
        res = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:10:00", 96.0, 97.0, 93.5, 93.8)],
                                       self.since, self.now, self.cfg)
        self.assertEqual(res["reason"], "HARD_STOP")
        self.assertEqual(res["price"], 93.8)
        self.assertEqual(res["fraction"], 1.0)
        self.assertEqual(res["fill_basis"], "minute_close")
        self.assertEqual(res["trigger_kst"], "2026-12-26T09:10:00+09:00")
        self.assertTrue(res["intrabar"])

    def test_intrabar_wick_below_stop_but_close_above_does_not_trigger(self):
        # MOODENG 사례: 저가 93.5로 손절선 94를 찍었지만 종가 96.5가 위로 회복 → 털지 않는다
        pos = self._pos()
        self.assertIsNone(engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:10:00", 96.0, 96.9, 93.5, 96.5)],
                                                   self.since, self.now, self.cfg))
        self.assertEqual(pos["stop_price"], 94.0)

    def test_intrabar_stop_gap_fills_at_minute_close(self):
        pos = self._pos()
        res = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:10:00", 92.0, 92.5, 91.0, 91.2)],
                                       self.since, self.now, self.cfg)
        self.assertEqual((res["reason"], res["price"], res["fill_basis"]),
                         ("HARD_STOP", 91.2, "minute_close"))

    def test_intrabar_no_trigger_when_low_above_stop(self):
        pos = self._pos()
        self.assertIsNone(engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:10:00", 96.0, 97.0, 94.1, 96.0)],
                                                   self.since, self.now, self.cfg))
        self.assertEqual(pos["stop_price"], 94.0)

    def test_intrabar_tp1_fills_at_target(self):
        res = engine.evaluate_intrabar(self._pos(), [self._m("2026-12-26T09:10:00", 117.0, 119.0, 116.5, 118.5)],
                                       self.since, self.now, self.cfg)
        self.assertEqual(res["reason"], "TAKE_PROFIT_1")
        self.assertEqual(res["price"], 118.0)              # 목표가(진입 +18%)에서 체결
        self.assertAlmostEqual(res["fraction"], 0.40)
        self.assertEqual(res["fill_basis"], "tp1_target")
        # 분 시가가 목표가 위로 갭 → 시가 체결
        res2 = engine.evaluate_intrabar(self._pos(), [self._m("2026-12-26T09:10:00", 120.0, 121.0, 119.0, 120.5)],
                                        self.since, self.now, self.cfg)
        self.assertEqual((res2["price"], res2["fill_basis"]), (120.0, "minute_open_gap"))
        # TP1 완료 후에는 TP1을 다시 내지 않고 다음 목표(TP2 145)를 본다
        res3 = engine.evaluate_intrabar(self._pos(tp1_done=True),
                                        [self._m("2026-12-26T09:10:00", 130.0, 131.0, 129.0, 130.5)],
                                        self.since, self.now, self.cfg)
        self.assertIsNone(res3)

    def test_intrabar_tp2_fills_at_target(self):
        res = engine.evaluate_intrabar(self._pos(tp1_done=True, peak=130.0, stop=119.6),
                                       [self._m("2026-12-26T09:10:00", 144.0, 146.0, 143.0, 145.5)],
                                       self.since, self.now, self.cfg)
        self.assertEqual(res["reason"], "TAKE_PROFIT_2")
        self.assertEqual(res["price"], 145.0)
        self.assertAlmostEqual(res["fraction"], 0.30)

    def test_intrabar_peak_uses_minute_high(self):
        pos = self._pos(stop=94.0)   # +8% 보호: 고가 108.5 → 손절선 102(진입 +2%)로 상향
        res = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:10:00", 103.0, 108.5, 102.5, 106.0)],
                                       self.since, self.now, self.cfg)
        self.assertIsNone(res)
        self.assertEqual(pos["peak_price"], 108.5)
        self.assertEqual(pos["stop_price"], 102.0)
        # 다음 분 종가가 상향된 손절선 아래(101.8) → TRAIL_STOP, 체결가 101.8(종가)
        res2 = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:11:00", 102.5, 103.0, 101.5, 101.8)],
                                        self.since, self.now, self.cfg)
        self.assertEqual((res2["reason"], res2["price"]), ("TRAIL_STOP", 101.8))

    def test_intrabar_trailing_after_18pct(self):
        pos = self._pos(stop=94.0, tp1_done=True)
        res = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:10:00", 120.0, 125.0, 119.0, 124.0)],
                                       self.since, self.now, self.cfg)
        self.assertIsNone(res)
        self.assertEqual(pos["peak_price"], 125.0)
        self.assertAlmostEqual(pos["stop_price"], 125.0 * 0.92, places=6)   # 트레일 8%
        res2 = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:11:00", 116.0, 116.5, 114.5, 114.8)],
                                        self.since, self.now, self.cfg)
        self.assertEqual(res2["reason"], "TRAIL_STOP")
        self.assertAlmostEqual(res2["price"], 114.8, places=6)   # 종가 확인 체결
        self.assertEqual(res2["fill_basis"], "minute_close")

    def test_intrabar_same_minute_stop_priority_and_high_first(self):
        # 같은 분에 고가(125)와 저가(90)가 모두 있으면 손절을 먼저 적용(보수적).
        # 고가로 트레일 손절선이 115로 올라간 뒤, 종가 100이 그 밑 → TRAIL_STOP, 체결가 100(종가).
        pos = self._pos(stop=94.0)
        res = engine.evaluate_intrabar(pos, [self._m("2026-12-26T09:10:00", 100.0, 125.0, 90.0, 100.0)],
                                       self.since, self.now, self.cfg)
        self.assertEqual(res["reason"], "TRAIL_STOP")
        self.assertAlmostEqual(res["price"], 100.0, places=6)

    def test_intrabar_ignores_future_and_pre_since_minutes(self):
        pos = self._pos()
        minutes = [
            self._m("2026-12-26T08:51:00", 100.0, 101.0, 50.0, 50.5),   # since(08:51:34) 이전 → 무시
            self._m("2026-12-26T09:05:00", 100.0, 101.0, 99.0, 100.0),   # 정상(트리거 없음)
            self._m("2026-12-26T09:52:00", 100.0, 101.0, 50.0, 50.5),   # now(09:51:34) 이후 → 무시
        ]
        self.assertIsNone(engine.evaluate_intrabar(pos, minutes, self.since, self.now, self.cfg))
        self.assertEqual(pos["stop_price"], 94.0)
        # 시작이 now보다 이른 진행 중 분봉(09:51:00)은 검사한다
        res = engine.evaluate_intrabar(self._pos(), [self._m("2026-12-26T09:51:00", 100.0, 100.0, 90.0, 89.0)],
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

    def test_strategy_summary_mentions_v132(self):
        s = engine.strategy_summary(self.cfg)
        for txt in ("v1.3.2", "거래대금 상위 60종목", "VPD는 참고", "신선/낡음/스캔 없음 프로파일이 모두 같은 가중치",
                    "장중 1분봉 체결", "-5%~+2% 밴드", "점수 80점 이상", "회차당 최대 1건", "기준 60점",
                    "OKX USDT 무기한선물 숏 슬리브", "약세 미러 점수", "부분 익절(TP1/TP2) 뒤에도",
                    "1분봉 종가가 손절선 이하일 때 그 종가에 손절", "H7 종가 확인",
                    "슬롯이 정확히 가득 찼을 때만", "상한 초과 보유면 미발동"):
            self.assertIn(txt, s)


class IntrabarSequenceV132Test(unittest.TestCase):
    """v1.3.2: 부분 익절(TP1/TP2) 뒤에도 같은 창의 남은 분봉으로 고점·트레일링·손절을 판정한다."""

    def setUp(self):
        self.cfg = engine.load_config()
        self.now = engine.to_kst("2026-12-28T13:38:44+09:00")
        self.since = engine.to_kst("2026-12-28T13:08:49+09:00")

    def _pos(self, entry=45.5, peak=55.0, stop=46.41):
        return {"market": "KRW-HOLO", "coin": "HOLO", "qty": 1000.0, "entry_price": entry,
                "cost_krw": 45500.0, "opened_at_kst": "2026-12-28T01:38:34+09:00",
                "peak_price": peak, "stop_price": stop, "tp1_done": False, "tp2_done": False,
                "score": 68.0, "last_price": entry}

    @staticmethod
    def _m(ts, o, h, l, c=None):
        return {"candle_date_time_kst": ts, "opening_price": o, "high_price": h, "low_price": l,
                "trade_price": c if c is not None else o}

    def test_tp1_then_trail_from_later_high_in_same_window(self):
        # 13:23 고가 54.0 → TP1(53.69, 40%) — v1.3.1은 여기서 멈춰 peak 54.0에 머물렀다.
        # v1.3.2는 13:24~13:38을 계속 순회해 13:29 고가 56.4로 peak·트레일(51.888)을 갱신하고,
        # 13:38 종가 51.4가 그 밑이라 TRAIL_STOP을 낸다.
        pos = self._pos()
        minutes = [
            self._m("2026-12-28T13:23:00", 52.5, 54.0, 52.5, 53.9),
            self._m("2026-12-28T13:24:00", 53.9, 54.4, 53.5, 53.9),
            self._m("2026-12-28T13:29:00", 53.3, 56.4, 53.1, 55.3),
            self._m("2026-12-28T13:35:00", 52.1, 52.2, 51.2, 51.9),   # 종가 51.9 > 51.888 → 털지 않음
            self._m("2026-12-28T13:38:00", 51.9, 51.9, 51.2, 51.4),   # 종가 51.4 ≤ 51.888 → TRAIL_STOP
        ]
        ev = engine.evaluate_intrabar_sequence(pos, minutes, self.since, self.now, self.cfg)
        self.assertEqual([e["reason"] for e in ev], ["TAKE_PROFIT_1", "TRAIL_STOP"])
        self.assertAlmostEqual(ev[0]["price"], 53.69, places=6)
        self.assertAlmostEqual(ev[0]["fraction"], 0.40)
        self.assertTrue(ev[1]["intrabar"])
        self.assertEqual(ev[1]["trigger_kst"], "2026-12-28T13:38:00+09:00")
        self.assertAlmostEqual(ev[1]["price"], 51.4, places=6)
        self.assertEqual(ev[1]["fraction"], 1.0)
        self.assertTrue(pos["tp1_done"])
        self.assertAlmostEqual(pos["peak_price"], 56.4, places=6)
        self.assertAlmostEqual(pos["stop_price"], 56.4 * 0.92, places=6)

    def test_tp1_only_when_no_later_trigger(self):
        pos = self._pos()
        minutes = [
            self._m("2026-12-28T13:23:00", 52.5, 54.0, 52.5, 53.9),
            self._m("2026-12-28T13:29:00", 53.3, 56.4, 53.1, 55.3),
            self._m("2026-12-28T13:38:00", 55.0, 55.2, 54.0, 54.5),   # 종가 54.5 > 51.888
        ]
        ev = engine.evaluate_intrabar_sequence(pos, minutes, self.since, self.now, self.cfg)
        self.assertEqual([e["reason"] for e in ev], ["TAKE_PROFIT_1"])
        self.assertAlmostEqual(pos["peak_price"], 56.4, places=6)
        self.assertAlmostEqual(pos["stop_price"], 56.4 * 0.92, places=6)

    def test_tp1_then_tp2_in_same_window(self):
        # 진입 100 · TP1 118(+18%) · TP2 145(+45%) · 트레일 8% → 13:10 TP1, 13:20 고가 146 → TP2 145
        pos = self._pos(entry=100.0, peak=100.0, stop=94.0)
        minutes = [
            self._m("2026-12-28T13:10:00", 117.0, 119.0, 116.5, 118.5),
            self._m("2026-12-28T13:20:00", 144.0, 146.0, 143.0, 145.5),
            self._m("2026-12-28T13:25:00", 145.0, 145.5, 138.0, 138.5),   # 트레일 146×0.92=134.32 위 → 트리거 없음
        ]
        ev = engine.evaluate_intrabar_sequence(pos, minutes, self.since, self.now, self.cfg)
        self.assertEqual([e["reason"] for e in ev], ["TAKE_PROFIT_1", "TAKE_PROFIT_2"])
        self.assertAlmostEqual(ev[1]["price"], 145.0, places=6)
        self.assertAlmostEqual(ev[1]["fraction"], 0.30)
        self.assertTrue(pos["tp2_done"])
        self.assertAlmostEqual(pos["peak_price"], 146.0, places=6)

    def test_tp1_then_hard_stop_same_window(self):
        pos = self._pos(entry=100.0, peak=100.0, stop=94.0)
        minutes = [
            self._m("2026-12-28T13:10:00", 117.0, 119.0, 116.5, 118.5),
            self._m("2026-12-28T13:20:00", 113.0, 113.5, 108.0, 108.5),   # 종가 108.5 ≤ 트레드 109.48(119×0.92)
        ]
        ev = engine.evaluate_intrabar_sequence(pos, minutes, self.since, self.now, self.cfg)
        self.assertEqual([e["reason"] for e in ev], ["TAKE_PROFIT_1", "TRAIL_STOP"])
        self.assertTrue(ev[1]["fraction"] >= 1.0 - 1e-12)
        self.assertAlmostEqual(ev[1]["price"], 108.5, places=6)

    def test_perp_tp1_then_trail_same_window(self):
        # 숏 진입 1.0 · TP1 0.88(−12%) 50% · 그 뒤 저가 0.84로 extreme 갱신 → 트레일 3%(×1.03) 0.8652
        # 다음 봉 종가 0.87 ≥ 0.8652 → TRAIL_STOP
        p = {"inst_id": "TEST-USDT-SWAP", "coin": "TEST", "side": "short", "size_coin": 1000.0,
             "contracts": 1000.0, "entry_px_usdt": 1.0, "entry_px_eff_usdt": 1.0, "mark_px_usdt": 1.0,
             "leverage": 2.0, "margin_usdt": 500.0, "cost_krw": 675_000.0, "liq_px_usdt": 1.48,
             "stop_px_usdt": 1.04, "extreme_px_usdt": 1.0, "funding_usdt": 0.0, "last_funding_ts_ms": 0,
             "tp1_done": False, "opened_at_kst": engine.iso_kst(self.now)}
        minutes = [
            {"ts": 1000, "o": 0.90, "h": 0.91, "l": 0.875, "c": 0.88, "confirm": True},
            {"ts": 2000, "o": 0.88, "h": 0.89, "l": 0.84, "c": 0.85, "confirm": True},
            {"ts": 3000, "o": 0.85, "h": 0.88, "l": 0.84, "c": 0.87, "confirm": True},
        ]
        ev = engine.evaluate_perp_intrabar_sequence(p, minutes, 0, 10_000, self.cfg)
        self.assertEqual([e["reason"] for e in ev], ["TAKE_PROFIT_1", "TRAIL_STOP"])
        self.assertAlmostEqual(ev[0]["price"], 0.88, places=8)
        self.assertAlmostEqual(ev[0]["fraction"], 0.5)
        self.assertEqual(ev[1]["trigger_ms"], 3000)
        self.assertAlmostEqual(ev[1]["price"], 0.87, places=8)
        self.assertTrue(p["tp1_done"])
        self.assertAlmostEqual(p["extreme_px_usdt"], 0.84, places=8)
        self.assertAlmostEqual(p["stop_px_usdt"], 0.84 * 1.03, places=8)


class PerpSleeveTest(unittest.TestCase):
    """v1.3.0: OKX USDT 무기한선물 숏 슬리브 — 순수 함수·회계 항등식 검증(네트워크 없음)."""

    def setUp(self):
        self.cfg = engine.load_config()
        self.now = engine.to_kst("2026-12-27T15:00:00+09:00")
        self.st = engine.new_state(self.cfg, self.now)
        self.cand = {"coin": "CHIP", "side": "short", "okx_inst": "CHIP-USDT-SWAP",
                     "okx_ct_val": 100.0, "okx_lot_sz": 1.0, "okx_min_sz": 1.0, "okx_last": 0.01963,
                     "score_short": 61.5, "chg24": 1.0, "wpi5": -28.9, "rs_pct": -3.0, "vol_ratio": 5.1,
                     "okx_funding_pct": 0.005, "okx_oi_usd": 1.1e6, "okx_spread_pct": 0.05}

    def _row(self, **kw):
        r = {"coin": "CHIP", "completed_days": 15, "val24_krw": 5.9e9, "chg24": -3.0, "chg3": -5.0,
             "wpi5": -40.0, "vwpi5": -70.0, "rs_pct": -12.0, "vol_ratio": 4.0}
        r.update(kw)
        return r

    def _okx(self):
        swaps = {"CHIP": {"inst_id": "CHIP-USDT-SWAP", "ct_val": 100.0, "lot_sz": 1.0, "min_sz": 1.0}}
        tickers = {"CHIP-USDT-SWAP": {"last": 0.01963, "ask": 0.01964, "bid": 0.01963, "vol_ccy24h": 3.9e8}}
        oi = {"CHIP-USDT-SWAP": {"oi_usd": 1.16e6, "oi": 1.0}}
        return swaps, tickers, oi

    def test_short_score_bearish_beats_bullish(self):
        bear = self._row()
        bull = self._row(chg24=8.0, wpi5=40.0, vwpi5=20.0, rs_pct=15.0, vol_ratio=5.0)
        s1, _ = engine.score_short_candidate(bear, self.cfg)
        s2, _ = engine.score_short_candidate(bull, self.cfg)
        self.assertGreater(s1, 60)
        self.assertLess(s2, 35)
        self.assertGreater(s1 - s2, 30)

    def test_build_short_candidates_filters_and_ranking(self):
        swaps, tickers, oi = self._okx()
        rows = [
            self._row(),                                                    # 통과
            self._row(coin="NOPE", wpi5=5.0),                               # WPI5 필터
            self._row(coin="CHIP", rs_pct=-1.0),                            # RS 필터
            self._row(coin="CHIP", chg24=5.0),                              # 24h 상한
            self._row(coin="CHIP", vol_ratio=1.1),                          # 거래대금배수
        ]
        # 같은 coin으로 여러 row가 들어가면 모두 CHIP으로 매핑되므로 첫 row만 남기게 별도 검증
        out = engine.build_short_candidates(None, self.cfg, [rows[0]], swaps, tickers, oi)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["okx_inst"], "CHIP-USDT-SWAP")
        self.assertGreaterEqual(out[0]["score_short"], self.cfg["perp"]["short"]["min_score"])
        self.assertEqual(engine.build_short_candidates(None, self.cfg, [rows[1]], swaps, tickers, oi), [])
        self.assertEqual(engine.build_short_candidates(None, self.cfg, [rows[2]], swaps, tickers, oi), [])
        self.assertEqual(engine.build_short_candidates(None, self.cfg, [rows[3]], swaps, tickers, oi), [])
        self.assertEqual(engine.build_short_candidates(None, self.cfg, [rows[4]], swaps, tickers, oi), [])
        # OKX 스왑이 없는 종목은 제외
        self.assertEqual(engine.build_short_candidates(None, self.cfg, [self._row(coin="NOSWAP")], swaps, tickers, oi), [])
        # OI 기준 미달 제외
        low_oi = {"CHIP-USDT-SWAP": {"oi_usd": 1000.0, "oi": 1.0}}
        self.assertEqual(engine.build_short_candidates(None, self.cfg, [self._row()], swaps, tickers, low_oi), [])

    def test_liquidation_price_okx_formula(self):
        # 2배 숏: (M + F·n·P) / (F·n·(mmr+fee+1)) ; 2배 롱: (M − F·n·P) / (F·n·(mmr+fee−1))
        liq_short = engine.perp_liquidation_price("short", 100.0, 10.0, 500.0, 0.0125, 0.0005)
        self.assertAlmostEqual(liq_short, (500.0 + 1000.0) / (10.0 * 1.013), places=6)
        self.assertGreater(liq_short, 100.0 * 1.4)
        liq_long = engine.perp_liquidation_price("long", 100.0, 10.0, 500.0, 0.0125, 0.0005)
        self.assertAlmostEqual(liq_long, (500.0 - 1000.0) / (10.0 * (0.0125 + 0.0005 - 1.0)), places=6)
        self.assertLess(liq_long, 100.0 * 0.6)

    def test_perp_open_close_accounting_identity(self):
        trades = []
        fx = 1350.0
        rec = engine.perp_open(self.st, self.cand, 0.01963, fx, 700_000.0, self.now, self.cfg, trades, mmr=0.0125)
        self.assertIsNotNone(rec)
        pos = self.st["perp_positions"][0]
        entry_eff = 0.01963 * (1 - 0.0005)
        self.assertAlmostEqual(pos["entry_px_eff_usdt"], entry_eff, places=10)
        margin_krw = pos["margin_usdt"] * fx
        fee_krw = pos["open_fee_krw"]
        self.assertAlmostEqual(self.st["cash_krw"], 5_000_000.0 - margin_krw - fee_krw, places=2)
        self.assertAlmostEqual(pos["cost_krw"], margin_krw + fee_krw, places=1)
        self.assertGreater(pos["liq_px_usdt"], entry_eff * 1.4)   # 2배 숏 → 청산가 +48% 근처
        self.assertAlmostEqual(pos["stop_px_usdt"], entry_eff * 1.04, places=8)   # 숏 손절선은 진입가 위(틀리면 다음 회차 즉시 청산됨)
        self.assertIsNone(engine.plan_perp_exit(pos, 0.01963, self.now, self.cfg))   # 진입 직후 정상가에서는 청산 신호 없음
        # 마크 -10% → 평가 항등식: 현금 + (증거금 + 미실현 + 펀딩)×fx
        mark = 0.01963 * 0.90
        mv = engine.mark_perp(self.st, {pos["inst_id"]: mark}, fx)
        upnl = (entry_eff - mark) * pos["size_coin"]
        self.assertAlmostEqual(mv["unrealized_usdt"], upnl, places=6)
        self.assertAlmostEqual(mv["perp_equity_krw"], (pos["margin_usdt"] + upnl) * fx, places=2)
        equity = self.st["cash_krw"] + mv["perp_equity_krw"]
        expected = 5_000_000.0 - fee_krw + (entry_eff - mark) * pos["size_coin"] * fx
        self.assertAlmostEqual(equity, expected, delta=1.5)
        # 청산(TP1 50%) → 잔량·증거금·원가 비례 축소, 이후 전량 청산 → 포지션 0
        rec2 = engine.perp_close(self.st, pos, mark, 0.5, fx, self.now + timedelta(hours=1), self.cfg, trades, "TAKE_PROFIT_1")
        self.assertFalse(rec2["closed"])
        self.assertAlmostEqual(pos["size_coin"], rec["qty"] * 0.5, places=6)
        pos["tp1_done"] = True
        rec3 = engine.perp_close(self.st, pos, mark, 1.0, fx, self.now + timedelta(hours=2), self.cfg, trades, "TIME_STOP")
        self.assertTrue(rec3["closed"])
        self.assertEqual(self.st["perp_positions"], [])
        self.assertEqual(self.st["perp_stats"]["closed_trades"], 1)
        self.assertGreater(self.st["perp_realized_pnl_krw"], 0.0)   # -10% 하락 숏 → 이익
        # 전량 청산 후 항등식: 현금만 남고, 실현손익 = 현금 − 5,000,000
        self.assertAlmostEqual(self.st["cash_krw"] - 5_000_000.0, self.st["perp_realized_pnl_krw"], places=2)

    def test_perp_open_long_stop_below_entry(self):
        cand = dict(self.cand, side="long")
        st = engine.new_state(self.cfg, self.now)
        rec = engine.perp_open(st, cand, 0.01963, 1350.0, 700_000.0, self.now, self.cfg, [], mmr=0.0125)
        self.assertIsNotNone(rec)
        pos = st["perp_positions"][0]
        entry_eff = 0.01963 * (1 + 0.0005)
        self.assertAlmostEqual(pos["entry_px_eff_usdt"], entry_eff, places=10)
        self.assertAlmostEqual(pos["stop_px_usdt"], entry_eff * 0.96, places=10)   # 롱 손절선은 진입가 아래
        self.assertLess(pos["liq_px_usdt"], entry_eff * 0.6)
        self.assertIsNone(engine.plan_perp_exit(pos, 0.01963, self.now, self.cfg))

    def test_perp_funding_settlement_sign(self):
        short = {"side": "short", "size_coin": 1000.0, "entry_px_eff_usdt": 1.0,
                 "funding_usdt": 0.0, "last_funding_ts_ms": 1000}
        hist = [{"fundingTime": "2000", "realizedRate": "0.0005"}, {"fundingTime": "3000", "realizedRate": "-0.0002"}]
        added = engine.settle_perp_funding(short, hist, 3000, lambda ft: 1.0)
        self.assertAlmostEqual(added, 1000.0 * 0.0005 - 1000.0 * 0.0002, places=8)   # 양수 요율 → 숏 수취
        self.assertEqual(short["last_funding_ts_ms"], 3000)
        # 이미 정산한 시각은 다시 정산하지 않는다
        self.assertAlmostEqual(engine.settle_perp_funding(short, hist, 3000, lambda ft: 1.0), 0.0, places=10)
        long = {"side": "long", "size_coin": 1000.0, "entry_px_eff_usdt": 1.0,
                "funding_usdt": 0.0, "last_funding_ts_ms": 1000}
        added_long = engine.settle_perp_funding(long, hist, 3000, lambda ft: 1.0)
        self.assertAlmostEqual(added_long, -(1000.0 * 0.0005 - 1000.0 * 0.0002), places=8)   # 롱은 지급

    def _short_pos(self, **kw):
        p = {"inst_id": "TEST-USDT-SWAP", "coin": "TEST", "side": "short", "size_coin": 1000.0,
             "entry_px_usdt": 1.0, "entry_px_eff_usdt": 1.0, "mark_px_usdt": 1.0, "leverage": 2.0,
             "margin_usdt": 500.0, "cost_krw": 675_000.0, "liq_px_usdt": 1.48, "stop_px_usdt": 1.04,
             "extreme_px_usdt": 1.0, "funding_usdt": 0.0, "last_funding_ts_ms": 0,
             "tp1_done": False, "opened_at_kst": engine.iso_kst(self.now)}
        p.update(kw)
        return p

    @staticmethod
    def _m(ts, o, h, l, c):
        return {"ts": ts, "o": o, "h": h, "l": l, "c": c, "confirm": True}

    def test_perp_intrabar_close_confirm_and_tp(self):
        pos = self._short_pos()
        # 윗꼬리 1.045로 손절선 1.04를 찍어도 종가 1.01이 아래면 털지 않는다
        self.assertIsNone(engine.evaluate_perp_intrabar(pos, [self._m(1000, 1.0, 1.045, 0.995, 1.01)], 0, 10_000, self.cfg))
        # 종가 1.041 ≥ 손절선 1.04 → 종가 체결
        res = engine.evaluate_perp_intrabar(pos, [self._m(1000, 1.02, 1.045, 1.02, 1.041)], 0, 10_000, self.cfg)
        self.assertEqual((res["reason"], res["price"], res["fill_basis"]), ("HARD_STOP", 1.041, "minute_close"))
        # TP1: 저가 0.88(=진입 −12%) 터치 → 목표가 체결 50%
        pos2 = self._short_pos()
        res2 = engine.evaluate_perp_intrabar(pos2, [self._m(1000, 0.90, 0.91, 0.875, 0.88)], 0, 10_000, self.cfg)
        self.assertEqual(res2["reason"], "TAKE_PROFIT_1")
        self.assertAlmostEqual(res2["price"], 0.88, places=8)
        self.assertAlmostEqual(res2["fraction"], 0.5)
        # 유리한 쪽으로 갭 시가 → 시가 체결
        res3 = engine.evaluate_perp_intrabar(self._short_pos(), [self._m(1000, 0.85, 0.86, 0.84, 0.85)], 0, 10_000, self.cfg)
        self.assertEqual((res3["price"], res3["fill_basis"]), (0.85, "minute_open_gap"))
        # 미확정 봉(confirm=False)은 무시
        unconf = dict(self._m(1000, 1.0, 1.1, 1.0, 1.1), confirm=False)
        self.assertIsNone(engine.evaluate_perp_intrabar(self._short_pos(), [unconf], 0, 10_000, self.cfg))

    def test_perp_risk_levels_and_time_stop(self):
        pos = self._short_pos()
        engine.update_perp_risk(pos, 0.95, self.cfg)                     # +5% → 수익보호(진입 +0.5%)
        self.assertAlmostEqual(pos["stop_px_usdt"], 0.995, places=8)
        engine.update_perp_risk(pos, 0.919, self.cfg)                    # +8.1% → 트레일 3% (0.919×1.03)
        self.assertAlmostEqual(pos["stop_px_usdt"], 0.919 * 1.03, places=8)
        self.assertIsNone(engine.plan_perp_exit(pos, 0.94, self.now, self.cfg))   # 손절선 밑 → 홀딩
        frac, reason = engine.plan_perp_exit(pos, 0.919 * 1.03, self.now, self.cfg)
        self.assertEqual((frac, reason), (1.0, "TRAIL_STOP"))
        # 시간손절: 24시간 경과 + 수익률 3% 미달 → TIME_STOP
        old = self._short_pos(opened_at_kst=engine.iso_kst(self.now - timedelta(hours=25)))
        frac2, reason2 = engine.plan_perp_exit(old, 0.99, self.now, self.cfg)
        self.assertEqual((frac2, reason2), (1.0, "TIME_STOP"))

    def test_briefing_shows_perp_section(self):
        trades = []
        engine.perp_open(self.st, self.cand, 0.01963, 1350.0, 700_000.0, self.now, self.cfg, trades, mmr=0.0125)
        mv = engine.mark_perp(self.st, {}, 1350.0)
        self.st["perp_equity_krw"] = mv["perp_equity_krw"]
        self.st["perp_fx_krw"] = 1350.0
        self.st["last_equity_krw"] = self.st["cash_krw"] + mv["perp_equity_krw"]
        self.st["last_invested_krw"] = 0.0
        regime = {"regime": "BULL", "btc_price_krw": 66_000_000.0, "chg24_pct": 0.1, "chg3_pct": 0.5,
                  "chg7_pct": 5.0, "ma20_gap_pct": 4.0, "table": self.cfg["btc_regime"]["table"]["BULL"]}
        md_txt = engine.build_briefing(self.st, self.now, self.cfg, regime, {}, [], [], trades, "테스트")
        self.assertIn("## 1-1. OKX USDT 무기한선물 포지션", md_txt)
        self.assertIn("선물 숏 진입", md_txt)
        self.assertIn("OKX 무기한선물 1건", md_txt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
