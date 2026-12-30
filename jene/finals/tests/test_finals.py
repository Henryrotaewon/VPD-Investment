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
        # 같은 스냅샷을 다시 넣으면(quote_id 동일) 사용량 유지 — 갱신 전 재사용 금지
        qs.put(q("upbit", "KRW-X", "spot", [[100, 100]], [[99, 100]], t_ms=ts_ms(T0), seq=None))
        with self.assertRaises(Reject):
            b.spot_buy("upbit", "KRW-X", 1, qs, T0 + timedelta(seconds=1), FX)
        # 새 스냅샷(새 타임스탬프) = 호가 갱신 → 사용량 0에서 새로 시작 (같은 가격·잔량이어도 갱신)
        qs.put(q("upbit", "KRW-X", "spot", [[100, 100]], [[99, 100]], t_ms=ts_ms(T0) + 1000, seq=2))
        row3 = b.spot_buy("upbit", "KRW-X", 8, qs, T0 + timedelta(seconds=1), FX)
        self.assertAlmostEqual(row3["qty"], 8.0)
        # 표시 잔량이 커진 새 스냅샷 → 한도 새로 시작 (20)
        qs.put(q("upbit", "KRW-X", "spot", [[100, 200]], [[99, 100]], t_ms=ts_ms(T0) + 2000, seq=3))
        row4 = b.spot_buy("upbit", "KRW-X", 15, qs, T0 + timedelta(seconds=2), FX)
        self.assertAlmostEqual(row4["qty"], 15.0)

    def test_quote_age_uses_publish_and_receive_times(self):
        """감사 보완 1항 — 5초 나이는 거래소 발행시각·수신시각 중 이른 시각 기준. 둘 다 기록한다."""
        b = new_book(1_000_000)
        qs = QuoteBook()
        t0 = ts_ms(T0)
        qs.put(q("upbit", "KRW-X", "spot", [[100, 100]], [[99, 100]], t_ms=t0, recv_ms=t0 + 2000))
        # 발행 t0, 수신 t0+2초. 판단 t0+6초: 수신 기준 4초(≤5)지만 발행 기준 6초(>5) → 진입 금지
        with self.assertRaises(Reject) as cm:
            b.spot_buy("upbit", "KRW-X", 5, qs, T0 + timedelta(seconds=6), FX, now_ms=t0 + 6000)
        self.assertEqual(cm.exception.code, "STALE_QUOTE")
        # 거절은 사용량을 소모하지 않는다. 발행 기준 정확히 5초(t0+5000)는 허용 경계
        row = b.spot_buy("upbit", "KRW-X", 5, qs, T0 + timedelta(seconds=5), FX, now_ms=t0 + 5000)
        self.assertEqual(row["quote_ts_ms"], t0)
        self.assertEqual(row["quote_recv_ms"], t0 + 2000)
        self.assertEqual(row["age_ms"], 5000)
        self.assertEqual(row["age_ts_ms"], 5000)
        self.assertEqual(row["age_recv_ms"], 3000)
        # 거래소 시계가 앞서 발행시각 > 수신시각이면 수신 기준(더 보수적)으로 막는다
        qs2 = QuoteBook()
        qs2.put(q("upbit", "KRW-X", "spot", [[100, 100]], [[99, 100]], t_ms=t0 + 3000, recv_ms=t0))
        with self.assertRaises(Reject) as cm2:
            b.spot_buy("upbit", "KRW-X", 5, qs2, T0 + timedelta(seconds=5), FX, now_ms=t0 + 5001)
        self.assertEqual(cm2.exception.code, "STALE_QUOTE")
        row2 = b.spot_buy("upbit", "KRW-X", 5, qs2, T0 + timedelta(seconds=5), FX, now_ms=t0 + 5000)
        self.assertEqual(row2["age_ms"], 5000)

    def test_arb_pair_check_recv_skew_and_publish_skew_evidence(self):
        """원칙 2-4·2-5 확정: 동시성은 수신시각 차 2초, 신선도는 각 호가 5초, 발행시각 차는 비강제 증빙."""
        t0 = ts_ms(T0)
        mk = lambda venue, ts_s, recv_s: make_quote(venue, "KRW-X", "spot", [[100, 100]], [[99, 100]],
                                                    t0 + ts_s * 1000, t0 + recv_s * 1000)
        # (a) 발행 t=0,3초 / 수신 둘 다 t=4초 / 판단 t=5초 / 신호 t=-1초 → 두 나이 5초·2초, 수신 차 0 → 통과
        res = core.arb_pair_check(mk("upbit", 0, 4), mk("bithumb", 3, 4), t0 + 5000, signal_ms=t0 - 1000)
        self.assertTrue(res["ok"], res["reasons"])
        self.assertEqual(res["recv_skew_ms"], 0)
        self.assertEqual(res["ts_skew_ms"], 3000)
        self.assertEqual(res["ages"]["left"]["age_ms"], 5000)
        self.assertEqual(res["ages"]["right"]["age_ms"], 2000)
        self.assertFalse(res["ts_skew_gate"])   # 발행시각 차 3초는 공통 조건이 아니다
        # (b) 수신 차 3초 > 2초 → 차단
        res2 = core.arb_pair_check(mk("upbit", 0, 1), mk("bithumb", 3, 4), t0 + 5000, signal_ms=t0 - 1000)
        self.assertFalse(res2["ok"])
        self.assertIn("RECV_SKEW", " ".join(res2["reasons"]))
        # (c) 신호와 동시에 수신(recv == signal) → 신호 후 수신 아님 → 차단
        res3 = core.arb_pair_check(mk("upbit", 0, 1), mk("bithumb", 0, 1), t0 + 2000, signal_ms=t0 + 1000)
        self.assertFalse(res3["ok"])
        self.assertIn("NOT_AFTER_SIGNAL", " ".join(res3["reasons"]))
        # (d) 발행 기준 6초(>5) → 차단 (수신 기준은 1초)
        res4 = core.arb_pair_check(mk("upbit", 0, 5), mk("bithumb", 1, 5), t0 + 6000)
        self.assertFalse(res4["ok"])
        self.assertIn("STALE_QUOTE", " ".join(res4["reasons"]))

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

    def test_bithumb_fee_004pct(self):
        # 2026-12-30 15:48 KST 국내 원화마켓 할인 요율 변경: 빗썸 0.25% → 0.04% + 추가 비용 0.05% = 합계 편도 0.09%
        b = new_book(1_000_000, venue="bithumb")
        qs = QuoteBook()
        qs.put(q("bithumb", "KRW-X", "spot", [[100_000, 1000]], [[99_000, 1000]]))
        row = b.spot_buy("bithumb", "KRW-X", 9, qs, T0, FX)
        self.assertAlmostEqual(row["total_cost"], 900_000 * 1.0009)
        row2 = b.spot_sell("bithumb", "KRW-X", 9, qs, T0, FX)
        self.assertAlmostEqual(row2["proceeds"], 891_000 * 0.9991)
        self.assertAlmostEqual(b.asset_balance("bithumb", "KRW"), 1_000_000 - 900_000 * 1.0009 + 891_000 * 0.9991, places=5)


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
        b.transfer("upbit", "okx", "USDT", 1000, 1, 15, T0)
        self.assertEqual(b.state["transit"][0]["eta_ms"], ts_ms(T0) + 15 * 60_000)
        self.assertAlmostEqual(b.asset_balance("upbit", "USDT"), 999.0)
        self.assertAlmostEqual(b.valuation({}, FX)["equity_krw"], 1999 * 1350)
        self.assertEqual(b.settle_transfers(T0 + timedelta(minutes=10)), [])
        with self.assertRaises(Reject):
            b.swap_open("okx", "X-USDT-SWAP", "long", 5, 2, QuoteBook(), T0 + timedelta(minutes=10), FX,
                        spec={"ct_val": 1.0, "lot_sz": 1.0, "mmr": 0.0125, "max_lever": 50,
                              "lever_checked_ms": ts_ms(T0)})
        rows = b.settle_transfers(T0 + timedelta(minutes=15))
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

    def test_v3_lean_common_test_13_cases(self):
        """회람 v3 간소화 13사례 — 고정 입력 SHA256 검증 후 Jene 계산기로 독립 실행."""
        import run_v3_lean
        res = run_v3_lean.run_all(run_v3_lean.DEFAULT_FIXTURE, write=False)
        self.assertTrue(res["source"]["sha256_match"])
        self.assertEqual(res["source"]["sha256"], run_v3_lean.EXPECTED_SHA256)
        self.assertEqual(res["summary"]["total"], 13)
        bad = [(c["id"], c["differences"]) for c in res["cases"] if c["status"] != "pass"]
        self.assertEqual(bad, [], f"v3 13사례 불일치: {bad}")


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
        self.assertEqual(f["bithumb_krw_taker_pct"], 0.04)  # 2026-12-30 15:48 KST 변경(기존 0.25%)
        self.assertEqual(f["okx_usdt_swap_taker_pct"], 0.05)
        self.assertEqual(f["extra_cost_pct_per_side"], 0.05)
        # 2026-12-30 15:48 KST 국내 원화마켓 할인 요율: 코드 상수도 같은 값(빗썸 0.04%, 업비트 0.05%, 추가 0.05% 유지)
        self.assertEqual(core.FEE_RATES["upbit"], 0.0005)
        self.assertEqual(core.FEE_RATES["bithumb"], 0.0004)
        self.assertEqual(core.FEE_RATES["okx"], 0.0005)
        self.assertEqual(core.EXTRA_RATE, 0.0005)
        # 코인원 0%·디지털엑스 0%는 확정 요율만 기록 — 미검증·미사용이라 계산기 거래소 목록에 넣지 않는다
        for unused in ("coinone", "digitalx", "korbit"):
            self.assertNotIn(unused, core.FEE_RATES)
        self.assertIn("코인원", f["note"])
        self.assertIn("디지털엑스", f["note"])
        self.assertIn("support.bithumb.com", f["note"])
        self.assertEqual(self.cfg["quote_rules"]["level_use_fraction"], 0.10)
        self.assertEqual(self.cfg["quote_rules"]["max_entry_age_ms"], 5000)
        self.assertEqual(self.cfg["rounds"]["1"]["start_kst"], "2027-01-03T09:00:00+09:00")
        self.assertEqual(self.cfg["rounds"]["1"]["end_kst"], "2027-01-10T09:00:00+09:00")
        # 2026-12-30 08:54 KST 확정 Gate BTC_USDT 요율은 참고 메모로만 반영(Jene 거래소 목록 불변)
        self.assertIn("Gate BTC_USDT", f["note"])
        self.assertNotIn("gate", {k.split("_")[0] for k in f if k.endswith("_pct")})
        # 2026-12-29 23:27 KST 교차 감사 기준 변경: 일일 로테이션 폐지 · 하루 ±15%p 초과 급등·급락 시에만
        self.assertFalse(self.cfg["audit"]["daily_rotation"])
        self.assertEqual(self.cfg["audit"]["daily_return_surge_threshold_pp"], 15.0)
        self.assertTrue(self.cfg["audit"]["ledger_public"])
        self.assertTrue(self.cfg["audit"]["self_audit_forbidden"])
        self.assertTrue(self.cfg["audit"]["goal_10m_verification_on_reach"])
        self.assertTrue(self.cfg["audit"]["between_rounds_final_verification"])
        # 2026-12-30 00:16 KST 확정: 잠정·보류 평가금액도 순위용 MDD에 포함
        self.assertTrue(self.cfg["mdd"]["provisional_and_pending_hold_included"])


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


class FxGraceTest(unittest.TestCase):
    """회람 ③ USDT/KRW 환율 60초 수신 유예 — 고정 1분봉·FINAL/PROVISIONAL/PENDING_HOLD."""

    def _rows(self, *specs):
        out = []
        for start_kst, price in specs:
            dt = to_kst(start_kst)
            out.append({"candle_date_time_kst": dt.strftime("%Y-%m-%dT%H:%M:%S"),
                        "trade_price": price, "timestamp": ts_ms(dt)})
        return out

    def setUp(self):
        self.ref_ms = ts_ms(T0)   # 2027-01-03 09:00:00 KST
        self.rows = self._rows(("2027-01-03T08:58:00+09:00", 1340.0),
                               ("2027-01-03T08:59:00+09:00", 1347.0),
                               ("2027-01-03T09:00:00+09:00", 1355.0))

    def test_only_previous_completed_candle_is_selected(self):
        from market import build_upbit_fx, select_fx_candle
        # 09:00 기준 → 08:59~09:00 봉만 채택 (09:00~09:01 후속 봉·08:58 봉은 거부)
        best = select_fx_candle(self.rows, self.ref_ms)
        self.assertEqual(best["fx_krw"], 1347.0)
        self.assertEqual(best["start_ms"], ts_ms("2027-01-03T08:59:00+09:00"))
        self.assertEqual(best["end_ms"], self.ref_ms)
        fx = build_upbit_fx(self.rows, self.ref_ms, self.ref_ms + 3_000)
        self.assertEqual(fx["fx_krw"], 1347.0)
        self.assertEqual(fx["fx_candle_end_ms"], self.ref_ms)
        self.assertEqual(fx["fx_ref_ms"], self.ref_ms)
        self.assertEqual(fx["fx_recv_ms"], self.ref_ms + 3_000)
        self.assertEqual(fx["fx_status"], "FINAL")
        self.assertTrue(fx["fx_grace_ok"])
        self.assertEqual(fx["fx_source"], "upbit_krw_usdt_1m_close")
        # 09:00:30 기준도 같은 08:59~09:00 봉이 '직전 완료 1분봉'
        fx2 = build_upbit_fx(self.rows, self.ref_ms + 30_000, self.ref_ms + 31_000)
        self.assertEqual(fx2["fx_krw"], 1347.0)
        self.assertEqual(fx2["fx_candle_end_ms"], self.ref_ms)
        # 후속 봉(09:00~09:01)만 있으면 거부 — 09:00 기준에 쓰지 않는다
        later = self._rows(("2027-01-03T09:00:00+09:00", 1355.0))
        self.assertIsNone(select_fx_candle(later, self.ref_ms))
        self.assertIsNone(build_upbit_fx(later, self.ref_ms, self.ref_ms + 3_000))
        # 이전 봉(08:58~08:59)으로 시각 소급하지 않는다
        older = self._rows(("2027-01-03T08:58:00+09:00", 1340.0))
        self.assertIsNone(build_upbit_fx(older, self.ref_ms, self.ref_ms + 3_000))

    def test_final_within_60s_grace_and_pending_beyond(self):
        from market import build_upbit_fx
        # 기준시각 + 정확히 60초 수신 → FINAL 허용
        fx = build_upbit_fx(self.rows, self.ref_ms, self.ref_ms + 60_000)
        self.assertEqual(fx["fx_status"], "FINAL")
        self.assertTrue(fx["fx_grace_ok"])
        # 기준시각 이전 수신도 FINAL
        fx_early = build_upbit_fx(self.rows, self.ref_ms, self.ref_ms - 500)
        self.assertEqual(fx_early["fx_status"], "FINAL")
        # +60초 1ms 초과 → PENDING_HOLD (확정으로 쓰지 않는다)
        fx_late = build_upbit_fx(self.rows, self.ref_ms, self.ref_ms + 60_001)
        self.assertEqual(fx_late["fx_status"], "PENDING_HOLD")
        self.assertFalse(fx_late["fx_grace_ok"])
        self.assertEqual(fx_late["fx_krw"], 1347.0)   # 증빙값은 남지만 상태는 보류

    def test_upbit_missing_candle_returns_none_without_bithumb_fallback(self):
        md = object.__new__(finals_engine.FinalsMarket)
        md.upbit = "https://api.upbit.com"
        md.bithumb = "https://api.bithumb.com"
        calls = []
        rows_missing = self._rows(("2027-01-03T08:58:00+09:00", 1340.0),
                                  ("2027-01-03T09:00:00+09:00", 1355.0))

        def fake_get(url, params=None, timeout=15, retries=4):
            calls.append(url)
            if "candles" in url:
                return rows_missing
            raise AssertionError("업비트 응답이 있으면 빗썸 폴백을 쓰면 안 된다")

        md._get = fake_get
        self.assertIsNone(md.fx_previous_close(ref_ms=self.ref_ms))
        self.assertEqual(len(calls), 1)
        # 업비트 '장애(예외)' 증빙 시에만 빗썸 폴백 — 증빙 기록
        def broken_get(url, params=None, timeout=15, retries=4):
            calls.append(url)
            if "candles" in url:
                raise RuntimeError("HTTP 503")
            dt_ms = self.ref_ms + 2_000
            return {"data": {"closing_price": "1349.5", "date": str(dt_ms)}}
        md._get = broken_get
        calls.clear()
        fx = md.fx_previous_close(ref_ms=self.ref_ms, recv_ms=self.ref_ms + 2_000)
        self.assertEqual(fx["fx_status"], "FINAL")
        self.assertTrue(fx["fallback"])
        self.assertEqual(fx["fx_source"], "bithumb_usdt_krw_ticker_fallback")
        self.assertIn("HTTP 503", fx["fx_evidence"]["upbit_error"])
        self.assertEqual(len(calls), 2)

    def test_pending_hold_valuation_included_in_ranking_mdd_and_audit_ok(self):
        """2026-12-30 00:16 KST 확정(§6-5): 잠정(PROVISIONAL)·잠정 보류(PENDING_HOLD) 평가금액도
        순위용 MDD에 포함된다. 원장의 보류 표시는 유지하고 늦은 분봉은 소급 적용하지 않는다."""
        b = Book(ledger=Ledger(None))
        b.deposit("upbit", "KRW", 4_000_000, T0)
        b.deposit("okx", "USDT", 1000, T0)
        start = b.snapshot("START", T0, {}, {"fx_krw": 1350.0, "source": "test", "fx_status": "FINAL"})
        self.assertAlmostEqual(start["equity_krw"], 5_350_000.0)
        self.assertEqual(b.state["mdd_pct"], 0.0)
        # 직전 FINAL 환율 1,000원을 자리값으로 쓰는 잠정 스냅샷 — 평가금액 5,000,000원이 순위용 MDD에 들어간다
        prov = finals_engine.provisional_fx({"last_final_fx": {"fx_krw": 1000.0, "fx_source": "test"}}, self.ref_ms)
        snap = b.snapshot("PROVISIONAL", T0 + timedelta(minutes=1), {}, prov, note="잠정")
        self.assertEqual(snap["fx_status"], "PROVISIONAL")
        self.assertTrue(snap["official_mdd_included"])
        self.assertAlmostEqual(snap["equity_krw"], 5_000_000.0)
        dd = (5_000_000 / 5_350_000 - 1) * 100
        self.assertAlmostEqual(snap["drawdown_pct"], dd, places=4)
        self.assertAlmostEqual(snap["mdd_pct"], dd, places=4)
        self.assertAlmostEqual(b.state["peak_equity_krw"], 5_350_000.0)
        self.assertAlmostEqual(b.state["mdd_pct"], dd, places=4)
        # 유예 60초 초과 → PENDING_HOLD 정산. 늦은 분봉(1,340원)은 증빙으로만 남기고 평가에 소급하지 않는다.
        late_now = T0 + timedelta(minutes=1, seconds=61)
        settle = b.settle_fx_hold(snap["seq"], late_now,
                                   {"fx_status": "PENDING_HOLD", "fx_ref_ms": self.ref_ms,
                                    "fx_krw": 1340.0, "fx_source": "upbit_krw_usdt_1m_close",
                                    "fx_recv_ms": self.ref_ms + 61_000, "fx_grace_ok": False})
        self.assertEqual(settle["type"], "fx_settlement")
        self.assertEqual(settle["fx_status"], "PENDING_HOLD")
        self.assertTrue(settle["official_mdd_included"])
        self.assertAlmostEqual(settle["equity_krw"], 5_000_000.0)   # 잠정 스냅샷 평가금액 그대로
        self.assertAlmostEqual(settle["mdd_pct"], dd, places=4)
        self.assertAlmostEqual(settle["fx_krw"], 1000.0)            # 평가에 쓴 자리값 그대로
        self.assertEqual(settle["fx_evidence"]["late_fx_krw"], 1340.0)   # 늦은 분봉은 증빙으로만
        self.assertFalse(settle["fx_evidence"]["late_candle_applied"])
        self.assertAlmostEqual(b.state["mdd_pct"], dd, places=4)
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["pending_hold"], [snap["seq"]])
        self.assertEqual(aud["provisional_unsettled"], [])
        self.assertEqual(aud["official_snapshots"], 2)        # START + 잠정 스냅샷 모두 순위용 MDD 편입
        self.assertAlmostEqual(aud["official_mdd_pct"], dd, places=3)
        self.assertEqual(aud["pending_hold_count"], 1)
        self.assertEqual(aud["held_snapshot_count"], 1)
        hs = aud["held_snapshots"][0]
        self.assertEqual(hs["seq"], snap["seq"])
        self.assertEqual(hs["fx_status"], "PROVISIONAL")
        self.assertTrue(hs["official_mdd_included"])
        self.assertEqual(hs["settlement"]["fx_status"], "PENDING_HOLD")
        self.assertTrue(hs["settlement"]["official_mdd_included"])
        self.assertTrue(Ledger.verify_rows(b.ledger.rows)["ok"])

    def test_scheduled_snapshot_uses_scheduled_boundary_fx_candle(self):
        """감사 보완 2항 — 매시 정각 스냅샷은 정각을 기준시각으로 직전 완료 1분봉을 고정한다."""
        from market import build_upbit_fx
        cfg = finals_engine.load_config()
        start = to_kst("2027-01-03T09:00:00+09:00")
        state = finals_engine.new_state(cfg, 1, start)
        book = new_book(5_000_000)
        book.snapshot("START", start, {}, {"fx_krw": 1347.0, "source": "test", "fx_status": "FINAL"})
        now = to_kst("2027-01-03T10:00:20+09:00")          # 정각 +20초 (유예 60초 안)
        b_ms = ts_ms("2027-01-03T10:00:00+09:00")
        boundary_rows = self._rows(("2027-01-03T09:59:00+09:00", 1344.0))
        fx_now = build_upbit_fx(boundary_rows, ts_ms(now), ts_ms(now))   # 실행 시각 기준도 같은 09:59~10:00 봉
        calls = []

        class _MD:
            def fx_previous_close(self, ref_ms=None):
                calls.append(ref_ms)
                return build_upbit_fx(boundary_rows, ref_ms, ts_ms(now))

        rows = finals_engine.scheduled_snapshots(cfg, book, state, now, {}, fx_now, md=_MD())
        self.assertEqual(len(rows), 1)
        snap = rows[0]
        self.assertEqual(calls, [b_ms])                    # 경계 시각을 기준시각으로 재조회
        self.assertEqual(snap["snapshot_kind"], "HOURLY")
        self.assertEqual(snap["scheduled_kst"], "2027-01-03T10:00:00+09:00")
        self.assertEqual(snap["fx_ref_basis"], "scheduled")
        self.assertEqual(snap["scheduled_lag_ms"], 20_000)
        self.assertEqual(snap["fx_ref_ms"], b_ms)           # 기준시각 = 10:00:00.000 정각
        self.assertEqual(snap["fx_candle_end_ms"], b_ms)    # 09:59~10:00 봉
        self.assertEqual(snap["fx_status"], "FINAL")
        self.assertTrue(snap["official_mdd_included"])
        self.assertAlmostEqual(snap["fx_krw"], 1344.0)

    def test_scheduled_snapshot_delayed_beyond_grace_uses_actual_run_and_discloses(self):
        """정각 +60초를 넘긴 실행: 경계 봉은 유예 밖 → 실제 실행 시각 기준( FINAL ) + 지연 사실 명시."""
        from market import build_upbit_fx
        cfg = finals_engine.load_config()
        start = to_kst("2027-01-03T09:00:00+09:00")
        state = finals_engine.new_state(cfg, 1, start)
        book = new_book(5_000_000)
        book.snapshot("START", start, {}, {"fx_krw": 1347.0, "source": "test", "fx_status": "FINAL"})
        now = to_kst("2027-01-03T10:03:00+09:00")          # 정각 +3분
        cur_rows = self._rows(("2027-01-03T10:02:00+09:00", 1350.0))
        fx_now = build_upbit_fx(cur_rows, ts_ms(now), ts_ms(now))

        class _MD:
            def fx_previous_close(self, ref_ms=None):
                raise AssertionError("60초 넘게 지연된 경계 봉은 확정에 쓰지 않는다")

        rows = finals_engine.scheduled_snapshots(cfg, book, state, now, {}, fx_now, md=_MD())
        self.assertEqual(len(rows), 1)
        snap = rows[0]
        self.assertEqual(snap["fx_ref_basis"], "actual_run_delayed")
        self.assertEqual(snap["scheduled_lag_ms"], 180_000)
        self.assertEqual(snap["fx_ref_ms"], ts_ms(now))
        self.assertAlmostEqual(snap["fx_krw"], 1350.0)
        self.assertEqual(snap["fx_status"], "FINAL")
        self.assertTrue(snap["official_mdd_included"])   # 필수 스냅샷이 조용히 빠지지 않는다

    def test_end_snapshot_uses_scheduled_boundary_within_grace(self):
        from market import build_upbit_fx
        cfg = finals_engine.load_config()
        start = to_kst("2027-01-03T09:00:00+09:00")
        state = finals_engine.new_state(cfg, 1, start)
        book = new_book(5_000_000)
        end = to_kst(state["meta"]["end_kst"])
        now = end + timedelta(seconds=25)
        boundary_rows = self._rows(("2027-01-10T08:59:00+09:00", 1341.0))
        fx_now = build_upbit_fx(boundary_rows, ts_ms(now), ts_ms(now))
        calls = []

        class _MD:
            def fx_previous_close(self, ref_ms=None):
                calls.append(ref_ms)
                return build_upbit_fx(boundary_rows, ref_ms, ts_ms(now))

        row = finals_engine.finalize_end(book, state, now, {}, fx_now, md=_MD())
        self.assertEqual(row["snapshot_kind"], "END")
        self.assertEqual(calls, [ts_ms(end)])
        self.assertEqual(row["fx_ref_basis"], "scheduled")
        self.assertEqual(row["fx_ref_ms"], ts_ms(end))
        self.assertEqual(row["fx_candle_end_ms"], ts_ms(end))
        self.assertEqual(row["fx_status"], "FINAL")

    def test_provisional_snapshots_disclosed_in_state_and_briefing(self):
        """감사 보완 4항 — 잠정·보류 스냅샷은 상태·브리핑·감사 결과에 명시 공개된다."""
        cfg = finals_engine.load_config()
        now1 = to_kst("2027-01-03T09:00:30+09:00")
        with tempfile.TemporaryDirectory() as d:
            paths = finals_engine.round_paths(cfg, 1, d)
            state, book, ledger = finals_engine.open_round(cfg, 1, paths, now1, None)  # START PROVISIONAL
            start_seq = ledger.rows[1]["seq"]
            state["provisional_snapshots"] = finals_engine._provisional_summary(ledger, book)
            self.assertEqual(state["provisional_snapshots"][0]["seq"], start_seq)
            self.assertEqual(state["provisional_snapshots"][0]["fx_status"], "PROVISIONAL")
            self.assertIsNone(state["provisional_snapshots"][0]["settlement_status"])
            late_now = now1 + timedelta(seconds=61)
            finals_engine.settle_fx_holds(None, book, state, late_now)   # 유예 초과 → PENDING_HOLD
            fx = {"fx_krw": 1340.0, "fx_source": "test", "fx_status": "PENDING_HOLD", "fx_ref_ms": ts_ms(late_now)}
            regime = {"regime": "UNKNOWN", "chg24_pct": 0.0, "chg3_pct": 0.0, "ma20_gap_pct": 0.0}
            finals_engine._write_outputs(cfg, paths, state, book, ledger, late_now, regime, {}, fx,
                                         dry=False, note="test")
            prov = state["provisional_snapshots"]
            self.assertEqual(len(prov), 1)
            self.assertEqual(prov[0]["fx_status"], "PROVISIONAL")
            self.assertEqual(prov[0]["settlement_status"], "PENDING_HOLD")
            self.assertTrue(prov[0]["official_mdd_included"])
            self.assertTrue(prov[0]["official_mdd_included_after_settlement"])
            brief = paths["briefing"].read_text(encoding="utf-8")
            self.assertIn("잠정", brief)
            self.assertIn(f"seq {start_seq}", brief)
            self.assertIn("PENDING_HOLD", brief)
            self.assertIn("순위용 MDD 포함", brief)      # 보류 평가금액도 순위용 MDD에 포함됨을 브리핑에 명시
            aud = finals_audit.audit_rows(ledger.rows)
            self.assertTrue(aud["ok"], aud["errors"])
            self.assertEqual(aud["pending_hold"], [start_seq])
            self.assertEqual(aud["pending_hold_count"], 1)
            self.assertEqual(aud["held_snapshot_count"], 1)
            self.assertTrue(aud["held_snapshots"][0]["official_mdd_included"])
            self.assertEqual(aud["held_snapshots"][0]["settlement"]["fx_status"], "PENDING_HOLD")
            self.assertTrue(aud["held_snapshots"][0]["settlement"]["official_mdd_included"])

    def test_provisional_then_final_settlement_updates_mdd_chain(self):
        from market import build_upbit_fx
        b = Book(ledger=Ledger(None))
        b.deposit("upbit", "KRW", 4_000_000, T0)
        b.deposit("okx", "USDT", 1000, T0)
        prov = finals_engine.provisional_fx(None, self.ref_ms)
        snap = b.snapshot("HOURLY", T0, {}, prov)
        self.assertEqual(snap["fx_status"], "PROVISIONAL")
        self.assertTrue(snap["official_mdd_included"])
        self.assertAlmostEqual(snap["equity_krw"], 4_000_000.0)   # 자리값 환율 0 → KRW만
        self.assertAlmostEqual(b.state["peak_equity_krw"], 4_000_000.0)   # 잠정 평가금액도 순위용 MDD 사슬에 포함
        final = build_upbit_fx(self.rows, self.ref_ms, self.ref_ms + 45_000)
        settle = b.settle_fx_hold(snap["seq"], T0 + timedelta(seconds=45), final)
        self.assertEqual(settle["fx_status"], "FINAL")
        self.assertTrue(settle["official_mdd_included"])
        self.assertTrue(settle["fx_grace_ok"])
        self.assertEqual(settle["fx_candle_end_ms"], self.ref_ms)
        self.assertAlmostEqual(settle["equity_krw"], 4_000_000 + 1000 * 1347.0)
        self.assertAlmostEqual(b.state["peak_equity_krw"], 4_000_000 + 1000 * 1347.0)
        self.assertEqual(settle["drawdown_pct"], 0.0)
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["fx_settled"], [snap["seq"]])
        self.assertEqual(aud["provisional_unsettled"], [])
        self.assertEqual(aud["official_snapshots"], 1)
        self.assertEqual(aud["held_snapshot_count"], 1)
        self.assertEqual(aud["held_snapshots"][0]["settlement"]["fx_status"], "FINAL")
        self.assertAlmostEqual(aud["held_snapshots"][0]["settled_equity_krw"], 4_000_000 + 1000 * 1347.0)
        # 잠정 스냅샷 줄은 그대로 남아 있다(append-only)
        self.assertEqual(b.ledger.rows[2]["fx_status"], "PROVISIONAL")
        self.assertEqual(b.ledger.rows[3]["type"], "fx_settlement")

    def test_provisional_final_settlement_replaces_point_and_does_not_keep_placeholder_peak(self):
        """60초 안 FINAL 정산은 같은 평가 포인트의 금액을 확정 환율 값으로 바꾼다(잠정 고점이 남지 않는다)."""
        from market import build_upbit_fx
        b = Book(ledger=Ledger(None))
        b.deposit("upbit", "KRW", 4_000_000, T0)
        b.deposit("okx", "USDT", 1000, T0)
        b.snapshot("START", T0, {}, {"fx_krw": 1350.0, "source": "test", "fx_status": "FINAL"})   # 5,350,000
        prov = finals_engine.provisional_fx({"last_final_fx": {"fx_krw": 1500.0, "fx_source": "test"}}, self.ref_ms)
        snap = b.snapshot("HOURLY", T0 + timedelta(hours=1), {}, prov)     # 자리값 1500 → 5,500,000 (잠정)
        self.assertAlmostEqual(snap["equity_krw"], 5_500_000.0)
        self.assertAlmostEqual(b.state["peak_equity_krw"], 5_500_000.0)
        self.assertEqual(b.state["mdd_pct"], 0.0)
        rows_low = self._rows(("2027-01-03T08:59:00+09:00", 1300.0))
        final = build_upbit_fx(rows_low, self.ref_ms, self.ref_ms + 45_000)
        settle = b.settle_fx_hold(snap["seq"], T0 + timedelta(seconds=45), final)
        self.assertEqual(settle["fx_status"], "FINAL")
        self.assertAlmostEqual(settle["equity_krw"], 4_000_000 + 1000 * 1300.0)   # 5,300,000
        self.assertAlmostEqual(settle["peak_equity_krw"], 5_350_000.0)            # 잠정 고점 5,500,000 은 남지 않는다
        dd = (5_300_000 / 5_350_000 - 1) * 100
        self.assertAlmostEqual(settle["drawdown_pct"], dd, places=4)
        self.assertAlmostEqual(settle["mdd_pct"], dd, places=4)
        self.assertAlmostEqual(b.state["peak_equity_krw"], 5_350_000.0)
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["fx_settled"], [snap["seq"]])
        self.assertEqual(aud["held_snapshots"][0]["fx_status"], "PROVISIONAL")   # 원장의 보류 표시는 그대로
        self.assertEqual(aud["held_snapshots"][0]["settlement"]["fx_status"], "FINAL")
        self.assertAlmostEqual(aud["official_mdd_pct"], dd, places=3)

    def test_fx_grace_never_extends_quote_5s_freshness(self):
        from market import build_upbit_fx
        self.assertEqual(core.ENTRY_MAX_AGE_MS, 5000)
        self.assertEqual(core.FX_GRACE_MS, 60_000)
        b = new_book(1_000_000)
        qs = QuoteBook()
        t0 = ts_ms(T0)
        qs.put(q("upbit", "KRW-X", "spot", [[100, 100]], [[99, 100]], t_ms=t0, recv_ms=t0))
        # FX는 기준시각 +30초에 수신된 FINAL (60초 유예 안)이지만
        fx = build_upbit_fx(self.rows, ref_ms=t0, recv_ms=t0 + 30_000)
        self.assertEqual(fx["fx_status"], "FINAL")
        # 호가 수신 후 5초 1ms 지난 호가로는 신규 진입 금지 (60초 유예는 호가에 적용되지 않는다)
        with self.assertRaises(Reject) as cm:
            b.spot_buy("upbit", "KRW-X", 5, qs, T0 + timedelta(seconds=5), fx, now_ms=t0 + 5001)
        self.assertEqual(cm.exception.code, "STALE_QUOTE")
        # 정확히 5초(포함)는 허용
        row = b.spot_buy("upbit", "KRW-X", 5, qs, T0 + timedelta(seconds=5), fx, now_ms=t0 + 5000)
        self.assertAlmostEqual(row["qty"], 5.0)
        # 같은 5초 규칙이 선물 진입에도 그대로 적용된다
        b2 = new_book(1000, venue="okx", asset="USDT")
        qs2 = QuoteBook()
        qs2.put(q("okx", "X-USDT-SWAP", "swap", [[100, 1000]], [[99, 1000]], t_ms=t0, recv_ms=t0))
        spec = {"ct_val": 1.0, "lot_sz": 1.0, "min_sz": 0.0, "mmr": 0.0125, "max_lever": 50.0,
                "lever_checked_ms": t0, "tier": "1", "margin_mode": "isolated"}
        with self.assertRaises(Reject) as cm2:
            b2.swap_open("okx", "X-USDT-SWAP", "short", 1, 2.0, qs2, T0 + timedelta(seconds=5), fx,
                         spec=spec, now_ms=t0 + 5001)
        self.assertEqual(cm2.exception.code, "STALE_QUOTE")

    def test_get_fx_has_no_last_known_rate_fallback(self):
        class _NoneMD:
            def fx_previous_close(self, ref_ms=None):
                return None
        state = {"last_fx": {"fx_krw": 1350.0, "source": "upbit_krw_usdt_1m_close"}}
        self.assertIsNone(finals_engine.get_fx(_NoneMD(), state, T0))
        self.assertNotIn("last_known_fallback", str(state))
        self.assertNotIn("last_final_fx", state)
        # 수신이 60초를 넘은 PENDING_HOLD 는 FINAL 이 아니다
        from market import build_upbit_fx
        rows = self.rows
        class _LateMD:
            def fx_previous_close(self, ref_ms=None):
                r = ts_ms(T0) if ref_ms is None else int(ref_ms)
                return build_upbit_fx(rows, r, r + 60_001)
        fx = finals_engine.get_fx(_LateMD(), state, T0)
        self.assertEqual(fx["fx_status"], "PENDING_HOLD")
        self.assertNotIn("last_final_fx", state)

    def test_engine_open_round_provisional_and_hold_settlement(self):
        from market import build_upbit_fx
        cfg = finals_engine.load_config()
        now1 = to_kst("2027-01-03T09:00:30+09:00")
        rows_one = self._rows(("2027-01-03T08:59:00+09:00", 1347.0))
        # (1) 유예 60초 안에 정산 → FINAL, 공식 MDD 사슬에 START 포함
        with tempfile.TemporaryDirectory() as d:
            paths = finals_engine.round_paths(cfg, 1, d)
            state, book, ledger = finals_engine.open_round(cfg, 1, paths, now1, None)
            self.assertEqual([r["type"] for r in ledger.rows], ["deposit", "snapshot"])
            self.assertEqual(ledger.rows[1]["fx_status"], "PROVISIONAL")
            self.assertTrue(ledger.rows[1]["official_mdd_included"])
            self.assertAlmostEqual(book.state["peak_equity_krw"], 5_000_000.0)   # 잠정 평가금액도 순위용 MDD 사슬에 포함
            self.assertEqual(state["fx_holds"][0]["target_seq"], ledger.rows[1]["seq"])

            class _OKMD:
                def fx_previous_close(self, ref_ms=None):
                    return build_upbit_fx(rows_one, ref_ms, ts_ms(now1) + 40_000)

            settled = finals_engine.settle_fx_holds(_OKMD(), book, state, now1 + timedelta(seconds=40))
            self.assertEqual(len(settled), 1)
            self.assertEqual(settled[0]["fx_status"], "FINAL")
            self.assertEqual(state["fx_holds"], [])
            self.assertAlmostEqual(book.state["peak_equity_krw"], 5_000_000.0)
            aud = finals_audit.audit_rows(ledger.rows)
            self.assertTrue(aud["ok"], aud["errors"])
            self.assertEqual(aud["fx_settled"], [ledger.rows[1]["seq"]])
        # (2) 유예 60초 초과 → PENDING_HOLD, 임의·직전 환율 확정 없음
        with tempfile.TemporaryDirectory() as d:
            paths = finals_engine.round_paths(cfg, 1, d)
            state, book, ledger = finals_engine.open_round(cfg, 1, paths, now1, None)
            late_now = now1 + timedelta(seconds=61)

            class _LateMD:
                def fx_previous_close(self, ref_ms=None):
                    return build_upbit_fx(rows_one, ref_ms, ts_ms(late_now))

            settled = finals_engine.settle_fx_holds(_LateMD(), book, state, late_now)
            self.assertEqual(len(settled), 1)
            self.assertEqual(settled[0]["fx_status"], "PENDING_HOLD")
            self.assertTrue(settled[0]["official_mdd_included"])
            self.assertAlmostEqual(settled[0]["equity_krw"], 5_000_000.0)   # 잠정 스냅샷 평가금액 그대로
            self.assertEqual(settled[0]["fx_evidence"]["late_fx_krw"], 1347.0)   # 늦은 분봉은 증빙으로만
            self.assertEqual(state["fx_holds"], [])
            self.assertAlmostEqual(book.state["peak_equity_krw"], 5_000_000.0)   # 보류 평가금액도 순위용 MDD 포함
            aud = finals_audit.audit_rows(ledger.rows)
            self.assertTrue(aud["ok"], aud["errors"])
            self.assertEqual(aud["pending_hold"], [ledger.rows[1]["seq"]])
            self.assertEqual(aud["pending_hold_count"], 1)
            self.assertEqual(aud["held_snapshot_count"], 1)
            self.assertEqual(aud["official_snapshots"], 1)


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
