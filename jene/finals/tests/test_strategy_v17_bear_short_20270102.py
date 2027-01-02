#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
전략 v1.7 (2027-01-02) 시험 — BEAR 네이티브 OKX 숏 슬리브 (perp.bear_short).

  - 진단(2027-01-02 09:37 · 09:47 실측): 기존 알트 숏은 업비트 현물 스캔 행(KST 09:00 롤오버 chg24·rs_pct)을
    거울처럼 써서 BEAR + 롤오버 직후 후보 0/80 · 펀딩 하한 −0.01%/8h 가 DOGE·SUI·PEPE 를 거른다.
  - 이 시험은 새 슬리브의 게이트·점수·후보 생성·엔진 진입/청산/쿨다운·감사를 가짜 어댑터로 검증한다.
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

from core import Book, Ledger, QuoteBook, make_quote, to_kst, ts_ms, iso_kst  # noqa: E402
import audit as finals_audit  # noqa: E402
import engine as E  # noqa: E402
import strategy as st  # noqa: E402
from test_fx_5min_eval import CycleFakeMD  # noqa: E402
from test_strategy_v14_20270101 import (OverheatCycleMD, _base_md, _rows, _args, _fx_rows)  # noqa: E402

KST = timezone(timedelta(hours=9))
T0 = to_kst("2027-01-02T10:00:00+09:00")     # 1R 진행 중
FX = {"fx_krw": 1347.0, "source": "test"}
D_INST = "D-USDT-SWAP"
E_INST = "E-USDT-SWAP"


# --------------------------------------------------------------------------
# 합성 데이터
# --------------------------------------------------------------------------
def _bear_1d(pairs=19, start=12.0, up=0.18, dn=0.26):
    """완료 일봉 129개(+미확정 1개) — last 10.0 기준: 10.0 < MA20 10.97 < MA50 11.05,
    RSI14 ≈ 41.5, 3일 변동 ≈ −5.3%, 최근 5봉 윗꼬리 우세(WPI5 ≤ −15)."""
    closes = [10.0] * 90
    c = start
    closes.append(c)
    for _ in range(pairs):
        c = round(c + up, 3); closes.append(c)
        c = round(c - dn, 3); closes.append(c)
    out = []
    n = len(closes)
    for i, cl in enumerate(closes):
        o = cl
        h = round(cl + (0.5 if i >= n - 5 else 0.05), 3)
        l = round(cl - (0.05 if i >= n - 5 else 0.05), 3)
        out.append({"ts": 1_700_000_000_000 + i * 86_400_000, "o": o, "h": h, "l": l, "c": cl,
                    "confirm": True, "volq": 50.0e6})
    out.append({"ts": out[-1]["ts"] + 86_400_000, "o": out[-1]["c"], "h": out[-1]["c"], "l": out[-1]["c"],
                "c": out[-1]["c"], "confirm": False, "volq": 5.0e6})
    return out


class BearMD(OverheatCycleMD):
    """BEAR 숏 슬리브 시험용 — OKX 1D 캔들·롱숏 비율·open24h 추가."""

    def __init__(self, px=10.0):
        super().__init__()
        self.candles_1d = {}
        self.ls = {}
        self.ls_fail = set()
        self.px = px

    def okx_candles(self, inst, bar="1m", limit=300):
        if bar == "1D":
            return copy.deepcopy(self.candles_1d.get(inst))
        return self.minute.get(inst, [])

    def okx_long_short_ratio(self, inst_id, kind, period="5m", limit=13):
        if (inst_id, kind) in self.ls_fail:
            return None
        v = self.ls.get((inst_id, kind))
        return [v] if v is not None else None


def _setup_coin(md, coin, *, px=10.0, open24=10.6, chg24=None, funding=-0.01, retail=3.0, top=0.8,
                oi=20e6, vol24=50e6, ct_val=1.0, spread=0.0005, depth=1_000_000.0, cat="1"):
    inst = f"{coin}-USDT-SWAP"
    if chg24 is not None:
        open24 = px / (1.0 + chg24 / 100.0)
    md.swaps[coin] = {"inst_id": inst, "ct_val": ct_val, "lot_sz": 0.01, "min_sz": 0.01, "max_lever": 100.0,
                      "inst_category": cat}
    md.okx_tickers[inst] = {"last": px, "ask": px + spread / 2, "bid": px - spread / 2,
                            "vol_ccy24h": vol24 / px, "ts": ts_ms(T0), "open24h": open24}
    md.oi[inst] = {"oi_usd": oi, "oi": 1.0}
    md.okx_books[inst] = ([[px + spread / 2, depth]], [[px - spread / 2, depth]])
    md.funding[inst] = funding
    md.marks[inst] = px
    md.candles_1d[inst] = _bear_1d()
    md.ls[(inst, "all_acct")] = [ts_ms(T0), retail]
    md.ls[(inst, "top_pos")] = [ts_ms(T0), top]
    return inst


def _bear_md(coin="D", **kw):
    px = kw.get("px", 10.0)
    md = BearMD(px)
    md.rows = _fx_rows(T0)
    md.recv_ms = ts_ms(T0)
    md.quotes["KRW-USDT"] = ([[1347.0, 10_000_000]], [[1346.0, 10_000_000]], 1347.0)
    # BTC 국면 BEAR: BTC 가격 100M < MA20 103M · 3일 변동 −2.9% (< −2.0%)
    md.scan = {}
    _setup_coin(md, coin, **kw)
    return md


def _bear_md_bear_regime(t, coin="D", px=10.0, funding=-0.01, retail=3.0, top=0.8):
    """run_cycle 국면 판정용 — Upbit BTC 가격 100M · 일봉 103M → BEAR."""
    md = _bear_md(coin, px=px, funding=funding, retail=retail, top=top)
    md.rows = _fx_rows(t)
    md.recv_ms = ts_ms(t)
    md.tickers = lambda markets, _md=md: {  # KRW-BTC 하락(3일 −2.9%) → BEAR
        m: {"market": m, "trade_price": 100_000_000.0, "signed_change_rate": 0.0,
            "acc_trade_price_24h": 5e11} for m in markets if m == "KRW-BTC"}
    md.daily_candles = lambda market, count=15: [{"trade_price": 103_000_000.0} for _ in range(30)]
    return md


def _build(cfg, md, regime="BEAR", slot_krw=None, cooldowns=None, held=None, px=10.0):
    insts = [k for k in md.okx_tickers.keys()]
    quotes = {}
    for inst in insts:
        b = md.okx_books.get(inst)
        if b:
            asks, bids = b
            quotes[inst] = make_quote("okx", inst, "swap", asks, bids, ts_ms(T0), ts_ms(T0), seq=1)
    slot = slot_krw if slot_krw is not None else 5_000_000.0 * 0.15
    return st.build_bear_short_candidates(md, cfg, {"regime": regime}, md.okx_swaps(), md.okx_swap_tickers(),
                                           md.okx_open_interest(), quotes, ts_ms(T0), slot, 1347.0,
                                           cooldowns or {}, held_insts=held)


# --------------------------------------------------------------------------
# 1. config
# --------------------------------------------------------------------------
class V17ConfigTest(unittest.TestCase):
    def test_bear_short_config(self):
        cfg = E.load_config()
        b = cfg["perp"]["bear_short"]
        self.assertTrue(b["enabled"])
        self.assertEqual(b["require_btc_regime"], "BEAR")
        self.assertEqual(b["max_positions"], 1)
        self.assertAlmostEqual(b["margin_pct_per_slot"], 15.0)
        self.assertAlmostEqual(b["leverage"], 2.0)
        self.assertAlmostEqual(b["max_leverage_cap"], 2.0)
        en = b["entry"]
        self.assertAlmostEqual(en["max_chg24_pct"], -4.0)
        self.assertAlmostEqual(en["max_chg3_pct"], -4.0)
        self.assertAlmostEqual(en["max_wpi5"], -15.0)
        self.assertAlmostEqual(en["min_vol_ratio"], 0.9)
        self.assertAlmostEqual(en["min_funding_8h_pct"], -0.02)
        self.assertAlmostEqual(en["min_retail_long_ratio"], 1.5)
        self.assertAlmostEqual(en["max_top_pos_ratio"], 1.0)
        self.assertAlmostEqual(en["max_spread_pct"], 0.05)
        self.assertAlmostEqual(en["reentry_cooldown_hours"], 24.0)
        # 청산은 기존 알트 선물 기본값 그대로
        self.assertAlmostEqual(cfg["perp"]["hard_stop_pct"], 3.5)
        self.assertAlmostEqual(cfg["perp"]["tp1_pct"], 11.0)
        self.assertAlmostEqual(cfg["perp"]["trail_start_gain_pct"], 7.0)
        self.assertAlmostEqual(cfg["perp"]["max_hold_hours"], 24.0)
        # 다른 슬리브·현물 설정 불변
        self.assertTrue(cfg["perp"]["overheat_short"]["enabled"])
        self.assertTrue(cfg["perp"]["major"]["enabled"])
        self.assertEqual(cfg["universe"]["top_volume_n"], 80)
        self.assertEqual(cfg["signal"]["min_entry_score"], 58)

    def test_leverage_helper(self):
        cfg = E.load_config()
        self.assertEqual(st.bear_short_leverage(cfg), 2.0)
        self.assertEqual(st.bear_short_cfg({"perp": {}}), {})


# --------------------------------------------------------------------------
# 2. prelist · score
# --------------------------------------------------------------------------
class V17PrelistTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()

    def _pre(self, regime="BEAR", **kw):
        md = _bear_md(**kw)
        return st.bear_short_prelist(self.cfg, {"regime": regime}, md.okx_swaps(), md.okx_swap_tickers(),
                                     md.okx_open_interest())

    def test_regime_gate(self):
        for reg in ("NEUTRAL", "BULL", "CRASH"):
            self.assertEqual(self._pre(reg), [], reg)
        self.assertEqual([p["coin"] for p in self._pre("BEAR")], ["D"])

    def test_chg24_boundaries(self):
        # −4.0% 정확히 통과, −3.9% 탈락, −20.0% 통과, −20.1% 탈락
        self.assertEqual(len(self._pre(chg24=-4.0)), 1)
        self.assertEqual(self._pre(chg24=-3.9), [])
        self.assertEqual(len(self._pre(chg24=-20.0)), 1)
        self.assertEqual(self._pre(chg24=-20.1), [])

    def test_vol_oi_category_major_held(self):
        self.assertEqual(self._pre(vol24=9.9e6), [])
        self.assertEqual(len(self._pre(vol24=10e6)), 1)
        self.assertEqual(self._pre(oi=4.9e6), [])
        self.assertEqual(self._pre(cat="3"), [])      # 주식 스왑 제외
        self.assertEqual(len(self._pre(cat="1")), 1)
        # 메이저·보유 중 제외
        md = _bear_md()
        md.swaps["BTC"] = {"inst_id": "BTC-USDT-SWAP", "ct_val": 0.01, "lot_sz": 0.01, "min_sz": 0.01,
                           "inst_category": "1"}
        md.okx_tickers["BTC-USDT-SWAP"] = dict(md.okx_tickers[D_INST])
        md.oi["BTC-USDT-SWAP"] = {"oi_usd": 1e9}
        pre = st.bear_short_prelist(self.cfg, {"regime": "BEAR"}, md.okx_swaps(), md.okx_swap_tickers(),
                                    md.okx_open_interest())
        self.assertEqual([p["coin"] for p in pre], ["D"])
        self.assertEqual(st.bear_short_prelist(self.cfg, {"regime": "BEAR"}, md.okx_swaps(),
                                               md.okx_swap_tickers(), md.okx_open_interest(),
                                               held_insts=[D_INST]), [])

    def test_disabled(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["perp"]["bear_short"]["enabled"] = False
        md = _bear_md()
        self.assertEqual(st.bear_short_prelist(cfg, {"regime": "BEAR"}, md.okx_swaps(), md.okx_swap_tickers(),
                                               md.okx_open_interest()), [])

    def test_bear_score(self):
        lo, _ = st.bear_score({"chg24": -4.0, "chg3": -4.0, "retail_ls": 1.5, "top_ls": 1.0, "vol_ratio": 0.9})
        hi, parts = st.bear_score({"chg24": -12.0, "chg3": -16.0, "retail_ls": 3.5, "top_ls": 0.7, "vol_ratio": 2.0})
        self.assertEqual(lo, 0.0)
        self.assertEqual(hi, 100.0)
        self.assertEqual(parts, {"momentum": 1.0, "trend": 1.0, "crowd": 1.0, "volume": 1.0})
        mid, _ = st.bear_score({"chg24": -8.0, "chg3": -10.0, "retail_ls": 2.5, "top_ls": 0.85, "vol_ratio": 1.45})
        self.assertTrue(0 < mid < 100)
        # 개인 롱 쏠림이 없으면(개인 1.0) crowd 0 · 탑트레이더가 순롱이면(1.2) 도 0
        self.assertEqual(st.bear_score({"chg24": -8.0, "chg3": -10.0, "retail_ls": 1.2, "top_ls": 0.8,
                                        "vol_ratio": 1.0})[1]["crowd"], 0.0)
        self.assertEqual(st.bear_score({"chg24": -8.0, "chg3": -10.0, "retail_ls": 3.0, "top_ls": 1.2,
                                        "vol_ratio": 1.0})[1]["crowd"], 0.0)


# --------------------------------------------------------------------------
# 3. build_bear_short_candidates
# --------------------------------------------------------------------------
class V17BuildTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()

    def test_happy_path(self):
        md = _bear_md()
        out = _build(self.cfg, md)
        self.assertEqual(len(out), 1)
        c = out[0]
        self.assertEqual((c["coin"], c["okx_inst"], c["sleeve"], c["side"]), ("D", D_INST, "bear_short", "short"))
        self.assertAlmostEqual(c["leverage"], 2.0)
        sig = c["signal"]
        for k in ("chg24_roll", "chg3", "wpi5", "vol_ratio", "rsi14", "ma20", "ma50", "funding_pct_8h",
                  "retail_ls", "top_ls", "oi_usd", "vol24_usd", "spread_pct", "score_parts"):
            self.assertIn(k, sig)
        self.assertTrue(25.0 <= sig["rsi14"] <= 50.0)
        self.assertLess(sig["ma20"], sig["ma50"])
        self.assertLessEqual(sig["wpi5"], -15.0)
        self.assertLessEqual(sig["chg24_roll"], -4.0)
        self.assertLessEqual(sig["chg3"], -4.0)
        self.assertGreater(c["score_bear"], 0.0)
        self.assertTrue(c["passed"])
        self.assertEqual(c["rejects"], [])

    def test_regime_blocks(self):
        md = _bear_md()
        self.assertEqual(_build(self.cfg, md, regime="NEUTRAL"), [])
        self.assertEqual(_build(self.cfg, md, regime="BULL"), [])
        self.assertEqual(_build(self.cfg, md, regime="CRASH"), [])

    def test_funding_gate(self):
        self.assertEqual(len(_build(self.cfg, _bear_md(funding=-0.02))), 1)
        self.assertEqual(_build(self.cfg, _bear_md(funding=-0.021)), [])
        self.assertEqual(_build(self.cfg, _bear_md(funding=0.21)), [])
        self.assertEqual(len(_build(self.cfg, _bear_md(funding=0.2))), 1)

    def test_crowding_gate(self):
        self.assertEqual(len(_build(self.cfg, _bear_md(retail=1.5))), 1)
        self.assertEqual(_build(self.cfg, _bear_md(retail=1.49)), [])
        self.assertEqual(len(_build(self.cfg, _bear_md(top=1.0))), 1)
        self.assertEqual(_build(self.cfg, _bear_md(top=1.01)), [])
        # 롱숏 데이터 없음 → 판단하지 않고 제외
        md = _bear_md()
        md.ls_fail.add((D_INST, "all_acct"))
        self.assertEqual(_build(self.cfg, md), [])

    def test_spread_gate(self):
        # px 10.0 기준 스프레드(호가 차이): 0.005 → 0.05% 통과, 0.006 → 0.06% 탈락
        self.assertEqual(len(_build(self.cfg, _bear_md(spread=0.005))), 1)
        self.assertEqual(_build(self.cfg, _bear_md(spread=0.006)), [])

    def test_depth_gate(self):
        # 1슬롯 명목 1,423,500원 ≈ $1,056 → 10단계 잔량 10.0코인 → 코인 수 약 105 → 잔량 10은 부족
        md = _bear_md()
        self.assertEqual(len(_build(self.cfg, md)), 1)                            # 깊이 1e6코인 충분
        md2 = _bear_md()
        md2.okx_books[D_INST] = ([[10.0003, 1.0]], [[9.9997, 1.0]])
        self.assertEqual(_build(self.cfg, md2), [])                               # 10% 상한 1.0코인 < 필요 ≈105

    def test_cooldown_and_held(self):
        md = _bear_md()
        cd = {D_INST: iso_kst(T0 + timedelta(hours=1))}
        self.assertEqual(_build(self.cfg, md, cooldowns=cd), [])
        cd_exp = {D_INST: iso_kst(T0 - timedelta(hours=1))}
        self.assertEqual(len(_build(self.cfg, md, cooldowns=cd_exp)), 1)
        self.assertEqual(_build(self.cfg, md, held=[D_INST]), [])

    def test_candle_gates(self):
        md = _bear_md()
        # MA 역배열 아님(최근 종가가 MA 위로 반등) → 제외
        md.candles_1d[D_INST] = [dict(c, c=c["c"] + 3.0, o=c["o"] + 3.0) if i >= 125 else c
                                 for i, c in enumerate(md.candles_1d[D_INST])]
        self.assertEqual(_build(self.cfg, md), [])
        # 완료 일봉 부족 → 제외
        md2 = _bear_md()
        md2.candles_1d[D_INST] = _bear_1d()[:30]
        self.assertEqual(_build(self.cfg, md2), [])

    def test_sort_by_score(self):
        md = _bear_md()
        _setup_coin(md, "E", px=10.0, chg24=-9.0, open24=10.99, funding=-0.005, retail=3.4, top=0.72)
        out = _build(self.cfg, md)
        self.assertEqual([c["coin"] for c in out], ["E", "D"])
        self.assertGreaterEqual(out[0]["score_bear"], out[1]["score_bear"])


# --------------------------------------------------------------------------
# 4. engine _enter_perps 직접 진입 + 청산 쿨다운
# --------------------------------------------------------------------------
class V17EnterTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def _enter(self, md, regime="BEAR", usdt=3000.0, px=10.0):
        cfg = E.load_config()
        state = E.new_state(cfg, 1, T0)
        book = Book(state["book"], Ledger(None), fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg))
        book.deposit("upbit", "KRW", 5_000_000.0, T0, reason="test")
        if usdt > 0:
            book.deposit("okx", "USDT", usdt, T0, reason="test")
        qs = QuoteBook()
        marks = {}
        E.set_order_clock(lambda: ts_ms(T0))
        try:
            done = E._enter_perps(cfg, md, book, state, T0, FX, marks, qs, {"regime": regime}, [],
                                  eval_fx=FX, clock=lambda: ts_ms(T0))
        finally:
            E.set_order_clock(None)
        return cfg, state, book, done

    def test_entry_bear_short_sleeve(self):
        md = _bear_md()
        cfg, state, book, done = self._enter(md)
        self.assertEqual(len(done), 1)
        r = done[0]
        self.assertEqual((r["reason"], r["sleeve"], r["symbol"], r["position_side"]),
                         ("BEAR_SHORT_ENTRY", "bear_short", D_INST, "short"))
        self.assertAlmostEqual(r["leverage"], 2.0)
        # 증거금 = equity × 15% (≈ 750,000원 / 1347 ≈ 556.8 USDT)
        eq = float(book.valuation({}, FX)["equity_krw"])
        self.assertAlmostEqual(r["margin_usdt"] * 1347.0 / eq, 0.15, delta=0.003)
        pos = book.state["positions"][f"okx:{D_INST}"]
        self.assertEqual(pos["sleeve"], "bear_short")
        self.assertAlmostEqual(pos["leverage"], 2.0)
        # 손절선 = 진입가 × 1.035 (기존 알트 기본 −3.5%)
        hard = float(r["price"]) * 1.035
        self.assertAlmostEqual(pos["stop_px_usdt"], math.ceil(hard * 1e10) / 1e10, places=10)
        self.assertGreaterEqual(pos["stop_px_usdt"], hard)
        self.assertEqual(state["signal_state"].get("bear_short_top", [{}])[0].get("coin"), "D")
        self.assertTrue(finals_audit.audit_rows(book.ledger.rows)["ok"])

    def test_regime_and_disabled_block_entry(self):
        md = _bear_md()
        _cfg, _state, book, done = self._enter(md, regime="NEUTRAL")
        self.assertEqual(done, [])
        self.assertEqual(book.state["positions"], {})
        cfg = E.load_config()
        cfg["perp"]["bear_short"]["enabled"] = False
        state = E.new_state(cfg, 1, T0)
        book = Book(state["book"], Ledger(None), fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg))
        book.deposit("upbit", "KRW", 5_000_000.0, T0, reason="test")
        book.deposit("okx", "USDT", 3000.0, T0, reason="test")
        E.set_order_clock(lambda: ts_ms(T0))
        try:
            done = E._enter_perps(cfg, md, book, state, T0, FX, {}, QuoteBook(), {"regime": "BEAR"}, [],
                                  eval_fx=FX, clock=lambda: ts_ms(T0))
        finally:
            E.set_order_clock(None)
        self.assertEqual(done, [])

    def test_okx_usdt_zero_triggers_funding_bridge(self):
        # OKX USDT 0 → 진입 대신 업비트 KRW-USDT 매수(PERP_FUNDING) → 15분 잠금 전송(기존 경로 그대로)
        md = _bear_md()
        cfg, state, book, done = self._enter(md, usdt=0.0)
        self.assertEqual(done, [])
        self.assertEqual(book.state["positions"], {})
        buys = [r for r in book.ledger.rows if r.get("trade_kind") == "spot_buy"]
        self.assertEqual(len(buys), 1)
        self.assertEqual((buys[0]["symbol"], buys[0]["reason"]), ("KRW-USDT", "PERP_FUNDING"))
        self.assertEqual(len(book.state["transit"]), 1)
        self.assertEqual(state["signal_state"].get("bear_short_top", [{}])[0].get("coin"), "D")

    def test_close_sets_24h_cooldown(self):
        cfg = E.load_config()
        state = E.new_state(cfg, 1, T0)
        book = Book(state["book"], Ledger(None), fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg))
        book.deposit("upbit", "KRW", 5_000_000.0, T0, reason="test")
        book.deposit("okx", "USDT", 3000.0, T0, reason="test")
        E.set_order_clock(lambda: ts_ms(T0))
        try:
            md = _bear_md()
            done = E._enter_perps(cfg, md, book, state, T0, FX, {}, QuoteBook(), {"regime": "BEAR"}, [],
                                  eval_fx=FX, clock=lambda: ts_ms(T0))
        finally:
            E.set_order_clock(None)
        self.assertEqual(len(done), 1)
        # 다음 회차: +3.6% 상승 → 1분봉 종가가 하드스톱(+3.5%) 위 → HARD_STOP
        t1 = T0 + timedelta(minutes=30)
        entry = float(done[0]["price"])
        md2 = _bear_md(px=entry * 1.04)
        md2.rows = _fx_rows(t1)
        md2.recv_ms = ts_ms(t1)
        md2.marks[D_INST] = entry * 1.04
        md2.minute[D_INST] = [{"ts": ts_ms(T0) + 10 * 60_000, "o": entry, "h": entry * 1.045, "l": entry,
                               "c": entry * 1.038, "confirm": True}]
        state["meta"]["last_run_kst"] = iso_kst(T0)
        E.set_order_clock(lambda: ts_ms(t1))
        try:
            closed = E._manage_perps(cfg, md2, book, state, t1, FX, {}, QuoteBook(), eval_fx=FX,
                                     clock=lambda: ts_ms(t1))
        finally:
            E.set_order_clock(None)
        closes = [r for r in closed if r.get("trade_kind") == "swap_close"]
        self.assertTrue(closes and closes[-1]["reason"] == "HARD_STOP", closes)
        self.assertEqual(book.state["positions"], {})
        self.assertEqual(state["bear_short_cooldowns"][D_INST], iso_kst(t1 + timedelta(hours=24)))
        # 쿨다운 만료 정리
        E._refresh_bear_cooldowns(state, t1 + timedelta(hours=25))
        self.assertNotIn(D_INST, state["bear_short_cooldowns"])
        self.assertTrue(finals_audit.audit_rows(book.ledger.rows)["ok"])


# --------------------------------------------------------------------------
# 5. run_cycle 종단 (BEAR 국면에서 신호 → USDT 매수 → 15분 뒤 진입)
# --------------------------------------------------------------------------
class V17RunCycleTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def _run(self, cfg, t, d, md, candidates=None):
        E.set_order_clock(lambda: ts_ms(t))
        try:
            with mock.patch.object(E.prelim, "build_candidates",
                                   side_effect=lambda *a, **k: [copy.deepcopy(c) for c in (candidates or [])]):
                return E.run_cycle(cfg, _args(t, d), md=md, now=t)
        finally:
            E.set_order_clock(None)

    def test_full_cycle_entry_bear_short(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            # t0: BEAR · OKX USDT 0 → KRW-USDT 매수 + 15분 잠금 전송, 진입 없음
            self.assertEqual(self._run(cfg, T0, d, _bear_md_bear_regime(T0), candidates=[]), 0)
            rows = _rows(paths)
            buys = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "spot_buy"]
            self.assertEqual(len(buys), 1)
            self.assertEqual((buys[0]["symbol"], buys[0]["reason"]), ("KRW-USDT", "PERP_FUNDING"))
            self.assertEqual([r for r in rows if r.get("trade_kind") == "swap_open"], [])
            st_ = E.load_state(paths["state"])
            self.assertEqual(st_["signal_state"]["bear_short_top"][0]["coin"], "D")
            # t1(16분 뒤): 도착 → BEAR_SHORT_ENTRY
            t1 = T0 + timedelta(minutes=16)
            self.assertEqual(self._run(cfg, t1, d, _bear_md_bear_regime(t1), candidates=[]), 0)
            rows = _rows(paths)
            opens = [r for r in rows if r.get("trade_kind") == "swap_open"]
            self.assertEqual(len(opens), 1)
            r = opens[0]
            self.assertEqual((r["reason"], r["sleeve"], r["symbol"], r["position_side"]),
                             ("BEAR_SHORT_ENTRY", "bear_short", D_INST, "short"))
            self.assertAlmostEqual(r["leverage"], 2.0)
            self.assertEqual(r["tier"], "1")
            st_ = E.load_state(paths["state"])
            pos = st_["book"]["positions"][f"okx:{D_INST}"]
            self.assertEqual(pos["sleeve"], "bear_short")
            eq = float(st_["last_valuation"]["equity_krw"])
            self.assertAlmostEqual(pos["margin_usdt"] * 1347.0 / eq, 0.15, delta=0.004)
            self.assertTrue(finals_audit.audit_rows(rows)["ok"])
            # t2: 같은 신호로 다시 회차 — 1슬롯 상한으로 추가 진입 없음
            t2 = t1 + timedelta(minutes=30)
            self.assertEqual(self._run(cfg, t2, d, _bear_md_bear_regime(t2), candidates=[]), 0)
            rows2 = _rows(paths)
            self.assertEqual(len([r for r in rows2 if r.get("trade_kind") == "swap_open"]), 1)
            self.assertTrue(finals_audit.audit_rows(rows2)["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
