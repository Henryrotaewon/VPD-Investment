#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
2026-12-30 Claude 교차 감사(1~5번) 수정 필수 회귀 시험 — 전부 실제 engine/core/audit 코드, 전부 run_cycle 종단 흐름.

1. 선물 SL/TP/트레일링 트리거가 run_cycle 에서 KeyError: 'trigger_kst' 없이 청산·기록되는지
   (+45초 후속 회차도 정상)
2. 중간 강제 종료·견제·중복 방지
   a) 원장 append 직후 state 저장 전 강제 종료 시뮬레이션 → 다음 회차가 원장으로 복구, 중복 체결 없음, audit 통과
   b) 2번째 종목 호가 조회가 예외로 실패해도 회차가 끝나고 1번째 매수가 state·원장에 남으며 다음 회차에 다시 사지 않음
   c) 겹치 실행(배타 잠금) — 잠금이 잡혀 있으면 아무것도 바꾸지 않고 깨끗이 끝남
3. 펀딩 backfill 경계 4+1 (a~e) — 정확한 수량 검증
   a) 펀딩 전 부분 청산 + 펀딩 조회 장애 중 잔여 전량 청산 → 그 펀딩 시각에 실제로 들고 있던 수량만 부과
   b) 펀딩 장애 중 부분 청산 + 같은 회차 1번째 조회 실패·2번째 조회 성공 → 남은 수량 두 번 부과 없음
   c) 조회는 성공했지만 최신 정산 줄이 아직 게시되지 않음 → 그 fundingTime 줄이 실제로 올 때까지 보류 유지
   d) 라운드 ENDED 이후에도 미정산 펀딩 구간을 계속 정산
   e) backfill 원장 줄 기록 직후 state 저장 전 강제 종료 → 복구 후 잔고·통계 반영, 두 번 정산 없음
4. 평가 순청산(원칙 6-2) + 선물 exit_cost_est_krw 원화 단위
   a) 현물 2종목: equity_krw = 현금 + Σ수량×매수호가×(1−수수료−추가비용), MDD 사슬·END 스냅샷도 같은 값
   b) 선물 exit_cost_est_krw = 코인수×표시가×(OKX 수수료+추가비용)×환율 (원화), USDT 원값 아님
5. 주문 시계가 실제 벽시계보다 몇 ms 뒤처져 생기는 QUOTE_TIMESTAMP_IN_FUTURE 제거
   a) 주문 직전 받은 실시간 호가(주문 시각 +30ms)가 통과
   b) 실제로 미래 시각(+500ms)으로 찍힌 호가는 계속 QUOTE_TIMESTAMP_IN_FUTURE 로 거절
"""
from __future__ import annotations

import copy
import fcntl
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
FINALS = HERE.parent
sys.path.insert(0, str(FINALS))
sys.path.insert(0, str(HERE))

import core  # noqa: E402
from core import (Book, Ledger, QuoteBook, Reject, make_quote, iso_kst, to_kst, ts_ms,  # noqa: E402
                  FX_FINAL, FX_PROVISIONAL, FX_PENDING_HOLD, snapshot_equity, snapshot_exit_cost)
import audit as finals_audit  # noqa: E402
import engine as E  # noqa: E402
from test_fx_5min_eval import CycleFakeMD, _rows  # noqa: E402

KST = timezone(timedelta(hours=9))
T0 = to_kst("2027-01-03T09:00:00+09:00")
MIN = 60_000
INST = "X-USDT-SWAP"

CAND_X = {"market": "KRW-X", "coin": "X", "score": 85.0, "vpd": 50, "wpi5": 30, "vwpi5": 10,
          "vol_ratio": 3.0, "chg24": 3.0, "rs_pct": 4.0, "spread_pct": 0.1,
          "book_impact_pct": 0.01, "passed": True, "rejects": []}
CAND_Y = dict(CAND_X, market="KRW-Y", coin="Y")


def _args(now, d, cfg_round=1):
    return type("A", (), {"as_of": iso_kst(now), "round": cfg_round, "state_dir": d,
                          "dry_run": False, "scan_only": False})()


def _ledger(paths):
    return Ledger(paths["ledger"]).load().rows


def _fx_rows_for(t: datetime, px: float = 1347.0):
    """t 시각 기준 직전 완료 1분봉(원래 분봉) 1개 — fx_previous_close(ref=ts_ms(t)) 가 FINAL 로 고른다."""
    bucket_start = t.replace(second=0, microsecond=0) - timedelta(minutes=1)
    return [{"candle_date_time_kst": bucket_start.strftime("%Y-%m-%dT%H:%M:%S"),
             "trade_price": px, "timestamp": ts_ms(bucket_start)}]


class AuditFakeMD(CycleFakeMD):
    """5종 감사 시험용 가짜 시세·환율·OKX 어댑터 (네트워크 없음)."""

    def __init__(self):
        super().__init__()
        self.mark_px = {}          # inst -> mark
        self.okx_books = {}        # inst -> (asks, bids)  lists of [px, size(coin)]
        self.funding_hist = {}     # inst -> list | None | list(call별 응답)
        self.candles = {}          # inst -> 1m candles
        self.tiers = {}
        self.swaps = {}
        self.okx_tickers = {}
        self.oi = {}
        self.fail_upbit_single = set()      # 이 시장을 단독 조회할 때만 예외
        self.fail_upbit_single_left = {}    # 시장 -> 남은 실패 횟수
        self.live_ts_fn = None              # callable() -> (ts_ms, recv_ms)  (감사 5번)
        self.upbit_calls = []
        self.okx_funding_calls = 0

    # --- Upbit ---
    def upbit_quotes(self, markets):
        markets = list(markets)
        self.upbit_calls.append(markets)
        if len(markets) == 1 and markets[0] in self.fail_upbit_single:
            left = self.fail_upbit_single_left.get(markets[0])
            if left is None or left > 0:
                if left is not None:
                    self.fail_upbit_single_left[markets[0]] = left - 1
                raise RuntimeError(f"upbit quote fetch failed for {markets[0]} (test)")
        out = {}
        for m in markets:
            if m not in self.quotes:
                continue
            asks, bids, px = self.quotes[m]
            now_ms = int(self.recv_ms)
            ts, recv = now_ms, now_ms
            if self.live_ts_fn is not None:
                ts, recv = self.live_ts_fn()
            out[m] = make_quote("upbit", m, "spot", asks, bids, ts, recv, seq=now_ms)
        return out

    # --- OKX ---
    def okx_quote(self, inst, recv_ms=None, depth=20, ct_val=None):
        if inst not in self.okx_books:
            return None
        asks, bids = self.okx_books[inst]
        now_ms = int(self.recv_ms)
        return make_quote("okx", inst, "swap", asks, bids, now_ms, now_ms, seq=now_ms)

    def okx_mark_price(self, inst):
        return self.mark_px.get(inst)

    def okx_funding_history(self, inst, limit=100):
        self.okx_funding_calls += 1
        h = self.funding_hist.get(inst, [])
        if isinstance(h, list) and h and isinstance(h[0], (list, type(None))):
            # call 별 응답 시퀀스 (리스트의 첫 원소가 리스트/None 이면 시퀀스로 본다)
            nxt = h.pop(0) if len(h) > 1 else h[0]
            return nxt
        return h

    def okx_candles(self, inst, bar="1m", limit=300):
        return self.candles.get(inst, [])

    def okx_tier_for(self, inst, contracts, checked_ms=None):
        fam = inst[:-5] if inst.endswith("-SWAP") else inst
        rows = self.tiers.get(fam)
        if not rows:
            return None
        return dict(rows[0], checked_ms=checked_ms or ts_ms(T0))

    def okx_swaps(self):
        return self.swaps

    def okx_swap_tickers(self):
        return self.okx_tickers

    def okx_open_interest(self):
        return self.oi


def _fx0(md, t: datetime, px: float = 1347.0):
    md.rows = _fx_rows_for(t, px)
    md.recv_ms = ts_ms(t)
    fx = E.get_fx(md, {"last_fx": None}, t)
    assert fx is not None and fx["fx_status"] == FX_FINAL, fx
    return fx


def _perp_spec(ct_val=1.0, lot=1.0):
    return {"ct_val": float(ct_val), "lot_sz": float(lot), "min_sz": 0.0, "mmr": 0.01,
            "max_lever": 50.0, "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}


def _setup_perp_round(d, md, t_start: datetime = None, contracts=10, ct_val=1.0, entry=100.0,
                      side="short", usdt_buy=800.0):
    """open_round + 업비트 KRW-USDT 실제 매수·OKX 15분 잠금 전송·도착 + 선물 포지션 1개(손절선 3.5%).

    총 평가금액을 500만원 근처로 유지해(수익률 락 +15%/+22% 미발동) run_cycle 이 포지션을 정상 관리하게 한다.
    t_entry = t_start + 15분(전송 도착 뒤 선물 진입 시각).
    """
    cfg = E.load_config()
    paths = E.round_paths(cfg, 1, d)
    t_start = t_start or T0
    fx0 = _fx0(md, t_start)
    state, book, ledger = E.open_round(cfg, 1, paths, t_start, fx0)
    # 업비트 KRW-USDT 매수(수수료 0.05% + 추가 0.05%) → TRC-20 15분 잠금 전송 → 도착 정산
    qs_u = QuoteBook()
    qs_u.put(make_quote("upbit", "KRW-USDT", "spot", [[1347.0, 10_000_000]], [[1346.0, 10_000_000]],
                        ts_ms(t_start), ts_ms(t_start), seq=1))
    book.spot_buy("upbit", "KRW-USDT", usdt_buy, qs_u, t_start, fx0, reason="PERP_FUNDING",
                  now_ms=ts_ms(t_start))
    tx = cfg.get("transfers") or {}
    fee = float(tx.get("withdrawal_fee_usdt") or 0.0)
    book.transfer("upbit", "okx", "USDT", round(usdt_buy - fee, 12), fee,
                  float(tx.get("lock_minutes", 15.0)), t_start)
    t_entry = t_start + timedelta(minutes=15)
    book.settle_transfers(t_entry)
    qs = QuoteBook()
    qs.put(make_quote("okx", INST, "swap", [[entry + 0.1, 100000]], [[entry, 100000]],
                      ts_ms(t_entry), ts_ms(t_entry), seq=2))
    book.swap_open("okx", INST, side, contracts, 2.0, qs, t_entry, fx0,
                   spec=_perp_spec(ct_val=ct_val), now_ms=ts_ms(t_entry))
    pos = book.state["positions"][f"okx:{INST}"]
    hs = float(cfg["perp"]["hard_stop_pct"]) / 100.0
    pos["stop_px_usdt"] = round(entry * (1.0 + hs), 10) if side == "short" else round(entry * (1.0 - hs), 10)
    pos["extreme_px_usdt"] = entry
    state["meta"]["last_run_kst"] = iso_kst(t_entry)
    E.save_state(paths, state)
    return cfg, paths, fx0


def _perp_md_for(md, t: datetime, mark: float, candles=None):
    """t 시각 회차용 md 상태: FX 원래 분봉(그 분), OKX 마크·호가·캔들."""
    md.rows = _fx_rows_for(t)
    md.recv_ms = ts_ms(t)
    md.mark_px[INST] = mark
    md.okx_books[INST] = ([[mark + 0.1, 100000]], [[mark, 100000]])
    md.candles[INST] = list(candles or [])
    md.funding_hist[INST] = []
    md.swaps = {}
    md.okx_tickers = {}
    md.oi = {}


def _run_cycle_locked_clock(cfg, t, d, md, candidates=None):
    E.set_order_clock(lambda: ts_ms(t))
    with mock.patch.object(E.prelim, "build_candidates",
                           side_effect=lambda *a, **k: [copy.deepcopy(c) for c in (candidates or [])]):
        return E.run_cycle(cfg, _args(t, d), md=md, now=t)


# ==========================================================================
# 1. 선물 SL / TP / 트레일링 — KeyError: 'trigger_kst' 제거
# ==========================================================================
class Bug1PerpIntrabarTriggerTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def test_1a_perp_sl_plus4pct_short_closes_across_run_cycle_and_next_cycle_clean(self):
        with tempfile.TemporaryDirectory() as d:
            md = AuditFakeMD()
            cfg, paths, _ = _setup_perp_round(d, md, contracts=10)
            t1 = T0 + timedelta(minutes=30)
            c_ts = ts_ms(T0 + timedelta(minutes=20))     # (진입 09:15, 09:30] 안의 확정 1분봉
            # 숏 진입 100, 손절선 103.5 — 1분봉 종가 104 (+4%) → HARD_STOP
            candle = {"ts": c_ts, "o": 100.0, "h": 104.5, "l": 100.0, "c": 104.0, "confirm": True}
            _perp_md_for(md, t1, 104.0, [candle])
            rc = _run_cycle_locked_clock(cfg, t1, d, md)
            self.assertEqual(rc, 0)
            rows = _ledger(paths)
            closes = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "swap_close"]
            self.assertEqual(len(closes), 1, [r.get("note") for r in rows if r.get("type") == "trade"])
            r = closes[0]
            self.assertEqual(r["reason"], "HARD_STOP")
            self.assertTrue(r["closed"])
            self.assertEqual(r["trigger_kst"], iso_kst(datetime.fromtimestamp(c_ts / 1000.0, KST)))
            self.assertEqual(r["fill_basis"], "minute_close")
            self.assertTrue(r["intrabar"])
            self.assertEqual(r["trigger_ms"], c_ts)
            st = E.load_state(paths["state"])
            self.assertEqual(st["book"]["positions"], {})
            self.assertTrue(finals_audit.audit_rows(rows)["ok"])

            # 후속 회차가 같은 회차 이어서 와도 깨지지 않는다 (같은 1분봉 창 무한 재트리거 방지 포함)
            t2 = t1 + timedelta(minutes=30)
            _perp_md_for(md, t2, 104.0, [])
            rc2 = _run_cycle_locked_clock(cfg, t2, d, md)
            self.assertEqual(rc2, 0)
            rows2 = _ledger(paths)
            self.assertEqual(rows2[:len(rows)], rows)
            self.assertTrue(finals_audit.audit_rows(rows2)["ok"])

    def test_1b_perp_tp_minus12pct_short_partial_then_closes_across_run_cycle(self):
        with tempfile.TemporaryDirectory() as d:
            md = AuditFakeMD()
            cfg, paths, _ = _setup_perp_round(d, md, contracts=10)
            t1 = T0 + timedelta(minutes=30)
            c_ts = ts_ms(T0 + timedelta(minutes=20))
            # 숏 진입 100, TP1 목표 89 (-11%) — 1분봉 저가 88 (-12%) → TAKE_PROFIT_1 50% 부분 청산
            candle = {"ts": c_ts, "o": 100.0, "h": 100.5, "l": 88.0, "c": 89.0, "confirm": True}
            _perp_md_for(md, t1, 89.0, [candle])
            rc = _run_cycle_locked_clock(cfg, t1, d, md)
            self.assertEqual(rc, 0)
            rows = _ledger(paths)
            closes = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "swap_close"]
            self.assertEqual(len(closes), 1)
            r1 = closes[0]
            self.assertEqual(r1["reason"], "TAKE_PROFIT_1")
            self.assertFalse(r1["closed"])
            self.assertAlmostEqual(r1["contracts"], 5.0)
            self.assertEqual(r1["trigger_kst"], iso_kst(datetime.fromtimestamp(c_ts / 1000.0, KST)))
            self.assertEqual(r1["fill_basis"], "tp1_target")
            st = E.load_state(paths["state"])
            pos = st["book"]["positions"][f"okx:{INST}"]
            self.assertAlmostEqual(pos["contracts"], 5.0)
            self.assertTrue(pos["tp1_done"])
            # 트레일링 손절선: 극단가 88 × 1.025 = 90.2
            self.assertAlmostEqual(pos["stop_px_usdt"], round(88.0 * 1.025, 10), places=8)
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])

            # 다음 회차: 가격이 트레일링 손절선(90.2) 위로 반등(종가 92) → 남은 5계약 TRAIL_STOP 전량 청산
            t2 = t1 + timedelta(minutes=30)
            c2_ts = ts_ms(T0 + timedelta(minutes=40))
            candle2 = {"ts": c2_ts, "o": 91.0, "h": 92.5, "l": 91.0, "c": 92.0, "confirm": True}
            _perp_md_for(md, t2, 92.0, [candle2])
            rc2 = _run_cycle_locked_clock(cfg, t2, d, md)
            self.assertEqual(rc2, 0)
            rows2 = _ledger(paths)
            closes2 = [r for r in rows2 if r.get("type") == "trade" and r.get("trade_kind") == "swap_close"]
            self.assertEqual(len(closes2), 2)
            r2 = closes2[1]
            self.assertEqual(r2["reason"], "TRAIL_STOP")
            self.assertTrue(r2["closed"])
            self.assertAlmostEqual(r2["contracts"], 5.0)
            self.assertEqual(r2["trigger_kst"], iso_kst(datetime.fromtimestamp(c2_ts / 1000.0, KST)))
            st2 = E.load_state(paths["state"])
            self.assertEqual(st2["book"]["positions"], {})
            aud2 = finals_audit.audit_rows(rows2)
            self.assertTrue(aud2["ok"], aud2["errors"])

            # 후속 회차 정상
            t3 = t2 + timedelta(minutes=30)
            _perp_md_for(md, t3, 92.0, [])
            self.assertEqual(_run_cycle_locked_clock(cfg, t3, d, md), 0)

    def test_1c_perp_trailing_stop_closes_across_run_cycle(self):
        with tempfile.TemporaryDirectory() as d:
            md = AuditFakeMD()
            cfg, paths, _ = _setup_perp_round(d, md, contracts=10)
            # 1회차: 저가 92 (수익 8% ≥ trail_start 7%) → 극단가 92, 트레일 손절선 92×1.025=94.3 (트리거 없음)
            t1 = T0 + timedelta(minutes=30)
            c1_ts = ts_ms(T0 + timedelta(minutes=20))
            candle1 = {"ts": c1_ts, "o": 100.0, "h": 100.5, "l": 92.0, "c": 92.0, "confirm": True}
            _perp_md_for(md, t1, 92.0, [candle1])
            rc1 = _run_cycle_locked_clock(cfg, t1, d, md)
            self.assertEqual(rc1, 0)
            st1 = E.load_state(paths["state"])
            pos = st1["book"]["positions"][f"okx:{INST}"]
            self.assertAlmostEqual(pos["extreme_px_usdt"], 92.0)
            self.assertAlmostEqual(pos["stop_px_usdt"], round(92.0 * 1.025, 10), places=8)
            self.assertEqual([r for r in _ledger(paths) if r.get("trade_kind") == "swap_close"], [])
            # 2회차: 종가 95 ≥ 94.3 → TRAIL_STOP
            t2 = t1 + timedelta(minutes=30)
            c2_ts = ts_ms(T0 + timedelta(minutes=40))
            candle2 = {"ts": c2_ts, "o": 93.0, "h": 96.0, "l": 93.0, "c": 95.0, "confirm": True}
            _perp_md_for(md, t2, 95.0, [candle2])
            rc2 = _run_cycle_locked_clock(cfg, t2, d, md)
            self.assertEqual(rc2, 0)
            rows2 = _ledger(paths)
            closes = [r for r in rows2 if r.get("type") == "trade" and r.get("trade_kind") == "swap_close"]
            self.assertEqual(len(closes), 1)
            self.assertEqual(closes[0]["reason"], "TRAIL_STOP")
            self.assertTrue(closes[0]["closed"])
            self.assertEqual(closes[0]["trigger_kst"], iso_kst(datetime.fromtimestamp(c2_ts / 1000.0, KST)))
            st2 = E.load_state(paths["state"])
            self.assertEqual(st2["book"]["positions"], {})
            self.assertTrue(finals_audit.audit_rows(rows2)["ok"])


# ==========================================================================
# 2. 중간 강제 종료·견제·중복 방지 (2a 원장-상태 정합 복구 / 2b 호가 격리 / 2c 잠금)
# ==========================================================================
class Bug2CrashIsolationLockTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def _spot_md(self, t, quotes):
        md = AuditFakeMD()
        md.rows = _fx_rows_for(t)
        md.recv_ms = ts_ms(t)
        md.quotes = quotes
        return md

    def test_2b_second_symbol_quote_fetch_raises_cycle_completes_no_double_buy(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = E.load_config()
            paths = E.round_paths(cfg, 1, d)
            t0 = T0
            md = self._spot_md(t0, {"KRW-X": ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0),
                                    "KRW-Y": ([[200.0, 1_000_000]], [[199.8, 1_000_000]], 200.0)})
            # Y 는 진입 직전 단독 호가 재조회에서 계속 예외로 실패한다 (필터 단계 일괄 호가는 성공)
            md.fail_upbit_single = {"KRW-Y"}
            rc = _run_cycle_locked_clock(cfg, t0, d, md, candidates=[CAND_X, CAND_Y])
            self.assertEqual(rc, 0)
            rows = _ledger(paths)
            trades = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "spot_buy"]
            self.assertEqual([r["symbol"] for r in trades], ["KRW-X"], "X 매수 성공, Y 는 호가 조회 실패로 건너뜀")
            st = E.load_state(paths["state"])
            self.assertEqual([p["market"] for p in st["spot_positions"]], ["KRW-X"])
            self.assertGreater(st["spot_positions"][0]["qty"], 0)
            # 실패 사유·종목이 원장 이벤트로 남는다
            ev = [r for r in rows if r.get("type") == "event"]
            self.assertTrue(any(r.get("event") == "QUOTE_FETCH_FAILED" and "KRW-Y" in str(r.get("detail"))
                                for r in ev), [r.get("event") for r in ev])
            self.assertTrue(any(r.get("event") == "ENTRY_REJECTED" and "KRW-Y" in str(r.get("detail"))
                                and "NO_QUOTE" in str(r.get("detail")) for r in ev))
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])

            # 다음 회차: X 를 다시 사지 않는다 (보유 중). Y 는 이번엔 호가가 와서 새로 산다.
            t1 = t0 + timedelta(minutes=30)
            md.fail_upbit_single = set()
            md.rows = _fx_rows_for(t1)
            md.recv_ms = ts_ms(t1)
            rc2 = _run_cycle_locked_clock(cfg, t1, d, md, candidates=[CAND_X, CAND_Y])
            self.assertEqual(rc2, 0)
            rows2 = _ledger(paths)
            buys_x = [r for r in rows2 if r.get("trade_kind") == "spot_buy" and r.get("symbol") == "KRW-X"]
            self.assertEqual(len(buys_x), 1, "1번째 종목을 다음 회차에 다시 사지 않아야 한다")
            buys_y = [r for r in rows2 if r.get("trade_kind") == "spot_buy" and r.get("symbol") == "KRW-Y"]
            self.assertEqual(len(buys_y), 1)
            st2 = E.load_state(paths["state"])
            self.assertEqual(sorted(p["market"] for p in st2["spot_positions"]), ["KRW-X", "KRW-Y"])
            aud2 = finals_audit.audit_rows(rows2)
            self.assertTrue(aud2["ok"], aud2["errors"])

    def test_2a_hard_crash_after_ledger_append_before_state_save_recovers_from_ledger(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = E.load_config()
            paths = E.round_paths(cfg, 1, d)
            t0 = T0
            md = self._spot_md(t0, {"KRW-X": ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0),
                                    "KRW-Y": ([[200.0, 1_000_000]], [[199.8, 1_000_000]], 200.0)})
            self.assertEqual(_run_cycle_locked_clock(cfg, t0, d, md, candidates=[CAND_X]), 0)
            state_after_cycle1 = paths["state"].read_text(encoding="utf-8")

            # 2회차(09:30): Y 매수. 원장 줄이 append 된 직후 · state 저장 전에 강제 종료됐다고 가정한다.
            t1 = t0 + timedelta(minutes=30)
            md.rows = _fx_rows_for(t1)
            md.recv_ms = ts_ms(t1)
            self.assertEqual(_run_cycle_locked_clock(cfg, t1, d, md, candidates=[CAND_Y]), 0)
            rows_after_2 = _ledger(paths)
            buy_y = [r for r in rows_after_2 if r.get("trade_kind") == "spot_buy" and r.get("symbol") == "KRW-Y"]
            self.assertEqual(len(buy_y), 1)
            crash_seq = int(buy_y[0]["seq"])
            # state.json 을 1회차 종료 시점으로 되돌리고, 원장은 방금 append 된 그 줄까지만 남긴다
            paths["state"].write_text(state_after_cycle1, encoding="utf-8")
            lines = paths["ledger"].read_text(encoding="utf-8").splitlines(keepends=True)
            paths["ledger"].write_text("".join(lines[:crash_seq]), encoding="utf-8")
            self.assertEqual(int(E.load_state(paths["state"])["meta"].get("last_applied_seq", 0)) < crash_seq, True)

            # 3회차(10:00): 원장으로 복구 → Y 는 이미 보유로 보여 다시 사지 않고, 잔고·통계·MDD 사슬이 원장과 맞는다
            t2 = t1 + timedelta(minutes=30)
            md.rows = _fx_rows_for(t2)
            md.recv_ms = ts_ms(t2)
            rc3 = _run_cycle_locked_clock(cfg, t2, d, md, candidates=[CAND_Y])
            self.assertEqual(rc3, 0)
            rows3 = _ledger(paths)
            buys_y3 = [r for r in rows3 if r.get("trade_kind") == "spot_buy" and r.get("symbol") == "KRW-Y"]
            self.assertEqual(len(buys_y3), 1, "복구 뒤 같은 종목을 다시 사면 안 된다")
            st3 = E.load_state(paths["state"])
            self.assertEqual(sorted(p["market"] for p in st3["spot_positions"]), ["KRW-X", "KRW-Y"])
            y_pos = [p for p in st3["spot_positions"] if p["market"] == "KRW-Y"][0]
            self.assertAlmostEqual(y_pos["qty"], float(buy_y[0]["qty"]), places=12)
            self.assertAlmostEqual(y_pos["cost_krw"], float(buy_y[0]["total_cost"]), places=4)
            # 원장 잔고와 state 잔고 일치
            last_bal = [r for r in rows3 if isinstance(r.get("balances_after"), dict)][-1]["balances_after"]
            self.assertEqual(st3["book"]["venues"]["upbit"]["coins"], last_bal["venues"]["upbit"]["coins"])
            self.assertEqual(st3["meta"]["last_applied_seq"], rows3[-1]["seq"])
            self.assertEqual(st3["meta"]["last_applied_hash"], rows3[-1]["hash"])
            aud3 = finals_audit.audit_rows(rows3)
            self.assertTrue(aud3["ok"], aud3["errors"])

    def test_2c_overlapping_run_cycle_lock_refuses_cleanly_without_changes(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = E.load_config()
            paths = E.round_paths(cfg, 1, d)
            t0 = T0
            md = self._spot_md(t0, {"KRW-X": ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0)})
            self.assertEqual(_run_cycle_locked_clock(cfg, t0, d, md, candidates=[CAND_X]), 0)
            ledger_before = paths["ledger"].read_bytes()
            state_before = paths["state"].read_bytes()
            n_rows = len(_ledger(paths))

            lock_path = paths["dir"] / ".run_cycle.lock"
            fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                t1 = t0 + timedelta(minutes=30)
                md.rows = _fx_rows_for(t1)
                md.recv_ms = ts_ms(t1)
                E.set_order_clock(lambda: ts_ms(t1))
                with mock.patch.object(E.prelim, "build_candidates",
                                       side_effect=lambda *a, **k: [copy.deepcopy(CAND_Y)]):
                    rc = E.run_cycle(cfg, _args(t1, d), md=md, now=t1)
                self.assertEqual(rc, 0, "잠금이 잡혀 있으면 조용히 건너뛴다")
                self.assertEqual(paths["ledger"].read_bytes(), ledger_before)
                self.assertEqual(paths["state"].read_bytes(), state_before)
                self.assertEqual(len(_ledger(paths)), n_rows)
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)

            # 잠금이 풀리면 다음 회차는 정상 실행된다
            t2 = t0 + timedelta(minutes=60)
            md.rows = _fx_rows_for(t2)
            md.recv_ms = ts_ms(t2)
            rc2 = _run_cycle_locked_clock(cfg, t2, d, md, candidates=[CAND_Y])
            self.assertEqual(rc2, 0)
            self.assertGreater(len(_ledger(paths)), n_rows)
            self.assertTrue(finals_audit.audit_rows(_ledger(paths))["ok"])


# ==========================================================================
# 3. 펀딩 backfill 경계 (a~e) — 정확한 수량 검증
# ==========================================================================
FT = ts_ms("2027-01-03T17:00:00+09:00")          # 09:00 개시 → 8시간 뒤 17:00 KST 펀딩 정산
T_CLOSE_OUT = to_kst("2027-01-03T17:01:00+09:00")
T_RECOVER = to_kst("2027-01-03T17:06:00+09:00")
RATE = 0.0001
PX_FT = 100000.0


def _hist(rate=RATE, extra_times=()):
    """히스토리 응답: 09:00(개시 시각 이전 정산 줄 — 구간 확인용) + 17:00(FT) + 추가 시각들."""
    out = [{"fundingTime": str(ts_ms(T0)), "realizedRate": "0.0003"}]
    if rate is not None:
        out.append({"fundingTime": str(FT), "realizedRate": str(rate)})
    for ft, r in extra_times:
        out.append({"fundingTime": str(ft), "realizedRate": str(r)})
    return out


def _ft_candle(px=PX_FT):
    return [{"ts": FT, "o": px, "h": px, "l": px, "c": px, "confirm": True}]


class Bug3FundingEdgeCasesTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def test_3a_partial_close_before_funding_then_full_close_during_outage_charges_held_qty_only(self):
        """0.012 BTC 보유 → 15:00 부분 청산(0.006 팔림·0.006 남음) → 17:30 장애 중 잔여 전량 청산.
        17:00 펀딩은 그 시각 실제 보유 수량 0.006 만 부과돼야 한다(0.012 아님)."""
        with tempfile.TemporaryDirectory() as d:
            md = AuditFakeMD()
            cfg, paths, _ = _setup_perp_round(d, md, contracts=120, ct_val=0.0001, entry=100000.0)
            # 15:00 (펀딩 전): 펀딩 조회는 성공([]) — 1분봉 저가 88000 → TP1 트리거로 50%(60계약=0.006) 부분 청산
            t_partial = to_kst("2027-01-03T15:00:00+09:00")
            c_ts = ts_ms(t_partial - timedelta(minutes=5))
            candle = {"ts": c_ts, "o": 100000.0, "h": 100200.0, "l": 88000.0, "c": 89000.0, "confirm": True}
            _perp_md_for(md, t_partial, 89000.0, [candle])
            md.funding_hist[INST] = []
            self.assertEqual(_run_cycle_locked_clock(cfg, t_partial, d, md), 0)
            rows1 = _ledger(paths)
            partial = [r for r in rows1 if r.get("trade_kind") == "swap_close"]
            self.assertEqual(len(partial), 1)
            self.assertEqual(partial[0]["reason"], "TAKE_PROFIT_1")
            self.assertFalse(partial[0]["closed"])
            self.assertAlmostEqual(partial[0]["qty"], 0.006, places=12)
            st1 = E.load_state(paths["state"])
            rec = st1["pending_funding_settlements"][0]
            self.assertEqual(len(rec["segments"]), 1)
            self.assertAlmostEqual(rec["segments"][0]["qty_coin"], 0.012, places=12)
            pos = st1["book"]["positions"][f"okx:{INST}"]
            self.assertAlmostEqual(pos["size_coin"], 0.006, places=12)

            # 17:30: 펀딩 조회 장애(None) — 시세 91000 이 트레일링 손절선(88000*1.025=90200) 위 → 잔여 60계약(0.006) 청산
            t_full = to_kst("2027-01-03T17:30:00+09:00")
            _perp_md_for(md, t_full, 91000.0, [])
            md.funding_hist[INST] = None
            self.assertEqual(_run_cycle_locked_clock(cfg, t_full, d, md), 0)
            rows2 = _ledger(paths)
            closes = [r for r in rows2 if r.get("trade_kind") == "swap_close"]
            self.assertEqual(len(closes), 2)
            self.assertTrue(closes[1]["closed"])
            self.assertAlmostEqual(closes[1]["qty"], 0.006, places=12)
            st2 = E.load_state(paths["state"])
            self.assertEqual(st2["book"]["positions"], {})
            rec2 = st2["pending_funding_settlements"][0]
            self.assertEqual(len(rec2["segments"]), 2, "청산 이벤트마다 조각을 따로 기록해야 한다")
            self.assertAlmostEqual(rec2["segments"][0]["qty_coin"], 0.012, places=12)   # (09:00, 15:00]
            self.assertAlmostEqual(rec2["segments"][1]["qty_coin"], 0.006, places=12)   # (15:00, 17:30]
            self.assertAlmostEqual(rec2["segments"][1]["from_ms"], ts_ms(t_partial), places=0)
            self.assertEqual([r for r in rows2 if r.get("type") == "funding"], [])

            # 17:40: 조회 복구 → 17:00 펀딩은 0.006 × 100000 × 0.0001 = +0.06 USDT 만
            t_rec = to_kst("2027-01-03T17:40:00+09:00")
            _perp_md_for(md, t_rec, 91000.0, _ft_candle())
            md.funding_hist[INST] = _hist()
            usdt_before = float(st2["book"]["venues"]["okx"]["USDT"])
            self.assertEqual(_run_cycle_locked_clock(cfg, t_rec, d, md), 0)
            rows3 = _ledger(paths)
            fund = [r for r in rows3 if r.get("type") == "funding"]
            self.assertEqual(len(fund), 1)
            fr = fund[0]
            self.assertEqual(fr["funding_time_ms"], FT)
            self.assertAlmostEqual(fr["qty_coin"], 0.006, places=12)
            self.assertAlmostEqual(fr["amount_usdt"], 0.006 * PX_FT * RATE, places=10)
            st3 = E.load_state(paths["state"])
            self.assertAlmostEqual(st3["book"]["venues"]["okx"]["USDT"],
                                   usdt_before + 0.006 * PX_FT * RATE, places=8)
            self.assertEqual(st3["pending_funding_settlements"], [])
            aud = finals_audit.audit_rows(rows3)
            self.assertTrue(aud["ok"], aud["errors"])

    def test_3b_partial_close_during_outage_first_fetch_fails_second_succeeds_no_double_charge(self):
        """17:01 장애 중 부분 청산(0.006 팔림·0.006 남음) → 17:06 같은 회차 1번째 조회 실패·2번째 성공으로
        남은 0.006 이 17:00 펀딩 정산됨 → 17:11 backfill 이 그 정산을 다시 부과하지 않고 청산 몫 0.006 만 부과.
        17:00 펀딩 총합 = 0.012 (0.0196 같은 이중 부과 금지)."""
        with tempfile.TemporaryDirectory() as d:
            md = AuditFakeMD()
            cfg, paths, _ = _setup_perp_round(d, md, contracts=120, ct_val=0.0001, entry=100000.0)
            # 17:01: 펀딩 조회 실패 + TP1(저가 88000) 부분 청산 0.006 → 17:00 을 포함한 구간이 pending 으로 남는다
            c_ts = ts_ms(T_CLOSE_OUT - timedelta(minutes=5))
            candle = {"ts": c_ts, "o": 100000.0, "h": 100200.0, "l": 88000.0, "c": 89000.0, "confirm": True}
            _perp_md_for(md, T_CLOSE_OUT, 89000.0, [candle])
            md.funding_hist[INST] = None
            self.assertEqual(_run_cycle_locked_clock(cfg, T_CLOSE_OUT, d, md), 0)
            t_entry = T0 + timedelta(minutes=15)     # KRW-USDT 매수·전송 도착 뒤 선물 진입 시각
            st1 = E.load_state(paths["state"])
            rec = st1["pending_funding_settlements"][0]
            self.assertAlmostEqual(rec["segments"][0]["qty_coin"], 0.012, places=12)
            self.assertAlmostEqual(rec["remaining_qty_coin"], 0.006, places=12)
            self.assertEqual(rec["from_ms"], ts_ms(t_entry))
            self.assertLess(rec["from_ms"], FT)
            self.assertLessEqual(FT, rec["to_ms"])
            pos1 = st1["book"]["positions"][f"okx:{INST}"]
            self.assertAlmostEqual(pos1["size_coin"], 0.006, places=12)

            # 17:06: _settle_pending_funding(1번째 조회) 실패 → step(2) 정상 펀딩(2번째 조회) 성공.
            # 보유 잔여 0.006 이 17:00 펀딩으로 +0.06 USDT 정산된다.
            md2 = AuditFakeMD()
            md2.rows = _fx_rows_for(T_RECOVER)
            md2.recv_ms = ts_ms(T_RECOVER)
            md2.mark_px[INST] = 89000.0
            md2.okx_books[INST] = ([[89000.0, 100000], [89000.1, 100000]], [[88999.9, 100000], [88999.0, 100000]])
            md2.candles[INST] = _ft_candle()      # 17:00 봉(ts 17:00 ≤ 이전 회차 17:01) — 장중 트리거는 아니고 펀딩 정산가로만
            md2.swaps, md2.okx_tickers, md2.oi = {}, {}, {}
            md2.funding_hist[INST] = [None, _hist()]     # 1번째 실패, 2번째 성공
            self.assertEqual(_run_cycle_locked_clock(cfg, T_RECOVER, d, md2), 0)
            rows2 = _ledger(paths)
            fund2 = [r for r in rows2 if r.get("type") == "funding"]
            self.assertEqual(len(fund2), 1, "step(2) settle_funding 이 잔여 0.006 을 17:00 에 정산")
            self.assertFalse(fund2[0].get("funding_backfill", False))
            self.assertEqual(fund2[0]["funding_time_ms"], FT)
            self.assertAlmostEqual(fund2[0]["notional_usd"] / fund2[0]["mark_px"], 0.006, places=10)
            st2 = E.load_state(paths["state"])
            self.assertAlmostEqual(st2["book"]["positions"][f"okx:{INST}"]["funding_usdt"],
                                   0.006 * PX_FT * RATE, places=10)
            self.assertEqual(st2["book"]["positions"][f"okx:{INST}"]["last_funding_ms"], FT)
            self.assertEqual(len(st2["pending_funding_settlements"]), 1)
            aud2 = finals_audit.audit_rows(rows2)
            self.assertTrue(aud2["ok"], aud2["errors"])

            # 17:11: backfill 재시도 — 17:00 에 이미 정산된 0.006(open)은 빼고, 청산된 0.006 만 closed_portion 부과
            t3 = to_kst("2027-01-03T17:11:00+09:00")
            _perp_md_for(md2, t3, 89000.0, _ft_candle())
            md2.okx_books[INST] = ([[89000.0, 100000], [89000.1, 100000]], [[88999.9, 100000], [88999.0, 100000]])
            md2.funding_hist[INST] = _hist()
            self.assertEqual(_run_cycle_locked_clock(cfg, t3, d, md2), 0)
            rows3 = _ledger(paths)
            fund3 = [r for r in rows3 if r.get("type") == "funding"]
            self.assertEqual(len(fund3), 2)
            self.assertEqual(fund3[1]["funding_target"], "closed_portion")
            self.assertAlmostEqual(fund3[1]["qty_coin"], 0.006, places=12)
            total_qty = sum(float(r["notional_usd"]) / float(r["mark_px"]) for r in fund3)
            self.assertAlmostEqual(total_qty, 0.012, places=10, msg="17:00 펀딩 총 수량 = 보유했던 0.012")
            st3 = E.load_state(paths["state"])
            self.assertEqual(st3["pending_funding_settlements"], [])
            # 같은 시각 funding 줄이 3개 이상(이중 부과)이면 안 된다
            self.assertEqual(len([r for r in fund3 if r["funding_time_ms"] == FT]), 2)   # open 0.006 + closed 0.006
            aud3 = finals_audit.audit_rows(rows3)
            self.assertTrue(aud3["ok"], aud3["errors"])

    def test_3c_latest_funding_row_not_published_yet_keeps_pending_until_exact_row_arrives(self):
        """조회는 성공했지만 17:00 정산 줄이 아직 응답에 없음 → 큐를 지우지 않고 기다린다."""
        with tempfile.TemporaryDirectory() as d:
            md = AuditFakeMD()
            cfg, paths, _ = _setup_perp_round(d, md, contracts=120, ct_val=0.0001, entry=100000.0)
            # 17:01: 조회 실패 + 숏 손절(종가 104000 ≥ 103500) → 전량 0.012 청산. pending (09:00, 17:01], qty 0.012
            c_ts = ts_ms(T_CLOSE_OUT - timedelta(minutes=5))
            candle = {"ts": c_ts, "o": 100000.0, "h": 105000.0, "l": 100000.0, "c": 104000.0, "confirm": True}
            _perp_md_for(md, T_CLOSE_OUT, 104000.0, [candle])
            md.funding_hist[INST] = None
            self.assertEqual(_run_cycle_locked_clock(cfg, T_CLOSE_OUT, d, md), 0)
            st1 = E.load_state(paths["state"])
            rec = st1["pending_funding_settlements"][0]
            self.assertAlmostEqual(rec["segments"][0]["qty_coin"], 0.012, places=12)
            self.assertEqual(st1["book"]["positions"], {})

            # 17:02: 조회 성공했지만 17:00 줄은 아직 게시 전 — 09:00 줄만 온 상태.
            # 예전에는 earliest(09:00) <= from_ms 라 "구간 확인됨"으로 보고 큐를 지워 펀딩이 조용히 사라졌다.
            t2 = to_kst("2027-01-03T17:02:00+09:00")
            _perp_md_for(md, t2, 104000.0, [])
            md.funding_hist[INST] = [{"fundingTime": str(ts_ms(T0)), "realizedRate": "0.0003"}]
            self.assertEqual(_run_cycle_locked_clock(cfg, t2, d, md), 0)
            rows2 = _ledger(paths)
            self.assertEqual([r for r in rows2 if r.get("type") == "funding"], [])
            st2 = E.load_state(paths["state"])
            self.assertEqual(len(st2["pending_funding_settlements"]), 1, "아직 게시되지 않은 정산 줄을 기다려야 한다")
            self.assertEqual(st2["pending_funding_settlements"][0]["status"], "PENDING_FUNDING_BACKFILL")
            self.assertEqual(st2["pending_funding_settlements"][0]["awaiting_funding_ms"], FT)
            aud2 = finals_audit.audit_rows(rows2)
            self.assertTrue(aud2["ok"], aud2["errors"])

            # 17:05: 드디어 17:00 줄 게시 → 0.012 × 100000 × 0.0001 = +0.12 USDT 부과 후 완료·제거
            t3 = to_kst("2027-01-03T17:05:00+09:00")
            _perp_md_for(md, t3, 104000.0, _ft_candle())
            md.funding_hist[INST] = _hist()
            usdt_before = float(st2["book"]["venues"]["okx"]["USDT"])
            self.assertEqual(_run_cycle_locked_clock(cfg, t3, d, md), 0)
            rows3 = _ledger(paths)
            fund = [r for r in rows3 if r.get("type") == "funding"]
            self.assertEqual(len(fund), 1)
            self.assertAlmostEqual(fund[0]["qty_coin"], 0.012, places=12)
            self.assertAlmostEqual(fund[0]["amount_usdt"], 0.012 * PX_FT * RATE, places=10)
            st3 = E.load_state(paths["state"])
            self.assertEqual(st3["pending_funding_settlements"], [])
            self.assertAlmostEqual(st3["book"]["venues"]["okx"]["USDT"],
                                   usdt_before + 0.012 * PX_FT * RATE, places=8)
            self.assertTrue(finals_audit.audit_rows(rows3)["ok"])

    def test_3d_round_ended_still_settles_pending_funding(self):
        """라운드 종료(ENDED) 뒤에도 미정산 펀딩 구간을 조회 복구되는 대로 계속 정산한다."""
        with tempfile.TemporaryDirectory() as d:
            md = AuditFakeMD()
            cfg = E.load_config()
            paths = E.round_paths(cfg, 1, d)
            # 종료일 2027-01-08 00:00 KRW-USDT 매수·전송 → 00:15 숏 0.012 BTC 진입 (마지막 정산 00:15, 다음 펀딩 01:00)
            t_start = to_kst("2027-01-08T00:00:00+09:00")
            cfg, paths, fx0 = _setup_perp_round(d, md, t_start=t_start, contracts=120,
                                                 ct_val=0.0001, entry=100000.0)
            t_entry = t_start + timedelta(minutes=15)
            ft1 = ts_ms("2027-01-08T01:00:00+09:00")
            # 08:30 (종료 09:00 전): 펀딩 조회 장애 중 손절 청산(종가 104000) → pending (00:15, 08:30] qty 0.012, 01:00 포함
            t_close = to_kst("2027-01-08T08:30:00+09:00")
            c_ts = ts_ms(t_close - timedelta(minutes=5))
            candle = {"ts": c_ts, "o": 100000.0, "h": 105000.0, "l": 100000.0, "c": 104000.0, "confirm": True}
            _perp_md_for(md, t_close, 104000.0, [candle])
            md.funding_hist[INST] = None
            self.assertEqual(_run_cycle_locked_clock(cfg, t_close, d, md), 0)
            st1 = E.load_state(paths["state"])
            self.assertEqual(len(st1["pending_funding_settlements"]), 1)
            self.assertEqual(st1["book"]["positions"], {})

            # 09:02: 종료 시각 이후 첫 실행 → END 스냅샷 남기고 ENDED. 이때도 아직 조회 장애(큐 유지)
            t_end = to_kst("2027-01-08T09:02:00+09:00")
            _perp_md_for(md, t_end, 104000.0, [])
            md.funding_hist[INST] = None
            self.assertEqual(_run_cycle_locked_clock(cfg, t_end, d, md), 0)
            st2 = E.load_state(paths["state"])
            self.assertEqual(st2["meta"]["status"], "ENDED")
            self.assertEqual(len(st2["pending_funding_settlements"]), 1)
            self.assertEqual([r for r in _ledger(paths) if r.get("type") == "funding"], [])
            end_rows = [r for r in _ledger(paths) if r.get("snapshot_kind") == "END"]
            self.assertEqual(len(end_rows), 1)

            # 09:05: status ENDED — 그런데 조회가 복구됐다 → 종료 뒤 backfill 패스가 01:00 펀딩을 정산한다
            t_after = to_kst("2027-01-08T09:05:00+09:00")
            _perp_md_for(md, t_after, 104000.0, _ft_candle())
            md.funding_hist[INST] = [
                {"fundingTime": str(ts_ms("2027-01-07T17:00:00+09:00")), "realizedRate": "0.0002"},
                {"fundingTime": str(ft1), "realizedRate": str(RATE)},
                {"fundingTime": str(ts_ms("2027-01-08T09:00:00+09:00")), "realizedRate": "0.0001"},
            ]
            usdt_before = float(st2["book"]["venues"]["okx"]["USDT"])
            self.assertEqual(_run_cycle_locked_clock(cfg, t_after, d, md), 0)
            rows3 = _ledger(paths)
            fund = [r for r in rows3 if r.get("type") == "funding"]
            self.assertEqual(len(fund), 1)
            self.assertEqual(fund[0]["funding_time_ms"], ft1)
            self.assertAlmostEqual(fund[0]["qty_coin"], 0.012, places=12)
            self.assertAlmostEqual(fund[0]["amount_usdt"], 0.012 * PX_FT * RATE, places=10)
            st3 = E.load_state(paths["state"])
            self.assertEqual(st3["meta"]["status"], "ENDED")
            self.assertEqual(st3["pending_funding_settlements"], [])
            self.assertAlmostEqual(st3["book"]["venues"]["okx"]["USDT"],
                                   usdt_before + 0.012 * PX_FT * RATE, places=8)
            aud3 = finals_audit.audit_rows(rows3)
            self.assertTrue(aud3["ok"], aud3["errors"])
            # END 스냅샷은 거래 뒤에도 새로 생기지 않는다(한 번만)
            self.assertEqual(len([r for r in rows3 if r.get("snapshot_kind") == "END"]), 1)

    def test_3e_crash_after_backfill_ledger_line_before_state_save_recovers_no_double_apply(self):
        """backfill 원장 줄을 쓰자마자 state 저장 전 강제 종료 → 복구 후 잔고·통계에 반영되고 두 번 부과 없음."""
        with tempfile.TemporaryDirectory() as d:
            md = AuditFakeMD()
            cfg, paths, _ = _setup_perp_round(d, md, contracts=120, ct_val=0.0001, entry=100000.0)
            # 17:01 장애 중 손절 청산 → pending (09:00, 17:01] qty 0.012
            c_ts = ts_ms(T_CLOSE_OUT - timedelta(minutes=5))
            candle = {"ts": c_ts, "o": 100000.0, "h": 105000.0, "l": 100000.0, "c": 104000.0, "confirm": True}
            _perp_md_for(md, T_CLOSE_OUT, 104000.0, [candle])
            md.funding_hist[INST] = None
            self.assertEqual(_run_cycle_locked_clock(cfg, T_CLOSE_OUT, d, md), 0)
            state_old = paths["state"].read_text(encoding="utf-8")
            st_old = json.loads(state_old)
            usdt_old = float(st_old["book"]["venues"]["okx"]["USDT"])
            self.assertEqual(len(st_old["pending_funding_settlements"]), 1)

            # 17:05: 조회 복구 → backfill 원장 줄 기록. 이 회차가 원장 줄을 쓴 직후 state 저장 전에 죽었다고 가정.
            t_rec = to_kst("2027-01-03T17:05:00+09:00")
            _perp_md_for(md, t_rec, 104000.0, _ft_candle())
            md.funding_hist[INST] = _hist()
            self.assertEqual(_run_cycle_locked_clock(cfg, t_rec, d, md), 0)
            rows_after = _ledger(paths)
            fund = [r for r in rows_after if r.get("type") == "funding"]
            self.assertEqual(len(fund), 1)
            crash_seq = int(fund[0]["seq"])
            self.assertAlmostEqual(fund[0]["amount_usdt"], 0.012 * PX_FT * RATE, places=10)
            # 강제 종료 시뮬레이션: state 는 17:01 시점 그대로, 원장은 backfill 줄까지만 남긴다
            paths["state"].write_text(state_old, encoding="utf-8")
            lines = paths["ledger"].read_text(encoding="utf-8").splitlines(keepends=True)
            paths["ledger"].write_text("".join(lines[:crash_seq]), encoding="utf-8")

            # 17:10: 다음 회차 → reconcile 이 backfill 줄을 state 에 반영(USDT·funding 통계·dedupe 키·settled_times)
            t_next = to_kst("2027-01-03T17:10:00+09:00")
            _perp_md_for(md, t_next, 104000.0, _ft_candle())
            md.funding_hist[INST] = _hist()
            self.assertEqual(_run_cycle_locked_clock(cfg, t_next, d, md), 0)
            rows3 = _ledger(paths)
            fund3 = [r for r in rows3 if r.get("type") == "funding"]
            self.assertEqual(len(fund3), 1, "복구 뒤 같은 backfill 을 다시 부과하면 안 된다")
            st3 = E.load_state(paths["state"])
            self.assertAlmostEqual(st3["book"]["venues"]["okx"]["USDT"],
                                   usdt_old + 0.012 * PX_FT * RATE, places=8)
            self.assertAlmostEqual(st3["book"]["totals"]["funding_usdt"],
                                   float(st_old["book"]["totals"].get("funding_usdt", 0.0)) + 0.012 * PX_FT * RATE,
                                   places=10)
            self.assertAlmostEqual(st3["book"]["totals"]["funding_krw"],
                                   float(st_old["book"]["totals"].get("funding_krw", 0.0))
                                   + 0.012 * PX_FT * RATE * 1347.0, places=4)
            self.assertEqual(st3["pending_funding_settlements"], [])
            self.assertIn(fund[0]["dedupe_key"], st3["funding_backfill_done"])
            aud3 = finals_audit.audit_rows(rows3)
            self.assertTrue(aud3["ok"], aud3["errors"])


# ==========================================================================
# 4. 평가 순청산(원칙 6-2) + 선물 exit_cost_est_krw 원화 단위
# ==========================================================================
class Bug4NetLiquidationTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def test_4a_spot_two_positions_net_liquidation_equity_drives_mdd_and_end_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = E.load_config()
            paths = E.round_paths(cfg, 1, d)
            md = AuditFakeMD()
            t0 = to_kst("2027-01-01T09:00:00+09:00")   # 새 1R 개막 2027-01-01 09:00 KST
            md.rows = _fx_rows_for(t0)
            md.recv_ms = ts_ms(t0)
            md.quotes = {"KRW-X": ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0),
                         "KRW-Y": ([[200.0, 1_000_000]], [[199.8, 1_000_000]], 200.0)}
            rc = _run_cycle_locked_clock(cfg, t0, d, md, candidates=[CAND_X, CAND_Y])
            self.assertEqual(rc, 0)
            rows = _ledger(paths)
            buys = [r for r in rows if r.get("trade_kind") == "spot_buy"]
            self.assertEqual(sorted(r["symbol"] for r in buys), ["KRW-X", "KRW-Y"])
            qty_x = sum(float(r["qty"]) for r in buys if r["symbol"] == "KRW-X")
            qty_y = sum(float(r["qty"]) for r in buys if r["symbol"] == "KRW-Y")
            snaps = [r for r in rows if r.get("type") == "snapshot"]
            snap = snaps[-1]
            self.assertEqual(snap["snapshot_kind"], "FILL")
            self.assertEqual(snap["valuation_basis"], "net_liquidation")
            cash = float(snap["balances"]["venues"]["upbit"]["KRW"])
            # 현물 평가: 최우선 매수호가(bid) × 수량 × (1 − 업비트 0.05% − 추가 0.05%)
            fee_r = 0.0005 + 0.0005
            bid_x, bid_y = 99.9, 199.8
            gross_coins = qty_x * bid_x + qty_y * bid_y
            expected_net = cash + gross_coins * (1.0 - fee_r)
            expected_exit = gross_coins * fee_r
            self.assertAlmostEqual(float(snap["equity_krw"]), expected_net, places=4)
            self.assertAlmostEqual(float(snap["gross_equity_krw"]), cash + gross_coins, places=4)
            self.assertAlmostEqual(float(snap["exit_cost_est_krw"]), expected_exit, places=4)
            self.assertAlmostEqual(float(snap["liquidation_equity_krw"]), expected_net, places=4)
            self.assertEqual(snap["marks"]["upbit:X"], bid_x)
            self.assertEqual(snap["marks"]["upbit:Y"], bid_y)
            # 재계산 함수도 같은 값
            vk = core.snap_valuation_kwargs(snap)
            self.assertAlmostEqual(snapshot_equity(snap["balances"], snap["marks"], snap["fx_krw"], **vk),
                                   expected_net, places=4)
            self.assertAlmostEqual(snapshot_exit_cost(snap["balances"], snap["marks"], snap["fx_krw"],
                                                      fee_rates=vk["fee_rates"], extra_rate=vk["extra_rate"]),
                                   expected_exit, places=4)
            # 순위용 MDD 사슬의 이 포인트 = 순청산 평가금액
            st = E.load_state(paths["state"])
            last_pt = st["book"]["mdd_chain"][-1]
            self.assertAlmostEqual(last_pt["eq"], expected_net, places=4)
            self.assertAlmostEqual(st["book"]["last_equity_krw"], expected_net, places=4)
            peak, dd, mdd = Book._mdd_walk(st["book"]["mdd_chain"])
            self.assertAlmostEqual(st["book"]["mdd_pct"], mdd, places=9)
            self.assertAlmostEqual(snap["mdd_pct"], mdd, places=5)
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])

            # 종료 스냅샷(END): 2027-01-08 09:05 — bid 가 내려간 뒤이므로 END 도 bid × 0.999 로 계산돼야 한다
            t_end = to_kst("2027-01-08T09:05:00+09:00")
            md.rows = _fx_rows_for(t_end)
            md.recv_ms = ts_ms(t_end)
            md.quotes = {"KRW-X": ([[95.0, 1_000_000]], [[94.9, 1_000_000]], 95.0),
                         "KRW-Y": ([[190.0, 1_000_000]], [[189.8, 1_000_000]], 190.0)}
            self.assertEqual(_run_cycle_locked_clock(cfg, t_end, d, md, candidates=[]), 0)
            rows2 = _ledger(paths)
            end_rows = [r for r in rows2 if r.get("type") == "snapshot" and r.get("snapshot_kind") == "END"]
            self.assertEqual(len(end_rows), 1)
            end = end_rows[0]
            self.assertEqual(end["valuation_basis"], "net_liquidation")
            gross_end = qty_x * 94.9 + qty_y * 189.8
            expected_end = cash + gross_end * (1.0 - fee_r)
            self.assertEqual(end["marks"]["upbit:X"], 94.9)
            self.assertEqual(end["marks"]["upbit:Y"], 189.8)
            self.assertAlmostEqual(float(end["equity_krw"]), expected_end, places=4)
            self.assertAlmostEqual(float(end["exit_cost_est_krw"]), gross_end * fee_r, places=4)
            st2 = E.load_state(paths["state"])
            self.assertEqual(st2["meta"]["status"], "ENDED")
            self.assertAlmostEqual(st2["last_valuation"]["equity_krw"], expected_end, places=2)
            peak2, dd2, mdd2 = Book._mdd_walk(st2["book"]["mdd_chain"])
            self.assertAlmostEqual(st2["book"]["mdd_pct"], mdd2, places=9)
            self.assertAlmostEqual(st2["book"]["mdd_chain"][-1]["eq"], expected_end, places=4)
            aud2 = finals_audit.audit_rows(rows2)
            self.assertTrue(aud2["ok"], aud2["errors"])

    def test_4b_perp_exit_cost_est_krw_is_krw_usdt_times_fx_not_raw_usdt(self):
        with tempfile.TemporaryDirectory() as d:
            md = AuditFakeMD()
            cfg, paths, fx0 = _setup_perp_round(d, md, contracts=10, ct_val=1.0, entry=100.0)
            # 10:00:20 회차 → 매시 정각(HOURLY) 스냅샷이 선물 포지션을 포함해 기록된다
            t1 = to_kst("2027-01-03T10:00:20+09:00")
            md.recv_ms = ts_ms(t1)
            md.rows = _rows(("2027-01-03T09:59:00+09:00", 1347.0),
                            ("2027-01-03T09:00:00+09:00", 1340.0))
            md.mark_px[INST] = 101.0
            md.okx_books[INST] = ([[101.1, 100000]], [[101.0, 100000]])
            md.candles[INST] = []
            md.funding_hist[INST] = []
            md.swaps, md.okx_tickers, md.oi = {}, {}, {}
            self.assertEqual(_run_cycle_locked_clock(cfg, t1, d, md), 0)
            rows = _ledger(paths)
            hourly = [r for r in rows if r.get("type") == "snapshot" and r.get("snapshot_kind") == "HOURLY"]
            self.assertEqual(len(hourly), 1)
            snap = hourly[0]
            fx = float(snap["fx_krw"])
            self.assertAlmostEqual(fx, 1347.0)
            pos = snap["balances"]["positions"][f"okx:{INST}"]
            size_coin = float(pos["size_coin"])
            # 청산 비용 = 코인수 10 × 표시가 101 × (OKX 0.05% + 추가 0.05%) × 환율 1347
            exp_exit = size_coin * 101.0 * (0.0005 + 0.0005) * fx
            self.assertAlmostEqual(float(snap["exit_cost_est_krw"]), exp_exit, places=4)
            self.assertGreater(float(snap["exit_cost_est_krw"]), 1000.0)     # 원화 값(USDT 원값 1.01 이 아니다)
            self.assertAlmostEqual(exp_exit, 10 * 101.0 * 0.001 * 1347.0, places=6)   # 1,360.47원
            # 순청산 평가: 총평가 − 청산비용
            self.assertEqual(snap["valuation_basis"], "net_liquidation")
            self.assertAlmostEqual(float(snap["gross_equity_krw"]) - exp_exit,
                                   float(snap["equity_krw"]), places=4)
            self.assertAlmostEqual(float(snap["liquidation_equity_krw"]), float(snap["equity_krw"]), places=4)
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])


# ==========================================================================
# 5. 주문 시계 = 주문하는 순간의 실시간 벽시계 (감사 5번)
# ==========================================================================
class Bug5LiveOrderClockTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def _live_cfg_and_now(self):
        real_now = datetime.now(KST).replace(microsecond=0)
        start = (real_now - timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        cfg = copy.deepcopy(E.load_config())
        cfg["rounds"]["1"]["start_kst"] = iso_kst(start)
        cfg["rounds"]["1"]["end_kst"] = iso_kst(start + timedelta(days=1))
        return cfg, real_now

    def _md_live(self, now, live_ts_fn):
        md = AuditFakeMD()
        md.rows = _fx_rows_for(now)
        md.recv_ms = ts_ms(now)
        md.quotes = {"KRW-X": ([[100.0, 1_000_000]], [[99.9, 1_000_000]], 100.0)}
        md.live_ts_fn = live_ts_fn
        return md

    def test_5a_live_clock_rapid_quote_fetched_right_before_order_passes(self):
        """주문 시계를 주입하지 않고(실시간 time.time) — 회차 시작 직후 받은 호가(주문 시각보다 30ms 뒤 타임스탬프)가
        QUOTE_TIMESTAMP_IN_FUTURE 로 거짓 거절되지 않고 체결된다."""
        E.set_order_clock(None)
        cfg, now = self._live_cfg_and_now()
        base_ms = ts_ms(now)
        box = {"ms": base_ms}
        stamps = []

        def live_ts():
            box["ms"] = int(time.time() * 1000) + 30      # 호가가 주문 시각보다 30ms '뒤'에 찍힌 것처럼
            stamps.append(box["ms"])
            return box["ms"], box["ms"]

        md = self._md_live(now, live_ts)
        with tempfile.TemporaryDirectory() as d:
            # 시간을 고정: time.time 은 box["ms"], monotonic 은 상수(예전 회차시작+경과 시계라면 반드시 음수 나이가 난다)
            with mock.patch("time.time", side_effect=lambda: box["ms"] / 1000.0), \
                    mock.patch("time.monotonic", side_effect=lambda: 0.0), \
                    mock.patch.object(E.prelim, "build_candidates",
                                      side_effect=lambda *a, **k: [copy.deepcopy(CAND_X)]):
                rc = E.run_cycle(cfg, _args(now, d), md=md, now=now)
            self.assertEqual(rc, 0)
            rows = _ledger(E.round_paths(cfg, 1, d))
            buys = [r for r in rows if r.get("trade_kind") == "spot_buy" and r.get("symbol") == "KRW-X"]
            self.assertEqual(len(buys), 1, [r.get("detail") for r in rows if r.get("event") == "ENTRY_REJECTED"])
            b = buys[0]
            self.assertEqual(b["order_ts_ms"], stamps[-1])
            self.assertEqual(b["quote_ts_ms"], stamps[-1])
            self.assertGreater(b["order_ts_ms"], base_ms)     # 회차 시작 시각(now)보다 뒤의 실제 주문 시각
            self.assertEqual(b["age_ts_ms"], 0)
            self.assertEqual(b["age_recv_ms"], 0)
            self.assertGreaterEqual(b["age_ms"], 0)
            self.assertFalse(any(r.get("event") == "ENTRY_REJECTED" and "QUOTE_TIMESTAMP_IN_FUTURE" in str(r.get("detail"))
                                 for r in rows))
            self.assertTrue(finals_audit.audit_rows(rows)["ok"])

    def test_5b_actually_future_dated_quote_still_rejected(self):
        """실제로 미래 시각(+500ms)으로 찍힌 호가는 계속 QUOTE_TIMESTAMP_IN_FUTURE 로 거절된다(가드 유지)."""
        E.set_order_clock(None)
        cfg, now = self._live_cfg_and_now()
        base_ms = ts_ms(now)
        box = {"ms": base_ms}
        calls = {"n": 0}

        def live_ts():
            calls["n"] += 1
            if calls["n"] == 1:
                box["ms"] += 30
                return box["ms"], box["ms"]        # 후보 필터용 첫 호가는 정상(30ms)
            return box["ms"] + 500, box["ms"] + 500   # 주문 직전 재조회 호가는 +500ms 미래

        md = self._md_live(now, live_ts)
        with tempfile.TemporaryDirectory() as d:
            with mock.patch("time.time", side_effect=lambda: box["ms"] / 1000.0), \
                    mock.patch("time.monotonic", side_effect=lambda: 0.0), \
                    mock.patch.object(E.prelim, "build_candidates",
                                      side_effect=lambda *a, **k: [copy.deepcopy(CAND_X)]):
                rc = E.run_cycle(cfg, _args(now, d), md=md, now=now)
            self.assertEqual(rc, 0)
            rows = _ledger(E.round_paths(cfg, 1, d))
            self.assertEqual([r for r in rows if r.get("trade_kind") == "spot_buy"], [])
            rej = [r for r in rows if r.get("event") == "ENTRY_REJECTED"]
            self.assertTrue(rej)
            self.assertIn("QUOTE_TIMESTAMP_IN_FUTURE", rej[-1]["detail"])
            st = E.load_state(E.round_paths(cfg, 1, d)["state"])
            self.assertEqual(st["spot_positions"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
