#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jene 본선 엔진 — 2026-12-30 감사 피드백 1~3번 보완 필수 시험 5종 (실제 market/engine/core/audit 코드)

1. ctVal = 0.01 / 100 / 1000 종목의 진입·청산이 잔량 10% 한도에 정확히 맞는지
   (market.okx_quote 가 OKX books 계약 수 × ctVal → 코인 수로 변환, ctVal 미확인 시 신규 진입 차단,
    청산 시 API ctVal 을 못 얻으면 포지션에 저장된 ct_val 사용)
2. 잔량이 얇을 때 일부만 청산하고, 남은 수량을 다음 실행에서 새 호가로 청산하는지 (선물·현물)
3. 실행 시작 40초 뒤 주문할 때 나이 4.9초 호가는 통과, 5.1초·39초는 거절 (현물·선물·증거금용 USDT 매수)
4. 호가를 받은 뒤 7초가 지나 주문하면 거절하거나 새 호가를 받는지
5. 펀딩 조회 실패 중 청산한 뒤, 조회가 복구되면 빠진 펀딩비가 실제 정산 시각·요율로 원장에 추가되는지
   (중복 정산 방지 포함)
"""
from __future__ import annotations

import copy
import sys
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
FINALS = HERE.parent
sys.path.insert(0, str(FINALS))

from core import (  # noqa: E402
    Book, Ledger, QuoteBook, make_quote, to_kst, ts_ms, iso_kst, Reject,
)
import audit as finals_audit  # noqa: E402
import engine as E  # noqa: E402
import market  # noqa: E402
import strategy as st  # noqa: E402

KST = timezone(timedelta(hours=9))
T0 = to_kst("2027-01-03T09:00:00+09:00")
FX = {"fx_krw": 1350.0, "source": "test"}


# --------------------------------------------------------------------------
# 가짜 OKX 공개 API (실제 market.FinalsMarket.okx_quote 를 그대로 돌린다)
# --------------------------------------------------------------------------
class FakeOkxAPI:
    def __init__(self, instruments=None):
        self.instruments = list(instruments or [])
        self.books = {}             # inst -> {"asks": [[px, contracts]], "bids": ..., "ts": ms|list, "seq": int}
        self.fail_instruments = False
        self.fail_books = False
        self.calls = []

    def set_book(self, inst, asks, bids, ts, seq=1):
        self.books[inst] = {"asks": asks, "bids": bids, "ts": ts, "seq": seq}

    def _next_ts(self, b):
        ts = b["ts"]
        if isinstance(ts, list):
            return ts.pop(0) if len(ts) > 1 else ts[0]
        return ts

    def __call__(self, path, params=None, timeout=15, retries=2):
        self.calls.append((path, dict(params or {})))
        if path == "/api/v5/public/instruments":
            if self.fail_instruments:
                raise RuntimeError("instruments down")
            return copy.deepcopy(self.instruments)
        if path == "/api/v5/market/books":
            if self.fail_books:
                raise RuntimeError("books down")
            inst = (params or {}).get("instId")
            b = self.books.get(inst)
            if b is None:
                return []
            return [{"asks": [list(a) for a in b["asks"]], "bids": [list(x) for x in b["bids"]],
                     "ts": str(self._next_ts(b)), "seqId": str(b.get("seq", 1))}]
        return []


class FakeWallTime:
    """market.FinalsMarket 이 호가 recv_ms 를 만들 때 쓰는 time.time 을 시나리오 시각으로 고정한다."""

    def __init__(self, ms=0):
        self.now = float(ms) / 1000.0

    def time(self):
        return self.now

    def monotonic(self):
        return self.now

    def sleep(self, *_a):
        pass


def _inst(inst_id, ct, lot, min_sz, lever="50"):
    return {"instId": inst_id, "state": "live", "settleCcy": "USDT", "ctVal": str(ct),
            "lotSz": str(lot), "minSz": str(min_sz), "tickSz": "0.00001", "lever": str(lever)}


def _mk_market(cfg, api):
    md = market.FinalsMarket(cfg)
    md._okx = api          # 인스턴스 속성으로 _okx 대체 → 네트워크 없이 실제 변환 코드 실행
    md._cache.clear()
    return md


def _new_state_book(cfg, cash=5_000_000.0, usdt=0.0):
    state = E.new_state(cfg, 1, T0)
    book = Book(state["book"], Ledger(None), fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg))
    book.deposit("upbit", "KRW", cash, T0, reason="test")
    if usdt:
        book.deposit("okx", "USDT", usdt, T0, reason="test")
    book.snapshot("START", T0, {}, FX)
    return state, book


class PerpFakeMD:
    """엔진 선물 경로 시험용 가짜 어댑터. okx_quote 만 주입(실제 market.okx_quote 위임 가능)."""

    def __init__(self, quote_fn, *, swaps=None, tickers=None, oi=None, tiers=None,
                 funding_rate=None, funding_history=None, candles=None, marks=None):
        self._quote_fn = quote_fn
        self.swaps = swaps or {}
        self.tickers = tickers or {}
        self.oi = oi or {}
        self.tiers = tiers or {}
        self.fr = funding_rate or {}
        self.hist = funding_history or {}
        self.candles = candles or {}
        self.marks = marks or {}

    def okx_quote(self, inst, recv_ms=None, depth=20, ct_val=None):
        return self._quote_fn(inst, recv_ms=recv_ms, depth=depth, ct_val=ct_val)

    def okx_swaps(self):
        return self.swaps

    def okx_swap_tickers(self):
        return self.tickers

    def okx_open_interest(self):
        return self.oi

    def okx_tier_for(self, inst, contracts, checked_ms=None):
        fam = inst[:-5] if inst.endswith("-SWAP") else inst
        rows = self.tiers.get(fam) or self.tiers.get("*")
        if not rows:
            return None
        return dict(rows[0], checked_ms=checked_ms or ts_ms(T0))

    def okx_funding_rate(self, inst):
        pct = self.fr.get(inst, 0.01)
        return {"funding_rate_pct": pct, "funding_time_ms": ts_ms(T0) + 3600_000,
                "next_funding_time_ms": ts_ms(T0) + 3600_000}

    def okx_funding_history(self, inst, limit=100):
        if inst in self.hist:
            return self.hist[inst]
        return []

    def okx_candles(self, inst, bar="1m", limit=300):
        return self.candles.get(inst, [])

    def okx_mark_price(self, inst):
        return self.marks.get(inst)


class UpbitSpotMD:
    """현물(_enter_spots/_manage_spots/_ensure_okx_usdt) 시험용 가짜 업비트 호가 어댑터."""

    def __init__(self):
        self.books = {}   # market -> {"asks": [[px, size]], "bids": ..., "ts": ms, "recv": ms, "seq": int}
        self.minute = {}

    def set(self, market_name, asks, bids, ts, recv=None, seq=1):
        self.books[market_name] = {"asks": asks, "bids": bids, "ts": int(ts),
                                   "recv": int(ts if recv is None else recv), "seq": seq}

    def upbit_quotes(self, markets):
        out = {}
        for m in markets:
            b = self.books.get(m)
            if b is None:
                continue
            out[m] = make_quote("upbit", m, "spot", b["asks"], b["bids"], b["ts"], b["recv"], seq=b["seq"])
        return out

    def minute_candles(self, market_name, count=60, to=None):
        return self.minute.get(market_name, [])


# --------------------------------------------------------------------------
# 1. ctVal = 0.01 / 100 / 1000 — 진입·청산 잔량 10% 한도 (코인 수 단위 통일)
# --------------------------------------------------------------------------
class AuditFix1CtValTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        E.set_order_clock(None)

    def tearDown(self):
        E.set_order_clock(None)

    def _entry_exit(self, inst, ct, lot, min_sz, px, vis_contracts, order_contracts,
                    exp_contracts, exp_coin):
        api = FakeOkxAPI([_inst(inst, ct, lot, min_sz)])
        api.set_book(inst, [[px, vis_contracts]], [[px * 0.999, vis_contracts]], ts_ms(T0), seq=1)
        md = _mk_market(self.cfg, api)
        q = md.okx_quote(inst, recv_ms=ts_ms(T0))
        self.assertIsNotNone(q)
        # OKX books 잔량(계약 수) × ctVal = 코인 수 로 변환되어야 한다
        self.assertEqual(q["ct_val"], float(ct))
        self.assertEqual(q["size_unit"], "coin")
        self.assertEqual(q["raw_size_unit"], "contracts")
        self.assertAlmostEqual(q["asks"][0][1], vis_contracts * ct, places=12)
        self.assertAlmostEqual(q["bids"][0][1], vis_contracts * ct, places=12)

        qs = QuoteBook()
        qs.put(q)
        book = Book(ledger=Ledger(None), fee_rates=E.fee_rates(self.cfg), extra_rate=E.extra_rate(self.cfg))
        book.deposit("okx", "USDT", 1_000_000.0, T0, reason="test")
        spec = {"ct_val": float(ct), "lot_sz": float(lot), "min_sz": float(min_sz), "mmr": 0.01,
                "max_lever": 50.0, "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}

        # 진입: 요청 > 10% 한도 → 보이는 계약 수의 정확히 10% 만큼(코인 수 기준)만 체결
        row = book.swap_open("okx", inst, "long", order_contracts, 2.0, qs, T0, FX, spec=spec,
                             now_ms=ts_ms(T0))
        self.assertAlmostEqual(row["qty"], exp_coin, places=10)
        self.assertAlmostEqual(row["contracts"], exp_contracts, places=10)
        self.assertTrue(row["partial"], "10% 한도에서 정확히 멈춰 부분 체결이어야 한다")
        self.assertAlmostEqual(row["levels"][0]["visible"], vis_contracts * ct, places=12)
        self.assertAlmostEqual(row["levels"][0]["taken"], exp_coin, places=10)
        self.assertEqual(row["quote_ts_ms"], ts_ms(T0))
        self.assertEqual(row["order_ts_ms"], ts_ms(T0))
        self.assertEqual(row["filled_at_ms"], ts_ms(T0))
        pos = book.state["positions"][f"okx:{inst}"]
        self.assertEqual(pos["ct_val"], float(ct))
        self.assertAlmostEqual(pos["contracts"], exp_contracts, places=10)
        self.assertAlmostEqual(pos["size_coin"], exp_coin, places=10)

        # 청산: 같은 코인 수 단위로 매수호가 10% 한도 = 계약 수 10% → 이 시나리오는 전량 청산
        row2 = book.swap_close("okx", inst, pos["contracts"], qs, T0, FX, reason="TEST_CLOSE",
                               now_ms=ts_ms(T0))
        self.assertTrue(row2["closed"])
        self.assertAlmostEqual(row2["qty"], exp_coin, places=10)
        self.assertAlmostEqual(row2["contracts"], exp_contracts, places=10)
        self.assertAlmostEqual(row2["levels"][0]["visible"], vis_contracts * ct, places=12)
        self.assertEqual(row2["order_ts_ms"], ts_ms(T0))
        self.assertEqual(book.state["positions"], {})
        aud = finals_audit.audit_rows(book.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])

    def test_1a_ctval_001_100_1000_entry_exit_exact_10pct_limit(self):
        # BTC류 ctVal 0.01: 100계약(=1코인) 중 10% = 10계약 = 0.1코인
        self._entry_exit("BTC-USDT-SWAP", 0.01, 0.01, 0.01, 100000.0, 100, 50, 10.0, 0.1)
        # XRP류 ctVal 100: 5계약(=500코인) 중 10% = 0.5계약 = 50코인
        # (보완 전에는 잔량을 5코인으로 읽어 0.5코인 → lot 0.01계약 미만 → 진입 불가였다)
        self._entry_exit("XRP-USDT-SWAP", 100, 0.01, 0.01, 1.0, 5, 1, 0.5, 50.0)
        # DOGE류 ctVal 1000: 20계약(=20000코인) 중 10% = 2계약 = 2000코인
        self._entry_exit("DOGE-USDT-SWAP", 1000, 1, 1, 0.1, 20, 5, 2.0, 2000.0)

    def test_1b_ctval_unavailable_blocks_new_entry_and_exit_uses_stored_ct_val(self):
        cfg = self.cfg
        inst = "XRP-USDT-SWAP"
        api = FakeOkxAPI([_inst(inst, 100, 0.01, 0.01)])
        api.set_book(inst, [[1.0, 5]], [[0.999, 5]], ts_ms(T0), seq=1)
        md = _mk_market(cfg, api)
        state, book = _new_state_book(cfg, cash=5_000_000.0, usdt=10_000.0)

        spec = {"ct_val": 100.0, "lot_sz": 0.01, "min_sz": 0.01, "mmr": 0.01, "max_lever": 50.0,
                "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}
        qs = QuoteBook()
        qs.put(md.okx_quote(inst, recv_ms=ts_ms(T0)))
        row = book.swap_open("okx", inst, "short", 0.5, 2.0, qs, T0, FX, spec=spec, now_ms=ts_ms(T0))
        self.assertAlmostEqual(row["qty"], 50.0)
        pos = book.state["positions"][f"okx:{inst}"]
        self.assertEqual(pos["ct_val"], 100.0)

        # OKX instruments 조회 불가 → API ctVal 없음
        api.fail_instruments = True
        md._cache.clear()
        self.assertIsNone(md.okx_quote(inst, recv_ms=ts_ms(T0)),
                          "ctVal 확인 불가(폴백 없음) → 호가 없음 → 신규 진입 불가")
        # 폴백을 주면(청산 경로) 포지션 저장 ct_val 로 코인 수 변환해 호가를 만든다
        q_fb = md.okx_quote(inst, recv_ms=ts_ms(T0), ct_val=pos["ct_val"])
        self.assertIsNotNone(q_fb)
        self.assertEqual(q_fb["ct_val"], 100.0)
        self.assertEqual(q_fb["ct_val_source"], "position_stored_ct_val")
        self.assertAlmostEqual(q_fb["asks"][0][1], 5 * 100.0)

        # 엔진 _enter_perps: OKX instruments 에 ctVal 이 없는 종목은 CTVAL_UNAVAILABLE 기록 후 진입 안 함
        def quote_fn(inst_id, recv_ms=None, depth=20, ct_val=None):
            return md.okx_quote(inst_id, recv_ms=recv_ms, depth=depth, ct_val=ct_val)

        p_md = PerpFakeMD(
            quote_fn,
            swaps={"BTC": {"inst_id": "BTC-USDT-SWAP", "ct_val": 0.01, "lot_sz": 0.01, "min_sz": 0.01,
                           "tick_sz": 0.1, "max_lever": 50.0}},
            tickers={inst: {"last": 1.0, "ask": 1.001, "bid": 1.0, "vol_ccy24h": 1e9, "ts": ts_ms(T0)}},
            oi={inst: {"oi_usd": 5e6, "oi": 1e6}},
            tiers={"XRP-USDT": [{"tier": "1", "mmr": 0.01, "max_lever": 50.0, "max_sz": 1e9, "min_sz": 0.0}]},
            marks={inst: 1.0},
        )
        regime = {"regime": "NEUTRAL", "table": cfg["btc_regime"]["table"]["NEUTRAL"]}
        base = [{"coin": "XRP", "okx_inst": inst, "okx_ct_val": 100.0, "score_short": 70.0, "side": "short"}]
        with mock.patch.object(st.prelim, "build_short_candidates", return_value=base):
            done = E._enter_perps(cfg, p_md, book, state, T0, FX, {}, QuoteBook(), regime, [])
        self.assertEqual(done, [])
        self.assertEqual(list(book.state["positions"].keys()), [f"okx:{inst}"])   # 기존 포지션만 유지
        events = [r.get("event") for r in book.ledger.rows if r.get("type") == "event"]
        self.assertIn("CTVAL_UNAVAILABLE", events)

        # 청산: API ctVal 조회가 계속 실패해도 포지션에 저장된 ct_val(100)로 청산이 정상 동작
        T1 = T0 + timedelta(seconds=30)
        api.books[inst]["ts"] = ts_ms(T1)
        ft = FakeWallTime(ts_ms(T1))
        st_md = PerpFakeMD(quote_fn, funding_history={inst: []}, candles={inst: []}, marks={inst: 1.05})
        state["meta"]["last_run_kst"] = iso_kst(T0)
        with mock.patch.object(market, "time", ft):
            done2 = E._manage_perps(cfg, st_md, book, state, T1, FX, {}, QuoteBook())
        closes = [r for r in done2 if r.get("trade_kind") == "swap_close"]
        self.assertEqual(len(closes), 1)
        self.assertTrue(closes[0]["closed"])
        self.assertAlmostEqual(closes[0]["qty"], 50.0)
        self.assertEqual(float(closes[0]["ct_val"]), 100.0)
        self.assertEqual(closes[0]["quote_ts_ms"], ts_ms(T1))
        self.assertEqual(book.state["positions"], {})
        aud = finals_audit.audit_rows(book.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])

    def test_1c_entry_guard_switch_blocks_new_entries_when_unverified(self):
        """검증 전 안전 가드: config.entry_guards 가 false(또는 없음)이면 신규 진입을 끈다. 최종 설정은 true."""
        cfg = self.cfg
        self.assertTrue(cfg["entry_guards"]["perp_ctval_unit_verified"])
        self.assertTrue(cfg["entry_guards"]["quote_5s_order_time_verified"])
        self.assertEqual(E._entry_guard_ok(cfg, "spot")[0], True)
        self.assertEqual(E._entry_guard_ok(cfg, "perp")[0], True)
        self.assertEqual(E._entry_guard_ok({}, "spot")[0], False)             # 키 없음 → 보수적 차단
        bad_perp = copy.deepcopy(cfg)
        bad_perp["entry_guards"]["perp_ctval_unit_verified"] = False
        self.assertEqual(E._entry_guard_ok(bad_perp, "perp"), (False, "PERP_CTVAL_UNIT_UNVERIFIED"))
        self.assertEqual(E._entry_guard_ok(bad_perp, "spot")[0], True)
        bad_spot = copy.deepcopy(cfg)
        bad_spot["entry_guards"]["quote_5s_order_time_verified"] = False
        self.assertEqual(E._entry_guard_ok(bad_spot, "spot"), (False, "QUOTE_5S_ORDER_TIME_UNVERIFIED"))
        self.assertEqual(E._entry_guard_ok(bad_spot, "perp"), (False, "QUOTE_5S_ORDER_TIME_UNVERIFIED"))

        # 실제 엔진 경로: 가드가 꺼지면 호가가 신선해도 현물·선물 신규 진입 없음 + 사유 이벤트 기록
        regime = {"regime": "NEUTRAL", "table": cfg["btc_regime"]["table"]["NEUTRAL"]}
        cand = {"market": "KRW-X", "coin": "X", "score": 85.0, "passed": True, "rejects": []}
        tickers = {"KRW-X": {"trade_price": 100.0, "acc_trade_price_24h": 5e9}}
        state, book = _new_state_book(bad_spot)
        md = UpbitSpotMD()
        md.set("KRW-X", [[100.0, 100000]], [[99.9, 100000]], ts_ms(T0), seq=1)
        self.assertEqual(E._enter_spots(bad_spot, md, book, state, T0, FX, {}, QuoteBook(),
                                        tickers, regime, [cand]), [])
        self.assertEqual(state["spot_positions"], [])
        self.assertIn("ENTRY_GUARD_OFF", [r.get("event") for r in book.ledger.rows if r.get("type") == "event"])

        state, book = _new_state_book(bad_perp, cash=5_000_000.0, usdt=10_000.0)
        q = make_quote("okx", "X-USDT-SWAP", "swap", [[100.1, 1000]], [[100.0, 1000]], ts_ms(T0), ts_ms(T0), seq=1)
        p_md = PerpFakeMD(lambda *a, **k: q,
                          swaps={"X": {"inst_id": "X-USDT-SWAP", "ct_val": 1.0, "lot_sz": 1.0, "min_sz": 1.0,
                                        "tick_sz": 0.01, "max_lever": 50.0}},
                          tickers={"X-USDT-SWAP": {"last": 100.0, "ask": 100.1, "bid": 100.0,
                                                   "vol_ccy24h": 1e7, "ts": ts_ms(T0)}},
                          oi={"X-USDT-SWAP": {"oi_usd": 5e6, "oi": 1e6}},
                          tiers={"X-USDT": [{"tier": "1", "mmr": 0.01, "max_lever": 50.0,
                                             "max_sz": 1e9, "min_sz": 0.0}]})
        base = [{"coin": "X", "okx_inst": "X-USDT-SWAP", "okx_ct_val": 1.0, "score_short": 70.0,
                 "side": "short"}]
        with mock.patch.object(st.prelim, "build_short_candidates", return_value=base):
            self.assertEqual(E._enter_perps(bad_perp, p_md, book, state, T0, FX, {}, QuoteBook(),
                                            regime, []), [])
        self.assertEqual(book.state["positions"], {})
        ev = [r for r in book.ledger.rows if r.get("type") == "event" and r.get("event") == "ENTRY_GUARD_OFF"]
        self.assertTrue(ev)
        self.assertIn("PERP_CTVAL_UNIT_UNVERIFIED", ev[-1]["detail"])


# --------------------------------------------------------------------------
# 2. 얇은 호가 → 일부만 청산 → 다음 실행에서 새 호가로 나머지 청산
# --------------------------------------------------------------------------
class AuditFix2PartialCloseTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        E.set_order_clock(None)

    def tearDown(self):
        E.set_order_clock(None)

    def test_2_perp_thin_book_partial_close_then_remaining_next_run_new_quote(self):
        cfg = self.cfg
        inst = "X-USDT-SWAP"
        T1 = T0 + timedelta(minutes=5)
        T2 = T0 + timedelta(minutes=10)
        state, book = _new_state_book(cfg, cash=5_000_000.0, usdt=10_000.0)
        qs0 = QuoteBook()
        qs0.put(make_quote("okx", inst, "swap", [[100.1, 1000]], [[100.0, 1000]], ts_ms(T0), ts_ms(T0), seq=1))
        spec = {"ct_val": 1.0, "lot_sz": 1.0, "min_sz": 1.0, "mmr": 0.01, "max_lever": 50.0,
                "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}
        book.swap_open("okx", inst, "short", 10, 2.0, qs0, T0, FX, spec=spec, now_ms=ts_ms(T0))
        pos = book.state["positions"][f"okx:{inst}"]
        pos["stop_px_usdt"] = round(100.0 * 1.035, 10)      # hard_stop 3.5%
        pos["extreme_px_usdt"] = 100.0
        state["meta"]["last_run_kst"] = iso_kst(T0)

        # 1회차: 숏 청산 = 매수(asks 소화). 매수호가 잔량 40 코인 → 10% = 4 코인만 체결 (보유 10)
        q1 = make_quote("okx", inst, "swap", [[104.0, 40]], [[103.9, 5000]], ts_ms(T1), ts_ms(T1), seq=2)
        md1 = PerpFakeMD(lambda *a, **k: q1, marks={inst: 104.0}, funding_history={inst: []}, candles={inst: []})
        E.set_order_clock(lambda: ts_ms(T1))
        done1 = E._manage_perps(cfg, md1, book, state, T1, FX, {}, QuoteBook())
        closes1 = [r for r in done1 if r.get("trade_kind") == "swap_close"]
        self.assertEqual(len(closes1), 1)
        r1 = closes1[0]
        self.assertEqual(r1["reason"], "HARD_STOP")
        self.assertTrue(r1["partial"])
        self.assertFalse(r1["closed"])
        self.assertAlmostEqual(r1["contracts"], 4.0)
        self.assertAlmostEqual(r1["qty"], 4.0)
        self.assertEqual(r1["quote_ts_ms"], ts_ms(T1))
        self.assertEqual(r1["order_ts_ms"], ts_ms(T1))
        self.assertEqual(r1["filled_at_ms"], ts_ms(T1))
        pos = book.state["positions"][f"okx:{inst}"]
        self.assertAlmostEqual(pos["contracts"], 6.0)
        self.assertAlmostEqual(pos["size_coin"], 6.0)

        # 2회차: 새 호가(새 타임스탬프·넉넉한 잔량 100) → 남은 6 계약을 새 호가로 전량 청산
        q2 = make_quote("okx", inst, "swap", [[103.8, 100]], [[103.7, 5000]], ts_ms(T2), ts_ms(T2), seq=3)
        md2 = PerpFakeMD(lambda *a, **k: q2, marks={inst: 104.0}, funding_history={inst: []}, candles={inst: []})
        E.set_order_clock(lambda: ts_ms(T2))
        state["meta"]["last_run_kst"] = iso_kst(T1)
        done2 = E._manage_perps(cfg, md2, book, state, T2, FX, {}, QuoteBook())
        closes2 = [r for r in done2 if r.get("trade_kind") == "swap_close"]
        self.assertEqual(len(closes2), 1)
        r2 = closes2[0]
        self.assertTrue(r2["closed"])
        self.assertFalse(r2["partial"])
        self.assertAlmostEqual(r2["contracts"], 6.0)
        self.assertAlmostEqual(r2["qty"], 6.0)
        self.assertEqual(r2["quote_ts_ms"], ts_ms(T2))         # 이전 회차 호가 재사용 아님 — 새 호가
        self.assertNotEqual(r2["quote_id"], r1["quote_id"])
        self.assertEqual(r2["order_ts_ms"], ts_ms(T2))
        self.assertAlmostEqual(r2["levels"][0]["visible"], 100.0)
        self.assertEqual(book.state["positions"], {})
        aud = finals_audit.audit_rows(book.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])

    def test_2b_spot_thin_book_partial_close_then_remaining_next_run_new_quote(self):
        cfg = self.cfg
        T1 = T0 + timedelta(minutes=5)
        T2 = T0 + timedelta(minutes=10)
        state, book = _new_state_book(cfg, cash=5_000_000.0)
        md = UpbitSpotMD()
        tickers = {"KRW-X": {"trade_price": 100.0, "acc_trade_price_24h": 5e9}}
        regime = {"regime": "NEUTRAL", "table": cfg["btc_regime"]["table"]["NEUTRAL"]}
        cand = {"market": "KRW-X", "coin": "X", "score": 85.0, "passed": True, "rejects": []}
        md.set("KRW-X", [[100.0, 100000]], [[99.9, 100000]], ts_ms(T0), seq=1)
        E.set_order_clock(lambda: ts_ms(T0))
        done0 = E._enter_spots(cfg, md, book, state, T0, FX, {}, QuoteBook(), tickers, regime, [cand])
        self.assertEqual(len(done0), 1)
        pos = state["spot_positions"][0]
        qty = float(pos["qty"])
        self.assertGreater(qty, 0)

        # 1회차: 가격 94 < 손절 95 → HARD_STOP, 매수호가 잔량을 qty*5 로 얇게 → 10% = 0.5*qty 만 체결
        tickers["KRW-X"]["trade_price"] = 94.0
        md.set("KRW-X", [[94.0, 100000]], [[93.9, qty * 5.0]], ts_ms(T1), seq=2)
        E.set_order_clock(lambda: ts_ms(T1))
        state["meta"]["last_run_kst"] = iso_kst(T0)
        done1 = E._manage_spots(cfg, md, book, state, T1, FX, {}, QuoteBook(), tickers, regime)
        sells1 = [r for r in done1 if r.get("trade_kind") == "spot_sell"]
        self.assertEqual(len(sells1), 1)
        r1 = sells1[0]
        self.assertTrue(r1["partial"])
        self.assertEqual(r1["reason"], "HARD_STOP")
        self.assertAlmostEqual(r1["qty"], qty * 0.5, places=8)
        self.assertEqual(r1["quote_ts_ms"], ts_ms(T1))
        self.assertEqual(r1["order_ts_ms"], ts_ms(T1))
        self.assertEqual(len(state["spot_positions"]), 1)
        self.assertAlmostEqual(state["spot_positions"][0]["qty"], qty * 0.5, places=8)

        # 2회차: 새 호가(새 타임스탬프·넉넉한 잔량) → 남은 수량 전량 청산
        md.set("KRW-X", [[93.9, 100000]], [[93.8, qty * 100.0]], ts_ms(T2), seq=3)
        E.set_order_clock(lambda: ts_ms(T2))
        state["meta"]["last_run_kst"] = iso_kst(T1)
        done2 = E._manage_spots(cfg, md, book, state, T2, FX, {}, QuoteBook(), tickers, regime)
        sells2 = [r for r in done2 if r.get("trade_kind") == "spot_sell"]
        self.assertEqual(len(sells2), 1)
        r2 = sells2[0]
        self.assertFalse(r2["partial"])
        self.assertAlmostEqual(r2["qty"], qty * 0.5, places=8)
        self.assertEqual(r2["quote_ts_ms"], ts_ms(T2))
        self.assertNotEqual(r2["quote_id"], r1["quote_id"])
        self.assertEqual(state["spot_positions"], [])
        aud = finals_audit.audit_rows(book.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])


# --------------------------------------------------------------------------
# 3. 실행 시작 40초 뒤 주문: 4.9초 호가 통과, 5.1초·39초 거절 (현물·선물·USDT 매수)
# --------------------------------------------------------------------------
class AuditFix2QuoteFreshnessTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.ORDER = ts_ms(T0) + 40_000
        E.set_order_clock(lambda: self.ORDER)

    def tearDown(self):
        E.set_order_clock(None)

    # ---- 현물 ----
    def test_3_spot_40s_after_start_4900_pass_5100_39000_reject(self):
        cfg = self.cfg
        regime = {"regime": "NEUTRAL", "table": cfg["btc_regime"]["table"]["NEUTRAL"]}
        cand = {"market": "KRW-X", "coin": "X", "score": 85.0, "passed": True, "rejects": []}
        tickers = {"KRW-X": {"trade_price": 100.0, "acc_trade_price_24h": 5e9}}

        def run(age_ms):
            state, book = _new_state_book(cfg)
            md = UpbitSpotMD()
            qts = self.ORDER - age_ms
            md.set("KRW-X", [[100.0, 100000]], [[99.9, 100000]], qts, seq=1)
            done = E._enter_spots(cfg, md, book, state, T0, FX, {}, QuoteBook(), tickers, regime, [cand])
            return state, book, done, qts

        # 4.9초 → 통과 (주문 시점 기준 나이를 원장에 기록)
        state, book, done, qts = run(4900)
        self.assertEqual(len(done), 1)
        r = done[0]
        self.assertEqual(r["order_ts_ms"], self.ORDER)
        self.assertEqual(r["filled_at_ms"], self.ORDER)
        self.assertEqual(r["quote_ts_ms"], qts)
        self.assertEqual(r["quote_recv_ms"], qts)
        self.assertEqual(r["age_ts_ms"], 4900)
        self.assertEqual(r["age_recv_ms"], 4900)
        self.assertEqual(r["age_ms"], 4900)
        self.assertEqual(len(state["spot_positions"]), 1)
        self.assertTrue(finals_audit.audit_rows(book.ledger.rows)["ok"])

        # 5.1초 → 거절 (STALE_QUOTE)
        state, book, done, _ = run(5100)
        self.assertEqual(done, [])
        self.assertEqual(state["spot_positions"], [])
        rej = [x for x in book.ledger.rows if x.get("event") == "ENTRY_REJECTED"]
        self.assertTrue(rej)
        self.assertIn("STALE_QUOTE", rej[-1]["detail"])
        self.assertIn("5100", rej[-1]["detail"])

        # 39초 → 거절. 보완 전에는 회차 시작 시각(T0) 기준 나이 1초로 보여 통과했던 호가다.
        state, book, done, qts = run(39_000)
        self.assertEqual(qts - ts_ms(T0), 1000)      # 회차 시작 기준으로는 1초 나이(구버그 통과 조건)
        self.assertEqual(done, [])
        self.assertEqual(state["spot_positions"], [])
        rej = [x for x in book.ledger.rows if x.get("event") == "ENTRY_REJECTED"]
        self.assertTrue(rej)
        self.assertIn("STALE_QUOTE", rej[-1]["detail"])
        self.assertIn("39000", rej[-1]["detail"])

    # ---- 선물 ----
    def _perp_setup(self, inst="X-USDT-SWAP", ct=1.0):
        cfg = self.cfg
        api = FakeOkxAPI([_inst(inst, ct, 1, 1)])
        md = _mk_market(cfg, api)
        state, book = _new_state_book(cfg, cash=5_000_000.0, usdt=10_000.0)
        swaps = {"X": {"inst_id": inst, "ct_val": float(ct), "lot_sz": 1.0, "min_sz": 1.0,
                       "tick_sz": 0.01, "max_lever": 50.0}}
        tickers = {inst: {"last": 100.0, "ask": 100.1, "bid": 100.0, "vol_ccy24h": 1e7, "ts": ts_ms(T0)}}
        oi = {inst: {"oi_usd": 5e6, "oi": 1e6}}
        tiers = {"X-USDT": [{"tier": "1", "mmr": 0.01, "max_lever": 50.0, "max_sz": 1e9, "min_sz": 0.0}]}
        regime = {"regime": "NEUTRAL", "table": cfg["btc_regime"]["table"]["NEUTRAL"]}
        return api, md, state, book, swaps, tickers, oi, tiers, regime

    def _enter_perp_with_ts(self, ts_list, ct=1.0):
        cfg = self.cfg
        api, md, state, book, swaps, tickers, oi, tiers, regime = self._perp_setup(ct=ct)
        api.set_book("X-USDT-SWAP", [[100.1, 1000]], [[100.0, 1000]], list(ts_list), seq=1)

        def quote_fn(inst_id, recv_ms=None, depth=20, ct_val=None):
            return md.okx_quote(inst_id, recv_ms=recv_ms, depth=depth, ct_val=ct_val)

        p_md = PerpFakeMD(quote_fn, swaps=swaps, tickers=tickers, oi=oi, tiers=tiers)
        base = [{"coin": "X", "okx_inst": "X-USDT-SWAP", "okx_ct_val": float(ct),
                 "score_short": 70.0, "side": "short"}]
        # recv_ms 도 발행시각과 같은 나이로 고정한다(market.okx_quote 의 time.time → ORDER-age)
        class _T:
            def __init__(self, ms):
                self.ms = ms

            def time(self):
                return self.ms / 1000.0

            def monotonic(self):
                return self.ms / 1000.0

            def sleep(self, *_a):
                pass

        with mock.patch.object(market, "time", _T(ts_list[0])), \
                mock.patch.object(st.prelim, "build_short_candidates", return_value=base):
            done = E._enter_perps(cfg, p_md, book, state, T0, FX, {}, QuoteBook(), regime, [])
        return state, book, done

    def test_3_perp_40s_after_start_4900_pass_5100_39000_reject(self):
        # 4.9초 → 후보 깊이 점검·주문 모두 통과
        state, book, done = self._enter_perp_with_ts([self.ORDER - 4900, self.ORDER - 4900])
        self.assertEqual(len(done), 1)
        r = done[0]
        self.assertEqual(r["trade_kind"], "swap_open")
        self.assertEqual(r["order_ts_ms"], self.ORDER)
        self.assertEqual(r["filled_at_ms"], self.ORDER)
        self.assertEqual(r["quote_ts_ms"], self.ORDER - 4900)
        self.assertEqual(r["age_ts_ms"], 4900)
        self.assertEqual(r["age_recv_ms"], 4900)
        self.assertIn("okx:X-USDT-SWAP", book.state["positions"])
        self.assertTrue(finals_audit.audit_rows(book.ledger.rows)["ok"])

        # 5.1초: 후보 호가부터 5초 초과 → 깊이 점검에서 거절(진입 없음)
        state, book, done = self._enter_perp_with_ts([self.ORDER - 5100, self.ORDER - 5100])
        self.assertEqual(done, [])
        self.assertEqual(book.state["positions"], {})

        # 39초: 회차 시작 기준 1초 나이(구버그 통과)였지만 주문 시점 기준 39초 → 거절
        state, book, done = self._enter_perp_with_ts([self.ORDER - 39_000, self.ORDER - 39_000])
        self.assertEqual(done, [])
        self.assertEqual(book.state["positions"], {})

        # 후보 호가는 신선(0.1초)했지만 주문 직전 재조회 호가가 5.1초/39초 → 주문 순간 STALE_QUOTE 거절
        for age in (5100, 39_000):
            state, book, done = self._enter_perp_with_ts([self.ORDER - 100, self.ORDER - age])
            self.assertEqual(done, [])
            self.assertEqual(book.state["positions"], {})
            rej = [x for x in book.ledger.rows if x.get("event") == "ENTRY_REJECTED"]
            self.assertTrue(rej, f"age {age}: ENTRY_REJECTED 없음")
            self.assertIn("STALE_QUOTE", rej[-1]["detail"])
            self.assertIn(str(age), rej[-1]["detail"])

    # ---- 증거금용 USDT 매수 ----
    def test_3_usdt_margin_buy_40s_after_start_4900_pass_5100_reject(self):
        cfg = self.cfg

        def run(age_ms):
            state, book = _new_state_book(cfg)
            md = UpbitSpotMD()
            qts = self.ORDER - age_ms
            md.set("KRW-USDT", [[1350.0, 1000000]], [[1349.0, 1000000]], qts, seq=1)
            qs = QuoteBook()
            marks = {}
            ok = E._ensure_okx_usdt(cfg, md, book, state, T0, FX, qs, 100.0, marks)
            return state, book, ok

        state, book, ok = run(4900)
        self.assertTrue(ok)
        buys = [r for r in book.ledger.rows if r.get("trade_kind") == "spot_buy"]
        self.assertEqual(len(buys), 1)
        b = buys[0]
        self.assertEqual(b["symbol"], "KRW-USDT")
        self.assertEqual(b["reason"], "PERP_FUNDING")
        self.assertEqual(b["order_ts_ms"], self.ORDER)
        self.assertEqual(b["filled_at_ms"], self.ORDER)
        self.assertEqual(b["age_ts_ms"], 4900)
        self.assertEqual(b["age_recv_ms"], 4900)
        self.assertEqual(b["quote_ts_ms"], self.ORDER - 4900)
        self.assertTrue(finals_audit.audit_rows(book.ledger.rows)["ok"])

        state, book, ok = run(5100)
        self.assertFalse(ok)
        self.assertEqual(book.state["transit"], [])
        rej = [x for x in book.ledger.rows if x.get("event") == "USDT_FUNDING_REJECTED"]
        self.assertTrue(rej)
        self.assertIn("STALE_QUOTE", rej[-1]["detail"])


# --------------------------------------------------------------------------
# 4. 호가를 받은 뒤 7초가 지나 주문하면 거절하거나 새 호가를 받는지
# --------------------------------------------------------------------------
class AuditFix2QuoteRefetchTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.ORDER = ts_ms(T0) + 7000
        E.set_order_clock(lambda: self.ORDER)

    def tearDown(self):
        E.set_order_clock(None)

    def test_4_quote_then_7s_later_order_refetches_or_rejects_spot(self):
        cfg = self.cfg
        regime = {"regime": "NEUTRAL", "table": cfg["btc_regime"]["table"]["NEUTRAL"]}
        cand = {"market": "KRW-X", "coin": "X", "score": 85.0, "passed": True, "rejects": []}
        tickers = {"KRW-X": {"trade_price": 100.0, "acc_trade_price_24h": 5e9}}

        # (a) 받은 호가(7초 전)가 그대로 돌아오면 → STALE_QUOTE 거절
        state, book = _new_state_book(cfg)
        md = UpbitSpotMD()
        md.set("KRW-X", [[100.0, 100000]], [[99.9, 100000]], self.ORDER - 7000, seq=1)
        done = E._enter_spots(cfg, md, book, state, T0, FX, {}, QuoteBook(), tickers, regime, [cand])
        self.assertEqual(done, [])
        self.assertEqual(state["spot_positions"], [])
        rej = [x for x in book.ledger.rows if x.get("event") == "ENTRY_REJECTED"]
        self.assertTrue(rej)
        self.assertIn("STALE_QUOTE", rej[-1]["detail"])
        self.assertIn("7000", rej[-1]["detail"])

        # (b) 주문 직전 재조회에서 새 호가(0.15초 전 수신)를 받으면 → 새 호가로 체결
        state, book = _new_state_book(cfg)
        md = UpbitSpotMD()
        md.set("KRW-X", [[100.5, 100000]], [[100.4, 100000]], self.ORDER - 150, seq=2)
        done = E._enter_spots(cfg, md, book, state, T0, FX, {}, QuoteBook(), tickers, regime, [cand])
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0]["quote_ts_ms"], self.ORDER - 150)   # 7초 전 호가가 아닌 새 호가
        self.assertEqual(done[0]["age_ts_ms"], 150)
        self.assertEqual(done[0]["order_ts_ms"], self.ORDER)
        self.assertAlmostEqual(done[0]["price"], 100.5)
        self.assertTrue(finals_audit.audit_rows(book.ledger.rows)["ok"])

    def test_4_quote_then_7s_later_order_refetches_or_rejects_perp(self):
        cfg = self.cfg
        api = FakeOkxAPI([_inst("X-USDT-SWAP", 1, 1, 1)])
        md = _mk_market(cfg, api)
        swaps = {"X": {"inst_id": "X-USDT-SWAP", "ct_val": 1.0, "lot_sz": 1.0, "min_sz": 1.0,
                       "tick_sz": 0.01, "max_lever": 50.0}}
        tickers = {"X-USDT-SWAP": {"last": 100.0, "ask": 100.1, "bid": 100.0, "vol_ccy24h": 1e7,
                                   "ts": ts_ms(T0)}}
        oi = {"X-USDT-SWAP": {"oi_usd": 5e6, "oi": 1e6}}
        tiers = {"X-USDT": [{"tier": "1", "mmr": 0.01, "max_lever": 50.0, "max_sz": 1e9, "min_sz": 0.0}]}
        regime = {"regime": "NEUTRAL", "table": cfg["btc_regime"]["table"]["NEUTRAL"]}
        base = [{"coin": "X", "okx_inst": "X-USDT-SWAP", "okx_ct_val": 1.0, "score_short": 70.0,
                 "side": "short"}]

        class _T:
            def __init__(self, ms):
                self.ms = ms

            def time(self):
                return self.ms / 1000.0

            def monotonic(self):
                return self.ms / 1000.0

            def sleep(self, *_a):
                pass

        def quote_fn(inst_id, recv_ms=None, depth=20, ct_val=None):
            return md.okx_quote(inst_id, recv_ms=recv_ms, depth=depth, ct_val=ct_val)

        # (a) 후보·주문 모두 7초 전 호가 → 거절(진입 없음)
        state, book = _new_state_book(cfg, cash=5_000_000.0, usdt=10_000.0)
        api.set_book("X-USDT-SWAP", [[100.1, 1000]], [[100.0, 1000]], [self.ORDER - 7000, self.ORDER - 7000], seq=1)
        p_md = PerpFakeMD(quote_fn, swaps=swaps, tickers=tickers, oi=oi, tiers=tiers)
        with mock.patch.object(market, "time", _T(self.ORDER - 7000)), \
                mock.patch.object(st.prelim, "build_short_candidates", return_value=base):
            done = E._enter_perps(cfg, p_md, book, state, T0, FX, {}, QuoteBook(), regime, [])
        self.assertEqual(done, [])
        self.assertEqual(book.state["positions"], {})

        # (b) 후보 호가는 7초 전(깊이 점검 거절), 주문 직전 재조회가 새 호가여도 → 후보 단계에서 이미 차단
        state, book = _new_state_book(cfg, cash=5_000_000.0, usdt=10_000.0)
        api.set_book("X-USDT-SWAP", [[100.1, 1000]], [[100.0, 1000]], [self.ORDER - 7000, self.ORDER - 100], seq=2)
        p_md = PerpFakeMD(quote_fn, swaps=swaps, tickers=tickers, oi=oi, tiers=tiers)
        with mock.patch.object(market, "time", _T(self.ORDER - 7000)), \
                mock.patch.object(st.prelim, "build_short_candidates", return_value=base):
            done = E._enter_perps(cfg, p_md, book, state, T0, FX, {}, QuoteBook(), regime, [])
        self.assertEqual(done, [])
        self.assertEqual(book.state["positions"], {})

        # (c) 후보 호가는 신선, 주문 직전 재조회에서 새 호가(0.2초 전) → 새 호가로 체결
        state, book = _new_state_book(cfg, cash=5_000_000.0, usdt=10_000.0)
        api.set_book("X-USDT-SWAP", [[100.1, 1000]], [[100.0, 1000]], [self.ORDER - 200, self.ORDER - 200], seq=3)
        p_md = PerpFakeMD(quote_fn, swaps=swaps, tickers=tickers, oi=oi, tiers=tiers)
        with mock.patch.object(market, "time", _T(self.ORDER - 200)), \
                mock.patch.object(st.prelim, "build_short_candidates", return_value=base):
            done = E._enter_perps(cfg, p_md, book, state, T0, FX, {}, QuoteBook(), regime, [])
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0]["quote_ts_ms"], self.ORDER - 200)
        self.assertEqual(done[0]["order_ts_ms"], self.ORDER)
        self.assertEqual(done[0]["age_ts_ms"], 200)
        self.assertEqual(done[0]["age_recv_ms"], 200)
        self.assertTrue(finals_audit.audit_rows(book.ledger.rows)["ok"])


# --------------------------------------------------------------------------
# 5. 펀딩 조회 실패 중 청산 → 조회 복구 후 실제 정산 시각·요율로 backfill (중복 방지)
# --------------------------------------------------------------------------
class AuditFix3FundingBackfillTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        E.set_order_clock(None)

    def tearDown(self):
        E.set_order_clock(None)

    def test_5_funding_fail_during_close_then_backfill_real_time_rate_no_duplicate(self):
        cfg = self.cfg
        inst = "X-USDT-SWAP"
        FT = ts_ms(T0) + 8 * 3600_000            # 17:00 KST 펀딩 정산 시각
        T1 = to_kst("2027-01-03T17:01:00+09:00")  # 청산 시각
        T2 = to_kst("2027-01-03T17:06:00+09:00")  # 조회 복구 회차
        T3 = to_kst("2027-01-03T17:11:00+09:00")  # 중복 방지 확인 회차
        state, book = _new_state_book(cfg, cash=5_000_000.0, usdt=10_000.0)

        qs0 = QuoteBook()
        qs0.put(make_quote("okx", inst, "swap", [[100.1, 1000]], [[100.0, 1000]], ts_ms(T0), ts_ms(T0), seq=1))
        spec = {"ct_val": 1.0, "lot_sz": 1.0, "min_sz": 1.0, "mmr": 0.01, "max_lever": 50.0,
                "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}
        book.swap_open("okx", inst, "short", 10, 2.0, qs0, T0, FX, spec=spec, now_ms=ts_ms(T0))
        pos = book.state["positions"][f"okx:{inst}"]
        pos["stop_px_usdt"] = round(100.0 * 1.035, 10)
        pos["extreme_px_usdt"] = 100.0
        state["meta"]["last_run_kst"] = iso_kst(T0)

        # ---- 1회차(17:01): 펀딩 내역 조회 실패 + 가격 상승으로 HARD_STOP 청산 ----
        q1 = make_quote("okx", inst, "swap", [[104.0, 100]], [[103.9, 1000]], ts_ms(T1), ts_ms(T1), seq=2)
        md_fail = PerpFakeMD(lambda *a, **k: q1, marks={inst: 104.0},
                             funding_history={inst: None}, candles={inst: []})
        E.set_order_clock(lambda: ts_ms(T1))
        done1 = E._manage_perps(cfg, md_fail, book, state, T1, FX, {}, QuoteBook())
        # 청산은 막지 않는다
        closes = [r for r in done1 if r.get("trade_kind") == "swap_close"]
        self.assertEqual(len(closes), 1)
        self.assertTrue(closes[0]["closed"])
        self.assertAlmostEqual(closes[0]["qty"], 10.0)
        self.assertEqual(closes[0]["reason"], "HARD_STOP")
        self.assertEqual(book.state["positions"], {})
        events = [r.get("event") for r in book.ledger.rows if r.get("type") == "event"]
        self.assertIn("FUNDING_HISTORY_FAILED", events)
        # 아직 펀딩 원장 줄은 없다
        self.assertEqual([r for r in book.ledger.rows if r.get("type") == "funding"], [])
        # 미정산 구간이 state 에 저장됐다 (심볼·사이드·포지션/청산 시각·from/to·수량·position_id·중복 방지 키)
        pend = state["pending_funding_settlements"]
        self.assertEqual(len(pend), 1)
        rec = pend[0]
        self.assertEqual(rec["symbol"], inst)
        self.assertEqual(rec["side"], "short")
        self.assertEqual(rec["position_id"], f"okx:{inst}:{ts_ms(T0)}")
        self.assertEqual(rec["from_ms"], ts_ms(T0))
        self.assertEqual(rec["to_ms"], ts_ms(T1))
        self.assertEqual(rec["last_settled_ms"], ts_ms(T0))
        self.assertAlmostEqual(rec["closed_qty_coin"], 10.0)
        self.assertAlmostEqual(rec["remaining_qty_coin"], 0.0)
        self.assertEqual(rec["status"], "PENDING_FUNDING_BACKFILL")
        self.assertEqual(rec["close_seqs"], [closes[0]["seq"]])
        self.assertEqual(rec["created_kst"], iso_kst(T1))
        self.assertTrue(finals_audit.audit_rows(book.ledger.rows)["ok"])
        usdt_after_close = book.asset_balance("okx", "USDT")
        funding_usdt_before = book.state["totals"]["funding_usdt"]
        funding_krw_before = book.state["totals"]["funding_krw"]
        # 히스토리에는 개시 시각(09:00) 정산 줄도 함께 온다 → 최이전 시각 <= from_ms 이므로 구간 전체가 확인된다
        hist_row = {"fundingTime": str(FT), "realizedRate": "0.0001", "fundingRate": "0.0001"}
        hist_prev = {"fundingTime": str(ts_ms(T0)), "realizedRate": "0.0003"}
        px_at = 100.0
        candle = {"ts": FT, "o": 100.0, "h": 100.0, "l": 100.0, "c": px_at, "confirm": True}
        md_ok = PerpFakeMD(lambda *a, **k: q1, marks={inst: 104.0},
                           funding_history={inst: [hist_prev, hist_row]}, candles={inst: [candle]})
        done2 = E._manage_perps(cfg, md_ok, book, state, T2, FX, {}, QuoteBook())   # 포지션 없음 → backfill 만
        fund_rows = [r for r in done2 if r.get("type") == "funding"]
        self.assertEqual(len(fund_rows), 1)
        fr = fund_rows[0]
        self.assertTrue(fr["funding_backfill"])
        self.assertEqual(fr["backfill_kind"], "FUNDING_BACKFILL")
        self.assertEqual(fr["funding_target"], "closed_portion")
        self.assertEqual(fr["funding_time_ms"], FT)
        self.assertEqual(fr["funding_time_kst"], iso_kst(to_kst("2027-01-03T17:00:00+09:00")))
        self.assertAlmostEqual(fr["realized_rate"], 0.0001)
        self.assertAlmostEqual(fr["mark_px"], px_at)
        self.assertAlmostEqual(fr["qty_coin"], 10.0)
        # 숏 + 양수 요율 → 수취: +10코인 × 100달러 × 0.0001 = +0.1 USDT
        self.assertAlmostEqual(fr["amount_usdt"], 0.1, places=10)
        self.assertAlmostEqual(fr["amount_krw"], 0.1 * FX["fx_krw"], places=4)
        self.assertEqual(fr["dedupe_key"], f"okx|{inst}|{FT}|okx:{inst}:{ts_ms(T0)}|closed_portion")
        self.assertEqual(fr["position_id"], f"okx:{inst}:{ts_ms(T0)}")
        self.assertEqual(fr["close_seqs"], [closes[0]["seq"]])
        # 잔고·funding_krw 통계에 일관되게 반영
        self.assertAlmostEqual(book.asset_balance("okx", "USDT"), usdt_after_close + 0.1, places=8)
        self.assertAlmostEqual(book.state["totals"]["funding_usdt"], funding_usdt_before + 0.1, places=10)
        self.assertAlmostEqual(book.state["totals"]["funding_krw"],
                               funding_krw_before + 0.1 * FX["fx_krw"], places=5)
        # 완료된 구간은 큐에서 제거, 중복 방지 키는 state 에 보관
        self.assertEqual(state["pending_funding_settlements"], [])
        self.assertIn(fr["dedupe_key"], state["funding_backfill_done"])
        self.assertTrue(finals_audit.audit_rows(book.ledger.rows)["ok"])

        # ---- 3회차(17:11): 조회가 계속 성공해도 중복 정산 없음 ----
        done3 = E._manage_perps(cfg, md_ok, book, state, T3, FX, {}, QuoteBook())
        self.assertEqual([r for r in done3 if r.get("type") == "funding"], [])
        self.assertEqual(len([r for r in book.ledger.rows if r.get("type") == "funding"]), 1)
        # 같은 구간 레코드를 다시 큐에 넣어도 중복 방지 키로 다시 append 하지 않는다
        dup = dict(rec, settled_times=[], status="PENDING_FUNDING_BACKFILL")
        state["pending_funding_settlements"] = [dup]
        done4 = E._manage_perps(cfg, md_ok, book, state, T3 + timedelta(minutes=5), FX, {}, QuoteBook())
        self.assertEqual([r for r in done4 if r.get("type") == "funding"], [])
        self.assertEqual(len([r for r in book.ledger.rows if r.get("type") == "funding"]), 1)
        self.assertEqual(state["pending_funding_settlements"], [])   # 구간은 완료 처리되어 제거
        self.assertAlmostEqual(book.asset_balance("okx", "USDT"), usdt_after_close + 0.1, places=8)
        aud = finals_audit.audit_rows(book.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])

    def test_5b_backfill_for_still_open_remainder_goes_to_position_funding(self):
        """부분 청산 뒤 아직 보유 중인 잔여분의 미정산 펀딩은 포지션 funding_usdt 로 돌아간다."""
        cfg = self.cfg
        inst = "X-USDT-SWAP"
        FT = ts_ms(T0) + 8 * 3600_000
        T1 = to_kst("2027-01-03T17:01:00+09:00")
        T2 = to_kst("2027-01-03T17:06:00+09:00")
        state, book = _new_state_book(cfg, cash=5_000_000.0, usdt=10_000.0)
        qs0 = QuoteBook()
        qs0.put(make_quote("okx", inst, "swap", [[100.1, 1000]], [[100.0, 1000]], ts_ms(T0), ts_ms(T0), seq=1))
        spec = {"ct_val": 1.0, "lot_sz": 1.0, "min_sz": 1.0, "mmr": 0.01, "max_lever": 50.0,
                "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}
        book.swap_open("okx", inst, "short", 10, 2.0, qs0, T0, FX, spec=spec, now_ms=ts_ms(T0))
        pos = book.state["positions"][f"okx:{inst}"]
        pos["stop_px_usdt"] = round(100.0 * 1.035, 10)
        pos["extreme_px_usdt"] = 100.0
        state["meta"]["last_run_kst"] = iso_kst(T0)

        # 매수호가 잔량 40 → 10% = 4 코인만 부분 청산 (잔여 6 코인 유지). 펀딩 조회는 실패.
        q1 = make_quote("okx", inst, "swap", [[104.0, 40]], [[103.9, 1000]], ts_ms(T1), ts_ms(T1), seq=2)
        md_fail = PerpFakeMD(lambda *a, **k: q1, marks={inst: 104.0},
                             funding_history={inst: None}, candles={inst: []})
        E.set_order_clock(lambda: ts_ms(T1))
        done1 = E._manage_perps(cfg, md_fail, book, state, T1, FX, {}, QuoteBook())
        c1 = [r for r in done1 if r.get("trade_kind") == "swap_close"]
        self.assertEqual(len(c1), 1)
        self.assertFalse(c1[0]["closed"])
        rec = state["pending_funding_settlements"][0]
        self.assertAlmostEqual(rec["closed_qty_coin"], 4.0)
        self.assertAlmostEqual(rec["remaining_qty_coin"], 6.0)

        # 조회 복구 → 청산 몫 4코인은 USDT 지갑, 보유 잔여 6코인은 포지션 funding_usdt 에 반영
        hist_row = {"fundingTime": str(FT), "realizedRate": "0.0001"}
        hist_prev = {"fundingTime": str(ts_ms(T0)), "realizedRate": "0.0003"}
        candle = {"ts": FT, "o": 100.0, "h": 100.0, "l": 100.0, "c": 100.0, "confirm": True}
        q2 = make_quote("okx", inst, "swap", [[104.0, 1000]], [[103.9, 1000]], ts_ms(T2), ts_ms(T2), seq=3)
        # 시세는 손절선(103.5) 아래로 내려 추가 청산이 없게 한다 — backfill 효과만 분리해 확인
        md_ok = PerpFakeMD(lambda *a, **k: q2, marks={inst: 100.5},
                           funding_history={inst: [hist_prev, hist_row]}, candles={inst: [candle]})
        usdt_before = book.asset_balance("okx", "USDT")
        done2 = E._manage_perps(cfg, md_ok, book, state, T2, FX, {}, QuoteBook())
        fund_rows = [r for r in done2 if r.get("type") == "funding"]
        self.assertEqual(len(fund_rows), 2)
        by_target = {r["funding_target"]: r for r in fund_rows}
        self.assertIn("closed_portion", by_target)
        self.assertIn("open_remainder", by_target)
        self.assertAlmostEqual(by_target["closed_portion"]["amount_usdt"], 4.0 * 100.0 * 0.0001, places=10)
        self.assertAlmostEqual(by_target["open_remainder"]["amount_usdt"], 6.0 * 100.0 * 0.0001, places=10)
        self.assertAlmostEqual(book.asset_balance("okx", "USDT"), usdt_before + 0.04, places=8)
        pos2 = book.state["positions"][f"okx:{inst}"]
        self.assertAlmostEqual(pos2["funding_usdt"], 0.06, places=10)
        self.assertEqual(pos2["last_funding_ms"], FT)
        aud = finals_audit.audit_rows(book.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
