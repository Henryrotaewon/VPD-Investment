#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
전략 v1.4 (2027-01-01) 시험 — ① 현물 빠른 포착 완화 + ② BULL 과열 반전 숏 슬리브.

① 현물 빠른 포착 (config 기존 키 3개만 수정):
   - universe.top_volume_n 60→80 (max_candle_candidates 80 유지) · signal.min_entry_score 65→58 · signal.min_wpi5 8→5
   - depth_check·max_spread_pct 0.50·손절 −5.0%·쿨다운을 그대로 두고, 점수 58·WPI5 5 경계 통과 vs 57.9/4.9 탈락·
     top 80 경계(80번째 포함·81번째 제외)를 실제 prelim.build_candidates 로 확인.

② BULL 과열 반전 숏 슬리브 (perp.overheat_short):
   - 게이트: BULL 국면만(NEUTRAL/BEAR/CRASH 차단) · chg24 ≥ 15% · wpi5 ≤ −15 · vol_ratio ≥ 1.5 ·
     펀딩 8h ≥ +0.03% · OI ≥ $1M · 스왑 24h ≥ $5M · 스프레드 ≤ 0.15% · 깊이 99%/0.25% · 메이저 제외 · 쿨다운.
   - run_cycle 통합 진입: OVERHEAT_SHORT_ENTRY · sleeve=overheat_short · 10% 슬롯 · 2배 고정 · stop_px_usdt +3.0% 올림 ·
     1슬롯 상한 · OKX 5초·ctVal·tier 그대로.
   - 청산 override: −3.0% HARD_STOP · +3.5% 수익보호 +0.5% · +5% 후 2.0% 트레일 · TP1 +7% 50% · 12h 시간손절(+1.5%).
   - 청산 후 24h 쿨다운(state.overheat_short_cooldowns) · round_lock LIQUIDATED 포함 · 합성 원장 audit.audit_rows ok.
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

KST = timezone(timedelta(hours=9))
T0 = to_kst("2027-01-01T18:00:00+09:00")     # 1R(2027-01-01 09:00 ~ 01-08 09:00 KST) 진행 중
FX = {"fx_krw": 1347.0, "source": "test"}
X_INST = "X-USDT-SWAP"
Y_INST = "Y-USDT-SWAP"
DAY_MS = 86_400_000


# --------------------------------------------------------------------------
# 공용 도우미
# --------------------------------------------------------------------------
def _wick_candles(wpi_target, n=16, acc=1_000_000_000.0, close=100.0):
    """5개 완료 일봉의 윗/아래 꼬리 비율로 WPI5 = wpi_target 인 합성 일봉 n개(마지막 1개는 미완료로 잘림).
    o = c = close 이므로 lo_frac = a, up_frac = 1−a, wpi = (2a−1)×100."""
    a = (float(wpi_target) + 100.0) / 200.0
    lo = a * 100.0
    up = (1.0 - a) * 100.0
    out = [{"opening_price": close, "high_price": close + up, "low_price": close - lo,
            "trade_price": close, "candle_acc_trade_price": acc} for _ in range(n - 1)]
    out.append({"opening_price": close, "high_price": close, "low_price": close,
                "trade_price": close, "candle_acc_trade_price": acc})
    return out


class _SpotMD:
    """현물 스캔(prelim.build_candidates) 단위 시험용 가짜 시장 데이터."""

    def __init__(self, candles_by_market=None, candles=None):
        self.candles_by_market = candles_by_market or {}
        self.candles = candles if candles is not None else _wick_candles(20.0)

    def daily_candles(self, market, count=15):
        return copy.deepcopy(self.candles_by_market.get(market, self.candles))

    def orderbooks(self, markets):
        return {}

    def minute_candles(self, market, count=6):
        return []


def _spot_ticker(coin, chg24_pct=5.0, val24=5e9, px=100.0):
    m = f"KRW-{coin}"
    return m, {"market": m, "trade_price": float(px), "signed_change_rate": float(chg24_pct) / 100.0,
               "acc_trade_price_24h": float(val24)}


def _spot_rows(cfg, md, tickers, score=None, wpi=None):
    """prelim.build_candidates 실행(선택: score_candidate 반환값 고정)."""
    vpd = {"rows": {}, "asof_kst": None, "available": True}
    ctx = mock.patch.object(E.prelim, "score_candidate", return_value=(score, {"wick": 1.0})) \
        if score is not None else mock.patch.object(E.prelim, "score_candidate",
                                                    wraps=E.prelim.score_candidate)
    with ctx:
        return E.prelim.build_candidates(md, cfg, tickers, vpd, T0, btc_chg24=0.0, venue_maps={})


# --------------------------------------------------------------------------
# 1. config + 슬리브 도우미
# --------------------------------------------------------------------------
class V14ConfigTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()

    def test_spot_config_values_and_guards_unchanged(self):
        cfg = self.cfg
        self.assertEqual(cfg["universe"]["top_volume_n"], 80)
        self.assertGreaterEqual(cfg["universe"]["max_candle_candidates"], 80)
        self.assertEqual(cfg["signal"]["min_entry_score"], 58)
        self.assertEqual(cfg["signal"]["min_wpi5"], 5)
        # 그대로 유지 — 깊이 점검·스프레드 0.50%·손절 −5.0%·쿨다운·안전가드
        self.assertAlmostEqual(cfg["universe"]["max_spread_pct"], 0.50)
        dc = cfg["universe"]["depth_check"]
        self.assertTrue(dc["enabled"])
        self.assertAlmostEqual(dc["min_fill_ratio"], 0.99)
        self.assertAlmostEqual(dc["max_impact_pct"], 0.35)
        self.assertEqual(dc["max_age_ms"], 5000)
        self.assertAlmostEqual(cfg["risk"]["hard_stop_pct"], 5.0)
        self.assertEqual(cfg["risk"]["cooldowns"],
                         {"after_stop_hours": 24.0, "after_rotation_hours": 12.0, "after_time_stop_hours": 12.0})
        g = cfg["entry_guards"]
        self.assertTrue(g["quote_5s_order_time_verified"])
        self.assertTrue(g["perp_ctval_unit_verified"])
        pk = cfg["perp"]
        self.assertEqual((pk["max_positions"], pk["margin_pct_per_slot"], pk["max_total_margin_pct"]),
                         (2, 15.0, 30.0))
        self.assertAlmostEqual(pk["hard_stop_pct"], 3.5)
        self.assertTrue(pk["depth_check"]["enabled"])
        self.assertAlmostEqual(pk["depth_check"]["max_impact_pct"], 0.25)
        self.assertEqual(pk["depth_check"]["max_age_ms"], 5000)
        self.assertAlmostEqual(pk["long"]["min_score"], 65.0)   # perp.long 값은 v1.4 대상 아님

    def test_overheat_short_config_block_exact(self):
        osh = self.cfg["perp"]["overheat_short"]
        self.assertTrue(osh["enabled"])
        self.assertEqual(osh["venue"], "okx")
        self.assertEqual(osh["max_positions"], 1)
        self.assertAlmostEqual(osh["margin_pct_per_slot"], 10.0)
        self.assertAlmostEqual(osh["leverage"], 2.0)
        self.assertAlmostEqual(osh["max_leverage_cap"], 2.0)
        self.assertEqual(osh["require_btc_regime"], "BULL")
        en = osh["entry"]
        self.assertAlmostEqual(en["min_chg24_pct"], 15.0)
        self.assertAlmostEqual(en["max_wpi5"], -15.0)
        self.assertAlmostEqual(en["min_vol_ratio"], 1.5)
        self.assertAlmostEqual(en["min_funding_8h_pct"], 0.03)
        self.assertEqual(en["min_oi_usd"], 1000000)
        self.assertEqual(en["min_swap_vol24_usd"], 5000000)
        self.assertAlmostEqual(en["max_spread_pct"], 0.15)
        self.assertAlmostEqual(en["depth_min_fill_ratio"], 0.99)
        self.assertAlmostEqual(en["depth_max_impact_pct"], 0.25)
        self.assertAlmostEqual(en["reentry_cooldown_hours"], 24.0)
        ex = osh["exit"]
        self.assertAlmostEqual(ex["hard_stop_pct"], 3.0)
        self.assertAlmostEqual(ex["profit_lock_trigger_pct"], 3.5)
        self.assertAlmostEqual(ex["profit_lock_floor_pct"], 0.5)
        self.assertAlmostEqual(ex["trail_start_gain_pct"], 5.0)
        self.assertAlmostEqual(ex["trail_pct"], 2.0)
        self.assertAlmostEqual(ex["tp1_pct"], 7.0)
        self.assertAlmostEqual(ex["tp1_sell_fraction"], 0.5)
        self.assertAlmostEqual(ex["max_hold_hours"], 12.0)
        self.assertAlmostEqual(ex["time_stop_min_gain_pct"], 1.5)
        # 슬롯 공유 원칙: 1슬롯 10% ≤ 기존 15% 슬롯 · 2슬롯 30% 풀
        pk = self.cfg["perp"]
        self.assertLessEqual(osh["margin_pct_per_slot"], pk["margin_pct_per_slot"])
        self.assertLessEqual(osh["margin_pct_per_slot"] * osh["max_positions"], pk["max_total_margin_pct"])

    def test_sleeve_helpers_overheat_compat(self):
        cfg = self.cfg
        self.assertEqual(st.OVERHEAT_SHORT_SLEEVE, "overheat_short")
        self.assertAlmostEqual(st.overheat_short_leverage(cfg), 2.0)
        # 기존 2인자 호출은 그대로 (알트 −3.5%, 메이저 −5.0%)
        self.assertAlmostEqual(st.hard_stop_for(cfg, X_INST), 3.5)
        self.assertAlmostEqual(st.hard_stop_for(cfg, "BTC-USDT-SWAP"), 5.0)
        # sleeve 문자열·pos dict 모두 인식 → 과열 숏 −3.0%
        self.assertAlmostEqual(st.hard_stop_for(cfg, X_INST, "overheat_short"), 3.0)
        self.assertAlmostEqual(st.hard_stop_for(cfg, X_INST, {"sleeve": "overheat_short"}), 3.0)
        self.assertAlmostEqual(st.hard_stop_for(cfg, "BTC-USDT-SWAP", "overheat_short"), 3.0)
        before = copy.deepcopy(cfg)
        self.assertIs(st.sleeve_cfg_for(cfg, X_INST), cfg)
        self.assertAlmostEqual(st.sleeve_cfg_for(cfg, "BTC-USDT-SWAP")["perp"]["hard_stop_pct"], 5.0)
        sc = st.sleeve_cfg_for(cfg, X_INST, "overheat_short")
        self.assertEqual(cfg, before, "sleeve_cfg_for 는 원본 cfg 를 바꾸지 않는다")
        self.assertNotEqual(id(sc), id(cfg))
        self.assertAlmostEqual(sc["perp"]["hard_stop_pct"], 3.0)
        self.assertAlmostEqual(sc["perp"]["profit_lock_trigger_pct"], 3.5)
        self.assertAlmostEqual(sc["perp"]["profit_lock_floor_pct"], 0.5)
        self.assertAlmostEqual(sc["perp"]["trail_start_gain_pct"], 5.0)
        self.assertAlmostEqual(sc["perp"]["trail_pct"], 2.0)
        self.assertAlmostEqual(sc["perp"]["tp1_pct"], 7.0)
        self.assertAlmostEqual(sc["perp"]["tp1_sell_fraction"], 0.5)
        self.assertAlmostEqual(sc["perp"]["max_hold_hours"], 12.0)
        self.assertAlmostEqual(sc["perp"]["time_stop_min_gain_pct"], 1.5)
        self.assertEqual(st.sleeve_cfg_for(cfg, X_INST, {"sleeve": "overheat_short"})["perp"]["hard_stop_pct"], 3.0)


# --------------------------------------------------------------------------
# 2. ① 현물 빠른 포착 경계
# --------------------------------------------------------------------------
class V14SpotFastCaptureTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()

    def test_spot_score_58_and_wpi5_5_boundaries(self):
        cfg = self.cfg
        m, tk = _spot_ticker("X", chg24_pct=5.0)
        tickers = {m: tk}
        # 점수 58.0 통과 · 57.9 탈락 (WPI5 는 20 으로 여유)
        rows = _spot_rows(cfg, _SpotMD(candles=_wick_candles(20.0)), tickers, score=58.0)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["rejects"], [])
        self.assertTrue(rows[0]["passed"])
        rows = _spot_rows(cfg, _SpotMD(candles=_wick_candles(20.0)), tickers, score=57.9)
        self.assertIn("SCORE_LOW", rows[0]["rejects"])
        self.assertFalse(rows[0]["passed"])
        # WPI5 5.00 통과 · 4.90 탈락 (점수 80 으로 여유)
        rows = _spot_rows(cfg, _SpotMD(candles=_wick_candles(5.0)), tickers, score=80.0)
        self.assertAlmostEqual(rows[0]["wpi5"], 5.0)
        self.assertNotIn("WPI5_LOW", rows[0]["rejects"])
        self.assertTrue(rows[0]["passed"])
        rows = _spot_rows(cfg, _SpotMD(candles=_wick_candles(4.9)), tickers, score=80.0)
        self.assertAlmostEqual(rows[0]["wpi5"], 4.9)
        self.assertIn("WPI5_LOW", rows[0]["rejects"])
        self.assertFalse(rows[0]["passed"])
        # 옛 값(점수 65·WPI5 8)이었다면 58/5 는 탈락했을 경계다
        old = copy.deepcopy(cfg)
        old["signal"]["min_entry_score"] = 65
        old["signal"]["min_wpi5"] = 8
        self.assertIn("SCORE_LOW", _spot_rows(old, _SpotMD(candles=_wick_candles(20.0)), tickers,
                                              score=58.0)[0]["rejects"])
        self.assertIn("WPI5_LOW", _spot_rows(old, _SpotMD(candles=_wick_candles(5.0)), tickers,
                                             score=80.0)[0]["rejects"])

    def test_top_volume_80_includes_80th_excludes_81st(self):
        cfg = self.cfg
        tickers = {}
        for i in range(85):
            m, tk = _spot_ticker(f"C{i:02d}", chg24_pct=2.0, val24=(85 - i) * 1e9)
            tickers[m] = tk
        md = _SpotMD(candles=_wick_candles(20.0))
        rows = _spot_rows(cfg, md, tickers, score=10.0)        # 점수는 낮게 고정해 유니버스만 본다
        self.assertEqual(len(rows), 80)
        coins = {r["coin"] for r in rows}
        self.assertIn("C79", coins)       # 80번째 (거래대금 순)
        self.assertNotIn("C80", coins)    # 81번째 — 제외
        self.assertNotIn("C84", coins)
        old = copy.deepcopy(cfg)
        old["universe"]["top_volume_n"] = 60
        rows_old = _spot_rows(old, md, tickers, score=10.0)
        self.assertEqual(len(rows_old), 60)
        coins_old = {r["coin"] for r in rows_old}
        self.assertIn("C59", coins_old)
        self.assertNotIn("C60", coins_old)


# --------------------------------------------------------------------------
# 3. ② 과열 숏 게이트
# --------------------------------------------------------------------------
def _oh_row(coin="X", chg24=20.0, wpi5=-20.0, vol_ratio=2.0, **kw):
    d = {"market": f"KRW-{coin}", "coin": coin, "score": 40.0, "rejects": [], "passed": False,
         "chg24": chg24, "wpi5": wpi5, "vol_ratio": vol_ratio, "val24_krw": 5e9, "completed_days": 15}
    d.update(kw)
    return d


def _oh_bundle(specs):
    swaps, tickers, oi, quotes = {}, {}, {}, {}
    for s in specs:
        coin = s["coin"]
        inst = f"{coin}-USDT-SWAP"
        px = float(s.get("px", 10.0))
        size = float(s.get("size", 1_000_000.0))
        ask = float(s.get("ask", px * 1.00005))
        bid = float(s.get("bid", px * 0.99995))
        ts = int(s.get("ts", ts_ms(T0)))
        swaps[coin] = {"inst_id": inst, "ct_val": float(s.get("ct_val", 1.0)), "lot_sz": 0.01, "min_sz": 0.01}
        tickers[inst] = {"last": px, "ask": ask, "bid": bid,
                         "vol_ccy24h": float(s.get("vol_usd", 2.0e9)) / px, "ts": ts}
        oi[inst] = {"oi_usd": float(s.get("oi_usd", 3.0e6)), "oi": 1.0}
        quotes[inst] = make_quote("okx", inst, "swap", [[ask, size]], [[bid, size]], ts, ts, seq=1)
    return swaps, tickers, oi, quotes


class OverheatMD:
    """과열 숏 후보 단위 시험용 가짜 어댑터(OKX 펀딩만)."""

    def __init__(self, funding=None):
        self.funding = funding if funding is not None else {}

    def okx_funding_rate(self, inst):
        v = self.funding.get(inst, 0.05)
        if v is None:
            return None
        return {"funding_rate_pct": float(v), "funding_time_ms": ts_ms(T0),
                "next_funding_time_ms": ts_ms(T0) + 3600_000}


def _oh_build(cfg, md, regime="BULL", rows=None, specs=None, slot_krw=500_000.0, fx_krw=1347.0,
              cooldowns=None, now_ms=None):
    rows = rows if rows is not None else [_oh_row()]
    specs = specs if specs is not None else [{"coin": "X"}]
    swaps, tickers, oi, quotes = _oh_bundle(specs)
    reg = regime if isinstance(regime, dict) else {"regime": regime}
    return st.build_overheat_short_candidates(
        md, cfg, reg, rows, swaps, tickers, oi, quotes,
        int(now_ms if now_ms is not None else ts_ms(T0)), slot_krw, fx_krw, cooldowns or {})


class V14OverheatGateTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.md = OverheatMD()

    def test_bull_regime_only(self):
        cfg = self.cfg
        self.assertEqual(len(_oh_build(cfg, self.md, regime="BULL")), 1)
        for reg in ("NEUTRAL", "BEAR", "CRASH"):
            self.assertEqual(_oh_build(cfg, self.md, regime=reg), [], reg)
        # 문자열 국면·dict 국면 모두
        self.assertEqual(len(_oh_build(cfg, self.md, regime={"regime": "BULL"})), 1)
        # enabled=false 면 국면과 무관하게 0건
        off = copy.deepcopy(cfg)
        off["perp"]["overheat_short"]["enabled"] = False
        self.assertEqual(_oh_build(off, self.md, regime="BULL"), [])

    def test_chg24_wpi5_volratio_boundaries(self):
        cfg, md = self.cfg, self.md
        self.assertEqual(len(_oh_build(cfg, md, rows=[_oh_row(chg24=15.0)])), 1)
        self.assertEqual(_oh_build(cfg, md, rows=[_oh_row(chg24=14.9)]), [])
        self.assertEqual(len(_oh_build(cfg, md, rows=[_oh_row(wpi5=-15.0)])), 1)
        self.assertEqual(_oh_build(cfg, md, rows=[_oh_row(wpi5=-14.9)]), [])
        self.assertEqual(len(_oh_build(cfg, md, rows=[_oh_row(vol_ratio=1.5)])), 1)
        self.assertEqual(_oh_build(cfg, md, rows=[_oh_row(vol_ratio=1.49)]), [])
        # 세 조건 동시 통과(경계값) 1건
        self.assertEqual(len(_oh_build(cfg, md, rows=[_oh_row(chg24=15.0, wpi5=-15.0, vol_ratio=1.5)])), 1)

    def test_funding_oi_vol24_spread_depth_blocks(self):
        cfg = self.cfg
        # 펀딩 경계: +0.03% 통과 · +0.0299% 차단 · 조회 실패(None) 차단
        self.assertEqual(len(_oh_build(cfg, OverheatMD({X_INST: 0.03}))), 1)
        self.assertEqual(_oh_build(cfg, OverheatMD({X_INST: 0.0299})), [])
        self.assertEqual(_oh_build(cfg, OverheatMD({X_INST: None})), [])
        # OI $1M · 스왑 24h $5M 경계
        self.assertEqual(len(_oh_build(cfg, self.md, specs=[{"coin": "X", "oi_usd": 1_000_000}])), 1)
        self.assertEqual(_oh_build(cfg, self.md, specs=[{"coin": "X", "oi_usd": 999_999}]), [])
        self.assertEqual(len(_oh_build(cfg, self.md, specs=[{"coin": "X", "vol_usd": 5_000_000}])), 1)
        self.assertEqual(_oh_build(cfg, self.md, specs=[{"coin": "X", "vol_usd": 4_999_999}]), [])
        # 스프레드 0.148% 통과(10.0074/9.9926) · 0.16% 차단(10.008/9.992)
        self.assertEqual(len(_oh_build(cfg, self.md, specs=[{"coin": "X", "ask": 10.0074, "bid": 9.9926}])), 1)
        self.assertEqual(_oh_build(cfg, self.md, specs=[{"coin": "X", "ask": 10.008, "bid": 9.992}]), [])
        # 얕은 책: 10% 잔량 상한으로 74.2코인 전량 체결 불가 → 깊이 점검 차단
        self.assertEqual(_oh_build(cfg, self.md, specs=[{"coin": "X", "size": 50.0}]), [])
        # ctVal 미확인·스테일 호가(10초 전) 차단
        self.assertEqual(_oh_build(cfg, self.md, specs=[{"coin": "X", "ct_val": 0.0}]), [])
        self.assertEqual(_oh_build(cfg, self.md, specs=[{"coin": "X", "ts": ts_ms(T0) - 10_000}]), [])

    def test_major_exclusion_cooldown_fields_and_sorting(self):
        cfg, md = self.cfg, self.md
        # 메이저 BTC/ETH/SOL 은 과열 숏 후보에서 제외
        for coin, ct in (("BTC", 0.01), ("ETH", 0.1), ("SOL", 1.0)):
            self.assertEqual(_oh_build(cfg, md, rows=[_oh_row(coin=coin)],
                                       specs=[{"coin": coin, "ct_val": ct}]), [], coin)
        # 쿨다운 24h: 같은 inst 해제 전 차단 · 해제 시각(<= now) 허용 · 다른 inst 는 영향 없음
        t = ts_ms(T0)
        self.assertEqual(_oh_build(cfg, md, now_ms=t, cooldowns={X_INST: iso_kst(T0 + timedelta(hours=23))}), [])
        self.assertEqual(len(_oh_build(cfg, md, now_ms=t, cooldowns={X_INST: iso_kst(T0)})), 1)
        self.assertEqual(len(_oh_build(cfg, md, now_ms=t, cooldowns={Y_INST: iso_kst(T0 + timedelta(hours=5))})), 1)
        # 후보 필드
        out = _oh_build(cfg, md)
        c = out[0]
        self.assertEqual(c["coin"], "X")
        self.assertEqual(c["okx_inst"], X_INST)
        self.assertEqual(c["sleeve"], "overheat_short")
        self.assertEqual(c["side"], "short")
        self.assertAlmostEqual(c["leverage"], 2.0)
        self.assertAlmostEqual(c["okx_ct_val"], 1.0)
        self.assertAlmostEqual(c["funding_pct_8h"], 0.05)
        self.assertAlmostEqual(c["funding_pct_day"], 0.15)
        self.assertAlmostEqual(c["spread_pct"], 0.01, places=4)
        self.assertAlmostEqual(c["depth_fill_ratio"], 1.0, places=6)
        self.assertAlmostEqual(c["book_impact_pct"], 0.0, places=4)
        sig = c["signal"]
        for k in ("chg24", "wpi5", "vol_ratio", "funding_pct_8h", "oi_usd", "vol24_usd", "spread_pct"):
            self.assertIn(k, sig)
        self.assertAlmostEqual(sig["chg24"], 20.0)
        self.assertAlmostEqual(sig["wpi5"], -20.0)
        self.assertTrue(c["passed"])
        self.assertEqual(c["rejects"], [])
        # 정렬: 펀딩 높은 순 (Y 0.08 > X 0.05)
        md2 = OverheatMD({X_INST: 0.05, Y_INST: 0.08})
        rows = [_oh_row(coin="X"), _oh_row(coin="Y", chg24=25.0)]
        specs = [{"coin": "X"}, {"coin": "Y"}]
        out2 = _oh_build(cfg, md2, rows=rows, specs=specs)
        self.assertEqual([c["coin"] for c in out2], ["Y", "X"])


# --------------------------------------------------------------------------
# 4. run_cycle 통합 (가짜 어댑터 — 네트워크 없음)
# --------------------------------------------------------------------------
def _args(t, d):
    return type("A", (), {"as_of": iso_kst(t), "round": 1, "state_dir": d,
                          "dry_run": False, "scan_only": False})()


def _fx_rows(t, px=1347.0):
    b = t.replace(second=0, microsecond=0) - timedelta(minutes=1)
    return [{"candle_date_time_kst": b.strftime("%Y-%m-%dT%H:%M:%S"),
             "trade_price": px, "timestamp": ts_ms(b)}]


class OverheatCycleMD(CycleFakeMD):
    """run_cycle 종단 시험용 — CycleFakeMD(업비트·FX) + OKX 선물(과열 숏 후보)."""

    def __init__(self):
        super().__init__()
        self.okx_books = {}
        self.swaps = {}
        self.okx_tickers = {}
        self.oi = {}
        self.funding = {}
        self.marks = {}
        self.minute = {}
        self.hist = {}
        self.scan = {}
        self.tier_none = False

    def tickers(self, markets):
        out = super().tickers(markets)
        if "KRW-BTC" in out:      # BTC 24h +1% · 20일선 +1.94% → BULL 국면
            out["KRW-BTC"] = dict(out["KRW-BTC"], signed_change_rate=0.01)
        for coin, spec in self.scan.items():
            m = f"KRW-{coin}"
            if m in markets:
                out[m] = {"market": m, "trade_price": 100.0,
                          "signed_change_rate": float(spec.get("chg24_pct", 20.0)) / 100.0,
                          "acc_trade_price_24h": float(spec.get("val24", 5e9))}
        return out

    def daily_candles(self, market, count=15):
        if market == "KRW-BTC":
            return [{"trade_price": 98_000_000.0} for _ in range(30)]
        return super().daily_candles(market, count)

    def okx_quote(self, inst, recv_ms=None, depth=20, ct_val=None):
        b = self.okx_books.get(inst)
        if not b:
            return None
        asks, bids = b
        ms = int(recv_ms) if recv_ms is not None else int(self.recv_ms)
        return make_quote("okx", inst, "swap", asks, bids, ms, ms, seq=ms)

    def okx_swaps(self):
        return self.swaps

    def okx_swap_tickers(self):
        return self.okx_tickers

    def okx_open_interest(self):
        return self.oi

    def okx_tier_for(self, inst, contracts, checked_ms=None):
        if self.tier_none:
            return None
        return {"tier": "1", "mmr": 0.004, "max_lever": 100.0, "max_sz": 1000.0, "min_sz": 0.0,
                "imr": 0.02, "checked_ms": int(checked_ms if checked_ms is not None else ts_ms(T0)),
                "source": "test"}

    def okx_funding_rate(self, inst):
        v = self.funding.get(inst, 0.05)
        if v is None:
            return None
        return {"funding_rate_pct": float(v), "funding_time_ms": ts_ms(T0) + 3600_000,
                "next_funding_time_ms": ts_ms(T0) + 3600_000}

    def okx_funding_history(self, inst, limit=100):
        return self.hist.get(inst, [])

    def okx_candles(self, inst, bar="1m", limit=300):
        return self.minute.get(inst, [])

    def okx_mark_price(self, inst):
        return self.marks.get(inst)


def _base_md(t, coins=("X",), funding=0.05, px=10.0, minute=None):
    md = OverheatCycleMD()
    md.rows = _fx_rows(t)
    md.recv_ms = ts_ms(t)
    md.scan = {c: {"chg24_pct": 20.0} for c in coins}
    for c in coins:
        inst = f"{c}-USDT-SWAP"
        md.swaps[c] = {"inst_id": inst, "ct_val": 1.0, "lot_sz": 0.01, "min_sz": 0.01, "max_lever": 100.0}
        md.okx_tickers[inst] = {"last": px, "ask": px, "bid": px, "vol_ccy24h": 2.0e9 / px, "ts": ts_ms(t)}
        md.oi[inst] = {"oi_usd": 5.0e6, "oi": 1.0}
        md.okx_books[inst] = ([[px + 0.0005, 1_000_000.0]], [[px - 0.0005, 1_000_000.0]])
        md.funding[inst] = funding
        md.marks[inst] = px
    if minute:
        md.minute.update(minute)
    md.quotes["KRW-USDT"] = ([[1347.0, 10_000_000]], [[1346.0, 10_000_000]], 1347.0)
    return md


def _run_cycle(cfg, t, d, md, candidates=None):
    E.set_order_clock(lambda: ts_ms(t))
    try:
        with mock.patch.object(E.prelim, "build_candidates",
                               side_effect=lambda *a, **k: [copy.deepcopy(c) for c in (candidates or [])]):
            return E.run_cycle(cfg, _args(t, d), md=md, now=t)
    finally:
        E.set_order_clock(None)


def _rows(paths):
    return Ledger(paths["ledger"]).load().rows


def _spec(ct_val=1.0):
    return {"ct_val": float(ct_val), "lot_sz": 0.01, "min_sz": 0.01, "mmr": 0.004, "max_lever": 100.0,
            "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}


class V14RunCycleTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def test_entry_margin_10pct_2x_stop_plus3pct(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            # t0: OKX USDT 0 → 업비트 KRW-USDT 매수(PERP_FUNDING) + 15분 잠금 전송
            self.assertEqual(_run_cycle(cfg, T0, d, _base_md(T0), candidates=[_oh_row()]), 0)
            rows = _rows(paths)
            buys = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "spot_buy"]
            self.assertEqual(len(buys), 1)
            self.assertEqual((buys[0]["symbol"], buys[0]["reason"]), ("KRW-USDT", "PERP_FUNDING"))
            self.assertEqual([r for r in rows if r.get("trade_kind") == "swap_open"], [])
            # t1(16분 뒤): 전송 도착 → OVERHEAT_SHORT_ENTRY
            t1 = T0 + timedelta(minutes=16)
            self.assertEqual(_run_cycle(cfg, t1, d, _base_md(t1), candidates=[_oh_row()]), 0)
            rows = _rows(paths)
            opens = [r for r in rows if r.get("trade_kind") == "swap_open"]
            self.assertEqual(len(opens), 1)
            r = opens[0]
            self.assertEqual(r["reason"], "OVERHEAT_SHORT_ENTRY")
            self.assertEqual(r["sleeve"], "overheat_short")
            self.assertEqual(r["symbol"], X_INST)
            self.assertEqual(r["position_side"], "short")
            self.assertAlmostEqual(r["leverage"], 2.0)
            self.assertAlmostEqual(r["ct_val"], 1.0)
            self.assertEqual(r["tier"], "1")
            self.assertEqual(r["lever_checked_ms"], ts_ms(t1))
            self.assertLessEqual(r["age_ms"], 5000)
            self.assertGreaterEqual(r["age_ts_ms"], 0)
            self.assertLessEqual(r["age_ts_ms"], 5000)
            self.assertGreaterEqual(r["age_recv_ms"], 0)
            self.assertLessEqual(r["age_recv_ms"], 5000)
            sig = r["signal"]
            for k in ("chg24", "wpi5", "vol_ratio", "funding_pct_8h", "oi_usd", "vol24_usd", "spread_pct"):
                self.assertIn(k, sig)
            self.assertAlmostEqual(sig["funding_pct_8h"], 0.05)
            # 명목 = 계약 × ctVal × 체결가 · 증거금 = 명목 ÷ 2배 · 증거금 ≈ equity × 10%
            self.assertAlmostEqual(r["notional_usdt"], r["contracts"] * r["ct_val"] * r["price"], places=6)
            self.assertAlmostEqual(r["margin_usdt"], r["notional_usdt"] / 2.0, places=6)
            self.assertAlmostEqual(r["contracts"] % 0.01, 0.0, places=8)
            st_ = E.load_state(paths["state"])
            pos = st_["book"]["positions"][f"okx:{X_INST}"]
            self.assertEqual(pos["sleeve"], "overheat_short")
            self.assertAlmostEqual(pos["leverage"], 2.0)
            eq = float(st_["last_valuation"]["equity_krw"])
            self.assertAlmostEqual(pos["margin_usdt"] * 1347.0 / eq, 0.10, delta=0.002)
            # stop_px_usdt = 진입가 × 1.03 올림(1e-10)
            hard = float(r["price"]) * 1.03
            self.assertAlmostEqual(pos["stop_px_usdt"], math.ceil(hard * 1e10) / 1e10, places=10)
            self.assertGreaterEqual(pos["stop_px_usdt"], hard)
            self.assertAlmostEqual(pos["entry_px_usdt"], float(r["price"]), places=8)
            # 5분 손절 감시(check.sh) 호환 필드
            self.assertEqual(pos["inst_id"], X_INST)
            self.assertEqual(pos["side"], "short")
            self.assertIsInstance(pos["stop_px_usdt"], (int, float))
            brief = paths["briefing"].read_text(encoding="utf-8")
            self.assertIn(f"[overheat_short] short {X_INST}", brief)
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])

    def test_hard_stop_minus3pct_and_24h_cooldown_blocks_reentry(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            self.assertEqual(_run_cycle(cfg, T0, d, _base_md(T0), candidates=[_oh_row()]), 0)
            t1 = T0 + timedelta(minutes=16)
            self.assertEqual(_run_cycle(cfg, t1, d, _base_md(t1), candidates=[_oh_row()]), 0)
            rows = _rows(paths)
            opens = [r for r in rows if r.get("trade_kind") == "swap_open"]
            self.assertEqual(len(opens), 1)
            entry = float(opens[0]["price"])
            st_ = E.load_state(paths["state"])
            contracts = float(st_["book"]["positions"][f"okx:{X_INST}"]["contracts"])
            n_buys = len([r for r in rows if r.get("trade_kind") == "spot_buy"])

            # t2: 1분봉 종가 +3.1% (하드스톱 +3.0% 위) → HARD_STOP
            t2 = t1 + timedelta(minutes=30)
            md = _base_md(t2, px=entry * 1.031)
            md.minute[X_INST] = [{"ts": ts_ms(t1) + 10 * 60_000, "o": entry, "h": entry * 1.035,
                                  "l": entry, "c": entry * 1.031, "confirm": True}]
            self.assertEqual(_run_cycle(cfg, t2, d, md, candidates=[_oh_row()]), 0)
            rows = _rows(paths)
            closes = [r for r in rows if r.get("trade_kind") == "swap_close"]
            self.assertEqual(len(closes), 1)
            self.assertEqual(closes[0]["reason"], "HARD_STOP")
            self.assertTrue(closes[0]["closed"])
            self.assertAlmostEqual(closes[0]["contracts"], contracts)
            st2 = E.load_state(paths["state"])
            self.assertEqual(st2["book"]["positions"], {})
            self.assertEqual(st2["overheat_short_cooldowns"][X_INST], iso_kst(t2 + timedelta(hours=24)))
            # 같은 회차에 재진입 없음(쿨다운이 후보를 막고 USDT 매수도 다시 하지 않는다)
            self.assertEqual(len([r for r in rows if r.get("trade_kind") == "swap_open"]), 1)
            self.assertEqual(len([r for r in rows if r.get("trade_kind") == "spot_buy"]), n_buys)
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])

            # t3: 신호는 여전히 유효하지만 쿨다운 24h → 재진입 없음
            t3 = t2 + timedelta(minutes=30)
            self.assertEqual(_run_cycle(cfg, t3, d, _base_md(t3, px=entry), candidates=[_oh_row()]), 0)
            rows3 = _rows(paths)
            self.assertEqual([r for r in rows3 if r.get("trade_kind") == "swap_open"], opens)
            self.assertEqual(len([r for r in rows3 if r.get("trade_kind") == "spot_buy"]), n_buys)
            self.assertTrue(finals_audit.audit_rows(rows3)["ok"])

    def test_one_slot_cap_blocks_second_overheat(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            self.assertEqual(_run_cycle(cfg, T0, d, _base_md(T0), candidates=[_oh_row()]), 0)
            t1 = T0 + timedelta(minutes=16)
            self.assertEqual(_run_cycle(cfg, t1, d, _base_md(t1), candidates=[_oh_row()]), 0)
            rows = _rows(paths)
            self.assertEqual(len([r for r in rows if r.get("trade_kind") == "swap_open"]), 1)
            # t2: X 보유 중 + Y 도 과열 조건 충족 → 1슬롯 상한으로 추가 진입 없음
            t2 = t1 + timedelta(minutes=30)
            md2 = _base_md(t2, coins=("X", "Y"))
            self.assertEqual(_run_cycle(cfg, t2, d, md2,
                                        candidates=[_oh_row(coin="X"), _oh_row(coin="Y", chg24=25.0)]), 0)
            rows2 = _rows(paths)
            opens2 = [r for r in rows2 if r.get("trade_kind") == "swap_open"]
            self.assertEqual([r["symbol"] for r in opens2], [X_INST])
            st2 = E.load_state(paths["state"])
            self.assertEqual(list(st2["book"]["positions"].keys()), [f"okx:{X_INST}"])
            self.assertEqual(st2["signal_state"].get("overheat_short_top"), [])
            self.assertTrue(finals_audit.audit_rows(rows2)["ok"])

    def _direct_enter(self, md, rows=None):
        cfg = E.load_config()
        state = E.new_state(cfg, 1, T0)
        book = Book(state["book"], Ledger(None), fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg))
        book.deposit("upbit", "KRW", 5_000_000.0, T0, reason="test")
        book.deposit("okx", "USDT", 3000.0, T0, reason="test")
        qs = QuoteBook()
        marks = {}
        E.set_order_clock(lambda: ts_ms(T0))
        try:
            done = E._enter_perps(cfg, md, book, state, T0, FX, marks, qs, {"regime": "BULL"},
                                  rows if rows is not None else [_oh_row()], eval_fx=FX,
                                  clock=lambda: ts_ms(T0))
        finally:
            E.set_order_clock(None)
        return cfg, state, book, done

    def test_okx_guards_stale_quote_ctval_tier_apply(self):
        # (a) 정상 — 5초 이내 호가·ctVal·tier 확인 후 진입, 증거금 10%·2배
        cfg, state, book, done = self._direct_enter(_base_md(T0))
        self.assertEqual(len(done), 1)
        r = done[0]
        self.assertEqual((r["reason"], r["sleeve"], r["symbol"], r["position_side"]),
                         ("OVERHEAT_SHORT_ENTRY", "overheat_short", X_INST, "short"))
        self.assertAlmostEqual(r["leverage"], 2.0)
        eq = float(book.valuation({}, FX)["equity_krw"])
        self.assertAlmostEqual(r["margin_usdt"] * 1347.0 / eq, 0.10, delta=0.002)
        self.assertTrue(finals_audit.audit_rows(book.ledger.rows)["ok"])

        # (b) 스테일 호가(10초 전) → 깊이·5초 관문에서 차단
        md = _base_md(T0)
        md.recv_ms = ts_ms(T0) - 10_000
        _cfg, state, book, done = self._direct_enter(md)
        self.assertEqual(done, [])
        self.assertEqual(book.state["positions"], {})
        self.assertEqual(state["signal_state"].get("overheat_short_top"), [])

        # (c) ctVal 확인 불가 → CTVAL_UNAVAILABLE, 진입 없음
        md = _base_md(T0)
        md.swaps["X"]["ct_val"] = 0
        _cfg, state, book, done = self._direct_enter(md)
        self.assertEqual(done, [])
        self.assertEqual(book.state["positions"], {})
        self.assertTrue(any(r.get("event") == "CTVAL_UNAVAILABLE" for r in book.ledger.rows))

        # (d) tier 조회 실패 → LEVERAGE_NOT_CHECKED, 진입 없음
        md = _base_md(T0)
        md.tier_none = True
        _cfg, state, book, done = self._direct_enter(md)
        self.assertEqual(done, [])
        self.assertEqual(book.state["positions"], {})
        self.assertTrue(any(r.get("event") == "LEVERAGE_NOT_CHECKED" for r in book.ledger.rows))

    def test_reconcile_and_round_lock_liquidated(self):
        cfg = E.load_config()
        state = E.new_state(cfg, 1, T0)
        book = Book(state["book"], Ledger(None), fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg))
        book.deposit("upbit", "KRW", 5_000_000.0, T0, reason="test")
        book.deposit("okx", "USDT", 3000.0, T0, reason="test")
        qs = QuoteBook()
        qs.put(make_quote("okx", X_INST, "swap", [[10.05, 100000.0]], [[9.95, 100000.0]],
                          ts_ms(T0), ts_ms(T0), seq=1))
        rm = book.swap_open("okx", X_INST, "short", 20.0, 2.0, qs, T0, FX, spec=_spec(1.0),
                            now_ms=ts_ms(T0), reason="OVERHEAT_SHORT_ENTRY",
                            extra={"sleeve": "overheat_short", "signal": {"chg24": 20.0}})
        pos = book.state["positions"][f"okx:{X_INST}"]
        pos["stop_px_usdt"] = math.ceil(float(rm["price"]) * 1.03 * 1e10) / 1e10
        pos["sleeve"] = "overheat_short"
        rows = book.ledger.rows

        # (1) 원장 재구성: sleeve·stop_px_usdt +3.0% 복원
        st2 = E.new_state(cfg, 1, T0)
        book2 = Book(st2["book"], Ledger(None), fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg))
        E._reconcile_book_balances(cfg, book2, rows)
        p2 = book2.state["positions"][f"okx:{X_INST}"]
        self.assertEqual(p2["side"], "short")
        self.assertEqual(p2["sleeve"], "overheat_short")
        self.assertAlmostEqual(p2["stop_px_usdt"], round(float(rm["price"]) * 1.03, 10), places=8)
        self.assertAlmostEqual(st.hard_stop_for(cfg, X_INST, p2["sleeve"]), 3.0)

        # (2) 공개 한계: open 줄에 슬리브 표시(sleeve·OVERHEAT_SHORT_ENTRY)가 전혀 없으면
        #     알트 기본 하드스톱 −3.5% 로 떨어진다(ASSUMPTIONS_AND_GAPS §2-18 공개).
        rows_no_tag = copy.deepcopy(rows)
        for r in rows_no_tag:
            if r.get("trade_kind") == "swap_open":
                r.pop("sleeve", None)
                r["reason"] = "SHORT_ENTRY"
        st3 = E.new_state(cfg, 1, T0)
        book3 = Book(st3["book"], Ledger(None), fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg))
        E._reconcile_book_balances(cfg, book3, rows_no_tag)
        p3 = book3.state["positions"][f"okx:{X_INST}"]
        self.assertNotIn("sleeve", p3)
        self.assertAlmostEqual(p3["stop_px_usdt"], round(float(rm["price"]) * 1.035, 10), places=8)

        # (3) round_lock LIQUIDATED → 전량 청산(PROFIT_LOCK)·감사 ok·신규 진입 차단
        md = _base_md(T0)
        marks = {f"okx:{X_INST}": 10.0}
        qs2 = QuoteBook()
        state["meta"]["round_lock"] = "LIQUIDATED"
        E.set_order_clock(lambda: ts_ms(T0))
        try:
            E._round_lock_liquidate_all(cfg, md, book, state, T0, FX, marks, qs2, eval_fx=FX,
                                        clock=lambda: ts_ms(T0))
            self.assertEqual(book.state["positions"], {})
            closes = [r for r in book.ledger.rows if r.get("trade_kind") == "swap_close"]
            self.assertEqual(len(closes), 1)
            self.assertEqual((closes[0]["symbol"], closes[0]["reason"]), (X_INST, "PROFIT_LOCK"))
            aud = finals_audit.audit_rows(book.ledger.rows)
            self.assertTrue(aud["ok"], aud["errors"])
            done = E._enter_perps(cfg, md, book, state, T0, FX, marks, qs2, {"regime": "BULL"},
                                  [_oh_row()], eval_fx=FX, clock=lambda: ts_ms(T0))
            self.assertEqual(done, [])
        finally:
            E.set_order_clock(None)


# --------------------------------------------------------------------------
# 5. 청산 override (슬리브 config)
# --------------------------------------------------------------------------
class V14OverheatExitOverrideTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.oh = st.sleeve_cfg_for(self.cfg, X_INST, "overheat_short")
        self.opened = iso_kst(T0)

    def _pos(self, entry=100.0, stop=None):
        return {"side": "short", "entry_px_eff_usdt": entry, "entry_px_usdt": entry,
                "stop_px_usdt": stop if stop is not None else math.ceil(entry * 1.03 * 1e10) / 1e10,
                "extreme_px_usdt": entry, "tp1_done": False, "opened_at_kst": self.opened,
                "liq_px_usdt": 0.0, "mark_px_usdt": entry}

    def test_hard_stop_minus3pct(self):
        since = ts_ms(T0) - 120_000
        now = ts_ms(T0)
        stop = math.ceil(100.0 * 1.03 * 1e10) / 1e10     # 103.0
        p = self._pos(stop=stop)
        # +2.99% 종가 → 아직 유지
        c_ok = {"ts": now - 30_000, "o": 100.0, "h": 103.0, "l": 100.0, "c": 102.99, "confirm": True}
        self.assertIsNone(E.prelim.evaluate_perp_intrabar(p, [c_ok], since, now, self.oh))
        # +3.0% 종가 → HARD_STOP (정확히 하드스톱 라벨)
        c_hit = {"ts": now - 30_000, "o": 100.0, "h": 103.2, "l": 100.0, "c": 103.0, "confirm": True}
        res = E.prelim.evaluate_perp_intrabar(self._pos(stop=stop), [c_hit], since, now, self.oh)
        self.assertIsNotNone(res)
        self.assertEqual(res["reason"], "HARD_STOP")
        self.assertAlmostEqual(res["price"], 103.0)
        self.assertAlmostEqual(res["fraction"], 1.0)
        # 알트 기본(−3.5% → 103.5)은 같은 +3.0% 종가를 견딘다
        self.assertIsNone(E.prelim.evaluate_perp_intrabar(self._pos(stop=103.5), [c_hit], since, now, self.cfg))

    def test_profit_lock_plus3_5pct_and_trail_plus5pct_2pct(self):
        p = self._pos(stop=103.0)
        E.prelim.update_perp_risk(p, 96.6, self.oh)     # +3.4% — 아직
        self.assertAlmostEqual(p["stop_px_usdt"], 103.0, places=8)
        E.prelim.update_perp_risk(p, 96.5, self.oh)     # +3.5% → 손절선 진입가 −0.5%(99.5)
        self.assertAlmostEqual(p["stop_px_usdt"], 99.5, places=8)
        pa = self._pos(stop=103.5)
        E.prelim.update_perp_risk(pa, 96.5, self.cfg)   # 알트(+4.5% 트리거)는 아직
        self.assertAlmostEqual(pa["stop_px_usdt"], 103.5, places=8)
        E.prelim.update_perp_risk(p, 95.0, self.oh)     # +5.0% → 고점(95.0) 대비 2.0% 트레일 = 96.9
        self.assertAlmostEqual(p["stop_px_usdt"], round(95.0 * 1.02, 10), places=8)

    def test_tp1_plus7pct_half_and_alt_11pct(self):
        since = ts_ms(T0) - 120_000
        now = ts_ms(T0)
        # 저가 92.9(TP1 목표 93.0 터치) · 종가 93.2(트레일 손절선 94.758 아래) → TP1 50%
        c = {"ts": now - 30_000, "o": 94.0, "h": 94.0, "l": 92.9, "c": 93.2, "confirm": True}
        res = E.prelim.evaluate_perp_intrabar(self._pos(stop=103.0), [c], since, now, self.oh)
        self.assertIsNotNone(res)
        self.assertEqual(res["reason"], "TAKE_PROFIT_1")
        self.assertAlmostEqual(res["fraction"], 0.5)
        self.assertAlmostEqual(res["price"], 93.0)
        # 알트 TP1 은 +11%(89.0) — 저가 92.9 에서는 미발동
        self.assertIsNone(E.prelim.evaluate_perp_intrabar(self._pos(stop=103.5), [c], since, now, self.cfg))

    def test_time_stop_12h_min_gain_1_5pct(self):
        pos = self._pos(stop=103.0)
        # +0.5% 수익(가격 99.5) · 11h59m → 아직
        self.assertIsNone(E.prelim.plan_perp_exit(pos, 99.5, T0 + timedelta(hours=11, minutes=59), self.oh))
        # 12h & 수익 +1.5% 미달 → TIME_STOP
        self.assertEqual(E.prelim.plan_perp_exit(pos, 99.5, T0 + timedelta(hours=12), self.oh), (1.0, "TIME_STOP"))
        # +1.6% 수익(가격 98.4)이면 12h 지나도 유지
        self.assertIsNone(E.prelim.plan_perp_exit(pos, 98.4, T0 + timedelta(hours=13), self.oh))
        # 알트는 기존 24h · +3%
        self.assertEqual(E.prelim.plan_perp_exit(self._pos(stop=103.5), 99.5, T0 + timedelta(hours=24),
                                                 self.cfg), (1.0, "TIME_STOP"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
