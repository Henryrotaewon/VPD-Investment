#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
전략 v1.5 (2027-01-01) 시험 — 코인원 0% KRW 현물 스마트 라우팅.

1) config: fees.coinone_krw_taker_pct 0.0 · exchange.coinone_base_url · spot_routing 블록(사양 그대로) +
   기존 안전장치(entry_guards·depth_check·스프레드 0.50%·하드스톱 −5.0%·쿨다운) 불변 확인.
2) market: 코인원 공개 오더북 v2·티커 v2(ticker_new) 파싱 — 표준 quote 스키마(venue=coinone, ts_ms/recv_ms/
   quote_id/asks/bids) · quote_volume(24h KRW) · 실패 응답 None.
3) strategy.pick_spot_venue: 실효 매수 총비용(ask VWAP × (1+수수료+0.05%)) 비교 —
   WLD처럼 코인원이 0.05%p 이상 유리하면 coinone, allowlist 밖(NEAR/RITUAL/ATH)·거래대금<10억·스프레드>0.50%·
   깊이(99%/0.35%) 부족·5초 신선도 밖·edge<0.05%p 이면 upbit 폴백.
4) core.Book coinone 현물 매수(수수료 0.0% + 추가비용 0.05%)·매도·평가(audit 재계산 ok) — 원장 잔고 재계산 오차 0.
5) 코인원 KRW 브릿지(공정성): 업비트 KRW→USDT 매수(0.05%+0.05%) → 업비트→코인원 USDT TRC-20 전송
   15분 잠금·출금 수수료(공식 0 / 확인 불가 시 2 USDT 대체값+원장 문구) → 도착 전 사용 불가(transit)
   → 도착 후 코인원 KRW-USDT 매도(0%+0.05%) → coinone KRW 풀. audit ok.
6) run_cycle 통합: 코인원 풀이 있으면 WLD 를 코인원에서 매수(0% 수수료·route_edge_pct 기록·bid1 마크) →
   하락 시 코인원 최우선 매수호가로 HARD_STOP 매도·24h 쿨다운·audit ok.
   코인원 풀이 0원(1R 원장 상태)이면 무비용 이체 없이 업비트로 폴백(SPOT_ROUTE_FALLBACK 이벤트, transfer 줄 없음).
"""
from __future__ import annotations

import copy
import math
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
from core import Book, Ledger, QuoteBook, make_quote, to_kst, ts_ms, iso_kst, floor_step  # noqa: E402
import audit as finals_audit  # noqa: E402
import engine as E  # noqa: E402
import market as M  # noqa: E402
import strategy as st  # noqa: E402
from test_fx_5min_eval import CycleFakeMD  # noqa: E402

KST = timezone(timedelta(hours=9))
T0 = to_kst("2027-01-01T21:10:00+09:00")     # 1R 진행 중 · 워밍업 해제(21:00) 뒤
FX = {"fx_krw": 1347.0, "source": "test"}
DAY_MS = 86_400_000


# --------------------------------------------------------------------------
# 공용 도우미
# --------------------------------------------------------------------------
def _q(venue, market, ask, bid, ts_ms_=None, recv_ms_=None, sz=1e9, asks=None, bids=None, seq=1):
    ts = ts_ms(T0) if ts_ms_ is None else int(ts_ms_)
    rc = ts if recv_ms_ is None else int(recv_ms_)
    a = asks if asks is not None else [[ask, sz]]
    b = bids if bids is not None else [[bid, sz]]
    return make_quote(venue, market, "spot", a, b, ts, rc, seq=seq)


def _ticker(vol24=1.99e9, last=316.0):
    return {"venue": "coinone", "market": "KRW-WLD", "symbol": "WLD", "last": last,
            "quote_volume": vol24, "quote_volume_24h_krw": vol24, "ts_ms": ts_ms(T0), "recv_ms": ts_ms(T0)}


# WLD 실측 느낌의 두 거래소 호가: 업비트 스프레드 0.316% vs 코인원 0.126% → 코인원 실효비용 약 0.145%p 유리
UP_WLD = (100.158, 99.842)
CO_WLD = (100.063, 99.937)


# --------------------------------------------------------------------------
# 1. config + 안전장치 불변
# --------------------------------------------------------------------------
class V15ConfigTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()

    def test_config_spot_routing_and_guards_unchanged(self):
        cfg = self.cfg
        self.assertEqual(cfg["fees"]["coinone_krw_taker_pct"], 0.0)
        self.assertEqual(cfg["fees"]["upbit_krw_taker_pct"], 0.05)
        self.assertEqual(cfg["fees"]["bithumb_krw_taker_pct"], 0.04)
        self.assertEqual(cfg["fees"]["okx_usdt_swap_taker_pct"], 0.05)
        self.assertEqual(cfg["fees"]["extra_cost_pct_per_side"], 0.05)
        self.assertEqual(cfg["exchange"]["coinone_base_url"], "https://api.coinone.co.kr")
        self.assertEqual(cfg["exchange"]["upbit_base_url"], "https://api.upbit.com")
        sr = cfg["spot_routing"]
        self.assertTrue(sr["enabled"])
        self.assertTrue(sr["coinone_enabled"])
        self.assertEqual(sr["coinone_allowlist"], ["BTC", "ETH", "SOL", "XRP", "DOGE", "WLD"])
        self.assertEqual(sr["coinone_min_vol24_krw"], 1000000000)
        self.assertAlmostEqual(sr["coinone_max_spread_pct"], 0.50)
        self.assertAlmostEqual(sr["coinone_min_edge_pct"], 0.05)
        self.assertIn("0.05%p", sr["note"])
        # fees.note 에 코인원 0% 연결 완료 사실 반영(기존 문구 불변 포함)
        self.assertIn("코인원", cfg["fees"]["note"])
        self.assertIn("v1.5", cfg["fees"]["note"])
        self.assertIn("support.bithumb.com", cfg["fees"]["note"])
        # 기존 안전장치·값 1줄도 완화 없음
        dc = cfg["universe"]["depth_check"]
        self.assertTrue(dc["enabled"])
        self.assertAlmostEqual(dc["min_fill_ratio"], 0.99)
        self.assertAlmostEqual(dc["max_impact_pct"], 0.35)
        self.assertEqual(dc["max_age_ms"], 5000)
        self.assertAlmostEqual(cfg["universe"]["max_spread_pct"], 0.50)
        self.assertAlmostEqual(cfg["risk"]["hard_stop_pct"], 5.0)
        self.assertEqual(cfg["quote_rules"]["level_use_fraction"], 0.10)
        self.assertEqual(cfg["quote_rules"]["max_entry_age_ms"], 5000)
        g = cfg["entry_guards"]
        self.assertTrue(g["quote_5s_order_time_verified"])
        self.assertTrue(g["perp_ctval_unit_verified"])
        self.assertEqual(cfg["risk"]["cooldowns"],
                         {"after_stop_hours": 24.0, "after_rotation_hours": 12.0, "after_time_stop_hours": 12.0})
        # 거래소 목록: core.VENUES 에 coinone 추가, core.FEE_RATES 실거래소 목록은 기존 3곳 그대로(기존 시험 호환)
        self.assertIn("coinone", core.VENUES)
        self.assertNotIn("coinone", core.FEE_RATES)
        # 엔진 수수료 표에는 코인원 0% 가 들어간다
        fr = E.fee_rates(cfg)
        self.assertEqual(fr["coinone"], 0.0)
        self.assertEqual(fr["upbit"], 0.0005)
        self.assertEqual(E.extra_rate(cfg), 0.0005)


# --------------------------------------------------------------------------
# 2. 코인원 오더북·티커 파싱 (실측 응답 구조)
# --------------------------------------------------------------------------
RAW_COINONE_OB = {
    "result": "success", "error_code": "0", "timestamp": 1798804287777, "id": "1798804287777001",
    "quote_currency": "KRW", "target_currency": "BTC", "order_book_unit": "0.0",
    "bids": [{"price": "66860000", "qty": "0.18880882"}, {"price": "66850000", "qty": "0.25376721"}],
    "asks": [{"price": "66880000", "qty": "0.16083747"}, {"price": "66870000", "qty": "0.08182341"}],
}
RAW_COINONE_TK = {
    "result": "success", "error_code": "0", "server_time": 1798804288807,
    "tickers": [{"quote_currency": "krw", "target_currency": "btc", "timestamp": 1798804282040,
                 "high": "68810000.0", "low": "65900000.0", "first": "68580000.0", "last": "66870000.0",
                 "quote_volume": "45469116531.5285", "target_volume": "679.56941356",
                 "best_asks": [{"price": "66870000.0", "qty": "0.08182341"}]}],
}


class V15CoinoneParseTest(unittest.TestCase):
    def test_orderbook_and_ticker_parse(self):
        recv = 1798804288000
        q = M.parse_coinone_orderbook(RAW_COINONE_OB, "KRW-BTC", recv)
        self.assertIsNotNone(q)
        self.assertEqual(q["venue"], "coinone")
        self.assertEqual(q["symbol"], "KRW-BTC")
        self.assertEqual(q["kind"], "spot")
        self.assertEqual(q["ts_ms"], 1798804287777)
        self.assertEqual(q["recv_ms"], recv)
        self.assertEqual(q["quote_id"], "coinone:KRW-BTC:1798804287777:1798804287777001")
        # asks 오름차순·bids 내림차순 정렬 (원본 asks 는 역순으로 들어와도)
        self.assertEqual(q["asks"][0][0], 66870000.0)
        self.assertEqual(q["asks"][1][0], 66880000.0)
        self.assertEqual(q["bids"][0][0], 66860000.0)
        self.assertEqual(q["bids"][0][1], 0.18880882)
        # 실패·미상장·빈 호가 → None
        self.assertIsNone(M.parse_coinone_orderbook({"result": "error", "error_code": "108",
                                                     "errorMsg": "Unknown CryptoCurrency"}, "RITUAL", recv))
        self.assertIsNone(M.parse_coinone_orderbook({"result": "success", "timestamp": 1, "asks": [], "bids": []},
                                                    "BTC", recv))
        # 티커
        t = M.parse_coinone_ticker(RAW_COINONE_TK, "BTC", recv)
        self.assertIsNotNone(t)
        self.assertEqual(t["venue"], "coinone")
        self.assertEqual(t["market"], "KRW-BTC")
        self.assertEqual(t["last"], 66870000.0)
        self.assertAlmostEqual(t["quote_volume"], 45469116531.5285, places=4)
        self.assertAlmostEqual(t["quote_volume_24h_krw"], 45469116531.5285, places=4)
        self.assertEqual(t["ts_ms"], 1798804282040)
        self.assertEqual(t["recv_ms"], recv)
        self.assertIsNone(M.parse_coinone_ticker({"result": "error", "error_code": "108"}, "RITUAL", recv))

    def test_market_adapter_endpoints_and_coinone_base_url(self):
        cfg = E.load_config()
        md = M.FinalsMarket(cfg)
        self.assertEqual(md.coinone, "https://api.coinone.co.kr")
        seen = []

        def fake_get(url, params=None, timeout=15, retries=4):
            seen.append(url)
            if "orderbook" in url:
                return RAW_COINONE_OB
            return RAW_COINONE_TK

        md._get = fake_get
        q = md.coinone_orderbook("KRW-BTC", recv_ms=1798804288000)
        t = md.coinone_ticker("BTC", recv_ms=1798804288000)
        self.assertEqual(seen[0], "https://api.coinone.co.kr/public/v2/orderbook/KRW/BTC")
        self.assertEqual(seen[1], "https://api.coinone.co.kr/public/v2/ticker_new/KRW/BTC")
        self.assertEqual(q["venue"], "coinone")
        self.assertEqual(t["last"], 66870000.0)


# --------------------------------------------------------------------------
# 3. pick_spot_venue — 순수 비교 함수
# --------------------------------------------------------------------------
class V15PickSpotVenueTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.ms = ts_ms(T0)

    def _pick(self, coin="WLD", up=None, co=None, co_tk=None, budget=1_000_000.0, now_ms=None):
        upq = up if up is not None else _q("upbit", "KRW-WLD", *UP_WLD)
        coq = co if co is not None else _q("coinone", "KRW-WLD", *CO_WLD)
        return st.pick_spot_venue(self.cfg, coin, upq, coq, None,
                                  _ticker() if co_tk is None else co_tk, budget,
                                  self.ms if now_ms is None else now_ms)

    def test_wld_coinone_cheaper_by_about_0_145pp_routes_coinone(self):
        r = self._pick()
        self.assertEqual(r["venue"], "coinone")
        self.assertEqual(r["reason"], "COINONE_CHEAPER")
        self.assertTrue(r["coinone_eligible"])
        # WLD 업비트 스프레드 0.316% vs 코인원 0.126% → 실효 매수 총비용 차이 ≈ 0.145%p (≥ 0.05%p)
        self.assertGreaterEqual(r["coinone_edge_pct"], 0.05)
        self.assertAlmostEqual(r["coinone_edge_pct"], 0.144963, places=4)
        up_cost = 100.158 * (1 + 0.0005 + 0.0005)
        co_cost = 100.063 * (1 + 0.0 + 0.0005)
        self.assertAlmostEqual(r["upbit_eff_cost_krw"], up_cost, places=9)
        self.assertAlmostEqual(r["coinone_eff_cost_krw"], co_cost, places=9)
        self.assertAlmostEqual(r["coinone_spread_pct"], 0.1260, places=3)
        self.assertTrue(r["checks"]["fresh_5s"] and r["checks"]["spread_ok"] and r["checks"]["vol24_ok"]
                        and r["checks"]["depth_ok"] and r["checks"]["edge_ok"])
        self.assertEqual(r["checks"]["depth_fill_ratio"], 1.0)

    def test_allowlist_outside_near_ritual_ath_always_upbit(self):
        for coin in ("NEAR", "RITUAL", "ATH"):
            # 코인원 호가가 훨씬 싸도 allowlist 밖이면 업비트
            co = _q("coinone", f"KRW-{coin}", 99.0, 98.99)
            r = st.pick_spot_venue(self.cfg, coin, _q("upbit", f"KRW-{coin}", 100.2, 99.8), co, None,
                                   _ticker(), 1_000_000.0, self.ms)
            self.assertEqual((r["venue"], r["reason"]), ("upbit", "NOT_IN_ALLOWLIST"), coin)

    def test_vol24_under_1bn_falls_back_upbit(self):
        r = self._pick(co_tk=_ticker(vol24=999_999_999.0))
        self.assertEqual((r["venue"], r["reason"]), ("upbit", "COINONE_VOL24_LOW"))
        self.assertFalse(r["checks"]["vol24_ok"])
        # 경계값 10억은 통과
        r2 = self._pick(co_tk=_ticker(vol24=1_000_000_000.0))
        self.assertEqual(r2["venue"], "coinone")

    def test_spread_over_050_falls_back_upbit(self):
        # (100.3 - 99.7) / 100 * 100 = 0.60% > 0.50%
        r = self._pick(co=_q("coinone", "KRW-WLD", 100.3, 99.7))
        self.assertEqual((r["venue"], r["reason"]), ("upbit", "COINONE_SPREAD_WIDE"))
        self.assertAlmostEqual(r["coinone_spread_pct"], 0.6, places=4)
        # (100.25 - 99.75)=0.50% 정확히 경계 → 스프레드 통과(비교 호가가 업비트에서 더 비쌀 때 코인원 라우팅)
        r2 = self._pick(up=_q("upbit", "KRW-WLD", 100.6, 100.2), co=_q("coinone", "KRW-WLD", 100.25, 99.75))
        self.assertTrue(r2["checks"]["spread_ok"])
        self.assertEqual(r2["venue"], "coinone")

    def test_depth_10pct_cap_shortfall_and_impact_fall_back_upbit(self):
        # 매도호가 잔량 50코인뿐 — 10% 상한(5코인)으로는 예산 100만원(≈9,994코인)을 못 채운다 → 체결률 << 99%
        thin = _q("coinone", "KRW-WLD", 100.0, 99.9, sz=50.0)
        r = self._pick(co=thin)
        self.assertEqual((r["venue"], r["reason"]), ("upbit", "COINONE_DEPTH_THIN"))
        self.assertFalse(r["checks"]["depth_ok"])
        self.assertLess(r["checks"]["depth_fill_ratio"], 0.99)
        # 10% 상한 규칙: 잔량 100코인 × 10% = 10코인만 사용 → 체결률 10/목표수량
        co150 = _q("coinone", "KRW-WLD", 100.0, 99.9, sz=100.0)
        d = st.book_depth_check(co150, "coinone", "buy", 100.0, self.ms)
        self.assertAlmostEqual(d["filled"], 10.0, places=9)
        self.assertAlmostEqual(d["fill_ratio"], 0.10, places=9)
        self.assertTrue(d["partial"])
        # 1단계 10% 로 99% 이상 채우되 2단계 가격이 멀어 충격 0.35% 초과 → IMPACT_HIGH 폴백
        co_imp = make_quote("coinone", "KRW-WLD", "spot",
                            [[100.0, 90_000.0], [104.0, 50_000.0]], [[99.9, 90_000.0]],
                            self.ms, self.ms, seq=1)
        r2 = self._pick(co=co_imp)
        self.assertEqual((r2["venue"], r2["reason"]), ("upbit", "COINONE_IMPACT_HIGH"))
        self.assertGreater(r2["checks"]["depth_impact_pct"], 0.35)

    def test_stale_or_future_quote_beyond_5s_falls_back_upbit(self):
        now = self.ms
        stale = _q("coinone", "KRW-WLD", *CO_WLD, ts_ms_=now - 5001, recv_ms_=now - 5001)
        r = self._pick(co=stale)
        self.assertEqual((r["venue"], r["reason"]), ("upbit", "COINONE_STALE"))
        self.assertFalse(r["checks"]["fresh_5s"])
        # 5초 정확히 경계(포함) → 통과
        ok5 = _q("coinone", "KRW-WLD", *CO_WLD, ts_ms_=now - 5000, recv_ms_=now - 5000)
        self.assertTrue(self._pick(co=ok5)["checks"]["fresh_5s"])
        # 수신시각만 5초 초과 → 거절
        recv_old = _q("coinone", "KRW-WLD", *CO_WLD, ts_ms_=now, recv_ms_=now - 5001)
        self.assertEqual(self._pick(co=recv_old)["reason"], "COINONE_STALE")
        # 미래 시각(음수 나이) → 거절
        fut = _q("coinone", "KRW-WLD", *CO_WLD, ts_ms_=now + 1, recv_ms_=now)
        self.assertEqual(self._pick(co=fut)["reason"], "COINONE_STALE")

    def test_edge_under_005pp_falls_back_upbit(self):
        # 같은 호가(스프레드 0.1%)면 수수료 0.05%p 차이뿐 → (1.001/1.0005−1)×100 = 0.04997%p < 0.05%p
        up = _q("upbit", "KRW-WLD", 100.0, 99.9)
        co = _q("coinone", "KRW-WLD", 100.0, 99.9)
        r = self._pick(up=up, co=co)
        self.assertEqual((r["venue"], r["reason"]), ("upbit", "EDGE_TOO_SMALL"))
        self.assertAlmostEqual(r["coinone_edge_pct"], 0.049975, places=5)
        self.assertTrue(r["coinone_eligible"])
        self.assertFalse(r["checks"]["edge_ok"])
        # 코인원 호가가 아주 조금이라도 싸면 경계를 넘어 coinone
        co2 = _q("coinone", "KRW-WLD", 99.98, 99.9)
        self.assertEqual(self._pick(up=up, co=co2)["venue"], "coinone")


# --------------------------------------------------------------------------
# 4. core.Book coinone 현물 매수(0% + 0.05%)·매도·평가·audit
# --------------------------------------------------------------------------
class V15CoinoneBookTest(unittest.TestCase):
    def test_coinone_spot_buy_zero_fee_extra_005_sell_and_audit_ok(self):
        cfg = E.load_config()
        T = to_kst("2027-01-01T22:00:00+09:00")
        led = Ledger(None)
        book = Book(ledger=led, fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg), net_liquidation=True)
        book.deposit("upbit", "KRW", 5_000_000.0, T, reason="ROUND_INIT")
        book.deposit("coinone", "KRW", 1_000_000.0, T + timedelta(seconds=1), reason="TEST_COINONE_POOL")
        qs = QuoteBook()
        ms = ts_ms(T)
        q = make_quote("coinone", "KRW-WLD", "spot", [[316.0, 1_000_000.0]], [[315.5, 1_000_000.0]],
                       ms, ms, seq=1)
        qs.put(q)
        qty = 3000.0
        row = book.spot_buy("coinone", "KRW-WLD", qty, qs, T, FX, reason="ENTRY_SIGNAL", now_ms=ms,
                            lot_step=1e-8)
        notional = 316.0 * qty                       # 948,000
        self.assertEqual(row["venue"], "coinone")
        self.assertAlmostEqual(row["notional"], notional, places=6)
        self.assertEqual(row["fee"], 0.0)            # 코인원 0% 수수료
        self.assertEqual(row["fee_rate"], 0.0)
        self.assertAlmostEqual(row["extra_cost"], notional * 0.0005, places=6)   # 편도 추가비용 0.05%
        self.assertEqual(row["extra_rate"], 0.0005)
        self.assertAlmostEqual(row["total_cost"], notional * 1.0005, places=6)
        self.assertAlmostEqual(book.asset_balance("coinone", "KRW"), 1_000_000.0 - notional * 1.0005, places=6)
        self.assertAlmostEqual(book.asset_balance("coinone", "WLD"), qty, places=9)
        self.assertEqual(book.state["totals"]["fees_krw"], 0.0)
        self.assertAlmostEqual(book.state["totals"]["extra_krw"], notional * 0.0005, places=6)
        # 평가(순청산): bid1 마크 − 수수료 0% − 추가 0.05%
        marks = {"coinone:WLD": 315.5}
        snap = book.snapshot("FILL", T + timedelta(seconds=2), marks, FX, note="test")
        self.assertAlmostEqual(snap["exit_cost_est_krw"], qty * 315.5 * 0.0005, places=4)
        # 매도(하드스톱): 코인원 매수호가·수수료 0% + 추가 0.05%
        q2 = make_quote("coinone", "KRW-WLD", "spot", [[300.0, 1_000_000.0]], [[299.5, 1_000_000.0]],
                        ts_ms(T) + 60_000, ts_ms(T) + 60_000, seq=2)
        qs.put(q2)
        row2 = book.spot_sell("coinone", "KRW-WLD", qty, qs, T + timedelta(minutes=1), FX,
                              reason="HARD_STOP", is_entry=False, now_ms=ts_ms(T) + 60_000)
        self.assertEqual(row2["venue"], "coinone")
        self.assertEqual(row2["fee"], 0.0)
        self.assertAlmostEqual(row2["extra_cost"], 299.5 * qty * 0.0005, places=6)
        self.assertAlmostEqual(row2["proceeds"], 299.5 * qty * (1 - 0.0005), places=6)
        self.assertAlmostEqual(book.asset_balance("coinone", "KRW"),
                               1_000_000.0 - notional * 1.0005 + row2["proceeds"], places=6)
        self.assertNotIn("WLD", book.state["venues"]["coinone"]["coins"])
        aud = finals_audit.audit_rows(led.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["error_count"], 0)
        self.assertAlmostEqual(aud["final_venues"]["coinone"]["KRW"],
                               book.asset_balance("coinone", "KRW"), places=6)


# --------------------------------------------------------------------------
# 5. 코인원 KRW 브릿지 (15분 잠금 · 출금 수수료 · 도착 전 사용 불가)
# --------------------------------------------------------------------------
class BridgeMD:
    """브릿지 시험용 — 업비트 KRW-USDT 호가 + 코인원 KRW-USDT 호가만."""

    def __init__(self, ms, co_recv_offset=0, no_coinone=False):
        self.ms = int(ms)
        self.co_recv_offset = int(co_recv_offset)
        self.no_coinone = bool(no_coinone)

    def upbit_quotes(self, markets):
        if "KRW-USDT" in markets:
            return {"KRW-USDT": make_quote("upbit", "KRW-USDT", "spot",
                                           [[1347.0, 10_000_000.0]], [[1346.9, 10_000_000.0]],
                                           self.ms, self.ms, seq=1)}
        return {}

    def coinone_orderbook(self, symbol):
        if self.no_coinone:
            return None
        if str(symbol).split("-")[-1].upper() == "USDT":
            rc = self.ms + self.co_recv_offset
            return make_quote("coinone", "KRW-USDT", "spot",
                              [[1347.5, 10_000_000.0]], [[1346.5, 10_000_000.0]], rc, rc, seq=1)
        return None


class V15CoinoneBridgeTest(unittest.TestCase):
    def _book(self, cfg):
        led = Ledger(None)
        book = Book(ledger=led, fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg), net_liquidation=True)
        book.deposit("upbit", "KRW", 5_000_000.0, T0, reason="ROUND_INIT")
        return led, book

    def test_bridge_15min_lock_fee_and_arrival_then_convert_and_audit_ok(self):
        cfg = E.load_config()
        led, book = self._book(cfg)
        state = {"book": book.state, "meta": {"round": 1}}
        md = BridgeMD(ts_ms(T0))
        qs = QuoteBook()
        marks = {}
        fx = {"fx_krw": 1347.0, "source": "test"}
        res = E.ensure_coinone_krw_bridge(cfg, md, book, state, T0, fx, qs, 1_000_000.0, marks,
                                          clock=lambda: ts_ms(T0))
        self.assertEqual(res["status"], "TRANSFER_STARTED")
        self.assertFalse(res["ok"])
        rows = led.rows
        buys = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "spot_buy"]
        self.assertEqual(len(buys), 1)
        b = buys[0]
        self.assertEqual((b["venue"], b["symbol"], b["reason"]), ("upbit", "KRW-USDT", "COINONE_KRW_BRIDGE"))
        self.assertAlmostEqual(b["fee"], b["notional"] * 0.0005, places=6)     # 업비트 0.05%
        self.assertAlmostEqual(b["extra_cost"], b["notional"] * 0.0005, places=6)  # 추가 0.05%
        bought = float(b["qty"])
        self.assertAlmostEqual(res["usdt_bought"], bought, places=9)
        # 출금 수수료: 업비트 공식 0.0 USDT → 전송량 = 매수량
        self.assertEqual(res["withdrawal_fee_usdt"], 0.0)
        txs = [r for r in rows if r.get("type") == "transfer_out"]
        self.assertEqual(len(txs), 1)
        tx = txs[0]
        self.assertEqual((tx["from_venue"], tx["to_venue"], tx["asset"]), ("upbit", "coinone", "USDT"))
        self.assertAlmostEqual(tx["amount"], bought, places=9)
        self.assertEqual(tx["fee"], 0.0)
        self.assertEqual(tx["eta_ms"], ts_ms(T0) + 15 * 60_000)       # 주최자 일반 기준 15분 잠금
        self.assertEqual(len(book.state["transit"]), 1)
        # 도착 전: 코인원 USDT·KRW 모두 0 → 사용 불가. 14분 59초에도 아직 전송 중.
        self.assertEqual(book.asset_balance("coinone", "USDT"), 0.0)
        self.assertEqual(book.asset_balance("coinone", "KRW"), 0.0)
        t14 = T0 + timedelta(minutes=14, seconds=59)
        self.assertEqual(book.settle_transfers(t14), [])
        self.assertEqual(book.asset_balance("coinone", "USDT"), 0.0)
        md14 = BridgeMD(ts_ms(t14))
        res14 = E.ensure_coinone_krw_bridge(cfg, md14, book, state, t14, fx, qs, 1_000_000.0, marks,
                                            clock=lambda: ts_ms(t14))
        self.assertEqual(res14["status"], "PENDING_TRANSFER")
        self.assertIsNone(res14["transfer"])
        self.assertEqual(len([r for r in led.rows if r.get("type") == "transfer_out"]), 1)   # 중복 전송 없음
        # 15분 정각: transfer_in → 코인원 USDT 도착
        t15 = T0 + timedelta(minutes=15)
        arrived = book.settle_transfers(t15)
        self.assertEqual(len(arrived), 1)
        self.assertEqual((arrived[0]["type"], arrived[0]["to_venue"]), ("transfer_in", "coinone"))
        self.assertAlmostEqual(book.asset_balance("coinone", "USDT"), bought, places=9)
        md15 = BridgeMD(ts_ms(t15))
        res15 = E.ensure_coinone_krw_bridge(cfg, md15, book, state, t15, fx, qs, 1_000_000.0, marks,
                                            clock=lambda: ts_ms(t15))
        self.assertTrue(res15["ok"])
        self.assertEqual(res15["status"], "CONVERTED")
        self.assertEqual(len(res15["converted"]), 1)
        sell = res15["converted"][0]
        self.assertEqual((sell["venue"], sell["symbol"], sell["reason"]), ("coinone", "KRW-USDT", "COINONE_KRW_BRIDGE"))
        self.assertEqual(sell["fee"], 0.0)                                # 코인원 0%
        self.assertEqual(sell["fee_rate"], 0.0)
        self.assertAlmostEqual(sell["extra_cost"], sell["notional"] * 0.0005, places=6)
        self.assertAlmostEqual(sell["proceeds"], 1346.5 * bought * (1 - 0.0005), places=4)
        krw = book.asset_balance("coinone", "KRW")
        self.assertGreater(krw, 990_000.0)
        self.assertLess(krw, 1_010_000.0)
        self.assertAlmostEqual(krw, sell["proceeds"], places=6)
        self.assertEqual(book.asset_balance("coinone", "USDT"), 0.0)
        aud = finals_audit.audit_rows(led.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertEqual(aud["error_count"], 0)
        # 브릿지 비용: 업비트 매수 0.10% + 코인원 매도 추가 0.05% → 원금 1,003,000 대비 약 0.15% 감소
        spent = 5_000_000.0 - book.asset_balance("upbit", "KRW")
        self.assertGreater(spent, 1_000_000.0)                            # 수수료·여유buffer 포함 지출
        self.assertAlmostEqual(spent - krw, spent * 0.0015, delta=2000.0)  # 실제 비용 ≈ 왕복 0.15%

    def test_bridge_fallback_withdrawal_fee_2usdt_and_disabled(self):
        cfg = E.load_config()
        cfg2 = copy.deepcopy(cfg)
        cfg2["transfers"]["withdrawal_fee_usdt"] = None      # 공식 수치 확인 불가 → 2 USDT 공통 대체값
        led, book = self._book(cfg2)
        state = {"book": book.state, "meta": {"round": 1}}
        md = BridgeMD(ts_ms(T0))
        qs = QuoteBook()
        marks = {}
        res = E.ensure_coinone_krw_bridge(cfg2, md, book, state, T0, FX, qs, 1_000_000.0, marks,
                                          clock=lambda: ts_ms(T0))
        self.assertEqual(res["status"], "TRANSFER_STARTED")
        self.assertEqual(res["withdrawal_fee_usdt"], 2.0)
        tx = [r for r in led.rows if r.get("type") == "transfer_out"][0]
        self.assertAlmostEqual(tx["fee"], 2.0, places=9)
        self.assertAlmostEqual(tx["amount"], res["usdt_bought"] - 2.0, places=9)   # 수수료는 보내는 수량에서 차감
        self.assertIn("공식 수치 확인 불가·공통값 적용", tx["note"])
        self.assertIn("확인 ", tx["note"])
        self.assertIn("출금 거래소 upbit", tx["note"])
        self.assertIn("코인 USDT", tx["note"])
        self.assertIn("코인원 KRW 풀 브릿지", tx["note"])
        aud = finals_audit.audit_rows(led.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        # 라우팅 꺼짐 → 브릿지 동작 없음(무비용 이동 가정 없음)
        cfg3 = copy.deepcopy(cfg)
        cfg3["spot_routing"]["enabled"] = False
        led3, book3 = self._book(cfg3)
        r3 = E.ensure_coinone_krw_bridge(cfg3, md, book3, {"book": book3.state, "meta": {"round": 1}},
                                         T0, FX, QuoteBook(), 1_000_000.0, {},
                                         clock=lambda: ts_ms(T0))
        self.assertEqual(r3["status"], "ROUTING_DISABLED")
        self.assertEqual([r for r in led3.rows if r.get("type") == "transfer_out"], [])
        # 코인원 KRW-USDT 호가가 없으면 전환(매도)하지 않고 USDT 를 그대로 보유한다
        led4, book4 = self._book(cfg)
        book4.deposit("coinone", "USDT", 700.0, T0 + timedelta(seconds=1), reason="TEST")
        r4 = E.ensure_coinone_krw_bridge(cfg, BridgeMD(ts_ms(T0), no_coinone=True), book4,
                                         {"book": book4.state, "meta": {"round": 1}},
                                         T0, FX, QuoteBook(), 100_000.0, {},
                                         clock=lambda: ts_ms(T0))
        self.assertEqual(r4["converted"], [])
        self.assertEqual(book4.asset_balance("coinone", "USDT"), 700.0)
        self.assertEqual(book4.asset_balance("coinone", "KRW"), 0.0)


# --------------------------------------------------------------------------
# 6. run_cycle 통합 — 코인원 라우팅 · bid1 마크 · HARD_STOP 매도 · 업비트 폴백
# --------------------------------------------------------------------------
def _fx_rows(t, px=1347.0):
    b = t.replace(second=0, microsecond=0) - timedelta(minutes=1)
    return [{"candle_date_time_kst": b.strftime("%Y-%m-%dT%H:%M:%S"),
             "trade_price": px, "timestamp": ts_ms(b)}]


class CoinoneCycleMD(CycleFakeMD):
    """run_cycle 종단 시험용 — CycleFakeMD(업비트·FX) + 코인원 오더북/티커."""

    def __init__(self, t):
        super().__init__()
        self.rows = _fx_rows(t)
        self.recv_ms = ts_ms(t)
        self.co_quotes = {}    # market -> (asks, bids, ts_ms)
        self.co_tickers = {}   # market -> dict

    def krw_markets(self):
        return ["KRW-BTC", "KRW-WLD"]

    def tickers(self, markets):
        out = super().tickers(markets)
        if "KRW-BTC" in out:
            out["KRW-BTC"] = dict(out["KRW-BTC"], signed_change_rate=0.01)
        return out

    def daily_candles(self, market, count=15):
        if market == "KRW-BTC":
            return [{"trade_price": 98_000_000.0} for _ in range(30)]
        return super().daily_candles(market, count)

    def coinone_orderbook(self, symbol):
        sym = str(symbol).split("-")[-1].upper()
        d = self.co_quotes.get(f"KRW-{sym}")
        if not d:
            return None
        asks, bids, ts = d
        return make_quote("coinone", f"KRW-{sym}", "spot", asks, bids, int(ts), int(ts), seq=int(ts))

    def coinone_ticker(self, symbol):
        sym = str(symbol).split("-")[-1].upper()
        return self.co_tickers.get(f"KRW-{sym}")


def _args(t, d):
    return type("A", (), {"as_of": iso_kst(t), "round": 1, "state_dir": d,
                          "dry_run": False, "scan_only": False})()


def _run_cycle(cfg, t, d, md, candidates):
    E.set_order_clock(lambda: ts_ms(t))
    try:
        with mock.patch.object(E.prelim, "build_candidates",
                               side_effect=lambda *a, **k: [copy.deepcopy(c) for c in candidates]):
            return E.run_cycle(cfg, _args(t, d), md=md, now=t)
    finally:
        E.set_order_clock(None)


def _wld_cand(score=70.0):
    return {"market": "KRW-WLD", "coin": "WLD", "score": float(score), "rejects": [], "passed": True,
            "chg24": 5.0, "wpi5": 20.0, "vwpi5": 10.0, "vol_ratio": 2.0, "rs_pct": 5.0, "vpd": 50.0,
            "val24_krw": 5e9, "completed_days": 15}


def _md_with_wld(t, up_px=(316.7, 316.3), co_px=(316.0, 315.9), co_last=None, size=1e9):
    md = CoinoneCycleMD(t)
    ms = ts_ms(t)
    md.quotes["KRW-WLD"] = ([[up_px[0], size]], [[up_px[1], size]], (up_px[0] + up_px[1]) / 2.0)
    md.co_quotes["KRW-WLD"] = ([[co_px[0], size]], [[co_px[1], size]], ms)
    md.co_tickers["KRW-WLD"] = {"venue": "coinone", "market": "KRW-WLD", "symbol": "WLD",
                                "last": float(co_last if co_last is not None else co_px[1]),
                                "quote_volume": 1.99e9, "quote_volume_24h_krw": 1.99e9,
                                "ts_ms": ms, "recv_ms": ms}
    return md


def _bridge_fund_coinone(paths, cfg, t, need_krw=1_600_000.0):
    """실전 브릿지 경로로 코인원 KRW 풀을 만든다(업비트 KRW→USDT→15분 전송→도착 후 KRW 매도) — 예수금 총액 불변."""
    led = Ledger(paths["ledger"]).load()
    state = E.load_state(paths["state"])
    book = Book(state["book"], led, fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg), net_liquidation=True)
    state["book"] = book.state
    qs = QuoteBook()
    marks = {}
    E.ensure_coinone_krw_bridge(cfg, BridgeMD(ts_ms(t)), book, state, t, FX, qs, need_krw, marks,
                                clock=lambda: ts_ms(t))
    arrived_at = t + timedelta(minutes=15)
    book.settle_transfers(arrived_at)
    E.ensure_coinone_krw_bridge(cfg, BridgeMD(ts_ms(arrived_at)), book, state, arrived_at, FX, qs, need_krw,
                                marks, clock=lambda: ts_ms(arrived_at))
    E._mark_applied(state, led)
    E.save_state(paths, state)
    return E.load_state(paths["state"])


class V15RunCycleTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def test_routes_wld_to_coinone_bid1_mark_and_hard_stop_sells_coinone(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            # t0: START 스냅샷만 (후보 0) — 원장 초기화
            md0 = CoinoneCycleMD(T0)
            self.assertEqual(_run_cycle(cfg, T0, d, md0, []), 0)
            # 실전 브릿지 경로(업비트 KRW→USDT 매수→15분 잠금 전송→코인원 USDT→KRW 매도)로 코인원 KRW 풀 확보
            st_b = _bridge_fund_coinone(paths, cfg, T0 + timedelta(seconds=30), 1_600_000.0)
            self.assertGreater(float(st_b["book"]["venues"]["coinone"]["KRW"]), 1_500_000.0)
            up_krw_b = float(st_b["book"]["venues"]["upbit"]["KRW"])
            self.assertAlmostEqual(5_000_000.0 - up_krw_b, 1_604_800.0, delta=4_000.0)   # 브릿지 지출 ≈ 160.5만원
            # 예수금 총액 = 업비트 KRW + 코인원 KRW ≈ 500만원 − 브릿지 비용(약 0.15%)
            self.assertAlmostEqual(up_krw_b + float(st_b["book"]["venues"]["coinone"]["KRW"]),
                                   5_000_000.0, delta=4_000.0)
            # t1: WLD 후보 — 코인원이 실효비용 약 0.27%p 유리 → 코인원에서 매수(수수료 0% + 0.05%)
            t1 = T0 + timedelta(minutes=17)
            md1 = _md_with_wld(t1)
            self.assertEqual(_run_cycle(cfg, t1, d, md1, [_wld_cand(70.0)]), 0)
            rows = Ledger(paths["ledger"]).load().rows
            buys = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "spot_buy"
                    and r.get("symbol") == "KRW-WLD"]
            self.assertEqual(len(buys), 1)
            b = buys[0]
            self.assertEqual((b["venue"], b["symbol"], b["coin"]), ("coinone", "KRW-WLD", "WLD"))
            self.assertEqual(b["fee"], 0.0)
            self.assertEqual(b["fee_rate"], 0.0)
            self.assertAlmostEqual(b["extra_cost"], b["notional"] * 0.0005, places=6)
            self.assertAlmostEqual(b["total_cost"], b["notional"] * 1.0005, places=6)
            self.assertEqual(b["routed_venue"], "coinone")
            self.assertGreaterEqual(b["route_edge_pct"], 0.05)
            self.assertAlmostEqual(b["price"], 316.0, places=9)         # 코인원 최우선 매도호가 체결
            self.assertLessEqual(b["age_ms"], 5000)
            st_ = E.load_state(paths["state"])
            pos = st_["spot_positions"][0]
            self.assertEqual(pos["venue"], "coinone")
            self.assertEqual(pos["market"], "KRW-WLD")
            self.assertAlmostEqual(pos["stop_price"], round(316.0 * 0.95, 8), places=8)
            self.assertAlmostEqual(pos["route_edge_pct"], b["route_edge_pct"], places=9)
            # 매수 직후 FILL 스냅샷 마크 = 코인원 최우선 매수호가(bid1)
            snaps = [r for r in rows if r.get("type") == "snapshot"]
            self.assertIn("coinone:WLD", snaps[-1]["marks"])
            self.assertAlmostEqual(snaps[-1]["marks"]["coinone:WLD"], 315.9, places=9)
            # 업비트 KRW 는 브릿지 지출 뒤 그대로(이 체결은 코인원 풀에서만 결제)
            self.assertAlmostEqual(float(st_["book"]["venues"]["upbit"]["KRW"]), up_krw_b, places=4)
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])
            # t2: 코인원 가격 −8% → 코인원 최우선 매수호가로 HARD_STOP 매도
            t2 = t1 + timedelta(minutes=30)
            md2 = _md_with_wld(t2, up_px=(292.0, 291.5), co_px=(291.5, 291.0), co_last=291.0)
            self.assertEqual(_run_cycle(cfg, t2, d, md2, []), 0)
            rows = Ledger(paths["ledger"]).load().rows
            sells = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "spot_sell"
                     and r.get("symbol") == "KRW-WLD"]
            self.assertEqual(len(sells), 1)
            s = sells[0]
            self.assertEqual((s["venue"], s["symbol"], s["reason"]), ("coinone", "KRW-WLD", "HARD_STOP"))
            self.assertEqual(s["fee"], 0.0)
            self.assertAlmostEqual(s["price"], 291.0, places=9)
            self.assertAlmostEqual(s["extra_cost"], s["notional"] * 0.0005, places=6)
            st2 = E.load_state(paths["state"])
            self.assertEqual(st2["spot_positions"], [])
            self.assertIn("KRW-WLD", st2["cooldowns"])
            aud2 = finals_audit.audit_rows(rows)
            self.assertTrue(aud2["ok"], aud2["errors"])
            self.assertEqual(aud2["error_count"], 0)

    def test_coinone_pool_empty_falls_back_upbit_without_free_transfer(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            self.assertEqual(_run_cycle(cfg, T0, d, CoinoneCycleMD(T0), []), 0)
            t1 = T0 + timedelta(minutes=2)
            md1 = _md_with_wld(t1)
            self.assertEqual(_run_cycle(cfg, t1, d, md1, [_wld_cand(70.0)]), 0)
            rows = Ledger(paths["ledger"]).load().rows
            buys = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "spot_buy"]
            self.assertEqual(len(buys), 1)
            b = buys[0]
            # 1R 원장처럼 코인원 KRW 0원 → 무비용 이체 없이 업비트 폴백(기존 동작 100% 호환)
            self.assertEqual((b["venue"], b["symbol"]), ("upbit", "KRW-WLD"))
            self.assertEqual(b["fee_rate"], 0.0005)
            self.assertAlmostEqual(b["price"], 316.7, places=9)
            # 자금 이동·브릿지 실행 없음
            self.assertEqual([r for r in rows if r.get("type") in ("transfer_out", "transfer_in")], [])
            self.assertEqual([r for r in rows if r.get("type") == "trade" and r["symbol"] == "KRW-USDT"], [])
            self.assertEqual(float(E.load_state(paths["state"])["book"]["venues"]["coinone"]["KRW"]), 0.0)
            # 폴백 사유가 원장 이벤트에 남는다
            ev = [r for r in rows if r.get("type") == "event" and r.get("event") == "SPOT_ROUTE_FALLBACK"]
            self.assertEqual(len(ev), 1)
            self.assertIn("코인원 KRW 풀 부족", ev[0]["detail"])
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])

    def test_non_allowlisted_candidate_never_calls_coinone(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            self.assertEqual(_run_cycle(cfg, T0, d, CoinoneCycleMD(T0), []), 0)
            t1 = T0 + timedelta(minutes=2)
            md = CoinoneCycleMD(t1)
            ms = ts_ms(t1)
            md.quotes["KRW-NEAR"] = ([[100.2, 1e9]], [[99.8, 1e9]], 100.0)
            md.co_quotes["KRW-NEAR"] = ([[99.0, 1e9]], [[98.9, 1e9]], ms)
            md.co_tickers["KRW-NEAR"] = {"quote_volume": 9e9, "last": 99.0, "ts_ms": ms, "recv_ms": ms}
            cand = {"market": "KRW-NEAR", "coin": "NEAR", "score": 70.0, "rejects": [], "passed": True,
                    "chg24": 5.0, "wpi5": 20.0, "vwpi5": 10.0, "vol_ratio": 2.0, "rs_pct": 5.0, "vpd": 50.0,
                    "val24_krw": 5e9, "completed_days": 15}
            self.assertEqual(_run_cycle(cfg, t1, d, md, [cand]), 0)
            rows = Ledger(paths["ledger"]).load().rows
            buys = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "spot_buy"]
            self.assertEqual(len(buys), 1)
            self.assertEqual(buys[0]["venue"], "upbit")
            self.assertEqual([r for r in rows if r.get("type") == "event" and r.get("event") == "SPOT_ROUTE_FALLBACK"], [])
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
