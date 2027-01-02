#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jene 본선 엔진 — 시세 어댑터 (공개 API 전용 · PAPER ONLY)

- Upbit: KRW 현물 호가·티커·일/분봉, KRW-USDT 1분봉(환율 1순위), KRW-USDT 호가(USDT 매수)
- Bithumb: USDT_KRW 티커(환율 폴백)·ALL_KRW 24h 맵
- Binance(data-api): BTC 참고·24h 맵(상대강도 교차 확인)
- OKX: USDT 무기한선물 호가(books)·종목 사양(instruments)·마크가격·펀딩 정산 이력(funding-rate-history,
  realizedRate)·포지션 구간표(position-tiers, mmr·maxLever)·캔들

예비 엔진(jene/engine.py)의 MarketData 와 같은 메서드 이름(krw_markets·tickers·daily_candles·
minute_candles·orderbooks·okx_swaps·okx_swap_tickers·okx_open_interest·okx_funding_rate·
okx_funding_history·okx_mark_price·okx_position_tiers·okx_candles·binance_ref·bithumb_ref·
binance_24h_map·bithumb_24h_map)을 제공해, 예비 엔진의 검증된 순수 신호 함수들을 그대로
읽기 전용으로 재사용할 수 있게 했다. 실주문·인증키·계좌 호출은 어디에도 없다.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    import requests
except Exception:  # pragma: no cover
    requests = None

from core import (make_quote, to_kst, iso_kst, ts_ms, KST, FX_GRACE_MS, FX_FINAL, FX_PENDING_HOLD,
                  FX_PROVISIONAL, FX_EVAL_FALLBACK_CANDLES, FX_EVAL_POLICY, fx_eval_window_end_ms)


FX_PRIOR_SLOT_UPBIT = "prior_upbit"
FX_PRIOR_SLOT_BITHUMB = "prior_bithumb_fallback"
FX_PRIOR_FETCH_COUNT = 200          # 업비트 /v1/candles/minutes/1 최대 count
FX_PRIOR_MAX_PAGES = 5              # 앞선 분봉을 찾을 때 최대 페이지(최대 1000분 거슬러 조회)


def fx_expected_bucket_end_ms(ref_ms: int) -> int:
    """ref_ms 이하에서 '직전 완료 1분봉'이어야 하는 봉의 종료 시각(분 경계, ms)."""
    return (int(ref_ms) // 60_000) * 60_000


def select_fx_candle(rows: list[dict], ref_ms: int) -> dict | None:
    """업비트 KRW-USDT 1분봉 중 ref_ms 기준 '직전 완료 1분봉'만 고른다.

    예: ref 09:00 → 08:59~09:00 봉만 채택. 후속 봉(09:00~09:01), 더 이전 봉(08:58~08:59),
    다른 분의 봉은 고르지 않는다(후속 분봉 선택·시각 소급 금지 — 회람 ③).
    """
    want_end = fx_expected_bucket_end_ms(ref_ms)
    best = None
    for r in rows or []:
        txt = str(r.get("candle_date_time_kst") or "")
        if not txt:
            continue
        try:
            start = datetime.fromisoformat(txt).replace(tzinfo=KST)
            px = float(r["trade_price"])
        except (ValueError, KeyError, TypeError):
            continue
        start_ms = int(round(start.timestamp() * 1000))
        end_ms = start_ms + 60_000
        if end_ms != want_end or px <= 0:
            continue
        if best is None or start_ms > best["start_ms"]:
            best = {"start_ms": start_ms, "end_ms": end_ms, "fx_krw": px,
                    "candle_ts_ms": int(r["timestamp"]) if r.get("timestamp") else None,
                    "candle_date_time_kst": txt}
    return best


def build_upbit_fx(rows: list[dict], ref_ms: int, recv_ms: int) -> dict | None:
    """고정된 직전 완료 1분봉과 수신시각으로 환율 메타를 만든다.

    수신시각이 기준시각 + FX_GRACE_MS(60초) 이내면 FINAL, 넘으면 PENDING_HOLD(확정 불가).
    이 함수는 매매 체결 환산과 원래 분봉(offset 0) 전용이다. 평가의 5분 예외(offset 1~5)는
    build_eval_fx · select_eval_fx_candle 이 따로 만든다.
    """
    best = select_fx_candle(rows, ref_ms)
    if best is None:
        return None
    ref_ms = int(ref_ms)
    recv_ms = int(recv_ms)
    bucket = fx_expected_bucket_end_ms(ref_ms)
    grace_ok = recv_ms <= ref_ms + FX_GRACE_MS
    return {
        "fx_krw": best["fx_krw"],
        "source": "upbit_krw_usdt_1m_close",
        "fx_source": "upbit_krw_usdt_1m_close",
        "candle_kst": iso_kst(datetime.fromtimestamp(best["start_ms"] / 1000.0, KST)),
        "candle_ts_ms": best["candle_ts_ms"],
        "candle_end_kst": iso_kst(datetime.fromtimestamp(best["end_ms"] / 1000.0, KST)),
        "fx_ref_ms": ref_ms,
        "fx_recv_ms": recv_ms,
        "fx_candle_start_ms": best["start_ms"],
        "fx_candle_end_ms": best["end_ms"],
        "fx_primary_candle_start_ms": bucket - 60_000,
        "fx_primary_candle_end_ms": bucket,
        "fx_candle_slot": "primary",
        "fx_candle_offset_min": 0,
        "fx_eval_exception_used": False,
        "fx_prior_fallback_used": False,
        "fx_hold_deadline_ms": fx_eval_window_end_ms(ref_ms),
        "fx_grace_ok": grace_ok,
        "fx_status": FX_FINAL if grace_ok else FX_PENDING_HOLD,
        "fallback": False,
        "fx_evidence": {"api": "upbit /v1/candles/minutes/1?market=KRW-USDT",
                        "candle_date_time_kst": best["candle_date_time_kst"],
                        "trade_price": best["fx_krw"], "timestamp": best["candle_ts_ms"],
                        "fx_candle_slot": "primary", "fx_candle_offset_min": 0,
                        "fx_primary_candle_start_ms": bucket - 60_000,
                        "fx_primary_candle_end_ms": bucket,
                        "fx_eval_rule": FX_EVAL_POLICY},
    }


def _parse_candle_row(r: dict):
    txt = str(r.get("candle_date_time_kst") or "")
    if not txt:
        return None
    try:
        start = datetime.fromisoformat(txt).replace(tzinfo=KST)
        px = float(r["trade_price"])
    except (ValueError, KeyError, TypeError):
        return None
    if px <= 0:
        return None
    start_ms = int(round(start.timestamp() * 1000))
    return {"start_ms": start_ms, "end_ms": start_ms + 60_000, "fx_krw": px,
            "candle_ts_ms": int(r["timestamp"]) if r.get("timestamp") else None,
            "candle_date_time_kst": txt}


def select_prior_fx_candle(rows: list[dict], ref_ms: int) -> dict | None:
    """'앞선 분봉' 선택 (2026-12-30 12:51 KST 주최자 확정 · 매매원칙 3-4).

    앞선 분봉 = 원래 분봉보다 먼저 끝난 업비트 KRW-USDT 1분봉 가운데 가장 최근 것.
    - 원래 분봉(primary)은 [bucket-60s, bucket] (bucket = floor(ref_ms, 분)).
    - 앞선 분봉은 종료가 bucket-60s 이하인 봉(end_ms <= bucket - 60_000, 즉 원래 분봉이 시작되기 전에 끝난 봉)만 후보.
      예: 09:00 기준 원래 분봉 08:59~09:00. 08:58~08:59 가 없으면 08:57~08:58, 08:57~08:58 도 없으면 그 앞의
      가장 최근 봉을 고른다. 원래 분봉·뒤에 나온 봉(09:00~09:01 등)은 절대 고르지 않는다.
    - 받는 기한은 없다(호출 측이 업비트 기록에서 언제든 다시 조회한다).
    """
    bucket = fx_expected_bucket_end_ms(ref_ms)
    cutoff = bucket - 60_000
    best = None
    for r in rows or []:
        c = _parse_candle_row(r)
        if c is None or c["end_ms"] > cutoff:
            continue
        if best is None or c["start_ms"] > best["start_ms"]:
            best = c
    return best


def build_prior_fx(rows: list[dict], ref_ms: int, recv_ms: int) -> dict | None:
    """업비트 기록의 앞선 분봉으로 환율 메타를 만든다 (2026-12-30 12:51 KST · 매매원칙 3-4).

    - 매매 체결 환산과 평가 모두에서 원래 분봉(60초)·이어지는 5개를 못 받았을 때 쓰는 확정값이다.
    - fx_candle_slot=prior_upbit, fx_candle_offset_min 은 원래 분봉 종료시각(bucket) 대비 음수 분 오프셋
      (예: 09:00 의 08:58~08:59 봉 → -1, 08:57~08:58 봉 → -2), fx_prior_fallback_used=True.
    - 받는 기한이 없으므로 fx_recv_ms 가 ref_ms 보다 늦어도 유효(FINAL)하며 fx_grace_ok 는 쓰지 않는다(False).
    - 뒤에 나온 분봉·평가 5분 예외 분봉은 고르지 않는다(fx_eval_exception_used=False).
    """
    best = select_prior_fx_candle(rows, ref_ms)
    if best is None:
        return None
    ref = int(ref_ms)
    recv = int(recv_ms)
    bucket = fx_expected_bucket_end_ms(ref)
    off = int((best["end_ms"] - bucket) // 60_000)      # 음수(<= -1)
    return {
        "fx_krw": best["fx_krw"],
        "source": "upbit_krw_usdt_1m_close_prior",
        "fx_source": "upbit_krw_usdt_1m_close_prior",
        "candle_kst": iso_kst(datetime.fromtimestamp(best["start_ms"] / 1000.0, KST)),
        "candle_ts_ms": best["candle_ts_ms"],
        "candle_end_kst": iso_kst(datetime.fromtimestamp(best["end_ms"] / 1000.0, KST)),
        "fx_ref_ms": ref,
        "fx_recv_ms": recv,
        "fx_candle_start_ms": best["start_ms"],
        "fx_candle_end_ms": best["end_ms"],
        "fx_primary_candle_start_ms": bucket - 60_000,
        "fx_primary_candle_end_ms": bucket,
        "fx_candle_slot": FX_PRIOR_SLOT_UPBIT,
        "fx_candle_offset_min": off,
        "fx_eval_exception_used": False,
        "fx_prior_fallback_used": True,
        "fx_hold_deadline_ms": None,          # 받는 기한 없음
        "fx_grace_ok": False,                 # 60초 유예 경로가 아니다(기한 없음)
        "fx_status": FX_FINAL,
        "fallback": False,
        "fx_evidence": {"api": "upbit /v1/candles/minutes/1?market=KRW-USDT",
                        "candle_date_time_kst": best["candle_date_time_kst"],
                        "trade_price": best["fx_krw"], "timestamp": best["candle_ts_ms"],
                        "fx_candle_slot": FX_PRIOR_SLOT_UPBIT, "fx_candle_offset_min": off,
                        "fx_primary_candle_start_ms": bucket - 60_000,
                        "fx_primary_candle_end_ms": bucket,
                        "fx_prior_fallback_used": True, "fx_prior_no_deadline": True,
                        "rule": "2026-12-30 12:51 KST 매매원칙 3-4: 원래 분봉보다 먼저 끝난 업비트 1분봉 중 가장 최근 것(업비트 기록 기준, 받는 기한 없음)",
                        "fx_eval_rule": FX_EVAL_POLICY},
    }


def describe_eval_fx_candidates(rows: list[dict], ref_ms: int, recv_ms: int) -> list[dict]:
    """ref_ms(분 경계) 직전 원래 분봉(k=0)과 이어지는 1분봉 5개(k=1..5)의 수신 가능 여부.

    2026-12-30 16:40 최종 매매원칙 3-4 (공식 간소화 공통시험 v4 · 평가):
    - 평가는 원래 분봉(k=0)과 이어지는 1분봉 5개(k=1..5)를 모두 검토한다.
    - 각 분봉은 끝난 뒤(end_ms <= recv_ms) 수신할 수 있고, 다섯 번째 봉 종료 뒤 60초
      (기준 분 경계 + 360초)까지 허용한다(개별 봉별 종료+60초 마감은 두지 않는다 — v4 확정 해석).
    - 확정 전 원래 분봉이 들어오면 원래 분봉을 우선한다(k=0). 아니면 시간이 가장 빠른(offset 최소) 완료 분봉.
    """
    ref_ms = int(ref_ms)
    recv_ms = int(recv_ms)
    bucket = fx_expected_bucket_end_ms(ref_ms)
    window_end = fx_eval_window_end_ms(ref_ms)
    out: list[dict] = []
    for r in rows or []:
        c = _parse_candle_row(r)
        if c is None:
            continue
        diff = c["end_ms"] - bucket
        if diff % 60_000 != 0:
            continue
        k = diff // 60_000
        if k < 0 or k > FX_EVAL_FALLBACK_CANDLES:
            continue
        if c["end_ms"] > recv_ms:
            valid, reason = False, "candle_not_completed_yet"
        elif recv_ms > window_end:
            valid, reason = False, "eval_window_closed"
        elif k == 0:
            valid = True
            reason = ("ok_primary_within_60s" if recv_ms <= ref_ms + FX_GRACE_MS
                      else "ok_primary_before_finalization")
        else:
            valid, reason = True, "ok_eval_fallback_within_window"
        out.append({"fx_candle_offset_min": int(k), "fx_candle_start_ms": c["start_ms"],
                    "fx_candle_end_ms": c["end_ms"], "fx_krw": c["fx_krw"],
                    "deadline_ms": int(window_end), "valid": bool(valid), "reason": reason,
                    "candle_date_time_kst": c["candle_date_time_kst"], "candle_ts_ms": c["candle_ts_ms"]})
    out.sort(key=lambda x: x["fx_candle_offset_min"])
    return out


def select_eval_fx_candle(rows: list[dict], ref_ms: int, recv_ms: int) -> dict | None:
    """평가 전용 환율 분봉 선택 (2026-12-30 16:40 최종 매매원칙 3-4 · v4):
    원래 분봉(k=0)이 확정 전에 들어왔으면 그것을(60초 이후라도 확정 전이면 우선),
    아니면 이어지는 1분봉 5개(k=1..5) 가운데 시간이 가장 빠른(offset 최소) 완료 분봉을 고른다.

    - 각 분봉은 끝난 뒤 수신할 수 있고, 다섯 번째 봉 종료 뒤 60초(기준 분 경계 + 360초)까지 허용한다.
    - 아직 끝나지 않은 분봉(end > recv_ms)과 기한이 지난 분봉은 고르지 않는다.
    - 확정 후 불변은 호출 측(engine.settle_fx_holds가 보류 목록에서 제거)이 보장한다.
    """
    cands = [d for d in describe_eval_fx_candidates(rows, ref_ms, recv_ms) if d["valid"]]
    if not cands:
        return None
    return cands[0]


def build_eval_fx(rows: list[dict], ref_ms: int, recv_ms: int) -> dict | None:
    """평가 전용 환율 메타(2026-12-30 16:40 최종 매매원칙 3-4 · v4). 매매 체결에는 절대 쓰지 않는다."""
    best = select_eval_fx_candle(rows, ref_ms, recv_ms)
    if best is None:
        return None
    ref_ms = int(ref_ms)
    recv_ms = int(recv_ms)
    k = int(best["fx_candle_offset_min"])
    bucket = fx_expected_bucket_end_ms(ref_ms)
    slot = "primary" if k == 0 else "eval_fallback"
    src = "upbit_krw_usdt_1m_close" if k == 0 else "upbit_krw_usdt_1m_close_eval_fallback"
    return {
        "fx_krw": best["fx_krw"],
        "source": src, "fx_source": src,
        "candle_kst": iso_kst(datetime.fromtimestamp(best["fx_candle_start_ms"] / 1000.0, KST)),
        "candle_ts_ms": best.get("candle_ts_ms"),
        "candle_end_kst": iso_kst(datetime.fromtimestamp(best["fx_candle_end_ms"] / 1000.0, KST)),
        "fx_ref_ms": ref_ms, "fx_recv_ms": recv_ms,
        "fx_candle_start_ms": best["fx_candle_start_ms"], "fx_candle_end_ms": best["fx_candle_end_ms"],
        "fx_primary_candle_start_ms": bucket - 60_000,
        "fx_primary_candle_end_ms": bucket,
        "fx_candle_slot": slot, "fx_candle_offset_min": k,
        "fx_eval_exception_used": bool(k >= 1),
        "fx_prior_fallback_used": False,
        "fx_hold_deadline_ms": fx_eval_window_end_ms(ref_ms),
        "fx_grace_ok": True,
        "fx_status": FX_FINAL,
        "fallback": False,
        "fx_evidence": {"api": "upbit /v1/candles/minutes/1?market=KRW-USDT",
                        "candle_date_time_kst": best.get("candle_date_time_kst"),
                        "trade_price": best["fx_krw"], "timestamp": best.get("candle_ts_ms"),
                        "fx_candle_slot": slot, "fx_candle_offset_min": k,
                        "fx_primary_candle_start_ms": bucket - 60_000,
                        "fx_primary_candle_end_ms": bucket,
                        "eval_window_end_ms": fx_eval_window_end_ms(ref_ms),
                        "candidate_reason": best.get("reason"),
                        "primary_arrived_after_60s_before_finalization": bool(k == 0 and recv_ms > ref_ms + FX_GRACE_MS),
                        "fx_eval_rule": FX_EVAL_POLICY,
                        "v4_rule": "2026-12-30 16:40 최종 매매원칙 3-4: 원래 분봉 우선(확정 전) · 이어지는 1분봉 5개 중 가장 빠른 완료 분봉 · 다섯째 종료+60초까지",
                        "eval_exception_2026_12_30_1106": (k >= 1),
                        "for_trade_conversion": False},
    }


def parse_coinone_orderbook(d: dict, symbol: str, recv_ms: int) -> dict | None:
    """코인원 공개 오더북 v2 응답 → 표준 quote (venue="coinone", kind="spot").

    응답 예: {"result":"success","error_code":"0","timestamp":1798804287777,"id":"...",
             "asks":[{"price":"66870000","qty":"0.08182341"}...],"bids":[...]}
    - asks=[매도호가], bids=[매수호가] (make_quote 가 asks 오름차순·bids 내림차순 정렬)
    - ts_ms = 거래소 timestamp, recv_ms = 수신 시각, quote_id = "coinone:KRW-{SYM}:{ts}:{id}"
    실패(result!=success·오류코드·빈 호가·파싱 불가)면 None — 가격을 지어내지 않는다.
    """
    if not isinstance(d, dict) or str(d.get("result") or "") != "success":
        return None
    sym = str(symbol).split("-")[-1].upper()
    market = f"KRW-{sym}"
    try:
        asks = [[float(x["price"]), float(x["qty"])] for x in (d.get("asks") or [])]
        bids = [[float(x["price"]), float(x["qty"])] for x in (d.get("bids") or [])]
    except (KeyError, TypeError, ValueError):
        return None
    if not asks or not bids:
        return None
    recv = int(recv_ms)
    ts = int(d.get("timestamp") or recv)
    seq = d.get("id") or ts
    q = make_quote("coinone", market, "spot", asks, bids, ts, recv, seq=seq)
    if not q.get("asks") or not q.get("bids"):
        return None
    q["venue"] = "coinone"
    return q


def parse_coinone_ticker(d: dict, symbol: str, recv_ms: int) -> dict | None:
    """코인원 공개 티커 v2(ticker_new) 응답 → 정규화 티커.

    응답 예: {"result":"success","tickers":[{"quote_currency":"krw","target_currency":"btc",
             "timestamp":1798804282040,"last":"66870000.0","quote_volume":"45469116531.5285",
             "target_volume":"679.56941356","high":"...","low":"...","first":"...",
             "best_asks":[...],"best_bids":[...]}]}
    quote_volume = 24h 원화 거래대금(KRW). 실패·last<=0 이면 None.
    """
    if not isinstance(d, dict) or str(d.get("result") or "") != "success":
        return None
    rows = d.get("tickers") or []
    if not rows:
        return None
    t = rows[0]
    sym = str(symbol).split("-")[-1].upper()
    try:
        last = float(t.get("last") or 0.0)
        vol = float(t.get("quote_volume") or 0.0)
    except (TypeError, ValueError):
        return None
    if last <= 0:
        return None
    recv = int(recv_ms)
    ts = int(t.get("timestamp") or d.get("server_time") or recv)
    return {"venue": "coinone", "market": f"KRW-{sym}", "symbol": sym, "last": last,
            "quote_volume": vol, "quote_volume_24h_krw": vol,
            "target_volume": float(t.get("target_volume") or 0.0),
            "high": float(t.get("high") or 0.0), "low": float(t.get("low") or 0.0),
            "first": float(t.get("first") or 0.0), "ts_ms": ts, "recv_ms": recv}


class FinalsMarket:
    def __init__(self, cfg: dict):
        if requests is None:
            raise RuntimeError("requests 모듈이 필요합니다")
        ex = cfg.get("exchange", {})
        self.cfg = cfg
        self.upbit = ex.get("upbit_base_url", "https://api.upbit.com").rstrip("/")
        self.binance = ex.get("binance_data_base_url", "https://data-api.binance.vision").rstrip("/")
        self.bithumb = ex.get("bithumb_base_url", "https://api.bithumb.com").rstrip("/")
        self.okx_base = ex.get("okx_base_url", "https://www.okx.com").rstrip("/")
        self.coinone = ex.get("coinone_base_url", "https://api.coinone.co.kr").rstrip("/")
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": "jene-finals-engine/2.0 (PAPER ONLY; public data)"})
        self.pace_s = 0.12
        self._last_call = 0.0
        self._cache: dict[str, tuple[float, Any]] = {}

    # ------------------------------------------------------------------
    def _get(self, url: str, params: dict | None = None, timeout: int = 15, retries: int = 4):
        last = None
        for i in range(retries):
            wait = self.pace_s - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            try:
                self._last_call = time.monotonic()
                r = self.s.get(url, params=params, timeout=timeout)
                if r.status_code == 429:
                    time.sleep(1.0 + i)
                    continue
                r.raise_for_status()
                return r.json()
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(0.4 * (i + 1))
        raise RuntimeError(f"GET {url} 실패: {last}")

    def _cached(self, key: str, ttl_s: float, fn):
        now = time.time()
        hit = self._cache.get(key)
        if hit and now - hit[0] < ttl_s:
            return hit[1]
        val = fn()
        self._cache[key] = (now, val)
        return val

    # ------------------------------------------------------------------
    # Upbit (예비 엔진 MarketData 와 동일 메서드)
    # ------------------------------------------------------------------
    def krw_markets(self) -> list[str]:
        rows = self._get(f"{self.upbit}/v1/market/all", {"isDetails": "false"})
        return [r["market"] for r in rows if str(r.get("market", "")).startswith("KRW-")]

    def tickers(self, markets: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for i in range(0, len(markets), 100):
            chunk = markets[i:i + 100]
            rows = self._get(f"{self.upbit}/v1/ticker", {"markets": ",".join(chunk)}, timeout=20)
            for r in rows:
                out[r["market"]] = r
        return out

    def daily_candles(self, market: str, count: int = 15) -> list[dict]:
        rows = self._get(f"{self.upbit}/v1/candles/days", {"market": market, "count": count})
        return list(reversed(rows))

    def minute_candles(self, market: str, count: int = 60, to: datetime | str | None = None) -> list[dict]:
        params: dict[str, Any] = {"market": market, "count": int(count)}
        if to is not None:
            if isinstance(to, str):
                txt = to.strip()
                if not re.search(r"([+-]\d{2}:\d{2}|Z)$", txt):
                    txt = txt + "+09:00"
                params["to"] = iso_kst(to_kst(txt))
            else:
                params["to"] = iso_kst(to_kst(to))
        rows = self._get(f"{self.upbit}/v1/candles/minutes/1", params)
        return list(reversed(rows))

    def orderbooks(self, markets: list[str]) -> dict[str, dict]:
        if not markets:
            return {}
        rows = self._get(f"{self.upbit}/v1/orderbook", {"markets": ",".join(markets)}, timeout=15)
        return {r["market"]: r for r in rows}

    # ------------------------------------------------------------------
    # 참고 시세 (실패해도 전체 실행 계속)
    # ------------------------------------------------------------------
    def binance_ref(self) -> dict | None:
        try:
            k = self._get(f"{self.binance}/api/v3/klines", {"symbol": "BTCUSDT", "interval": "1d", "limit": 3},
                          timeout=10, retries=2)
            t = self._get(f"{self.binance}/api/v3/ticker/24hr", {"symbol": "BTCUSDT"}, timeout=10, retries=2)
            return {"source": "data-api.binance.vision", "btc_usdt": float(t["lastPrice"]),
                    "btc_chg24_pct": round(float(t["priceChangePercent"]), 2),
                    "btc_prev_close_usdt": float(k[-2][4]), "kline_last_close": float(k[-1][4])}
        except Exception:  # noqa: BLE001
            return None

    def bithumb_ref(self) -> dict | None:
        try:
            d = self._get(f"{self.bithumb}/public/ticker/BTC_KRW", timeout=10, retries=2)
            data = d.get("data", {})
            return {"source": "api.bithumb.com", "btc_krw": float(data.get("closing_price", 0) or 0),
                    "btc_chg24_pct": round(float(data.get("fluctate_rate_24H", 0) or 0), 2)}
        except Exception:  # noqa: BLE001
            return None

    def binance_24h_map(self) -> dict | None:
        try:
            rows = self._get(f"{self.binance}/api/v3/ticker/24hr", timeout=30, retries=2)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(rows, list):
            return None
        out: dict[str, dict] = {}
        for r in rows:
            sym = str(r.get("symbol", ""))
            if not sym.endswith("USDT"):
                continue
            base = sym[:-4].upper()
            try:
                out[base] = {"chg24_pct": round(float(r["priceChangePercent"]), 2), "last": float(r["lastPrice"])}
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def bithumb_24h_map(self) -> dict | None:
        try:
            d = self._get(f"{self.bithumb}/public/ticker/ALL_KRW", timeout=20, retries=2)
        except Exception:  # noqa: BLE001
            return None
        data = (d or {}).get("data")
        if not isinstance(data, dict):
            return None
        out: dict[str, dict] = {}
        for coin, r in data.items():
            cu = str(coin).upper()
            try:
                out[cu] = {"chg24_pct": round(float(r.get("fluctate_rate_24H", 0) or 0), 2),
                           "last": float(r.get("closing_price", 0) or 0)}
            except (AttributeError, TypeError, ValueError):
                continue
        return out

    # ------------------------------------------------------------------
    # OKX 공개 API (예비 엔진 MarketData 와 동일 메서드 + 호가/구간표 상세)
    # ------------------------------------------------------------------
    def _okx(self, path: str, params: dict | None = None, timeout: int = 15, retries: int = 2):
        d = self._get(f"{self.okx_base}{path}", params, timeout=timeout, retries=retries)
        if str((d or {}).get("code", "0")) != "0":
            raise RuntimeError(f"OKX {path} code={(d or {}).get('code')} msg={(d or {}).get('msg')}")
        return (d or {}).get("data") or []

    def okx_swaps(self) -> dict | None:
        try:
            rows = self._cached("okx_swaps", 300, lambda: self._okx("/api/v5/public/instruments",
                                                                      {"instType": "SWAP"}, timeout=20))
        except Exception:  # noqa: BLE001
            return None
        out: dict[str, dict] = {}
        for x in rows:
            inst = str(x.get("instId", ""))
            if not inst.endswith("-USDT-SWAP") or x.get("state") != "live" or x.get("settleCcy") != "USDT":
                continue
            try:
                ct_val = float(x.get("ctVal") or 0)
                if ct_val <= 0:
                    continue
                out[inst.split("-")[0].upper()] = {
                    "inst_id": inst, "ct_val": ct_val, "lot_sz": float(x.get("lotSz") or 0),
                    "min_sz": float(x.get("minSz") or 0), "tick_sz": float(x.get("tickSz") or 0),
                    "max_lever": float(x.get("lever") or 0),
                    # v1.7: OKX 상품 분류(1=암호자산, 3=주식, 4=원자재) — BEAR 숏 슬리브는 암호자산만 본다.
                    "inst_category": str(x.get("instCategory") or ""),
                }
            except (TypeError, ValueError):
                continue
        return out

    def okx_swap_tickers(self) -> dict | None:
        try:
            rows = self._okx("/api/v5/market/tickers", {"instType": "SWAP"}, timeout=20)
        except Exception:  # noqa: BLE001
            return None
        out: dict[str, dict] = {}
        for x in rows:
            try:
                out[str(x["instId"])] = {
                    "last": float(x["last"]), "ask": float(x.get("askPx") or 0), "bid": float(x.get("bidPx") or 0),
                    "vol_ccy24h": float(x.get("volCcy24h") or 0), "ts": int(x.get("ts") or 0),
                    # v1.7: 롤링 24h 기준가(open24h) — OKX 스왑 티커의 24시간 전 가격.
                    "open24h": float(x.get("open24h") or 0)}
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def okx_open_interest(self) -> dict | None:
        try:
            rows = self._okx("/api/v5/public/open-interest", {"instType": "SWAP"}, timeout=20)
        except Exception:  # noqa: BLE001
            return None
        out: dict[str, dict] = {}
        for x in rows:
            try:
                out[str(x["instId"])] = {"oi_usd": float(x.get("oiUsd") or 0), "oi": float(x.get("oi") or 0)}
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def okx_funding_rate(self, inst_id: str) -> dict | None:
        try:
            rows = self._okx("/api/v5/public/funding-rate", {"instId": inst_id}, timeout=10)
        except Exception:  # noqa: BLE001
            return None
        if not rows:
            return None
        x = rows[0]
        try:
            return {"funding_rate_pct": float(x["fundingRate"]) * 100.0,
                    "funding_time_ms": int(x.get("fundingTime") or 0),
                    "next_funding_time_ms": int(x.get("nextFundingTime") or 0)}
        except (KeyError, TypeError, ValueError):
            return None

    def okx_funding_history(self, inst_id: str, limit: int = 100) -> list | None:
        try:
            rows = self._okx("/api/v5/public/funding-rate-history", {"instId": inst_id, "limit": str(limit)},
                             timeout=15)
        except Exception:  # noqa: BLE001
            return None
        return rows if isinstance(rows, list) else None

    # ------------------------------------------------------------------
    # 전략 v1.6 — 실시간 수급(고래·체결강도) · OKX 롱 쏠림 보조 지표 (공개 API만, 실패 시 None)
    # ------------------------------------------------------------------
    def upbit_trades(self, market: str, count: int = 500) -> list | None:
        """업비트 최근 체결 목록 — GET /v1/trades/ticks?market=KRW-{coin}&count=500.

        항목: timestamp(ms) · trade_price · trade_volume · ask_bid(BID=매수 체결 / ASK=매도 체결).
        실패(네트워크·비정상 응답)면 None — 호출자는 판단하지 않는다(가격을 지어내지 않음).
        """
        try:
            rows = self._get(f"{self.upbit}/v1/trades/ticks",
                             {"market": market, "count": int(count)}, timeout=10, retries=2)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(rows, list):
            return None
        return rows

    def okx_long_short_ratio(self, inst_id: str, kind: str, period: str = "5m",
                             limit: int = 13) -> list | None:
        """OKX 루비크 롱숏 비율 시계열(공개) — kind: 'all_acct'(개인 계좌 비율) | 'top_pos'(탑트레이더 포지션 비율).

        - all_acct: /api/v5/rubik/stat/contracts/long-short-account-ratio-contract
        - top_pos : /api/v5/rubik/stat/contracts/long-short-position-ratio-contract-top-trader
        응답 data = [[ts_ms, ratio_str], ...] (최신순) → [[int(ts_ms), float(ratio)], ...] 로 정규화.
        60초 캐시. 실패·알 수 없는 kind 면 None — 호출자는 판단하지 않는다.
        """
        paths = {
            "all_acct": "/api/v5/rubik/stat/contracts/long-short-account-ratio-contract",
            "top_pos": "/api/v5/rubik/stat/contracts/long-short-position-ratio-contract-top-trader",
        }
        path = paths.get(kind)
        if not path:
            return None

        def _fetch():
            try:
                rows = self._okx(path, {"instId": inst_id, "period": period, "limit": str(int(limit))},
                                 timeout=10, retries=2)
            except Exception:  # noqa: BLE001
                return None
            if not isinstance(rows, list):
                return None
            out: list[list] = []
            for r in rows:
                if not isinstance(r, (list, tuple)) or len(r) < 2:
                    continue
                try:
                    out.append([int(r[0]), float(r[1])])
                except (TypeError, ValueError):
                    continue
            return out

        return self._cached(f"okx_lsr:{kind}:{inst_id}:{period}:{int(limit)}", 60.0, _fetch)

    def okx_mark_price(self, inst_id: str) -> float | None:
        try:
            rows = self._okx("/api/v5/public/mark-price", {"instType": "SWAP", "instId": inst_id}, timeout=10)
        except Exception:  # noqa: BLE001
            return None
        try:
            return float(rows[0]["markPx"]) if rows else None
        except (KeyError, TypeError, ValueError, IndexError):
            return None

    def okx_position_tiers(self, inst_family: str) -> list | None:
        """inst_family 예: 'BTC-USDT' (instId 에서 '-SWAP' 를 뗀 것)."""
        try:
            return self._okx("/api/v5/public/position-tiers",
                             {"instType": "SWAP", "tdMode": "isolated", "instFamily": inst_family}, timeout=10)
        except Exception:  # noqa: BLE001
            return None

    def okx_tier_for(self, inst_id: str, contracts: float, checked_ms: int | None = None) -> dict | None:
        """계약 수(contracts)가 속하는 구간의 mmr·maxLever·tier. 확인 시각을 함께 돌려준다 (3-3)."""
        family = inst_id[:-5] if inst_id.endswith("-SWAP") else inst_id
        tiers = self.okx_position_tiers(family)
        if not tiers:
            return None
        rows = []
        for t in tiers:
            try:
                rows.append({"tier": str(t.get("tier")), "mmr": float(t.get("mmr")), "max_lever": float(t.get("maxLever")),
                             "max_sz": float(t.get("maxSz") or 0), "min_sz": float(t.get("minSz") or 0),
                             "imr": float(t.get("imr") or 0)})
            except (TypeError, ValueError):
                continue
        rows.sort(key=lambda r: int(r["tier"]) if r["tier"].isdigit() else 999)
        for r in rows:
            if contracts <= r["max_sz"] + 1e-9 and contracts >= r["min_sz"] - 1e-9:
                r = dict(r)
                r["checked_ms"] = int(checked_ms if checked_ms is not None else time.time() * 1000)
                r["source"] = "okx /api/v5/public/position-tiers (isolated)"
                return r
        if rows:
            r = dict(rows[-1])
            r["checked_ms"] = int(checked_ms if checked_ms is not None else time.time() * 1000)
            r["source"] = "okx /api/v5/public/position-tiers (isolated, last tier)"
            return r
        return None

    def okx_candles(self, inst_id: str, bar: str = "1m", limit: int = 300) -> list | None:
        try:
            rows = self._okx("/api/v5/market/candles", {"instId": inst_id, "bar": bar, "limit": str(limit)},
                             timeout=15)
        except Exception:  # noqa: BLE001
            try:
                rows = self._okx("/api/v5/market/history-candles",
                                 {"instId": inst_id, "bar": bar, "limit": str(min(limit, 100))}, timeout=15)
            except Exception:  # noqa: BLE001
                return None
        out: list[dict] = []
        for r in rows or []:
            try:
                out.append({"ts": int(r[0]), "o": float(r[1]), "h": float(r[2]), "l": float(r[3]),
                            "c": float(r[4]), "confirm": str(r[8]) == "1",
                            # v1.7: 거래대금(견적 통화, USDT 스왑은 USDT) — OKX 캔들 volCcyQuote(r[7]).
                            "volq": float(r[7] or 0)})
            except (IndexError, TypeError, ValueError):
                continue
        out.sort(key=lambda x: x["ts"])
        return out

    # ------------------------------------------------------------------
    # 환율: 기준시각(ref_ms) 직전 완료 업비트 KRW-USDT 1분봉 종가 (장애 증빙 시에만 빗썸) — 3-4 / 회람 ③
    # ------------------------------------------------------------------
    def fx_previous_close(self, now: datetime | None = None, ref_ms: int | None = None,
                          recv_ms: int | None = None) -> dict | None:
        """기준시각(ref_ms) 직전 완료 1분봉 종가만 고정해 쓴다 (회람 ③).

        - ref_ms 생략 시 now(없으면 현재) 시각을 기준시각으로 쓴다.
        - 예: ref 09:00 → 08:59~09:00 봉만 채택. 09:00~09:01 후속 봉·08:58~08:59 이전 봉은 거부.
        - 수신시각(recv_ms)이 기준시각 + FX_GRACE_MS(60초) 이내면 fx_status=FINAL,
          넘으면 fx_status=PENDING_HOLD(원래 분봉으로는 확정 불가 — 2026-12-30 12:51 KST부터
          엔진은 이때 원래 분봉을 기다리지 않고 fx_prior_close 로 업비트 기록의 '앞선 분봉'을
          조회해 확정한다. 이 메서드 자체는 원래 분봉(60초)만 판정한다).
        - 빗썸 USDT_KRW 티커 폴백은 업비트 호출 '장애(예외)' 증빙이 있을 때만 하고 fx_evidence 에 남긴다.
        - 후속 분봉 선택·시각 소급·직전 회차 환율 대체는 하지 않는다.
        """
        ref = int(ref_ms) if ref_ms is not None else ts_ms(now if now is not None else datetime.now(KST))
        upbit_error = None
        try:
            rows = self._get(f"{self.upbit}/v1/candles/minutes/1", {"market": "KRW-USDT", "count": 5},
                             timeout=10, retries=2)
            got_recv = int(recv_ms) if recv_ms is not None else int(time.time() * 1000)
            fx = build_upbit_fx(rows, ref, got_recv)
            if fx is not None:
                return fx
            upbit_error = "no_completed_candle_for_ref"   # 응답은 왔으나 기준시각 직전 완료 봉이 아직 없음
        except Exception as e:  # noqa: BLE001
            upbit_error = f"{type(e).__name__}: {e}"
        # 2순위: 빗썸 USDT_KRW 티커 — 업비트 '장애'(호출 예외) 증빙이 있을 때만
        if upbit_error and not upbit_error.startswith("no_completed_candle"):
            try:
                d = self._get(f"{self.bithumb}/public/ticker/USDT_KRW", timeout=10, retries=2)
                recv2 = int(recv_ms) if recv_ms is not None else int(time.time() * 1000)
                data = (d or {}).get("data") or {}
                v = float(data.get("closing_price") or 0)
                if v > 0:
                    grace_ok = recv2 <= ref + FX_GRACE_MS
                    dt_ms = int(data.get("date") or 0)
                    return {"fx_krw": v, "source": "bithumb_usdt_krw_ticker_fallback",
                            "fx_source": "bithumb_usdt_krw_ticker_fallback",
                            "candle_kst": iso_kst(datetime.fromtimestamp(dt_ms / 1000.0, KST)) if dt_ms else None,
                            "candle_ts_ms": dt_ms or None, "candle_end_kst": None,
                            "fx_ref_ms": ref, "fx_recv_ms": recv2,
                            "fx_candle_start_ms": None, "fx_candle_end_ms": None,
                            "fx_grace_ok": grace_ok,
                            "fx_status": FX_FINAL if grace_ok else FX_PENDING_HOLD,
                            "fallback": True,
                            "fx_evidence": {"api": "bithumb /public/ticker/USDT_KRW", "upbit_error": upbit_error,
                                            "date": dt_ms, "closing_price": v}}
            except Exception as e:  # noqa: BLE001
                upbit_error = f"{upbit_error} | bithumb: {type(e).__name__}: {e}"
        return None

    def fx_prior_close(self, ref_ms: int | None = None, recv_ms: int | None = None,
                       now: datetime | None = None) -> dict | None:
        """'앞선 분봉'을 업비트 기록에서 다시 조회해 환율 메타를 만든다 (2026-12-30 12:51 KST · 매매원칙 3-4).

        - 원래 분봉(기준시각 직전 완료 1분봉, end == floor(ref_ms, 분))을 60초 안에 받지 못했을 때
          매매 체결 환산과 평가(5개 모두 미수신)에 쓰는 확정값.
        - 앞선 분봉 = 원래 분봉보다 먼저 끝난 업비트 KRW-USDT 1분봉 가운데 가장 최근 것.
          각자 마지막으로 받은 값(로컬 캐시·직전 FINAL)이 아니라 업비트 기록(/v1/candles/minutes/1)을
          기준으로 매번 조회한다. 받는 기한은 없다(recv_ms 가 ref_ms 보다 한참 늦어도 그대로 쓴다).
        - 원래 분봉·뒤에 나온 분봉(09:00~09:01 등)·평가 5분 예외 분봉은 고르지 않는다.
        - 응답이 왔는데 앞선 봉이 첫 페이지에 없으면 `to` 로 최대 FX_PRIOR_MAX_PAGES 페이지까지 거슬러 찾는다.
        - 업비트 호출이 '예외'로 실패(장애 증빙)한 경우에만 빗썸 USDT_KRW 티커로 대체하고 증빙을 남긴다
          (기존 '업비트 장애 증빙 시 빗썸' 규칙 그대로, fallback=True · fx_candle_slot=prior_bithumb_fallback).
        - 앞선 분봉을 끝내 찾지 못하면 None(호출 측이 다음 회차에 다시 시도한다 — 기한 없음).
        """
        ref = int(ref_ms) if ref_ms is not None else ts_ms(now if now is not None else datetime.now(KST))
        recv = int(recv_ms) if recv_ms is not None else int(time.time() * 1000)
        upbit_error = None
        rows_all: list[dict] = []
        try:
            to_param: str | None = None
            for _page in range(FX_PRIOR_MAX_PAGES):
                params: dict[str, Any] = {"market": "KRW-USDT", "count": FX_PRIOR_FETCH_COUNT}
                if to_param is not None:
                    params["to"] = to_param
                rows = self._get(f"{self.upbit}/v1/candles/minutes/1", params, timeout=10, retries=2)
                if not isinstance(rows, list) or not rows:
                    break
                rows_all.extend(rows)
                fx = build_prior_fx(rows_all, ref, recv)
                if fx is not None:
                    return fx
                parsed = [c for c in (_parse_candle_row(r) for r in rows) if c is not None]
                if not parsed:
                    break
                earliest = min(c["start_ms"] for c in parsed)
                # 가장 이른 봉의 시작 시각을 to 로 넘겨 그보다 앞선 봉 목록을 이어 받는다(중복은 선택에서 무해).
                to_param = iso_kst(datetime.fromtimestamp(earliest / 1000.0, KST))
        except Exception as e:  # noqa: BLE001
            upbit_error = f"{type(e).__name__}: {e}"
        # 업비트 '장애(예외)' 증빙이 있을 때만 빗썸 USDT_KRW 티커 폴백 (기존 규칙 그대로)
        if upbit_error:
            try:
                d = self._get(f"{self.bithumb}/public/ticker/USDT_KRW", timeout=10, retries=2)
                recv2 = int(recv_ms) if recv_ms is not None else int(time.time() * 1000)
                data = (d or {}).get("data") or {}
                v = float(data.get("closing_price") or 0)
                if v > 0:
                    dt_ms = int(data.get("date") or 0)
                    bucket = fx_expected_bucket_end_ms(ref)
                    return {"fx_krw": v, "source": "bithumb_usdt_krw_ticker_fallback",
                            "fx_source": "bithumb_usdt_krw_ticker_fallback",
                            "candle_kst": iso_kst(datetime.fromtimestamp(dt_ms / 1000.0, KST)) if dt_ms else None,
                            "candle_ts_ms": dt_ms or None, "candle_end_kst": None,
                            "fx_ref_ms": ref, "fx_recv_ms": recv2,
                            "fx_candle_start_ms": None, "fx_candle_end_ms": None,
                            "fx_primary_candle_start_ms": bucket - 60_000,
                            "fx_primary_candle_end_ms": bucket,
                            "fx_candle_slot": FX_PRIOR_SLOT_BITHUMB,
                            "fx_candle_offset_min": None,
                            "fx_eval_exception_used": False, "fx_prior_fallback_used": True,
                            "fx_hold_deadline_ms": None, "fx_grace_ok": False,
                            "fx_status": FX_FINAL, "fallback": True,
                            "fx_evidence": {"api": "bithumb /public/ticker/USDT_KRW",
                                            "upbit_error": upbit_error,
                                            "date": dt_ms, "closing_price": v,
                                            "fx_prior_fallback_used": True,
                                            "fx_prior_no_deadline": True,
                                            "rule": "업비트 장애 증빙 시 빗썸 폴백(기존 규칙) · 앞선 분봉에도 받는 기한 없음"}}
            except Exception as e:  # noqa: BLE001
                upbit_error = f"{upbit_error} | bithumb: {type(e).__name__}: {e}"
        return None

    def fx_eval_candles(self, ref_ms: int, recv_ms: int | None = None) -> tuple[dict | None, list[dict], str | None]:
        """평가 5분 예외용 1분봉 후보 조회. (최선 유효 후보 메타, 전체 후보 진단 목록, 오류).

        업비트 KRW-USDT 1분봉 최근 10개를 받아 k=0(원래 분봉)·k=1..5(이어지는 분봉)의 수신 가능 여부를
        판정한다. 업비트 호출 예외면 (None, [], 오류문자열)을 돌려주고 보류를 유지한다.
        """
        recv = int(time.time() * 1000) if recv_ms is None else int(recv_ms)
        try:
            rows = self._get(f"{self.upbit}/v1/candles/minutes/1", {"market": "KRW-USDT", "count": 10},
                             timeout=10, retries=2)
        except Exception as e:  # noqa: BLE001
            return None, [], f"{type(e).__name__}: {e}"
        desc = describe_eval_fx_candidates(rows, ref_ms, recv)
        best = build_eval_fx(rows, ref_ms, recv)
        return best, desc, None

    # ------------------------------------------------------------------
    # 호가 Quote (실제 호가 스냅샷) — Upbit / OKX
    # ------------------------------------------------------------------
    def upbit_quotes(self, markets: list[str], recv_ms: int | None = None) -> dict[str, dict]:
        """Upbit 호가 → {market: quote}. asks=매도호가, bids=매수호가."""
        out: dict[str, dict] = {}
        if not markets:
            return out
        rows = self._get(f"{self.upbit}/v1/orderbook", {"markets": ",".join(markets)}, timeout=15)
        recv = int(time.time() * 1000) if recv_ms is None else int(recv_ms)
        for r in rows:
            units = r.get("orderbook_units") or []
            asks = [[float(u["ask_price"]), float(u["ask_size"])] for u in units]
            bids = [[float(u["bid_price"]), float(u["bid_size"])] for u in units]
            out[r["market"]] = make_quote("upbit", r["market"], "spot", asks, bids,
                                          int(r.get("timestamp") or recv), recv, seq=int(r.get("timestamp") or 0))
        return out

    # ------------------------------------------------------------------
    # 코인원 공개 API (전략 v1.5 — 코인원 KRW 현물 0% 스마트 라우팅) — 공개 시세만
    # ------------------------------------------------------------------
    def coinone_orderbook(self, symbol: str, recv_ms: int | None = None) -> dict | None:
        """코인원 현물 오더북 → 표준 quote (venue="coinone").

        GET {coinone}/public/v2/orderbook/KRW/{SYM} — symbol 은 'BTC' · 'KRW-BTC' 둘 다 받는다.
        실패(미상장·오류·빈 호가·네트워크 오류)면 None — 가격을 지어내지 않는다.
        """
        sym = str(symbol).split("-")[-1].upper()
        if not sym:
            return None
        try:
            d = self._get(f"{self.coinone}/public/v2/orderbook/KRW/{sym}", timeout=10, retries=2)
        except Exception:  # noqa: BLE001
            return None
        recv = int(time.time() * 1000) if recv_ms is None else int(recv_ms)
        return parse_coinone_orderbook(d, sym, recv)

    def coinone_ticker(self, symbol: str, recv_ms: int | None = None) -> dict | None:
        """코인원 현물 티커 → {market, symbol, last, quote_volume(24h KRW), ...}.

        GET {coinone}/public/v2/ticker_new/KRW/{SYM} — symbol 은 'BTC' · 'KRW-BTC' 둘 다 받는다.
        실패면 None.
        """
        sym = str(symbol).split("-")[-1].upper()
        if not sym:
            return None
        try:
            d = self._get(f"{self.coinone}/public/v2/ticker_new/KRW/{sym}", timeout=10, retries=2)
        except Exception:  # noqa: BLE001
            return None
        recv = int(time.time() * 1000) if recv_ms is None else int(recv_ms)
        return parse_coinone_ticker(d, sym, recv)

    def okx_ct_val(self, inst_id: str) -> float | None:
        """OKX instruments 에서 스왑 instId 의 ctVal(계약 1장 = 코인 수)을 확인한다.

        실패하거나 종목이 없거나 ctVal<=0 이면 None — 신규 진입은 이때 차단된다(감사 피드백 1번).
        """
        try:
            swaps = self.okx_swaps()
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(swaps, dict):
            return None
        for v in swaps.values():
            if str(v.get("inst_id")) == inst_id:
                try:
                    ct = float(v.get("ct_val") or 0)
                except (TypeError, ValueError):
                    return None
                return ct if ct > 0 else None
        return None

    def okx_quote(self, inst_id: str, recv_ms: int | None = None, depth: int = 20,
                  ct_val: float | None = None) -> dict | None:
        """OKX 무기한선물 호가(books) → quote.

        OKX books 의 잔량은 **계약 수**이므로, 매수·매도 호가 잔량에 해당 종목의 **ctVal을 곱해
        코인 수로 변환**해 넘긴다(QuoteBook.walk·깊이 점검·청산 모두 같은 코인 수 단위 — 감사 피드백 1번).
        - ctVal 은 OKX instruments(okx_swaps, 5분 캐시) 에서 먼저 확인한다.
        - API 에서 ctVal 을 확인할 수 없으면, 인자로 받은 ct_val(보유 포지션에 저장된 값 — 청산 경로)을 쓴다.
        - 둘 다 없으면 None 을 돌려준다 → 신규 진입 불가(CTVAL_UNAVAILABLE), 청산은 저장값으로만 가능.
        - quote 에 ct_val·ct_val_source·raw_size_unit=contracts·size_unit=coin 을 남긴다.
        """
        ct: float | None = None
        ct_src: str | None = None
        api_ct = self.okx_ct_val(inst_id)
        if api_ct is not None and api_ct > 0:
            ct, ct_src = float(api_ct), "okx_instruments"
        elif ct_val is not None:
            try:
                fb = float(ct_val)
            except (TypeError, ValueError):
                fb = 0.0
            if fb > 0:
                ct, ct_src = fb, "position_stored_ct_val"
        if ct is None or ct <= 0:
            return None
        try:
            rows = self._okx("/api/v5/market/books", {"instId": inst_id, "sz": str(depth)}, timeout=10)
        except Exception:  # noqa: BLE001
            return None
        if not rows:
            return None
        x = rows[0]
        recv = int(time.time() * 1000) if recv_ms is None else int(recv_ms)
        # 잔량(계약 수) × ctVal = 코인 수
        asks = [[float(a[0]), float(a[1]) * ct] for a in (x.get("asks") or [])]
        bids = [[float(b[0]), float(b[1]) * ct] for b in (x.get("bids") or [])]
        q = make_quote("okx", inst_id, "swap", asks, bids, int(x.get("ts") or recv), recv,
                       seq=x.get("seqId"))
        q["ct_val"] = ct
        q["ct_val_source"] = ct_src
        q["raw_size_unit"] = "contracts"
        q["size_unit"] = "coin"
        return q
