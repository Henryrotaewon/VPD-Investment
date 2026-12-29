#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jene 본선 엔진 단위 시험 — 코어(호가·체결·원장·MDD·환율)·전략 필터·엔진 순수 로직·공통 시험 하네스.

실행:  python3 -m unittest discover -s jene/finals/tests -p "test_*.py" -v
"""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
FINALS = HERE.parent
sys.path.insert(0, str(FINALS))
sys.path.insert(0, str(FINALS / "common_test"))

import core  # noqa: E402
from core import (Book, Ledger, QuoteBook, Reject, make_quote, perp_liquidation_price,  # noqa: E402
                  iso_kst, to_kst, ts_ms, floor_step)
import audit as finals_audit  # noqa: E402
import engine as finals_engine  # noqa: E402
import strategy as st  # noqa: E402

KST = timezone(timedelta(hours=9))
T0 = datetime(2027, 1, 3, 9, 0, 0, tzinfo=KST)
FX = {"fx_krw": 1350.0, "source": "test", "candle_kst": "2027-01-03T08:59:00+09:00", "fallback": False}


def q(venue, symbol, kind, asks, bids, t_ms=None, recv_ms=None, seq=None):
    t = ts_ms(T0) if t_ms is None else t_ms
    return make_quote(venue, symbol, kind, asks, bids, t, t if recv_ms is None else recv_ms, seq=seq)


def new_book(initial=5_000_000.0, venue="upbit", asset="KRW"):
    b = Book(ledger=Ledger(None))
    b.deposit(venue, asset, initial, T0, reason="test")
    return b


class CoreSpotTest(unittest.TestCase):
    def test_multi_level_10pct_cap_and_fees(self):
        b = new_book(1_000_000)
        qs = QuoteBook()
        qs.put(q("upbit", "KRW-X", "spot", [[100, 100], [101, 400]], [[99, 500]]))
        row = b.spot_buy("upbit", "KRW-X", 30, qs, T0, FX)
        self.assertAlmostEqual(row["qty"], 30.0)
        self.assertAlmostEqual(row["price"], 3020 / 30)
        self.assertAlmostEqual(row["notional"], 3020.0)
        self.assertAlmostEqual(row["fee"], 3020 * 0.0005)
        self.assertAlmostEqual(row["extra_cost"], 3020 * 0.0005)
        self.assertAlmostEqual(b.asset_balance("upbit", "KRW"), 1_000_000 - 3020 * 1.001, places=6)
        self.assertAlmostEqual(b.asset_balance("upbit", "X"), 30.0)
        # levels used: 10 @100 (10% of 100), 20 @101 (of 40 allowed)
        self.assertEqual([round(l["taken"], 6) for l in row["levels"]], [10.0, 20.0])

    def test_reuse_blocked_until_book_refresh(self):
        b = new_book(1_000_000)
        qs = QuoteBook()
        qs.put(q("upbit", "KRW-X", "spot", [[100, 100]], [[99, 100]]))
        row1 = b.spot_buy("upbit", "KRW-X", 8, qs, T0, FX)
        self.assertAlmostEqual(row1["qty"], 8.0)
        row2 = b.spot_buy("upbit", "KRW-X", 8, qs, T0, FX)
        self.assertAlmostEqual(row2["qty"], 2.0)       # 남은 10% 한도 2개만
        self.assertTrue(row2["partial"])
        # 같은 호가에서 한 번 더 → 잔량 0 → 거절
        with self.assertRaises(Reject) as cm:
            b.spot_buy("upbit", "KRW-X", 1, qs, T0, FX)
        self.assertEqual(cm.exception.code, "NO_LIQUIDITY_AT_10PCT")
        # 같은 가격·같은 잔량의 새 스냅샷 → 사용량 유지 (재사용 금지)
        qs.put(q("upbit", "KRW-X", "spot", [[100, 100]], [[99, 100]], t_ms=ts_ms(T0) + 1000, seq=2))
        with self.assertRaises(Reject):
            b.spot_buy("upbit", "KRW-X", 1, qs, T0 + timedelta(seconds=1), FX)
        # 표시 잔량이 커진 새 스냅샷 → 한도 새로 시작 (20)
        qs.put(q("upbit", "KRW-X", "spot", [[100, 200]], [[99, 100]], t_ms=ts_ms(T0) + 2000, seq=3))
        row3 = b.spot_buy("upbit", "KRW-X", 15, qs, T0 + timedelta(seconds=2), FX)
        self.assertAlmostEqual(row3["qty"], 15.0)

    def test_stale_quote_entry_blocked_but_exit_allowed(self):
        b = new_book(1_000_000)
        qs = QuoteBook()
        t0 = ts_ms(T0)
        qs.put(q("upbit", "KRW-X", "spot", [[100, 100]], [[99, 100]], t_ms=t0, recv_ms=t0))
        with self.assertRaises(Reject) as cm:
            b.spot_buy("upbit", "KRW-X", 5, qs, T0, FX, now_ms=t0 + 5001)
        self.assertEqual(cm.exception.code, "STALE_QUOTE")
        # 거절된 주문은 호가 사용량을 소모하지 않는다
        row = b.spot_buy("upbit", "KRW-X", 5, qs, T0, FX, now_ms=t0 + 5000)
        self.assertAlmostEqual(row["qty"], 5.0)
        # 매도(청산)는 5초 지난 호가도 허용
        row2 = b.spot_sell("upbit", "KRW-X", 5, qs, T0, FX, now_ms=t0 + 60000)
        self.assertAlmostEqual(row2["qty"], 5.0)

    def test_insufficient_cash_and_coin_rejected(self):
        b = new_book(100_000)
        qs = QuoteBook()
        qs.put(q("upbit", "KRW-X", "spot", [[1000, 1000]], [[999, 1000]]))
        with self.assertRaises(Reject) as cm:
            b.spot_buy("upbit", "KRW-X", 100, qs, T0, FX)   # 100,000 * 1.001 = 100,100 > 100,000
        self.assertEqual(cm.exception.code, "INSUFFICIENT_CASH")
        with self.assertRaises(Reject) as cm2:
            b.spot_sell("upbit", "KRW-X", 1, qs, T0, FX)
        self.assertEqual(cm2.exception.code, "INSUFFICIENT_COIN")
        self.assertAlmostEqual(b.asset_balance("upbit", "KRW"), 100_000.0)  # 변동 없음

    def test_bithumb_fee_025pct(self):
        b = new_book(1_000_000, venue="bithumb")
        qs = QuoteBook()
        qs.put(q("bithumb", "KRW-X", "spot", [[100_000, 1000]], [[99_000, 1000]]))
        row = b.spot_buy("bithumb", "KRW-X", 9, qs, T0, FX)
        self.assertAlmostEqual(row["total_cost"], 900_000 * 1.003)
        row2 = b.spot_sell("bithumb", "KRW-X", 9, qs, T0, FX)
        self.assertAlmostEqual(row2["proceeds"], 891_000 * 0.997)
        self.assertAlmostEqual(b.asset_balance("bithumb", "KRW"), 1_000_000 - 900_000 * 1.003 + 891_000 * 0.997, places=5)


class CorePerpTest(unittest.TestCase):
    def _open(self, b, qs, side="short", contracts=5, lev=5, mmr=0.0125, px=100.0, **kw):
        spec = {"ct_val": 1.0, "lot_sz": 1.0, "min_sz": 0.0, "mmr": mmr, "max_lever": 50.0,
                "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": kw.get("margin_mode", "isolated")}
        return b.swap_open("okx", "X-USDT-SWAP", side, contracts, lev, qs, T0, FX, spec=spec, **kw)

    def test_short_open_funding_close_accounting(self):
        b = new_book(1000, venue="okx", asset="USDT")
        qs = QuoteBook()
        qs.put(q("okx", "X-USDT-SWAP", "swap", [[100.1, 1000]], [[100, 1000]]))
        row = self._open(b, qs, side="short", contracts=5, lev=5)
        self.assertAlmostEqual(row["qty"], 5.0)
        self.assertAlmostEqual(row["margin_usdt"], 100.0)
        self.assertAlmostEqual(b.asset_balance("okx", "USDT"), 1000 - 100 - 0.5)
        want_liq = (100 + 500) / (5 * (0.0125 + 0.0005 + 1))
        self.assertAlmostEqual(row["liquidation_price"], want_liq, places=8)
        b.settle_funding("okx", "X-USDT-SWAP", ts_ms(T0) + 30 * 60000, 0.0001, 98.0, T0 + timedelta(minutes=30), FX)
        qs.put(q("okx", "X-USDT-SWAP", "swap", [[97, 1000]], [[96.9, 1000]], t_ms=ts_ms(T0) + 60 * 60000))
        row2 = b.swap_close("okx", "X-USDT-SWAP", 5, qs, T0 + timedelta(minutes=60), FX)
        want = 1000 - 500 * 0.001 + 5 * 98 * 0.0001 + 5 * (100 - 97) - 485 * 0.001
        self.assertAlmostEqual(b.asset_balance("okx", "USDT"), want, places=8)
        self.assertTrue(row2["closed"])
        self.assertEqual(b.state["positions"], {})

    def test_long_pays_positive_funding_and_lot_floor(self):
        b = new_book(500, venue="okx", asset="USDT")
        qs = QuoteBook()
        qs.put(q("okx", "X-USDT-SWAP", "swap", [[50, 1000]], [[49.9, 1000]]))
        row = self._open(b, qs, side="long", contracts=8.9, lev=4, px=50.0)
        self.assertAlmostEqual(row["contracts"], 8.0)         # 8.9 → 주문 단위 1 로 절사
        b.settle_funding("okx", "X-USDT-SWAP", ts_ms(T0) + 30 * 60000, 0.0002, 55.0, T0 + timedelta(minutes=30), FX)
        self.assertLess(b.state["positions"]["okx:X-USDT-SWAP"]["funding_usdt"], 0)
        qs.put(q("okx", "X-USDT-SWAP", "swap", [[56.1, 1000]], [[56, 1000]], t_ms=ts_ms(T0) + 3600000))
        b.swap_close("okx", "X-USDT-SWAP", 8, qs, T0 + timedelta(minutes=60), FX)
        want = 500 - 400 * 0.001 - 8 * 55 * 0.0002 + 8 * (56 - 50) - 448 * 0.001
        self.assertAlmostEqual(b.asset_balance("okx", "USDT"), want, places=8)

    def test_leverage_guards(self):
        b = new_book(1000, venue="okx", asset="USDT")
        qs = QuoteBook()
        qs.put(q("okx", "X-USDT-SWAP", "swap", [[100, 1000]], [[99, 1000]]))
        spec = {"ct_val": 1.0, "lot_sz": 1.0, "mmr": 0.0125, "max_lever": 20.0, "lever_checked_ms": ts_ms(T0)}
        with self.assertRaises(Reject) as cm:
            b.swap_open("okx", "X-USDT-SWAP", "long", 1, 25.0, qs, T0, FX, spec=spec)
        self.assertEqual(cm.exception.code, "LEVERAGE_EXCEEDS_EXCHANGE_MAX")
        spec2 = dict(spec, lever_checked_ms=0)
        with self.assertRaises(Reject) as cm2:
            b.swap_open("okx", "X-USDT-SWAP", "long", 1, 2.0, qs, T0, FX, spec=spec2)
        self.assertEqual(cm2.exception.code, "LEVERAGE_NOT_CHECKED")
        # 확인 시각이 있으면 정상 진입 가능 (배율 2 ≤ 한도 20)
        row = b.swap_open("okx", "X-USDT-SWAP", "long", 1, 2.0, qs, T0, FX, spec=spec)
        self.assertAlmostEqual(row["contracts"], 1.0)

    def test_insufficient_margin_rejected(self):
        b = new_book(10, venue="okx", asset="USDT")
        qs = QuoteBook()
        qs.put(q("okx", "X-USDT-SWAP", "swap", [[100, 1000]], [[99, 1000]]))
        with self.assertRaises(Reject) as cm:
            self._open(b, qs, side="long", contracts=1, lev=2)
        self.assertEqual(cm.exception.code, "INSUFFICIENT_MARGIN")
        self.assertEqual(b.state["positions"], {})

    def test_isolated_liquidation_loses_margin_only(self):
        b = new_book(100, venue="okx", asset="USDT")
        qs = QuoteBook()
        qs.put(q("okx", "X-USDT-SWAP", "swap", [[100, 1000]], [[99.9, 1000]]))
        row = self._open(b, qs, side="long", contracts=5, lev=10, mmr=0.01)
        want_liq = (50 - 500) / (5 * (0.01 + 0.0005 - 1))
        self.assertAlmostEqual(row["liquidation_price"], want_liq, places=8)
        self.assertEqual(b.check_liquidation({"okx:X-USDT-SWAP": 91.0}, T0, FX), [])
        rows = b.check_liquidation({"okx:X-USDT-SWAP": 90.9}, T0, FX)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["type"], "liquidation")
        # 격리: 증거금 50 만 잃고 지갑의 나머지(49.5)는 남는다
        self.assertAlmostEqual(b.asset_balance("okx", "USDT"), 49.5, places=8)
        self.assertEqual(b.state["positions"], {})

    def test_cross_margin_liquidation_wipes_wallet(self):
        b = new_book(100, venue="okx", asset="USDT")
        qs = QuoteBook()
        qs.put(q("okx", "X-USDT-SWAP", "swap", [[100, 1000]], [[99.9, 1000]]))
        row = self._open(b, qs, side="long", contracts=5, lev=10, mmr=0.01, margin_mode="cross")
        self.assertAlmostEqual(row["liquidation_price"], (5 * 100 - 99.5) / (5 - 0.0105 * 5), places=6)
        self.assertEqual(b.check_liquidation({"okx:X-USDT-SWAP": 80.96}, T0, FX), [])
        rows = b.check_liquidation({"okx:X-USDT-SWAP": 80.94}, T0, FX)
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(b.asset_balance("okx", "USDT"), 0.0)


class TransferValuationTest(unittest.TestCase):
    def test_transfer_lock_and_single_count(self):
        b = new_book(2000, venue="upbit", asset="USDT")
        b.transfer("upbit", "okx", "USDT", 1000, 1, 30, T0)
        self.assertAlmostEqual(b.asset_balance("upbit", "USDT"), 999.0)
        self.assertAlmostEqual(b.valuation({}, FX)["equity_krw"], 1999 * 1350)
        self.assertEqual(b.settle_transfers(T0 + timedelta(minutes=10)), [])
        with self.assertRaises(Reject):
            b.swap_open("okx", "X-USDT-SWAP", "long", 5, 2, QuoteBook(), T0 + timedelta(minutes=10), FX,
                        spec={"ct_val": 1.0, "lot_sz": 1.0, "mmr": 0.0125, "max_lever": 50,
                              "lever_checked_ms": ts_ms(T0)})
        rows = b.settle_transfers(T0 + timedelta(minutes=30))
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(b.asset_balance("okx", "USDT"), 1000.0)
        self.assertAlmostEqual(b.valuation({}, FX)["equity_krw"], 1999 * 1350)

    def test_fx_change_moves_valuation(self):
        b = Book(ledger=Ledger(None))
        b.deposit("okx", "USDT", 1000, T0)
        self.assertAlmostEqual(b.valuation({}, {"fx_krw": 1350})["equity_krw"], 1000 * 1350)
        self.assertAlmostEqual(b.valuation({}, {"fx_krw": 1400})["equity_krw"], 1000 * 1400)


class LedgerAuditTest(unittest.TestCase):
    def test_hash_chain_and_tamper_detection(self):
        b = new_book(1_000_000)
        qs = QuoteBook()
        qs.put(q("upbit", "KRW-X", "spot", [[100, 100]], [[99, 100]]))
        b.spot_buy("upbit", "KRW-X", 10, qs, T0, FX)
        b.snapshot("HOURLY", T0 + timedelta(hours=1), {"upbit:X": 100}, FX)
        rows = b.ledger.rows
        self.assertTrue(Ledger.verify_rows(rows)["ok"])
        res = finals_audit.audit_rows(rows)
        self.assertTrue(res["ok"], res["errors"])
        tampered = copy.deepcopy(rows)
        tampered[1]["qty"] = 999
        self.assertFalse(Ledger.verify_rows(tampered)["ok"])

    def test_correction_row_is_appended_not_edited(self):
        led = Ledger(None)
        led.append({"type": "snapshot", "ts_kst": iso_kst(T0), "equity_krw": 1})
        n = len(led.rows)
        led.append_correction(1, "오기 정정", iso_kst(T0 + timedelta(minutes=1)), {"equity_krw": 2})
        self.assertEqual(len(led.rows), n + 1)
        self.assertEqual(led.rows[0]["equity_krw"], 1)
        self.assertTrue(led.verify()["ok"])

    def test_mdd_chain(self):
        b = Book(ledger=Ledger(None))
        b.deposit("upbit", "KRW", 4_000_000, T0)
        b.deposit("okx", "USDT", 1000, T0)
        r0 = b.snapshot("START", T0, {}, {"fx_krw": 1000})
        self.assertEqual(r0["equity_krw"], 5_000_000)
        r1 = b.snapshot("HOURLY", T0 + timedelta(hours=1), {}, {"fx_krw": 1100})
        self.assertAlmostEqual(r1["equity_krw"], 5_100_000)
        self.assertEqual(r1["peak_equity_krw"], 5_100_000)
        r2 = b.snapshot("HOURLY", T0 + timedelta(hours=2), {}, {"fx_krw": 900})
        self.assertAlmostEqual(r2["drawdown_pct"], (4_900_000 / 5_100_000 - 1) * 100, places=5)
        self.assertAlmostEqual(r2["mdd_pct"], r2["drawdown_pct"], places=5)
        r3 = b.snapshot("HOURLY", T0 + timedelta(hours=3), {}, {"fx_krw": 1200})
        self.assertEqual(r3["drawdown_pct"], 0.0)
        self.assertAlmostEqual(r3["mdd_pct"], r2["mdd_pct"], places=6)
        self.assertTrue(finals_audit.audit_rows(b.ledger.rows)["ok"])


class CommonTestHarnessTest(unittest.TestCase):
    def test_jene_common_test_cases_all_pass(self):
        import run as common_run
        res = common_run.run_all()
        self.assertEqual(len(res), 11)
        for r in res:
            self.assertTrue(r["ok"], f"{r['name']}: {r['fails']}")

    def test_claude_draft_interop(self):
        src = FINALS.parents[1] / "claude_round2" / "common_test" / "cases.json"
        if not src.exists():
            self.skipTest("claude_round2/common_test/cases.json 없음")
        import draft_adapter
        data = json.loads(src.read_text(encoding="utf-8"))
        for c in data["시험"]:
            bad, eq = draft_adapter.run_case(c)
            self.assertEqual(bad, [], f"{c['이름']}: {bad}")


class StrategyFilterTest(unittest.TestCase):
    def setUp(self):
        self.cfg = finals_engine.load_config()

    def test_depth_check_blocks_thin_book(self):
        # 잔량 10% 규칙으로 30개를 사려는데 2단계까지 10% 만으로는 부족
        quote = q("upbit", "KRW-X", "spot", [[100, 20], [101, 20]], [[99, 100]])
        d = st.book_depth_check(quote, "upbit", "buy", 10.0, ts_ms(T0))
        self.assertTrue(d["ok"])
        self.assertAlmostEqual(d["filled"], 4.0)       # 2 + 2
        self.assertAlmostEqual(d["fill_ratio"], 0.4)
        self.assertGreater(d["impact_pct"], 0.0)

    def test_spot_depth_gate_rejects_wide_spread(self):
        cfg = self.cfg
        quote = q("upbit", "KRW-TRUST", "spot", [[100.4, 100000]], [[99.6, 100000]])
        row = {"market": "KRW-TRUST", "coin": "TRUST", "score": 70.0, "rejects": []}
        fin = st.spot_depth_gate(row, quote, cfg, ts_ms(T0), 1_000_000, 5_000_000)
        self.assertIn("SPREAD_WIDE_FINALS", row["rejects"])
        self.assertGreater(fin["spread_pct"], 0.35)

    def test_spot_depth_gate_passes_deep_book(self):
        quote = q("upbit", "KRW-X", "spot", [[100, 100000]], [[99.9, 100000]])
        row = {"market": "KRW-X", "coin": "X", "score": 70.0, "rejects": []}
        st.spot_depth_gate(row, quote, self.cfg, ts_ms(T0), 1_000_000, 5_000_000)
        self.assertEqual(row["rejects"], [])

    def test_spot_slot_budget_respects_exposure_and_cash_floor(self):
        tbl = self.cfg["btc_regime"]["table"]["NEUTRAL"]
        cand = {"score": 85.0}
        b1 = st.spot_slot_budget(cand, 5_000_000, 0, 5_000_000, tbl, self.cfg)
        self.assertAlmostEqual(b1, 5_000_000 * 0.20)  # slot 20% (conviction 1.0)
        b2 = st.spot_slot_budget(cand, 5_000_000, 2_900_000, 2_100_000, tbl, self.cfg)
        self.assertAlmostEqual(b2, 5_000_000 * 0.60 - 2_900_000)  # 노출 상한 60%
        b3 = st.spot_slot_budget({"score": 65.0}, 5_000_000, 0, 5_000_000, tbl, self.cfg)
        self.assertLess(b3, b1)

    def test_perp_margin_budget_caps_total_30pct(self):
        cfg = self.cfg
        self.assertAlmostEqual(st.perp_margin_budget(5_000_000, 0, cfg), 750_000)
        self.assertAlmostEqual(st.perp_margin_budget(5_000_000, 1_360_000, cfg), 140_000)

    def test_perp_leverage_for_default_and_boost(self):
        cfg = self.cfg
        self.assertEqual(st.perp_leverage_for(cfg, 70.0, "BULL", {"max_lever": 50}), 2.0)
        self.assertEqual(st.perp_leverage_for(cfg, 90.0, "BULL", {"max_lever": 50}), 3.0)
        self.assertEqual(st.perp_leverage_for(cfg, 90.0, "NEUTRAL", {"max_lever": 50}), 2.0)
        self.assertEqual(st.perp_leverage_for(cfg, 90.0, "BULL", {"max_lever": 2.5}), 2.5)

    def test_prelim_signal_functions_reused(self):
        # 예비 엔진 함수가 그대로 로드되는지 (읽기 전용 재사용)
        self.assertTrue(hasattr(st.prelim, "build_candidates"))
        self.assertTrue(hasattr(st.prelim, "evaluate_intrabar_sequence"))
        self.assertTrue(hasattr(st.prelim, "evaluate_perp_intrabar_sequence"))
        cfg = self.cfg
        candles = [{"opening_price": 100, "high_price": 105, "low_price": 90, "trade_price": 101,
                    "candle_acc_trade_price": 1000} for _ in range(5)]
        wm = st.prelim.wick_metrics(candles)
        self.assertIn("wpi5", wm)

    def test_fee_config_matches_confirmed_table(self):
        f = self.cfg["fees"]
        self.assertEqual(f["upbit_krw_taker_pct"], 0.05)
        self.assertEqual(f["bithumb_krw_taker_pct"], 0.25)
        self.assertEqual(f["okx_usdt_swap_taker_pct"], 0.05)
        self.assertEqual(f["extra_cost_pct_per_side"], 0.05)
        self.assertEqual(self.cfg["quote_rules"]["level_use_fraction"], 0.10)
        self.assertEqual(self.cfg["quote_rules"]["max_entry_age_ms"], 5000)
        self.assertEqual(self.cfg["rounds"]["1"]["start_kst"], "2027-01-03T09:00:00+09:00")
        self.assertEqual(self.cfg["rounds"]["1"]["end_kst"], "2027-01-10T09:00:00+09:00")


class EnginePureTest(unittest.TestCase):
    def setUp(self):
        self.cfg = finals_engine.load_config()

    def test_round_phases(self):
        cfg = self.cfg
        self.assertEqual(finals_engine.select_round(cfg, None, to_kst("2026-12-29T10:00:00+09:00")),
                         (1, "PRE_START"))
        self.assertEqual(finals_engine.select_round(cfg, None, to_kst("2027-01-03T09:00:00+09:00")),
                         (1, "ACTIVE"))
        self.assertEqual(finals_engine.select_round(cfg, None, to_kst("2027-01-10T09:00:00+09:00")),
                         (2, "PRE_START"))
        self.assertEqual(finals_engine.select_round(cfg, None, to_kst("2027-01-11T10:00:00+09:00")),
                         (2, "ACTIVE"))
        self.assertEqual(finals_engine.select_round(cfg, None, to_kst("2027-01-27T00:00:00+09:00")),
                         (3, "ENDED"))

    def test_scheduled_hourly_and_0730(self):
        cfg = self.cfg
        now = to_kst("2027-01-03T09:00:00+09:00")
        state = finals_engine.new_state(cfg, 1, now)
        book = Book(ledger=Ledger(None))
        book.deposit("upbit", "KRW", 5_000_000, now)
        book.snapshot("START", now, {}, FX)
        # 09:00 시작 → 10:00 첫 정각
        rows = finals_engine.scheduled_snapshots(cfg, book, state, now + timedelta(minutes=2), {}, FX)
        self.assertEqual(rows, [])
        rows = finals_engine.scheduled_snapshots(cfg, book, state, now + timedelta(hours=1, minutes=3), {}, FX)
        self.assertEqual([r["snapshot_kind"] for r in rows], ["HOURLY"])
        self.assertEqual(rows[0]["scheduled_kst"], "2027-01-03T10:00:00+09:00")
        # 다음날 07:31 → 정각 누락은 이벤트, 07:00 정각과 07:30 일일 스냅샷
        t2 = to_kst("2027-01-04T07:31:00+09:00")
        rows2 = finals_engine.scheduled_snapshots(cfg, book, state, t2, {}, FX)
        kinds = [r["snapshot_kind"] for r in rows2]
        self.assertIn("HOURLY", kinds)
        self.assertIn("DAILY_0730", kinds)
        self.assertEqual(state["meta"]["last_0730_date"], "2027-01-04")

    def test_finalize_end_snapshot(self):
        now = to_kst("2027-01-03T09:00:00+09:00")
        state = finals_engine.new_state(self.cfg, 1, now)
        book = Book(ledger=Ledger(None))
        book.deposit("upbit", "KRW", 5_000_000, now)
        book.snapshot("START", now, {}, FX)
        row = finals_engine.finalize_end(book, state, to_kst("2027-01-10T09:05:00+09:00"), {}, FX)
        self.assertEqual(row["snapshot_kind"], "END")
        self.assertEqual(state["meta"]["status"], "ENDED")

    def test_pre_start_creates_no_files(self):
        with tempfile.TemporaryDirectory() as d:
            paths = finals_engine.round_paths(self.cfg, 1, d)
            args = type("A", (), {"as_of": "2026-12-29T10:00:00+09:00", "round": None, "state_dir": d,
                                  "dry_run": False, "scan_only": False})()
            rc = finals_engine.run_cycle(self.cfg, args, md=None)
            self.assertEqual(rc, 0)
            self.assertFalse(paths["ledger"].exists())
            self.assertFalse(paths["state"].exists())

    def test_open_round_starts_with_5m_cash_and_start_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            paths = finals_engine.round_paths(self.cfg, 1, d)
            now = to_kst("2027-01-03T09:01:00+09:00")
            state, book, ledger = finals_engine.open_round(self.cfg, 1, paths, now, FX)
            self.assertEqual(ledger.rows[0]["type"], "deposit")
            self.assertEqual(ledger.rows[0]["amount"], 5_000_000.0)
            self.assertEqual(ledger.rows[1]["snapshot_kind"], "START")
            self.assertEqual(ledger.rows[1]["equity_krw"], 5_000_000.0)
            self.assertEqual(ledger.rows[1]["mdd_pct"], 0.0)
            self.assertAlmostEqual(book.asset_balance("upbit", "KRW"), 5_000_000.0)
            self.assertTrue(ledger.verify()["ok"])
            # 다시 열면 새로 초기화하지 않는다
            state2, book2, ledger2 = finals_engine.open_round(self.cfg, 1, paths, now + timedelta(minutes=5), FX)
            self.assertEqual(len(ledger2.rows), 2)

    def test_apply_spot_sell_partial_and_cooldown(self):
        cfg = self.cfg
        now = T0
        state = {"spot_positions": [], "cooldowns": {}}
        pos = {"market": "KRW-X", "coin": "X", "qty": 100.0, "cost_krw": 100_000.0, "score": 80.0}
        state["spot_positions"].append(pos)
        row = {"qty": 35.0, "proceeds": 40_000.0}
        out1 = finals_engine._apply_spot_sell(cfg, state, pos, row, "TAKE_PROFIT_1", now)
        self.assertAlmostEqual(pos["qty"], 65.0)
        self.assertAlmostEqual(pos["cost_krw"], 65_000.0)
        self.assertAlmostEqual(out1["pnl_krw"], 5_000.0)
        self.assertIn(pos, state["spot_positions"])
        row2 = {"qty": 65.0, "proceeds": 55_000.0}
        finals_engine._apply_spot_sell(cfg, state, pos, row2, "HARD_STOP", now)
        self.assertNotIn(pos, state["spot_positions"])
        self.assertIn("KRW-X", state["cooldowns"])
        self.assertEqual(state["cooldowns"]["KRW-X"], iso_kst(now + timedelta(hours=24)))
        self.assertEqual(state["stats"]["closed"], 1)
        self.assertEqual(state["stats"]["losses"], 1)

    def test_round_lock_marks_stop_new(self):
        cfg = self.cfg
        state = finals_engine.new_state(cfg, 1, T0)
        book = Book(ledger=Ledger(None))
        book.deposit("okx", "USDT", 1000, T0)
        # 평가 5,850,000 (fx 1350 → 1000 USDT = 1,350,000 + 4,500,000 KRW): +17% → STOP_NEW
        book.deposit("upbit", "KRW", 4_500_000, T0)
        fx = {"fx_krw": 1350.0, "source": "test"}
        finals_engine._round_lock_check(cfg, None, book, state, T0, fx, {}, QuoteBook())
        self.assertEqual(state["meta"]["round_lock"], "STOP_NEW")


class LiveFxAdapterTest(unittest.TestCase):
    """네트워크가 닿는 환경에서만 실행 (닿지 않으면 skip)."""

    def test_fx_previous_close_is_completed_candle(self):
        cfg = finals_engine.load_config()
        try:
            md = finals_engine.FinalsMarket(cfg)
            now = datetime.now(KST)
            fx = md.fx_previous_close(now)
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"네트워크 없음: {e}")
        if fx is None:
            self.skipTest("환율 API 응답 없음")
        self.assertGreater(fx["fx_krw"], 500)
        self.assertIn("source", fx)
        if fx["source"] == "upbit_krw_usdt_1m_close":
            candle = to_kst(fx["candle_kst"])
            self.assertLessEqual(candle + timedelta(minutes=1), now + timedelta(seconds=1))
            self.assertGreater(candle + timedelta(minutes=1), now - timedelta(minutes=10))


if __name__ == "__main__":
    unittest.main(verbosity=2)
