#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
2026-12-30 Claude 재감사 2·3번 수정 필수 회귀 시험 — 전부 실제 engine/core/audit 코드, 전부 run_cycle 종단 흐름.

Fix A (Claude item #2) — 라운드 종료 09:00 KST 에 정산되는 펀딩이 END 평가·09:30 회차에서 빠지던 문제
  a) 종료 시각(round_end_ms == 09:00 KST)까지 숏 보유 + 09:00 정산 줄(rate 0.001) 게시됨
     → END 스냅샷 평가금액에 반영(포지션 funding_usdt·equity 차액 1.2 USDT×환율) + 09:30 ENDED 회차에서 이중 부과 없음
  b) 09:00 시점에는 09:00 정산 줄이 아직 게시되지 않음 → (01:00, 09:00] 구간을 큐에 남기고 END 기록,
     09:30 회차에 줄이 올라오면 FUNDING_BACKFILL(open_remainder) 로 1회만 정산(이후 회차 이중 부과 없음, audit 통과)

Fix B (Claude item #3) — 업비트 전역 v1/ticker 예외로 run_cycle 이 선물 손절 확인 전에 중단되던 문제
  → BTC 숏 보유, +4% 로 SL 트리거, Upbit tickers() 예외: run_cycle 정상 종료(rc 0), 그 회차에 HARD_STOP 청산 완료,
     TICKER_FETCH_FAILED 기록·후보 스캔/신규 진입 생략·브리핑 정상·audit 통과, 다음 회차(복구)도 정상.
"""
from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
FINALS = HERE.parent
sys.path.insert(0, str(FINALS))
sys.path.insert(0, str(HERE))

import core  # noqa: E402
from core import iso_kst, to_kst, ts_ms, snapshot_equity  # noqa: E402
import audit as finals_audit  # noqa: E402
import engine as E  # noqa: E402
from test_claude_audit_5fixes_20261230 import (  # noqa: E402
    AuditFakeMD, _args, _fx_rows_for, _ledger, _perp_md_for, _run_cycle_locked_clock,
    _setup_perp_round, CAND_X, INST, T0,
)

KST_END = "2027-01-10T09:00:00+09:00"


def _fh(*rows):
    """(ISO 시각, rate) 목록 → OKX funding-rate-history 응답."""
    return [{"fundingTime": str(ts_ms(t)), "realizedRate": str(r)} for t, r in rows]


def _perp_candle(ts_ms_, px):
    return {"ts": int(ts_ms_), "o": px, "h": px, "l": px, "c": px, "confirm": True}


class TickerFailMD(AuditFakeMD):
    """Upbit 전역 v1/ticker(md.tickers)만 예외를 내는 가짜 어댑터."""

    def __init__(self):
        super().__init__()
        self.fail_tickers = True
        self.tickers_calls = 0

    def tickers(self, markets):
        self.tickers_calls += 1
        if self.fail_tickers:
            raise RuntimeError("upbit /v1/ticker HTTP 500 (test)")
        return super().tickers(markets)


class FixARoundEndFundingTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def _hold_short_into_end(self, d, md):
        """종료일 00:00 KRW-USDT 매수·전송 → 00:15 숏 0.012 BTC 진입, 02:00 회차에서 01:00 펀딩까지 정산."""
        t_start = to_kst("2027-01-10T00:00:00+09:00")
        cfg, paths, _fx0 = _setup_perp_round(d, md, t_start=t_start, contracts=120,
                                             ct_val=0.0001, entry=100000.0)
        t_01 = to_kst("2027-01-10T01:00:00+09:00")
        t_02 = to_kst("2027-01-10T02:00:00+09:00")
        _perp_md_for(md, t_02, 100000.0, [])
        md.funding_hist[INST] = _fh(("2027-01-09T17:00:00+09:00", 0.0002),
                                    ("2027-01-10T01:00:00+09:00", 0.0002))
        self.assertEqual(_run_cycle_locked_clock(cfg, t_02, d, md), 0)
        rows = _ledger(paths)
        fund = [r for r in rows if r.get("type") == "funding"]
        self.assertEqual(len(fund), 1)
        self.assertEqual(fund[0]["funding_time_ms"], ts_ms(t_01))
        self.assertAlmostEqual(fund[0]["amount_usdt"], 0.012 * 100000.0 * 0.0002, places=10)
        st = E.load_state(paths["state"])
        pos = st["book"]["positions"][f"okx:{INST}"]
        self.assertEqual(pos["last_funding_ms"], ts_ms(t_01))
        self.assertAlmostEqual(pos["size_coin"], 0.012, places=12)
        self.assertTrue(finals_audit.audit_rows(rows)["ok"])
        return cfg, paths

    def test_a1_funding_at_round_end_included_in_end_valuation_and_not_double_charged_at_0930(self):
        with tempfile.TemporaryDirectory() as d:
            md = AuditFakeMD()
            cfg, paths = self._hold_short_into_end(d, md)

            # 09:00 KST 정확히 = 라운드 종료(round_end_ms) — 09:00 정산 줄(0.001)이 게시되어 있다
            t_end = to_kst(KST_END)
            _perp_md_for(md, t_end, 100000.0, [_perp_candle(ts_ms(t_end), 100000.0)])
            md.funding_hist[INST] = _fh(("2027-01-09T17:00:00+09:00", 0.0002),
                                        ("2027-01-10T01:00:00+09:00", 0.0002),
                                        (KST_END, 0.001))
            self.assertEqual(_run_cycle_locked_clock(cfg, t_end, d, md), 0)
            rows = _ledger(paths)
            fund = [r for r in rows if r.get("type") == "funding"]
            self.assertEqual(len(fund), 2, "09:00(경계) 정산이 END 회차에서 반영돼야 한다")
            f0900 = fund[1]
            self.assertEqual(f0900["funding_time_ms"], ts_ms(KST_END))
            self.assertAlmostEqual(f0900["realized_rate"], 0.001)
            self.assertFalse(f0900.get("funding_backfill", False))
            self.assertAlmostEqual(f0900["notional_usd"] / f0900["mark_px"], 0.012, places=10)
            self.assertAlmostEqual(f0900["amount_usdt"], 0.012 * 100000.0 * 0.001, places=10)

            end_rows = [r for r in rows if r.get("type") == "snapshot" and r.get("snapshot_kind") == "END"]
            self.assertEqual(len(end_rows), 1)
            end = end_rows[0]
            self.assertLess(int(f0900["seq"]), int(end["seq"]), "09:00 펀딩 줄이 END 스냅샷보다 먼저다")
            # END 평가금액에 09:00 펀딩이 반영됐는지: END 잔고의 포지션 funding_usdt = 0.24(01:00) + 1.2(09:00)
            self.assertAlmostEqual(end["balances"]["positions"][f"okx:{INST}"]["funding_usdt"], 1.44, places=8)
            vk = core.snap_valuation_kwargs(end)
            eq_end = snapshot_equity(end["balances"], end["marks"], end["fx_krw"], **vk)
            self.assertAlmostEqual(eq_end, float(end["equity_krw"]), places=4)
            b_no0900 = copy.deepcopy(end["balances"])
            b_no0900["positions"][f"okx:{INST}"]["funding_usdt"] = 0.24
            eq_no0900 = snapshot_equity(b_no0900, end["marks"], end["fx_krw"], **vk)
            self.assertAlmostEqual(eq_end - eq_no0900, 1.2 * float(end["fx_krw"]), places=4,
                                   msg="END 순청산 평가금액이 09:00 펀딩 1.2 USDT × 환율 만큼 커야 한다")
            st = E.load_state(paths["state"])
            self.assertEqual(st["meta"]["status"], "ENDED")
            self.assertEqual(st.get("pending_funding_settlements") or [], [])
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])

            # 09:30 ENDED 회차: 같은 09:00 줄이 또 보여도 다시 부과하지 않는다
            t_30 = to_kst("2027-01-10T09:30:00+09:00")
            _perp_md_for(md, t_30, 100000.0, [_perp_candle(ts_ms(t_end), 100000.0)])
            md.funding_hist[INST] = _fh(("2027-01-09T17:00:00+09:00", 0.0002),
                                        ("2027-01-10T01:00:00+09:00", 0.0002),
                                        (KST_END, 0.001))
            self.assertEqual(_run_cycle_locked_clock(cfg, t_30, d, md), 0)
            rows2 = _ledger(paths)
            fund2 = [r for r in rows2 if r.get("type") == "funding"]
            self.assertEqual(len(fund2), 2, "09:30 회차가 09:00 펀딩을 두 번 부과하면 안 된다")
            self.assertEqual(len([r for r in rows2 if r.get("type") == "funding"
                                  and r["funding_time_ms"] == ts_ms(KST_END)]), 1)
            self.assertEqual(len([r for r in rows2 if r.get("snapshot_kind") == "END"]), 1)
            st2 = E.load_state(paths["state"])
            self.assertEqual(st2["meta"]["status"], "ENDED")
            self.assertEqual(st2.get("pending_funding_settlements") or [], [])
            self.assertAlmostEqual(st2["book"]["positions"][f"okx:{INST}"]["funding_usdt"], 1.44, places=8)
            aud2 = finals_audit.audit_rows(rows2)
            self.assertTrue(aud2["ok"], aud2["errors"])

    def test_a2_0900_row_unpublished_at_end_queued_then_backfilled_at_0930_without_double_charge(self):
        with tempfile.TemporaryDirectory() as d:
            md = AuditFakeMD()
            cfg, paths = self._hold_short_into_end(d, md)

            # 09:00 시점: 09:00 정산 줄이 아직 게시 전(01:00 줄까지만 응답)
            t_end = to_kst(KST_END)
            _perp_md_for(md, t_end, 100000.0, [])
            md.funding_hist[INST] = _fh(("2027-01-09T17:00:00+09:00", 0.0002),
                                        ("2027-01-10T01:00:00+09:00", 0.0002))
            self.assertEqual(_run_cycle_locked_clock(cfg, t_end, d, md), 0)
            rows = _ledger(paths)
            fund = [r for r in rows if r.get("type") == "funding"]
            self.assertEqual(len(fund), 1, "게시 전 09:00 줄은 지어내지 않는다")
            self.assertEqual(len([r for r in rows if r.get("snapshot_kind") == "END"]), 1)
            st = E.load_state(paths["state"])
            self.assertEqual(st["meta"]["status"], "ENDED")
            q = st.get("pending_funding_settlements") or []
            self.assertEqual(len(q), 1, "게시 전 09:00 정산 구간을 큐에 남겨야 한다")
            rec = q[0]
            self.assertEqual(rec["status"], "PENDING_FUNDING_BACKFILL")
            self.assertEqual(rec["from_ms"], ts_ms("2027-01-10T01:00:00+09:00"))
            self.assertEqual(rec["to_ms"], ts_ms(KST_END))
            self.assertEqual(rec["awaiting_funding_ms"], ts_ms(KST_END))
            self.assertAlmostEqual(rec["segments"][0]["qty_coin"], 0.012, places=12)
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])

            # 09:30 ENDED 회차: 09:00 정산 줄(0.001)이 드디어 게시 → backfill 1회
            t_30 = to_kst("2027-01-10T09:30:00+09:00")
            _perp_md_for(md, t_30, 100000.0, [_perp_candle(ts_ms(t_end), 100000.0)])
            md.funding_hist[INST] = _fh(("2027-01-09T17:00:00+09:00", 0.0002),
                                        ("2027-01-10T01:00:00+09:00", 0.0002),
                                        (KST_END, 0.001))
            self.assertEqual(_run_cycle_locked_clock(cfg, t_30, d, md), 0)
            rows2 = _ledger(paths)
            fund2 = [r for r in rows2 if r.get("type") == "funding"]
            self.assertEqual(len(fund2), 2)
            fb = fund2[1]
            self.assertTrue(fb.get("funding_backfill"))
            self.assertEqual(fb.get("funding_target"), "open_remainder")
            self.assertEqual(fb["funding_time_ms"], ts_ms(KST_END))
            self.assertAlmostEqual(fb["qty_coin"], 0.012, places=12)
            self.assertAlmostEqual(fb["amount_usdt"], 0.012 * 100000.0 * 0.001, places=10)
            st2 = E.load_state(paths["state"])
            self.assertEqual(st2.get("pending_funding_settlements") or [], [])
            self.assertAlmostEqual(st2["book"]["positions"][f"okx:{INST}"]["funding_usdt"], 1.44, places=8)
            self.assertTrue(finals_audit.audit_rows(rows2)["ok"], finals_audit.audit_rows(rows2)["errors"])

            # 09:45 한 번 더 — 같은 09:00 줄을 또 봐도 이중 부과·재큐 없음
            t_45 = to_kst("2027-01-10T09:45:00+09:00")
            _perp_md_for(md, t_45, 100000.0, [_perp_candle(ts_ms(t_end), 100000.0)])
            md.funding_hist[INST] = _fh(("2027-01-09T17:00:00+09:00", 0.0002),
                                        ("2027-01-10T01:00:00+09:00", 0.0002),
                                        (KST_END, 0.001))
            self.assertEqual(_run_cycle_locked_clock(cfg, t_45, d, md), 0)
            rows3 = _ledger(paths)
            self.assertEqual(len([r for r in rows3 if r.get("type") == "funding"]), 2)
            self.assertEqual(len([r for r in rows3 if r.get("snapshot_kind") == "END"]), 1)
            st3 = E.load_state(paths["state"])
            self.assertEqual(st3.get("pending_funding_settlements") or [], [])
            aud3 = finals_audit.audit_rows(rows3)
            self.assertTrue(aud3["ok"], aud3["errors"])


class FixBTickerFailureTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def test_b1_ticker_fetch_fails_sl_closes_short_in_same_cycle_and_no_new_entries(self):
        with tempfile.TemporaryDirectory() as d:
            md = TickerFailMD()
            cfg, paths, _ = _setup_perp_round(d, md, contracts=10)
            t1 = T0 + timedelta(minutes=30)
            c_ts = ts_ms(T0 + timedelta(minutes=20))
            # 숏 진입 100, 손절선 103.5 — 1분봉 종가 104 (+4%) → HARD_STOP
            candle = {"ts": c_ts, "o": 100.0, "h": 104.5, "l": 100.0, "c": 104.0, "confirm": True}
            _perp_md_for(md, t1, 104.0, [candle])
            # 후보가 넘어와도 ticker 실패 시 스캔·신규 진입은 건너뛴다
            calls = {"candidates": 0}

            def _bc(*a, **k):
                calls["candidates"] += 1
                return [copy.deepcopy(CAND_X)]

            E.set_order_clock(lambda: ts_ms(t1))
            with mock.patch.object(E.prelim, "build_candidates", side_effect=_bc):
                rc = E.run_cycle(cfg, _args(t1, d), md=md, now=t1)
            self.assertEqual(rc, 0, "v1/ticker 예외로 run_cycle 이 중단되면 안 된다")
            self.assertEqual(md.tickers_calls, 1)
            self.assertEqual(calls["candidates"], 0, "티커 실패 회차는 후보 스캔을 건너뛴다")

            rows = _ledger(paths)
            events = [r for r in rows if r.get("type") == "event" and r.get("event") == "TICKER_FETCH_FAILED"]
            self.assertEqual(len(events), 1)
            self.assertIn("v1/ticker", events[0]["detail"])
            closes = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "swap_close"]
            self.assertEqual(len(closes), 1, [r.get("note") for r in rows if r.get("type") == "trade"])
            c = closes[0]
            self.assertEqual(c["reason"], "HARD_STOP")
            self.assertTrue(c["closed"])
            self.assertEqual(c["symbol"], INST)
            self.assertLess(int(events[0]["seq"]), int(c["seq"]))
            # 신규 진입 없음(현물 매수·선물 진입 모두) — 셋업의 KRW-USDT 매수·선물 진입 2건이 전부다
            opens = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") in ("spot_buy", "swap_open")]
            self.assertEqual(len(opens), 2, "셋업 진입 외 신규 진입이 없어야 한다")
            self.assertEqual([r for r in opens if r.get("symbol") == "KRW-X"], [])
            self.assertEqual(len([r for r in opens if r.get("trade_kind") == "swap_open"]), 1)
            st = E.load_state(paths["state"])
            self.assertEqual(st["book"]["positions"], {})
            self.assertEqual(st["meta"]["runs"], 1)
            self.assertEqual(st["signal_state"].get("scan_skipped"), "TICKER_FETCH_FAILED")
            self.assertEqual(st["signal_state"].get("btc_regime"), "UNKNOWN")
            self.assertEqual(st["last_scan"], [])
            briefing = paths["briefing"].read_text(encoding="utf-8")
            self.assertIn("v1/ticker 조회 실패", briefing)
            self.assertIn("BTC 국면 UNKNOWN", briefing)
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])

            # 다음 회차: v1/ticker 복구 → 정상 스캔·기록(보유 포지션 없음), 상태 오류 없음
            md.fail_tickers = False
            t2 = t1 + timedelta(minutes=30)
            _perp_md_for(md, t2, 104.0, [])
            md.quotes = {"KRW-X": ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0)}
            rc2 = _run_cycle_locked_clock(cfg, t2, d, md, candidates=[])
            self.assertEqual(rc2, 0)
            rows2 = _ledger(paths)
            st2 = E.load_state(paths["state"])
            self.assertNotIn("scan_skipped", st2["signal_state"])
            self.assertNotEqual(st2["signal_state"].get("btc_regime"), "UNKNOWN")
            self.assertEqual(len([r for r in rows2 if r.get("event") == "TICKER_FETCH_FAILED"]), 1)
            aud2 = finals_audit.audit_rows(rows2)
            self.assertTrue(aud2["ok"], aud2["errors"])

    def test_b2_ticker_failure_still_runs_spot_exit_with_per_symbol_quote_fallback(self):
        """v1/ticker 예외여도 종목별 호가 조회(성공)로 현물 손절을 계속한다 — 지난 시세를 지어내지 않는다."""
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
            stop = float(st0["spot_positions"][0]["stop_price"])

            # 다음 회차: v1/ticker 예외 + KRW-X 최우선 매수호가가 손절선 아래(호가 조회는 성공)
            md.fail_tickers = True
            t1 = T0 + timedelta(minutes=30)
            md.rows = _fx_rows_for(t1)
            md.recv_ms = ts_ms(t1)
            drop = round(stop * 0.95, 4)
            md.quotes["KRW-X"] = ([[drop + 0.1, 1_000_000]], [[drop, 1_000_000]], drop)
            self.assertEqual(_run_cycle_locked_clock(cfg, t1, d, md, candidates=[CAND_X]), 0)
            rows1 = _ledger(paths)
            sells = [r for r in rows1 if r.get("type") == "trade" and r.get("trade_kind") == "spot_sell"]
            self.assertEqual(len(sells), 1, [r.get("reason") for r in rows1 if r.get("type") == "trade"])
            self.assertEqual(sells[0]["reason"], "HARD_STOP")
            self.assertEqual(sells[0]["fill_basis"], "snapshot_ticker")
            ev = [r for r in rows1 if r.get("event") == "TICKER_FETCH_FAILED"]
            self.assertEqual(len(ev), 1)
            self.assertLess(int(ev[0]["seq"]), int(sells[0]["seq"]))
            st1 = E.load_state(paths["state"])
            self.assertEqual(st1["spot_positions"], [])
            aud = finals_audit.audit_rows(rows1)
            self.assertTrue(aud["ok"], aud["errors"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
