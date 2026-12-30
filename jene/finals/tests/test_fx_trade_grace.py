#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
매매 체결 환율 60초 유예 잠정 처리 시험 (2026-12-30 주최자 수정).

- 60초 유예 진행 중(now_ms <= ref_ms + 60_000) 원래 분봉이 아직 없으면:
  매매(현물/선물/펀딩/강제청산)는 멈추지 않고 체결하되, 체결 줄의 환산금액만 잠정(PROVISIONAL ·
  fx_candle_slot=placeholder · fx_prior_fallback_used=false)으로 기록한다. 앞선 분봉으로 조기 확정하지 않는다.
- 이후 회차(settle_fx_trade_holds)에서 append-only fx_trade_settlement 줄로 확정한다.
  · 60초 유예 안 원래 분봉(k=0) 도착 → 그 종가로 FINAL(primary · offset 0)
  · 60초 초과 뒤 원래 분봉 미수신 → 그때 비로소 업비트 기록의 앞선 분봉(prior_upbit · offset<0)으로 FINAL
  · 한 번 FINAL 로 확정하면 늦게 원래 분봉이 와도 바꾸지 않는다(확정 후 불변)
- 뒤에 나온 분봉(k>=1)·평가 5분 예외는 매매 체결 환산·정산에 계속 쓰지 않는다.
"""
from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
FINALS = HERE.parent
sys.path.insert(0, str(FINALS))
sys.path.insert(0, str(HERE))

import core  # noqa: E402
from core import (Book, Ledger, QuoteBook, Reject, make_quote, iso_kst, to_kst, ts_ms,  # noqa: E402
                  FX_FINAL, FX_PROVISIONAL)
import audit as finals_audit  # noqa: E402
import engine as E  # noqa: E402
from market import build_upbit_fx, build_prior_fx, build_eval_fx  # noqa: E402
from test_fx_5min_eval import CycleFakeMD, _rows  # noqa: E402

KST = timezone(timedelta(hours=9))
T0 = to_kst("2027-01-03T09:00:00+09:00")
R = ts_ms(T0)                 # 09:00:00.000 기준시각(원래 분봉 08:59~09:00 종료)
MIN = 60_000

CAND_X = {"market": "KRW-X", "coin": "X", "score": 85.0, "vpd": 50, "wpi5": 30, "vwpi5": 10,
          "vol_ratio": 3.0, "chg24": 3.0, "rs_pct": 4.0, "spread_pct": 0.1,
          "book_impact_pct": 0.01, "passed": True, "rejects": []}
CAND_Y = dict(CAND_X, market="KRW-Y", coin="Y")


class GraceFakeMD(CycleFakeMD):
    """CycleFakeMD + OKX 선물 최소 메서드(펀딩 정산·청산 확인용)."""

    def __init__(self):
        super().__init__()
        self.mark_px = 100.0
        self.funding = []

    def okx_mark_price(self, inst):
        return self.mark_px

    def okx_quote(self, inst, recv_ms=None, depth=20):
        rc = int(self.recv_ms)
        return make_quote("okx", inst, "swap", [[self.mark_px + 0.1, 1000]], [[self.mark_px, 1000]],
                          rc, rc, seq=1)

    def okx_funding_history(self, inst, limit=100):
        return self.funding

    def okx_candles(self, inst, bar="1m", limit=300):
        return []


def _args(now, d):
    return type("A", (), {"as_of": iso_kst(now), "round": 1, "state_dir": d,
                          "dry_run": False, "scan_only": False})()


def _ledger(paths):
    return Ledger(paths["ledger"]).load().rows


def _setup_round(d, md, fx0_rows):
    """09:00:00 기준 라운드 시작(START FINAL 1347) + 현물 X(100) 보유 + OKX 숏 1계약(100) 보유."""
    cfg = E.load_config()
    paths = E.round_paths(cfg, 1, d)
    md.rows = list(fx0_rows)
    md.recv_ms = ts_ms(T0)
    E.set_order_clock(lambda: md.recv_ms)     # 감사 5번: 가짜 시각 시험은 주문 시계 주입
    fx0 = E.get_fx(md, {"last_fx": None}, T0)
    assert fx0["fx_status"] == FX_FINAL and fx0["fx_krw"] == 1347.0, fx0
    state, book, ledger = E.open_round(cfg, 1, paths, T0, fx0)
    # 현물 X 진입 (100)
    md.quotes["KRW-X"] = ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0)
    tickers = md.tickers(["KRW-BTC", "KRW-X", "KRW-Y"])
    regime = {"regime": "NEUTRAL", "table": cfg["btc_regime"]["table"]["NEUTRAL"]}
    done = E._enter_spots(cfg, md, book, state, T0, fx0, {}, QuoteBook(), tickers, regime, [CAND_X])
    assert len(done) == 1
    # OKX 숏 1계약 진입 (100 USDT, 2배) — 펀딩 정산용
    book.deposit("okx", "USDT", 100.0, T0, reason="test funding")
    qs = QuoteBook()
    qs.put(make_quote("okx", "X-USDT-SWAP", "swap", [[100.1, 1000]], [[100.0, 1000]],
                      ts_ms(T0), ts_ms(T0), seq=1))
    spec = {"ct_val": 1.0, "lot_sz": 1.0, "min_sz": 0.0, "mmr": 0.01, "max_lever": 50.0,
            "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}
    book.swap_open("okx", "X-USDT-SWAP", "short", 1, 2.0, qs, T0, fx0, spec=spec, now_ms=ts_ms(T0))
    state["meta"]["last_run_kst"] = iso_kst(T0)
    E.save_state(paths, state)
    return cfg, paths, fx0


class TradeGraceFlowTest(unittest.TestCase):
    """run_cycle 전체 흐름: +3초 잠정 → +20초 원래 분봉 확정 / +61초 앞선 분봉 확정."""

    def tearDown(self):
        E.set_order_clock(None)

    def test_grace_provisional_at_plus3_then_primary_settles_at_plus20(self):
        with tempfile.TemporaryDirectory() as d:
            md = GraceFakeMD()
            cfg, paths, fx0 = _setup_round(d, md, _rows(("2027-01-03T08:59:00+09:00", 1347.0),
                                                         ("2027-01-03T08:58:00+09:00", 1345.0)))
            n_ledger0 = len(_ledger(paths))

            # ---- +3초 (09:00:03): 원래 분봉(08:59~09:00) 아직 없음, 앞선 분봉 08:58~08:59=1345 는 있음 ----
            T3 = T0 + timedelta(seconds=3)
            md.recv_ms = ts_ms(T3)
            md.rows = _rows(("2027-01-03T08:58:00+09:00", 1345.0))       # 원래 분봉 없음
            md.quotes["KRW-X"] = ([[94.0, 1_000_000]], [[93.9, 1_000_000]], 94.0)   # 손절선 95 아래 → HARD_STOP
            md.quotes["KRW-Y"] = ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0)  # 신규 진입 후보
            md.funding = [{"fundingTime": str(ts_ms(T0) + 1000), "realizedRate": "0.001"}]  # 숏 펀딩 수취
            with mock.patch.object(E.prelim, "build_candidates", side_effect=lambda *a, **k: [copy.deepcopy(CAND_Y)]):
                rc = E.run_cycle(cfg, _args(T3, d), md=md, now=T3)
            self.assertEqual(rc, 0)
            rows3 = _ledger(paths)
            self.assertEqual(rows3[:n_ledger0], _ledger(paths)[:n_ledger0])
            trades3 = [r for r in rows3 if r.get("type") == "trade"]
            sell_x = [r for r in trades3 if r.get("trade_kind") == "spot_sell" and r.get("symbol") == "KRW-X"
                      and r.get("reason") == "HARD_STOP"]
            buy_y = [r for r in trades3 if r.get("trade_kind") == "spot_buy" and r.get("symbol") == "KRW-Y"]
            funding = [r for r in rows3 if r.get("type") == "funding"]
            self.assertEqual(len(sell_x), 1, [r.get("reason") for r in trades3])   # 청산이 멈추지 않는다
            self.assertEqual(len(buy_y), 1)                                        # 신규 매수도 멈추지 않는다
            self.assertEqual(len(funding), 1)                                      # 펀딩 정산도 진행
            for tr in sell_x + buy_y + funding:
                self.assertEqual(tr["fx_status"], FX_PROVISIONAL)                 # 잠정 — 확정 아님
                self.assertEqual(tr["fx_candle_slot"], "placeholder")
                self.assertFalse(tr["fx_prior_fallback_used"])                    # 앞선 분봉으로 조기 확정 금지
                self.assertFalse(tr["fx_eval_exception_used"])
                self.assertAlmostEqual(tr["fx_krw"], 1345.0)                      # 잠정 자리값 = 앞선 분봉 참고
                self.assertEqual(tr["fx_ref_ms"], R)                              # 기준시각 09:00:00
                self.assertEqual(tr["fx_hold_deadline_ms"], R + MIN)              # 60초 기한 09:01:00
                self.assertIsNone(tr["fx_candle_start_ms"])
                self.assertIsNone(tr["fx_candle_end_ms"])
                self.assertEqual(tr["fx_primary_candle_start_ms"], R - MIN)
                self.assertEqual(tr["fx_primary_candle_end_ms"], R)
                self.assertEqual((tr.get("fx_evidence") or {}).get("placeholder_kind"), "prior_upbit_reference")
            # 펀딩 줄: 잠정 환율로 원화 환산 기록
            frow = funding[0]
            self.assertAlmostEqual(frow["amount_usdt"], 0.1)
            self.assertAlmostEqual(frow["amount_krw"], 0.1 * 1345.0, places=4)
            # 상태: 매매 전용 보류 큐에 3건, 60초 기한·원래 분봉 시각과 함께 등록
            st3 = E.load_state(paths["state"])
            holds3 = st3["fx_trade_holds"]
            self.assertEqual(sorted(h["target_seq"] for h in holds3),
                             sorted(r["seq"] for r in sell_x + buy_y + funding))
            for h in holds3:
                self.assertEqual(h["fx_ref_ms"], R)
                self.assertEqual(h["fx_grace_deadline_ms"], R + MIN)
                self.assertEqual(h["fx_primary_candle_start_ms"], R - MIN)
                self.assertEqual(h["fx_primary_candle_end_ms"], R)
                self.assertAlmostEqual(h["fx_provisional_krw"], 1345.0)
            events3 = [r.get("event") for r in rows3 if r.get("type") == "event"]
            self.assertIn("FX_TRADE_PROVISIONAL", events3)
            self.assertIn("FX_TRADE_HOLD", events3)
            self.assertNotIn("FX_TRADE_SETTLED_PRIOR", events3)
            # 아직 60초 유예 안 — 앞선 분봉으로 조기 확정한 정산 줄이 없어야 한다
            self.assertEqual([r for r in rows3 if r.get("type") == "fx_trade_settlement"], [])
            aud3 = finals_audit.audit_rows(rows3)
            self.assertTrue(aud3["ok"], aud3["errors"])
            self.assertEqual(aud3["fx_trade_settled"], [])
            self.assertEqual(sorted(aud3["provisional_trades_unsettled"]),
                             sorted(r["seq"] for r in sell_x + buy_y + funding))
            self.assertEqual(aud3["provisional_trades_unsettled_count"], 3)

            # ---- +20초 (09:00:20): 원래 분봉 08:59~09:00 = 1347 도착 → FINAL·primary·offset 0 정산 ----
            T20 = T0 + timedelta(seconds=20)
            md.recv_ms = ts_ms(T20)
            md.rows = _rows(("2027-01-03T08:59:00+09:00", 1347.0),
                            ("2027-01-03T08:58:00+09:00", 1345.0))
            md.funding = []
            md.quotes["KRW-Y"] = ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0)
            with mock.patch.object(E.prelim, "build_candidates", side_effect=lambda *a, **k: []):
                rc2 = E.run_cycle(cfg, _args(T20, d), md=md, now=T20)
            self.assertEqual(rc2, 0)
            rows20 = _ledger(paths)
            # append-only: 이전 줄들은 그대로
            self.assertEqual(rows20[:len(rows3)], rows3)
            trade_settles = [r for r in rows20 if r.get("type") == "fx_trade_settlement"]
            self.assertEqual(sorted(int(s["target_seq"]) for s in trade_settles),
                             sorted(r["seq"] for r in sell_x + buy_y + funding))
            for s in trade_settles:
                self.assertEqual(s["fx_status"], FX_FINAL)
                self.assertEqual(s["fx_candle_slot"], "primary")
                self.assertEqual(s["fx_candle_offset_min"], 0)
                self.assertFalse(s["fx_prior_fallback_used"])
                self.assertFalse(s["fx_eval_exception_used"])
                self.assertAlmostEqual(s["fx_krw"], 1347.0)                       # 원래 분봉 종가
                self.assertAlmostEqual(s["fx_provisional_krw"], 1345.0)
                self.assertTrue(s["fx_grace_ok"])
                self.assertEqual(s["fx_ref_ms"], R)
                self.assertEqual(s["fx_recv_ms"], ts_ms(T20))
                self.assertEqual(s["fx_settled_ms"], ts_ms(T20))
                self.assertEqual(s["fx_candle_start_ms"], R - MIN)
                self.assertEqual(s["fx_candle_end_ms"], R)
                self.assertEqual(s["fx_hold_deadline_ms"], R + MIN)
                self.assertEqual(s["fx_grace_deadline_ms"], R + MIN)
                self.assertLessEqual(s["fx_settled_ms"], R + MIN)
            # 펀딩 줄 원화 차액: 0.1 USDT × (1347-1345) = +0.2원 — 확정 환율로 다시 맞춘다
            f_settle = [s for s in trade_settles if int(s["target_seq"]) == frow["seq"]][0]
            self.assertEqual(f_settle["krw_stat"], "funding_krw")
            self.assertAlmostEqual(f_settle["krw_adjustment"], 0.1 * (1347.0 - 1345.0), places=4)
            self.assertAlmostEqual(f_settle["krw_after"], 0.1 * 1347.0, places=4)
            st20 = E.load_state(paths["state"])
            self.assertEqual(st20["fx_trade_holds"], [])
            self.assertAlmostEqual(st20["book"]["totals"]["funding_krw"], 0.1 * 1347.0, places=4)
            # 원래 체결 줄은 고치지 않았다(append-only) — 잠정 표시 그대로
            tr_after = {r["seq"]: r for r in rows20 if r.get("type") == "trade"}
            self.assertEqual(tr_after[buy_y[0]["seq"]]["fx_status"], FX_PROVISIONAL)
            self.assertAlmostEqual(tr_after[buy_y[0]["seq"]]["fx_krw"], 1345.0)
            # 감사 통과: 잠정 매매 줄 모두 FINAL 정산, 미정산 0
            aud20 = finals_audit.audit_rows(rows20)
            self.assertTrue(aud20["ok"], aud20["errors"])
            self.assertEqual(aud20["provisional_trades_unsettled"], [])
            self.assertEqual(sorted(aud20["fx_trade_settled"]),
                             sorted(r["seq"] for r in sell_x + buy_y + funding))
            self.assertEqual(aud20["fx_trade_prior_settled"], [])
            self.assertEqual(aud20["provisional_unsettled"], [])   # 평가 스냅샷(FILL 등)도 원래 분봉으로 정산

    def test_missing_primary_keeps_provisional_then_prior_settles_after_60s(self):
        with tempfile.TemporaryDirectory() as d:
            md = GraceFakeMD()
            cfg, paths, fx0 = _setup_round(d, md, _rows(("2027-01-03T08:59:00+09:00", 1347.0),
                                                         ("2027-01-03T08:58:00+09:00", 1345.0)))
            # +3초: 원래 분봉 없음 → 매수 Y 잠정
            T3 = T0 + timedelta(seconds=3)
            md.recv_ms = ts_ms(T3)
            md.rows = _rows(("2027-01-03T08:58:00+09:00", 1345.0))
            md.quotes["KRW-X"] = ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0)
            md.quotes["KRW-Y"] = ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0)
            with mock.patch.object(E.prelim, "build_candidates", side_effect=lambda *a, **k: [copy.deepcopy(CAND_Y)]):
                E.run_cycle(cfg, _args(T3, d), md=md, now=T3)
            rows3 = _ledger(paths)
            buy_y = [r for r in rows3 if r.get("type") == "trade" and r.get("symbol") == "KRW-Y"][0]
            self.assertEqual(buy_y["fx_status"], FX_PROVISIONAL)
            self.assertEqual(buy_y["fx_candle_slot"], "placeholder")

            # +59초 (09:00:59): 아직 60초 안 — 잠정 유지, 확정 없음
            T59 = T0 + timedelta(seconds=59)
            md.recv_ms = ts_ms(T59)
            with mock.patch.object(E.prelim, "build_candidates", side_effect=lambda *a, **k: []):
                E.run_cycle(cfg, _args(T59, d), md=md, now=T59)
            rows59 = _ledger(paths)
            self.assertEqual([r for r in rows59 if r.get("type") == "fx_trade_settlement"], [])
            st59 = E.load_state(paths["state"])
            self.assertEqual([h["target_seq"] for h in st59["fx_trade_holds"]], [buy_y["seq"]])
            aud59 = finals_audit.audit_rows(rows59)
            self.assertTrue(aud59["ok"], aud59["errors"])
            self.assertEqual(aud59["provisional_trades_unsettled"], [buy_y["seq"]])

            # +60초 정각 (09:01:00): 기한 경계(포함) → 아직 원래 분봉이 없으면 계속 잠정 유지
            T60 = T0 + timedelta(seconds=60)
            md.recv_ms = ts_ms(T60)
            with mock.patch.object(E.prelim, "build_candidates", side_effect=lambda *a, **k: []):
                E.run_cycle(cfg, _args(T60, d), md=md, now=T60)
            self.assertEqual([r for r in _ledger(paths) if r.get("type") == "fx_trade_settlement"], [])
            self.assertEqual(len(E.load_state(paths["state"])["fx_trade_holds"]), 1)

            # +61초 (09:01:01): 기한 경과 → 그때 비로소 업비트 기록의 앞선 분봉(08:58~08:59=1345, offset -1)으로 FINAL
            T61 = T0 + timedelta(seconds=61)
            md.recv_ms = ts_ms(T61)
            md.rows = _rows(("2027-01-03T09:00:00+09:00", 1346.0),   # k=1 봉(09:00~09:01) — 매매에는 쓰지 않는다
                            ("2027-01-03T08:58:00+09:00", 1345.0))
            with mock.patch.object(E.prelim, "build_candidates", side_effect=lambda *a, **k: []):
                E.run_cycle(cfg, _args(T61, d), md=md, now=T61)
            rows61 = _ledger(paths)
            settles = [r for r in rows61 if r.get("type") == "fx_trade_settlement"]
            self.assertEqual(len(settles), 1)
            s = settles[0]
            self.assertEqual(int(s["target_seq"]), buy_y["seq"])
            self.assertEqual(s["fx_status"], FX_FINAL)
            self.assertEqual(s["fx_candle_slot"], "prior_upbit")
            self.assertEqual(s["fx_candle_offset_min"], -1)
            self.assertTrue(s["fx_prior_fallback_used"])
            self.assertFalse(s["fx_eval_exception_used"])
            self.assertAlmostEqual(s["fx_krw"], 1345.0)
            self.assertEqual(s["fx_candle_start_ms"], R - 2 * MIN)     # 08:58~08:59
            self.assertEqual(s["fx_candle_end_ms"], R - MIN)
            self.assertEqual(s["fx_primary_candle_start_ms"], R - MIN)
            self.assertEqual(s["fx_primary_candle_end_ms"], R)
            self.assertEqual(s["fx_ref_ms"], R)
            self.assertEqual(s["fx_grace_deadline_ms"], R + MIN)
            self.assertEqual(s["fx_settled_ms"], ts_ms(T61))
            self.assertGreater(s["fx_settled_ms"], R + MIN)            # 60초 유예가 끝난 뒤에만
            self.assertEqual(E.load_state(paths["state"])["fx_trade_holds"], [])
            aud61 = finals_audit.audit_rows(rows61)
            self.assertTrue(aud61["ok"], aud61["errors"])
            self.assertEqual(aud61["fx_trade_settled"], [buy_y["seq"]])
            self.assertEqual(aud61["fx_trade_prior_settled"], [buy_y["seq"]])
            self.assertEqual(aud61["provisional_trades_unsettled"], [])

            # ---- 확정 후 불변: +65초에 원래 분봉 08:59~09:00=1347 이 뒤늦게 와도 바뀌지 않는다 ----
            n_rows = len(rows61)
            T65 = T0 + timedelta(seconds=65)
            md.recv_ms = ts_ms(T65)
            md.rows = _rows(("2027-01-03T09:00:00+09:00", 1346.0),
                            ("2027-01-03T08:59:00+09:00", 1347.0),
                            ("2027-01-03T08:58:00+09:00", 1345.0))
            with mock.patch.object(E.prelim, "build_candidates", side_effect=lambda *a, **k: []):
                E.run_cycle(cfg, _args(T65, d), md=md, now=T65)
            rows65 = _ledger(paths)
            self.assertEqual(rows65[:n_rows], rows61)
            settles65 = [r for r in rows65 if r.get("type") == "fx_trade_settlement"]
            self.assertEqual(len(settles65), 1)
            self.assertAlmostEqual(settles65[0]["fx_krw"], 1345.0)
            self.assertEqual(settles65[0]["fx_candle_slot"], "prior_upbit")
            aud65 = finals_audit.audit_rows(rows65)
            self.assertTrue(aud65["ok"], aud65["errors"])


class TradeGraceEngineUnitTest(unittest.TestCase):
    """단위: 정산 규칙·뒤 분봉 거부·확정 후 불변·audit 검증."""

    def _book_with_provisional_trade(self, kind="spot"):
        """잠정 매도/펀딩 등이 하나 있는 book. 09:00:03 매수(100) → 기본은 현물 spot_buy."""
        b = Book(ledger=Ledger(None))
        b.deposit("upbit", "KRW", 1_000_000, T0 - timedelta(hours=1))
        b.snapshot("START", T0, {}, {"fx_krw": 1347.0, "source": "test", "fx_status": FX_FINAL,
                                     "fx_ref_ms": R, "fx_candle_end_ms": R,
                                     "fx_candle_slot": "primary", "fx_candle_offset_min": 0,
                                     "fx_eval_exception_used": False})
        state = {"last_final_fx": {"fx_krw": 1347.0, "fx_source": "test"}}
        now = T0 + timedelta(seconds=3)
        md = CycleFakeMD()
        md.recv_ms = ts_ms(now)
        md.rows = _rows(("2027-01-03T08:58:00+09:00", 1345.0))
        fx, ok = E.trade_fx_for(state, None, now, md=md)
        self.assertTrue(ok)
        self.assertEqual(fx["fx_status"], FX_PROVISIONAL)
        qs = QuoteBook()
        qs.put(make_quote("upbit", "KRW-X", "spot", [[100.0, 1_000_000]], [[99.9, 1_000_000]],
                          ts_ms(now), ts_ms(now), seq=1))
        row = b.spot_buy("upbit", "KRW-X", 1.0, qs, now, fx, now_ms=ts_ms(now))
        state["fx_trade_holds"] = []
        E._register_missing_trade_holds(b, state, now)
        return b, state, row, md

    def test_grace_never_settles_with_later_candle_or_before_prior_available(self):
        b, state, row, md = self._book_with_provisional_trade()
        self.assertEqual([h["target_seq"] for h in state["fx_trade_holds"]], [row["seq"]])
        # 유예 안(09:00:40) k=1 봉(09:00~09:01, 1355)만 있어도 원래 분봉이 아니면 확정하지 않는다
        md.rows = _rows(("2027-01-03T09:00:00+09:00", 1355.0))
        out = E.settle_fx_trade_holds(md, b, state, T0 + timedelta(seconds=40))
        self.assertEqual(out, [])
        self.assertEqual(len(state["fx_trade_holds"]), 1)
        # 기한 경과(09:01:01) 뒤에도 k=1 봉·앞선 분봉이 없으면 보류 유지(뒤 분봉을 앞선 분봉으로 쓰지 않는다)
        out2 = E.settle_fx_trade_holds(md, b, state, T0 + timedelta(seconds=61))
        self.assertEqual(out2, [])
        self.assertEqual(len(state["fx_trade_holds"]), 1)
        self.assertEqual([r for r in b.ledger.rows if r.get("type") == "fx_trade_settlement"], [])
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["provisional_trades_unsettled"], [row["seq"]])
        # 다음 회차에 업비트 기록에 앞선 분봉(08:57~08:58=1341)이 들어오면 offset -2 로 FINAL 정산
        md.rows = _rows(("2027-01-03T09:00:00+09:00", 1355.0),
                        ("2027-01-03T08:57:00+09:00", 1341.0))
        out3 = E.settle_fx_trade_holds(md, b, state, T0 + timedelta(seconds=75))
        self.assertEqual(len(out3), 1)
        s = out3[0]
        self.assertEqual(s["fx_status"], FX_FINAL)
        self.assertEqual(s["fx_candle_slot"], "prior_upbit")
        self.assertEqual(s["fx_candle_offset_min"], -2)
        self.assertAlmostEqual(s["fx_krw"], 1341.0)
        self.assertEqual(state["fx_trade_holds"], [])
        aud2 = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud2["ok"], aud2["errors"])
        self.assertEqual(aud2["fx_trade_prior_settled"], [row["seq"]])

    def test_swap_close_krw_stats_adjusted_from_provisional_to_primary(self):
        """선물 청산의 원화 실현손익(realized_krw): 잠정 1345 → 확정 1347 차액을 append-only 정산으로 맞춘다."""
        b = Book(ledger=Ledger(None))
        b.deposit("okx", "USDT", 1000.0, T0 - timedelta(hours=1))
        fx0 = {"fx_krw": 1347.0, "source": "test", "fx_status": FX_FINAL, "fx_ref_ms": R,
               "fx_candle_start_ms": R - MIN, "fx_candle_end_ms": R, "fx_candle_slot": "primary",
               "fx_candle_offset_min": 0, "fx_eval_exception_used": False}
        b.snapshot("START", T0, {}, fx0)
        qs = QuoteBook()
        qs.put(make_quote("okx", "X-USDT-SWAP", "swap", [[100.1, 1000]], [[100.0, 1000]],
                          ts_ms(T0), ts_ms(T0), seq=1))
        spec = {"ct_val": 1.0, "lot_sz": 1.0, "min_sz": 0.0, "mmr": 0.01, "max_lever": 50.0,
                "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}
        b.swap_open("okx", "X-USDT-SWAP", "short", 10, 2.0, qs, T0, fx0, spec=spec, now_ms=ts_ms(T0))
        # 09:00:03 가격 98 (숏 익절) — 원래 분봉 미확보 → 잠정 환율 1345
        now = T0 + timedelta(seconds=3)
        md = CycleFakeMD()
        md.recv_ms = ts_ms(now)
        md.rows = _rows(("2027-01-03T08:58:00+09:00", 1345.0))
        state = {"last_final_fx": {"fx_krw": 1347.0, "fx_source": "test"}}
        fx, ok = E.trade_fx_for(state, None, now, md=md)
        self.assertTrue(ok)
        self.assertEqual(fx["fx_status"], FX_PROVISIONAL)
        qs2 = QuoteBook()
        qs2.put(make_quote("okx", "X-USDT-SWAP", "swap", [[98.1, 1000]], [[98.0, 1000]],
                           ts_ms(now), ts_ms(now), seq=1))
        close = b.swap_close("okx", "X-USDT-SWAP", 10, qs2, now, fx, now_ms=ts_ms(now), reason="TAKE_PROFIT")
        self.assertEqual(close["fx_status"], FX_PROVISIONAL)
        self.assertEqual(close["fx_candle_slot"], "placeholder")
        realized_usdt = close["realized_usdt"]
        self.assertGreater(realized_usdt, 0)
        self.assertAlmostEqual(close["realized_krw"], realized_usdt * 1345.0, places=4)
        self.assertAlmostEqual(b.state["totals"]["realized_krw"], realized_usdt * 1345.0, places=4)
        state["fx_trade_holds"] = []
        self.assertEqual(E._register_missing_trade_holds(b, state, now), 1)
        # 09:00:20 원래 분봉 08:59~09:00=1347 도착 → FINAL primary 정산 + 원화 차액 반영
        T20 = T0 + timedelta(seconds=20)
        md2 = CycleFakeMD()
        md2.recv_ms = ts_ms(T20)
        md2.rows = _rows(("2027-01-03T08:59:00+09:00", 1347.0), ("2027-01-03T08:58:00+09:00", 1345.0))
        out = E.settle_fx_trade_holds(md2, b, state, T20)
        self.assertEqual(len(out), 1)
        s = out[0]
        self.assertEqual(s["fx_status"], FX_FINAL)
        self.assertEqual(s["fx_candle_slot"], "primary")
        self.assertEqual(s["fx_candle_offset_min"], 0)
        self.assertEqual(s["krw_stat"], "realized_krw")
        self.assertAlmostEqual(s["exposure_usdt"], realized_usdt)
        self.assertAlmostEqual(s["krw_adjustment"], realized_usdt * (1347.0 - 1345.0), places=4)
        self.assertAlmostEqual(b.state["totals"]["realized_krw"], realized_usdt * 1347.0, places=4)
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["fx_trade_settled"], [close["seq"]])
        # 확정 후 불변: 같은 대상을 다시 정산할 수 없다
        with self.assertRaises(Reject) as cm:
            b.settle_fx_trade_hold(close["seq"], T0 + timedelta(seconds=30), dict(fx0))
        self.assertEqual(cm.exception.code, "FX_TRADE_ALREADY_SETTLED")

    def test_audit_flags_early_prior_untimely_primary_double_settlement_and_eval_fallback(self):
        # (a) 60초 유예 안에 앞선 분봉으로 조기 확정한 체결 줄 — audit 오류
        b = Book(ledger=Ledger(None))
        b.deposit("upbit", "KRW", 1_000_000, T0 - timedelta(hours=1))
        b.snapshot("START", T0, {}, {"fx_krw": 1347.0, "source": "test", "fx_status": FX_FINAL,
                                     "fx_ref_ms": R, "fx_candle_end_ms": R, "fx_candle_slot": "primary",
                                     "fx_candle_offset_min": 0, "fx_eval_exception_used": False})
        now = T0 + timedelta(seconds=3)
        prior = build_prior_fx(_rows(("2027-01-03T08:58:00+09:00", 1345.0)), R, ts_ms(now))
        qs = QuoteBook()
        qs.put(make_quote("upbit", "KRW-X", "spot", [[100.0, 1_000_000]], [[99.9, 1_000_000]],
                          ts_ms(now), ts_ms(now), seq=1))
        b.spot_buy("upbit", "KRW-X", 1.0, qs, now, prior, now_ms=ts_ms(now))
        aud_bad = finals_audit.audit_rows(b.ledger.rows)
        self.assertFalse(aud_bad["ok"])
        self.assertTrue(any("조기 확정" in e for e in aud_bad["errors"]), aud_bad["errors"])

        # (b) 정상 잠정 체결 → 60초 안에 앞선 분봉으로 정산(조기 확정) — audit 오류
        bu, state, row, md = TradeGraceEngineUnitTest()._book_with_provisional_trade()
        prior2 = build_prior_fx(_rows(("2027-01-03T08:58:00+09:00", 1345.0)), R, ts_ms(T0 + timedelta(seconds=30)))
        bu.settle_fx_trade_hold(row["seq"], T0 + timedelta(seconds=30), prior2)
        aud_early = finals_audit.audit_rows(bu.ledger.rows)
        self.assertFalse(aud_early["ok"])
        self.assertTrue(any("60초 유예가 끝나기 전" in e for e in aud_early["errors"]), aud_early["errors"])

        # (c) 60초 기한이 지난 뒤에 원래 분봉으로 정산 — audit 오류
        b2, state2, row2, _md = TradeGraceEngineUnitTest()._book_with_provisional_trade()
        late_primary = dict(build_upbit_fx(_rows(("2027-01-03T08:59:00+09:00", 1347.0)), R, R + 20_000))
        late_primary.update({"fx_status": FX_FINAL, "fx_grace_ok": True, "fx_recv_ms": R + 61_000})
        b2.settle_fx_trade_hold(row2["seq"], T0 + timedelta(seconds=61), late_primary)
        aud_late = finals_audit.audit_rows(b2.ledger.rows)
        self.assertFalse(aud_late["ok"])
        self.assertTrue(any("60초 유예 기한이 지난 뒤" in e for e in aud_late["errors"]), aud_late["errors"])

        # (d) 확정 후 불변: 같은 대상에 두 번째 정산 줄 — audit 오류
        b3, state3, row3, _md3 = TradeGraceEngineUnitTest()._book_with_provisional_trade()
        prim3 = build_upbit_fx(_rows(("2027-01-03T08:59:00+09:00", 1347.0)), R, R + 20_000)
        s3 = b3.settle_fx_trade_hold(row3["seq"], T0 + timedelta(seconds=20), prim3)
        b3.ledger.append(dict(s3, seq=None, hash=None, ts_kst=iso_kst(T0 + timedelta(seconds=61))))
        aud_dup = finals_audit.audit_rows(b3.ledger.rows)
        self.assertFalse(aud_dup["ok"])
        self.assertTrue(any("확정 후 불변" in e for e in aud_dup["errors"]), aud_dup["errors"])

        # (e) 매매 체결 정산에 평가 5분 예외(k=1, eval_fallback) 사용 — audit 오류
        b4, state4, row4, _md4 = TradeGraceEngineUnitTest()._book_with_provisional_trade()
        fx_k1 = build_eval_fx(_rows(("2027-01-03T09:00:00+09:00", 1355.0)), R, R + 75_000)
        self.assertEqual(fx_k1["fx_candle_slot"], "eval_fallback")
        b4.settle_fx_trade_hold(row4["seq"], T0 + timedelta(seconds=75), fx_k1)
        aud_k1 = finals_audit.audit_rows(b4.ledger.rows)
        self.assertFalse(aud_k1["ok"])
        self.assertTrue(any("평가 5분 예외" in e for e in aud_k1["errors"]), aud_k1["errors"])

        # (f) 잠정 자리값이 확정 분봉 사칭(placeholder 아님) — validate_trade_fx 가 거부
        bad_prov = {"fx_krw": 1345.0, "fx_status": FX_PROVISIONAL, "fx_ref_ms": R,
                    "fx_hold_deadline_ms": R + MIN, "fx_candle_slot": "primary",
                    "fx_candle_offset_min": 0, "fx_eval_exception_used": False,
                    "fx_prior_fallback_used": False}
        with self.assertRaises(Reject) as cm:
            core.validate_trade_fx(bad_prov)
        self.assertEqual(cm.exception.code, "PROVISIONAL_SLOT_REQUIRED")
        bad_prov2 = dict(bad_prov, fx_candle_slot="placeholder", fx_prior_fallback_used=True)
        with self.assertRaises(Reject) as cm2:
            core.validate_trade_fx(bad_prov2)
        self.assertEqual(cm2.exception.code, "PROVISIONAL_SLOT_REQUIRED")

    def test_trade_fx_for_primary_final_unchanged_and_expired_ref_uses_prior(self):
        # 원래 분봉이 있으면 그대로 FINAL primary
        md = CycleFakeMD()
        md.recv_ms = ts_ms(T0 + timedelta(seconds=3))
        md.rows = _rows(("2027-01-03T08:59:00+09:00", 1347.0))
        state = {"last_final_fx": {"fx_krw": 1340.0}}
        fx, ok = E.trade_fx_for(state, None, T0 + timedelta(seconds=3), md=md)
        self.assertTrue(ok)
        self.assertEqual(fx["fx_status"], FX_PROVISIONAL)   # +3초에는 원래 분봉이 없다고 가정하는 FakeMD? 아니다
        # 위 md 에는 원래 분봉이 있지만 get_fx 를 거치지 않고 None 을 넘겼다 → 잠정 유예 경로
        # primary 를 직접 넘기면 그대로 FINAL 로 쓴다
        from market import build_eval_fx as _unused  # noqa: F401
        prim = build_upbit_fx(md.rows, ts_ms(T0 + timedelta(seconds=3)), ts_ms(T0 + timedelta(seconds=3)))
        self.assertEqual(prim["fx_status"], FX_FINAL)
        fx2, ok2 = E.trade_fx_for(state, prim, T0 + timedelta(seconds=3), md=md)
        self.assertTrue(ok2)
        self.assertEqual(fx2["fx_status"], FX_FINAL)
        self.assertEqual(fx2["fx_candle_slot"], "primary")
        self.assertAlmostEqual(fx2["fx_krw"], 1347.0)
        # 60초를 넘긴 기준시각을 쓰는 경로(옛 기준시각으로 뒤늦게 체결)에서만 앞선 분봉으로 확정
        md2 = CycleFakeMD()
        md2.recv_ms = R + 61_000
        md2.rows = _rows(("2027-01-03T08:58:00+09:00", 1345.0))
        fx3, ok3 = E.trade_fx_for(state, None, T0 + timedelta(seconds=61), md=md2, ref_ms=R)
        self.assertTrue(ok3)
        self.assertEqual(fx3["fx_status"], FX_FINAL)
        self.assertEqual(fx3["fx_candle_slot"], "prior_upbit")
        self.assertEqual(fx3["fx_candle_offset_min"], -1)
        self.assertAlmostEqual(fx3["fx_krw"], 1345.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
