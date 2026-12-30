#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
2026-12-30 11:06 KST 주최자 확정(매매원칙 3-4 · 평가의 5분 예외) + 12:51 KST 변경(보류 없이 앞선 분봉으로 확정) 시험.

- 평가에 한해 원래 분봉(k=0)을 60초 안에 못 받으면 이어지는 1분봉 5개(k=1..5) 중 시간이 가장 빠른
  유효 수신 분봉으로 바로 확정하고, 확정 전 원래 분봉이 오면 원래 분봉을 먼저 쓴다. 확정 후 불변.
- 다섯 번째 봉 종료 뒤 60초(기준시각 + 360초)까지 어느 것도 못 받았을 때만 → 12:51 KST부터는 보류하지 않고
  업비트 기록의 앞선 분봉(원래 분봉보다 먼저 끝난 1분봉 중 가장 최근, 받는 기한 없음)으로 FINAL 확정.
- 매매 체결 환산에는 이 예외·기준시각 이후 분봉을 절대 쓰지 못하게 코드·감사로 강제하고,
  2026-12-30 수정(60초 유예 잠정 처리)부터 원래 분봉이 아직 없으면 60초 유예 안에는 잠정(PROVISIONAL·placeholder)으로 둔 뒤
  유예 안 원래 분봉 또는 기한 초과 뒤 업비트 기록의 앞선 분봉으로 fx_trade_settlement 정산한다(로컬 마지막 수신값 캐리 금지).
- 평가 FX를 기다리는 5분 동안에도 매매·청산 확인이 멈추지 않는지 실제 run_cycle 흐름으로 시험한다.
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

import core  # noqa: E402
from core import (Book, Ledger, QuoteBook, Reject, make_quote, iso_kst, to_kst, ts_ms,  # noqa: E402
                  FX_FINAL, FX_PROVISIONAL, FX_PENDING_HOLD, FX_CARRY_LAST_FINAL)
import audit as finals_audit  # noqa: E402
import engine as E  # noqa: E402
from market import (build_upbit_fx, build_eval_fx, build_prior_fx, select_eval_fx_candle,  # noqa: E402
                    describe_eval_fx_candidates, select_prior_fx_candle, fx_expected_bucket_end_ms)
import strategy as st  # noqa: E402

KST = timezone(timedelta(hours=9))
T_REF = to_kst("2027-01-03T09:00:00+09:00")
R = ts_ms(T_REF)                     # 09:00:00.000 KST
MIN = 60_000


def _rows(*specs):
    out = []
    for start_kst, price in specs:
        dt = to_kst(start_kst)
        out.append({"candle_date_time_kst": dt.strftime("%Y-%m-%dT%H:%M:%S"),
                    "trade_price": price, "timestamp": ts_ms(dt)})
    return out


class FakeEvalMD:
    """fx_previous_close(원래 분봉) + fx_eval_candles(평가 5분 예외) + fx_prior_close(앞선 분봉) 가짜 어댑터."""

    def __init__(self, rows):
        self.rows = rows
        self.recv_ms = None

    def fx_previous_close(self, ref_ms=None, recv_ms=None):
        r = int(ref_ms)
        rc = int(recv_ms) if recv_ms is not None else (self.recv_ms if self.recv_ms is not None else r)
        return build_upbit_fx(self.rows, r, rc)

    def fx_eval_candles(self, ref_ms, recv_ms=None):
        rc = int(recv_ms) if recv_ms is not None else (self.recv_ms if self.recv_ms is not None else int(ref_ms))
        return (build_eval_fx(self.rows, int(ref_ms), rc),
                describe_eval_fx_candidates(self.rows, int(ref_ms), rc), None)

    def fx_prior_close(self, ref_ms=None, recv_ms=None):
        r = int(ref_ms)
        rc = int(recv_ms) if recv_ms is not None else (self.recv_ms if self.recv_ms is not None else r)
        return build_prior_fx(self.rows, r, rc)


def _book_with_provisional():
    """직전 FINAL 1340(placeholder) 상태에서 09:00 평가가 PROVISIONAL 로 대기하는 book/state/hold."""
    b = Book(ledger=Ledger(None))
    b.deposit("upbit", "KRW", 4_000_000, T_REF - timedelta(days=1))
    b.deposit("okx", "USDT", 1000, T_REF - timedelta(days=1))
    b.snapshot("START", T_REF - timedelta(hours=1), {},
               {"fx_krw": 1340.0, "source": "test", "fx_status": "FINAL",
                "fx_ref_ms": R - 3600_000, "fx_candle_end_ms": R - 3600_000,
                "fx_candle_slot": "primary", "fx_candle_offset_min": 0, "fx_eval_exception_used": False})
    state = {"last_final_fx": {"fx_krw": 1340.0, "fx_source": "test", "fx_ref_ms": R - 3600_000,
                               "fx_candle_end_ms": R - 3600_000, "fx_candle_slot": "primary",
                               "fx_candle_offset_min": 0}}
    prov = E.provisional_fx(state, R, note="test_missing_primary")
    snap = b.snapshot("HOURLY", T_REF, {}, prov)
    state["fx_holds"] = [E._hold_entry(R, snap["seq"], "HOURLY", T_REF)]
    return b, state, snap


class FxFiveMinEvalTest(unittest.TestCase):
    # ⑦-보강: 평가가 대기(PROVISIONAL) 중일 때도 선물 강제청산 판정이 돌고, 청산 체결은 캐리 환율로 기록된다
    def test_07b_perp_forced_liquidation_runs_during_eval_wait(self):
        cfg = E.load_config()
        T0 = to_kst("2027-01-03T09:00:00+09:00")
        T_wait = to_kst("2027-01-03T10:00:30+09:00")
        b = Book(ledger=Ledger(None))
        b.deposit("okx", "USDT", 1000.0, T0)
        fx0 = {"fx_krw": 1347.0, "source": "test", "fx_status": "FINAL", "fx_ref_ms": ts_ms(T0),
               "fx_candle_start_ms": ts_ms(T0) - MIN, "fx_candle_end_ms": ts_ms(T0),
               "fx_candle_slot": "primary", "fx_candle_offset_min": 0, "fx_eval_exception_used": False}
        b.snapshot("START", T0, {}, fx0)
        qs = QuoteBook()
        qs.put(make_quote("okx", "X-USDT-SWAP", "swap", [[100.0, 1000]], [[99.9, 1000]],
                          ts_ms(T0), ts_ms(T0), seq=1))
        spec = {"ct_val": 1.0, "lot_sz": 1.0, "min_sz": 0.0, "mmr": 0.01, "max_lever": 50.0,
                "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}
        b.swap_open("okx", "X-USDT-SWAP", "short", 1, 2.0, qs, T0, fx0, spec=spec, now_ms=ts_ms(T0))
        state = {"last_final_fx": {k: fx0.get(k) for k in core.FX_META_KEYS}, "meta": {"last_run_kst": iso_kst(T0)}}
        # 평가 대기 상태: 원래 분봉(09:59~10:00) 미확보 → PROVISIONAL + 보류.
        # 2026-12-30 주최자 수정(매매 체결 60초 유예 잠정): 10:00:30 은 기준시각 10:00:00 의 60초 유예 안 →
        # 매매 환산은 앞선 분봉으로 조기 확정하지 않고 잠정(PROVISIONAL)으로 두고, 매매·청산은 계속한다.
        val_fx = E.provisional_fx(state, ts_ms(T_wait), note="wait")
        snap = b.snapshot("PROVISIONAL", T_wait, {"okx:X-USDT-SWAP": 100.0}, val_fx)
        state["fx_holds"] = [E._hold_entry(ts_ms(T_wait), snap["seq"], "PROVISIONAL", T_wait)]
        # 로컬 last_final_fx 는 1347 이지만, 잠정 자리값은 업비트 기록의 앞선 분봉 08:58~08:59=1345 를 참고한다
        md_prior = FakeEvalMD(_rows(("2027-01-03T08:58:00+09:00", 1345.0)))
        trade_fx, ok = E.trade_fx_for(state, None, T_wait, md=md_prior)
        self.assertTrue(ok)                                           # 매매·청산 비차단 계속
        self.assertEqual(trade_fx["fx_status"], FX_PROVISIONAL)
        self.assertEqual(trade_fx["fx_candle_slot"], "placeholder")
        self.assertFalse(trade_fx["fx_prior_fallback_used"])
        self.assertAlmostEqual(trade_fx["fx_krw"], 1345.0)
        self.assertEqual(trade_fx["fx_ref_ms"], ts_ms("2027-01-03T10:00:00+09:00"))
        self.assertEqual(trade_fx["fx_hold_deadline_ms"], ts_ms("2027-01-03T10:01:00+09:00"))
        md = PerpCheckFakeMD(300.0, ts_ms(T_wait))   # 숏 2배 진입 100 → 강제청산 확실히 발동
        marks = {}
        done = E._manage_perps(cfg, md, b, state, T_wait, trade_fx, marks, QuoteBook(), eval_fx=val_fx)
        liq = [r for r in done if r.get("type") == "liquidation"]
        self.assertEqual(len(liq), 1)
        self.assertEqual(liq[0]["fx_status"], FX_PROVISIONAL)
        self.assertEqual(liq[0]["fx_candle_slot"], "placeholder")
        self.assertFalse(liq[0]["fx_prior_fallback_used"])
        self.assertFalse(liq[0]["fx_eval_exception_used"])
        self.assertAlmostEqual(liq[0]["fx_krw"], 1345.0)
        self.assertEqual(b.state["positions"], {})
        fill_snaps = [r for r in b.ledger.rows if r.get("type") == "snapshot" and r.get("snapshot_kind") == "FILL"]
        self.assertEqual(len(fill_snaps), 1)
        self.assertEqual(fill_snaps[0]["fx_status"], FX_PROVISIONAL)
        self.assertEqual(E._register_missing_provisional_holds(b, state, T_wait), 1)
        state["fx_trade_holds"] = []
        self.assertEqual(E._register_missing_trade_holds(b, state, T_wait), 1)   # 강제청산 줄도 매매 전용 보류에 등록
        # 10:01:40 — 60초 유예(10:01:00) 경과 후 업비트 기록의 앞선 분봉(08:58~08:59, offset -61)으로 FINAL 정산
        T_trade_settle = to_kst("2027-01-03T10:01:40+09:00")
        out_tr = E.settle_fx_trade_holds(md_prior, b, state, T_trade_settle)
        self.assertEqual(len(out_tr), 1)
        self.assertEqual(out_tr[0]["fx_status"], FX_FINAL)
        self.assertEqual(out_tr[0]["fx_candle_slot"], "prior_upbit")
        self.assertEqual(out_tr[0]["fx_candle_offset_min"], -61)
        self.assertTrue(out_tr[0]["fx_prior_fallback_used"])
        self.assertAlmostEqual(out_tr[0]["fx_krw"], 1345.0)
        self.assertEqual(state["fx_trade_holds"], [])
        # 이후 k=1 봉(10:00~10:01, 1355)으로 대기 평가·FILL 잠정 모두 정산 → 감사 통과
        T_settle = to_kst("2027-01-03T10:01:40+09:00")
        md_fx = FakeEvalMD(_rows(("2027-01-03T10:00:00+09:00", 1355.0)))
        out = E.settle_fx_holds(md_fx, b, state, T_settle)
        self.assertEqual(len(out), 2)
        self.assertTrue(all(r["fx_candle_offset_min"] == 1 and r["fx_status"] == FX_FINAL for r in out))
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["provisional_unsettled"], [])
        self.assertEqual(aud["fx_trade_settled"], [liq[0]["seq"]])
        self.assertEqual(aud["fx_trade_prior_settled"], [liq[0]["seq"]])

    # ① 원래 분봉 60초 내 수신 → k=0 확정
    def test_01_primary_within_60s_confirms_offset_0(self):
        rows = _rows(("2027-01-03T08:59:00+09:00", 1347.0), ("2027-01-03T09:00:00+09:00", 1355.0))
        b, state, snap = _book_with_provisional()
        md = FakeEvalMD(rows)
        now = T_REF + timedelta(seconds=30)
        out = E.settle_fx_holds(md, b, state, now)
        self.assertEqual(len(out), 1)
        s = out[0]
        self.assertEqual(s["type"], "fx_settlement")
        self.assertEqual(s["fx_status"], "FINAL")
        self.assertEqual(s["fx_candle_slot"], "primary")
        self.assertEqual(s["fx_candle_offset_min"], 0)
        self.assertFalse(s["fx_eval_exception_used"])
        self.assertEqual(s["fx_candle_start_ms"], R - MIN)
        self.assertEqual(s["fx_candle_end_ms"], R)
        self.assertEqual(s["fx_ref_ms"], R)
        self.assertEqual(s["fx_recv_ms"], ts_ms(now))
        self.assertAlmostEqual(s["fx_krw"], 1347.0)
        self.assertAlmostEqual(s["equity_krw"], 4_000_000 + 1000 * 1347.0)
        self.assertTrue(s["official_mdd_included"])
        self.assertEqual(state["fx_holds"], [])
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["fx_settled"], [snap["seq"]])
        self.assertEqual(aud["provisional_unsettled"], [])
        # 경계: 기준시각 + 정확히 60초 수신도 원래 분봉 FINAL
        fx60 = build_eval_fx(rows, R, R + 60_000)
        self.assertEqual(fx60["fx_candle_offset_min"], 0)
        self.assertEqual(fx60["fx_candle_slot"], "primary")
        # 2026-12-30 16:40 최종 매매원칙 3-4(v4 확정 해석): 평가는 원래 분봉이 확정 전에 들어오면 우선한다.
        # 60초 1ms 늦게 들어왔지만 아직 확정 전이고 평가 5분 기한(기준 분 경계 + 360초) 안이므로 원래 분봉을 쓴다.
        fx61 = build_eval_fx(rows, R, R + 60_001)
        self.assertEqual(fx61["fx_candle_offset_min"], 0)
        self.assertEqual(fx61["fx_candle_slot"], "primary")
        self.assertAlmostEqual(fx61["fx_krw"], 1347.0)
        self.assertTrue(fx61["fx_evidence"]["primary_arrived_after_60s_before_finalization"])
        # 원래 분봉이 없으면 이어지는 봉 중 가장 빠른 완료 분봉(k=1, 09:00~09:01)을 쓴다
        rows_k1 = _rows(("2027-01-03T09:00:00+09:00", 1355.0))
        fx61b = build_eval_fx(rows_k1, R, R + 60_001)
        self.assertEqual(fx61b["fx_candle_offset_min"], 1)
        self.assertEqual(fx61b["fx_candle_slot"], "eval_fallback")
        self.assertAlmostEqual(fx61b["fx_krw"], 1355.0)

    # ② 원래 분봉 60초 미수신 → k=1 수신 시 즉시 확정
    def test_02_primary_missed_then_k1_confirms_immediately(self):
        rows = _rows(("2027-01-03T09:00:00+09:00", 1355.0))
        # 09:00:50 에는 09:00~09:01 봉이 아직 안 끝나 확정 불가(대기 유지)
        md = FakeEvalMD(rows)
        b, state, snap = _book_with_provisional()
        out0 = E.settle_fx_holds(md, b, state, T_REF + timedelta(seconds=50))
        self.assertEqual(out0, [])
        self.assertEqual(len(state["fx_holds"]), 1)
        self.assertIsNone(build_eval_fx(rows, R, R + 50_000))
        # 09:01:15 에 k=1 봉(09:00~09:01) 수신 → 바로 FINAL 확정
        now = T_REF + timedelta(seconds=75)
        out = E.settle_fx_holds(md, b, state, now)
        self.assertEqual(len(out), 1)
        s = out[0]
        self.assertEqual(s["fx_status"], "FINAL")
        self.assertEqual(s["fx_candle_slot"], "eval_fallback")
        self.assertEqual(s["fx_candle_offset_min"], 1)
        self.assertTrue(s["fx_eval_exception_used"])
        self.assertEqual(s["fx_candle_start_ms"], R)
        self.assertEqual(s["fx_candle_end_ms"], R + MIN)
        self.assertEqual(s["fx_recv_ms"], ts_ms(now))
        self.assertAlmostEqual(s["fx_krw"], 1355.0)
        self.assertAlmostEqual(s["equity_krw"], 4_000_000 + 1000 * 1355.0)
        self.assertTrue(s["official_mdd_included"])
        self.assertEqual(state["fx_holds"], [])
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["fx_settled"], [snap["seq"]])
        self.assertEqual(aud["provisional_unsettled"], [])

    # ③ k=1 없고 k=2 먼저 수신 → k=2 확정, 이후 k=1·원래 분봉 늦게 와도 불변
    def test_03_k2_confirms_then_later_k1_or_primary_cannot_change(self):
        rows_k2 = _rows(("2027-01-03T09:01:00+09:00", 1360.0))
        b, state, snap = _book_with_provisional()
        md = FakeEvalMD(rows_k2)
        now = T_REF + timedelta(seconds=140)   # 09:02:20, k=2(09:01~09:02) 유효
        out = E.settle_fx_holds(md, b, state, now)
        self.assertEqual(len(out), 1)
        s = out[0]
        self.assertEqual(s["fx_candle_offset_min"], 2)
        self.assertEqual(s["fx_candle_slot"], "eval_fallback")
        self.assertEqual(s["fx_candle_start_ms"], R + MIN)
        self.assertEqual(s["fx_candle_end_ms"], R + 2 * MIN)
        self.assertAlmostEqual(s["fx_krw"], 1360.0)
        self.assertEqual(state["fx_holds"], [])
        n_rows = len(b.ledger.rows)
        # 뒤늦게 원래 분봉(1347)과 k=1(1355)이 모두 들어와도 이미 확정된 값은 바뀌지 않는다
        md.rows = _rows(("2027-01-03T08:59:00+09:00", 1347.0),
                        ("2027-01-03T09:00:00+09:00", 1355.0),
                        ("2027-01-03T09:01:00+09:00", 1360.0))
        out2 = E.settle_fx_holds(md, b, state, T_REF + timedelta(seconds=200))
        self.assertEqual(out2, [])
        self.assertEqual(len(b.ledger.rows), n_rows)
        settle_rows = [r for r in b.ledger.rows if r.get("type") == "fx_settlement"]
        self.assertEqual(len(settle_rows), 1)
        self.assertEqual(settle_rows[0]["fx_candle_offset_min"], 2)
        self.assertAlmostEqual(settle_rows[0]["fx_krw"], 1360.0)
        # 같은 시점에 k=1·k=2 가 모두 유효하면 시간이 가장 빠른 k=1 을 고른다
        both = _rows(("2027-01-03T09:00:00+09:00", 1355.0), ("2027-01-03T09:01:00+09:00", 1360.0))
        pick = build_eval_fx(both, R, R + 2 * MIN)     # 09:02:00.000 수신: k=1 마감 포함, k=2 완료
        self.assertEqual(pick["fx_candle_offset_min"], 1)
        self.assertAlmostEqual(pick["fx_krw"], 1355.0)
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])

    # ④ 확정 전(대기 중) 원래 분봉이 들어오면 (k=1 등이 함께 있어도) 원래 분봉 우선 확정
    def test_04_primary_has_priority_before_confirmation(self):
        rows = _rows(("2027-01-03T08:59:00+09:00", 1347.0), ("2027-01-03T09:00:00+09:00", 1355.0))
        # 09:01:00 정확히: k=0(원래 분봉) 마감 포함, k=1 봉도 완료돼 유효 → k=0 우선
        fx = build_eval_fx(rows, R, R + 60_000)
        self.assertEqual(fx["fx_candle_offset_min"], 0)
        self.assertEqual(fx["fx_candle_slot"], "primary")
        self.assertFalse(fx["fx_eval_exception_used"])
        self.assertAlmostEqual(fx["fx_krw"], 1347.0)
        b, state, snap = _book_with_provisional()
        md = FakeEvalMD(rows)
        out = E.settle_fx_holds(md, b, state, T_REF + timedelta(seconds=60))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["fx_candle_offset_min"], 0)
        self.assertEqual(out[0]["fx_candle_slot"], "primary")
        self.assertAlmostEqual(out[0]["fx_krw"], 1347.0)
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])

    # ⑤ k=5 종료 + 60초(09:06:00) 경계값과 12:51 변경: 기한 경과 후에는 보류 없이 업비트 기록의 앞선 분봉으로 FINAL 확정
    def test_05_k5_boundary_then_prior_candle_final_without_hold(self):
        rows_k5 = _rows(("2027-01-03T08:58:00+09:00", 1340.0),
                        ("2027-01-03T09:04:00+09:00", 1370.0))
        # 09:05:59.999 수신 → k=5 유효
        fx1 = build_eval_fx(rows_k5, R, R + 6 * MIN - 1)
        self.assertEqual(fx1["fx_candle_offset_min"], 5)
        self.assertEqual(fx1["fx_candle_slot"], "eval_fallback")
        self.assertTrue(fx1["fx_eval_exception_used"])
        self.assertAlmostEqual(fx1["fx_krw"], 1370.0)
        # 정확히 09:06:00 (기준시각 + 360초, 포함) → k=5 확정 가능
        fx2 = build_eval_fx(rows_k5, R, R + 6 * MIN)
        self.assertEqual(fx2["fx_candle_offset_min"], 5)
        b1, state1, snap1 = _book_with_provisional()
        out = E.settle_fx_holds(FakeEvalMD(rows_k5), b1, state1, T_REF + timedelta(seconds=360))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["fx_status"], "FINAL")
        self.assertEqual(out[0]["fx_candle_offset_min"], 5)
        self.assertAlmostEqual(out[0]["fx_krw"], 1370.0)
        aud1 = finals_audit.audit_rows(b1.ledger.rows)
        self.assertTrue(aud1["ok"], aud1["errors"])
        self.assertEqual(aud1["pending_hold"], [])
        # 09:06:00.001 → k=5 마감 1ms 초과: 후보 없음
        self.assertIsNone(build_eval_fx(rows_k5, R, R + 6 * MIN + 1))
        # 기한 정각(09:06:00)에 아직 아무 봉도 없으면 대기 유지
        b2, state2, snap2 = _book_with_provisional()
        out_mid = E.settle_fx_holds(FakeEvalMD([]), b2, state2, T_REF + timedelta(seconds=360))
        self.assertEqual(out_mid, [])
        self.assertEqual(len(state2["fx_holds"]), 1)
        # 09:06:00.001 → k=0..5 모두 미수신. 12:51 KST부터는 PENDING_HOLD 가 아니라
        # 업비트 기록의 앞선 분봉(08:58~08:59, offset -1, 1340)으로 FINAL 확정한다.
        now_late = T_REF + timedelta(seconds=360, milliseconds=1)
        out2 = E.settle_fx_holds(FakeEvalMD(rows_k5), b2, state2, now_late)
        self.assertEqual(len(out2), 1)
        s = out2[0]
        self.assertEqual(s["fx_status"], FX_FINAL)
        self.assertTrue(s["official_mdd_included"])
        self.assertEqual(s["fx_candle_slot"], "prior_upbit")
        self.assertEqual(s["fx_candle_offset_min"], -1)
        self.assertTrue(s["fx_prior_fallback_used"])
        self.assertFalse(s["fx_eval_exception_used"])
        self.assertEqual(s["fx_candle_start_ms"], R - 2 * MIN)      # 08:58~08:59 봉
        self.assertEqual(s["fx_candle_end_ms"], R - MIN)
        self.assertEqual(s["fx_primary_candle_end_ms"], R)
        self.assertEqual(s["fx_recv_ms"], ts_ms(now_late))
        self.assertAlmostEqual(s["fx_krw"], 1340.0)
        self.assertAlmostEqual(s["equity_krw"], 4_000_000 + 1000 * 1340.0)   # 확정 환율로 재계산
        self.assertEqual(state2["fx_holds"], [])
        aud2 = finals_audit.audit_rows(b2.ledger.rows)
        self.assertTrue(aud2["ok"], aud2["errors"])
        self.assertEqual(aud2["pending_hold"], [])
        self.assertEqual(aud2["pending_hold_count"], 0)
        self.assertEqual(aud2["provisional_unsettled"], [])
        self.assertEqual(aud2["fx_prior_settled"], [snap2["seq"]])
        self.assertEqual(aud2["held_snapshots"][0]["settlement"]["fx_status"], FX_FINAL)
        self.assertEqual(aud2["held_snapshots"][0]["settlement"]["fx_candle_slot"], "prior_upbit")

    # ⑥ 매매 체결 환산은 뒤에 나온 분봉(k>=1)·평가 예외를 절대 채택하지 않는다
    def test_06_trade_conversion_rejects_eval_fallback_and_later_candle(self):
        rows = _rows(("2027-01-03T09:00:00+09:00", 1355.0))   # k=1
        fx_fb = build_eval_fx(rows, R, R + 75_000)
        self.assertEqual(fx_fb["fx_candle_slot"], "eval_fallback")
        self.assertTrue(fx_fb["fx_eval_exception_used"])
        with self.assertRaises(Reject) as cm:
            core.validate_trade_fx(fx_fb)
        self.assertEqual(cm.exception.code, "EVAL_FX_EXCEPTION_FORBIDDEN_FOR_TRADE")
        b = Book(ledger=Ledger(None))
        b.deposit("upbit", "KRW", 1_000_000, T_REF)
        qs = QuoteBook()
        qs.put(make_quote("upbit", "KRW-X", "spot", [[100.0, 1_000_000]], [[99.9, 1_000_000]],
                          R + 75_000, R + 75_000, seq=1))
        before = copy.deepcopy(b.state["venues"])
        with self.assertRaises(Reject) as cm2:
            b.spot_buy("upbit", "KRW-X", 1.0, qs, T_REF + timedelta(seconds=75), fx_fb, now_ms=R + 75_000)
        self.assertEqual(cm2.exception.code, "EVAL_FX_EXCEPTION_FORBIDDEN_FOR_TRADE")
        self.assertEqual(b.state["venues"], before)   # 거절 시 잔고·원장 변화 없음
        self.assertEqual(len(b.ledger.rows), 1)
        # offset>0 이지만 슬롯을 primary 로 속여도 거부
        fake_primary_late = {"fx_krw": 1355.0, "fx_ref_ms": R, "fx_candle_end_ms": R + MIN,
                             "fx_candle_slot": "primary", "fx_candle_offset_min": 0,
                             "fx_eval_exception_used": False}
        with self.assertRaises(Reject) as cm3:
            core.validate_trade_fx(fake_primary_late)
        self.assertEqual(cm3.exception.code, "LATER_CANDLE_FORBIDDEN_FOR_TRADE")
        bad_offset = {"fx_krw": 1355.0, "fx_ref_ms": R + 2 * MIN, "fx_candle_end_ms": R + MIN,
                      "fx_candle_slot": "primary", "fx_candle_offset_min": 1,
                      "fx_eval_exception_used": False}
        with self.assertRaises(Reject) as cm4:
            core.validate_trade_fx(bad_offset)
        self.assertEqual(cm4.exception.code, "LATER_CANDLE_FORBIDDEN_FOR_TRADE")
        # 선물 진입도 같은 가드로 거부
        b2 = Book(ledger=Ledger(None))
        b2.deposit("okx", "USDT", 1000, T_REF)
        qs2 = QuoteBook()
        qs2.put(make_quote("okx", "X-USDT-SWAP", "swap", [[100.0, 1000]], [[99.9, 1000]],
                           R + 75_000, R + 75_000, seq=1))
        spec = {"ct_val": 1.0, "lot_sz": 1.0, "min_sz": 0.0, "mmr": 0.0125, "max_lever": 50.0,
                "lever_checked_ms": R + 75_000, "tier": "1", "margin_mode": "isolated"}
        with self.assertRaises(Reject) as cm5:
            b2.swap_open("okx", "X-USDT-SWAP", "short", 1, 2.0, qs2, T_REF + timedelta(seconds=75), fx_fb,
                         spec=spec, now_ms=R + 75_000)
        self.assertEqual(cm5.exception.code, "EVAL_FX_EXCEPTION_FORBIDDEN_FOR_TRADE")
        # 12:51 KST 앞선 분봉 규칙 + 2026-12-30 주최자 수정(매매 체결 60초 유예 잠정 처리):
        # 09:01:15 는 기준시각 09:01:00 의 60초 유예 안 → 앞선 분봉으로 조기 확정하지 않고 잠정(PROVISIONAL)으로 둔다.
        # 잠정 자리값은 로컬 마지막 값(last_final_fx 9999)이 아니라 업비트 기록의 앞선 분봉(08:59~09:00=1347)을 참고한다.
        state = {"last_final_fx": {"fx_krw": 9999.0, "fx_source": "local_last_received", "fx_ref_ms": R - MIN,
                                   "fx_candle_start_ms": R - 2 * MIN, "fx_candle_end_ms": R - MIN,
                                   "fx_candle_slot": "primary", "fx_candle_offset_min": 0,
                                   "fx_eval_exception_used": False}}
        md_prior = FakeEvalMD(_rows(("2027-01-03T08:58:00+09:00", 1340.0),
                                    ("2027-01-03T08:59:00+09:00", 1347.0)))
        now_t = T_REF + timedelta(seconds=75)
        prior, ok = E.trade_fx_for(state, None, now_t, md=md_prior)
        self.assertTrue(ok)                                          # 매매·청산 비차단 계속
        self.assertEqual(prior["fx_status"], FX_PROVISIONAL)        # 아직 확정 아님
        self.assertEqual(prior["fx_candle_slot"], "placeholder")
        self.assertFalse(prior["fx_prior_fallback_used"])
        self.assertFalse(prior["fx_eval_exception_used"])
        self.assertAlmostEqual(prior["fx_krw"], 1347.0)             # 9999 가 아니다(앞선 분봉 참고 자리값)
        self.assertEqual(prior["fx_ref_ms"], R + MIN)               # 09:01:00 기준시각
        self.assertEqual(prior["fx_primary_candle_end_ms"], R + MIN)   # 원래 분봉 09:00~09:01
        self.assertEqual(prior["fx_hold_deadline_ms"], R + 2 * MIN)    # 60초 기한 09:02:00
        qs.put(make_quote("upbit", "KRW-X", "spot", [[100.0, 1_000_000]], [[99.9, 1_000_000]],
                          R + 75_000, R + 75_000, seq=2))
        row = b.spot_buy("upbit", "KRW-X", 1.0, qs, now_t, prior, now_ms=R + 75_000)
        self.assertEqual(row["fx_status"], FX_PROVISIONAL)
        self.assertEqual(row["fx_candle_slot"], "placeholder")
        self.assertFalse(row["fx_prior_fallback_used"])
        self.assertFalse(row["fx_eval_exception_used"])
        self.assertTrue(row["fx_trade_later_candle_forbidden"])
        self.assertAlmostEqual(row["fx_krw"], 1347.0)
        state["fx_trade_holds"] = []
        self.assertEqual(E._register_missing_trade_holds(b, state, now_t), 1)
        # 09:02:01 (60초 기한 09:02:00 경과) → 비로소 업비트 기록의 앞선 분봉(08:59~09:00, offset -1)으로 FINAL 정산
        settled = E.settle_fx_trade_holds(md_prior, b, state, T_REF + timedelta(seconds=121))
        self.assertEqual(len(settled), 1)
        self.assertEqual(settled[0]["fx_status"], FX_FINAL)
        self.assertEqual(settled[0]["fx_candle_slot"], "prior_upbit")
        self.assertEqual(settled[0]["fx_candle_offset_min"], -1)
        self.assertTrue(settled[0]["fx_prior_fallback_used"])
        self.assertAlmostEqual(settled[0]["fx_krw"], 1347.0)
        self.assertEqual(state["fx_trade_holds"], [])
        # 앞선 분봉 슬롯 표시 없이 음수 offset 만 넘기면 거부한다
        with self.assertRaises(Reject) as cm6:
            core.validate_trade_fx({"fx_krw": 1347.0, "fx_ref_ms": R, "fx_candle_end_ms": R - MIN,
                                    "fx_candle_slot": "primary", "fx_candle_offset_min": -1})
        self.assertEqual(cm6.exception.code, "PRIOR_CANDLE_SLOT_REQUIRED")
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])

    # ⑧ 매시 정각 스케줄 스냅샷도 경계 봉이 아직 없으면 PROVISIONAL+5분 예외 보류로 등록되고 나중에 정산된다
    def test_08_scheduled_boundary_missing_primary_waits_with_5min_exception(self):
        cfg = E.load_config()
        start = to_kst("2027-01-03T09:00:00+09:00")
        state = E.new_state(cfg, 1, start)
        b = Book(ledger=Ledger(None))
        b.deposit("upbit", "KRW", 4_000_000, start)
        b.deposit("okx", "USDT", 1000, start)
        b.snapshot("START", start, {}, {"fx_krw": 1340.0, "source": "test", "fx_status": "FINAL",
                                       "fx_ref_ms": ts_ms(start), "fx_candle_end_ms": ts_ms(start),
                                       "fx_candle_slot": "primary", "fx_candle_offset_min": 0,
                                       "fx_eval_exception_used": False})
        state["last_final_fx"] = {"fx_krw": 1340.0, "fx_source": "test", "fx_ref_ms": ts_ms(start),
                                  "fx_candle_end_ms": ts_ms(start), "fx_candle_slot": "primary",
                                  "fx_candle_offset_min": 0}
        b_ms = ts_ms("2027-01-03T10:00:00+09:00")
        now = to_kst("2027-01-03T10:00:20+09:00")
        rows = _rows(("2027-01-03T10:00:00+09:00", 1352.0))   # 경계 봉(09:59~10:00) 없음, k=1 봉은 아직 진행 중
        md = FakeEvalMD(rows)
        md.recv_ms = ts_ms(now)
        out = E.scheduled_snapshots(cfg, b, state, now, {}, {"fx_krw": 1340.0, "fx_status": "FINAL"}, md=md)
        self.assertEqual(len(out), 1)
        row = out[0]
        self.assertEqual(row["snapshot_kind"], "HOURLY")
        self.assertEqual(row["fx_status"], FX_PROVISIONAL)
        self.assertEqual(row["fx_ref_basis"], "scheduled")
        self.assertEqual(row["fx_ref_ms"], b_ms)
        self.assertTrue(row["official_mdd_included"])
        self.assertEqual(len(state["fx_holds"]), 1)
        h = state["fx_holds"][0]
        self.assertEqual(h["ref_ms"], b_ms)
        self.assertEqual(h["target_seq"], row["seq"])
        self.assertEqual(h["deadline_ms"], b_ms + 6 * MIN)
        # 10:01:30 에 k=1 봉(10:00~10:01) 도착 → offset 1 FINAL 정산
        out2 = E.settle_fx_holds(md, b, state, to_kst("2027-01-03T10:01:30+09:00"))
        self.assertEqual(len(out2), 1)
        self.assertEqual(out2[0]["fx_status"], FX_FINAL)
        self.assertEqual(out2[0]["fx_candle_offset_min"], 1)
        self.assertAlmostEqual(out2[0]["fx_krw"], 1352.0)
        self.assertEqual(state["fx_holds"], [])
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["provisional_unsettled"], [])

    # ⑦ 기다리는 5분 동안 매매·청산 확인이 멈추지 않고, 이후 도착 분봉으로 append-only 정산 + audit 통과
    def test_07_non_blocking_trading_and_exit_during_5min_eval_wait(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            T_start = to_kst("2027-01-03T09:00:00+09:00")
            T_enter = T_start + timedelta(seconds=20)
            md = CycleFakeMD()
            E.set_order_clock(lambda: md.recv_ms)     # 감사 5번: 가짜 시각 시험은 주문 시계 주입
            self.addCleanup(E.set_order_clock, None)
            md.recv_ms = ts_ms(T_start + timedelta(seconds=10))
            md.rows = _rows(("2027-01-03T08:59:00+09:00", 1347.0))
            fx0 = E.get_fx(md, {"last_fx": None}, T_start + timedelta(seconds=10))
            self.assertEqual(fx0["fx_status"], "FINAL")
            state, book, ledger = E.open_round(cfg, 1, paths, T_start + timedelta(seconds=10), fx0)
            # 09:00:20 KRW-X(100) 현물 진입 → 손절선 95
            md.recv_ms = ts_ms(T_enter)
            md.quotes["KRW-X"] = ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0)
            tickers = md.tickers(["KRW-BTC", "KRW-X", "KRW-Y"])
            regime = {"regime": "NEUTRAL", "table": cfg["btc_regime"]["table"]["NEUTRAL"]}
            cand_x = {"market": "KRW-X", "coin": "X", "score": 85.0, "vpd": 50, "wpi5": 30, "vwpi5": 10,
                      "vol_ratio": 3.0, "chg24": 3.0, "rs_pct": 4.0, "spread_pct": 0.1,
                      "book_impact_pct": 0.01, "passed": True, "rejects": []}
            done0 = E._enter_spots(cfg, md, book, state, T_enter, fx0, {}, QuoteBook(), tickers, regime, [cand_x])
            self.assertEqual(len(done0), 1)
            self.assertEqual(len(state["spot_positions"]), 1)
            state["meta"]["last_run_kst"] = iso_kst(T_enter)
            E.save_state(paths, state)

            # ---- 대기 회차: 10:00:30, 10:00 원래 분봉(09:59~10:00) 없음 → 평가 PROVISIONAL + 5분 감시 ----
            T_wait = to_kst("2027-01-03T10:00:30+09:00")
            md.recv_ms = ts_ms(T_wait)
            md.quotes["KRW-X"] = ([[94.0, 1_000_000]], [[93.9, 1_000_000]], 94.0)     # 손절선 95 아래
            md.quotes["KRW-Y"] = ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0)   # 신규 진입 후보
            cand_y = {"market": "KRW-Y", "coin": "Y", "score": 85.0, "vpd": 50, "wpi5": 30, "vwpi5": 10,
                      "vol_ratio": 3.0, "chg24": 3.0, "rs_pct": 4.0, "spread_pct": 0.1,
                      "book_impact_pct": 0.01, "passed": True, "rejects": []}
            args = type("A", (), {"as_of": iso_kst(T_wait), "round": 1, "state_dir": d,
                                  "dry_run": False, "scan_only": False})()
            with mock.patch.object(E.prelim, "build_candidates", side_effect=lambda *a, **k: [copy.deepcopy(cand_y)]):
                rc = E.run_cycle(cfg, args, md=md, now=T_wait)
            self.assertEqual(rc, 0)
            ledger1 = Ledger(paths["ledger"]).load()
            rows1 = ledger1.rows
            trades1 = [r for r in rows1 if r.get("type") == "trade"]
            # 5분 대기 중에도 X 손절 청산과 Y 신규 매수가 모두 실행·기록됐다
            sell_x = [r for r in trades1 if r.get("trade_kind") == "spot_sell" and r.get("symbol") == "KRW-X"
                      and r.get("reason") == "HARD_STOP"]
            buy_y = [r for r in trades1 if r.get("trade_kind") == "spot_buy" and r.get("symbol") == "KRW-Y"
                     and r.get("reason") == "ENTRY_SIGNAL"]
            self.assertEqual(len(sell_x), 1, [r.get("reason") for r in trades1])
            self.assertEqual(len(buy_y), 1, [r.get("reason") for r in trades1])
            for tr in sell_x + buy_y:
                # 2026-12-30 주최자 수정(60초 유예 잠정): 10:00:30 은 기준시각 10:00:00 의 유예 안 —
                # 앞선 분봉(08:59~09:00=1347)으로 조기 확정하지 않고 잠정(PROVISIONAL)으로 기록한다.
                self.assertEqual(tr["fx_status"], FX_PROVISIONAL)
                self.assertEqual(tr["fx_candle_slot"], "placeholder")
                self.assertFalse(tr["fx_prior_fallback_used"])
                self.assertFalse(tr["fx_eval_exception_used"])
                self.assertAlmostEqual(tr["fx_krw"], 1347.0)        # 앞선 분봉 참고 자리값
                self.assertEqual(tr["fx_ref_ms"], ts_ms("2027-01-03T10:00:00+09:00"))
                self.assertEqual(tr["fx_hold_deadline_ms"], ts_ms("2027-01-03T10:01:00+09:00"))
                self.assertIsNone(tr["fx_candle_end_ms"])
                self.assertEqual((tr.get("fx_evidence") or {}).get("placeholder_kind"), "prior_upbit_reference")
            events1 = [r.get("event") for r in rows1 if r.get("type") == "event"]
            self.assertIn("FX_TRADE_PROVISIONAL", events1)
            self.assertIn("FX_TRADE_HOLD", events1)
            self.assertIn("FX_PROVISIONAL", events1)
            prov_snaps1 = [r for r in rows1 if r.get("type") == "snapshot" and r.get("fx_status") == FX_PROVISIONAL]
            self.assertGreaterEqual(len(prov_snaps1), 2)   # 평가 PROVISIONAL + FILL/HOURLY
            for p in prov_snaps1:
                self.assertTrue(p["official_mdd_included"])
            # 잠정 스냅샷 평가금액이 코인 가치 0으로 왜곡되지 않는다(시세 반영)
            self.assertGreater(min(p["equity_krw"] for p in prov_snaps1), 4_900_000)
            st1 = E.load_state(paths["state"])
            held_seqs = {int(h["target_seq"]) for h in st1["fx_holds"]}
            prov_seqs = {int(p["seq"]) for p in prov_snaps1}
            self.assertTrue(prov_seqs.issubset(held_seqs))
            self.assertEqual([r for r in rows1 if r.get("type") == "fx_settlement"], [])
            trade_seqs1 = {int(r["seq"]) for r in sell_x + buy_y}
            st1_trade_holds = {int(h["target_seq"]) for h in st1["fx_trade_holds"]}
            self.assertEqual(st1_trade_holds, trade_seqs1)          # 매매 전용 보류 큐에 2건
            for h in st1["fx_trade_holds"]:
                self.assertEqual(h["fx_grace_deadline_ms"], ts_ms("2027-01-03T10:01:00+09:00"))
                self.assertEqual(h["fx_primary_candle_start_ms"], ts_ms("2027-01-03T09:59:00+09:00"))
                self.assertEqual(h["fx_primary_candle_end_ms"], ts_ms("2027-01-03T10:00:00+09:00"))
            self.assertEqual([r for r in rows1 if r.get("type") == "fx_trade_settlement"], [])
            self.assertEqual([p["market"] for p in st1["spot_positions"]], ["KRW-Y"])

            # ---- 정산 회차: 10:01:10, k=1 봉(10:00~10:01, 1355) 도착 → 대기 중이던 평가 모두 append-only 정산 ----
            T_settle = to_kst("2027-01-03T10:01:10+09:00")
            md.recv_ms = ts_ms(T_settle)
            md.rows = _rows(("2027-01-03T08:59:00+09:00", 1347.0),
                            ("2027-01-03T10:00:00+09:00", 1355.0))
            args2 = type("A", (), {"as_of": iso_kst(T_settle), "round": 1, "state_dir": d,
                                   "dry_run": False, "scan_only": False})()
            with mock.patch.object(E.prelim, "build_candidates", side_effect=lambda *a, **k: []):
                rc2 = E.run_cycle(cfg, args2, md=md, now=T_settle)
            self.assertEqual(rc2, 0)
            ledger2 = Ledger(paths["ledger"]).load()
            rows2 = ledger2.rows
            # append-only: 이전 원장 줄들은 그대로이고 새 정산 줄만 뒤에 더해졌다
            self.assertEqual(rows2[:len(rows1)], rows1)
            settles = [r for r in rows2 if r.get("type") == "fx_settlement"]
            self.assertEqual({int(s["target_seq"]) for s in settles}, prov_seqs)
            for s in settles:
                self.assertEqual(s["fx_status"], FX_FINAL)
                self.assertEqual(s["fx_candle_slot"], "eval_fallback")
                self.assertEqual(s["fx_candle_offset_min"], 1)
                self.assertTrue(s["fx_eval_exception_used"])
                self.assertEqual(s["fx_candle_end_ms"], ts_ms("2027-01-03T10:01:00+09:00"))
                self.assertAlmostEqual(s["fx_krw"], 1355.0)
                self.assertTrue(s["official_mdd_included"])
            st2 = E.load_state(paths["state"])
            self.assertEqual(st2["fx_holds"], [])
            self.assertEqual(st2["fx_trade_holds"], [])
            # 10:01:10 은 60초 유예(10:01:00) 경과 → 매매 체결 환산은 그때 비로소 앞선 분봉으로 FINAL 정산
            trade_settles = [r for r in rows2 if r.get("type") == "fx_trade_settlement"]
            self.assertEqual({int(s["target_seq"]) for s in trade_settles}, trade_seqs1)
            for s in trade_settles:
                self.assertEqual(s["fx_status"], FX_FINAL)
                self.assertEqual(s["fx_candle_slot"], "prior_upbit")
                self.assertEqual(s["fx_candle_offset_min"], -60)
                self.assertEqual(s["fx_candle_start_ms"], ts_ms("2027-01-03T08:59:00+09:00"))
                self.assertEqual(s["fx_candle_end_ms"], ts_ms("2027-01-03T09:00:00+09:00"))
                self.assertTrue(s["fx_prior_fallback_used"])
                self.assertFalse(s["fx_eval_exception_used"])
                self.assertAlmostEqual(s["fx_krw"], 1347.0)
                self.assertEqual(s["fx_settled_ms"], ts_ms(T_settle))
                self.assertGreater(s["fx_settled_ms"], ts_ms("2027-01-03T10:01:00+09:00"))
            self.assertTrue(st2["provisional_snapshots"])
            for ps in st2["provisional_snapshots"]:
                self.assertEqual(ps["settlement_status"], FX_FINAL)
                self.assertTrue(ps["official_mdd_included"])
            # 원장 해시 체인·잔고 replay·평가·MDD 재계산 감사 통과, 미정산 잠정 0
            aud = finals_audit.audit_rows(rows2)
            self.assertTrue(aud["ok"], aud["errors"])
            self.assertEqual(aud["provisional_unsettled"], [])
            self.assertEqual(aud["provisional_trades_unsettled"], [])
            self.assertEqual(sorted(aud["fx_trade_settled"]), sorted(trade_seqs1))
            self.assertEqual(sorted(aud["fx_trade_prior_settled"]), sorted(trade_seqs1))
            self.assertEqual(sorted(aud["fx_settled"]), sorted(prov_seqs))
            self.assertEqual(aud["pending_hold"], [])
            self.assertEqual(aud["held_snapshot_count"], len(prov_snaps1))
            for h in aud["held_snapshots"]:
                self.assertEqual(h["settlement"]["fx_status"], FX_FINAL)
                self.assertEqual(h["settlement"]["fx_candle_offset_min"], 1)
            self.assertTrue(Ledger.verify_rows(rows2)["ok"])
            # 매매 체결 줄에는 평가 예외·후속 분봉이 섞이지 않았다(앞선 분봉은 허용, offset 은 음수 또는 0)
            for tr in [r for r in rows2 if r.get("type") in ("trade", "funding", "liquidation")]:
                self.assertFalse(tr.get("fx_eval_exception_used") is True)
                if tr.get("fx_candle_offset_min") is not None:
                    self.assertLessEqual(int(tr["fx_candle_offset_min"]), 0)
                if tr.get("fx_candle_slot") == "prior_upbit":
                    self.assertTrue(tr.get("fx_prior_fallback_used"))
                    self.assertLessEqual(int(tr["fx_candle_end_ms"]),
                                         (int(tr["fx_ref_ms"]) // 60_000) * 60_000 - 60_000)
                elif tr.get("fx_candle_end_ms") is not None and tr.get("fx_ref_ms") is not None:
                    self.assertLessEqual(int(tr["fx_candle_end_ms"]), int(tr["fx_ref_ms"]))


class PerpCheckFakeMD:
    """평가 5분 대기 중 선물 강제청산·손절 확인용 최소 OKX 가짜 어댑터."""

    def __init__(self, mark_px, recv_ms):
        self.mark_px = mark_px
        self.recv_ms = recv_ms

    def okx_mark_price(self, inst):
        return self.mark_px

    def okx_quote(self, inst, recv_ms=None, depth=20):
        return make_quote("okx", inst, "swap", [[self.mark_px + 0.1, 1000]], [[self.mark_px, 1000]],
                          self.recv_ms, self.recv_ms, seq=1)

    def okx_funding_history(self, inst, limit=100):
        return []

    def okx_candles(self, inst, bar="1m", limit=300):
        return []


class CycleFakeMD:
    """run_cycle 전체 흐름 시험용 가짜 시세·환율 어댑터 (네트워크 없음)."""

    def __init__(self):
        self.recv_ms = None
        self.rows = []
        self.quotes = {}

    # --- FX ---
    def fx_previous_close(self, ref_ms=None, recv_ms=None):
        rc = int(recv_ms) if recv_ms is not None else int(self.recv_ms)
        return build_upbit_fx(self.rows, int(ref_ms), rc)

    def fx_eval_candles(self, ref_ms, recv_ms=None):
        rc = int(recv_ms) if recv_ms is not None else int(self.recv_ms)
        return (build_eval_fx(self.rows, int(ref_ms), rc),
                describe_eval_fx_candidates(self.rows, int(ref_ms), rc), None)

    def fx_prior_close(self, ref_ms=None, recv_ms=None):
        rc = int(recv_ms) if recv_ms is not None else int(self.recv_ms)
        return build_prior_fx(self.rows, int(ref_ms), rc)

    # --- Upbit ---
    def krw_markets(self):
        return ["KRW-BTC", "KRW-X", "KRW-Y"]

    def tickers(self, markets):
        out = {}
        for m in markets:
            if m == "KRW-BTC":
                px = 100_000_000.0
                out[m] = {"market": m, "trade_price": px, "signed_change_rate": 0.0,
                          "acc_trade_price_24h": 5e11}
            elif m in self.quotes:
                px = self.quotes[m][2]
                out[m] = {"market": m, "trade_price": px, "signed_change_rate": 0.0,
                          "acc_trade_price_24h": 5e9}
        return out

    def daily_candles(self, market, count=15):
        return [{"trade_price": 100_000_000.0} for _ in range(30)]

    def upbit_quotes(self, markets):
        now_ms = int(self.recv_ms)
        out = {}
        for m in markets:
            if m in self.quotes:
                asks, bids, px = self.quotes[m]
                out[m] = make_quote("upbit", m, "spot", asks, bids, now_ms, now_ms, seq=now_ms)
        return out

    def minute_candles(self, market, count=60, to=None):
        return []

    def binance_ref(self):
        return {"btc_chg24_pct": 0.0}

    def bithumb_ref(self):
        return {"btc_chg24_pct": 0.0}

    def binance_24h_map(self):
        return {}

    def bithumb_24h_map(self):
        return {}

    # --- OKX (이 시험에서는 선물 신규 진입 없음) ---
    def okx_swaps(self):
        return {}

    def okx_swap_tickers(self):
        return {}

    def okx_open_interest(self):
        return {}


if __name__ == "__main__":
    unittest.main(verbosity=2)
