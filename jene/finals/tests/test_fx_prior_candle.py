#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
2026-12-30 12:51 KST 주최자 확정(매매원칙 3-4 재변경) 시험 — '앞선 분봉'으로 보류 없이 확정.

- 매매 체결: (2026-12-30 주최자 수정) 60초 유예 안에는 앞선 분봉으로 조기 확정하지 않고 잠정(PROVISIONAL·
  placeholder)으로 두며(매매·청산 계속), 60초 안 원래 분봉이 오면 그 종가로, 60초를 넘겨도 안 오면 그때 비로소
  **업비트 기록**의 앞선 분봉(원래 분봉보다 먼저 끝난 업비트 KRW-USDT 1분봉 가운데 가장 최근 것) 종가로
  append-only fx_trade_settlement 정산 줄에서 FINAL 확정한다. 각자 마지막으로 받은 값(로컬 캐리)이 아니라
  업비트 기록이 기준이며 받는 기한은 없다. 뒤에 나온 분봉(k>=1)·평가 5분 예외 분봉은 계속 거부.
- 평가: 원래 분봉(k=0) → 이어지는 1분봉 5개(k=1..5) 순서는 그대로 두고, 모두 못 받으면 보류(PENDING_HOLD)
  하지 않고 앞선 분봉 종가로 FINAL 확정(잠정 평가금액은 순위용 MDD 포함, audit.py 통과).
- 예(주최자 원문): 09:00 체결에서 08:59~09:00 분봉을 받지 못했고 08:58~08:59 분봉도 업비트에 없다면
  08:57~08:58 분봉을 쓴다.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
FINALS = HERE.parent
sys.path.insert(0, str(FINALS))

import core  # noqa: E402
from core import (Book, Ledger, QuoteBook, Reject, make_quote, iso_kst, to_kst, ts_ms,  # noqa: E402
                  FX_FINAL, FX_PROVISIONAL, FX_PENDING_HOLD)
import audit as finals_audit  # noqa: E402
import engine as E  # noqa: E402
from market import (FinalsMarket, build_upbit_fx, build_eval_fx, build_prior_fx,  # noqa: E402
                    select_prior_fx_candle, select_fx_candle, describe_eval_fx_candidates)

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


class FakeMD:
    """fx_previous_close(원래 분봉) + fx_eval_candles(평가 5분 예외) + fx_prior_close(앞선 분봉)."""

    def __init__(self, rows):
        self.rows = rows

    def fx_previous_close(self, ref_ms=None, recv_ms=None):
        r = int(ref_ms)
        rc = int(recv_ms) if recv_ms is not None else r
        return build_upbit_fx(self.rows, r, rc)

    def fx_eval_candles(self, ref_ms, recv_ms=None):
        rc = int(recv_ms) if recv_ms is not None else int(ref_ms)
        return (build_eval_fx(self.rows, int(ref_ms), rc),
                describe_eval_fx_candidates(self.rows, int(ref_ms), rc), None)

    def fx_prior_close(self, ref_ms=None, recv_ms=None):
        r = int(ref_ms)
        rc = int(recv_ms) if recv_ms is not None else r
        return build_prior_fx(self.rows, r, rc)


def _book_with_provisional(ref_ms=R, at=None, placeholder_fx=1340.0):
    """직전 FINAL 1340(자리값) 상태에서 ref 시각 평가가 PROVISIONAL 로 대기하는 book/state/snap."""
    at = at or T_REF
    b = Book(ledger=Ledger(None))
    b.deposit("upbit", "KRW", 4_000_000, T_REF - timedelta(days=1))
    b.deposit("okx", "USDT", 1000, T_REF - timedelta(days=1))
    b.snapshot("START", T_REF - timedelta(hours=1), {},
               {"fx_krw": placeholder_fx, "source": "test", "fx_status": "FINAL",
                "fx_ref_ms": ref_ms - 3600_000, "fx_candle_end_ms": ref_ms - 3600_000,
                "fx_candle_slot": "primary", "fx_candle_offset_min": 0, "fx_eval_exception_used": False})
    state = {"last_final_fx": {"fx_krw": placeholder_fx, "fx_source": "test", "fx_ref_ms": ref_ms - 3600_000,
                               "fx_candle_end_ms": ref_ms - 3600_000, "fx_candle_slot": "primary",
                               "fx_candle_offset_min": 0}}
    prov = E.provisional_fx(state, ref_ms, note="test_missing_primary")
    snap = b.snapshot("HOURLY", at, {}, prov)
    state["fx_holds"] = [E._hold_entry(ref_ms, snap["seq"], "HOURLY", at)]
    return b, state, snap


class PriorCandleSelectTest(unittest.TestCase):
    """앞선 분봉 선택·메타 (시장 계산 함수)."""

    def test_ruling_example_skips_missing_previous_minutes(self):
        """주최자 예: 09:00 에 08:59~09:00 없고 08:58~08:59 도 업비트에 없으면 08:57~08:58 을 쓴다."""
        rows = _rows(("2027-01-03T08:57:00+09:00", 1341.0),
                     ("2027-01-03T09:00:00+09:00", 1355.0))      # 09:00~09:01 은 뒤에 나온 분봉(금지)
        best = select_prior_fx_candle(rows, R)
        self.assertEqual(best["start_ms"], ts_ms("2027-01-03T08:57:00+09:00"))
        self.assertEqual(best["end_ms"], ts_ms("2027-01-03T08:58:00+09:00"))
        self.assertEqual(best["fx_krw"], 1341.0)
        fx = build_prior_fx(rows, R, R + 5_000)
        self.assertEqual(fx["fx_status"], FX_FINAL)
        self.assertEqual(fx["fx_candle_slot"], "prior_upbit")
        self.assertEqual(fx["fx_candle_offset_min"], -2)          # (08:58 - 09:00) / 1분
        self.assertEqual(fx["fx_candle_start_ms"], ts_ms("2027-01-03T08:57:00+09:00"))
        self.assertEqual(fx["fx_candle_end_ms"], ts_ms("2027-01-03T08:58:00+09:00"))
        self.assertEqual(fx["fx_primary_candle_start_ms"], R - MIN)
        self.assertEqual(fx["fx_primary_candle_end_ms"], R)
        self.assertTrue(fx["fx_prior_fallback_used"])
        self.assertFalse(fx["fx_eval_exception_used"])
        self.assertFalse(fx["fallback"])
        self.assertEqual(fx["fx_source"], "upbit_krw_usdt_1m_close_prior")
        self.assertEqual(fx["fx_ref_ms"], R)
        self.assertEqual(fx["fx_recv_ms"], R + 5_000)
        self.assertIsNone(fx["fx_hold_deadline_ms"])              # 받는 기한 없음
        core.validate_trade_fx(fx)                                # 매매 체결 환산으로 허용된다

    def test_most_recent_prior_is_chosen_and_primary_or_later_is_never_prior(self):
        rows = _rows(("2027-01-03T08:58:00+09:00", 1340.0),
                     ("2027-01-03T08:59:00+09:00", 1347.0),       # 원래 분봉(primary) — 앞선 분봉이 아니다
                     ("2027-01-03T09:00:00+09:00", 1355.0))       # 뒤에 나온 분봉(k=1)
        best = select_prior_fx_candle(rows, R)
        self.assertEqual(best["start_ms"], ts_ms("2027-01-03T08:58:00+09:00"))
        fx = build_prior_fx(rows, R, R + 1_000)
        self.assertEqual(fx["fx_candle_offset_min"], -1)
        self.assertEqual(fx["fx_krw"], 1340.0)
        # 원래 분봉·뒤 분봉만 있는 목록에서는 앞선 분봉이 없다
        self.assertIsNone(select_prior_fx_candle(rows[1:], R))
        self.assertIsNone(build_prior_fx(rows[1:], R, R + 1_000))

    def test_prior_has_no_receipt_deadline(self):
        rows = _rows(("2027-01-03T08:58:00+09:00", 1340.0))
        for recv in (R + 61_000, R + 3600_000, R + 24 * 3600_000):
            fx = build_prior_fx(rows, R, recv)
            self.assertEqual(fx["fx_status"], FX_FINAL)
            self.assertEqual(fx["fx_recv_ms"], recv)
            self.assertFalse(fx["fx_grace_ok"])                   # 60초 유예 경로가 아니라 기한 없음

    def test_validate_trade_fx_accepts_prior_but_rejects_later_and_mislabeled(self):
        rows = _rows(("2027-01-03T08:58:00+09:00", 1340.0))
        prior = build_prior_fx(rows, R, R + 90_000)
        core.validate_trade_fx(prior)                             # 허용
        # 뒤에 나온 분봉을 prior 로 속여도 거부
        fake_prior_later = dict(prior, fx_candle_start_ms=R, fx_candle_end_ms=R + MIN,
                                fx_candle_offset_min=-1)
        with self.assertRaises(Reject) as cm:
            core.validate_trade_fx(fake_prior_later)
        self.assertEqual(cm.exception.code, "LATER_CANDLE_FORBIDDEN_FOR_TRADE")
        # 원래 분봉 종료보다 먼저 끝나지 않은 봉(08:59~09:00 원래 분봉 자체)을 prior 로 표시하면 거부
        fake_prior_primary = dict(prior, fx_candle_start_ms=R - MIN, fx_candle_end_ms=R,
                                  fx_candle_offset_min=None)
        with self.assertRaises(Reject) as cm2:
            core.validate_trade_fx(fake_prior_primary)
        self.assertEqual(cm2.exception.code, "PRIOR_CANDLE_NOT_BEFORE_PRIMARY")
        # offset 과 종료시각이 안 맞아도 거부
        fake_prior_end_primary = dict(prior, fx_candle_start_ms=R - MIN, fx_candle_end_ms=R,
                                      fx_candle_offset_min=-1)
        with self.assertRaises(Reject) as cm2b:
            core.validate_trade_fx(fake_prior_end_primary)
        self.assertEqual(cm2b.exception.code, "PRIOR_CANDLE_OFFSET_MISMATCH")
        # offset 과 종료시각이 안 맞으면 거부
        fake_prior_mismatch = dict(prior, fx_candle_offset_min=-3)
        with self.assertRaises(Reject) as cm3:
            core.validate_trade_fx(fake_prior_mismatch)
        self.assertEqual(cm3.exception.code, "PRIOR_CANDLE_OFFSET_MISMATCH")
        # 평가 5분 예외 분봉은 계속 거부
        fx_fb = build_eval_fx(_rows(("2027-01-03T09:00:00+09:00", 1355.0)), R, R + 75_000)
        with self.assertRaises(Reject) as cm4:
            core.validate_trade_fx(fx_fb)
        self.assertEqual(cm4.exception.code, "EVAL_FX_EXCEPTION_FORBIDDEN_FOR_TRADE")


class PriorFetchAdapterTest(unittest.TestCase):
    """FinalsMarket.fx_prior_close — 업비트 기록 조회(페이지네이션)·장애 시 빗썸 폴백."""

    def _md(self, handler):
        md = object.__new__(FinalsMarket)
        md.upbit = "https://api.upbit.com"
        md.bithumb = "https://api.bithumb.com"
        md.calls = []

        def fake_get(url, params=None, timeout=15, retries=4):
            md.calls.append((url, dict(params or {})))
            return handler(url, params or {})

        md._get = fake_get
        return md

    def test_queries_upbit_record_and_takes_most_recent_prior_without_deadline(self):
        rows = _rows(("2027-01-03T08:56:00+09:00", 1339.0),
                     ("2027-01-03T08:57:00+09:00", 1341.0),
                     ("2027-01-03T08:59:00+09:00", 1347.0),       # 원래 분봉
                     ("2027-01-03T09:00:00+09:00", 1355.0))       # 뒤 분봉
        md = self._md(lambda url, params: rows if "candles" in url else (_ for _ in ()).throw(AssertionError("빗썸 금지")))
        fx = md.fx_prior_close(ref_ms=R, recv_ms=R + 90_000)      # 60초를 넘긴 수신도 기한 없음
        self.assertEqual(fx["fx_status"], FX_FINAL)
        self.assertEqual(fx["fx_candle_slot"], "prior_upbit")
        self.assertEqual(fx["fx_candle_offset_min"], -2)
        self.assertAlmostEqual(fx["fx_krw"], 1341.0)
        self.assertEqual(fx["fx_candle_end_ms"], ts_ms("2027-01-03T08:58:00+09:00"))
        self.assertTrue(fx["fx_prior_fallback_used"])
        self.assertEqual(len(md.calls), 1)
        url, params = md.calls[0]
        self.assertIn("/v1/candles/minutes/1", url)
        self.assertEqual(params["market"], "KRW-USDT")
        self.assertEqual(params["count"], 200)                    # 과거 봉 목록을 충분히 받아온다
        self.assertNotIn("to", params)

    def test_paginates_with_to_when_prior_not_in_first_page(self):
        page1 = _rows(("2027-01-03T09:00:00+09:00", 1355.0),
                      ("2027-01-03T09:01:00+09:00", 1356.0))      # 뒤 분봉만 있는 첫 페이지(원래 분봉도 없음)
        page2 = _rows(("2027-01-03T08:58:00+09:00", 1340.0))
        calls = {"n": 0}

        def handler(url, params):
            if "candles" not in url:
                raise AssertionError("빗썸 금지")
            calls["n"] += 1
            return page1 if "to" not in params else page2

        md = self._md(handler)
        fx = md.fx_prior_close(ref_ms=R, recv_ms=R + 1_000)
        self.assertAlmostEqual(fx["fx_krw"], 1340.0)
        self.assertEqual(fx["fx_candle_offset_min"], -1)
        self.assertEqual(calls["n"], 2)                           # 2페이지째에서 찾음
        _, params2 = md.calls[1]
        self.assertEqual(params2["to"], "2027-01-03T09:00:00+09:00")   # 가장 이른 봉의 시작 시각

    def test_no_prior_candle_in_record_returns_none_after_page_cap(self):
        later_only = _rows(("2027-01-03T09:00:00+09:00", 1355.0))
        md = self._md(lambda url, params: later_only if "candles" in url else {})
        self.assertIsNone(md.fx_prior_close(ref_ms=R, recv_ms=R + 1_000))
        self.assertLessEqual(len(md.calls), 5)                    # 최대 페이지에서 멈춘다

    def test_upbit_exception_falls_back_to_bithumb_with_evidence(self):
        dt_ms = R + 2_000
        calls = []

        def handler(url, params):
            calls.append(url)
            if "candles" in url:
                raise RuntimeError("HTTP 503")
            return {"data": {"closing_price": "1349.5", "date": str(dt_ms)}}

        md = self._md(handler)
        fx = md.fx_prior_close(ref_ms=R, recv_ms=R + 1_000)
        self.assertEqual(fx["fx_status"], FX_FINAL)
        self.assertTrue(fx["fallback"])
        self.assertTrue(fx["fx_prior_fallback_used"])
        self.assertEqual(fx["fx_candle_slot"], "prior_bithumb_fallback")
        self.assertEqual(fx["fx_source"], "bithumb_usdt_krw_ticker_fallback")
        self.assertAlmostEqual(fx["fx_krw"], 1349.5)
        self.assertIn("HTTP 503", fx["fx_evidence"]["upbit_error"])
        self.assertEqual(len(calls), 2)                           # 업비트 1회 실패 → 빗썸 1회
        core.validate_trade_fx(fx)                                # 장애 폴백도 매매 환산 허용


class PriorCandleEngineTest(unittest.TestCase):
    """엔진 흐름: 매매 체결 즉시 확정(원래 분봉 → 앞선 분봉) · 평가는 5개 순서 뒤 앞선 분봉 · 보류 없음."""

    def test_trade_uses_primary_within_60s_even_when_prior_exists(self):
        rows = _rows(("2027-01-03T08:58:00+09:00", 1340.0),
                     ("2027-01-03T08:59:00+09:00", 1347.0))
        now = T_REF + timedelta(seconds=20)                       # bucket 09:00, 원래 분봉 08:59~09:00
        state = {"last_final_fx": {"fx_krw": 9999.0}}
        md = FakeMD(rows)
        primary = E.get_fx(md, state, now)
        self.assertEqual(primary["fx_status"], FX_FINAL)
        self.assertEqual(primary["fx_candle_slot"], "primary")
        fx, ok = E.trade_fx_for(state, primary, now, md=md)
        self.assertTrue(ok)
        self.assertEqual(fx["fx_candle_slot"], "primary")
        self.assertEqual(fx["fx_candle_offset_min"], 0)
        self.assertFalse(fx["fx_prior_fallback_used"])
        self.assertAlmostEqual(fx["fx_krw"], 1347.0)

    def test_trade_falls_back_to_upbit_prior_not_local_last_value(self):
        # 업비트 기록에는 08:57~08:58(1341)만 있고 08:58~08:59 는 없다. 로컬 마지막 값은 9999.
        rows = _rows(("2027-01-03T08:57:00+09:00", 1341.0),
                     ("2027-01-03T09:00:00+09:00", 1355.0))       # 뒤 분봉만 추가로 있음
        md = FakeMD(rows)
        state = {"last_final_fx": {"fx_krw": 9999.0, "fx_source": "local_last_received",
                                   "fx_candle_end_ms": R - MIN, "fx_candle_slot": "primary",
                                   "fx_candle_offset_min": 0}}
        now = T_REF + timedelta(seconds=5)
        primary = E.get_fx(md, state, now)                        # 원래 분봉 미수신 → None
        self.assertIsNone(primary)
        # 2026-12-30 주최자 수정: 60초 유예 안(+5초)에는 앞선 분봉으로 조기 확정하지 않는다.
        # 매매는 계속하되 환산은 잠정(PROVISIONAL·placeholder·fx_prior_fallback_used=false),
        # 자리값으로만 업비트 기록의 앞선 분봉(1341)을 참고한다(로컬 마지막 값 9999 가 아니다).
        fx, ok = E.trade_fx_for(state, primary, now, md=md)
        self.assertTrue(ok)                                        # 매매·청산 비차단 계속
        self.assertEqual(fx["fx_status"], FX_PROVISIONAL)
        self.assertEqual(fx["fx_candle_slot"], "placeholder")
        self.assertFalse(fx["fx_prior_fallback_used"])
        self.assertAlmostEqual(fx["fx_krw"], 1341.0)              # 9999 가 아니다
        self.assertEqual(fx["fx_ref_ms"], R)                      # 기준시각 09:00:00
        self.assertEqual(fx["fx_hold_deadline_ms"], R + MIN)      # 60초 기한 09:01:00
        self.assertEqual((fx["fx_evidence"] or {}).get("placeholder_kind"), "prior_upbit_reference")
        core.validate_trade_fx(fx)
        # 이 잠정 환율로 현물 매수 체결 → 원장 줄에 잠정 표시를 남긴다(확정 분봉 사칭 금지)
        b = Book(ledger=Ledger(None))
        b.deposit("upbit", "KRW", 1_000_000, T_REF - timedelta(hours=1))
        qs = QuoteBook()
        qs.put(make_quote("upbit", "KRW-X", "spot", [[100.0, 1_000_000]], [[99.9, 1_000_000]],
                          ts_ms(now), ts_ms(now), seq=1))
        row = b.spot_buy("upbit", "KRW-X", 1.0, qs, now, fx, now_ms=ts_ms(now))
        self.assertEqual(row["fx_status"], FX_PROVISIONAL)
        self.assertEqual(row["fx_candle_slot"], "placeholder")
        self.assertFalse(row["fx_prior_fallback_used"])
        self.assertEqual(row["fx_ref_ms"], R)
        self.assertEqual(row["fx_hold_deadline_ms"], R + MIN)
        self.assertEqual(row["fx_primary_candle_start_ms"], R - MIN)
        self.assertEqual(row["fx_primary_candle_end_ms"], R)
        state["fx_trade_holds"] = []
        self.assertEqual(E._register_missing_trade_holds(b, state, now), 1)
        aud0 = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud0["ok"], aud0["errors"])
        self.assertEqual(aud0["provisional_trades_unsettled"], [row["seq"]])
        # 09:01:01 (60초 기한 경과) → 그때 비로소 업비트 기록의 앞선 분봉(08:57~08:58=1341, offset -2)으로 FINAL 정산
        out = E.settle_fx_trade_holds(md, b, state, T_REF + timedelta(seconds=61))
        self.assertEqual(len(out), 1)
        s = out[0]
        self.assertEqual(s["fx_status"], FX_FINAL)
        self.assertEqual(s["fx_candle_slot"], "prior_upbit")
        self.assertEqual(s["fx_candle_offset_min"], -2)
        self.assertTrue(s["fx_prior_fallback_used"])
        self.assertAlmostEqual(s["fx_krw"], 1341.0)
        self.assertEqual(s["fx_candle_start_ms"], ts_ms("2027-01-03T08:57:00+09:00"))
        self.assertEqual(s["fx_candle_end_ms"], ts_ms("2027-01-03T08:58:00+09:00"))
        self.assertEqual(s["fx_primary_candle_start_ms"], R - MIN)
        self.assertEqual(s["fx_primary_candle_end_ms"], R)
        self.assertEqual(state["fx_trade_holds"], [])
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["fx_trade_prior_settled"], [row["seq"]])

    def test_trade_without_any_prior_keeps_provisional_placeholder_and_keeps_trading(self):
        md = FakeMD(_rows(("2027-01-03T09:00:00+09:00", 1355.0)))     # 뒤 분봉뿐, 앞선 분봉 없음
        state = {"last_final_fx": {"fx_krw": 1347.0, "fx_candle_slot": "primary",
                                   "fx_candle_offset_min": 0}}
        now = T_REF + timedelta(seconds=5)
        fx, ok = E.trade_fx_for(state, None, now, md=md)
        self.assertTrue(ok)                                        # 매매를 멈추지 않는다(60초 유예 잠정)
        self.assertEqual(fx["fx_status"], FX_PROVISIONAL)
        self.assertEqual(fx["fx_candle_slot"], "placeholder")
        self.assertFalse(fx["fx_prior_fallback_used"])
        self.assertAlmostEqual(fx["fx_krw"], 1347.0)              # 자리값(직전 FINAL, 확정 아님)
        self.assertEqual(fx["fx_hold_deadline_ms"], R + MIN)
        self.assertEqual((fx["fx_evidence"] or {}).get("placeholder_kind"), "last_final_reference")
        # 60초가 지나도 앞선 분봉조차 없으면 확정하지 않고 보류를 유지한다(뒤 분봉을 쓰지 않는다).
        # 이 경로는 옛 기준시각을 넘긴 직접 호출에서만 생긴다.
        fx_exp, ok_exp = E.trade_fx_for(state, None, T_REF + timedelta(seconds=61), md=md, ref_ms=R)
        self.assertFalse(ok_exp)
        self.assertEqual(fx_exp["fx_status"], FX_PROVISIONAL)
        self.assertEqual(fx_exp["fx_candle_slot"], "placeholder")

    def test_eval_keeps_order_primary_then_5_then_prior(self):
        """원래 분봉 미수신 → 평가는 앞선 분봉으로 바로 가지 않고 k=1..5 를 5분간 먼저 본다."""
        rows = _rows(("2027-01-03T08:58:00+09:00", 1340.0),          # 앞선 분봉(있어도 기다린다)
                     ("2027-01-03T09:00:00+09:00", 1355.0))          # k=1 (10:00~10:01)
        b, state, snap = _book_with_provisional()
        md = FakeMD(rows)
        # 09:00:30 — 원래 분봉 미수신, k=1 은 아직 진행 중 → 앞선 분봉이 있어도 PROVISIONAL 대기
        out0 = E.settle_fx_holds(md, b, state, T_REF + timedelta(seconds=30))
        self.assertEqual(out0, [])
        self.assertEqual(len(state["fx_holds"]), 1)
        self.assertEqual(snap["fx_status"], FX_PROVISIONAL)
        # 09:01:30 — k=1 수신 → 앞선 분봉(1340)이 아니라 k=1(1355)으로 FINAL
        out1 = E.settle_fx_holds(md, b, state, T_REF + timedelta(seconds=90))
        self.assertEqual(len(out1), 1)
        self.assertEqual(out1[0]["fx_status"], FX_FINAL)
        self.assertEqual(out1[0]["fx_candle_slot"], "eval_fallback")
        self.assertEqual(out1[0]["fx_candle_offset_min"], 1)
        self.assertTrue(out1[0]["fx_eval_exception_used"])
        self.assertFalse(out1[0]["fx_prior_fallback_used"])
        self.assertAlmostEqual(out1[0]["fx_krw"], 1355.0)
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])

    def test_eval_all_missed_settles_with_upbit_prior_not_pending_hold(self):
        """k=0..5 모두 못 받으면 PENDING_HOLD 대신 업비트 기록의 앞선 분봉으로 FINAL 확정 + MDD 포함 + audit."""
        rows = _rows(("2027-01-03T08:57:00+09:00", 1335.0))          # 가장 최근 앞선 분봉(08:57~08:58)
        b, state, snap = _book_with_provisional()
        late_now = T_REF + timedelta(seconds=360, milliseconds=1)    # 5분 창(09:06:00) 1ms 경과
        md = FakeMD(rows)
        out = E.settle_fx_holds(md, b, state, late_now)
        self.assertEqual(len(out), 1)
        s = out[0]
        self.assertEqual(s["type"], "fx_settlement")
        self.assertEqual(s["fx_status"], FX_FINAL)
        self.assertNotEqual(s["fx_status"], FX_PENDING_HOLD)
        self.assertEqual(s["fx_candle_slot"], "prior_upbit")
        self.assertEqual(s["fx_candle_offset_min"], -2)
        self.assertTrue(s["fx_prior_fallback_used"])
        self.assertFalse(s["fx_eval_exception_used"])
        self.assertEqual(s["fx_candle_start_ms"], ts_ms("2027-01-03T08:57:00+09:00"))
        self.assertEqual(s["fx_candle_end_ms"], ts_ms("2027-01-03T08:58:00+09:00"))
        self.assertEqual(s["fx_primary_candle_start_ms"], R - MIN)
        self.assertEqual(s["fx_primary_candle_end_ms"], R)
        self.assertEqual(s["fx_recv_ms"], ts_ms(late_now))
        self.assertAlmostEqual(s["fx_krw"], 1335.0)
        # 잠정 스냅샷의 평가 포인트를 확정 환율 값으로 바꿔 순위용 MDD 사슬에 반영
        self.assertAlmostEqual(s["equity_krw"], 4_000_000 + 1000 * 1335.0)
        peak0 = 4_000_000 + 1000 * 1340.0                          # START 스냅샷(1340)이 최고점
        self.assertAlmostEqual(b.state["peak_equity_krw"], peak0)
        dd = (s["equity_krw"] / peak0 - 1) * 100
        self.assertAlmostEqual(s["mdd_pct"], dd, places=4)
        self.assertEqual(state["fx_holds"], [])
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["pending_hold"], [])
        self.assertEqual(aud["pending_hold_count"], 0)
        self.assertEqual(aud["provisional_unsettled"], [])
        self.assertEqual(aud["fx_settled"], [snap["seq"]])
        self.assertEqual(aud["fx_prior_settled"], [snap["seq"]])
        self.assertEqual(aud["held_snapshots"][0]["settlement"]["fx_status"], FX_FINAL)
        self.assertEqual(aud["held_snapshots"][0]["settlement"]["fx_candle_slot"], "prior_upbit")
        # 같은 시점(09:06:00) 정각에는 아직 대기 유지 → 보류 확정 없음
        b2, state2, snap2 = _book_with_provisional()
        out_exact = E.settle_fx_holds(FakeMD(rows), b2, state2, T_REF + timedelta(seconds=360))
        self.assertEqual(out_exact, [])
        self.assertEqual(len(state2["fx_holds"]), 1)

    def test_eval_prior_has_no_deadline_even_far_later_and_pages_through_adapter(self):
        """기한 없음: 5분 창이 한참 지난 뒤(3시간 뒤) 처음 정산해도 업비트 기록의 앞선 분봉으로 FINAL."""
        rows = _rows(("2027-01-03T08:58:00+09:00", 1340.0))
        b, state, snap = _book_with_provisional()
        late = T_REF + timedelta(hours=3)
        out = E.settle_fx_holds(FakeMD(rows), b, state, late)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["fx_status"], FX_FINAL)
        self.assertEqual(out[0]["fx_candle_slot"], "prior_upbit")
        self.assertEqual(out[0]["fx_candle_offset_min"], -1)
        self.assertEqual(out[0]["fx_recv_ms"], ts_ms(late))
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["pending_hold"], [])

    def test_eval_prior_unavailable_keeps_hold_for_retry_not_pending_hold(self):
        """업비트 기록에서 앞선 분봉을 아직 못 얻으면 보류를 닫지 않고 다음 회차에 다시 시도한다(기한 없음)."""
        b, state, snap = _book_with_provisional()
        late_now = T_REF + timedelta(seconds=361)
        out = E.settle_fx_holds(FakeMD([]), b, state, late_now)     # 앞선 분봉 없음
        self.assertEqual(out, [])
        self.assertEqual(len(state["fx_holds"]), 1)
        self.assertNotIn("PENDING_HOLD", [r.get("fx_status") for r in b.ledger.rows
                                          if r.get("type") == "fx_settlement"])
        # 다음 회차에 업비트 기록에 앞선 분봉이 들어오면 정산
        out2 = E.settle_fx_holds(FakeMD(_rows(("2027-01-03T08:58:00+09:00", 1340.0))),
                                 b, state, late_now + timedelta(minutes=5))
        self.assertEqual(len(out2), 1)
        self.assertEqual(out2[0]["fx_status"], FX_FINAL)
        self.assertEqual(state["fx_holds"], [])
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])

    def test_scheduled_boundary_snapshot_waits_5min_then_prior_final(self):
        """매시 정각 경계 봉이 없으면 PROVISIONAL+5분 감시 → k=1..5 도 없으면 앞선 분봉으로 FINAL."""
        cfg = E.load_config()
        start = to_kst("2027-01-01T09:00:00+09:00")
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
        b_ms = ts_ms("2027-01-01T10:00:00+09:00")
        now = to_kst("2027-01-01T10:00:20+09:00")
        md = FakeMD(_rows(("2027-01-01T09:58:00+09:00", 1344.0),     # 경계 봉(09:59~10:00) 없음, 앞선 분봉은 있음
                          ("2027-01-01T10:00:00+09:00", 1352.0)))    # k=1 (10:00~10:01) 은 진행 중
        out = E.scheduled_snapshots(cfg, b, state, now, {}, {"fx_krw": 1340.0, "fx_status": "FINAL"}, md=md)
        self.assertEqual(len(out), 1)
        row = out[0]
        self.assertEqual(row["fx_status"], FX_PROVISIONAL)          # 앞선 분봉이 있어도 바로 확정하지 않는다
        self.assertEqual(row["fx_ref_basis"], "scheduled")
        self.assertEqual(row["fx_ref_ms"], b_ms)
        self.assertEqual(len(state["fx_holds"]), 1)
        # 10:06:00.001 — 5개 모두 못 받음 → 앞선 분봉(09:58~09:59, 1344)으로 FINAL
        out2 = E.settle_fx_holds(md, b, state, to_kst("2027-01-01T10:06:00.001+09:00"))
        self.assertEqual(len(out2), 1)
        s = out2[0]
        self.assertEqual(s["fx_status"], FX_FINAL)
        self.assertEqual(s["fx_candle_slot"], "prior_upbit")
        self.assertEqual(s["fx_candle_offset_min"], -1)
        self.assertAlmostEqual(s["fx_krw"], 1344.0)
        self.assertEqual(s["fx_candle_end_ms"], ts_ms("2027-01-01T09:59:00+09:00"))
        self.assertEqual(state["fx_holds"], [])
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["pending_hold"], [])
        self.assertEqual(aud["provisional_unsettled"], [])
        self.assertEqual(aud["fx_prior_settled"], [row["seq"]])

    def test_audit_rejects_prior_settlement_not_before_primary(self):
        """감사기: 앞선 분봉이라고 적었지만 원래 분봉보다 먼저 끝나지 않은 정산 줄은 오류로 잡는다."""
        b, state, snap = _book_with_provisional()
        bad = build_prior_fx(_rows(("2027-01-03T08:58:00+09:00", 1340.0)), R, R + 400_000)
        bad = dict(bad, fx_candle_start_ms=R - MIN, fx_candle_end_ms=R, fx_candle_offset_min=-1)
        b.settle_fx_hold(snap["seq"], T_REF + timedelta(seconds=400), bad)
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertFalse(aud["ok"])
        self.assertTrue(any("앞선 분봉" in e for e in aud["errors"]), aud["errors"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
