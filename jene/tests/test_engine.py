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

    def test_stale_vpd_reweights_to_realtime(self):
        # 2026-12-24 07:28 KST → 25시간 경과
        r = engine.resolve_signal_weights(self.cfg, "2026-12-24 07:28:21 KST", self.now, True)
        self.assertEqual(r["profile"], "stale_vpd")
        self.assertTrue(r["vpd_stale"])
        self.assertLessEqual(r["weights"]["vpd"], 0.10)
        self.assertAlmostEqual(sum(r["weights"].values()), 1.0, places=6)
        fresh = self.cfg["signal"]["weights"]
        for k in ("wick", "volume", "momentum", "liquidity", "rs"):
            self.assertGreater(r["weights"][k], fresh[k])

    def test_missing_vpd_zero_weight(self):
        r = engine.resolve_signal_weights(self.cfg, None, self.now, False)
        self.assertEqual(r["profile"], "vpd_unavailable")
        self.assertEqual(r["weights"]["vpd"], 0.0)
        self.assertAlmostEqual(sum(r["weights"].values()), 1.0, places=6)

    def test_stale_weights_downweight_vpd_in_score(self):
        # VPD만 높고 실시간 신호가 없는 종목은 낡은 스캔에서 점수가 크게 깎인다
        vpd_only = {"vpd": 100, "wpi5": 0, "vwpi5": 0, "vol_ratio": 1.0, "chg24": -10.0,
                    "val24_krw": 3e8, "rs_score": 0.0}
        live_strong = {"vpd": 0, "wpi5": 50, "vwpi5": 30, "vol_ratio": 4.0, "chg24": 10.0,
                       "val24_krw": 3e10, "rs_score": 1.0}
        fresh = self.cfg["signal"]["weights"]
        stale = self.cfg["signal"]["stale_vpd"]["stale_weights"]
        v_fresh, _ = engine.score_candidate(vpd_only, self.cfg, fresh)
        v_stale, _ = engine.score_candidate(vpd_only, self.cfg, stale)
        l_fresh, _ = engine.score_candidate(live_strong, self.cfg, fresh)
        l_stale, _ = engine.score_candidate(live_strong, self.cfg, stale)
        self.assertLess(v_stale, v_fresh)
        self.assertGreater(l_stale, l_fresh)
        self.assertGreater(l_stale, v_stale)
        self.assertLess(v_stale, 10.0)   # VPD 100% · 실시간 0 → 5점대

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

    def test_no_rotation_before_36h(self):
        st = self._state_with_pos(opened_hours_ago=35)
        out = engine.plan_rotation(st, [self._cand(score=90.0)], {"KRW-OLD": {"trade_price": 101.0}}, self.now, self.cfg)
        self.assertEqual(out, [])

    def test_no_rotation_outside_band(self):
        st = self._state_with_pos()
        for px in (102.0, 98.0, 103.0):  # +2.0%, -2.0%, +3.0% → 밴드(±1.5%) 밖
            out = engine.plan_rotation(st, [self._cand(score=95.0)], {"KRW-OLD": {"trade_price": px}}, self.now, self.cfg)
            self.assertEqual(out, [])

    def test_score_gap_and_candidate_threshold(self):
        st = self._state_with_pos(entry_score=60.0)
        px_map = {"KRW-OLD": {"trade_price": 100.5}}
        # 후보 74.0: 70 이상이지만 격차 14 < 15 → 교체 안 함
        self.assertEqual(engine.plan_rotation(st, [self._cand(score=74.0)], px_map, self.now, self.cfg), [])
        # 후보 69.0: 점수 칼라 미달
        self.assertEqual(engine.plan_rotation(st, [self._cand(score=69.0)], px_map, self.now, self.cfg), [])
        # 후보 75.0: 격차 정확히 15 → 교체
        self.assertEqual(len(engine.plan_rotation(st, [self._cand(score=75.0)], px_map, self.now, self.cfg)), 1)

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
        self.assertEqual(cfg["version"], "1.1.0")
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
        self.assertEqual(sig["min_entry_score"], 55)
        self.assertEqual(sig["min_wpi5"], 8)
        self.assertEqual(cfg["costs"]["upbit_fee_pct"], 0.05)
        self.assertEqual(cfg["costs"]["slippage_pct"], 0.10)
        self.assertNotIn("bitget", [str(v).lower() for v in cfg["exchange"].get("reference", [])])


if __name__ == "__main__":
    unittest.main(verbosity=2)
