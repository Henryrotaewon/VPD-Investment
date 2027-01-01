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

import copy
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


# --------------------------------------------------------------------------
# 전략 v1.3 (2027-01-01): OKX BTC·ETH·SOL 메이저 무기한선물 모멘텀 슬리브
#   - 기존 함수는 하나도 바꾸지 않고, 메이저 슬리브 전용 순수 함수만 아래에 새로 둔다.
#   - config: perp.major (진입 entry · 청산 exit · 1슬롯 15% 증거금 · 2배 기본 · 하드스톱 -5.0%)
#   - OKX 1D 완료 봉(confirm=True, 01:00 KST 롤오버)만 사용한다. 미확정 봉 제외.
# --------------------------------------------------------------------------
MAJOR_SLEEVE = "major_momentum"


def major_inst_ids(cfg: dict) -> list[str]:
    """perp.major.inst_ids (기본 3종목: BTC/ETH/SOL-USDT-SWAP)."""
    mj = (cfg.get("perp") or {}).get("major") or {}
    return [str(x) for x in (mj.get("inst_ids") or [])]


def is_major_inst(cfg: dict, inst_id) -> bool:
    """inst_id 가 메이저 슬리브 종목인지 — inst_id 정적 판별(슬리브 on/off 와 무관, 보유분 청산 규칙 유지)."""
    return str(inst_id) in set(major_inst_ids(cfg))


def hard_stop_for(cfg: dict, inst_id, sleeve=None) -> float:
    """종목별 하드 스톱(%) — overheat_short 슬리브는 perp.overheat_short.exit.hard_stop_pct,
    메이저 슬리브는 perp.major.exit.hard_stop_pct, 그 외는 perp.hard_stop_pct.
    sleeve 에는 슬리브 이름 문자열 또는 pos dict(pos["sleeve"])를 넘길 수 있다(기존 2인자 호출 호환)."""
    if _sleeve_name(sleeve) == OVERHEAT_SHORT_SLEEVE:
        ex = (((cfg.get("perp") or {}).get("overheat_short") or {}).get("exit") or {})
        if ex.get("hard_stop_pct") is not None:
            return float(ex["hard_stop_pct"])
    if is_major_inst(cfg, inst_id):
        ex = (((cfg.get("perp") or {}).get("major") or {}).get("exit") or {})
        if ex.get("hard_stop_pct") is not None:
            return float(ex["hard_stop_pct"])
    return float(cfg["perp"]["hard_stop_pct"])


def sleeve_cfg_for(cfg: dict, inst_id, sleeve=None) -> dict:
    """포지션별 슬리브 config — overheat_short 슬리브면 perp.overheat_short.exit, 메이저 종목이면
    perp.major.exit 값으로 perp 청산 키들을 덮어쓴 깊은 사본. sleeve 에 슬리브 이름 문자열 또는
    pos dict(pos["sleeve"])를 넘길 수 있다(기존 2인자 호출 호환 — 그 때는 inst_id 정적으로 메이저만 판별).
    기존 청산기(prelim.evaluate_perp_intrabar_sequence·update_perp_risk·plan_perp_exit)가 cfg["perp"] 의
    같은 키 이름을 읽으므로, 청산 로직 재작성 없이 슬리브 임계값만 바꿔 끼운다. 그 외 종목은 cfg 그대로."""
    sn = _sleeve_name(sleeve)
    if sn == OVERHEAT_SHORT_SLEEVE:
        out = copy.deepcopy(cfg)
        ex = (((cfg.get("perp") or {}).get("overheat_short") or {}).get("exit") or {})
        pk = out.setdefault("perp", {})
        for k, v in ex.items():
            pk[k] = v
        return out
    if not is_major_inst(cfg, inst_id):
        return cfg
    out = copy.deepcopy(cfg)
    ex = (((cfg.get("perp") or {}).get("major") or {}).get("exit") or {})
    pk = out.setdefault("perp", {})
    for k, v in ex.items():
        pk[k] = v
    return out


def major_leverage_for(cfg: dict, cand: dict | None, regime) -> float:
    """메이저 슬리브 배율 — 기본 perp.major.leverage(2배). leverage_boost 가 켜져 있고
    방향 일치 국면(롱=BULL·숏=BEAR, regime_match)과 방향 7일 수익률 ≥ min_trend_7d_pct 일 때만 boost.leverage(3배).
    알트용 점수 부스트(perp_leverage_for)는 쓰지 않는다."""
    mj = (cfg.get("perp") or {}).get("major") or {}
    base = float(mj.get("leverage", 2.0))
    cap = float(mj.get("max_leverage_cap", base))
    lev = min(base, cap)
    boost = mj.get("leverage_boost") or {}
    if boost.get("enabled", False):
        reg = regime if isinstance(regime, str) else str((regime or {}).get("regime") or "")
        side = str((cand or {}).get("side") or "long")
        trend = (cand or {}).get("trend7d_pct")
        if trend is None:
            trend = (((cand or {}).get("signal") or {}).get("trend7d_pct"))
        trend = float(trend or 0.0)
        dir_trend = trend if side == "long" else -trend
        regime_ok = True
        if boost.get("regime_match", True):
            regime_ok = (reg == "BULL" and side == "long") or (reg == "BEAR" and side == "short")
        if regime_ok and dir_trend >= float(boost.get("min_trend_7d_pct", 6.0)):
            lev = min(float(boost.get("leverage", 3.0)), cap)
    return lev


def _major_rsi(closes: list[float], period: int = 14) -> float | None:
    """Wilder RSI — 완료 일봉 종가 배열(오래된 순)의 마지막 값 기준."""
    if len(closes) <= period:
        return None
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(d if d > 0 else 0.0)
        losses.append(-d if d < 0 else 0.0)
    ag = sum(gains[:period]) / period
    al = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        ag = (ag * (period - 1) + gains[i]) / period
        al = (al * (period - 1) + losses[i]) / period
    if al <= 0:
        return 100.0 if ag > 0 else 50.0
    rs = ag / al
    return 100.0 - 100.0 / (1.0 + rs)


def major_indicators(daily_candles, cfg: dict) -> dict | None:
    """OKX 1D 완료 봉(confirm=True)만으로 MA·RSI14·20일 돌파/이탈선·24h 변동·7일 추세를 계산한다.
    - 미확정 봉(confirm != True)은 제외. 완료 봉이 max(ma_slow, breakout, rsi)+1 (기본 51)개 미만이면 None.
    - chg24_pct = 직전 완료 일봉 종가 대비 마지막 완료 일봉 종가 변동(%).
    - trend7d_pct = 7개 완료 일봉 전 종가 대비 마지막 완료 종가 수익률(%).
    """
    en = (((cfg.get("perp") or {}).get("major") or {}).get("entry") or {})
    fast = int(en.get("ma_fast_days", 20))
    slow = int(en.get("ma_slow_days", 50))
    brk = int(en.get("breakout_days", 20))
    rsi_days = int(en.get("rsi_days", 14))
    rows = [c for c in (daily_candles or []) if c.get("confirm", True)]
    rows = sorted(rows, key=lambda c: int(c["ts"]))
    need = max(slow, brk, rsi_days) + 1
    if len(rows) < need:
        return None
    closes = [float(c["c"]) for c in rows]
    close = closes[-1]
    ma_fast = sum(closes[-fast:]) / fast
    ma_slow = sum(closes[-slow:]) / slow
    prev_break_window = closes[-(brk + 1):-1]
    breakout = max(prev_break_window)
    breakdown = min(prev_break_window)
    rsi = _major_rsi(closes, rsi_days)
    prev_close = closes[-2]
    chg24 = (close / prev_close - 1.0) * 100.0 if prev_close > 0 else None
    trend7 = (close / closes[-8] - 1.0) * 100.0 if len(closes) >= 8 and closes[-8] > 0 else None
    return {"n": len(rows), "daily_bar_ts_ms": int(rows[-1]["ts"]), "close": close,
            "ma20": ma_fast, "ma50": ma_slow, "breakout20": breakout, "breakdown20": breakdown,
            "rsi14": rsi, "chg24_pct": chg24, "trend7d_pct": trend7}


def build_major_candidates(md, cfg, regime, okx_swaps, okx_tickers, okx_oi, okx_quotes,
                           now_ms: int, slot_margin_krw: float, fx_krw: float,
                           cooldowns: dict | None = None) -> list[dict]:
    """OKX BTC·ETH·SOL 무기한선물 모멘텀 슬리브 후보(30분 회차마다 평가, 전 조건 AND).

    롱: 국면 ∈ long_regimes · 종가 > MA20 > MA50 · 종가 ≥ 직전 20 완료일봉 최고 종가 · RSI 50~75 ·
        24h 변동 ≤ +15% · 펀딩 ≤ +0.05%/8h
    숏: 국면 ∈ short_regimes · 종가 < MA20 < MA50 · 종가 ≤ 직전 20 완료일봉 최저 종가 · RSI 25~50 ·
        24h 변동 ≥ −15% · 펀딩 ≥ −0.05%/8h
    공통: OI ≥ $50M · 스왑 24h ≥ $100M · 스프레드 ≤ 0.05% · 10% 잔량 규칙으로 명목 전량 체결(≥99%)·충격 ≤ 0.05% ·
          같은 inst 청산 후 reentry_cooldown_hours(24h) 재진입 금지 · CRASH 국면 없음.
    정렬: 방향 7일 수익률 큰 순 → 동률 시 롱은 낮은 펀딩, 숏은 높은 펀딩.
    """
    mj = (cfg.get("perp") or {}).get("major") or {}
    if not mj.get("enabled", False):
        return []
    en = mj.get("entry") or {}
    dc = (cfg.get("perp") or {}).get("depth_check", {}) or {}
    reg = regime if isinstance(regime, str) else str((regime or {}).get("regime") or "")
    long_regimes = {str(x) for x in (en.get("long_regimes") or ["BULL", "NEUTRAL"])}
    short_regimes = {str(x) for x in (en.get("short_regimes") or ["NEUTRAL", "BEAR"])}
    fx = float(fx_krw or 0.0)
    if float(slot_margin_krw or 0.0) <= 0 or fx <= 0:
        return []
    margin_usd = float(slot_margin_krw) / fx
    cd = cooldowns or {}
    from core import KST as _KST, to_kst
    from datetime import datetime as _dt
    now_dt = _dt.fromtimestamp(int(now_ms) / 1000.0, _KST)
    min_oi = float(en.get("min_oi_usd", 50_000_000))
    min_vol = float(en.get("min_swap_vol24_usd", 100_000_000))
    max_spread = float(en.get("max_spread_pct", 0.05))
    min_fill = float(en.get("depth_min_fill_ratio", 0.99))
    max_impact = float(en.get("depth_max_impact_pct", 0.05))
    max_chg = float(en.get("max_abs_chg24_pct", 15.0))
    f_long_max = float(en.get("max_funding_8h_pct_long", 0.05))
    f_short_min = float(en.get("min_funding_8h_pct_short", -0.05))
    rl_min, rl_max = float(en.get("rsi_long_min", 50.0)), float(en.get("rsi_long_max", 75.0))
    rs_min, rs_max = float(en.get("rsi_short_min", 25.0)), float(en.get("rsi_short_max", 50.0))
    out: list[dict] = []
    for inst in major_inst_ids(cfg):
        if reg not in long_regimes and reg not in short_regimes:
            continue
        if inst in cd:
            try:
                if to_kst(cd[inst]) > now_dt:
                    continue
            except Exception:  # noqa: BLE001
                pass
        coin = inst.split("-")[0].upper()
        sw = (okx_swaps or {}).get(coin)
        tk = (okx_tickers or {}).get(inst)
        oi = (okx_oi or {}).get(inst)
        q = (okx_quotes or {}).get(inst)
        if not sw or str(sw.get("inst_id") or inst) != inst:
            continue
        if float(sw.get("ct_val") or 0) <= 0:
            continue
        if not tk or not oi or not q or not q.get("asks") or not q.get("bids"):
            continue
        last = float(tk.get("last") or 0.0)
        if last <= 0:
            continue
        if float((oi or {}).get("oi_usd") or 0.0) < min_oi:
            continue
        vol24 = float(tk.get("vol_ccy24h") or 0.0) * last
        if vol24 < min_vol:
            continue
        try:
            candles = md.okx_candles(inst, "1D", 120)
        except Exception:  # noqa: BLE001
            candles = None
        if not candles:
            continue
        ind = major_indicators(candles, cfg)
        if ind is None or ind.get("rsi14") is None or ind.get("chg24_pct") is None \
                or ind.get("trend7d_pct") is None:
            continue
        close, ma20, ma50 = ind["close"], ind["ma20"], ind["ma50"]
        rsi, chg, trend = ind["rsi14"], ind["chg24_pct"], ind["trend7d_pct"]
        ask1, bid1 = float(q["asks"][0][0]), float(q["bids"][0][0])
        mid = (ask1 + bid1) / 2.0
        spread = (ask1 - bid1) / mid * 100.0 if mid > 0 else None
        if spread is None or spread > max_spread:
            continue
        fr = _funding_pct_8h(md, inst)
        if fr is None:
            continue
        funding = float(fr["funding_pct_8h"])
        side = None
        if (reg in long_regimes and close > ma20 and ma20 > ma50
                and close >= ind["breakout20"] and rl_min <= rsi <= rl_max
                and chg <= max_chg and funding <= f_long_max):
            side = "long"
        elif (reg in short_regimes and close < ma20 and ma20 < ma50
              and close <= ind["breakdown20"] and rs_min <= rsi <= rs_max
              and chg >= -max_chg and funding >= f_short_min):
            side = "short"
        if side is None:
            continue
        signal = {"daily_bar_ts_ms": int(ind["daily_bar_ts_ms"]), "close": close,
                  "ma20": ma20, "ma50": ma50, "rsi14": rsi, "breakout20": ind["breakout20"],
                  "chg24_pct": chg, "trend7d_pct": trend, "funding_pct_8h": funding}
        lev = major_leverage_for(cfg, {"side": side, "trend7d_pct": trend}, reg)
        notional_usd = margin_usd * lev
        top_px = ask1 if side == "long" else bid1
        qty_coin = notional_usd / top_px if top_px > 0 else 0.0
        if qty_coin <= 0:
            continue
        d = book_depth_check(q, "okx", "buy" if side == "long" else "sell", qty_coin, now_ms,
                             max_age_ms=int(dc.get("max_age_ms", 5000)))
        if not d.get("ok") or float(d.get("fill_ratio") or 0.0) < min_fill:
            continue
        if d.get("impact_pct") is None or float(d["impact_pct"]) > max_impact:
            continue
        out.append({
            "coin": coin, "okx_inst": inst, "sleeve": MAJOR_SLEEVE, "side": side,
            "okx_ct_val": float(sw.get("ct_val") or 0.0), "okx_lot_sz": float(sw.get("lot_sz") or 0.0),
            "okx_min_sz": float(sw.get("min_sz") or 0.0), "okx_last": last,
            "okx_oi_usd": float(oi.get("oi_usd") or 0.0), "okx_vol24_usd": vol24,
            "funding_pct_8h": round(funding, 5), "funding_pct_day": round(funding * 3.0, 5),
            "funding_time_ms": fr.get("funding_time_ms"),
            "next_funding_time_ms": fr.get("next_funding_time_ms"),
            "spread_pct": round(spread, 4),
            "book_impact_pct": round(float(d["impact_pct"]), 4),
            "depth_fill_ratio": round(float(d["fill_ratio"]), 4),
            "signal": signal, "rejects": [], "passed": True,
        })
    out.sort(key=lambda c: (-float(c["signal"]["trend7d_pct"]) * (1.0 if c["side"] == "long" else -1.0),
                            float(c["signal"]["funding_pct_8h"]) if c["side"] == "long"
                            else -float(c["signal"]["funding_pct_8h"])))
    return out


# --------------------------------------------------------------------------
# 전략 v1.4 (2027-01-01): BULL 과열 반전 숏 슬리브
#   - 상승장 무지성 숏 대신 24h 급등(+15%↑) 후 윗꼬리 꺾임(WPI5 ≤ −15) + 고펀딩(8h ≥ +0.03%) 자리만
#     소액으로 짧게 잡는 역추세 숏. 기존 perp 2슬롯·30% 공유 풀 안에서 최대 1슬롯 × 10% 증거금 · 2배 고정.
#   - 메이저 3종목(BTC/ETH/SOL)과 기존 알트 숏·롱에서는 제외(중복 진입 금지). OKX 5초 호가·ctVal·tier·
#     깊이 점검은 기존 경로 그대로 쓴다.
# --------------------------------------------------------------------------
OVERHEAT_SHORT_SLEEVE = "overheat_short"


def _sleeve_name(sleeve) -> str:
    """슬리브 이름 문자열 — 문자열 또는 pos dict(pos["sleeve"]) 어느 쪽도 받는다."""
    if isinstance(sleeve, dict):
        return str(sleeve.get("sleeve") or "")
    return str(sleeve or "")


def overheat_short_cfg(cfg: dict) -> dict:
    """perp.overheat_short 블록(없으면 빈 dict)."""
    return ((cfg.get("perp") or {}).get("overheat_short") or {})


def overheat_short_leverage(cfg: dict) -> float:
    """과열 숏 슬리브 배율 — leverage 와 max_leverage_cap 중 작은 값(2배 고정, 부스트 없음)."""
    osh = overheat_short_cfg(cfg)
    base = float(osh.get("leverage", 2.0))
    cap = float(osh.get("max_leverage_cap", base))
    return min(base, cap)


def overheat_short_prelist(cfg: dict, regime, scan_rows, okx_swaps) -> list[dict]:
    """과열 숏 1차 게이트(호가 조회 전) — 슬리브 on · BTC 국면 == require_btc_regime(BULL) ·
    메이저(BTC/ETH/SOL) 제외 · OKX 스왑 존재 · chg24 ≥ min_chg24_pct · wpi5 ≤ max_wpi5 ·
    vol_ratio ≥ min_vol_ratio. 반환: [{"coin", "okx_inst", "row"}].
    """
    osh = overheat_short_cfg(cfg)
    if not osh.get("enabled", False):
        return []
    reg = regime if isinstance(regime, str) else str((regime or {}).get("regime") or "")
    if reg != str(osh.get("require_btc_regime", "BULL")):
        return []
    en = osh.get("entry") or {}
    major_set = set(major_inst_ids(cfg))
    major_coins = {str(x).split("-")[0].upper() for x in major_set}
    out: list[dict] = []
    for r in scan_rows or []:
        coin = str(r.get("coin", "")).upper()
        if not coin or coin in major_coins:
            continue
        sw = (okx_swaps or {}).get(coin)
        if not sw:
            continue
        inst = str(sw.get("inst_id") or f"{coin}-USDT-SWAP")
        if inst in major_set:
            continue
        if float(r.get("chg24", 0.0) or 0.0) < float(en.get("min_chg24_pct", 15.0)):
            continue
        if float(r.get("wpi5", 0.0) or 0.0) > float(en.get("max_wpi5", -15.0)):
            continue
        if float(r.get("vol_ratio", 0.0) or 0.0) < float(en.get("min_vol_ratio", 1.5)):
            continue
        out.append({"coin": coin, "okx_inst": inst, "row": r})
    return out


def build_overheat_short_candidates(md, cfg, regime, scan_rows, okx_swaps, okx_tickers, okx_oi,
                                    okx_quotes, now_ms: int, slot_margin_krw: float, fx_krw: float,
                                    cooldowns: dict | None = None) -> list[dict]:
    """BULL 과열 반전 숏 슬리브 후보 (30분 회차마다 평가, 전 조건 AND).

    진입: BTC 국면 == BULL(require_btc_regime) · 메이저(BTC/ETH/SOL) 아님 · 24h +15% 이상 급등 ·
         WPI5 ≤ −15(윗꼬리 꺾임) · 거래량비 ≥ 1.5 · 펀딩 8h ≥ +0.03%(롱 과열) · OI ≥ $1M · 스왑 24h ≥ $5M ·
         스프레드 ≤ 0.15% · 10% 잔량 규칙으로 명목 전량 체결(≥99%) · 충격 ≤ 0.25% ·
         같은 inst 청산 후 reentry_cooldown_hours(24h) 재진입 금지.
    정렬: 펀딩 8h 높은 순 → 24h 급등 큰 순.
    """
    osh = overheat_short_cfg(cfg)
    if not osh.get("enabled", False):
        return []
    en = osh.get("entry") or {}
    dc = (cfg.get("perp") or {}).get("depth_check", {}) or {}
    fx = float(fx_krw or 0.0)
    if float(slot_margin_krw or 0.0) <= 0 or fx <= 0:
        return []
    margin_usd = float(slot_margin_krw) / fx
    lev = overheat_short_leverage(cfg)
    cd = cooldowns or {}
    from datetime import datetime as _dt
    from core import KST as _KST, to_kst
    now_dt = _dt.fromtimestamp(int(now_ms) / 1000.0, _KST)
    min_oi = float(en.get("min_oi_usd", 1_000_000))
    min_vol = float(en.get("min_swap_vol24_usd", 5_000_000))
    max_spread = float(en.get("max_spread_pct", 0.15))
    min_fill = float(en.get("depth_min_fill_ratio", 0.99))
    max_impact = float(en.get("depth_max_impact_pct", 0.25))
    min_funding = float(en.get("min_funding_8h_pct", 0.03))
    max_age_ms = int(dc.get("max_age_ms", 5000))
    out: list[dict] = []
    for pre in overheat_short_prelist(cfg, regime, scan_rows, okx_swaps):
        coin, inst, r = pre["coin"], pre["okx_inst"], pre["row"]
        if inst in cd:
            try:
                if to_kst(cd[inst]) > now_dt:
                    continue
            except Exception:  # noqa: BLE001
                pass
        sw = (okx_swaps or {}).get(coin) or {}
        if str(sw.get("inst_id") or inst) != inst:
            continue
        ct_val = float(sw.get("ct_val") or 0.0)
        if ct_val <= 0:
            continue
        tk = (okx_tickers or {}).get(inst)
        oi = (okx_oi or {}).get(inst)
        q = (okx_quotes or {}).get(inst)
        if not tk or not oi or not q or not q.get("asks") or not q.get("bids"):
            continue
        last = float(tk.get("last") or 0.0)
        if last <= 0:
            continue
        oi_usd = float(oi.get("oi_usd") or 0.0)
        if oi_usd < min_oi:
            continue
        vol24 = float(tk.get("vol_ccy24h") or 0.0) * last
        if vol24 < min_vol:
            continue
        ask1, bid1 = float(q["asks"][0][0]), float(q["bids"][0][0])
        mid = (ask1 + bid1) / 2.0
        spread = (ask1 - bid1) / mid * 100.0 if mid > 0 else None
        if spread is None or spread > max_spread:
            continue
        fr = _funding_pct_8h(md, inst)
        if fr is None:
            continue
        funding = float(fr["funding_pct_8h"])
        if funding < min_funding:
            continue
        notional_usd = margin_usd * lev
        qty_coin = notional_usd / bid1 if bid1 > 0 else 0.0
        if qty_coin <= 0:
            continue
        # 숏 진입 = 매수호가(bids) 소화. 깊이 점검·5초 신선도·10% 잔량 상한은 기존 경로 그대로.
        d = book_depth_check(q, "okx", "sell", qty_coin, now_ms, max_age_ms=max_age_ms)
        if not d.get("ok") or float(d.get("fill_ratio") or 0.0) < min_fill:
            continue
        if d.get("impact_pct") is None or float(d["impact_pct"]) > max_impact:
            continue
        signal = {"chg24": round(float(r.get("chg24", 0.0) or 0.0), 2),
                  "wpi5": round(float(r.get("wpi5", 0.0) or 0.0), 2),
                  "vol_ratio": round(float(r.get("vol_ratio", 0.0) or 0.0), 2),
                  "funding_pct_8h": round(funding, 5), "oi_usd": round(oi_usd, 2),
                  "vol24_usd": round(vol24, 2), "spread_pct": round(spread, 4)}
        out.append({
            "coin": coin, "okx_inst": inst, "sleeve": OVERHEAT_SHORT_SLEEVE, "side": "short",
            "leverage": lev,
            "okx_ct_val": ct_val, "okx_lot_sz": float(sw.get("lot_sz") or 0.0),
            "okx_min_sz": float(sw.get("min_sz") or 0.0), "okx_last": last,
            "okx_oi_usd": oi_usd, "okx_vol24_usd": vol24,
            "funding_pct_8h": round(funding, 5), "funding_pct_day": round(funding * 3.0, 5),
            "funding_time_ms": fr.get("funding_time_ms"),
            "next_funding_time_ms": fr.get("next_funding_time_ms"),
            "spread_pct": round(spread, 4),
            "book_impact_pct": round(float(d["impact_pct"]), 4),
            "depth_fill_ratio": round(float(d["fill_ratio"]), 4),
            "signal": signal, "rejects": [], "passed": True,
        })
    out.sort(key=lambda c: (-float(c["funding_pct_8h"]), -float(c["signal"]["chg24"])))
    return out


# --------------------------------------------------------------------------
# 전략 v1.5 (2027-01-01): 코인원 0% KRW 현물 스마트 라우팅 — 순수 비교 함수
#   - allowlist 종목에 한해 업비트 vs 코인원의 실효 매수 총비용
#     (10% 잔량 상한으로 밟은 ask VWAP × (1 + 거래소 수수료 + 편도 추가비용 0.05%))을 비교한다.
#   - 코인원은 allowlist · 5초 신선도(발행·수신 모두 0 <= 나이 <= 5000ms) · 스프레드 ≤ 0.50% ·
#     24h 거래대금 ≥ 10억원 · 10% 잔량 상한 깊이(체결률 ≥ 99% · 충격 ≤ 0.35%)를 모두 통과하고
#     coinone_edge_pct ≥ 0.05%p 일 때만 "coinone". 하나라도 어긋나면 "upbit".
#   - 매도는 보유 venue(pos['venue'])에서만 한다 — 이 함수는 매수 거래소만 고른다.
# --------------------------------------------------------------------------
def pick_spot_venue(cfg: dict, coin: str, upbit_quote: dict | None, coinone_quote: dict | None,
                    upbit_ticker: dict | None, coinone_ticker: dict | None,
                    budget_krw: float, now_ms: int) -> dict:
    """현물 매수 거래소 선택(업비트 vs 코인원 0%). 반환 dict 의 "venue" 가 선택 결과다.

    반환: {"venue": "coinone"|"upbit", "reason", "coinone_eligible",
           "checks": {age_ts_ms, age_recv_ms, fresh_5s, spread_ok, vol24_ok, depth_fill_ratio,
                      depth_impact_pct, depth_ok, edge_ok},
           "coinone_edge_pct", "upbit_eff_cost_krw", "coinone_eff_cost_krw",
           "upbit_ask_vwap", "coinone_ask_vwap", "coinone_spread_pct", "coinone_vol24_krw",
           "coinone_quote_id", "upbit_quote_id", "budget_krw"}
    """
    sr = cfg.get("spot_routing") or {}
    fees = cfg["fees"]
    extra = float(fees["extra_cost_pct_per_side"]) / 100.0
    fee_up = float(fees["upbit_krw_taker_pct"]) / 100.0
    fee_co = float(fees.get("coinone_krw_taker_pct", 0.0)) / 100.0
    uni = cfg.get("universe") or {}
    dc = uni.get("depth_check") or {}
    qr = cfg.get("quote_rules") or {}
    max_age_ms = int(qr.get("max_entry_age_ms", 5000))
    min_fill = float(dc.get("min_fill_ratio", 0.99))
    max_impact = float(dc.get("max_impact_pct", 0.35))
    level_fraction = float(qr.get("level_use_fraction", 0.10))
    coin_u = str(coin).upper()
    allow = {str(x).upper() for x in (sr.get("coinone_allowlist") or [])}
    max_spread = float(sr.get("coinone_max_spread_pct", 0.50))
    min_vol = float(sr.get("coinone_min_vol24_krw", 1_000_000_000))
    min_edge = float(sr.get("coinone_min_edge_pct", 0.05))
    checks: dict = {}
    out: dict = {"venue": "upbit", "reason": "", "coinone_eligible": False, "checks": checks,
                 "coinone_edge_pct": None, "upbit_eff_cost_krw": None, "coinone_eff_cost_krw": None,
                 "upbit_ask_vwap": None, "coinone_ask_vwap": None, "coinone_spread_pct": None,
                 "coinone_vol24_krw": None, "coinone_quote_id": None, "upbit_quote_id": None,
                 "budget_krw": float(budget_krw or 0.0)}
    if not sr.get("enabled", False) or not sr.get("coinone_enabled", False):
        out["reason"] = "ROUTING_DISABLED"
        return out
    if coin_u not in allow:
        out["reason"] = "NOT_IN_ALLOWLIST"
        return out
    if not coinone_quote or not coinone_quote.get("asks") or not coinone_quote.get("bids"):
        out["reason"] = "NO_COINONE_QUOTE"
        return out

    # 1) 5초 신선도 — 발행시각·수신시각 모두 0 <= 나이 <= 5000ms (음수 나이도 거절)
    age_ts = int(now_ms) - int(coinone_quote.get("ts_ms") or 0)
    age_recv = int(now_ms) - int(coinone_quote.get("recv_ms") or 0)
    checks["age_ts_ms"] = age_ts
    checks["age_recv_ms"] = age_recv
    checks["fresh_5s"] = (0 <= age_ts <= max_age_ms) and (0 <= age_recv <= max_age_ms)
    if not checks["fresh_5s"]:
        out["reason"] = "COINONE_STALE"
        return out

    # 2) 스프레드
    ask1 = float(coinone_quote["asks"][0][0])
    bid1 = float(coinone_quote["bids"][0][0])
    mid = (ask1 + bid1) / 2.0
    spread = (ask1 - bid1) / mid * 100.0 if mid > 0 else None
    out["coinone_spread_pct"] = round(spread, 4) if spread is not None else None
    checks["spread_ok"] = spread is not None and spread <= max_spread
    if not checks["spread_ok"]:
        out["reason"] = "COINONE_SPREAD_WIDE"
        return out

    # 3) 24h 거래대금(KRW)
    vol = None
    if isinstance(coinone_ticker, dict):
        vol = coinone_ticker.get("quote_volume", coinone_ticker.get("quote_volume_24h_krw"))
    out["coinone_vol24_krw"] = float(vol) if vol is not None else None
    checks["vol24_ok"] = vol is not None and float(vol) >= min_vol
    if not checks["vol24_ok"]:
        out["reason"] = "COINONE_VOL24_LOW"
        return out

    def _buy_cost(quote, venue: str, fee: float) -> dict | None:
        """예산을 10% 잔량 상한으로 밟은 ask VWAP·체결률·충격."""
        if not quote or not quote.get("asks") or not quote.get("bids"):
            return None
        a1 = float(quote["asks"][0][0])
        if a1 <= 0 or float(budget_krw or 0.0) <= 0:
            return None
        qty = float(budget_krw) / (a1 * (1.0 + fee + extra))
        d = book_depth_check(quote, venue, "buy", qty, int(now_ms), max_age_ms=max_age_ms,
                             level_fraction=level_fraction)
        return {"qty": qty, "vwap": float(d["vwap"]) if d.get("vwap") is not None else None,
                "fill_ratio": float(d.get("fill_ratio") or 0.0),
                "impact_pct": float(d["impact_pct"]) if d.get("impact_pct") is not None else None,
                "ok": bool(d.get("ok")), "reason": d.get("reason")}

    # 4) 10% 잔량 상한 깊이 — 체결률 ≥ 99% · 충격 ≤ 0.35%
    co = _buy_cost(coinone_quote, "coinone", fee_co)
    if co is None:
        out["reason"] = "COINONE_NO_QUOTE"
        return out
    out["coinone_ask_vwap"] = co["vwap"]
    checks["depth_fill_ratio"] = round(co["fill_ratio"], 4)
    checks["depth_impact_pct"] = round(co["impact_pct"], 4) if co["impact_pct"] is not None else None
    checks["depth_ok"] = (co["ok"] and co["fill_ratio"] >= min_fill and co["impact_pct"] is not None
                          and co["impact_pct"] <= max_impact)
    if not checks["depth_ok"]:
        out["reason"] = "COINONE_IMPACT_HIGH" if (co["ok"] and co["fill_ratio"] >= min_fill) else "COINONE_DEPTH_THIN"
        return out

    # 5) 업비트 실효 매수 총비용과 비교 — 같은 예산·같은 깊이 규칙
    up = _buy_cost(upbit_quote, "upbit", fee_up)
    if up is None or not up["ok"] or up["vwap"] is None:
        out["reason"] = "NO_UPBIT_QUOTE"
        return out
    out["upbit_ask_vwap"] = up["vwap"]
    up_cost = up["vwap"] * (1.0 + fee_up + extra)
    co_cost = co["vwap"] * (1.0 + fee_co + extra)
    edge = (up_cost / co_cost - 1.0) * 100.0
    out["upbit_eff_cost_krw"] = up_cost
    out["coinone_eff_cost_krw"] = co_cost
    out["coinone_edge_pct"] = round(edge, 6)
    out["coinone_eligible"] = True
    checks["edge_ok"] = edge >= min_edge - 1e-12
    if not checks["edge_ok"]:
        out["reason"] = "EDGE_TOO_SMALL"
        return out
    out["venue"] = "coinone"
    out["reason"] = "COINONE_CHEAPER"
    out["coinone_quote_id"] = coinone_quote.get("quote_id")
    out["upbit_quote_id"] = upbit_quote.get("quote_id")
    return out
