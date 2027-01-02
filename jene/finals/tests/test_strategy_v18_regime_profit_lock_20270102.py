#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
전략 v1.8 (2027-01-02) 시험 — 국면별 수익보호 잠금 profit_lock_by_regime (백테스트 정제안 D).

  - cfg["risk"]["profit_lock_by_regime"]: BULL 8.0→2.0 유지 · NEUTRAL 4.0→2.0 · BEAR 5.0→2.0,
    트레일 14%/8% 유지 (근거 scratch/regime-profit-lock-test/REPORT.md).
  - 신규 현물 진입(_enter_spots)은 포지션에 profit_lock_trigger_pct·profit_lock_floor_pct·entry_regime 을
    저장하고, update_risk_levels(1분봉 evaluate_intrabar 포함)가 그 값을 우선 읽는다.
  - 키가 없는 기존 보유 포지션(KRW-DATA 등, regime_at_entry=BEAR 여도)은 기존 8.0→2.0 유지(소급 없음).
  - profit_lock_by_regime.enabled=false 롤백 시 전 국면·전 포지션 8.0→2.0 복귀.
  - 선물(OKX) 청산 로직(update_perp_risk·plan_perp_exit)은 무변경.
"""
from __future__ import annotations

import copy
import sys
import unittest
from datetime import timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
FINALS = HERE.parent
sys.path.insert(0, str(FINALS))
sys.path.insert(0, str(HERE))

from core import Book, Ledger, QuoteBook, iso_kst, to_kst, ts_ms  # noqa: E402
import engine as E  # noqa: E402
import strategy as st  # noqa: E402
from test_engine_flow import FakeMD, fresh_state, FX  # noqa: E402

KST = timezone(timedelta(hours=9))
T0 = to_kst("2027-01-03T09:00:00+09:00")
T1 = to_kst("2027-01-03T09:30:00+09:00")


def _cand(**kw):
    c = {"market": "KRW-X", "coin": "X", "score": 85.0, "vpd": 50, "wpi5": 30, "vwpi5": 10,
         "vol_ratio": 3.0, "chg24": 3.0, "rs_pct": 4.0, "spread_pct": 0.1, "book_impact_pct": 0.01,
         "passed": True, "rejects": []}
    c.update(kw)
    return c


def _pos(entry=100.0, **kw):
    """보유 포지션 dict 기본형 (v1.8 키 없음 = 소급 전 기존 포지션)."""
    p = {"venue": "upbit", "market": "KRW-X", "coin": "X", "qty": 1000.0, "entry_price": entry,
         "opened_at_kst": iso_kst(T0), "peak_price": entry, "stop_price": round(entry * 0.95, 8),
         "tp1_done": False, "tp2_done": False}
    p.update(kw)
    return p


def _minute(ts_kst: str, o: float, h: float, l: float, c: float):
    return {"candle_date_time_kst": ts_kst, "opening_price": o, "high_price": h,
            "low_price": l, "trade_price": c}


class RegimeProfitLockParamsTest(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(E.load_config())

    def test_table_bull_neutral_bear(self):
        f = st.profit_lock_params
        self.assertEqual(f(self.cfg, "BULL"), (8.0, 2.0))
        self.assertEqual(f(self.cfg, "NEUTRAL"), (4.0, 2.0))
        self.assertEqual(f(self.cfg, "BEAR"), (5.0, 2.0))
        # 표에 없는 국면(CRASH)·None 은 기존 기본값
        self.assertEqual(f(self.cfg, "CRASH"), (8.0, 2.0))
        self.assertEqual(f(self.cfg, None), (8.0, 2.0))
        # 소문자도 허용
        self.assertEqual(f(self.cfg, "neutral"), (4.0, 2.0))

    def test_legacy_risk_keys_kept_for_rollback_safety(self):
        rk = self.cfg["risk"]
        self.assertEqual(rk["profit_lock_trigger_pct"], 8.0)
        self.assertEqual(rk["profit_lock_floor_pct"], 2.0)
        self.assertEqual(rk["trail_start_gain_pct"], 14.0)
        self.assertEqual(rk["trail_pct"], 8.0)
        self.assertEqual(rk["profit_lock_by_regime"]["apply_from"], "new_entries_only")

    def test_disabled_rollback_all_regimes_8_2(self):
        self.cfg["risk"]["profit_lock_by_regime"]["enabled"] = False
        f = st.profit_lock_params
        for rg in ("BULL", "NEUTRAL", "BEAR", "CRASH"):
            self.assertEqual(f(self.cfg, rg), (8.0, 2.0), rg)
        # 저장된 포지션 값이 있어도 롤백하면 8.0→2.0
        p = _pos(profit_lock_trigger_pct=4.0, profit_lock_floor_pct=2.0, entry_regime="NEUTRAL")
        self.assertEqual(st.profit_lock_params_for_position(p, self.cfg), (8.0, 2.0))
        st.update_risk_levels(p, 104.5, self.cfg)
        self.assertAlmostEqual(p["stop_price"], 95.0)        # 4.5% < 8.0% → 잠금 없음
        st.update_risk_levels(p, 108.0, self.cfg)
        self.assertAlmostEqual(p["stop_price"], 102.0)       # 8.0% → 하한 2.0%

    def test_position_without_keys_uses_default_8_2(self):
        # 현재 보유 KRW-DATA 와 같은 형태: regime_at_entry=BEAR 는 있으나 profit_lock_* 키 없음
        legacy = {"venue": "upbit", "market": "KRW-DATA", "coin": "DATA", "qty": 6505.85669748,
                  "entry_price": 76.63449000620204, "opened_at_kst": "2027-01-02T16:38:05+09:00",
                  "peak_price": 81.9, "stop_price": 72.80276551, "tp1_done": False, "tp2_done": False,
                  "score": 58.2, "regime_at_entry": "BEAR", "last_price": 78.1}
        self.assertNotIn("profit_lock_trigger_pct", legacy)
        self.assertEqual(st.profit_lock_params_for_position(legacy, self.cfg), (8.0, 2.0))
        st.update_risk_levels(legacy, 76.63449000620204 * 1.045, self.cfg)   # +4.5% (BEAR 새 트리거 5.0 미만)
        self.assertAlmostEqual(legacy["stop_price"], 72.80276551)             # 현행 8.0 문턱 → 잠금 없음
        st.update_risk_levels(legacy, 76.63449000620204 * 1.08, self.cfg)    # +8.0% → 현행 하한 2.0%
        self.assertAlmostEqual(legacy["stop_price"], round(76.63449000620204 * 1.02, 8))


class RegimeProfitLockExitTest(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(E.load_config())

    def _neutral_pos(self):
        return _pos(profit_lock_trigger_pct=4.0, profit_lock_floor_pct=2.0, entry_regime="NEUTRAL")

    def _bear_pos(self):
        return _pos(profit_lock_trigger_pct=5.0, profit_lock_floor_pct=2.0, entry_regime="BEAR")

    def _bull_pos(self):
        return _pos(profit_lock_trigger_pct=8.0, profit_lock_floor_pct=2.0, entry_regime="BULL")

    def test_neutral_4pct_touch_locks_2pct_then_exit_at_1_9pct(self):
        p = self._neutral_pos()
        st.update_risk_levels(p, 103.9, self.cfg)            # 3.9% → 미발동
        self.assertAlmostEqual(p["stop_price"], 95.0)
        st.update_risk_levels(p, 104.0, self.cfg)            # 4.0% 터치 → 하한 +2.0% 잠금
        self.assertAlmostEqual(p["stop_price"], 102.0)
        plan = st.prelim.plan_exit(p, 101.9, T1, self.cfg)   # 1.9% < 2.0% → 청산
        self.assertIsNotNone(plan)
        self.assertEqual(plan[0], 1.0)
        self.assertEqual(plan[1], "TRAIL_STOP")
        # 2.0% 위에서는 유지
        self.assertIsNone(st.prelim.plan_exit(p, 102.1, T1, self.cfg))

    def test_bear_4_5_not_triggered_vs_5_0_triggered(self):
        p = self._bear_pos()
        st.update_risk_levels(p, 104.5, self.cfg)
        self.assertAlmostEqual(p["stop_price"], 95.0)        # 4.5% < 5.0% 미발동
        self.assertIsNone(st.prelim.plan_exit(p, 101.0, T1, self.cfg))   # 잠금 없으니 1.0%에서도 유지
        st.update_risk_levels(p, 105.0, self.cfg)
        self.assertAlmostEqual(p["stop_price"], 102.0)
        self.assertEqual(st.prelim.plan_exit(p, 101.9, T1, self.cfg)[1], "TRAIL_STOP")

    def test_bull_keeps_8_0_trigger(self):
        p = self._bull_pos()
        st.update_risk_levels(p, 107.9, self.cfg)
        self.assertAlmostEqual(p["stop_price"], 95.0)
        st.update_risk_levels(p, 108.0, self.cfg)
        self.assertAlmostEqual(p["stop_price"], 102.0)

    def test_trail_14_8_unchanged(self):
        p = self._neutral_pos()
        st.update_risk_levels(p, 115.0, self.cfg)            # +15% → 트레일 8% (115×0.92=105.8)
        self.assertAlmostEqual(p["stop_price"], round(115.0 * 0.92, 8))
        p2 = self._neutral_pos()
        st.update_risk_levels(p2, 160.0, self.cfg)           # +60%↑ → 트레일 5% (160×0.95=152.0)
        self.assertAlmostEqual(p2["stop_price"], round(160.0 * 0.95, 8))

    def test_legacy_position_regime_at_entry_bear_not_retroactive(self):
        p = _pos(regime_at_entry="BEAR")                     # v1.8 저장 키 없음
        st.update_risk_levels(p, 104.5, self.cfg)            # +4.5%: BEAR 5.0 이었다면 발동했을 값
        self.assertAlmostEqual(p["stop_price"], 95.0)        # 현행 8.0 유지 → 미발동
        st.update_risk_levels(p, 108.0, self.cfg)
        self.assertAlmostEqual(p["stop_price"], 102.0)

    def test_hard_stop_classification_unchanged(self):
        p = self._neutral_pos()
        self.assertEqual(st.prelim.plan_exit(p, 94.9, T1, self.cfg), (1.0, "HARD_STOP"))

    def test_intrabar_minute_close_uses_position_params(self):
        # 1분봉: 1분차 고점 +4.5% → NEUTRAL 4.0 터치로 102 잠금, 2분차 종가 101.9 → TRAIL_STOP(종가 체결)
        mins = [_minute("2027-01-03T09:01:00", 100.5, 104.5, 100.2, 104.0),
                _minute("2027-01-03T09:02:00", 104.0, 104.2, 101.3, 101.9)]
        p = self._neutral_pos()
        trig = st.prelim.evaluate_intrabar_sequence(p, mins, T0, T1, self.cfg)
        self.assertEqual(len(trig), 1)
        self.assertEqual(trig[0]["reason"], "TRAIL_STOP")
        self.assertEqual(trig[0]["fill_basis"], "minute_close")
        self.assertAlmostEqual(trig[0]["price"], 101.9)
        self.assertAlmostEqual(p["stop_price"], 102.0)

        # 같은 분봉이라도 v1.8 키가 없는 기존 포지션은 8.0 문턱 → 발동 없음(소급 없음)
        legacy = _pos(regime_at_entry="NEUTRAL")
        self.assertEqual(st.prelim.evaluate_intrabar_sequence(legacy, mins, T0, T1, self.cfg), [])
        self.assertAlmostEqual(legacy["stop_price"], 95.0)

    def test_intrabar_bear_4_5_high_no_trigger_but_5_0_does(self):
        p = self._bear_pos()
        mins = [_minute("2027-01-03T09:01:00", 100.0, 104.5, 99.8, 104.0),
                _minute("2027-01-03T09:02:00", 104.0, 104.1, 101.0, 101.2)]
        self.assertEqual(st.prelim.evaluate_intrabar_sequence(p, mins, T0, T1, self.cfg), [])
        self.assertAlmostEqual(p["stop_price"], 95.0)

        p2 = self._bear_pos()
        mins2 = [_minute("2027-01-03T09:01:00", 100.0, 105.0, 99.8, 104.5),
                 _minute("2027-01-03T09:02:00", 104.5, 104.6, 101.0, 101.5)]
        trig = st.prelim.evaluate_intrabar_sequence(p2, mins2, T0, T1, self.cfg)
        self.assertEqual(len(trig), 1)
        self.assertEqual(trig[0]["reason"], "TRAIL_STOP")
        self.assertAlmostEqual(p2["stop_price"], 102.0)

    def test_prelim_patch_and_perp_untouched(self):
        self.assertIs(st.prelim.update_risk_levels, st.update_risk_levels)
        self.assertIsNot(st.prelim.update_perp_risk, st.update_risk_levels)
        self.assertTrue(callable(st.prelim.plan_perp_exit))


class RegimeProfitLockEntryFlowTest(unittest.TestCase):
    """_enter_spots 가 신규 진입 포지션에 국면별 잠금값을 저장하는지 + 청산 배선까지."""

    def setUp(self):
        self.cfg = copy.deepcopy(E.load_config())
        self.state, self.book = fresh_state(self.cfg)
        self.md = FakeMD()
        self.md.recv_ms = ts_ms(T0)
        E.set_order_clock(lambda: self.md.recv_ms)
        self.addCleanup(E.set_order_clock, None)
        self.md.upbit_book["KRW-X"] = ([[100, 100000]], [[99.9, 100000]], 100.0)
        self.tickers = {"KRW-X": {"trade_price": 100.0, "acc_trade_price_24h": 5e9}}

    def _regime(self, name):
        return {"regime": name, "table": self.cfg["btc_regime"]["table"][name]}

    def _enter(self, regime_name):
        self.state, self.book = fresh_state(self.cfg)
        self.md.recv_ms = ts_ms(T0)
        done = E._enter_spots(self.cfg, self.md, self.book, self.state, T0, FX, {}, QuoteBook(),
                              self.tickers, self._regime(regime_name), [_cand()])
        self.assertEqual(len(done), 1, regime_name)
        self.assertEqual(len(self.state["spot_positions"]), 1)
        return self.state["spot_positions"][0]

    def test_entry_records_regime_profit_lock_values(self):
        for rg, trig, floor in (("BULL", 8.0, 2.0), ("NEUTRAL", 4.0, 2.0), ("BEAR", 5.0, 2.0)):
            pos = self._enter(rg)
            self.assertEqual(pos["entry_regime"], rg)
            self.assertEqual(pos["regime_at_entry"], rg)
            self.assertAlmostEqual(pos["profit_lock_trigger_pct"], trig)
            self.assertAlmostEqual(pos["profit_lock_floor_pct"], floor)
            self.assertAlmostEqual(pos["stop_price"], 95.0)      # 진입 직후엔 하드스톱 -5%
            self.assertEqual(st.profit_lock_params_for_position(pos, self.cfg), (trig, floor))

    def test_entry_with_disabled_rollback_records_8_2(self):
        self.cfg["risk"]["profit_lock_by_regime"]["enabled"] = False
        for rg in ("BULL", "NEUTRAL", "BEAR"):
            pos = self._enter(rg)
            self.assertAlmostEqual(pos["profit_lock_trigger_pct"], 8.0)
            self.assertAlmostEqual(pos["profit_lock_floor_pct"], 2.0)
            self.assertEqual(st.profit_lock_params_for_position(pos, self.cfg), (8.0, 2.0))

    def test_end_to_end_neutral_entry_then_intrabar_lock_exit(self):
        pos = self._enter("NEUTRAL")
        self.assertAlmostEqual(pos["profit_lock_trigger_pct"], 4.0)
        # 다음 회차(09:30): 09:01 고점 +4.5% → 102 잠금, 09:02 종가 101.9 → TRAIL_STOP(종가 체결)
        mins = [_minute("2027-01-03T09:01:00", 100.5, 104.5, 100.2, 104.0),
                _minute("2027-01-03T09:02:00", 104.0, 104.2, 101.3, 101.9)]
        self.md.minute_candles = lambda market, count=60, to=None: list(mins)
        self.state["meta"]["last_run_kst"] = iso_kst(T0)
        self.tickers["KRW-X"] = {"trade_price": 101.9, "acc_trade_price_24h": 5e9}
        self.md.upbit_book["KRW-X"] = ([[102.0, 100000]], [[101.9, 100000]], 101.9)
        self.md.recv_ms = ts_ms(T1)
        done = E._manage_spots(self.cfg, self.md, self.book, self.state, T1, FX, {}, QuoteBook(),
                               self.tickers, self._regime("NEUTRAL"))
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0]["reason"], "TRAIL_STOP")
        self.assertEqual(done[0]["trade_kind"], "spot_sell")
        self.assertEqual(self.state["spot_positions"], [])

    def test_end_to_end_legacy_position_not_locked_at_neutral_4_5(self):
        # v1.8 키가 없는 기존 포지션(DATA 형태) — 같은 1분봉(고점 +4.5%, 종가 +1.9%)에도 잠기지 않는다
        self.state, self.book = fresh_state(self.cfg)
        self.md.recv_ms = ts_ms(T0)
        done = E._enter_spots(self.cfg, self.md, self.book, self.state, T0, FX, {}, QuoteBook(),
                              self.tickers, self._regime("NEUTRAL"), [_cand()])
        self.assertEqual(len(done), 1)
        pos = self.state["spot_positions"][0]
        for k in ("profit_lock_trigger_pct", "profit_lock_floor_pct", "entry_regime"):
            pos.pop(k, None)
        pos["regime_at_entry"] = "BEAR"          # 현재 KRW-DATA 처럼 국면 기록만 있는 상태
        mins = [_minute("2027-01-03T09:01:00", 100.5, 104.5, 100.2, 104.0),
                _minute("2027-01-03T09:02:00", 104.0, 104.2, 101.3, 101.9)]
        self.md.minute_candles = lambda market, count=60, to=None: list(mins)
        self.state["meta"]["last_run_kst"] = iso_kst(T0)
        self.tickers["KRW-X"] = {"trade_price": 101.9, "acc_trade_price_24h": 5e9}
        self.md.upbit_book["KRW-X"] = ([[102.0, 100000]], [[101.9, 100000]], 101.9)
        self.md.recv_ms = ts_ms(T1)
        done = E._manage_spots(self.cfg, self.md, self.book, self.state, T1, FX, {}, QuoteBook(),
                               self.tickers, self._regime("NEUTRAL"))
        self.assertEqual(done, [])
        self.assertEqual(len(self.state["spot_positions"]), 1)
        self.assertAlmostEqual(self.state["spot_positions"][0]["stop_price"], 95.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
