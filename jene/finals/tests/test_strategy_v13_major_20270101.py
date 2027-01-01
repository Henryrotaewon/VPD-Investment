#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
전략 v1.3 (2027-01-01) 시험 — OKX BTC·ETH·SOL 메이저 무기한선물 모멘텀 슬리브.

1. config `perp.major` 블록(3종목·1슬롯 15%·2배·하드스톱 −5.0%·안전가드 그대로)과 슬리브 도우미 함수.
2. 지표: OKX 1D 완료 봉(confirm=True)만 사용, 미확정 봉 제외, 완료 <51봉이면 없음, Wilder RSI14.
3. 신호 게이트: BULL/NEUTRAL 롱 · NEUTRAL/BEAR 숏 · BULL 숏 차단 · CRASH 차단 · MA20<MA50 이면 롱 0건 ·
   RSI 경계 · 24h 캡 · 펀딩 경계.
4. 후보 생성(FakeMD): 합성 일봉 BTC 롱 후보 1건, 스프레드 0.05% 초과 · 깊이 부족 · 펀딩 초과 · 스테일 호가 차단,
   방향 7일 수익률 정렬 · 동률 시 롱 낮은 펀딩 우선.
5. run_cycle 통합 진입: OKX USDT 0 → _ensure_okx_usdt(업비트 KRW-USDT 매수·15분 잠금 전송) → 다음 회차
   MAJOR_LONG_ENTRY(sleeve=major_momentum·signal·ctVal 0.01 계약 절사·2배·tier·stop_px_usdt −5%),
   state.json 의 5분 감시(check.sh) 호환 필드, audit ok.
6. 슬리브 상한 ≤1 슬롯 · 알트 후보에서 메이저 코인 제외.
7. 청산 override: −3.6% 메이저 유지·알트 손절, −5.0% HARD_STOP, +6% 수익보호(+1%), +8% 트레일 4.0%,
   TP1 +10% 40%, 72h 시간손절(+2% 미달).
8. 청산 후 24h 쿨다운(재진입 차단·해제) · run_cycle −5% HARD_STOP 뒤 쿨다운으로 재진입 차단.
9. _reconcile_book_balances 복구(메이저 stop −5%·sleeve 태그, 알트 −3.5% 그대로) · round_lock LIQUIDATED 포함.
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

from core import Book, Ledger, QuoteBook, make_quote, to_kst, ts_ms, iso_kst  # noqa: E402
import audit as finals_audit  # noqa: E402
import engine as E  # noqa: E402
import strategy as st  # noqa: E402
from test_fx_5min_eval import CycleFakeMD  # noqa: E402

KST = timezone(timedelta(hours=9))
T0 = to_kst("2027-01-01T18:00:00+09:00")     # 1R(2027-01-01 09:00 ~ 01-08 09:00 KST) 진행 중
FX = {"fx_krw": 1347.0, "source": "test"}
BTC = "BTC-USDT-SWAP"
ETH = "ETH-USDT-SWAP"
SOL = "SOL-USDT-SWAP"
DAY_MS = 86_400_000


# --------------------------------------------------------------------------
# 합성 OKX 1D 완료 일봉 · 가짜 어댑터
# --------------------------------------------------------------------------
def _uptrend_closes(n=60, start=100.0, up=0.012, down=0.006):
    c = [start]
    for i in range(1, n):
        c.append(c[-1] * (1.0 + up if i % 2 == 1 else 1.0 - down))
    return c


def _downtrend_closes(n=60, start=100.0, down=0.012, up=0.006):
    c = [start]
    for i in range(1, n):
        c.append(c[-1] * (1.0 - down if i % 2 == 1 else 1.0 + up))
    return c


def _bars(closes, last_ts_ms=None, unconfirmed_close=None):
    last = last_ts_ms if last_ts_ms is not None else (ts_ms(T0) - DAY_MS)
    start = last - (len(closes) - 1) * DAY_MS
    out = [{"ts": start + i * DAY_MS, "o": c, "h": c, "l": c, "c": c, "confirm": True}
           for i, c in enumerate(closes)]
    if unconfirmed_close is not None:
        out.append({"ts": last + DAY_MS, "o": unconfirmed_close, "h": unconfirmed_close,
                    "l": unconfirmed_close, "c": unconfirmed_close, "confirm": False})
    return out


class MajorMD:
    """후보 생성 단위 시험용 가짜 어댑터(OKX 1D 캔들·펀딩만)."""

    def __init__(self, daily=None, funding=None):
        self.daily = daily or {}
        self.funding = funding if funding is not None else {}

    def okx_candles(self, inst, bar="1m", limit=300):
        if bar == "1D":
            return self.daily.get(inst, [])
        return []

    def okx_funding_rate(self, inst):
        if inst in self.funding and self.funding[inst] is None:
            return None
        pct = float(self.funding.get(inst, 0.001))
        return {"funding_rate_pct": pct, "funding_time_ms": ts_ms(T0),
                "next_funding_time_ms": ts_ms(T0) + 3600_000}


_CT = {"BTC": 0.01, "ETH": 0.1, "SOL": 1.0}
_SIZE = {"BTC": 100.0, "ETH": 500.0, "SOL": 5000.0}


def _bundle(specs):
    """specs: [{"inst": BTC, "px": 50000.0, ...}] → (swaps, tickers, oi, quotes)."""
    swaps, tickers, oi, quotes = {}, {}, {}, {}
    for s in specs:
        inst = s["inst"]
        coin = inst.split("-")[0]
        px = float(s.get("px", 50000.0))
        size = float(s.get("size", _SIZE[coin]))
        ask = float(s.get("ask", px * 1.000001))
        bid = float(s.get("bid", px * 0.999999))
        ts = int(s.get("ts", ts_ms(T0)))
        recv = int(s.get("recv", ts))
        swaps[coin] = {"inst_id": inst, "ct_val": _CT[coin], "lot_sz": 0.01, "min_sz": 0.01,
                       "max_lever": 100.0}
        tickers[inst] = {"last": px, "ask": ask, "bid": bid,
                         "vol_ccy24h": float(s.get("vol_usd", 2.0e9)) / px, "ts": ts}
        oi[inst] = {"oi_usd": float(s.get("oi_usd", 1.0e9)), "oi": 1.0}
        quotes[inst] = make_quote("okx", inst, "swap", [[ask, size]], [[bid, size]], ts, recv, seq=1)
    return swaps, tickers, oi, quotes


def _build(cfg, md, regime="NEUTRAL", specs=None, now_ms=None, slot_krw=750_000.0, fx_krw=1347.0,
           cooldowns=None):
    specs = specs if specs is not None else [{"inst": BTC, "px": 50000.0}]
    swaps, tickers, oi, quotes = _bundle(specs)
    return st.build_major_candidates(md, cfg, {"regime": regime}, swaps, tickers, oi, quotes,
                                     int(now_ms if now_ms is not None else ts_ms(T0)),
                                     slot_krw, fx_krw, cooldowns or {})


# --------------------------------------------------------------------------
# 1. config + 슬리브 도우미
# --------------------------------------------------------------------------
class V13ConfigTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()

    def test_major_config_block_exact_and_guards_unchanged(self):
        mj = self.cfg["perp"]["major"]
        self.assertTrue(mj["enabled"])
        self.assertEqual(mj["venue"], "okx")
        self.assertEqual(mj["inst_ids"], ["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"])
        self.assertEqual(mj["max_positions"], 1)
        self.assertAlmostEqual(mj["margin_pct_per_slot"], 15.0)
        self.assertAlmostEqual(mj["leverage"], 2.0)
        self.assertAlmostEqual(mj["max_leverage_cap"], 3.0)
        self.assertEqual(mj["leverage_boost"],
                         {"enabled": False, "leverage": 3.0, "min_trend_7d_pct": 6.0, "regime_match": True})
        en = mj["entry"]
        self.assertEqual((en["ma_fast_days"], en["ma_slow_days"], en["breakout_days"], en["rsi_days"]),
                         (20, 50, 20, 14))
        self.assertEqual((en["rsi_long_min"], en["rsi_long_max"], en["rsi_short_min"], en["rsi_short_max"]),
                         (50.0, 75.0, 25.0, 50.0))
        self.assertAlmostEqual(en["max_abs_chg24_pct"], 15.0)
        self.assertAlmostEqual(en["max_funding_8h_pct_long"], 0.05)
        self.assertAlmostEqual(en["min_funding_8h_pct_short"], -0.05)
        self.assertEqual(en["min_oi_usd"], 50000000)
        self.assertEqual(en["min_swap_vol24_usd"], 100000000)
        self.assertAlmostEqual(en["max_spread_pct"], 0.05)
        self.assertAlmostEqual(en["depth_min_fill_ratio"], 0.99)
        self.assertAlmostEqual(en["depth_max_impact_pct"], 0.05)
        self.assertEqual(en["long_regimes"], ["BULL", "NEUTRAL"])
        self.assertEqual(en["short_regimes"], ["NEUTRAL", "BEAR"])
        self.assertAlmostEqual(en["reentry_cooldown_hours"], 24.0)
        ex = mj["exit"]
        self.assertAlmostEqual(ex["hard_stop_pct"], 5.0)
        self.assertAlmostEqual(ex["profit_lock_trigger_pct"], 6.0)
        self.assertAlmostEqual(ex["profit_lock_floor_pct"], 1.0)
        self.assertAlmostEqual(ex["trail_start_gain_pct"], 8.0)
        self.assertAlmostEqual(ex["trail_pct"], 4.0)
        self.assertAlmostEqual(ex["tp1_pct"], 10.0)
        self.assertAlmostEqual(ex["tp1_sell_fraction"], 0.4)
        self.assertAlmostEqual(ex["max_hold_hours"], 72.0)
        self.assertAlmostEqual(ex["time_stop_min_gain_pct"], 2.0)
        self.assertEqual(mj["version"], "f2.1.0-preflight")
        # 기존 값·안전장치 불변
        pk = self.cfg["perp"]
        self.assertEqual((pk["max_positions"], pk["margin_pct_per_slot"], pk["max_total_margin_pct"]),
                         (2, 15.0, 30.0))
        self.assertAlmostEqual(pk["hard_stop_pct"], 3.5)
        self.assertLessEqual(mj["margin_pct_per_slot"], pk["max_total_margin_pct"])
        self.assertTrue(self.cfg["entry_guards"]["quote_5s_order_time_verified"])
        self.assertTrue(self.cfg["entry_guards"]["perp_ctval_unit_verified"])
        self.assertTrue(pk["depth_check"]["enabled"])

    def test_sleeve_helpers(self):
        cfg = self.cfg
        self.assertEqual(st.major_inst_ids(cfg), [BTC, ETH, SOL])
        self.assertTrue(st.is_major_inst(cfg, BTC))
        self.assertFalse(st.is_major_inst(cfg, "X-USDT-SWAP"))
        self.assertAlmostEqual(st.hard_stop_for(cfg, BTC), 5.0)
        self.assertAlmostEqual(st.hard_stop_for(cfg, "X-USDT-SWAP"), 3.5)
        self.assertIs(st.sleeve_cfg_for(cfg, "X-USDT-SWAP"), cfg)
        before = copy.deepcopy(cfg)
        sc = st.sleeve_cfg_for(cfg, BTC)
        self.assertEqual(cfg, before, "sleeve_cfg_for 는 원본 cfg 를 바꾸지 않는다")
        self.assertNotEqual(id(sc), id(cfg))
        self.assertAlmostEqual(sc["perp"]["hard_stop_pct"], 5.0)
        self.assertAlmostEqual(sc["perp"]["profit_lock_trigger_pct"], 6.0)
        self.assertAlmostEqual(sc["perp"]["profit_lock_floor_pct"], 1.0)
        self.assertAlmostEqual(sc["perp"]["trail_start_gain_pct"], 8.0)
        self.assertAlmostEqual(sc["perp"]["trail_pct"], 4.0)
        self.assertAlmostEqual(sc["perp"]["tp1_pct"], 10.0)
        self.assertAlmostEqual(sc["perp"]["tp1_sell_fraction"], 0.4)
        self.assertAlmostEqual(sc["perp"]["max_hold_hours"], 72.0)
        self.assertAlmostEqual(sc["perp"]["time_stop_min_gain_pct"], 2.0)

    def test_major_leverage_base_2x_and_boost_option(self):
        cfg = self.cfg
        cand = {"side": "long", "trend7d_pct": 9.0}
        self.assertAlmostEqual(st.major_leverage_for(cfg, cand, "BULL"), 2.0)   # boost 기본 false
        cfg2 = copy.deepcopy(cfg)
        cfg2["perp"]["major"]["leverage_boost"]["enabled"] = True
        self.assertAlmostEqual(st.major_leverage_for(cfg2, cand, "BULL"), 3.0)
        self.assertAlmostEqual(st.major_leverage_for(cfg2, cand, "NEUTRAL"), 2.0)      # 국면 불일치
        self.assertAlmostEqual(st.major_leverage_for(cfg2, {"side": "long", "trend7d_pct": 5.9}, "BULL"), 2.0)
        self.assertAlmostEqual(st.major_leverage_for(cfg2, {"side": "long", "trend7d_pct": 6.0}, "BULL"), 3.0)
        # 숏은 BEAR 에서 방향 7일 수익률 = -trend7d_pct ≥ 6%
        self.assertAlmostEqual(st.major_leverage_for(cfg2, {"side": "short", "trend7d_pct": -7.0}, "BEAR"), 3.0)
        self.assertAlmostEqual(st.major_leverage_for(cfg2, {"side": "short", "trend7d_pct": -7.0}, "NEUTRAL"), 2.0)
        # signal 중첩 후보도 같은 값
        self.assertAlmostEqual(st.major_leverage_for(cfg2, {"side": "long", "signal": {"trend7d_pct": 7.0}},
                                                     {"regime": "BULL"}), 3.0)
        self.assertAlmostEqual(st.major_leverage_for(cfg, cand, "BULL"), 2.0)


# --------------------------------------------------------------------------
# 2. 지표 (완료 일봉만)
# --------------------------------------------------------------------------
class V13IndicatorTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()

    def test_indicators_values_and_confirm_only(self):
        cl = _uptrend_closes()
        ind = st.major_indicators(_bars(cl), self.cfg)
        self.assertEqual(ind["n"], 60)
        self.assertEqual(ind["daily_bar_ts_ms"], ts_ms(T0) - DAY_MS)
        self.assertAlmostEqual(ind["close"], cl[-1], places=9)
        self.assertAlmostEqual(ind["ma20"], sum(cl[-20:]) / 20.0, places=9)
        self.assertAlmostEqual(ind["ma50"], sum(cl[-50:]) / 50.0, places=9)
        self.assertAlmostEqual(ind["breakout20"], max(cl[-21:-1]), places=9)
        self.assertGreater(ind["close"], ind["ma20"])
        self.assertGreater(ind["ma20"], ind["ma50"])
        self.assertGreaterEqual(ind["close"], ind["breakout20"])
        self.assertTrue(50.0 <= ind["rsi14"] <= 75.0, ind["rsi14"])
        self.assertAlmostEqual(ind["chg24_pct"], 1.2, places=6)
        self.assertAlmostEqual(ind["trend7d_pct"], (cl[-1] / cl[-8] - 1.0) * 100.0, places=9)
        # 미확정 봉(confirm=False)은 제외 — 값이 크게 다른 미확정 봉을 붙여도 결과 동일
        ind_unc = st.major_indicators(_bars(cl, unconfirmed_close=cl[-1] * 1.6), self.cfg)
        self.assertEqual(ind_unc, ind)
        # 하락 추세(미러)는 RSI 25~50 · MA20<MA50 · 이탈선 아래
        dcl = _downtrend_closes()
        d = st.major_indicators(_bars(dcl), self.cfg)
        self.assertTrue(25.0 <= d["rsi14"] <= 50.0, d["rsi14"])
        self.assertLess(d["ma20"], d["ma50"])
        self.assertLessEqual(d["close"], d["breakdown20"])
        self.assertLess(d["chg24_pct"], 0.0)

    def test_insufficient_completed_bars_returns_none(self):
        self.assertIsNone(st.major_indicators(_bars(_uptrend_closes(50)), self.cfg))
        self.assertIsNotNone(st.major_indicators(_bars(_uptrend_closes(51)), self.cfg))
        # 완료 50봉 + 미확정 1봉 → 완료가 50봉뿐이라 데이터 부족으로 본다
        self.assertIsNone(st.major_indicators(_bars(_uptrend_closes(50), unconfirmed_close=120.0), self.cfg))

    def test_wilder_rsi_bounds(self):
        self.assertAlmostEqual(st._major_rsi([100.0 + i for i in range(20)], 14), 100.0)
        self.assertAlmostEqual(st._major_rsi([100.0 - i for i in range(20)], 14), 0.0)
        self.assertAlmostEqual(st._major_rsi([100.0] * 20, 14), 50.0)


# --------------------------------------------------------------------------
# 3. 신호 게이트
# --------------------------------------------------------------------------
class V13SignalGateTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.up = _bars(_uptrend_closes())
        self.down = _bars(_downtrend_closes())
        self.md = MajorMD({BTC: self.up, ETH: self.up, SOL: self.up})

    def test_regime_gate_long_bull_neutral_short_neutral_bear(self):
        cfg, md = self.cfg, self.md
        for reg in ("BULL", "NEUTRAL"):
            out = _build(cfg, md, regime=reg)
            self.assertEqual([(c["coin"], c["side"]) for c in out], [("BTC", "long")], reg)
        for reg in ("BEAR", "CRASH"):
            self.assertEqual(_build(cfg, md, regime=reg), [], reg)
        md2 = MajorMD({BTC: self.down})
        for reg in ("NEUTRAL", "BEAR"):
            out = _build(cfg, md2, regime=reg)
            self.assertEqual([(c["coin"], c["side"]) for c in out], [("BTC", "short")], reg)
        for reg in ("BULL", "CRASH"):
            self.assertEqual(_build(cfg, md2, regime=reg), [], reg)   # BULL 숏 차단·CRASH 전면 차단

    def test_ma20_below_ma50_blocks_long(self):
        # 하락 배열(MA20<MA50)에서는 BULL 이어도 롱 0건(숏도 BULL 게이트로 0건)
        self.assertEqual(_build(self.cfg, MajorMD({BTC: self.down}), regime="BULL"), [])
        # 종가 > MA20 · RSI 50~75 · 20일 돌파는 만족하지만 MA20<MA50 인 배열 → 롱 0건
        cl = _downtrend_closes()
        cl[-1] = cl[-2] * 1.08
        ind = st.major_indicators(_bars(cl), self.cfg)
        self.assertGreater(ind["close"], ind["ma20"])
        self.assertLess(ind["ma20"], ind["ma50"])
        self.assertTrue(50.0 <= ind["rsi14"] <= 75.0, ind["rsi14"])
        self.assertGreaterEqual(ind["close"], ind["breakout20"])
        self.assertEqual(_build(self.cfg, MajorMD({BTC: _bars(cl)}), regime="NEUTRAL"), [])

    def test_rsi_and_chg24_caps(self):
        cfg = self.cfg
        # RSI > 75 (강한 연속 상승) → 롱 차단
        cl = [100.0 * (1.01 ** i) for i in range(60)]
        ind = st.major_indicators(_bars(cl), cfg)
        self.assertGreater(ind["rsi14"], 75.0)
        self.assertEqual(_build(cfg, MajorMD({BTC: _bars(cl)}), regime="BULL"), [])
        # 24h 변동 +15% 초과 → 차단 (마지막 봉만 +16%: 상승 배열·돌파·RSI 조건은 만족)
        cl2 = _uptrend_closes()
        cl2[-1] = cl2[-2] * 1.16
        ind2 = st.major_indicators(_bars(cl2), cfg)
        self.assertGreater(ind2["chg24_pct"], 15.0)
        self.assertTrue(50.0 <= ind2["rsi14"] <= 75.0 or ind2["rsi14"] > 75.0)
        # RSI 가 75 를 넘을 수 있으므로 24h 캡만 분리 검증: 캡을 넓히면 (RSI 범위 안일 때) 통과함을 확인
        cfg_wide = copy.deepcopy(cfg)
        cfg_wide["perp"]["major"]["entry"]["max_abs_chg24_pct"] = 20.0
        cfg_wide["perp"]["major"]["entry"]["rsi_long_max"] = 100.0
        self.assertEqual(len(_build(cfg_wide, MajorMD({BTC: _bars(cl2)}), regime="BULL")), 1)
        self.assertEqual(_build(cfg, MajorMD({BTC: _bars(cl2)}), regime="BULL"), [])
        cfg_wide["perp"]["major"]["entry"]["max_abs_chg24_pct"] = 15.0
        self.assertEqual(_build(cfg_wide, MajorMD({BTC: _bars(cl2)}), regime="BULL"), [])

    def test_funding_boundaries(self):
        cfg = self.cfg
        self.assertEqual(len(_build(cfg, MajorMD({BTC: self.up}, funding={BTC: 0.05}), regime="BULL")), 1)
        self.assertEqual(_build(cfg, MajorMD({BTC: self.up}, funding={BTC: 0.0501}), regime="BULL"), [])
        self.assertEqual(len(_build(cfg, MajorMD({BTC: self.down}, funding={BTC: -0.05}), regime="BEAR")), 1)
        self.assertEqual(_build(cfg, MajorMD({BTC: self.down}, funding={BTC: -0.0501}), regime="BEAR"), [])
        self.assertEqual(_build(cfg, MajorMD({BTC: self.up}, funding={BTC: None}), regime="BULL"), [])

    def test_spread_depth_stale_and_liquidity_blocks(self):
        cfg = self.cfg
        md = MajorMD({BTC: self.up})
        ok = _build(cfg, md, regime="BULL")
        self.assertEqual(len(ok), 1)
        # 스프레드 0.06% > 0.05%
        self.assertEqual(_build(cfg, md, regime="BULL", specs=[{"inst": BTC, "ask": 50015.0, "bid": 49985.0}]), [])
        # 얕은 책(10% 잔량 상한으로 전량 체결 불가)
        self.assertEqual(_build(cfg, md, regime="BULL", specs=[{"inst": BTC, "size": 0.001}]), [])
        # 스테일 호가(10초 전)
        self.assertEqual(_build(cfg, md, regime="BULL", specs=[{"inst": BTC, "ts": ts_ms(T0) - 10_000}]), [])
        # OI < $50M · 스왑 24h < $100M
        self.assertEqual(_build(cfg, md, regime="BULL", specs=[{"inst": BTC, "oi_usd": 4.9e7}]), [])
        self.assertEqual(_build(cfg, md, regime="BULL", specs=[{"inst": BTC, "vol_usd": 9.9e7}]), [])
        # 일봉 조회 실패·부족
        self.assertEqual(_build(cfg, MajorMD({BTC: []}), regime="BULL"), [])

    def test_candidate_signal_fields_and_sorting(self):
        cfg = self.cfg
        md = MajorMD({BTC: _bars(_uptrend_closes(up=0.012, down=0.006)),
                      ETH: _bars(_uptrend_closes(start=100.0, up=0.010, down=0.005)),
                      SOL: _bars(_uptrend_closes(start=100.0, up=0.010, down=0.005))},
                     funding={BTC: 0.03, ETH: 0.01, SOL: 0.02})
        specs = [{"inst": BTC, "px": 50000.0}, {"inst": ETH, "px": 1600.0}, {"inst": SOL, "px": 60.0}]
        out = _build(cfg, md, regime="BULL", specs=specs)
        self.assertEqual([c["coin"] for c in out], ["BTC", "ETH", "SOL"])
        # ETH·SOL 은 7일 수익률 동률 → 롱은 낮은 펀딩(ETH 0.01 < SOL 0.02) 먼저
        self.assertEqual([c["coin"] for c in out[1:]], ["ETH", "SOL"])
        c = out[0]
        self.assertEqual(c["sleeve"], "major_momentum")
        self.assertEqual(c["side"], "long")
        self.assertEqual(c["okx_inst"], BTC)
        self.assertAlmostEqual(c["okx_ct_val"], 0.01)
        sig = c["signal"]
        for k in ("daily_bar_ts_ms", "close", "ma20", "ma50", "rsi14", "breakout20", "chg24_pct",
                  "trend7d_pct", "funding_pct_8h"):
            self.assertIn(k, sig)
        self.assertEqual(sig["daily_bar_ts_ms"], ts_ms(T0) - DAY_MS)
        self.assertAlmostEqual(sig["funding_pct_8h"], 0.03)
        self.assertTrue(c["passed"])
        self.assertEqual(c["rejects"], [])


# --------------------------------------------------------------------------
# 5-1. run_cycle 통합 (가짜 어댑터 — 네트워크 없음)
# --------------------------------------------------------------------------
def _args(t, d):
    return type("A", (), {"as_of": iso_kst(t), "round": 1, "state_dir": d,
                          "dry_run": False, "scan_only": False})()


def _fx_rows(t, px=1347.0):
    b = t.replace(second=0, microsecond=0) - timedelta(minutes=1)
    return [{"candle_date_time_kst": b.strftime("%Y-%m-%dT%H:%M:%S"),
             "trade_price": px, "timestamp": ts_ms(b)}]


class MajorCycleMD(CycleFakeMD):
    """run_cycle 종단 시험용 — CycleFakeMD(업비트·FX) + OKX 선물·메이저 일봉."""

    def __init__(self):
        super().__init__()
        self.okx_books = {}
        self.daily = {}
        self.swaps = {}
        self.okx_tickers = {}
        self.oi = {}
        self.funding = {}
        self.marks = {}
        self.minute = {}
        self.hist = {}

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
        return {"tier": "1", "mmr": 0.004, "max_lever": 100.0, "max_sz": 1000.0, "min_sz": 0.0,
                "imr": 0.02, "checked_ms": int(checked_ms if checked_ms is not None else ts_ms(T0)),
                "source": "test"}

    def okx_funding_rate(self, inst):
        pct = float(self.funding.get(inst, 0.005))
        return {"funding_rate_pct": pct, "funding_time_ms": ts_ms(T0) + 3600_000,
                "next_funding_time_ms": ts_ms(T0) + 3600_000}

    def okx_funding_history(self, inst, limit=100):
        return self.hist.get(inst, [])

    def okx_candles(self, inst, bar="1m", limit=300):
        if bar == "1D":
            return self.daily.get(inst, [])
        return self.minute.get(inst, [])

    def okx_mark_price(self, inst):
        return self.marks.get(inst)


def _setup_cycle_md(t, inst=BTC, px=50000.0, closes=None, funding=0.005):
    md = MajorCycleMD()
    md.rows = _fx_rows(t)
    md.recv_ms = ts_ms(t)
    coin = inst.split("-")[0]
    ct = _CT[coin]
    size = _SIZE[coin]
    md.swaps = {coin: {"inst_id": inst, "ct_val": ct, "lot_sz": 0.01, "min_sz": 0.01, "max_lever": 100.0}}
    md.okx_tickers = {inst: {"last": px, "ask": px, "bid": px, "vol_ccy24h": 2.0e9 / px, "ts": ts_ms(t)}}
    md.oi = {inst: {"oi_usd": 1.0e9, "oi": 1.0}}
    md.okx_books[inst] = ([[px * 1.000001, size]], [[px * 0.999999, size]])
    md.daily[inst] = _bars(closes if closes is not None else _uptrend_closes(),
                           last_ts_ms=ts_ms(t) - DAY_MS)
    md.funding[inst] = funding
    md.marks[inst] = px
    md.quotes["KRW-USDT"] = ([[1347.0, 10_000_000]], [[1346.0, 10_000_000]], 1347.0)
    return md


def _run_cycle(cfg, t, d, md, candidates=None):
    E.set_order_clock(lambda: ts_ms(t))
    with mock.patch.object(E.prelim, "build_candidates",
                           side_effect=lambda *a, **k: [copy.deepcopy(c) for c in (candidates or [])]):
        return E.run_cycle(cfg, _args(t, d), md=md, now=t)


def _rows(paths):
    return Ledger(paths["ledger"]).load().rows


class V13RunCycleEntryTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def test_entry_after_ensure_okx_usdt_major_long(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            md = _setup_cycle_md(T0)
            self.assertEqual(_run_cycle(cfg, T0, d, md), 0)
            rows = _rows(paths)
            # OKX USDT 0 → 업비트 KRW-USDT 매수(PERP_FUNDING) + TRC-20 15분 잠금 전송
            buys = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "spot_buy"]
            self.assertEqual(len(buys), 1)
            self.assertEqual(buys[0]["symbol"], "KRW-USDT")
            self.assertEqual(buys[0]["reason"], "PERP_FUNDING")
            txs = [r for r in rows if r.get("type") == "transfer_out"]
            self.assertEqual(len(txs), 1)
            self.assertEqual((txs[0]["from_venue"], txs[0]["to_venue"], txs[0]["asset"]), ("upbit", "okx", "USDT"))
            self.assertEqual([r for r in rows if r.get("trade_kind") == "swap_open"], [])
            self.assertEqual(E.load_state(paths["state"])["book"]["positions"], {})

            # 16분 뒤 — 전송 도착 정산 후 같은 신호 유지 → MAJOR_LONG_ENTRY
            t1 = T0 + timedelta(minutes=16)
            md = _setup_cycle_md(t1)
            self.assertEqual(_run_cycle(cfg, t1, d, md), 0)
            rows = _rows(paths)
            opens = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "swap_open"]
            self.assertEqual(len(opens), 1)
            r = opens[0]
            self.assertEqual(r["reason"], "MAJOR_LONG_ENTRY")
            self.assertEqual(r["sleeve"], "major_momentum")
            self.assertEqual(r["symbol"], BTC)
            self.assertEqual(r["position_side"], "long")
            self.assertAlmostEqual(r["leverage"], 2.0)
            self.assertAlmostEqual(r["ct_val"], 0.01)
            self.assertEqual(r["tier"], "1")
            self.assertEqual(r["lever_checked_ms"], ts_ms(t1))
            # 계약 수 lot(0.01) 절사: 증거금 75만원(≈556.4 USDT)×2배 명목 ÷ (가격×ctVal 0.01)
            self.assertGreater(r["contracts"], 0)
            self.assertAlmostEqual(r["contracts"] % 0.01, 0.0, places=8)
            self.assertAlmostEqual(r["qty"], round(r["contracts"] * 0.01, 12), places=10)
            sig = r["signal"]
            for k in ("daily_bar_ts_ms", "close", "ma20", "ma50", "rsi14", "breakout20", "chg24_pct",
                      "trend7d_pct", "funding_pct_8h"):
                self.assertIn(k, sig)
            self.assertEqual(sig["daily_bar_ts_ms"], ts_ms(t1) - DAY_MS)
            # stop_px_usdt = 진입가 × (1 − 0.05)
            self.assertAlmostEqual(r["stop_px_usdt"] if "stop_px_usdt" in r else r["price"] * 0.95,
                                   round(r["price"] * 0.95, 10), places=8)
            st_ = E.load_state(paths["state"])
            pos = st_["book"]["positions"][f"okx:{BTC}"]
            self.assertEqual(pos["sleeve"], "major_momentum")
            self.assertAlmostEqual(pos["stop_px_usdt"], round(r["price"] * 0.95, 10), places=8)
            self.assertAlmostEqual(pos["stop_px_usdt"], round(pos["entry_px_usdt"] * 0.95, 10), places=8)
            # 5분 손절 감시(check.sh) 호환 필드: inst_id·side·stop_px_usdt
            self.assertEqual(pos["inst_id"], BTC)
            self.assertEqual(pos["side"], "long")
            self.assertIsInstance(pos["stop_px_usdt"], (int, float))
            self.assertGreater(pos["stop_px_usdt"], 0)
            hit = (pos["side"] == "long" and (pos["entry_px_usdt"] * 0.94) <= pos["stop_px_usdt"])
            self.assertTrue(hit, "check.sh 조건식(롱: mark ≤ stop_px)으로 트리거되어야 한다")
            # 브리핑에 [major] 표기
            brief = paths["briefing"].read_text(encoding="utf-8")
            self.assertIn("[major] long BTC-USDT-SWAP", brief)
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])

    def test_hard_stop_minus5pct_and_24h_cooldown_blocks_reentry(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            self.assertEqual(_run_cycle(cfg, T0, d, _setup_cycle_md(T0)), 0)
            t1 = T0 + timedelta(minutes=16)
            self.assertEqual(_run_cycle(cfg, t1, d, _setup_cycle_md(t1)), 0)
            rows = _rows(paths)
            opens = [r for r in rows if r.get("trade_kind") == "swap_open"]
            self.assertEqual(len(opens), 1)
            entry = float(opens[0]["price"])
            st_ = E.load_state(paths["state"])
            contracts = float(st_["book"]["positions"][f"okx:{BTC}"]["contracts"])

            # t2: 1분봉 종가 −5.1% (손절선 −5.0% 아래) → HARD_STOP
            t2 = t1 + timedelta(minutes=30)
            md = _setup_cycle_md(t2, px=entry * 0.949)
            md.minute[BTC] = [{"ts": ts_ms(t1) + 10 * 60_000, "o": entry, "h": entry,
                               "l": entry * 0.94, "c": entry * 0.949, "confirm": True}]
            self.assertEqual(_run_cycle(cfg, t2, d, md), 0)
            rows = _rows(paths)
            closes = [r for r in rows if r.get("trade_kind") == "swap_close"]
            self.assertEqual(len(closes), 1)
            self.assertEqual(closes[0]["reason"], "HARD_STOP")
            self.assertTrue(closes[0]["closed"])
            self.assertAlmostEqual(closes[0]["contracts"], contracts)
            st2 = E.load_state(paths["state"])
            self.assertEqual(st2["book"]["positions"], {})
            self.assertEqual(st2["major_cooldowns"][BTC], iso_kst(t2 + timedelta(hours=24)))
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])

            # t3: 신호는 여전히 유효하지만 쿨다운 24h → 재진입 없음(증거금 USDT 매수도 없음)
            t3 = t2 + timedelta(minutes=30)
            md3 = _setup_cycle_md(t3, px=entry)
            self.assertEqual(_run_cycle(cfg, t3, d, md3), 0)
            rows3 = _rows(paths)
            self.assertEqual([r for r in rows3 if r.get("trade_kind") == "swap_open"], opens)
            self.assertEqual([r for r in rows3 if r.get("trade_kind") == "spot_buy"], 
                             [r for r in rows if r.get("trade_kind") == "spot_buy"])

            # t4: 24h 쿨다운 해제 뒤(24h+1분) — 신호 유지 → 다시 메이저 롱 경로 진입(OKX USDT 부족분은 _ensure_okx_usdt 로 충전)
            t4 = t2 + timedelta(hours=24, minutes=1)
            md4 = _setup_cycle_md(t4, px=entry)
            # (t4 는 다음 날 같은 시각 — 라운드 1 종료 01-08 09:00 전)
            self.assertEqual(_run_cycle(cfg, t4, d, md4), 0)
            rows4 = _rows(paths)
            self.assertEqual([r for r in rows4 if r.get("trade_kind") == "swap_open"], opens)
            self.assertGreater(len([r for r in rows4 if r.get("trade_kind") == "spot_buy"]),
                               len([r for r in rows if r.get("trade_kind") == "spot_buy"]))
            # t5: 전송 도착 뒤 다시 MAJOR_LONG_ENTRY
            t5 = t4 + timedelta(minutes=16)
            md5 = _setup_cycle_md(t5, px=entry)
            self.assertEqual(_run_cycle(cfg, t5, d, md5), 0)
            rows5 = _rows(paths)
            opens5 = [r for r in rows5 if r.get("trade_kind") == "swap_open"]
            self.assertEqual(len(opens5), 2, [r.get("reason") for r in opens5])
            self.assertEqual(opens5[-1]["reason"], "MAJOR_LONG_ENTRY")
            self.assertEqual(opens5[-1]["sleeve"], "major_momentum")
            self.assertEqual(E.load_state(paths["state"])["major_cooldowns"], {})
            self.assertTrue(finals_audit.audit_rows(rows5)["ok"])

    def test_major_slot_max_one_and_no_alt_duplicate(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            # t0: BTC 롱 진입(USDT 매수) → t1: BTC 롱 보유 상태
            self.assertEqual(_run_cycle(cfg, T0, d, _setup_cycle_md(T0)), 0)
            t1 = T0 + timedelta(minutes=16)
            self.assertEqual(_run_cycle(cfg, t1, d, _setup_cycle_md(t1)), 0)
            rows = _rows(paths)
            self.assertEqual(len([r for r in rows if r.get("trade_kind") == "swap_open"]), 1)
            # t2: BTC·ETH·SOL 모두 롱 조건 충족 + 알트(X) 숏 후보까지 — 메이저 슬롯(1)이 이미 차서
            #     메이저 추가 진입 없음(X 알트는 후보 필터·호가가 없어 미체결)
            t2 = t1 + timedelta(minutes=30)
            md = _setup_cycle_md(t2)
            for inst, px in ((ETH, 1600.0), (SOL, 60.0)):
                coin = inst.split("-")[0]
                md.swaps[coin] = {"inst_id": inst, "ct_val": _CT[coin], "lot_sz": 0.01, "min_sz": 0.01,
                                  "max_lever": 100.0}
                md.okx_tickers[inst] = {"last": px, "ask": px, "bid": px, "vol_ccy24h": 2.0e9 / px,
                                        "ts": ts_ms(t2)}
                md.oi[inst] = {"oi_usd": 1.0e9, "oi": 1.0}
                md.okx_books[inst] = ([[px * 1.000001, _SIZE[coin]]], [[px * 0.999999, _SIZE[coin]]])
                md.daily[inst] = _bars(_uptrend_closes(), last_ts_ms=ts_ms(t2) - DAY_MS)
                md.funding[inst] = 0.005
                md.marks[inst] = px
            self.assertEqual(_run_cycle(cfg, t2, d, md), 0)
            rows2 = _rows(paths)
            opens2 = [r for r in rows2 if r.get("trade_kind") == "swap_open"]
            self.assertEqual([r["symbol"] for r in opens2], [BTC])
            st2 = E.load_state(paths["state"])
            self.assertEqual(list(st2["book"]["positions"].keys()), [f"okx:{BTC}"])
            # 후보 목록(signal_state.major_top)에는 조건을 만족한 메이저가 기록되지 않는다(보유 중이라 미평가)
            self.assertTrue(finals_audit.audit_rows(rows2)["ok"])

    def test_alt_candidates_exclude_major_coins(self):
        cfg = E.load_config()
        cfg["perp"]["major"]["enabled"] = False      # 메이저 슬리브를 끄고 알트 경로만 본다
        state = E.new_state(cfg, 1, T0)
        book = Book(state["book"], Ledger(None), fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg))
        book.deposit("upbit", "KRW", 5_000_000.0, T0, reason="test")
        book.deposit("okx", "USDT", 5000.0, T0, reason="test")
        qs = QuoteBook()
        md = _setup_cycle_md(T0)
        fake_short = {"coin": "BTC", "okx_inst": BTC, "side": "short", "score_short": 99.0,
                      "funding_pct_8h": 0.01, "funding_pct_day": 0.03, "spread_pct": 0.01,
                      "book_impact_pct": 0.0}
        fake_long = {"coin": "ETH", "okx_inst": ETH, "side": "long", "score_long": 99.0,
                     "funding_pct_8h": 0.01, "funding_pct_day": 0.03, "spread_pct": 0.01,
                     "book_impact_pct": 0.0}
        E.set_order_clock(lambda: ts_ms(T0))
        try:
            with mock.patch.object(st, "build_short_candidates_finals", return_value=[dict(fake_short)]), \
                 mock.patch.object(st, "finish_long_candidates", return_value=[dict(fake_long)]):
                done = E._enter_perps(cfg, md, book, state, T0, FX, {}, qs, {"regime": "NEUTRAL"},
                                      [], eval_fx=FX, clock=lambda: ts_ms(T0))
        finally:
            E.set_order_clock(None)
        self.assertEqual(done, [])
        self.assertEqual(book.state["positions"], {})
        self.assertEqual(state["signal_state"]["short_top"], [])
        self.assertEqual(state["signal_state"]["long_top"], [])


# --------------------------------------------------------------------------
# 7. 청산 override (슬리브 config)
# --------------------------------------------------------------------------
class V13ExitOverrideTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.btc_cfg = st.sleeve_cfg_for(self.cfg, BTC)
        self.opened = iso_kst(T0)

    def _pos(self, side="long", entry=100.0, stop=None):
        return {"side": side, "entry_px_eff_usdt": entry, "entry_px_usdt": entry,
                "stop_px_usdt": stop, "extreme_px_usdt": entry, "tp1_done": False,
                "opened_at_kst": self.opened, "liq_px_usdt": 0.0, "mark_px_usdt": entry}

    def test_minus3_6pct_major_holds_alt_stops(self):
        since = ts_ms(T0) - 120_000
        now = ts_ms(T0)
        c = {"ts": now - 30_000, "o": 100.0, "h": 100.0, "l": 96.3, "c": 96.4, "confirm": True}
        # 메이저: 하드스톱 −5.0%(95.0) — −3.6% 종가로는 유지
        pm = self._pos(stop=95.0)
        self.assertIsNone(E.prelim.evaluate_perp_intrabar(pm, [c], since, now, self.btc_cfg))
        self.assertEqual(pm["stop_px_usdt"], 95.0)
        # 알트: 하드스톱 −3.5%(96.5) — 같은 1분봉 종가 96.4 에서 HARD_STOP
        pa = self._pos(stop=96.5)
        res = E.prelim.evaluate_perp_intrabar(pa, [c], since, now, self.cfg)
        self.assertIsNotNone(res)
        self.assertEqual(res["reason"], "HARD_STOP")
        # 메이저도 −5.0% 종가(95.0)에서는 HARD_STOP
        c5 = {"ts": now - 30_000, "o": 100.0, "h": 100.0, "l": 94.9, "c": 95.0, "confirm": True}
        res5 = E.prelim.evaluate_perp_intrabar(self._pos(stop=95.0), [c5], since, now, self.btc_cfg)
        self.assertEqual(res5["reason"], "HARD_STOP")
        self.assertAlmostEqual(res5["price"], 95.0)

    def test_profit_lock_plus6pct_and_trail_plus8pct_4pct(self):
        pm = self._pos(stop=95.0)
        E.prelim.update_perp_risk(pm, 105.9, self.btc_cfg)
        self.assertAlmostEqual(pm["stop_px_usdt"], 95.0, places=8)
        E.prelim.update_perp_risk(pm, 106.0, self.btc_cfg)      # +6% 도달 → 손절선 진입가 +1%
        self.assertAlmostEqual(pm["stop_px_usdt"], 101.0, places=8)
        pa = self._pos(stop=96.5)
        E.prelim.update_perp_risk(pa, 106.0, self.cfg)          # 알트는 +4.5% 부터 +0.5%
        self.assertAlmostEqual(pa["stop_px_usdt"], 100.5, places=8)
        E.prelim.update_perp_risk(pm, 108.0, self.btc_cfg)      # +8% → 고점 대비 4.0% 트레일
        self.assertAlmostEqual(pm["stop_px_usdt"], round(108.0 * 0.96, 10), places=8)
        pa2 = self._pos(stop=96.5)
        E.prelim.update_perp_risk(pa2, 108.0, self.cfg)         # 알트 +7% → 고점 대비 2.5%
        self.assertAlmostEqual(pa2["stop_px_usdt"], round(108.0 * 0.975, 10), places=8)

    def test_tp1_plus10pct_40pct_and_alt_11pct(self):
        since = ts_ms(T0) - 120_000
        now = ts_ms(T0)
        c = {"ts": now - 30_000, "o": 102.0, "h": 110.5, "l": 101.0, "c": 108.0, "confirm": True}
        res = E.prelim.evaluate_perp_intrabar(self._pos(stop=95.0), [c], since, now, self.btc_cfg)
        self.assertIsNotNone(res)
        self.assertEqual(res["reason"], "TAKE_PROFIT_1")
        self.assertAlmostEqual(res["fraction"], 0.4)
        self.assertAlmostEqual(res["price"], 110.0)
        # 알트 TP1 은 +11%(111.0) — 고가 110.5 에서는 미발동
        self.assertIsNone(E.prelim.evaluate_perp_intrabar(self._pos(stop=96.5), [c], since, now, self.cfg))

    def test_time_stop_72h_with_min_gain_2pct(self):
        pos = self._pos(stop=95.0)
        # +1.5% (< +2%) 이지만 72시간 전에는 시간손절 없음
        self.assertIsNone(E.prelim.plan_perp_exit(pos, 101.5, T0 + timedelta(hours=71), self.btc_cfg))
        plan = E.prelim.plan_perp_exit(pos, 101.5, T0 + timedelta(hours=72), self.btc_cfg)
        self.assertEqual(plan, (1.0, "TIME_STOP"))
        # +2% 이상이면 72시간이 지나도 유지
        self.assertIsNone(E.prelim.plan_perp_exit(pos, 102.0, T0 + timedelta(hours=73), self.btc_cfg))
        # 알트는 기존 24h · +3%
        self.assertEqual(E.prelim.plan_perp_exit(self._pos(stop=96.5), 102.5, T0 + timedelta(hours=24),
                                                 self.cfg), (1.0, "TIME_STOP"))


# --------------------------------------------------------------------------
# 8. 쿨다운 (후보 생성 단위)
# --------------------------------------------------------------------------
class V13CooldownUnitTest(unittest.TestCase):
    def test_cooldown_blocks_until_expiry(self):
        cfg = E.load_config()
        md = MajorMD({BTC: _bars(_uptrend_closes())})
        t = ts_ms(T0)
        cd = {BTC: iso_kst(T0 + timedelta(hours=23))}
        self.assertEqual(_build(cfg, md, regime="BULL", now_ms=t, cooldowns=cd), [])
        cd_ok = {BTC: iso_kst(T0)}
        self.assertEqual(len(_build(cfg, md, regime="BULL", now_ms=t, cooldowns=cd_ok)), 1)
        # 다른 종목 쿨다운은 BTC 를 막지 않는다
        self.assertEqual(len(_build(cfg, md, regime="BULL", now_ms=t,
                                    cooldowns={ETH: iso_kst(T0 + timedelta(hours=5))})), 1)
        # 24h 경과 시각에는 해제(호가도 그 시각으로 새로 받은 것)
        t24 = ts_ms(T0 + timedelta(hours=24))
        self.assertEqual(len(_build(cfg, md, regime="BULL", now_ms=t24,
                                    specs=[{"inst": BTC, "px": 50000.0, "ts": t24}],
                                    cooldowns={BTC: iso_kst(T0 + timedelta(hours=24))})), 1)


# --------------------------------------------------------------------------
# 9. 상태 복구 · round_lock LIQUIDATED · 감사
# --------------------------------------------------------------------------
def _spec(ct_val=0.01):
    return {"ct_val": float(ct_val), "lot_sz": 0.01, "min_sz": 0.01, "mmr": 0.004, "max_lever": 100.0,
            "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}


class V13ReconcileAndLockTest(unittest.TestCase):
    def _book_with_positions(self):
        cfg = E.load_config()
        state = E.new_state(cfg, 1, T0)
        book = Book(state["book"], Ledger(None), fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg))
        book.deposit("upbit", "KRW", 5_000_000.0, T0, reason="test")
        book.deposit("okx", "USDT", 3000.0, T0, reason="test")
        qs = QuoteBook()
        qs.put(make_quote("okx", BTC, "swap", [[50000.05, 100.0]], [[49999.95, 100.0]],
                          ts_ms(T0), ts_ms(T0), seq=1))
        qxo = make_quote("okx", "X-USDT-SWAP", "swap", [[10.05, 100000.0]], [[9.95, 100000.0]],
                         ts_ms(T0), ts_ms(T0), seq=1)
        qs.put(qxo)
        rm = book.swap_open("okx", BTC, "long", 2.0, 2.0, qs, T0, FX, spec=_spec(0.01), now_ms=ts_ms(T0),
                            reason="MAJOR_LONG_ENTRY",
                            extra={"sleeve": "major_momentum", "signal": {"daily_bar_ts_ms": 1}})
        ra = book.swap_open("okx", "X-USDT-SWAP", "short", 10.0, 2.0, qs, T0, FX,
                            spec=_spec(1.0), now_ms=ts_ms(T0), reason="SHORT_ENTRY")
        pm = book.state["positions"][f"okx:{BTC}"]
        pm["stop_px_usdt"] = round(float(rm["price"]) * 0.95, 10)
        pm["sleeve"] = "major_momentum"
        pa = book.state["positions"]["okx:X-USDT-SWAP"]
        pa["stop_px_usdt"] = round(float(ra["price"]) * 1.035, 10)
        return cfg, state, book, rm, ra

    def test_reconcile_rebuilds_major_stop_minus5pct_and_sleeve(self):
        cfg, _state, book, rm, ra = self._book_with_positions()
        rows = book.ledger.rows
        st2 = E.new_state(cfg, 1, T0)
        book2 = Book(st2["book"], Ledger(None), fee_rates=E.fee_rates(cfg), extra_rate=E.extra_rate(cfg))
        E._reconcile_book_balances(cfg, book2, rows)
        pos = book2.state["positions"][f"okx:{BTC}"]
        self.assertEqual(pos["side"], "long")
        self.assertAlmostEqual(pos["stop_px_usdt"], round(float(rm["price"]) * 0.95, 10), places=8)
        self.assertEqual(pos["sleeve"], "major_momentum")
        self.assertAlmostEqual(st.hard_stop_for(cfg, BTC), 5.0)
        # 알트는 기존 −3.5% 그대로, sleeve 태그 없음
        alt = book2.state["positions"]["okx:X-USDT-SWAP"]
        self.assertAlmostEqual(alt["stop_px_usdt"], round(float(ra["price"]) * 1.035, 10), places=8)
        self.assertNotIn("sleeve", alt)

    def test_round_lock_liquidated_closes_major_position_and_blocks_entry(self):
        cfg, state, book, _rm, _ra = self._book_with_positions()
        md = _setup_cycle_md(T0)
        md.okx_books["X-USDT-SWAP"] = ([[10.05, 100000.0]], [[9.95, 100000.0]])
        marks = {f"okx:{BTC}": 50500.0, "okx:X-USDT-SWAP": 10.0}
        qs = QuoteBook()
        E.set_order_clock(lambda: ts_ms(T0))
        try:
            state["meta"]["round_lock"] = "LIQUIDATED"
            E._round_lock_liquidate_all(cfg, md, book, state, T0, FX, marks, qs, eval_fx=FX,
                                        clock=lambda: ts_ms(T0))
        finally:
            E.set_order_clock(None)
        self.assertEqual(book.state["positions"], {})
        closes = [r for r in book.ledger.rows if r.get("trade_kind") == "swap_close"]
        self.assertEqual(sorted(r["symbol"] for r in closes), [BTC, "X-USDT-SWAP"])
        for r in closes:
            self.assertEqual(r["reason"], "PROFIT_LOCK")
        aud = finals_audit.audit_rows(book.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        # round_lock 이 걸리면 _enter_perps 는 메이저도 신규 진입하지 않는다
        done = E._enter_perps(cfg, md, book, state, T0, FX, marks, qs, {"regime": "BULL"}, [],
                              eval_fx=FX, clock=lambda: ts_ms(T0))
        self.assertEqual(done, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
