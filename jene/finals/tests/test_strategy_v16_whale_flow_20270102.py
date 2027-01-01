#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
전략 v1.6 (2027-01-01) 시험 — whale_flow 분배 차단 + okx_crowding 롱 과열 가드 (매집 보너스는 shadow).

1) config: signal.whale_flow · signal.okx_crowding 사양 그대로 + 기존 키·안전장치 불변.
2) market: upbit_trades(/v1/trades/ticks?count=500, 실패 None) · okx_long_short_ratio(루비크 2종·60초 캐시·정규화·실패 None).
3) strategy.whale_flow: 창 선택(15분 → 60분 → 무판단), buy_share·고래 임계(5×median·5M KRW)·flow 수식·경계값(±0.35),
   BID=매수/ASK=매도 매핑, 창 밖 체결 무시, 잘못된 입력 무예외.
4) strategy.whale_flow_reject / okx_crowding(펀딩 8h 환산 2h/4h/8h · all_acct ≥ 2.0 · top_pos shadow z·Δ30m):
   WHALE_DISTRIBUTION veto · LONG_CROWDED veto · bonus_enabled=false 면 가산 없음(shadow) · API/표본 부족 무판단.
5) strategy.apply_whale_flow_layer: 상위 top_n(12) + 보유 전부(기록·경고만, 거절 안 함) · SCORE_LOW 후보 포함 ·
   API 예외/None 무판단 · 보너스 활성 시 score += bonus_pts · state.signal_state.whale_flow 기록.
6) engine.run_cycle 통합: 분배 후보 진입 차단(원장 매수 0 · last_scan rejects) · 매집 shadow 는 점수 불변·매수 진행 ·
   체결 extra(whale_flow·okx_crowding·score_pre_flow) 기록 · 보유 종목 분배 경고는 매도 없음 · 브리핑 수급 한 줄 ·
   upbit_trades 메서드 없는 기존 CycleFakeMD 100% 호환 · audit.audit_rows ok:true.
"""
from __future__ import annotations

import copy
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

import audit as finals_audit  # noqa: E402
import engine as E  # noqa: E402
import market as M  # noqa: E402
import strategy as st  # noqa: E402
from core import Ledger, to_kst, ts_ms, iso_kst  # noqa: E402
from test_fx_5min_eval import CycleFakeMD  # noqa: E402

KST = timezone(timedelta(hours=9))
T0 = to_kst("2027-01-01T21:10:00+09:00")     # 1R 진행 중 · 워밍업 해제(21:00) 뒤
FX = {"fx_krw": 1347.0, "source": "test"}


# --------------------------------------------------------------------------
# 공용 도우미 — 업비트 체결 목록 만들기
# --------------------------------------------------------------------------
def _tr(ts_ms_: int, px: float, vol: float, ab: str) -> dict:
    return {"timestamp": int(ts_ms_), "trade_price": float(px), "trade_volume": float(vol), "ask_bid": ab}


def _flow_trades(now_ms: int, n: int = 200, n_bid: int = 30, value: float = 1_000_000.0,
                 px: float = 100.0, span_s: float = 400.0, whales=(), end_ago_s: float = 1.0) -> list[dict]:
    """now_ms 직전 span_s 초 구간에 n건 균등 배치(value = px × vol) + 추가 고래 체결(ab, value).

    기본 value=1M < whale_min_krw(5M) → whale 없음(whale_net_share=0), flow = 0.5*(2*buy_share−1).
    """
    vol = value / px
    start = now_ms - int((span_s + end_ago_s) * 1000)
    end = now_ms - int(end_ago_s * 1000)
    out = []
    for i in range(n):
        ts = start + int((end - start) * i / max(1, n - 1)) if n > 1 else end
        out.append(_tr(ts, px, vol, "BID" if i < n_bid else "ASK"))
    for j, (ab, wval) in enumerate(whales):
        out.append(_tr(end - j * 1000, px, wval / px, ab))
    return out


def _cand(coin: str, score: float = 70.0, rejects=None, passed=None, **kw) -> dict:
    rj = list(rejects or [])
    r = {"market": f"KRW-{coin}", "coin": coin, "score": float(score), "rejects": rj,
         "passed": (len(rj) == 0) if passed is None else passed,
         "chg24": 5.0, "wpi5": 20.0, "vwpi5": 10.0, "vol_ratio": 2.0, "rs_pct": 5.0, "vpd": 50.0,
         "val24_krw": 5e9, "completed_days": 15}
    r.update(kw)
    return r


# --------------------------------------------------------------------------
# 0. config — v1.6 블록 사양 그대로 + 기존 키·안전장치 불변
# --------------------------------------------------------------------------
class V16ConfigTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()

    def test_config_whale_flow_and_okx_crowding_exact(self):
        sig = self.cfg["signal"]
        wf = sig["whale_flow"]
        self.assertTrue(wf["enabled"])
        self.assertEqual(wf["version"], "v1.6")
        self.assertEqual(wf["window_tiers_s"], [900, 3600])
        self.assertEqual(wf["min_prints"], 100)
        self.assertEqual(wf["min_span_s"], 300)
        self.assertAlmostEqual(wf["whale_median_mult"], 5.0)
        self.assertEqual(wf["whale_min_krw"], 5000000)
        self.assertAlmostEqual(wf["veto_threshold"], -0.35)
        self.assertTrue(wf["veto_enabled"])
        self.assertEqual(wf["reject_code"], "WHALE_DISTRIBUTION")
        self.assertAlmostEqual(wf["bonus_threshold"], 0.35)
        self.assertFalse(wf["bonus_enabled"])
        self.assertAlmostEqual(wf["bonus_pts"], 0.0)
        self.assertEqual(wf["top_n"], 12)
        self.assertTrue(wf["held_always"])
        self.assertIn("v1.6", wf["note"])
        oc = sig["okx_crowding"]
        self.assertTrue(oc["enabled"])
        self.assertEqual(oc["version"], "v1.6")
        self.assertEqual(oc["period"], "5m")
        self.assertEqual(oc["limit"], 13)
        self.assertAlmostEqual(oc["funding_overheat_8h_pct"], 0.05)
        self.assertAlmostEqual(oc["retail_long_ratio_min"], 2.0)
        self.assertEqual(oc["reject_code"], "LONG_CROWDED")
        self.assertIn("shadow", oc["note"])

    def test_existing_signal_keys_and_safety_guards_unchanged(self):
        cfg = self.cfg
        sig = cfg["signal"]
        self.assertEqual(sig["min_entry_score"], 58)
        self.assertEqual(sig["min_wpi5"], 5)
        self.assertEqual(sig["weights"], {"vpd": 0.0, "wick": 0.293, "volume": 0.227, "momentum": 0.147,
                                          "liquidity": 0.133, "rs": 0.200})
        self.assertAlmostEqual(sig["max_chg24_pct"], 30.0)
        self.assertAlmostEqual(sig["min_chg24_pct"], -10.0)
        self.assertAlmostEqual(sig["max_chg3_pct"], 60.0)
        self.assertAlmostEqual(sig["max_pre5m_chg_pct"], 3.0)
        self.assertEqual(sig["reentry_cooldown_hours"], 24)
        self.assertNotIn("v1.6", sig["note"])          # 기존 note 문자열 불변
        dc = cfg["universe"]["depth_check"]
        self.assertTrue(dc["enabled"])
        self.assertAlmostEqual(dc["min_fill_ratio"], 0.99)
        self.assertAlmostEqual(dc["max_impact_pct"], 0.35)
        self.assertEqual(dc["max_age_ms"], 5000)
        self.assertAlmostEqual(cfg["universe"]["max_spread_pct"], 0.50)
        self.assertAlmostEqual(cfg["risk"]["hard_stop_pct"], 5.0)
        self.assertEqual(cfg["quote_rules"]["level_use_fraction"], 0.10)
        self.assertEqual(cfg["quote_rules"]["max_entry_age_ms"], 5000)
        self.assertEqual(cfg["fees"]["upbit_krw_taker_pct"], 0.05)
        self.assertEqual(cfg["fees"]["bithumb_krw_taker_pct"], 0.04)
        self.assertEqual(cfg["fees"]["okx_usdt_swap_taker_pct"], 0.05)
        self.assertEqual(cfg["fees"]["extra_cost_pct_per_side"], 0.05)
        self.assertEqual(cfg["fees"]["coinone_krw_taker_pct"], 0.0)
        self.assertTrue(cfg["spot_routing"]["enabled"])
        g = cfg["entry_guards"]
        self.assertTrue(g["quote_5s_order_time_verified"])
        self.assertTrue(g["perp_ctval_unit_verified"])
        self.assertTrue(cfg["perp"]["overheat_short"]["enabled"])
        self.assertEqual(cfg["risk"]["cooldowns"],
                         {"after_stop_hours": 24.0, "after_rotation_hours": 12.0, "after_time_stop_hours": 12.0})


# --------------------------------------------------------------------------
# 1. market — upbit_trades · okx_long_short_ratio (네트워크 없이 어댑터만)
# --------------------------------------------------------------------------
class V16MarketAdapterTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()

    def test_upbit_trades_endpoint_list_validation_and_failure_none(self):
        md = M.FinalsMarket(self.cfg)
        seen = {}

        def fake_get(url, params=None, timeout=15, retries=4):
            seen.update({"url": url, "params": dict(params or {})})
            return [{"timestamp": 1798809000000, "trade_price": 3.82, "trade_volume": 10.0, "ask_bid": "BID"}]

        md._get = fake_get
        rows = md.upbit_trades("KRW-ATH", 500)
        self.assertEqual(len(rows), 1)
        self.assertTrue(seen["url"].endswith("/v1/trades/ticks"))
        self.assertEqual(seen["params"], {"market": "KRW-ATH", "count": 500})

        # list 가 아니면 None / 예외는 삼키고 None(무판단)
        md._get = lambda *a, **k: {"error": "bad"}
        self.assertIsNone(md.upbit_trades("KRW-ATH"))

        def boom(*a, **k):
            raise RuntimeError("network down")
        md._get = boom
        self.assertIsNone(md.upbit_trades("KRW-ATH"))

    def test_okx_long_short_ratio_endpoints_normalize_cache_and_failure_none(self):
        md = M.FinalsMarket(self.cfg)
        calls = []
        raw = [["1798809000000", "2.5"], ["1798808700000", "2.4"], ["bad", "x"]]

        def fake_okx(path, params=None, timeout=15, retries=2):
            calls.append((path, dict(params or {})))
            return raw

        md._okx = fake_okx
        a = md.okx_long_short_ratio("ATH-USDT-SWAP", "all_acct")
        self.assertEqual(a, [[1798809000000, 2.5], [1798808700000, 2.4]])
        self.assertEqual(calls[-1][0], "/api/v5/rubik/stat/contracts/long-short-account-ratio-contract")
        self.assertEqual(calls[-1][1], {"instId": "ATH-USDT-SWAP", "period": "5m", "limit": "13"})
        # 60초 캐시 — 같은 키 재호출은 API 를 다시 부르지 않는다
        md.okx_long_short_ratio("ATH-USDT-SWAP", "all_acct")
        self.assertEqual(len(calls), 1)
        # 캐시 만료(>60초)면 다시 호출
        key = "okx_lsr:all_acct:ATH-USDT-SWAP:5m:13"
        md._cache[key] = (time.time() - 61.0, a)
        md.okx_long_short_ratio("ATH-USDT-SWAP", "all_acct")
        self.assertEqual(len(calls), 2)

        t = md.okx_long_short_ratio("ATH-USDT-SWAP", "top_pos")
        self.assertEqual(calls[-1][0], "/api/v5/rubik/stat/contracts/long-short-position-ratio-contract-top-trader")
        self.assertEqual(t, [[1798809000000, 2.5], [1798808700000, 2.4]])

        # 알 수 없는 kind → 호출 없음 · None
        n0 = len(calls)
        self.assertIsNone(md.okx_long_short_ratio("ATH-USDT-SWAP", "nope"))
        self.assertEqual(len(calls), n0)
        # API 예외 → None
        def boom(*a, **k):
            raise RuntimeError("okx down")
        md._okx = boom
        self.assertIsNone(md.okx_long_short_ratio("ETH-USDT-SWAP", "all_acct"))


# --------------------------------------------------------------------------
# 2. whale_flow 순수 함수 — 창 선택 · 수식 · 경계값 · 매핑
# --------------------------------------------------------------------------
class V16WhaleFlowFunctionTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.wcfg = self.cfg["signal"]["whale_flow"]
        self.now = 1_798_809_000_000

    def test_window_15m_selected_when_dense(self):
        tr = _flow_trades(self.now, n=150, n_bid=75, span_s=600)
        wf = st.whale_flow(tr, self.now, self.cfg)
        self.assertTrue(wf["valid"])
        self.assertEqual(wf["window_s"], 900)
        self.assertEqual(wf["n"], 150)
        self.assertAlmostEqual(wf["span_s"], 600.0, delta=2.0)
        self.assertAlmostEqual(wf["flow"], 0.0, places=6)       # 75:75 → buy_share 0.5

    def test_window_60m_fallback_when_15m_sparse(self):
        # 15분 안 60건(<100) + 900~3400초 전 60건 → 60분 창 120건
        recent = _flow_trades(self.now, n=60, n_bid=30, span_s=600)
        old = [_tr(self.now - 1_200_000 - i * 30_000, 100.0, 10_000.0, "BID" if i % 2 else "ASK") for i in range(60)]
        wf = st.whale_flow(recent + old, self.now, self.cfg)
        self.assertTrue(wf["valid"])
        self.assertEqual(wf["window_s"], 3600)
        self.assertEqual(wf["n"], 120)
        self.assertGreater(wf["span_s"], 2500.0)

    def test_invalid_when_count_below_min_prints(self):
        tr = _flow_trades(self.now, n=60, n_bid=30, span_s=3000)
        wf = st.whale_flow(tr, self.now, self.cfg)
        self.assertFalse(wf["valid"])
        self.assertEqual(wf["reason"], "N_LOW")
        self.assertIsNone(wf["flow"])

    def test_15m_span_short_falls_to_60m_tier(self):
        # 15분 창 안 100건이지만 span 이 100초(<300) → 15분 창 탈락, 60분 창(건수 100)으로 선택
        tr = _flow_trades(self.now, n=100, n_bid=100, span_s=100)
        wf = st.whale_flow(tr, self.now, self.cfg)
        self.assertTrue(wf["valid"])
        self.assertEqual(wf["window_s"], 3600)
        self.assertEqual(wf["n"], 100)
        self.assertAlmostEqual(wf["span_s"], 100.0, delta=2.0)

    def test_flow_formula_buy_share_and_whale_net_share(self):
        # 기본 120건(70 BID·50 ASK, 각 1M) + 고래 3건(10M: BID 2·ASK 1)
        # median 1M → thr max(5×1M, 5M)=5M → 고래 3건. buy=90M sell=60M buy_share=0.6,
        # whale_krw=30M whale_net=+10M net_share=1/3 → flow=0.5*0.2+0.5/3=0.266667
        tr = _flow_trades(self.now, n=120, n_bid=70, span_s=500,
                          whales=[("BID", 10_000_000.0), ("BID", 10_000_000.0), ("ASK", 10_000_000.0)])
        wf = st.whale_flow(tr, self.now, self.cfg)
        self.assertTrue(wf["valid"])
        self.assertEqual(wf["n"], 123)
        self.assertAlmostEqual(wf["buy_share"], 0.6, places=6)
        self.assertEqual(wf["whale_n"], 3)
        self.assertAlmostEqual(wf["whale_krw"], 30_000_000.0, places=2)
        self.assertAlmostEqual(wf["whale_net_krw"], 10_000_000.0, places=2)
        self.assertAlmostEqual(wf["whale_thr_krw"], 5_000_000.0, places=2)
        self.assertAlmostEqual(wf["flow"], 0.1 + (1.0 / 6.0), places=6)
        self.assertEqual(wf["last_px"], 100.0)
        self.assertEqual(wf["oldest_px"], 100.0)
        self.assertEqual(wf["last_trade_ms"], max(t["timestamp"] for t in tr))

    def test_whale_threshold_is_max_of_median_mult_and_floor(self):
        # 기본 100건 각 2M → median 2M → 5×median=10M > 5M → 임계 10M.
        # 9M 체결은 고래 아님, 12M 체결만 고래.
        tr = _flow_trades(self.now, n=100, n_bid=50, value=2_000_000.0, span_s=400,
                          whales=[("BID", 9_000_000.0), ("ASK", 12_000_000.0)])
        wf = st.whale_flow(tr, self.now, self.cfg)
        self.assertTrue(wf["valid"])
        self.assertAlmostEqual(wf["whale_thr_krw"], 10_000_000.0, places=2)
        self.assertEqual(wf["whale_n"], 1)
        self.assertAlmostEqual(wf["whale_krw"], 12_000_000.0, places=2)
        self.assertAlmostEqual(wf["whale_net_krw"], -12_000_000.0, places=2)

    def test_ask_bid_mapping_bid_buy_ask_sell_extremes(self):
        # 전부 BID + BID 고래 → buy_share 1, whale_net_share +1 → flow +1
        tr = _flow_trades(self.now, n=120, n_bid=120, span_s=400, whales=[("BID", 10_000_000.0)])
        wf = st.whale_flow(tr, self.now, self.cfg)
        self.assertTrue(wf["valid"])
        self.assertAlmostEqual(wf["buy_share"], 1.0, places=6)
        self.assertAlmostEqual(wf["flow"], 1.0, places=6)
        # 전부 ASK + ASK 고래 → home −1
        tr = _flow_trades(self.now, n=120, n_bid=0, span_s=400, whales=[("ASK", 10_000_000.0)])
        wf = st.whale_flow(tr, self.now, self.cfg)
        self.assertAlmostEqual(wf["buy_share"], 0.0, places=6)
        self.assertAlmostEqual(wf["flow"], -1.0, places=6)

    def test_flow_boundaries_minus_035_and_plus_035(self):
        # 고래 없이 value=1M → flow = buy_share − 0.5. buy_share 0.15 → flow −0.35 정확히 경계
        now = self.now
        wf_neg = st.whale_flow(_flow_trades(now, n=200, n_bid=30, span_s=400), now, self.cfg)
        self.assertAlmostEqual(wf_neg["flow"], -0.35, places=6)
        d = st.whale_flow_reject({}, wf_neg, self.cfg)
        self.assertTrue(d["veto_signal"]); self.assertFalse(d["bonus_signal"])
        self.assertEqual(d["action"], "VETO")
        self.assertEqual(d["reject_code"], "WHALE_DISTRIBUTION")
        # 조금만 위(−0.34) → 통과
        wf_up = st.whale_flow(_flow_trades(now, n=200, n_bid=32, span_s=400), now, self.cfg)
        self.assertAlmostEqual(wf_up["flow"], -0.34, places=6)
        self.assertEqual(st.whale_flow_reject({}, wf_up, self.cfg)["action"], "NONE")
        # 조금 더 아래(−0.36) → 차단
        wf_dn = st.whale_flow(_flow_trades(now, n=200, n_bid=28, span_s=400), now, self.cfg)
        self.assertAlmostEqual(wf_dn["flow"], -0.36, places=6)
        self.assertEqual(st.whale_flow_reject({}, wf_dn, self.cfg)["action"], "VETO")
        # +0.35 경계: 기본(bonus_enabled=false) → shadow 만, 점수 변화 없음
        wf_pos = st.whale_flow(_flow_trades(now, n=200, n_bid=170, span_s=400), now, self.cfg)
        self.assertAlmostEqual(wf_pos["flow"], 0.35, places=6)
        d2 = st.whale_flow_reject({}, wf_pos, self.cfg)
        self.assertTrue(d2["bonus_signal"]); self.assertFalse(d2["veto_signal"])
        self.assertEqual(d2["action"], "SHADOW_BONUS")
        self.assertEqual(d2["bonus_pts"], 0.0)
        # +0.34 → 신호 아님
        wf_p2 = st.whale_flow(_flow_trades(now, n=200, n_bid=168, span_s=400), now, self.cfg)
        self.assertAlmostEqual(wf_p2["flow"], 0.34, places=6)
        self.assertEqual(st.whale_flow_reject({}, wf_p2, self.cfg)["action"], "NONE")

    def test_bonus_enabled_true_adds_bonus_points(self):
        now = self.now
        wf_pos = st.whale_flow(_flow_trades(now, n=200, n_bid=170, span_s=400), now, self.cfg)
        cfg2 = copy.deepcopy(self.cfg)
        cfg2["signal"]["whale_flow"]["bonus_enabled"] = True
        cfg2["signal"]["whale_flow"]["bonus_pts"] = 3.0
        d = st.whale_flow_reject({}, wf_pos, cfg2)
        self.assertEqual(d["action"], "BONUS")
        self.assertAlmostEqual(d["bonus_pts"], 3.0)

    def test_veto_disabled_and_enabled_false(self):
        now = self.now
        wf_neg = st.whale_flow(_flow_trades(now, n=200, n_bid=30, span_s=400), now, self.cfg)
        cfg2 = copy.deepcopy(self.cfg)
        cfg2["signal"]["whale_flow"]["veto_enabled"] = False
        d = st.whale_flow_reject({}, wf_neg, cfg2)
        self.assertEqual(d["action"], "NONE")
        self.assertTrue(d["veto_signal"])
        cfg3 = copy.deepcopy(self.cfg)
        cfg3["signal"]["whale_flow"]["enabled"] = False
        d3 = st.whale_flow_reject({}, wf_neg, cfg3)
        self.assertEqual(d3["action"], "NONE")
        self.assertEqual(d3["reason"], "DISABLED")

    def test_trades_outside_window_ignored_and_invalid_inputs_no_exception(self):
        now = self.now
        base = _flow_trades(now, n=150, n_bid=150, span_s=400)                 # flow +0.5
        huge_old = [_tr(now - 4_000_000 - i * 1000, 100.0, 1e6, "ASK") for i in range(200)]
        a = st.whale_flow(base, now, self.cfg)
        b = st.whale_flow(base + huge_old, now, self.cfg)
        self.assertEqual(a["flow"], b["flow"])
        self.assertEqual(a["n"], b["n"])
        # 잘못된 입력 — 예외 없이 valid=false
        for bad in (None, [], [{}], [{"timestamp": "x", "trade_price": 1, "trade_volume": 1, "ask_bid": "BID"}],
                    [{"timestamp": now, "trade_price": -1, "trade_volume": 1, "ask_bid": "BID"}],
                    [{"timestamp": now, "trade_price": 1, "trade_volume": 1, "ask_bid": "OTHER"}], "junk"):
            wf = st.whale_flow(bad, now, self.cfg)
            self.assertFalse(wf["valid"])
            self.assertIsNone(wf["flow"])
            self.assertEqual(st.whale_flow_reject({}, wf, self.cfg)["action"], "NONE")


# --------------------------------------------------------------------------
# 3. okx_crowding 순수 함수 — 펀딩 8h 환산 · 롱 쏠림 · shadow 통계 · 무판단
# --------------------------------------------------------------------------
def _series(vals, newest_ts=1_798_809_000_000, step_ms=300_000):
    return [[newest_ts - i * step_ms, v] for i, v in enumerate(vals)]


class V16OkxCrowdingTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.ocfg = self.cfg["signal"]["okx_crowding"]

    def test_funding_8h_conversion_and_long_crowded_veto(self):
        # 4h 간격 0.03%/4h → 8h 0.06% ≥ 0.05 · all_acct 2.5 ≥ 2.0 → VETO
        oc = st.okx_crowding({"funding_rate_pct": 0.03, "interval_h": 4.0},
                             _series([2.5, 2.4]), _series([0.82, 0.82]), self.cfg)
        self.assertTrue(oc["valid"])
        self.assertAlmostEqual(oc["funding_8h_pct"], 0.06, places=6)
        self.assertAlmostEqual(oc["interval_h"], 4.0)
        self.assertAlmostEqual(oc["all_acct"], 2.5)
        self.assertTrue(oc["overheated"]); self.assertTrue(oc["crowded"])
        self.assertEqual(oc["action"], "VETO")
        self.assertEqual(oc["reject_code"], "LONG_CROWDED")

    def test_funding_8h_boundary_exact_2h_interval_and_ratio_boundary(self):
        # 2h 간격 0.0125%/2h → ×4 = 0.05 정확히 경계 · all_acct 2.0 정확히 경계 → VETO
        oc = st.okx_crowding({"funding_rate_pct": 0.0125, "interval_h": 2.0},
                             _series([2.0, 1.9]), _series([0.7]), self.cfg)
        self.assertAlmostEqual(oc["funding_8h_pct"], 0.05, places=6)
        self.assertTrue(oc["overheated"]); self.assertTrue(oc["crowded"])
        self.assertEqual(oc["action"], "VETO")
        # all_acct 1.99 → 차단 아님
        oc2 = st.okx_crowding({"funding_rate_pct": 0.0125, "interval_h": 2.0},
                              _series([1.99, 1.9]), _series([0.7]), self.cfg)
        self.assertTrue(oc2["overheated"]); self.assertFalse(oc2["crowded"])
        self.assertEqual(oc2["action"], "NONE")
        # 펀딩 0.049%/8h → 차단 아님
        oc3 = st.okx_crowding({"funding_rate_pct": 0.049, "interval_h": 8.0},
                              _series([3.0, 2.9]), _series([0.7]), self.cfg)
        self.assertFalse(oc3["overheated"]); self.assertTrue(oc3["crowded"])
        self.assertEqual(oc3["action"], "NONE")
        # 이미 8h 환산된 값도 받는다
        oc4 = st.okx_crowding({"funding_8h_pct": 0.07}, _series([2.1]), _series([0.7]), self.cfg)
        self.assertEqual(oc4["action"], "VETO")
        # 간격 없으면 기본 8h 로 본다
        oc5 = st.okx_crowding({"funding_rate_pct": 0.05}, _series([2.1]), _series([0.7]), self.cfg)
        self.assertAlmostEqual(oc5["funding_8h_pct"], 0.05, places=6)
        self.assertEqual(oc5["action"], "VETO")

    def test_top_pos_is_shadow_only_with_z_and_delta_30m(self):
        tp = [0.90, 0.84, 0.83, 0.82, 0.81, 0.80, 0.78, 0.77, 0.76, 0.75, 0.74, 0.73, 0.72]
        # 최신순 정렬 보장용으로 뒤집어 넣어도 최신값(ts 최대) 사용
        oc = st.okx_crowding({"funding_rate_pct": 0.01, "interval_h": 8.0},
                             _series([1.2, 1.3]), list(reversed(_series(tp))), self.cfg)
        self.assertTrue(oc["valid"])
        n = len(tp)
        mean = sum(tp) / n
        sd = (sum((v - mean) ** 2 for v in tp) / n) ** 0.5
        self.assertAlmostEqual(oc["top_pos"], 0.90, places=6)
        self.assertAlmostEqual(oc["top_pos_z"], (0.90 - mean) / sd, places=4)
        self.assertAlmostEqual(oc["top_pos_delta_30m"], 0.90 - 0.78, places=6)   # 5m 6봉 = 30분
        self.assertEqual(oc["action"], "NONE")     # top_pos 는 판단에 쓰지 않는다

    def test_missing_inputs_and_disabled_no_judgment(self):
        oc = st.okx_crowding(None, _series([3.0]), _series([0.9]), self.cfg)
        self.assertFalse(oc["valid"]); self.assertEqual(oc["reason"], "NO_FUNDING")
        self.assertEqual(oc["action"], "NONE")
        oc2 = st.okx_crowding({"funding_rate_pct": 0.1, "interval_h": 8.0}, None, _series([0.9]), self.cfg)
        self.assertFalse(oc2["valid"]); self.assertEqual(oc2["reason"], "NO_ALL_ACCT")
        self.assertEqual(oc2["action"], "NONE")
        self.assertEqual(oc2["top_pos"], 0.9)       # shadow 는 기록
        oc3 = st.okx_crowding({"funding_rate_pct": 0.1, "interval_h": 8.0}, [], [], self.cfg)
        self.assertFalse(oc3["valid"]); self.assertEqual(oc3["action"], "NONE")
        cfg2 = copy.deepcopy(self.cfg)
        cfg2["signal"]["okx_crowding"]["enabled"] = False
        oc4 = st.okx_crowding({"funding_rate_pct": 0.2, "interval_h": 8.0},
                              _series([3.0]), _series([0.9]), cfg2)
        self.assertEqual(oc4["action"], "NONE"); self.assertEqual(oc4["reason"], "DISABLED")
        # 깨진 시계열도 예외 없이 무판단
        oc5 = st.okx_crowding({"funding_rate_pct": 0.1, "interval_h": 8.0},
                              [["x", "y"], None, 3], [{"bad": 1}], self.cfg)
        self.assertFalse(oc5["valid"]); self.assertEqual(oc5["action"], "NONE")


# --------------------------------------------------------------------------
# 4. apply_whale_flow_layer — 가짜 MD 로 레이어 단위 시험
# --------------------------------------------------------------------------
class LayerFakeMD:
    def __init__(self, trades=None, swaps=None, funding=None, all_acct=None, top_pos=None,
                 funding_hist=None, raise_markets=(), none_markets=()):
        self.trades = trades or {}
        self.swaps = swaps or {}
        self.funding = funding or {}
        self.all_acct = all_acct or {}
        self.top_pos = top_pos or {}
        self.funding_hist = funding_hist or {}
        self.raise_markets = set(raise_markets)
        self.none_markets = set(none_markets)
        self.calls = []

    def upbit_trades(self, market, count=500):
        self.calls.append(("upbit_trades", market, count))
        if market in self.raise_markets:
            raise RuntimeError("upbit trades boom")
        if market in self.none_markets:
            return None
        return self.trades.get(market)

    def okx_swaps(self):
        return self.swaps

    def okx_funding_rate(self, inst_id):
        self.calls.append(("okx_funding_rate", inst_id))
        return self.funding.get(inst_id)

    def okx_long_short_ratio(self, inst_id, kind, period="5m", limit=13):
        self.calls.append(("okx_long_short_ratio", inst_id, kind))
        if kind == "all_acct":
            return self.all_acct.get(inst_id)
        return self.top_pos.get(inst_id)

    def okx_funding_history(self, inst_id, limit=100):
        self.calls.append(("okx_funding_history", inst_id, limit))
        return self.funding_hist.get(inst_id)


class V16ApplyLayerTest(unittest.TestCase):
    def setUp(self):
        self.cfg = E.load_config()
        self.now = 1_798_809_000_000

    def test_top_n12_plus_held_veto_shadow_and_state_record(self):
        rows = [_cand("ATH", 90.0), _cand("ETH", 89.0)]
        # 중립 후보 12개(점수 88..77) → 상위 12 = ATH·ETH + 중립 10개(88..79), 78·77 두 개는 제외
        neutrals = [f"N{i:02d}" for i in range(12)]
        for i, c in enumerate(neutrals):
            rows.append(_cand(c, 88.0 - i))
        trades = {"KRW-ATH": _flow_trades(self.now, n=200, n_bid=0, span_s=400),    # flow −0.5 → VETO
                  "KRW-ETH": _flow_trades(self.now, n=200, n_bid=200, span_s=400),  # flow +0.5 → shadow
                  "KRW-WLD": _flow_trades(self.now, n=200, n_bid=0, span_s=400)}    # 보유 → 경고만
        for c in neutrals:
            trades[f"KRW-{c}"] = _flow_trades(self.now, n=200, n_bid=100, span_s=400)
        md = LayerFakeMD(trades=trades)
        state = {"signal_state": {}}
        summary = st.apply_whale_flow_layer(rows, md, self.cfg, self.now, state, {"KRW-WLD"})

        coin_markets = [c[1] for c in md.calls if c[0] == "upbit_trades"]
        self.assertEqual(len(coin_markets), 13)                    # 후보 12 + 보유 1
        self.assertIn("KRW-WLD", coin_markets)
        self.assertNotIn("KRW-N10", coin_markets)                  # 78점(13위) 제외
        self.assertNotIn("KRW-N11", coin_markets)                  # 77점(14위) 제외
        self.assertTrue(all(c[2] == 500 for c in md.calls if c[0] == "upbit_trades"))
        # ATH 분배 차단
        ath = next(r for r in rows if r["coin"] == "ATH")
        self.assertFalse(ath["passed"])
        self.assertEqual(ath["rejects"], ["WHALE_DISTRIBUTION"])
        self.assertEqual(ath["whale_flow_action"], "VETO")
        self.assertAlmostEqual(ath["whale_flow"]["flow"], -0.5, places=6)
        self.assertEqual(ath["score"], 90.0)
        # ETH 매집 — bonus_enabled=false 라 shadow 기록만(점수 불변)
        eth = next(r for r in rows if r["coin"] == "ETH")
        self.assertTrue(eth["passed"])
        self.assertEqual(eth["rejects"], [])
        self.assertEqual(eth["score"], 89.0)
        self.assertEqual(eth["score_pre_flow"], 89.0)
        self.assertEqual(eth["whale_flow_action"], "SHADOW_BONUS")
        self.assertNotIn("whale_flow_bonus_pts", eth)
        # 보유 WLD — 행이 없어도 기록, 거절 없음
        self.assertEqual(summary["vetoed"], ["ATH"])
        self.assertEqual(summary["bonus_signals"], ["ETH"])
        self.assertEqual(summary["bonus_applied"], [])
        self.assertEqual(summary["held"], ["WLD"])
        self.assertEqual(summary["candidates"][:2], ["ATH", "ETH"])
        rec = summary["coins"]["WLD"]
        self.assertEqual(rec["role"], "held")
        self.assertTrue(rec["veto_signal"]); self.assertTrue(rec["distribution_warning"])
        self.assertEqual(rec["action"], "HELD_WARNING")
        self.assertEqual(state["signal_state"]["whale_flow"], summary)
        self.assertEqual(summary["ts_kst"], iso_kst(datetime.fromtimestamp(self.now / 1000.0, KST)))
        self.assertEqual(summary["n_coins"], 13)
        self.assertEqual(summary["errors"], [])

    def test_score_low_rows_included_and_bonus_enabled_adds_points(self):
        rows = [_cand("ETH", 58.0, rejects=["SCORE_LOW"]), _cand("ATH", 59.0, rejects=["SCORE_LOW"])]
        trades = {"KRW-ETH": _flow_trades(self.now, n=200, n_bid=200, span_s=400),
                  "KRW-ATH": _flow_trades(self.now, n=200, n_bid=0, span_s=400)}
        md = LayerFakeMD(trades=trades)
        cfg2 = copy.deepcopy(self.cfg)
        cfg2["signal"]["whale_flow"]["bonus_enabled"] = True
        cfg2["signal"]["whale_flow"]["bonus_pts"] = 3.0
        state = {"signal_state": {}}
        summary = st.apply_whale_flow_layer(rows, md, cfg2, self.now, state, set())
        eth = next(r for r in rows if r["coin"] == "ETH")
        ath = next(r for r in rows if r["coin"] == "ATH")
        self.assertEqual(eth["score"], 61.0)                       # 58 + 3.0
        self.assertEqual(eth["score_pre_flow"], 58.0)
        self.assertEqual(eth["whale_flow_action"], "BONUS")
        self.assertEqual(eth["rejects"], ["SCORE_LOW"])            # 점수만 가산 — 기존 거절 사유 유지
        self.assertFalse(eth["passed"])
        self.assertEqual(summary["bonus_applied"], ["ETH"])
        self.assertEqual(ath["rejects"], ["SCORE_LOW", "WHALE_DISTRIBUTION"])
        self.assertEqual(summary["vetoed"], ["ATH"])

    def test_held_coin_in_top_n_is_not_vetoed(self):
        rows = [_cand("WLD", 90.0)]
        trades = {"KRW-WLD": _flow_trades(self.now, n=200, n_bid=0, span_s=400)}
        md = LayerFakeMD(trades=trades)
        summary = st.apply_whale_flow_layer(rows, md, self.cfg, self.now, {}, {"KRW-WLD"})
        self.assertTrue(rows[0]["passed"])
        self.assertEqual(rows[0]["rejects"], [])
        self.assertEqual(rows[0]["whale_flow_action"], "HELD_WARNING")
        self.assertEqual(summary["vetoed"], [])
        rec = summary["coins"]["WLD"]
        self.assertEqual(rec["role"], "held")
        self.assertTrue(rec["distribution_warning"])
        self.assertEqual(summary["candidates"], ["WLD"])
        self.assertEqual(summary["held"], ["WLD"])

    def test_trades_api_failure_or_none_no_judgment(self):
        rows = [_cand("ATH", 90.0), _cand("ETH", 89.0), _cand("WLD", 88.0)]
        trades = {"KRW-WLD": _flow_trades(self.now, n=200, n_bid=200, span_s=400)}
        md = LayerFakeMD(trades=trades, raise_markets={"KRW-ATH"}, none_markets={"KRW-ETH"})
        state = {"signal_state": {}}
        summary = st.apply_whale_flow_layer(rows, md, self.cfg, self.now, state, set())
        ath, eth, wld = rows
        self.assertTrue(ath["passed"]); self.assertEqual(ath["rejects"], [])
        self.assertFalse(ath["whale_flow"]["valid"]); self.assertEqual(ath["whale_flow"]["reason"], "API_FAILED")
        self.assertTrue(eth["passed"]); self.assertFalse(eth["whale_flow"]["valid"])
        self.assertEqual(summary["vetoed"], [])
        self.assertEqual(summary["coins"]["WLD"]["action"], "SHADOW_BONUS")
        self.assertEqual(len(summary["errors"]), 1)
        self.assertIn("ATH", summary["errors"][0])
        # 예외 없이 rows 그대로, ETH 는 None 이라 오류 목록엔 안 쌓임(무판단 기록만)
        self.assertEqual(eth["whale_flow"]["reason"], "API_FAILED")

    def test_missing_upbit_trades_method_is_noop(self):
        rows = [_cand("ATH", 90.0)]
        class NoMethodMD:
            pass
        summary = st.apply_whale_flow_layer(rows, NoMethodMD(), self.cfg, self.now, {}, set())
        self.assertEqual(summary["note"], "NO_UPBIT_TRADES_METHOD")
        self.assertTrue(rows[0]["passed"])
        self.assertEqual(rows[0]["rejects"], [])
        self.assertNotIn("whale_flow", rows[0])

    def test_layer_disabled_skips_all_calls(self):
        rows = [_cand("ATH", 90.0)]
        md = LayerFakeMD(trades={"KRW-ATH": _flow_trades(self.now, n=200, n_bid=0, span_s=400)})
        cfg2 = copy.deepcopy(self.cfg)
        cfg2["signal"]["whale_flow"]["enabled"] = False
        state = {"signal_state": {}}
        summary = st.apply_whale_flow_layer(rows, md, cfg2, self.now, state, set())
        self.assertEqual(md.calls, [])
        self.assertEqual(summary["note"], "disabled")
        self.assertTrue(rows[0]["passed"])
        self.assertEqual(state["signal_state"]["whale_flow"]["note"], "disabled")

    def test_okx_crowding_veto_only_for_swap_candidates_and_interval_fallback(self):
        rows = [_cand("ATH", 90.0), _cand("RITUAL", 89.0), _cand("ETH", 88.0)]
        trades = {f"KRW-{c}": _flow_trades(self.now, n=200, n_bid=100, span_s=400) for c in ("ATH", "RITUAL", "ETH")}
        swaps = {"ATH": {"inst_id": "ATH-USDT-SWAP"}, "ETH": {"inst_id": "ETH-USDT-SWAP"}}
        funding = {
            # ATH: 응답의 fundingTime→nextFundingTime 간격 4h · 0.03%/4h → 8h 0.06% 과열
            "ATH-USDT-SWAP": {"funding_rate_pct": 0.03, "funding_time_ms": 1_000_000,
                              "next_funding_time_ms": 1_000_000 + 4 * 3_600_000},
            # ETH: 8h 0.01% — 쏠림은 커도 과열 아님 → 통과
            "ETH-USDT-SWAP": {"funding_rate_pct": 0.01, "funding_time_ms": 1_000_000,
                              "next_funding_time_ms": 1_000_000 + 8 * 3_600_000},
        }
        all_acct = {"ATH-USDT-SWAP": _series([2.5, 2.4]), "ETH-USDT-SWAP": _series([3.1, 3.0])}
        top_pos = {"ATH-USDT-SWAP": _series([0.90, 0.84, 0.83, 0.82, 0.81, 0.80, 0.78]),
                   "ETH-USDT-SWAP": _series([0.70, 0.71])}
        md = LayerFakeMD(trades=trades, swaps=swaps, funding=funding, all_acct=all_acct, top_pos=top_pos)
        state = {"signal_state": {}}
        summary = st.apply_whale_flow_layer(rows, md, self.cfg, self.now, state, set())
        ath, ritual, eth = rows
        self.assertFalse(ath["passed"])
        self.assertEqual(ath["rejects"], ["LONG_CROWDED"])
        self.assertEqual(ath["okx_crowding_action"], "VETO")
        oc = ath["okx_crowding"]
        self.assertAlmostEqual(oc["funding_8h_pct"], 0.06, places=6)
        self.assertAlmostEqual(oc["interval_h"], 4.0)
        self.assertAlmostEqual(oc["all_acct"], 2.5)
        self.assertAlmostEqual(oc["top_pos"], 0.90)
        self.assertIsNotNone(oc["top_pos_z"])
        self.assertAlmostEqual(oc["top_pos_delta_30m"], 0.90 - 0.78, places=6)
        self.assertTrue(ritual["passed"])
        self.assertIsNone(ritual.get("okx_crowding"))               # 스왑 없는 종목은 미호출·미기록
        self.assertFalse(any(c[1] == "RITUAL-USDT-SWAP" for c in md.calls))
        self.assertTrue(eth["passed"])
        self.assertEqual(eth["okx_crowding"]["action"], "NONE")
        self.assertTrue(eth["okx_crowding"]["crowded"]); self.assertFalse(eth["okx_crowding"]["overheated"])
        self.assertEqual(summary["okx_crowding_vetoed"], ["ATH"])

        # 간격을 응답에서 못 얻으면 funding-rate-history 최근 2건 간격(2h)으로 환산
        rows2 = [_cand("SOL", 80.0)]
        md2 = LayerFakeMD(trades={"KRW-SOL": trades["KRW-ETH"]},
                          swaps={"SOL": {"inst_id": "SOL-USDT-SWAP"}},
                          funding={"SOL-USDT-SWAP": {"funding_rate_pct": 0.0125, "funding_time_ms": 0,
                                                     "next_funding_time_ms": 0}},
                          all_acct={"SOL-USDT-SWAP": _series([2.0])},
                          top_pos={"SOL-USDT-SWAP": _series([0.6])},
                          funding_hist={"SOL-USDT-SWAP": [{"fundingTime": "1798800000000"},
                                                          {"fundingTime": "1798792800000"}]})   # 7200s = 2h
        st.apply_whale_flow_layer(rows2, md2, self.cfg, self.now, {}, set())
        self.assertEqual(rows2[0]["rejects"], ["LONG_CROWDED"])
        oc2 = rows2[0]["okx_crowding"]
        self.assertAlmostEqual(oc2["interval_h"], 2.0)
        self.assertAlmostEqual(oc2["funding_8h_pct"], 0.05, places=6)

    def test_okx_crowding_api_failure_no_judgment_and_whale_still_works(self):
        rows = [_cand("ATH", 90.0)]
        trades = {"KRW-ATH": _flow_trades(self.now, n=200, n_bid=0, span_s=400)}   # whale 분배는 정상
        class FailOkxMD(LayerFakeMD):
            def okx_swaps(self):
                return {"ATH": {"inst_id": "ATH-USDT-SWAP"}}
            def okx_funding_rate(self, inst_id):
                raise RuntimeError("funding down")
            def okx_long_short_ratio(self, inst_id, kind, period="5m", limit=13):
                raise RuntimeError("ratio down")
        md = FailOkxMD(trades=trades)
        summary = st.apply_whale_flow_layer(rows, md, self.cfg, self.now, {}, set())
        # OKX 실패는 무판단 — LONG_CROWDED 없음, whale 분배 차단은 그대로
        self.assertEqual(rows[0]["rejects"], ["WHALE_DISTRIBUTION"])
        self.assertEqual(rows[0]["okx_crowding"]["action"], "NONE")
        self.assertFalse(rows[0]["okx_crowding"]["valid"])
        self.assertEqual(summary["okx_crowding_vetoed"], [])
        self.assertGreaterEqual(len(summary["errors"]), 2)

    def test_okx_crowding_disabled_skips_okx_calls(self):
        rows = [_cand("ATH", 90.0)]
        md = LayerFakeMD(trades={"KRW-ATH": _flow_trades(self.now, n=200, n_bid=100, span_s=400)},
                         swaps={"ATH": {"inst_id": "ATH-USDT-SWAP"}})
        cfg2 = copy.deepcopy(self.cfg)
        cfg2["signal"]["okx_crowding"]["enabled"] = False
        st.apply_whale_flow_layer(rows, md, cfg2, self.now, {}, set())
        self.assertFalse(any(c[0].startswith("okx_") for c in md.calls))
        self.assertIsNone(rows[0].get("okx_crowding"))


# --------------------------------------------------------------------------
# 5. run_cycle 통합 — CycleFakeMD 확장(upbit_trades 추가) · audit ok
# --------------------------------------------------------------------------
def _fx_rows(t, px=1347.0):
    b = t.replace(second=0, microsecond=0) - timedelta(minutes=1)
    return [{"candle_date_time_kst": b.strftime("%Y-%m-%dT%H:%M:%S"),
             "trade_price": px, "timestamp": ts_ms(b)}]


class WhaleCycleMD(CycleFakeMD):
    """run_cycle 종단 시험용 — CycleFakeMD(업비트·FX) + upbit_trades(전략 v1.6)."""

    def __init__(self, t):
        super().__init__()
        self.rows = _fx_rows(t)
        self.recv_ms = ts_ms(t)
        self.trades = {}
        self.trade_calls = []

    def krw_markets(self):
        return ["KRW-BTC", "KRW-WLD", "KRW-ATH", "KRW-ETH"]

    def tickers(self, markets):
        out = super().tickers(markets)
        if "KRW-BTC" in out:
            out["KRW-BTC"] = dict(out["KRW-BTC"], signed_change_rate=0.01)
        return out

    def daily_candles(self, market, count=15):
        if market == "KRW-BTC":
            return [{"trade_price": 98_000_000.0} for _ in range(30)]
        return super().daily_candles(market, count)

    def upbit_trades(self, market, count=500):
        self.trade_calls.append(market)
        return self.trades.get(market)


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


def _md_with_quote(t, coin, px=100.0, size=1e9, trades=None):
    md = WhaleCycleMD(t)
    md.quotes[f"KRW-{coin}"] = ([[px * 1.002, size]], [[px * 0.998, size]], px)
    if trades is not None:
        md.trades[f"KRW-{coin}"] = trades
    return md


class V16RunCycleTest(unittest.TestCase):
    def tearDown(self):
        E.set_order_clock(None)

    def test_run_cycle_vetoes_distribution_candidate_blocks_buy_and_audits_ok(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            self.assertEqual(_run_cycle(cfg, T0, d, WhaleCycleMD(T0), []), 0)
            t1 = T0 + timedelta(minutes=2)
            now_ms = ts_ms(t1)
            md = _md_with_quote(t1, "ATH", px=100.0,
                                trades=_flow_trades(now_ms, n=200, n_bid=0, span_s=400))   # 전부 매도 체결
            self.assertEqual(_run_cycle(cfg, t1, d, md, [_cand("ATH", 70.0)]), 0)
            rows = Ledger(paths["ledger"]).load().rows
            buys = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "spot_buy"]
            self.assertEqual(buys, [])                                         # 분배 차단 → 매수 없음
            state = E.load_state(paths["state"])
            self.assertEqual(state["spot_positions"], [])
            wf = state["signal_state"]["whale_flow"]
            self.assertEqual(wf["vetoed"], ["ATH"])
            self.assertIn("ATH", wf["coins"])
            self.assertAlmostEqual(wf["coins"]["ATH"]["flow"], -0.5, places=6)
            self.assertEqual(wf["coins"]["ATH"]["action"], "VETO")
            last = next(r for r in state["last_scan"] if r["coin"] == "ATH")
            self.assertFalse(last["passed"])
            self.assertIn("WHALE_DISTRIBUTION", last["rejects"])
            # 브리핑 한 줄에 분배 차단 표기
            brief = paths["briefing"].read_text(encoding="utf-8")
            self.assertIn("수급(v1.6 whale_flow)", brief)
            self.assertIn("분배차단 1 [ATH]", brief)
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])
            self.assertEqual(aud["error_count"], 0)

    def test_run_cycle_accumulation_shadow_bonus_score_unchanged_and_trade_extra(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            self.assertEqual(_run_cycle(cfg, T0, d, WhaleCycleMD(T0), []), 0)
            t1 = T0 + timedelta(minutes=2)
            now_ms = ts_ms(t1)
            md = _md_with_quote(t1, "ETH", px=100.0,
                                trades=_flow_trades(now_ms, n=200, n_bid=200, span_s=400))   # 전부 매수 체결
            self.assertEqual(_run_cycle(cfg, t1, d, md, [_cand("ETH", 70.0)]), 0)
            rows = Ledger(paths["ledger"]).load().rows
            buys = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "spot_buy"
                    and r.get("symbol") == "KRW-ETH"]
            self.assertEqual(len(buys), 1)
            b = buys[0]
            self.assertEqual(b["venue"], "upbit")
            # 매집(flow +0.5 ≥ +0.35)이지만 bonus_enabled=false → 점수 불변·가산 없음(shadow)
            self.assertEqual(b["score"], 70.0)
            self.assertEqual(b["score_pre_flow"], 70.0)
            self.assertEqual(b["whale_flow"]["valid"], True)
            self.assertAlmostEqual(b["whale_flow"]["flow"], 0.5, places=6)
            self.assertEqual(b["whale_flow"]["window_s"], 900)
            self.assertEqual(b["whale_flow"]["n"], 200)
            self.assertIsNone(b["okx_crowding"])               # OKX 스왑 없음(CycleFakeMD okx_swaps={})
            state = E.load_state(paths["state"])
            wf = state["signal_state"]["whale_flow"]
            self.assertEqual(wf["bonus_signals"], ["ETH"])
            self.assertEqual(wf["bonus_applied"], [])
            self.assertEqual(wf["vetoed"], [])
            self.assertEqual(wf["coins"]["ETH"]["action"], "SHADOW_BONUS")
            self.assertEqual(state["spot_positions"][0]["score"], 70.0)
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])
            self.assertEqual(aud["error_count"], 0)

    def test_run_cycle_held_coin_distribution_only_warns_not_sells(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            paths = E.round_paths(cfg, 1, d)
            self.assertEqual(_run_cycle(cfg, T0, d, WhaleCycleMD(T0), []), 0)
            t1 = T0 + timedelta(minutes=2)
            md = _md_with_quote(t1, "WLD", px=100.0,
                                trades=_flow_trades(ts_ms(t1), n=200, n_bid=100, span_s=400))   # 중립
            self.assertEqual(_run_cycle(cfg, t1, d, md, [_cand("WLD", 70.0)]), 0)
            st1 = E.load_state(paths["state"])
            self.assertEqual(len(st1["spot_positions"]), 1)
            # 다음 회차: WLD 는 보유 중 — 수급이 분배(전부 매도)로 뒤집혀도 청산·거절 없음(경고만)
            t2 = t1 + timedelta(minutes=30)
            md2 = _md_with_quote(t2, "WLD", px=100.0, trades=_flow_trades(ts_ms(t2), n=200, n_bid=0, span_s=400))
            self.assertEqual(_run_cycle(cfg, t2, d, md2, []), 0)       # 후보 0 — 보유만 있어도 수급 조회
            self.assertIn("KRW-WLD", md2.trade_calls)
            rows = Ledger(paths["ledger"]).load().rows
            sells = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "spot_sell"]
            self.assertEqual(sells, [])
            st2 = E.load_state(paths["state"])
            self.assertEqual([p["market"] for p in st2["spot_positions"]], ["KRW-WLD"])
            rec = st2["signal_state"]["whale_flow"]["coins"]["WLD"]
            self.assertEqual(rec["role"], "held")
            self.assertTrue(rec["distribution_warning"])
            self.assertEqual(rec["action"], "HELD_WARNING")
            self.assertEqual(st2["signal_state"]["whale_flow"]["vetoed"], [])
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])

    def test_run_cycle_compatible_with_cycle_fake_md_without_upbit_trades(self):
        cfg = E.load_config()
        with tempfile.TemporaryDirectory() as d:
            md0 = CycleFakeMD()
            md0.rows = _fx_rows(T0)
            md0.recv_ms = ts_ms(T0)
            self.assertEqual(_run_cycle(cfg, T0, d, md0, []), 0)
            t1 = T0 + timedelta(minutes=2)
            md1 = CycleFakeMD()
            md1.rows = _fx_rows(t1)
            md1.recv_ms = ts_ms(t1)
            md1.quotes["KRW-WLD"] = ([[100.2, 1e9]], [[99.8, 1e9]], 100.0)
            self.assertEqual(_run_cycle(cfg, t1, d, md1, [_cand("WLD", 70.0)]), 0)
            paths = E.round_paths(cfg, 1, d)
            rows = Ledger(paths["ledger"]).load().rows
            buys = [r for r in rows if r.get("type") == "trade" and r.get("trade_kind") == "spot_buy"]
            self.assertEqual(len(buys), 1)                     # v1.6 레이어 없이 기존 동작 그대로
            state = E.load_state(paths["state"])
            self.assertNotIn("whale_flow", state["signal_state"])
            # 계약 필드 없음(구 fake 후보) → ex_extra 에 None 으로 들어가도 무해
            self.assertIsNone(buys[0].get("whale_flow"))
            self.assertIsNone(buys[0].get("okx_crowding"))
            self.assertEqual(buys[0]["score_pre_flow"], 70.0)
            aud = finals_audit.audit_rows(rows)
            self.assertTrue(aud["ok"], aud["errors"])

    def test_briefing_line_helper(self):
        state = {"signal_state": {"whale_flow": {
            "coins": {"ATH": {"role": "candidate", "veto_signal": True, "bonus_signal": False},
                      "ETH": {"role": "candidate", "veto_signal": False, "bonus_signal": True},
                      "WLD": {"role": "held", "veto_signal": True, "bonus_signal": False}},
            "vetoed": ["ATH"], "okx_crowding_vetoed": [], "bonus_signals": ["ETH"], "errors": []}}}
        line = E._whale_flow_brief_line(state)
        self.assertIn("기록 3종목", line)
        self.assertIn("분배차단 1 [ATH]", line)
        self.assertIn("매집신호(shadow) 1 [ETH]", line)
        self.assertIn("보유경고 [WLD]", line)
        self.assertIn("기록 없음", E._whale_flow_brief_line({}))
        self.assertIn("비활성", E._whale_flow_brief_line({"signal_state": {"whale_flow": {"note": "disabled"}}}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
