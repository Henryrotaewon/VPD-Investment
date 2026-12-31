#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
전략 v1.1 (2026-12-31) 고도화 3가지 시험 — 실제 engine/core 코드로 검증.

① 계좌 이익 락 트레일 전환
   +15% STOP_NEW 유지 → +22% 도달 시 즉시 전량 청산하지 않고 PROFIT_TRAIL 활성화
   → +30% 고점 갱신 → +27% 유지 → +25.9%(고점 −4.1%p < −4.0%p)에서 전량 청산(LIQUIDATED)
   / +22% 직후 급락 시 max(하한 18.0%, 고점 −4.0%p) = 18.0% 하한선에서 전량 청산.
   ROUND_LOCK 이벤트 mode · peak_return_pct · trigger_pct, 원장 감사(audit) 통과.
② 1/8(금) 미국 고용보고서 신규 진입 쿨다운 (entry_cooldown_windows)
   2027-01-08 22:00~23:00 KST: 22:15 신규 진입 차단(ENTRY_COOLDOWN) · 보유 포지션 손절은 정상 실행,
   21:59 및 23:01 은 정상 진입 허용.
③ 개막 첫 24시간 워밍업 슬롯 (가짜 BULL 방어)
   round_start + 1h BULL: 최대 2슬롯 × 20%(최대 노출 40%) 제한,
   round_start + 24h + 1m BULL: 4슬롯 × 24%(최대 94%) 복귀, CRASH 는 워밍업 중에도 0슬롯.
"""
from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
FINALS = HERE.parent
sys.path.insert(0, str(FINALS))
sys.path.insert(0, str(HERE))

import core  # noqa: E402
from core import Book, Ledger, QuoteBook, make_quote, iso_kst, to_kst, ts_ms  # noqa: E402
import audit as finals_audit  # noqa: E402
import engine as E  # noqa: E402
from test_claude_audit_5fixes_20261230 import (  # noqa: E402
    AuditFakeMD, CAND_X, CAND_Y, _args, _fx_rows_for, _ledger, _run_cycle_locked_clock,
)

KST = timezone(timedelta(hours=9))
T0 = to_kst("2027-01-03T09:00:00+09:00")
FX = {"fx_krw": 1350.0, "source": "test", "candle_kst": "2027-01-03T08:59:00+09:00", "fallback": False}


def _cand(market: str, coin: str) -> dict:
    return dict(CAND_X, market=market, coin=coin)


CAND_Z = _cand("KRW-Z", "Z")
CAND_W = _cand("KRW-W", "W")


# ==========================================================================
# ① 계좌 이익 락 트레일 전환
# ==========================================================================
class ProfitTrailLockTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        E.set_order_clock(lambda: ts_ms(T0))

    def tearDown(self):
        E.set_order_clock(None)

    def _book_state(self):
        """현물 X 1000개 보유 · 원금 5,000,000원 북. marks 로 평가금액을 정밀 조절한다."""
        book = Book(ledger=Ledger(None))
        book.deposit("upbit", "KRW", 5_000_000.0, T0, reason="test")
        qs = QuoteBook()
        qs.put(make_quote("upbit", "KRW-X", "spot", [[100.0, 1_000_000]], [[100.0, 1_000_000]],
                          ts_ms(T0), ts_ms(T0), seq=1))
        row = book.spot_buy("upbit", "KRW-X", 1000.0, qs, T0, FX, now_ms=ts_ms(T0))
        state = E.new_state(self.cfg, 1, T0)
        state["spot_positions"].append({
            "market": "KRW-X", "coin": "X", "qty": float(row["qty"]),
            "entry_price": float(row["price"]), "cost_krw": float(row["total_cost"]),
            "opened_at_kst": iso_kst(T0), "peak_price": float(row["price"]),
            "stop_price": round(float(row["price"]) * 0.95, 8),
            "tp1_done": False, "tp2_done": False, "score": 85.0, "last_price": float(row["price"]),
        })
        return book, state

    class _MD:
        """_round_lock_check 가 부르는 업비트 호가만 흉내내는 가짜 시세."""

        def __init__(self):
            self.quotes: dict = {}

        def set_px(self, px: float):
            self.quotes = {"KRW-X": ([[px, 1_000_000]], [[px, 1_000_000]], px)}
            return self

        def upbit_quotes(self, markets):
            out = {}
            for m in markets:
                if m in self.quotes:
                    asks, bids, px = self.quotes[m]
                    out[m] = make_quote("upbit", m, "spot", asks, bids, ts_ms(T0), ts_ms(T0), seq=ts_ms(T0))
            return out

    def _ret_marks(self, book, ret_pct: float) -> dict:
        """현재 잔고·수량으로 누적수익률 ret_pct% 가 되는 표시가를 역산한다(현물 평가 = 수량 × 표시가)."""
        cash = book.asset_balance("upbit", "KRW")
        qty = book.state["venues"]["upbit"]["coins"]["X"]
        target = 5_000_000.0 * (1.0 + ret_pct / 100.0)
        px = (target - cash) / qty
        return {"upbit:X": px}

    def _step(self, cfg, md, book, state, ret_pct):
        marks = self._ret_marks(book, ret_pct)
        px = marks["upbit:X"]
        md.set_px(px)
        E._round_lock_check(cfg, md, book, state, T0, FX, marks, QuoteBook(),
                            eval_fx=FX, clock=lambda: ts_ms(T0))
        return marks

    def test_1a_stop_new_at_15_then_profit_trail_peak_and_liquidation(self):
        cfg = self.cfg
        md = self._MD()
        book, state = self._book_state()
        meta = state["meta"]

        # +15% → STOP_NEW (신규 진입 중지, 청산 아님)
        self._step(cfg, md, book, state, 15.0)
        self.assertEqual(meta["round_lock"], "STOP_NEW")
        self.assertEqual(len(state["spot_positions"]), 1)
        self.assertEqual(len([r for r in book.ledger.rows if r.get("trade_kind") == "spot_sell"]), 0)

        # +22% → 즉시 전량 청산하지 않고 PROFIT_TRAIL 활성화 (peak 22, trigger 18)
        self._step(cfg, md, book, state, 22.0)
        self.assertEqual(meta["round_lock"], "PROFIT_TRAIL")
        self.assertEqual(len(state["spot_positions"]), 1, "+22% 에서 바로 청산하면 안 된다")
        self.assertEqual(len([r for r in book.ledger.rows if r.get("trade_kind") == "spot_sell"]), 0)
        self.assertAlmostEqual(meta["lock_peak_return_pct"], 22.0, places=2)
        rl = [r for r in book.ledger.rows if r.get("event") == "ROUND_LOCK"]
        self.assertEqual(rl[-1]["mode"], "PROFIT_TRAIL")
        self.assertAlmostEqual(rl[-1]["peak_return_pct"], 22.0, places=2)
        self.assertAlmostEqual(rl[-1]["trigger_pct"], 18.0, places=2)

        # +30% → 고점 갱신 (peak 30, trigger 26), 가격은 유지
        self._step(cfg, md, book, state, 30.0)
        self.assertEqual(meta["round_lock"], "PROFIT_TRAIL")
        self.assertAlmostEqual(meta["lock_peak_return_pct"], 30.0, places=2)
        self.assertAlmostEqual([r for r in book.ledger.rows if r.get("event") == "ROUND_LOCK"][-1]["trigger_pct"],
                               26.0, places=2)

        # +27% → 트리거(26.0) 위 — 유지
        self._step(cfg, md, book, state, 27.0)
        self.assertEqual(meta["round_lock"], "PROFIT_TRAIL")
        self.assertEqual(len(state["spot_positions"]), 1)

        # +25.9% (고점 −4.1%p ≤ 트리거 26.0%) → 전량 청산·LIQUIDATED
        marks = self._step(cfg, md, book, state, 25.9)
        self.assertEqual(meta["round_lock"], "LIQUIDATED")
        self.assertEqual(state["spot_positions"], [])
        sells = [r for r in book.ledger.rows if r.get("trade_kind") == "spot_sell"]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["reason"], "PROFIT_LOCK")
        realized = [r for r in book.ledger.rows if r.get("type") == "realized" and r.get("reason") == "PROFIT_LOCK"]
        self.assertEqual(len(realized), 1)
        self.assertTrue(realized[0]["closed"])
        self.assertAlmostEqual(book.asset_balance("upbit", "X"), 0.0, places=12)
        last = [r for r in book.ledger.rows if r.get("event") == "ROUND_LOCK"][-1]
        self.assertEqual(last["mode"], "LIQUIDATED")
        self.assertAlmostEqual(last["peak_return_pct"], 30.0, places=2)
        self.assertAlmostEqual(last["trigger_pct"], 26.0, places=2)
        # 청산 뒤에는 다시 돌아도 아무 것도 하지 않는다
        n_rows = len(book.ledger.rows)
        E._round_lock_check(cfg, md, book, state, T0, FX, marks, QuoteBook(),
                            eval_fx=FX, clock=lambda: ts_ms(T0))
        self.assertEqual(len(book.ledger.rows), n_rows)
        self.assertEqual(meta["round_lock"], "LIQUIDATED")
        aud = finals_audit.audit_rows(book.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])

    def test_1b_after_22_drop_liquidates_at_18_floor(self):
        cfg = self.cfg
        md = self._MD()
        book, state = self._book_state()
        meta = state["meta"]
        self._step(cfg, md, book, state, 22.0)
        self.assertEqual(meta["round_lock"], "PROFIT_TRAIL")
        # 고점 22 → 트리거 max(18.0, 22−4=18.0) = 18.0%
        self._step(cfg, md, book, state, 20.0)
        self.assertEqual(meta["round_lock"], "PROFIT_TRAIL", "20% > 18% 하한선 — 유지")
        self.assertEqual(len(state["spot_positions"]), 1)
        # 18.0% 하한선 아래(17.9%) → 전량 청산
        self._step(cfg, md, book, state, 17.9)
        self.assertEqual(meta["round_lock"], "LIQUIDATED")
        self.assertEqual(state["spot_positions"], [])
        last = [r for r in book.ledger.rows if r.get("event") == "ROUND_LOCK"][-1]
        self.assertEqual(last["mode"], "LIQUIDATED")
        self.assertAlmostEqual(last["trigger_pct"], 18.0, places=2, msg="하한 18.0% 가 트리거로 쓰여야 한다")
        self.assertAlmostEqual(last["peak_return_pct"], 22.0, places=2)

    def test_1c_without_trail_params_legacy_immediate_liquidation(self):
        """config 에 트레일 파라미터가 없으면 구버전(+22% 즉시 전량 청산) 그대로 동작한다."""
        cfg = copy.deepcopy(self.cfg)
        cfg["profit_lock"].pop("round_lock_trail_drawdown_pct")
        cfg["profit_lock"].pop("round_lock_floor_pct")
        md = self._MD()
        book, state = self._book_state()
        self._step(cfg, md, book, state, 22.5)
        self.assertEqual(state["meta"]["round_lock"], "LIQUIDATED")
        self.assertEqual(state["spot_positions"], [])
        last = [r for r in book.ledger.rows if r.get("event") == "ROUND_LOCK"][-1]
        self.assertEqual(last["mode"], "LIQUIDATED")

    def test_1d_round_lock_state_recovered_from_ledger_event(self):
        """원장 ROUND_LOCK 이벤트의 mode·peak_return_pct 로 state 가 복구된다(강제 종료 뒤)."""
        cfg = self.cfg
        md = self._MD()
        book, state = self._book_state()
        self._step(cfg, md, book, state, 22.0)
        self._step(cfg, md, book, state, 25.0)
        self.assertEqual(state["meta"]["round_lock"], "PROFIT_TRAIL")
        # state 저장 전에 강제 종료된 상황: round_lock·lock_peak_return_pct 만 사라진 state
        broken = copy.deepcopy(state)
        broken["meta"]["round_lock"] = None
        broken["meta"]["lock_peak_return_pct"] = None
        E.reconcile_state_with_ledger(broken, book, book.ledger, cfg, T0)
        self.assertEqual(broken["meta"]["round_lock"], "PROFIT_TRAIL")
        self.assertAlmostEqual(broken["meta"]["lock_peak_return_pct"], 25.0, places=2)


# ==========================================================================
# ② 1/8(금) 미국 고용보고서 신규 진입 쿨다운
# ==========================================================================
class EntryCooldownTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    @staticmethod
    def _set_t(md, t: datetime):
        """t 시각용 환율 1분봉 — t 직전 분 + (정각 경계 스냅샷용) t 시 정각 직전 분."""
        rows = list(_fx_rows_for(t))
        if t.minute > 0:
            rows = list(_fx_rows_for(t.replace(minute=0, second=0, microsecond=0))) + rows
        md.rows = rows
        md.recv_ms = ts_ms(t)

    def _md(self, t, quotes):
        md = AuditFakeMD()
        md.quotes = quotes
        self._set_t(md, t)
        return md

    def test_2a_entry_blocked_2215_allowed_2159_and_2301(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = E.load_config()
            paths = E.round_paths(cfg, 1, d)
            qx = ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0)
            qy = ([[200.0, 1_000_000]], [[199.8, 1_000_000]], 200.0)

            # 1/3 09:00 라운드 시작
            md = self._md(T0, {"KRW-X": qx, "KRW-Y": qy})
            self.assertEqual(_run_cycle_locked_clock(cfg, T0, d, md, candidates=[]), 0)

            # 21:59 — 아직 창 밖: 정상 진입 허용
            t_pre = to_kst("2027-01-08T21:59:00+09:00")
            self._set_t(md, t_pre)
            self.assertEqual(_run_cycle_locked_clock(cfg, t_pre, d, md, candidates=[CAND_X]), 0)
            rows = _ledger(paths)
            self.assertEqual([r["symbol"] for r in rows if r.get("trade_kind") == "spot_buy"], ["KRW-X"])

            # 22:15 — 창 안: 신규 진입 차단 + ENTRY_COOLDOWN 이벤트
            t_in = to_kst("2027-01-08T22:15:00+09:00")
            self._set_t(md, t_in)
            self.assertEqual(_run_cycle_locked_clock(cfg, t_in, d, md, candidates=[CAND_Y]), 0)
            rows = _ledger(paths)
            buys = [r["symbol"] for r in rows if r.get("trade_kind") == "spot_buy"]
            self.assertEqual(buys, ["KRW-X"], "22:15 신규 진입이 차단돼야 한다")
            cd_ev = [r for r in rows if r.get("type") == "event" and r.get("event") == "ENTRY_COOLDOWN"]
            self.assertEqual(len(cd_ev), 1)
            self.assertEqual(cd_ev[0]["reason"], "US_NFP_2026_12")
            self.assertEqual(cd_ev[0]["window_start_kst"], "2027-01-08T22:00:00+09:00")
            self.assertEqual(cd_ev[0]["window_end_kst"], "2027-01-08T23:00:00+09:00")
            st = E.load_state(paths["state"])
            self.assertEqual([p["market"] for p in st["spot_positions"]], ["KRW-X"])
            self.assertTrue(finals_audit.audit_rows(rows)["ok"])

            # 22:30 — 같은 창, 두 번째 회차: 여전히 차단, ENTRY_COOLDOWN 이벤트는 창당 1회만
            t_in2 = to_kst("2027-01-08T22:30:00+09:00")
            self._set_t(md, t_in2)
            self.assertEqual(_run_cycle_locked_clock(cfg, t_in2, d, md, candidates=[CAND_Y]), 0)
            rows = _ledger(paths)
            self.assertEqual([r["symbol"] for r in rows if r.get("trade_kind") == "spot_buy"], ["KRW-X"])
            self.assertEqual(len([r for r in rows if r.get("event") == "ENTRY_COOLDOWN"]), 1)

            # 23:01 — 창 밖: 정상 진입 허용
            t_post = to_kst("2027-01-08T23:01:00+09:00")
            self._set_t(md, t_post)
            self.assertEqual(_run_cycle_locked_clock(cfg, t_post, d, md, candidates=[CAND_Y]), 0)
            rows = _ledger(paths)
            self.assertEqual([r["symbol"] for r in rows if r.get("trade_kind") == "spot_buy"],
                             ["KRW-X", "KRW-Y"])
            self.assertTrue(finals_audit.audit_rows(rows)["ok"])

    def test_2b_held_position_stop_still_executes_during_cooldown(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = E.load_config()
            paths = E.round_paths(cfg, 1, d)
            qx = ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0)
            qy = ([[200.0, 1_000_000]], [[199.8, 1_000_000]], 200.0)
            md = self._md(T0, {"KRW-X": qx, "KRW-Y": qy})
            self.assertEqual(_run_cycle_locked_clock(cfg, T0, d, md, candidates=[CAND_X]), 0)
            self.assertEqual([p["market"] for p in E.load_state(paths["state"])["spot_positions"]], ["KRW-X"])

            # 1/8 22:15 — 창 안에서 X 가격이 하드스톱(−5% → 95) 아래(94)로: 손절은 정상 실행, Y 신규 진입만 차단
            t_in = to_kst("2027-01-08T22:15:00+09:00")
            md.quotes["KRW-X"] = ([[94.0, 1_000_000]], [[93.9, 1_000_000]], 94.0)
            self._set_t(md, t_in)
            self.assertEqual(_run_cycle_locked_clock(cfg, t_in, d, md, candidates=[CAND_Y]), 0)
            rows = _ledger(paths)
            sells = [r for r in rows if r.get("trade_kind") == "spot_sell"]
            self.assertEqual(len(sells), 1, "보유 포지션 손절은 쿨다운 중에도 정상 실행돼야 한다")
            self.assertEqual(sells[0]["symbol"], "KRW-X")
            self.assertEqual(sells[0]["reason"], "HARD_STOP")
            self.assertEqual([r["symbol"] for r in rows if r.get("trade_kind") == "spot_buy"], ["KRW-X"])
            self.assertTrue(any(r.get("event") == "ENTRY_COOLDOWN" for r in rows))
            st = E.load_state(paths["state"])
            self.assertEqual(st["spot_positions"], [])
            self.assertTrue(finals_audit.audit_rows(rows)["ok"])

    def test_2c_cooldown_window_boundary(self):
        cfg = E.load_config()
        self.assertIsNotNone(E.entry_cooldown_active(cfg, to_kst("2027-01-08T22:00:00+09:00")))
        self.assertIsNotNone(E.entry_cooldown_active(cfg, to_kst("2027-01-08T22:59:59+09:00")))
        self.assertIsNone(E.entry_cooldown_active(cfg, to_kst("2027-01-08T21:59:59+09:00")))
        self.assertIsNone(E.entry_cooldown_active(cfg, to_kst("2027-01-08T23:00:00+09:00")))


# ==========================================================================
# ③ 개막 첫 24시간 워밍업 슬롯 (가짜 BULL 방어)
# ==========================================================================
class _BullMD(AuditFakeMD):
    def tickers(self, markets):
        out = super().tickers(markets)
        if "KRW-BTC" in out:
            out["KRW-BTC"]["signed_change_rate"] = 0.02          # chg24 +2%
        return out

    def daily_candles(self, market, count=15):
        return [{"trade_price": 95_000_000.0} for _ in range(30)]  # 20일선 대비 +5% → BULL


class _CrashMD(AuditFakeMD):
    def tickers(self, markets):
        out = super().tickers(markets)
        if "KRW-BTC" in out:
            out["KRW-BTC"]["signed_change_rate"] = -0.07        # chg24 −7% ≤ −6% → CRASH
        return out


class _FourSymbolMD:
    """X·Y·Z·W 4종목 호가를 가진 가짜 시세 — CycleFakeMD 위에 krw_markets 만 넓힌다."""

    def __init__(self, base_cls, quotes):
        self.md = base_cls()
        self.md.quotes = quotes
        self._quotes = quotes
        self.md.krw_markets = lambda: ["KRW-BTC", "KRW-X", "KRW-Y", "KRW-Z", "KRW-W"]

    def __getattr__(self, name):
        return getattr(self.md, name)


class WarmupSlotTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    QUOTES = {
        "KRW-X": ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0),
        "KRW-Y": ([[200.0, 1_000_000]], [[199.8, 1_000_000]], 200.0),
        "KRW-Z": ([[300.0, 1_000_000]], [[299.7, 1_000_000]], 300.0),
        "KRW-W": ([[400.0, 1_000_000]], [[399.6, 1_000_000]], 400.0),
    }

    @staticmethod
    def _set_t(md, t: datetime):
        rows = list(_fx_rows_for(t))
        if t.minute > 0:
            rows = list(_fx_rows_for(t.replace(minute=0, second=0, microsecond=0))) + rows
        md.rows = rows
        md.recv_ms = ts_ms(t)

    def test_3a_table_caps_per_regime_and_boundary(self):
        cfg = E.load_config()
        state = E.new_state(cfg, 1, T0)
        bull = cfg["btc_regime"]["table"]["BULL"]
        # 워밍업 중(BULL) → 2슬롯 × 20% · 최대 40%
        w = E.apply_warmup_table(cfg, state, T0 + timedelta(hours=1), bull)
        self.assertEqual(w["max_positions"], 2)
        self.assertAlmostEqual(w["slot_pct"], 20.0)
        self.assertAlmostEqual(w["max_exposure_pct"], 40.0)
        # 국면별 표가 이미 더 작으면 더 작은 쪽 (BEAR 2×15%·30% 그대로, CRASH 0 그대로)
        bear = E.apply_warmup_table(cfg, state, T0 + timedelta(hours=1),
                                    cfg["btc_regime"]["table"]["BEAR"])
        self.assertEqual((bear["max_positions"], bear["slot_pct"], bear["max_exposure_pct"]), (2, 15.0, 30.0))
        crash = E.apply_warmup_table(cfg, state, T0 + timedelta(hours=1),
                                     cfg["btc_regime"]["table"]["CRASH"])
        self.assertEqual((crash["max_positions"], crash["slot_pct"], crash["max_exposure_pct"]), (0, 0.0, 0.0))
        # 24시간 경계: +24h 직전까지 워밍업, +24h 부터 해제
        self.assertTrue(E.warmup_active(cfg, state, T0 + timedelta(hours=24) - timedelta(seconds=1)))
        self.assertFalse(E.warmup_active(cfg, state, T0 + timedelta(hours=24)))
        after = E.apply_warmup_table(cfg, state, T0 + timedelta(hours=24), bull)
        self.assertEqual(after, bull, "+24h 부터 기존 국면별 표(BULL 4×24%·94%)로 자동 복귀")

    def test_3b_run_cycle_bull_warmup_2slots_then_24h_4slots(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = E.load_config()
            paths = E.round_paths(cfg, 1, d)
            wrapper = _FourSymbolMD(_BullMD, dict(self.QUOTES))
            md = wrapper.md
            self._set_t(md, T0)
            # 1/3 09:00 라운드 시작
            self.assertEqual(_run_cycle_locked_clock(cfg, T0, d, md, candidates=[]), 0)

            # round_start + 1h — BULL 이어도 워밍업: 최대 2슬롯 × 20% (최대 40%)
            t1 = T0 + timedelta(hours=1)
            self._set_t(md, t1)
            self.assertEqual(_run_cycle_locked_clock(cfg, t1, d, md, candidates=[CAND_X, CAND_Y, CAND_Z, CAND_W]), 0)
            rows = _ledger(paths)
            buys = [r for r in rows if r.get("trade_kind") == "spot_buy"]
            self.assertEqual(len(buys), 2, "워밍업 중 BULL 슬롯은 2개까지만")
            self.assertEqual(sorted(r["symbol"] for r in buys), ["KRW-X", "KRW-Y"])
            for r in buys:
                self.assertLessEqual(r["notional"], 5_000_000 * 0.205, "슬롯 20% 상한")
                self.assertGreaterEqual(r["notional"], 5_000_000 * 0.19)
            st = E.load_state(paths["state"])
            self.assertEqual(len(st["spot_positions"]), 2)
            invested = sum(float(p["qty"]) * float(p["entry_price"]) for p in st["spot_positions"])
            self.assertLessEqual(invested, 5_000_000 * 0.40 + 1.0, "최대 노출 40%")

            # round_start + 24h + 1m — 워밍업 해제: 남은 2종목이 24% 슬롯(1.2M)으로 채워져 4슬롯
            t2 = T0 + timedelta(hours=24, minutes=1)
            self._set_t(md, t2)
            self.assertEqual(_run_cycle_locked_clock(cfg, t2, d, md, candidates=[CAND_Z, CAND_W]), 0)
            rows = _ledger(paths)
            buys = [r for r in rows if r.get("trade_kind") == "spot_buy"]
            self.assertEqual(len(buys), 4, "24시간 뒤 BULL 4슬롯 개방")
            new_buys = {r["symbol"]: r for r in buys if r["symbol"] in ("KRW-Z", "KRW-W")}
            self.assertEqual(sorted(new_buys), ["KRW-W", "KRW-Z"])
            for r in new_buys.values():
                self.assertGreater(r["notional"], 5_000_000 * 0.21,
                                   "해제 뒤에는 24% 슬롯(20% 가 아니라)이어야 한다")
                self.assertLessEqual(r["notional"], 5_000_000 * 0.245)
            self.assertEqual(len(E.load_state(paths["state"])["spot_positions"]), 4)
            self.assertTrue(finals_audit.audit_rows(rows)["ok"])

    def test_3c_run_cycle_crash_during_warmup_stays_zero_slots(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = E.load_config()
            paths = E.round_paths(cfg, 1, d)
            wrapper = _FourSymbolMD(_CrashMD, dict(self.QUOTES))
            md = wrapper.md
            self._set_t(md, T0)
            self.assertEqual(_run_cycle_locked_clock(cfg, T0, d, md, candidates=[]), 0)
            t1 = T0 + timedelta(hours=1)
            self._set_t(md, t1)
            self.assertEqual(_run_cycle_locked_clock(cfg, t1, d, md, candidates=[CAND_X, CAND_Y]), 0)
            rows = _ledger(paths)
            self.assertEqual([r for r in rows if r.get("trade_kind") == "spot_buy"], [],
                             "CRASH 는 워밍업 중에도 0슬롯")
            self.assertEqual(E.load_state(paths["state"])["spot_positions"], [])
            self.assertTrue(finals_audit.audit_rows(rows)["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
