#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jene 본선 엔진 — 전략 필터 (f2.0.0-preflight)

예비 라운드(jene/engine.py v1.3.2)의 검증된 순수 신호 함수(wick_metrics·score_candidate·
compute_btc_regime·resolve_signal_weights·rs_score·build_candidates·build_short_candidates·
plan_rotation·update_risk_levels·plan_exit·evaluate_intrabar_sequence·update_perp_risk·
plan_perp_exit·evaluate_perp_intrabar_sequence)를 **읽기 전용으로 import**해 쓰고,
본선에서 새로 추가한 필터만 이 파일에 둔다:

  1) 깊이(10% 잔량 상한) 사전 점검 — 주문 예정 금액을 실제 호가로 10% 규칙대로 밟아
     전량 체결 가능한지·가격 충격(%)이 한도 안인지 확인한다. (예비의 넓은 스프레드 갭 손절 대응)
  2) 재진입 쿨다운 강화 — 손절 종목 24시간, 회전 매도 종목 12시간.
  3) 선물: 펀딩 일당 정규화(8시간 요율 ×3) 필터, BTC 국면 게이팅(숏은 BULL 금지·롱은 BULL만),
     깊이 점검, 유동성 기준 상향(OI $1M·스왑 24h $5M·스프레드 0.15%).
"""
from __future__ import annotations

import importlib.util
import math
from pathlib import Path

from core import QuoteBook, make_quote

PRELIM_PATH = Path(__file__).resolve().parents[1] / "engine.py"


def load_prelim():
    spec = importlib.util.spec_from_file_location("jene_prelim_engine", PRELIM_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


prelim = load_prelim()


# --------------------------------------------------------------------------
# 10% 잔량 상한 깊이 점검
# --------------------------------------------------------------------------
def book_depth_check(quote: dict, venue: str, side: str, qty: float, now_ms: int,
                     max_age_ms: int = 5000, level_fraction: float = 0.10) -> dict:
    """실제 호가를 '10% 잔량 상한' 규칙으로 밟아 보는 사전 점검 (주문 아님 — 별도 QuoteBook).

    side: "buy"(매도호가 소화) | "sell"(매수호가 소화)
    반환: {"ok": bool, "filled", "requested", "fill_ratio", "vwap", "impact_pct", "levels_used"}
    """
    qs = QuoteBook(level_fraction=level_fraction)
    qs.put(quote)
    res = qs.walk(venue, quote["symbol"], side, qty, now_ms, is_entry=True, max_age_ms=max_age_ms)
    if not res.get("ok"):
        return {"ok": False, "filled": 0.0, "requested": float(qty), "fill_ratio": 0.0,
                "vwap": None, "impact_pct": None, "levels_used": 0, "reason": res.get("reject")}
    top = quote["asks"][0][0] if side == "buy" else quote["bids"][0][0]
    impact = (res["vwap"] / top - 1.0) * 100.0 if top > 0 else None
    return {"ok": True, "filled": res["filled"], "requested": float(qty),
            "fill_ratio": res["filled"] / float(qty) if qty > 0 else 0.0, "vwap": res["vwap"],
            "impact_pct": impact, "levels_used": len(res["levels"]), "partial": res["partial"]}


def spot_depth_gate(row: dict, quote: dict | None, cfg: dict, now_ms: int, slot_krw: float,
                    equity_krw: float) -> dict:
    """현물 후보 1건의 스프레드·깊이 점검 결과. row['rejects'] 에 사유를 추가한다."""
    uni = cfg["universe"]
    dc = cfg["universe"].get("depth_check", {}) or {}
    fin = {"depth_checked": False, "book_impact_pct": None, "depth_fill_ratio": None, "spread_pct": None}
    if quote is None or not quote.get("asks") or not quote.get("bids"):
        row["rejects"].append("NO_QUOTE")
        return fin
    ask1, bid1 = quote["asks"][0][0], quote["bids"][0][0]
    mid = (ask1 + bid1) / 2.0
    spread = (ask1 - bid1) / mid * 100.0 if mid > 0 else None
    fin["spread_pct"] = round(spread, 4) if spread is not None else None
    if spread is None or spread > float(uni.get("max_spread_pct", 0.35)):
        row["rejects"].append("SPREAD_WIDE_FINALS")
        return fin
    if not dc.get("enabled", True):
        return fin
    fee = float(cfg["fees"]["upbit_krw_taker_pct"]) / 100.0
    extra = float(cfg["fees"]["extra_cost_pct_per_side"]) / 100.0
    budget = max(0.0, min(slot_krw, equity_krw * float(cfg["risk"].get("max_single_weight_pct", 25.0)) / 100.0))
    qty = budget / (ask1 * (1.0 + fee + extra)) if ask1 > 0 else 0.0
    d = book_depth_check(quote, "upbit", "buy", qty, now_ms, max_age_ms=int(dc.get("max_age_ms", 5000)))
    fin["depth_checked"] = True
    fin["book_impact_pct"] = round(d["impact_pct"], 4) if d.get("impact_pct") is not None else None
    fin["depth_fill_ratio"] = round(float(d["fill_ratio"]), 4)
    if not d.get("ok") or d["fill_ratio"] < float(dc.get("min_fill_ratio", 0.99)):
        row["rejects"].append("DEPTH_THIN")
    elif d["impact_pct"] is not None and d["impact_pct"] > float(dc.get("max_impact_pct", 0.35)):
        row["rejects"].append("IMPACT_HIGH")
    return fin


def apply_spot_finals_filters(rows: list[dict], quotes: dict[str, dict], cfg: dict, now_ms: int,
                              equity_krw: float, cooldowns: dict | None = None, now=None) -> list[dict]:
    """prelim.build_candidates 결과(rows)에 본선 전용 스프레드·깊이·쿨다운 필터를 적용한다."""
    from core import to_kst
    ramp = cfg["risk"].get("ramp") or {}
    slot_krw = equity_krw * float(ramp.get("default_slot_pct", 22.0)) / 100.0
    cd = cooldowns or {}
    for r in rows:
        if r["rejects"]:
            continue
        m = r["market"]
        if now is not None and m in cd:
            if to_kst(cd[m]) > to_kst(now):
                r["rejects"].append("COOLDOWN")
                r["cooldown_until_kst"] = cd[m]
        fin = spot_depth_gate(r, quotes.get(m), cfg, now_ms, slot_krw, equity_krw)
        r.update(fin)
        r["passed"] = len(r["rejects"]) == 0
    return rows


# --------------------------------------------------------------------------
# 선물 후보 (숏 · 롱)
# --------------------------------------------------------------------------
def _funding_pct_8h(md, inst: str) -> dict | None:
    fr = md.okx_funding_rate(inst)
    if fr is None:
        return None
    pct = float(fr["funding_rate_pct"])
    return {"funding_pct_8h": round(pct, 5), "funding_pct_day": round(pct * 3.0, 5),
            "funding_time_ms": fr.get("funding_time_ms"), "next_funding_time_ms": fr.get("next_funding_time_ms")}


def build_short_candidates_finals(md, cfg, scan_rows, okx_swaps, okx_tickers, okx_oi, regime: dict,
                                  okx_quotes: dict[str, dict], now_ms: int, margin_usd_slot: float) -> list[dict]:
    """예비 build_short_candidates(하드 필터+약세 점수) → 본선 필터(펀딩 일당·BTC 국면·깊이)."""
    sc = (cfg.get("perp") or {}).get("short") or {}
    if not sc.get("enabled", False):
        return []
    if sc.get("require_btc_not_bull", True) and str(regime.get("regime")) == "BULL":
        return []
    pk = cfg["perp"]
    dc = pk.get("depth_check", {}) or {}
    lev = float(pk.get("leverage", 2.0))
    base = prelim.build_short_candidates(md, cfg, scan_rows, okx_swaps, okx_tickers, okx_oi)
    out: list[dict] = []
    for c in base:
        if float(c.get("score_short", 0.0)) < float(sc.get("min_score", 65.0)):
            continue
        inst = c["okx_inst"]
        f = _funding_pct_8h(md, inst)
        if f is None:
            c["rejects"] = ["FUNDING_UNAVAILABLE"]
            continue
        if f["funding_pct_8h"] < float(sc.get("min_funding_pct", -0.01)) or \
                f["funding_pct_8h"] > float(sc.get("max_funding_pct", 0.20)):
            c["rejects"] = ["FUNDING_OUT_OF_RANGE"]
            continue
        q = okx_quotes.get(inst)
        if q is None:
            c["rejects"] = ["NO_QUOTE"]
            continue
        mid = (q["asks"][0][0] + q["bids"][0][0]) / 2.0
        spread = (q["asks"][0][0] - q["bids"][0][0]) / mid * 100.0 if mid > 0 else None
        if spread is None or spread > float(pk.get("max_spread_pct", 0.15)):
            c["rejects"] = ["SPREAD_WIDE"]
            continue
        ct_val = float(c.get("okx_ct_val") or 0)
        if ct_val <= 0:
            continue
        # 숏 진입 = 매수호가(bids) 소화. 증거금 슬롯 × 레버리지 = 명목 목표(USDT)
        notional_usd = margin_usd_slot * lev
        qty_coin = notional_usd / float(q["bids"][0][0])
        d = book_depth_check(q, "okx", "sell", qty_coin, now_ms, max_age_ms=int(dc.get("max_age_ms", 5000)))
        c["book_impact_pct"] = round(d["impact_pct"], 4) if d.get("impact_pct") is not None else None
        c["depth_fill_ratio"] = round(float(d["fill_ratio"]), 4)
        c["spread_pct"] = round(spread, 4)
        if not d.get("ok") or d["fill_ratio"] < float(dc.get("min_fill_ratio", 0.99)):
            c["rejects"] = ["DEPTH_THIN"]
            continue
        if d["impact_pct"] is not None and d["impact_pct"] > float(dc.get("max_impact_pct", 0.25)):
            c["rejects"] = ["IMPACT_HIGH"]
            continue
        c.update(f)
        c["side"] = "short"
        out.append(c)
    out.sort(key=lambda x: -float(x.get("score_short", 0.0)))
    return out


def build_long_candidates_finals(cfg, scan_rows, okx_swaps, okx_tickers, okx_oi, regime: dict,
                                 okx_quotes: dict[str, dict], now_ms: int, margin_usd_slot: float) -> list[dict]:
    """본선 신규: BTC BULL 국면에서만, 강한 추세 후보를 OKX 무기한 롱으로."""
    lc = (cfg.get("perp") or {}).get("long") or {}
    if not lc.get("enabled", False):
        return []
    if lc.get("require_btc_bull", True) and str(regime.get("regime")) != "BULL":
        return []
    pk = cfg["perp"]
    dc = pk.get("depth_check", {}) or {}
    lev = float(pk.get("leverage", 2.0))
    out: list[dict] = []
    for r in scan_rows:
        if not r.get("passed") or r.get("rejects"):
            continue
        if float(r.get("score", 0.0)) < float(lc.get("min_score", 70.0)):
            continue
        coin = str(r.get("coin", "")).upper()
        sw = (okx_swaps or {}).get(coin)
        if not sw:
            continue
        inst = sw["inst_id"]
        tk = (okx_tickers or {}).get(inst)
        oi = (okx_oi or {}).get(inst)
        if not tk or not oi or tk["last"] <= 0:
            continue
        if float(oi.get("oi_usd", 0.0)) < float(pk.get("min_oi_usd", 1_000_000)):
            continue
        if float(tk["vol_ccy24h"]) * tk["last"] < float(pk.get("min_swap_vol24_usd", 5_000_000)):
            continue
        chg24 = float(r.get("chg24", 0.0))
        if chg24 < float(lc.get("min_chg24_pct", 0.0)) or chg24 > float(lc.get("max_chg24_pct", 20.0)):
            continue
        if float(r.get("wpi5", 0.0)) < float(lc.get("min_wpi5", 15.0)):
            continue
        if float(r.get("vol_ratio", 0.0)) < float(lc.get("min_vol_ratio", 1.5)):
            continue
        out.append({**r, "side": "long", "score_long": float(r.get("score", 0.0)),
                    "okx_inst": inst, "okx_ct_val": sw["ct_val"], "okx_lot_sz": sw["lot_sz"],
                    "okx_min_sz": sw["min_sz"], "okx_last": tk["last"], "okx_oi_usd": float(oi["oi_usd"]),
                    "okx_vol24_usd": float(tk["vol_ccy24h"]) * tk["last"]})
    return out


def finish_long_candidates(md, cfg, long_base: list[dict], okx_quotes: dict[str, dict], now_ms: int,
                           margin_usd_slot: float) -> list[dict]:
    """롱 후보에 펀딩 상한·스프레드·깊이 필터를 적용한다."""
    lc = (cfg.get("perp") or {}).get("long") or {}
    pk = cfg["perp"]
    dc = pk.get("depth_check", {}) or {}
    lev = float(pk.get("leverage", 2.0))
    out: list[dict] = []
    for c in long_base:
        inst = c["okx_inst"]
        f = _funding_pct_8h(md, inst)
        if f is None:
            continue
        if f["funding_pct_8h"] > float(lc.get("max_funding_pct", 0.03)) or \
                f["funding_pct_8h"] < float(lc.get("min_funding_pct", -0.05)):
            c["rejects"] = ["FUNDING_OUT_OF_RANGE"]
            continue
        q = okx_quotes.get(inst)
        if q is None:
            continue
        mid = (q["asks"][0][0] + q["bids"][0][0]) / 2.0
        spread = (q["asks"][0][0] - q["bids"][0][0]) / mid * 100.0 if mid > 0 else None
        if spread is None or spread > float(pk.get("max_spread_pct", 0.15)):
            continue
        notional_usd = margin_usd_slot * lev
        qty_coin = notional_usd / float(q["asks"][0][0])
        d = book_depth_check(q, "okx", "buy", qty_coin, now_ms, max_age_ms=int(dc.get("max_age_ms", 5000)))
        if not d.get("ok") or d["fill_ratio"] < float(dc.get("min_fill_ratio", 0.99)):
            continue
        if d["impact_pct"] is not None and d["impact_pct"] > float(dc.get("max_impact_pct", 0.25)):
            continue
        c.update(f)
        c["spread_pct"] = round(spread, 4)
        c["book_impact_pct"] = round(d["impact_pct"], 4) if d.get("impact_pct") is not None else None
        c["depth_fill_ratio"] = round(float(d["fill_ratio"]), 4)
        c.pop("rejects", None)
        out.append(c)
    out.sort(key=lambda x: -float(x.get("score_long", 0.0)))
    return out


# --------------------------------------------------------------------------
# 포지션 크기 계산 (현물 슬롯)
# --------------------------------------------------------------------------
def spot_slot_budget(cand: dict, equity_now: float, invested_now: float, cash_now: float,
                     regime_table: dict, cfg: dict) -> float:
    """예비 run_cycle 과 같은 확신 배수(conviction_floor~1.0)·슬롯·노출·현금바닥 계산."""
    rk = cfg["risk"]
    sig = cfg["signal"]
    slot_pct = float(regime_table["slot_pct"])
    max_exp_pct = float(regime_table["max_exposure_pct"])
    floor = float(rk.get("conviction_floor", 0.70))
    conv = floor + (1.0 - floor) * max(0.0, min(1.0, (float(cand["score"]) - float(sig["min_entry_score"])) /
                                               max(85.0 - float(sig["min_entry_score"]), 1.0)))
    weight_pct = min(slot_pct * conv, float(rk.get("max_single_weight_pct", 25.0)))
    budget_exp = equity_now * max_exp_pct / 100.0 - invested_now
    cash_avail = cash_now - equity_now * float(rk.get("min_cash_floor_pct", 3.0)) / 100.0
    return max(0.0, min(equity_now * weight_pct / 100.0, budget_exp, cash_avail))


def perp_margin_budget(equity_now: float, margin_used_krw: float, cfg: dict) -> float:
    """선물 슬롯 증거금 상한(KRW): 슬롯당 15% & 총 증거금 30% & 현금바닥 유지."""
    pk = cfg["perp"]
    room = min(equity_now * float(pk["margin_pct_per_slot"]) / 100.0,
               equity_now * float(pk["max_total_margin_pct"]) / 100.0 - margin_used_krw)
    return max(0.0, room)


def perp_leverage_for(cfg: dict, confidence_score: float, regime: str, spec_tier: dict | None) -> float:
    """기본 2배. BTC 국면이 방향과 같고 점수가 très 높을 때만 3배(상한 max_leverage_cap·거래소 한도)."""
    pk = cfg["perp"]
    base = float(pk.get("leverage", 2.0))
    cap = float(pk.get("max_leverage_cap", 3.0))
    if spec_tier:
        cap = min(cap, float(spec_tier.get("max_lever", cap)))
    lev = min(base, cap)
    hi = pk.get("leverage_boost") or {}
    if hi.get("enabled", False) and confidence_score >= float(hi.get("min_score", 82.0)):
        want = str(hi.get("regime", "BULL"))
        if regime == want:
            lev = min(float(hi.get("leverage", 3.0)), cap)
    return lev
