#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jene 본선 엔진 — 진입·청산 흐름 시험 (가짜 시세 어댑터로 네트워크 없이)

_enter_spots · _manage_spots · _enter_perps · _manage_perps · _ensure_okx_usdt 가
실제 QuoteBook·Book·원장을 통해 규칙대로 동작하는지 확인한다.
"""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
FINALS = HERE.parent
sys.path.insert(0, str(FINALS))

from core import Book, Ledger, QuoteBook, make_quote, iso_kst, to_kst, ts_ms  # noqa: E402
import engine as E  # noqa: E402
import strategy as st  # noqa: E402

KST = timezone(timedelta(hours=9))
T0 = to_kst("2027-01-03T09:00:00+09:00")
T1 = to_kst("2027-01-03T09:30:00+09:00")
FX = {"fx_krw": 1350.0, "source": "test", "candle_kst": "2027-01-03T08:59:00+09:00", "fallback": False}


class FakeMD:
    """필요한 메서드만 가진 가짜 시세 어댑터."""

    def __init__(self):
        self.upbit_book = {}     # market → (asks, bids, px)
        self.okx_book = {}       # inst → (asks, bids)
        self.marks = {}          # inst → mark px
        self.funding = {}        # inst → [rows]
        self.tiers = {}          # family → rows
        self.funding_rate = {}   # inst → pct
        self.okx_candles_map = {}
        self.recv_ms = ts_ms(T1)

    # --- Upbit ---
    def upbit_quotes(self, markets):
        out = {}
        now_ms = self.recv_ms
        for m in markets:
            if m in self.upbit_book:
                asks, bids, _ = self.upbit_book[m]
                out[m] = make_quote("upbit", m, "spot", asks, bids, now_ms, now_ms, seq=1)
        return out

    def minute_candles(self, market, count=60, to=None):
        return []

    # --- OKX ---
    def okx_quote(self, inst, recv_ms=None, depth=20):
        if inst not in self.okx_book:
            return None
        asks, bids = self.okx_book[inst]
        now_ms = self.recv_ms
        return make_quote("okx", inst, "swap", asks, bids, now_ms, now_ms, seq=1)

    def okx_mark_price(self, inst):
        return self.marks.get(inst)

    def okx_funding_history(self, inst, limit=100):
        return self.funding.get(inst, [])

    def okx_candles(self, inst, bar="1m", limit=300):
        return self.okx_candles_map.get(inst, [])

    def okx_tier_for(self, inst, contracts, checked_ms=None):
        fam = inst[:-5] if inst.endswith("-SWAP") else inst
        rows = self.tiers.get(fam)
        if not rows:
            return None
        return dict(rows[0], checked_ms=checked_ms or ts_ms(T1))

    def okx_swaps(self):
        return {"X": {"inst_id": "X-USDT-SWAP", "ct_val": 1.0, "lot_sz": 1.0, "min_sz": 1.0, "max_lever": 50.0}}

    def okx_swap_tickers(self):
        return {"X-USDT-SWAP": {"last": 100.0, "ask": 100.1, "bid": 100.0, "vol_ccy24h": 1e6, "ts": ts_ms(T1)}}

    def okx_open_interest(self):
        return {"X-USDT-SWAP": {"oi_usd": 5e6, "oi": 1000.0}}

    def okx_funding_rate(self, inst):
        pct = self.funding_rate.get(inst, 0.01)
        return {"funding_rate_pct": pct, "funding_time_ms": ts_ms(T1) + 3600_000, "next_funding_time_ms": ts_ms(T1) + 3600_000}


def fresh_state(cfg, cash=5_000_000.0):
    state = E.new_state(cfg, 1, T0)
    book = Book(state["book"], Ledger(None), fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg))
    book.deposit("upbit", "KRW", cash, T0, reason="test")
    book.snapshot("START", T0, {}, FX)
    return state, book


class SpotFlowTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.state, self.book = fresh_state(self.cfg)
        self.md = FakeMD()
        self.md.recv_ms = ts_ms(T0)
        # 감사 5번: 기본 주문 시계는 실시간 벽시계 — 가짜 시각 시험은 주문 시계를 주입한다
        E.set_order_clock(lambda: self.md.recv_ms)
        self.addCleanup(E.set_order_clock, None)
        self.md.upbit_book["KRW-X"] = ([[100, 100000]], [[99.9, 100000]], 100.0)
        self.tickers = {"KRW-X": {"trade_price": 100.0, "acc_trade_price_24h": 5e9}}
        self.regime = {"regime": "NEUTRAL", "table": self.cfg["btc_regime"]["table"]["NEUTRAL"]}

    def test_enter_spot_creates_position_trade_and_snapshot(self):
        cand = {"market": "KRW-X", "coin": "X", "score": 85.0, "vpd": 50, "wpi5": 30, "vwpi5": 10,
                "vol_ratio": 3.0, "chg24": 3.0, "rs_pct": 4.0, "spread_pct": 0.1, "book_impact_pct": 0.01,
                "passed": True, "rejects": []}
        qs = QuoteBook()
        done = E._enter_spots(self.cfg, self.md, self.book, self.state, T0, FX, {}, qs, self.tickers,
                              self.regime, [cand])
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0]["trade_kind"], "spot_buy")
        self.assertEqual(len(self.state["spot_positions"]), 1)
        pos = self.state["spot_positions"][0]
        self.assertAlmostEqual(pos["qty"], done[0]["qty"])
        self.assertAlmostEqual(pos["entry_price"], 100.0)
        self.assertAlmostEqual(pos["stop_price"], 95.0)   # hard_stop 5%
        self.assertLess(self.book.asset_balance("upbit", "KRW"), 5_000_000)
        self.assertEqual(self.book.ledger.rows[-1]["snapshot_kind"], "FILL")
        import audit
        self.assertTrue(audit.audit_rows(self.book.ledger.rows)["ok"])

    def test_manage_spot_stop_loss_sells_and_sets_cooldown(self):
        cand = {"market": "KRW-X", "coin": "X", "score": 85.0, "passed": True, "rejects": []}
        qs = QuoteBook()
        E._enter_spots(self.cfg, self.md, self.book, self.state, T0, FX, {}, qs, self.tickers, self.regime, [cand])
        pos = self.state["spot_positions"][0]
        # 가격이 손절선(95) 아래로: 티커 94, 호가 매수 93.9/매도 94
        self.tickers["KRW-X"] = {"trade_price": 94.0, "acc_trade_price_24h": 5e9}
        self.md.upbit_book["KRW-X"] = ([[94, 100000]], [[93.9, 100000]], 94.0)
        self.md.recv_ms = ts_ms(T1)
        marks = {}
        done = E._manage_spots(self.cfg, self.md, self.book, self.state, T1, FX, marks, QuoteBook(), self.tickers, self.regime)
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0]["reason"], "HARD_STOP")
        self.assertEqual(self.state["spot_positions"], [])
        self.assertIn("KRW-X", self.state["cooldowns"])
        self.assertEqual(self.state["cooldowns"]["KRW-X"], iso_kst(T1 + timedelta(hours=24)))
        self.assertLess(self.state["stats"]["realized_krw"], 0)
        import audit
        self.assertTrue(audit.audit_rows(self.book.ledger.rows)["ok"])

    def test_rotation_is_blocked_when_slots_not_full(self):
        # 슬롯 3개 중 1개만 보유 → plan_rotation 대상 아님 (매도 없음)
        cand = {"market": "KRW-X", "coin": "X", "score": 85.0, "passed": True, "rejects": []}
        E._enter_spots(self.cfg, self.md, self.book, self.state, T0, FX, {}, QuoteBook(), self.tickers, self.regime, [cand])
        self.assertEqual(len(self.state["spot_positions"]), 1)


class PerpFlowTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.state, self.book = fresh_state(self.cfg)
        # OKX USDT 확보: 업비트에서 USDT 를 이미 사서 전송 완료된 상태로 둔다
        self.book.deposit("okx", "USDT", 2000.0, T0, reason="test funding")
        self.md = FakeMD()
        E.set_order_clock(lambda: self.md.recv_ms)
        self.addCleanup(E.set_order_clock, None)
        self.md.okx_book["X-USDT-SWAP"] = ([[100.1, 1000]], [[100, 1000]])
        self.md.marks["X-USDT-SWAP"] = 100.0
        self.md.tiers["X-USDT"] = [{"tier": "1", "mmr": 0.01, "max_lever": 50.0, "max_sz": 100000.0, "min_sz": 0.0}]
        self.regime = {"regime": "NEUTRAL", "table": self.cfg["btc_regime"]["table"]["NEUTRAL"]}
        self.scan_rows = [{"market": "KRW-X", "coin": "X", "score": 75.0, "passed": True, "rejects": [],
                           "chg24": -3.0, "wpi5": -20.0, "rs_pct": -4.0, "vol_ratio": 2.0, "val24_krw": 5e9}]

    def _short_base(self):
        return {"coin": "X", "okx_inst": "X-USDT-SWAP", "okx_ct_val": 1.0, "okx_lot_sz": 1.0,
                "okx_min_sz": 1.0, "score_short": 70.0, "side": "short"}

    def test_enter_perp_short_with_exchange_tier_and_snapshot(self):
        with mock.patch.object(st.prelim, "build_short_candidates", return_value=[self._short_base()]):
            done = E._enter_perps(self.cfg, self.md, self.book, self.state, T1, FX, {}, QuoteBook(),
                                  self.regime, self.scan_rows)
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0]["trade_kind"], "swap_open")
        self.assertEqual(done[0]["position_side"], "short")
        self.assertEqual(done[0]["leverage"], 2.0)
        self.assertEqual(done[0]["max_lever"], 50.0)
        self.assertEqual(done[0]["lever_checked_ms"], ts_ms(T1))
        self.assertAlmostEqual(done[0]["mmr"], 0.01)
        self.assertIn("liquidation_price", done[0])
        pos = self.book.state["positions"]["okx:X-USDT-SWAP"]
        self.assertAlmostEqual(pos["stop_px_usdt"], 100.0 * 1.035, places=8)   # hard_stop 3.5% 위
        import audit
        self.assertTrue(audit.audit_rows(self.book.ledger.rows)["ok"])

    def test_enter_perp_without_leverage_tier_is_blocked(self):
        self.md.tiers = {}
        with mock.patch.object(st.prelim, "build_short_candidates", return_value=[self._short_base()]):
            done = E._enter_perps(self.cfg, self.md, self.book, self.state, T1, FX, {}, QuoteBook(),
                                  self.regime, self.scan_rows)
        self.assertEqual(done, [])
        self.assertEqual(self.book.state["positions"], {})
        ev = [r for r in self.book.ledger.rows if r.get("event") == "LEVERAGE_NOT_CHECKED"]
        self.assertTrue(ev)

    def test_manage_perp_funding_and_stop_exit(self):
        with mock.patch.object(st.prelim, "build_short_candidates", return_value=[self._short_base()]):
            E._enter_perps(self.cfg, self.md, self.book, self.state, T1, FX, {}, QuoteBook(), self.regime, self.scan_rows)
        self.assertIn("okx:X-USDT-SWAP", self.book.state["positions"])
        # 펀딩 정산 1회 (숏 → 수취) + 가격 상승으로 손절(진입 100 → 손절 103.5)
        self.md.funding["X-USDT-SWAP"] = [{"fundingTime": str(ts_ms(T1) + 60000), "realizedRate": "0.0001"}]
        self.md.marks["X-USDT-SWAP"] = 104.0
        self.md.okx_book["X-USDT-SWAP"] = ([[104.2, 1000]], [[104.0, 1000]])
        marks = {}
        done = E._manage_perps(self.cfg, self.md, self.book, self.state, T1 + timedelta(minutes=5), FX, marks, QuoteBook())
        kinds = [r.get("type") for r in done]
        self.assertIn("funding", kinds)
        self.assertIn("trade", kinds)
        close_rows = [r for r in done if r.get("trade_kind") == "swap_close"]
        self.assertEqual(len(close_rows), 1)
        self.assertIn(close_rows[0]["reason"], ("HARD_STOP", "TRAIL_STOP"))
        self.assertEqual(self.book.state["positions"], {})
        import audit
        self.assertTrue(audit.audit_rows(self.book.ledger.rows)["ok"])

    def test_ensure_okx_usdt_buys_and_transfers_with_lock(self):
        state, book = fresh_state(self.cfg)
        md = FakeMD()
        md.recv_ms = ts_ms(T1)
        md.upbit_book["KRW-USDT"] = ([[1350.0, 1000000]], [[1349.0, 1000000]], 1350.0)
        qs = QuoteBook()
        marks = {}
        ok = E._ensure_okx_usdt(self.cfg, md, book, state, T1, FX, qs, 100.0, marks)
        self.assertTrue(ok)
        # 업비트에서 USDT 매수 → 전송 중 잠금 (도착 전에는 OKX 잔고 0, 업비트 USDT 도 0)
        self.assertEqual(book.asset_balance("upbit", "USDT"), 0.0)
        self.assertEqual(book.asset_balance("okx", "USDT"), 0.0)
        self.assertEqual(len(book.state["transit"]), 1)
        self.assertGreater(book.state["transit"][0]["amount"], 100.0)
        # TRC-20 전송 잠금 15분 (config.transfers.lock_minutes=15.0, 주최자 수정 결정 2026-12-29 22:56 KST)
        self.assertEqual(self.cfg["transfers"]["lock_minutes"], 15.0)
        self.assertEqual(book.state["transit"][0]["eta_ms"], ts_ms(T1) + 15 * 60_000)
        self.assertEqual(book.settle_transfers(T1 + timedelta(minutes=14)), [])
        # 15분 뒤 도착
        rows = book.settle_transfers(T1 + timedelta(minutes=15))
        self.assertEqual(len(rows), 1)
        self.assertEqual(book.state["transit"], [])
        self.assertGreater(book.asset_balance("okx", "USDT"), 100.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
