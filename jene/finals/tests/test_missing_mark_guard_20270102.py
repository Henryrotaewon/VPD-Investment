#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
2027-01-02 07:45 KST 주최자 확정 규칙 — "호가 누락 0원 평가 방지" 안전장치 시험.

규칙
  1) 호가를 못 읽어 0원이 되는 것은 진짜 0원이 아니므로 원장·성적표 기록 전에 여러 번 재시도·웹 시세 대체로 최대한 산출
  2) 재시도와 웹 화면으로도 못 읽은 코인이 있으면 그 시각의 평가금액을 확정하지 않는다(PROVISIONAL_MARK_HOLD)
  3) 주최자에게 알릴 6항목: 거래소·코인·수량·시각·실패 이유·마지막으로 읽은 호가와 그 시각
  4) 주최자 회신은 원장에 '주최자 회신' 항목으로 적어 반영한다(수동 기록)

검증
  A. 현물 mark 누락 시 0.0 폴백 금지 — missing_marks 6항목 + 확정 보류 판정(참고 호가 없음)
  B. 직전 확인 호가(last_mark)는 참고값 전용으로 분리 표기되고 잠정 평가금액에만 쓰인다 + 감사 재계산 일치
  C. 정상 marks 제공 시 기존 계산과 100% 동일(확정 OFFICIAL, 보류 필드 없음)
  D. 호가 재시도(3회 지수 백오프) → 웹 시세(티커) 대체 → 끝까지 실패 시 실패 이유 반환
  E. run_cycle 종단: v1/ticker + 호가 동시 실패에도 0원 확정 없이 확정 보류 스냅샷·MARK_MISSING_HOLD 6항목·브리핑·감사 통과
  F. 감사는 6항목이 빠진 missing_marks 스냅샷을 오류로 잡는다
"""
from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
FINALS = HERE.parent
sys.path.insert(0, str(FINALS))
sys.path.insert(0, str(HERE))

import core  # noqa: E402
from core import (Book, Ledger, QuoteBook, make_quote, iso_kst, to_kst, ts_ms,  # noqa: E402
                  snapshot_equity, snapshot_exit_cost, VALUATION_STATUS_OFFICIAL,
                  VALUATION_STATUS_PROVISIONAL_MARK_HOLD)
import audit as finals_audit  # noqa: E402
import engine as E  # noqa: E402
from test_claude_audit_5fixes_20261230 import (  # noqa: E402
    _fx_rows_for, _ledger, _run_cycle_locked_clock, CAND_X, T0)
from test_claude_reaudit_fix23_20261230 import TickerFailMD  # noqa: E402

FX = {"fx_krw": 1350.0, "source": "test", "fx_status": "FINAL"}
T1 = T0 + timedelta(hours=1)
ALERT_KEYS = ("venue", "coin", "qty", "ts_kst", "reason", "last_mark", "last_mark_ts_kst")


def _spot_book(qty: float = 10.0, px: float = 100.0, net: bool = True) -> Book:
    """업비트 KRW 100만원 + KRW-X qty개(체결가 px) 보유 Book."""
    b = Book(ledger=Ledger(None), fee_rates=E.fee_rates(E.load_config()),
             extra_rate=E.extra_rate(E.load_config()), net_liquidation=net)
    b.deposit("upbit", "KRW", 1_000_000.0, T0, reason="test")
    qs = QuoteBook()
    ms = ts_ms(T0)
    qs.put(make_quote("upbit", "KRW-X", "spot", [[px + 0.1, 1_000_000.0]], [[px, 1_000_000.0]], ms, ms, seq=1))
    b.spot_buy("upbit", "KRW-X", qty, qs, T0, FX, reason="ENTRY_SIGNAL", now_ms=ms)
    return b


class MissingMarkGuardCoreTest(unittest.TestCase):
    def test_a_missing_spot_mark_does_not_fall_back_to_zero_and_is_provisional(self):
        b = _spot_book()
        cash = b.asset_balance("upbit", "KRW")
        val = b.valuation({}, FX, now=T1, mark_failures={"upbit:X": {"reason": "TIMEOUT", "attempts": 3}})
        # 0원으로 '확정'하지 않는다 — 확정 보류 표시 + 주최자 보고 6항목
        self.assertTrue(val["valuation_provisional"])
        self.assertFalse(val["valuation_official"])
        self.assertEqual(val["valuation_status"], VALUATION_STATUS_PROVISIONAL_MARK_HOLD)
        self.assertEqual(len(val["missing_marks"]), 1)
        mm = val["missing_marks"][0]
        for k in ALERT_KEYS:
            self.assertIn(k, mm)
        self.assertEqual(mm["venue"], "upbit")
        self.assertEqual(mm["coin"], "X")
        self.assertAlmostEqual(mm["qty"], 10.0, places=9)
        self.assertEqual(mm["ts_kst"], iso_kst(T1))
        self.assertEqual(mm["ts_ms"], ts_ms(T1))
        self.assertEqual(mm["reason"], "TIMEOUT")
        self.assertEqual(mm["attempts"], 3)
        self.assertIsNone(mm["last_mark"], "참고 호가가 없으면 지어내지 않는다")
        self.assertIsNone(mm["last_mark_ts_kst"])
        # 참고 호가가 없으면 그 코인을 0원으로 확정해 넣지 않는다(금액에서 제외 + 잠정 표시)
        self.assertAlmostEqual(val["equity_krw"], cash, places=6)
        cd = [c for c in val["coins"] if c["coin"] == "X"][0]
        self.assertIsNone(cd["mark"])
        self.assertEqual(cd["mark_source"], "missing")
        self.assertEqual(cd["value_krw"], 0.0)
        # missing_marks 가 비면 확정(OFFICIAL) — 기존 반환 키는 그대로 있다
        ok = b.valuation({"upbit:X": 100.0}, FX, now=T1)
        self.assertEqual(ok["valuation_status"], VALUATION_STATUS_OFFICIAL)
        self.assertTrue(ok["valuation_official"])
        self.assertEqual(ok["missing_marks"], [])

    def test_b_reference_last_mark_is_reference_only_and_snapshot_flagged_provisional_audit_ok(self):
        b = _spot_book()
        ref = {"price": 120.0, "ts_ms": ts_ms(T0), "ts_kst": iso_kst(T0), "source": "upbit_orderbook"}
        b.valuation_context = {"reference_marks": {"upbit:X": ref},
                               "mark_failures": {"upbit:X": {"reason": "HTTP 500", "attempts": 4}},
                               "now": T1}
        row = b.snapshot("HOURLY", T1, {}, FX)
        # marks(확정 호가)에는 빠진 코인이 그대로 비어 있고, 참고 호가는 별도 필드에만 있다.
        self.assertNotIn("upbit:X", row["marks"])
        self.assertEqual(row["reference_marks"]["upbit:X"]["price"], 120.0)
        self.assertTrue(row["reference_marks"]["upbit:X"]["reference_only"])
        self.assertTrue(row["valuation_provisional"])
        self.assertFalse(row["valuation_official"])
        self.assertEqual(row["valuation_status"], VALUATION_STATUS_PROVISIONAL_MARK_HOLD)
        mm = row["missing_marks"][0]
        for k in ALERT_KEYS:
            self.assertIsNotNone(mm.get(k), k)
        self.assertEqual(mm["venue"], "upbit")
        self.assertEqual(mm["coin"], "X")
        self.assertAlmostEqual(mm["qty"], 10.0, places=9)
        self.assertEqual(mm["ts_kst"], iso_kst(T1))
        self.assertEqual(mm["reason"], "HTTP 500")
        self.assertEqual(mm["last_mark"], 120.0)
        self.assertEqual(mm["last_mark_ts_kst"], iso_kst(T0))
        # 잠정 평가금액은 참고 호가(120) 기준 — 0원도 아니고 확정도 아니다.
        fee = float(b.fee_rates["upbit"]) + float(b.extra_rate)
        cash = 1_000_000.0 - 10.0 * 100.1 - (10.0 * 100.1) * fee
        expected = cash + 10.0 * 120.0 * (1 - fee)
        self.assertAlmostEqual(row["equity_krw"], expected, places=4)
        # 감사 재계산: reference_marks 로 같은 금액을 재현하고 6항목을 검증한다.
        vk = core.snap_valuation_kwargs(row)
        self.assertEqual(snapshot_equity(row["balances"], row["marks"], FX["fx_krw"], **vk), row["equity_krw"])
        self.assertAlmostEqual(snapshot_exit_cost(row["balances"], row["marks"], FX["fx_krw"],
                                                  fee_rates=vk.get("fee_rates"), extra_rate=vk.get("extra_rate"),
                                                  reference_marks=vk.get("reference_marks")),
                               row["exit_cost_est_krw"], places=6)
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["missing_mark_snapshot_count"], 1)
        self.assertEqual(aud["missing_mark_snapshots"][0]["seq"], row["seq"])
        self.assertEqual(aud["missing_mark_snapshots"][0]["valuation_status"], VALUATION_STATUS_PROVISIONAL_MARK_HOLD)

    def test_c_normal_marks_identical_to_legacy_calculation_and_no_guard_fields(self):
        for net in (True, False):
            b = _spot_book(net=net)
            marks = {"upbit:X": 123.45}
            val = b.valuation(marks, FX)
            cash = 1_000_000.0 - 10.0 * 100.1 - (10.0 * 100.1) * (float(b.fee_rates["upbit"]) + float(b.extra_rate))
            rate = float(b.fee_rates["upbit"]) + float(b.extra_rate)
            gross = 10.0 * 123.45
            legacy = cash + (gross - gross * rate if net else gross)
            self.assertAlmostEqual(val["equity_krw"], legacy, places=6)
            self.assertEqual(val["valuation_status"], VALUATION_STATUS_OFFICIAL)
            self.assertTrue(val["valuation_official"])
            self.assertFalse(val["valuation_provisional"])
            self.assertEqual(val["missing_marks"], [])
            self.assertEqual(val["reference_marks"], {})
            cd = [c for c in val["coins"] if c["coin"] == "X"][0]
            self.assertEqual(cd["mark"], 123.45)
            self.assertEqual(cd["mark_source"], "mark")
            row = b.snapshot("HOURLY", T1, marks, FX)
            self.assertNotIn("valuation_provisional", row)
            self.assertNotIn("missing_marks", row)
            self.assertNotIn("valuation_official", row)
            self.assertNotIn("reference_marks", row)
            if net:
                self.assertEqual(row["valuation_basis"], "net_liquidation")
            else:
                self.assertNotIn("valuation_basis", row)
            self.assertEqual(row["marks"], marks)
            self.assertAlmostEqual(snapshot_equity(row["balances"], marks, FX["fx_krw"],
                                                   **core.snap_valuation_kwargs(row)),
                                   row["equity_krw"], places=6)
            self.assertTrue(finals_audit.audit_rows(b.ledger.rows)["ok"])


class _RetryMD:
    """호가 조회를 정해진 횟수만큼 실패시키는 최소 가짜 어댑터."""

    def __init__(self, fail_quote_times: int = 0, fail_ticker: bool = False):
        self.fail_quote_left = int(fail_quote_times)
        self.fail_ticker = bool(fail_ticker)
        self.quote_calls = 0
        self.ticker_calls = 0

    def upbit_quotes(self, markets):
        self.quote_calls += 1
        if self.fail_quote_left > 0:
            self.fail_quote_left -= 1
            raise RuntimeError("upbit orderbook HTTP 500")
        m = list(markets)[0]
        ms = ts_ms(T0)
        return {m: make_quote("upbit", m, "spot", [[100.1, 1000.0]], [[100.0, 1000.0]], ms, ms, seq=1)}

    def tickers(self, markets):
        self.ticker_calls += 1
        if self.fail_ticker:
            raise RuntimeError("upbit /v1/ticker HTTP 500")
        return {list(markets)[0]: {"market": list(markets)[0], "trade_price": 99.5}}

    def coinone_orderbook(self, symbol):
        self.quote_calls += 1
        if self.fail_quote_left > 0:
            self.fail_quote_left -= 1
            raise RuntimeError("coinone orderbook HTTP 500")
        ms = ts_ms(T0)
        return make_quote("coinone", "KRW-X", "spot", [[100.1, 1000.0]], [[100.0, 1000.0]], ms, ms, seq=1)

    def coinone_ticker(self, symbol):
        self.ticker_calls += 1
        if self.fail_ticker:
            raise RuntimeError("coinone ticker HTTP 500")
        return {"last": 99.25}


class MissingMarkRetryTest(unittest.TestCase):
    def test_d1_orderbook_retried_3_times_with_backoff_then_succeeds(self):
        md = _RetryMD(fail_quote_times=2)
        sleeps = []
        res = E._spot_mark_with_retry(md, "upbit", "KRW-X", attempts=3, backoff_s=0.2, sleep=sleeps.append)
        self.assertEqual(res["price"], 100.0)
        self.assertEqual(res["source"], "upbit_orderbook")
        self.assertEqual(res["attempts"], 3)
        self.assertEqual(md.quote_calls, 3)
        self.assertEqual(sleeps, [0.2, 0.4], "지수 백오프로 짧게 재시도한다")
        self.assertEqual(md.ticker_calls, 0)

    def test_d2_falls_back_to_web_ticker_quote_after_retries(self):
        md = _RetryMD(fail_quote_times=99)
        sleeps = []
        res = E._spot_mark_with_retry(md, "upbit", "KRW-X", attempts=3, backoff_s=0.2, sleep=sleeps.append)
        self.assertEqual(res["price"], 99.5)
        self.assertEqual(res["source"], "upbit_ticker_fallback")
        self.assertEqual(md.quote_calls, 3)
        self.assertEqual(md.ticker_calls, 1)
        self.assertEqual(sleeps, [0.2, 0.4], "시도 사이에서만 지수 백오프로 짧게 기다린다")
        # 이미 읽어 둔 티커 힌트가 있으면 다시 조회하지 않고 그 값을 대체 시세로 쓴다
        md2 = _RetryMD(fail_quote_times=99)
        res2 = E._spot_mark_with_retry(md2, "upbit", "KRW-X", attempts=3, backoff_s=0.0,
                                       ticker_hint=98.75, sleep=lambda s: None)
        self.assertEqual(res2["price"], 98.75)
        self.assertEqual(res2["source"], "upbit_ticker_fallback")
        self.assertEqual(md2.ticker_calls, 0)

    def test_d3_total_failure_returns_reason_not_zero_price(self):
        md = _RetryMD(fail_quote_times=99, fail_ticker=True)
        res = E._spot_mark_with_retry(md, "upbit", "KRW-X", attempts=3, backoff_s=0.0, sleep=lambda s: None)
        self.assertIsNone(res["price"])
        self.assertIsNone(res["source"])
        self.assertIn("orderbook HTTP 500", res["reason"])
        self.assertIn("TICKER_FALLBACK_FAILED", res["reason"])
        self.assertEqual(res["attempts"], 3 + E.MARK_TICKER_FALLBACK_ATTEMPTS)
        # 코인원도 같은 재시도·대체 경로를 쓴다
        md_c = _RetryMD(fail_quote_times=99)
        rc = E._spot_mark_with_retry(md_c, "coinone", "KRW-X", attempts=2, backoff_s=0.0, sleep=lambda s: None)
        self.assertEqual(rc["price"], 99.25)
        self.assertEqual(rc["source"], "coinone_ticker_fallback")


class MissingMarkEngineCycleTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def test_e_ticker_and_orderbook_fail_holds_valuation_with_6_field_alert(self):
        with tempfile.TemporaryDirectory() as d:
            md = TickerFailMD()
            md.fail_tickers = False
            md.rows = _fx_rows_for(T0)
            md.recv_ms = ts_ms(T0)
            md.quotes = {"KRW-X": ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0)}
            cfg = E.load_config()
            paths = E.round_paths(cfg, 1, d)
            self.assertEqual(_run_cycle_locked_clock(cfg, T0, d, md, candidates=[CAND_X]), 0)
            st0 = E.load_state(paths["state"])
            self.assertEqual(len(st0["spot_positions"]), 1)
            self.assertAlmostEqual(st0["last_marks"]["upbit:X"]["price"], 99.9, places=8)
            qty = float(st0["spot_positions"][0]["qty"])

            # 다음 회차: 업비트 v1/ticker(전역) + KRW-X 호가 단독 조회 모두 실패
            t1 = to_kst("2027-01-03T10:00:00+09:00")     # 매시 정각 스냅샷이 찍히는 회차
            md.fail_tickers = True
            md.fail_upbit_single.add("KRW-X")
            md.rows = _fx_rows_for(t1)
            md.recv_ms = ts_ms(t1)
            self.assertEqual(_run_cycle_locked_clock(cfg, t1, d, md, candidates=[]), 0)

            rows = _ledger(paths)
            ev = [r for r in rows if r.get("type") == "event" and r.get("event") == "MARK_MISSING_HOLD"]
            self.assertEqual(len(ev), 1, "호가 누락 알림은 회차당 1건")
            e = ev[0]
            for k in ALERT_KEYS:
                self.assertIsNotNone(e.get(k), f"주최자 보고 6항목 {k} 누락")
            self.assertEqual(e["venue"], "upbit")
            self.assertEqual(e["coin"], "X")
            self.assertAlmostEqual(e["qty"], qty, places=9)
            self.assertEqual(e["ts_kst"], iso_kst(t1))
            self.assertIn("quote fetch failed", e["reason"])
            self.assertIn("v1/ticker HTTP 500", e["reason"])
            self.assertAlmostEqual(e["last_mark"], 99.9, places=8)
            self.assertEqual(e["last_mark_ts_kst"], iso_kst(T0))

            hourly = [r for r in rows if r.get("type") == "snapshot" and r.get("snapshot_kind") == "HOURLY"
                      and r.get("ts_kst") == iso_kst(t1)]
            self.assertEqual(len(hourly), 1)
            h = hourly[0]
            self.assertTrue(h["valuation_provisional"])
            self.assertFalse(h["valuation_official"])
            self.assertEqual(h["valuation_status"], VALUATION_STATUS_PROVISIONAL_MARK_HOLD)
            self.assertNotIn("upbit:X", h["marks"], "못 읽은 호가를 확정 marks 로 넣지 않는다")
            self.assertAlmostEqual(h["reference_marks"]["upbit:X"]["price"], 99.9, places=8)
            self.assertTrue(h["reference_marks"]["upbit:X"]["reference_only"])
            self.assertEqual(len(h["missing_marks"]), 1)
            for k in ALERT_KEYS:
                self.assertIsNotNone(h["missing_marks"][0].get(k), f"스냅샷 missing_marks {k} 누락")
            # 0원 확정이 아니다: 참고 호가 99.9 기준 잠정 평가금액
            bal = h["balances"]["venues"]["upbit"]
            rate = float(E.fee_rates(cfg)["upbit"]) + float(E.extra_rate(cfg))
            expected = float(bal["KRW"]) + qty * 99.9 * (1 - rate)
            self.assertAlmostEqual(h["equity_krw"], expected, places=3)
            self.assertGreater(h["equity_krw"], float(bal["KRW"]) + qty * 99.9 * 0.9)

            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])
            self.assertGreaterEqual(aud["missing_mark_snapshot_count"], 1)

            st1 = E.load_state(paths["state"])
            self.assertFalse(st1["last_valuation"]["valuation_official"])
            self.assertEqual(st1["last_valuation"]["valuation_status"], VALUATION_STATUS_PROVISIONAL_MARK_HOLD)
            self.assertEqual(len(st1["last_valuation"]["missing_marks"]), 1)
            self.assertEqual(len(st1["mark_holds"]), 1)
            briefing = paths["briefing"].read_text(encoding="utf-8")
            self.assertIn("평가 확정 보류", briefing)
            self.assertIn("마지막 호가", briefing)

            # 다음 회차 복구: 호가·티커 정상 → 확정 평가·보류 해제
            t2 = t1 + timedelta(minutes=30)
            md.fail_tickers = False
            md.fail_upbit_single.discard("KRW-X")
            md.rows = _fx_rows_for(t2)
            md.recv_ms = ts_ms(t2)
            md.quotes = {"KRW-X": ([[101.0, 1_000_000]], [[100.5, 1_000_000]], 100.5)}
            self.assertEqual(_run_cycle_locked_clock(cfg, t2, d, md, candidates=[]), 0)
            st2 = E.load_state(paths["state"])
            self.assertTrue(st2["last_valuation"]["valuation_official"])
            self.assertEqual(st2["last_valuation"]["missing_marks"], [])
            self.assertEqual(st2["mark_holds"], [])
            self.assertAlmostEqual(st2["last_marks"]["upbit:X"]["price"], 100.5, places=8)
            aud2 = finals_audit.audit_rows(_ledger(paths))
            self.assertTrue(aud2["ok"], aud2["errors"])


class MissingMarkAuditTest(unittest.TestCase):
    def test_f_audit_rejects_missing_marks_snapshot_without_six_fields(self):
        b = _spot_book()
        ref = {"price": 120.0, "ts_ms": ts_ms(T0), "ts_kst": iso_kst(T0), "source": "upbit_orderbook"}
        b.valuation_context = {"reference_marks": {"upbit:X": ref}, "mark_failures": {"upbit:X": {"reason": "HTTP 500"}}}
        row = b.snapshot("HOURLY", T1, {}, FX)
        rows = copy.deepcopy(b.ledger.rows)
        self.assertTrue(finals_audit.audit_rows(rows)["ok"])
        # 실패 이유가 빠진 보고는 감사 오류로 잡는다
        for r in rows:
            if r.get("seq") == row["seq"]:
                r["missing_marks"][0]["reason"] = None
        aud = finals_audit.audit_rows(rows)
        self.assertFalse(aud["ok"])
        self.assertTrue(any("missing_marks" in e for e in aud["errors"]), aud["errors"])
        # 확정 보류 표시 없이 missing_marks 만 붙은 스냅샷도 오류
        rows2 = copy.deepcopy(b.ledger.rows)
        for r in rows2:
            if r.get("seq") == row["seq"]:
                r["valuation_provisional"] = False
        aud2 = finals_audit.audit_rows(rows2)
        self.assertFalse(aud2["ok"])
        self.assertTrue(any("확정 보류 표시가 없다" in e for e in aud2["errors"]), aud2["errors"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
