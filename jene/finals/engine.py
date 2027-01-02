#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jene 본선 엔진 f2.0.0 — 투자 아레나 본선 라운드 (PAPER ONLY · 공개 API 전용)

예비 라운드(jene/engine.py v1.3.2, 142회차)와 코드·원장·상태를 완전히 분리한 본선 전용 엔진이다.
예비 파일은 한 줄도 수정·삭제하지 않는다(신호 계산의 검증된 순수 함수만 읽기 전용으로 import).

실행 예
    python3 jene/finals/engine.py                  # 지금 시각에 해당하는 라운드 1회 사이클
    python3 jene/finals/engine.py --round 1        # 라운드 번호 고정
    python3 jene/finals/engine.py --scan-only      # 후보 스캔만 출력 (원장·상태 미변경)
    python3 jene/finals/engine.py --dry-run        # 파일 저장 없이 결과 미리보기
    python3 jene/finals/engine.py --as-of "2027-01-03T09:00:00+09:00"   # 시각 지정(시험용)
    python3 jene/finals/engine.py --state-dir /tmp/x                    # 다른 폴더로 출력(시험용)

라운드 생애주기
    PRE_START : 시작 시각 전 → 아무 파일도 만들지 않는다 (빈 장부 사전 제출 금지).
    ACTIVE    : 시작 시각 ≥ → 첫 실행에 원장 생성: 500만원 전액 현금(업비트 KRW) 입금 줄 + START 스냅샷.
                매 실행마다 환율·시세·호가 조회 → 전송 도착 정산 → 선물(펀딩·강제청산·손절/익절) →
                현물(손절·익절·트레일링) → 후보 스캔(깊이·스프레드·쿨다운) → 신규 진입(현물·선물)
                → 매시 정각·07:30 스케줄 스냅샷 → 저장.
    ENDED     : 종료 시각(09:00) 이후 → 거래 없이 END 스냅샷만 남기고 상태 종료.
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import math
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

try:  # 같은 라운드 폴더에서 run_cycle 이 겹쳐 실행되지 않도록 배타 잠금(감사 2c)
    import fcntl
except ImportError:  # pragma: no cover - Windows 호환
    fcntl = None

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from core import (  # noqa: E402
    KST, Reject, QuoteBook, Ledger, Book, new_book_state, VENUES, iso_kst, to_kst, ts_ms, floor_step,
    atomic_write_json, atomic_write_text, ENTRY_MAX_AGE_MS, snapshot_equity, snapshot_exit_cost,
    snap_valuation_kwargs,
    FX_GRACE_MS, FX_FINAL, FX_PROVISIONAL, FX_PENDING_HOLD, FX_CARRY_LAST_FINAL,
    FX_EVAL_FALLBACK_CANDLES, FX_EVAL_WINDOW_MS, FX_EVAL_POLICY, FX_META_KEYS, fx_eval_window_end_ms,
    FX_PRIOR_POLICY, FX_PRIOR_SLOTS, FX_PLACEHOLDER_SLOT, FX_TRADE_SETTLEMENT, trade_fx_krw_exposure,
    is_prior_fx, resolve_withdrawal_fee, set_clock as set_core_clock, clock_ms as core_clock_ms,
    get_clock as get_core_clock, clock_injected as core_clock_injected, _trade_fx_fields,
    VALUATION_STATUS_PROVISIONAL_MARK_HOLD,
)
import strategy as st  # noqa: E402
from market import FinalsMarket  # noqa: E402

prelim = st.prelim
DEFAULT_CONFIG = HERE / "config.json"
DEFAULT_ROUNDS_DIR = HERE / "rounds"
EQUITY_HEADER = ["ts_kst", "equity_krw", "cash_krw", "invested_krw", "cum_return_pct", "drawdown_pct",
                 "mdd_pct", "positions", "perp_positions", "fx_krw", "btc_regime", "note"]


# --------------------------------------------------------------------------
# 주문 시점 시계 · 진입 안전 가드 (2026-12-30 감사 피드백 1~2번 보완)
# --------------------------------------------------------------------------
_ORDER_CLOCK = None      # 시험 주입용 callable () -> 시각 ms. None 이면 now + 실제 경과(monotonic) 시계.


def set_order_clock(fn=None) -> None:
    """주문 시점 시계를 주입한다(None 이면 now + monotonic 경과 시계로 돌림).

    시험에서 실행 시작 40초 뒤 주문 같은 상황을 만들 때 쓴다: set_order_clock(lambda: ts_ms(T0)+40_000).
    """
    global _ORDER_CLOCK
    _ORDER_CLOCK = fn


def _make_order_clock(now: datetime):
    """주문 시점의 실제 시각(ms)을 돌려주는 시계를 만든다.

    - `set_order_clock` 이 주입되면 그 시계를 쓴다(결정론적 시험).
    - core 시계가 주입됐으면 그것을 쓴다.
    - 그 밖에는 **주문하는 그 순간의 실제 벽시계** `int(time.time() * 1000)` 를 그대로 읽는다.
      회차 시작 시각(now)이나 캐시된 값으로 계산하지 않는다 — 예전에는 회차 시작 기준 + monotonic 경과를 써서
      실제 벽시계보다 몇 ms 뒤처져 방금 받은 호가가 QUOTE_TIMESTAMP_IN_FUTURE 로 거절됐다(감사 5번).
    """
    def _clk() -> int:
        if _ORDER_CLOCK is not None:
            return int(_ORDER_CLOCK())
        if core_clock_injected():
            return int(core_clock_ms())
        return int(time.time() * 1000)

    return _clk


def _trigger_kst(res: dict) -> str:
    """1분봉 트리거 결과에서 KST 시각 문자열을 꺼낸다.

    현물 evaluate_intrabar 는 trigger_kst(문자열)를, 선물 evaluate_perp_intrabar 는 trigger_ms(ms)만 돌려준다.
    선물 결과에 trigger_kst 가 없어서 생긴 KeyError: 'trigger_kst' 를 없앤다(감사 1번).
    """
    if res.get("trigger_kst"):
        return str(res["trigger_kst"])
    ms = res.get("trigger_ms")
    if ms is None:
        return ""
    return iso_kst(datetime.fromtimestamp(int(ms) / 1000.0, KST))


def _okx_quote_safe(md, inst: str, ct_val: float | None = None, book: Book | None = None,
                    now: datetime | None = None):
    """OKX 호가 조회 — 한 종목이 예외로 실패해도 그 종목만 건너뛰게 예외를 잠고 사유를 적는다(감사 2b)."""
    try:
        return _okx_quote(md, inst, ct_val=ct_val)
    except Exception as e:  # noqa: BLE001
        if book is not None and now is not None:
            _event(book, now, "QUOTE_FETCH_FAILED",
                   f"{inst} OKX 호가 조회 실패 — 이 종목만 건너뜀(가격을 지어내지 않음): {type(e).__name__}: {e}")
        return None


def _upbit_quotes_safe(md, markets: list[str], book: Book | None = None, now: datetime | None = None) -> dict:
    """업비트 호가 조회 — 일괄 조회가 예외로 실패하면 종목별로 다시 조회하고, 실패한 종목만 건너뛴다(감사 2b)."""
    markets = [m for m in (markets or []) if m]
    if not markets:
        return {}
    try:
        return dict(md.upbit_quotes(markets) or {})
    except Exception as e:  # noqa: BLE001
        if book is not None and now is not None:
            _event(book, now, "QUOTE_FETCH_FAILED",
                   f"업비트 호가 일괄 조회 실패 — 종목별로 다시 조회: {type(e).__name__}: {e}")
    out: dict = {}
    for m in markets:
        try:
            out.update(md.upbit_quotes([m]) or {})
        except Exception as e2:  # noqa: BLE001
            if book is not None and now is not None:
                _event(book, now, "QUOTE_FETCH_FAILED",
                       f"{m} 호가 조회 실패 — 이 종목만 건너뜀(가격을 지어내지 않음): {type(e2).__name__}: {e2}")
    return out


def _coinone_quote_safe(md, market: str, book: Book | None = None, now: datetime | None = None):
    """코인원 KRW 현물 호가 조회(전략 v1.5) — 실패한 종목만 건너뛴다(가격을 지어내지 않음).

    quote 는 venue="coinone" · symbol="KRW-{SYM}" · asks/bids/ts_ms/recv_ms/quote_id 를 가진 표준 스키마.
    어댑터에 coinone_orderbook 이 없는 가짜 시세(기존 단위시험)에서는 None — 라우팅은 업비트로 폴백한다.
    """
    fn = getattr(md, "coinone_orderbook", None)
    if fn is None:
        return None
    try:
        q = fn(market)
    except Exception as e:  # noqa: BLE001
        if book is not None and now is not None:
            _event(book, now, "QUOTE_FETCH_FAILED",
                   f"{market} 코인원 호가 조회 실패 — 이 종목만 건너뜀(가격을 지어내지 않음): {type(e).__name__}: {e}")
        return None
    if isinstance(q, dict) and q.get("asks") and q.get("bids"):
        return q
    return None


def _coinone_ticker_safe(md, market: str):
    """코인원 KRW 현물 티커(24h 거래대금 quote_volume) — 실패 시 None."""
    fn = getattr(md, "coinone_ticker", None)
    if fn is None:
        return None
    try:
        t = fn(market)
    except Exception:  # noqa: BLE001
        return None
    return t if isinstance(t, dict) else None


# --------------------------------------------------------------------------
# 2027-01-02 07:45 KST 주최자 확정 규칙 — 호가 누락 0원 평가 방지 안전장치
#   1) 보유 현물 호가 조회 실패 시 짧은 재시도(2~3회) → 웹 시세(티커) 대체로 최대한 산출
#   2) 그래도 못 읽은 코인은 0원으로 확정하지 않고 그 시각 평가금액을 확정 보류(PROVISIONAL_MARK_HOLD)
#   3) 주최자 보고 6항목(거래소·코인·수량·시각·실패 이유·마지막 호가와 그 시각)을 남긴다
#   4) 주최자 회신은 원장에 '주최자 회신' 항목으로 적는다(수동 기록: type=organizer_reply)
# --------------------------------------------------------------------------
MARK_RETRY_ATTEMPTS = 3
MARK_RETRY_BACKOFF_S = 0.2
MARK_TICKER_FALLBACK_ATTEMPTS = 2


def _mark_guard_ctx(book: Book | None) -> dict:
    """이번 회차의 참고 호가(직전 확인 호가)·실패 사유·중복 알림 방지 상태."""
    if book is None:
        return {"reference_marks": {}, "mark_failures": {}, "alerted": set()}
    ctx = getattr(book, "valuation_context", None)
    if not isinstance(ctx, dict):
        ctx = {}
        book.valuation_context = ctx
    ctx.setdefault("reference_marks", {})
    ctx.setdefault("mark_failures", {})
    ctx.setdefault("alerted", set())
    return ctx


def _mark_guard_init(book: Book, state: dict, now: datetime) -> dict:
    """회차 시작: 지난 회차까지 마지막으로 읽은 호가(state.last_marks)를 참고 호가로 올린다."""
    lm = state.get("last_marks")
    if not isinstance(lm, dict):
        lm = {}
        state["last_marks"] = lm
    ctx = {"reference_marks": copy.deepcopy(lm), "mark_failures": {}, "alerted": set(), "now": now}
    book.valuation_context = ctx
    return ctx


def _record_mark_ok(book: Book | None, state: dict | None, venue: str, coin: str, price: float,
                    source: str, now: datetime) -> None:
    """실제로 읽은 호가·시세를 참고 호가(마지막 확인 호가)로 기록하고 실패 사유를 지운다."""
    px = float(price)
    if not (px > 0):
        return
    entry = {"price": px, "source": source, "ts_ms": ts_ms(now), "ts_kst": iso_kst(now)}
    ctx = _mark_guard_ctx(book)
    ctx["reference_marks"][f"{venue}:{coin}"] = entry
    ctx["mark_failures"].pop(f"{venue}:{coin}", None)
    if state is not None:
        state.setdefault("last_marks", {})[f"{venue}:{coin}"] = entry


def _record_mark_fail(book: Book | None, state: dict | None, venue: str, coin: str, reason: str | None,
                      attempts: int | None = None) -> None:
    """호가를 끝내 못 읽은 종목 — 실패 이유를 남기고 직전 확인 호가를 참고값 전용으로 보존한다."""
    key = f"{venue}:{coin}"
    ctx = _mark_guard_ctx(book)
    ref = ctx["reference_marks"].get(key)
    if ref is None and state is not None:
        ref = (state.get("last_marks") or {}).get(key)
    prev = ctx["mark_failures"].get(key) or {}
    if prev.get("reason") and (not reason or reason == "SPOT_QUOTE_AND_TICKER_UNAVAILABLE"):
        # 이미 상세 실패 사유(재시도·티커 대체 실패)가 있으면 일반 사유로 덮어쓰지 않는다.
        reason = prev.get("reason")
        if attempts is None:
            attempts = prev.get("attempts")
    ctx["mark_failures"][key] = {"reason": reason or "MARK_NOT_AVAILABLE", "attempts": attempts,
                                 "last_mark": copy.deepcopy(ref) if ref else None}
    if ref is not None:
        ctx["reference_marks"].setdefault(key, ref)


def _spot_mark_with_retry(md, venue: str, market: str, book: Book | None = None,
                          now: datetime | None = None, attempts: int = MARK_RETRY_ATTEMPTS,
                          backoff_s: float = MARK_RETRY_BACKOFF_S, ticker_hint: float | None = None,
                          sleep=None) -> dict:
    """보유 현물 평가용 시세 — 호가 조회를 짧게 재시도(기본 3회, 지수 백오프)하고
    그래도 못 읽으면 웹 시세(티커 마지막 체결가)로 대체한다. 끝까지 못 읽으면 price=None + 실패 이유.

    반환: {"price": float|None, "source": str|None, "quote": quote|None, "reason": str|None, "attempts": int}
    """
    _sleep = time.sleep if sleep is None else sleep
    last_reason: str | None = None
    used = 0
    n_try = max(1, int(attempts or 1))
    for i in range(n_try):
        used += 1
        try:
            if venue == "coinone":
                fn = getattr(md, "coinone_orderbook", None)
                q = fn(market) if fn is not None else None
            else:
                q = (md.upbit_quotes([market]) or {}).get(market)
            if isinstance(q, dict) and q.get("bids"):
                return {"price": float(q["bids"][0][0]), "source": f"{venue}_orderbook", "quote": q,
                        "reason": None, "attempts": used}
            last_reason = "EMPTY_ORDERBOOK"
        except Exception as e:  # noqa: BLE001
            last_reason = f"{type(e).__name__}: {e}"
        if i < n_try - 1:
            try:
                _sleep(float(backoff_s) * (2 ** i))
            except Exception:  # noqa: BLE001
                pass
    # 웹 시세 대체 — 이미 읽어 둔 티커가 있으면 그것을, 없으면 티커를 다시 조회한다(짧은 재시도)
    for i in range(MARK_TICKER_FALLBACK_ATTEMPTS):
        used += 1
        try:
            if ticker_hint is not None and float(ticker_hint) > 0:
                px = float(ticker_hint)
            elif venue == "coinone":
                fn = getattr(md, "coinone_ticker", None)
                t = fn(market) if fn is not None else None
                px = float(t.get("last") or 0.0) if isinstance(t, dict) else 0.0
            else:
                t = (md.tickers([market]) or {}).get(market)
                px = float(t.get("trade_price") or 0.0) if isinstance(t, dict) else 0.0
            if px > 0:
                return {"price": px, "source": f"{venue}_ticker_fallback", "quote": None,
                        "reason": None, "attempts": used}
            last_reason = ((last_reason + " | ") if last_reason else "") + "TICKER_FALLBACK_EMPTY"
        except Exception as e:  # noqa: BLE001
            last_reason = ((last_reason + " | ") if last_reason else "") + f"TICKER_FALLBACK_FAILED: {type(e).__name__}: {e}"
        if i < MARK_TICKER_FALLBACK_ATTEMPTS - 1:
            try:
                _sleep(float(backoff_s))
            except Exception:  # noqa: BLE001
                pass
    return {"price": None, "source": None, "quote": None,
            "reason": last_reason or "MARK_NOT_AVAILABLE", "attempts": used}


def _emit_missing_mark_alerts(book: Book, state: dict, now: datetime, marks: dict, fx_info) -> list[dict]:
    """호가 누락으로 확정 보류된 보유 현물이 있으면 주최자 보고 6항목을 원장 event·stderr·상태에 남긴다."""
    val = book.valuation(marks, fx_info, now=now)
    missing = val.get("missing_marks") or []
    state["mark_holds"] = [dict(mm) for mm in missing]
    if not missing:
        return []
    ctx = _mark_guard_ctx(book)
    alerted = ctx.setdefault("alerted", set())
    for mm in missing:
        key = f"{mm.get('venue')}:{mm.get('coin')}"
        if key in alerted:
            continue
        alerted.add(key)
        _event(book, now, "MARK_MISSING_HOLD",
               f"보유 현물 {mm.get('venue')} {mm.get('coin')} {mm.get('qty')}개 시세 누락({mm.get('reason')}) — "
               f"0원으로 확정하지 않고 평가 보류({VALUATION_STATUS_PROVISIONAL_MARK_HOLD}). 주최자 보고 6항목: "
               f"거래소 {mm.get('venue')} · 코인 {mm.get('coin')} · 수량 {mm.get('qty')} · 시각 {mm.get('ts_kst')} · "
               f"실패 이유 {mm.get('reason')} · 마지막 호가 {mm.get('last_mark')} ({mm.get('last_mark_ts_kst')})",
               **{k: mm.get(k) for k in ("venue", "coin", "qty", "ts_kst", "ts_ms", "reason", "last_mark",
                                         "last_mark_ts_kst", "last_mark_ts_ms", "last_mark_source", "attempts")})
        print(f"[WARN][MARK_MISSING_HOLD] 거래소={mm.get('venue')} 코인={mm.get('coin')} 수량={mm.get('qty')} "
              f"시각={mm.get('ts_kst')} 실패이유={mm.get('reason')} "
              f"마지막호가={mm.get('last_mark')} ({mm.get('last_mark_ts_kst')}) — 확정 보류", file=sys.stderr)
    return missing


def _entry_guard_ok(cfg: dict, kind: str) -> tuple[bool, str]:
    """신규 진입 안전 가드. config.entry_guards 가 없거나 false 면 해당 신규 진입을 끈다(보수적 기본값).

    - kind='spot' : quote_5s_order_time_verified (피드백 2번 — 주문 시점 5초 확인 검증)
    - kind='perp' : 위 + perp_ctval_unit_verified (피드백 1번 — ctVal 코인 수 단위 검증)
    이번 수정·시험(5종)을 통과한 최종 커밋은 config 에서 둘 다 true 로 정상 가동한다.
    """
    g = cfg.get("entry_guards") or {}
    if not bool(g.get("quote_5s_order_time_verified", False)):
        return False, "QUOTE_5S_ORDER_TIME_UNVERIFIED"
    if kind == "perp" and not bool(g.get("perp_ctval_unit_verified", False)):
        return False, "PERP_CTVAL_UNIT_UNVERIFIED"
    return True, "OK"


def _okx_quote(md, inst: str, ct_val: float | None = None):
    """OKX 호가 조회. 청산 등에서는 포지션에 저장된 ct_val 폴백을 넘긴다(구형 가짜 어댑터 TypeError 호환)."""
    if ct_val is not None:
        try:
            return md.okx_quote(inst, ct_val=ct_val)
        except TypeError:
            return md.okx_quote(inst)
    return md.okx_quote(inst)


# --------------------------------------------------------------------------
# 설정·경로 도우미
# --------------------------------------------------------------------------
def load_config(path: str | Path = DEFAULT_CONFIG) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def fee_rates(cfg: dict) -> dict:
    f = cfg["fees"]
    return {"upbit": float(f["upbit_krw_taker_pct"]) / 100.0,
            "bithumb": float(f["bithumb_krw_taker_pct"]) / 100.0,
            "okx": float(f["okx_usdt_swap_taker_pct"]) / 100.0,
            # 전략 v1.5: 코인원 KRW 현물 0% — config.fees.coinone_krw_taker_pct (없으면 0.0)
            "coinone": float(f.get("coinone_krw_taker_pct", 0.0)) / 100.0}


def extra_rate(cfg: dict) -> float:
    return float(cfg["fees"]["extra_cost_pct_per_side"]) / 100.0


def round_paths(cfg: dict, round_no: int, state_dir: str | Path | None = None) -> dict[str, Path]:
    base = Path(state_dir).resolve() if state_dir else (HERE / "rounds" / f"round{int(round_no)}")
    return {"dir": base, "ledger": base / "ledger.jsonl", "state": base / "state.json",
            "equity": base / "equity_curve.csv", "briefing": base / "briefing_latest.md",
            "runs": base / "runs.jsonl"}


def select_round(cfg: dict, forced: int | None, now: datetime) -> tuple[int | None, str]:
    """(라운드 번호, 단계). 단계: PRE_START / ACTIVE / ENDED."""
    rounds = cfg["rounds"]
    keys = sorted(rounds, key=lambda x: int(x))
    if forced is not None:
        r = rounds[str(int(forced))]
        if now < to_kst(r["start_kst"]):
            return int(forced), "PRE_START"
        if now < to_kst(r["end_kst"]):
            return int(forced), "ACTIVE"
        return int(forced), "ENDED"
    for k in keys:
        r = rounds[k]
        if now < to_kst(r["start_kst"]):
            return int(k), "PRE_START"
        if now < to_kst(r["end_kst"]):
            return int(k), "ACTIVE"
    return int(keys[-1]), "ENDED"


def new_state(cfg: dict, round_no: int, now: datetime) -> dict:
    r = cfg["rounds"][str(round_no)]
    start = to_kst(r["start_kst"])
    return {
        "meta": {
            "round": int(round_no), "engine_version": cfg["version"], "mode": cfg.get("mode", "PAPER_ONLY"),
            "start_kst": iso_kst(start), "end_kst": iso_kst(r["end_kst"]), "initial_krw": float(r["initial_krw"]),
            "status": "ACTIVE", "created_kst": iso_kst(now), "last_run_kst": None, "runs": 0,
            "last_hourly_kst": iso_kst(start), "last_0730_date": None, "ended_kst": None, "round_lock": None,
            "lock_peak_return_pct": None,   # v1.1 PROFIT_TRAIL 활성화 이후 누적 순청산 수익률 고점(%)
        },
        "book": new_book_state(),
        "spot_positions": [],
        "cooldowns": {},
        "last_prices": {},
        "signal_state": {},
        "last_scan": [],
        "decision_note": "",
        "stats": {"realized_krw": 0.0, "closed": 0, "wins": 0, "losses": 0},
        "last_fx": None,
        "last_final_fx": None,
        "fx_holds": [],
        "fx_trade_holds": [],
        # 펀딩 조회 실패 중 청산 등으로 정산하지 못한 구간 — 조회 복구 후 실제 정산 시각·요율로 backfill (피드백 3번)
        "pending_funding_settlements": [],
        "funding_backfill_done": [],
    }


def load_state(path: Path) -> dict | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _event(book: Book, now: datetime, event: str, detail: str, **kw) -> dict:
    return book._row("event", now, event=event, detail=detail, **kw)


def _snap(book: Book, kind: str, now: datetime, marks: dict, fx_info: dict,
          scheduled_kst: str | None = None, note: str = "", extra: dict | None = None) -> dict:
    return book.snapshot(kind, now, marks, fx_info, scheduled_kst=scheduled_kst, note=note, extra=extra)


# --------------------------------------------------------------------------
# 원장·상태 열기 (라운드 첫 실행이면 500만원 전액 현금으로 시작)
# --------------------------------------------------------------------------
def open_round(cfg: dict, round_no: int, paths: dict, now: datetime, fx_info: dict | None) -> tuple[dict, Book, Ledger]:
    ledger = Ledger(paths["ledger"]).load()
    state = load_state(paths["state"])
    if not ledger.rows:
        start = to_kst(cfg["rounds"][str(round_no)]["start_kst"])
        initial = float(cfg["rounds"][str(round_no)]["initial_krw"])
        # 원칙 6-2 순청산 평가(현물 매수호가 − 수수료 − 추가비용, 선물 청산비용 원화 차감)로 생성한다(감사 4번)
        book = Book(ledger=ledger, fee_rates=fee_rates(cfg), extra_rate=extra_rate(cfg), net_liquidation=True)
        book.deposit("upbit", "KRW", initial, start, reason="ROUND_INIT: 본선 라운드 시작 전액 현금 500만원")
        if fx_info is not None and fx_info.get("fx_status") == FX_FINAL:
            fx_meta = fx_info
        else:
            # START 스냅샷도 확정 환율이 없으면 잠정(PROVISIONAL)로 두고 유예 60초 안에 정산한다.
            # (PENDING_HOLD 로 늦게 받은 분봉이 들어와도 그 값은 증빙으로만 남기고 자리값으로 쓴다)
            note = "fx_unavailable_at_init" if fx_info is None else f"fx_status={fx_info.get('fx_status')}"
            fx_meta = provisional_fx(None, ts_ms(now), note=note)
            if fx_info is not None:
                fx_meta["fx_evidence"] = {**fx_meta.get("fx_evidence", {}),
                                           "late_fx_status": fx_info.get("fx_status"),
                                           "late_fx_recv_ms": fx_info.get("fx_recv_ms"),
                                           "late_fx_candle_end_ms": fx_info.get("fx_candle_end_ms"),
                                           "late_fx_evidence": fx_info.get("fx_evidence")}
        start_row = book.snapshot("START", start, {}, fx_meta, scheduled_kst=iso_kst(start),
                                  note=f"START 스냅샷 (초기화 실행 시각 {iso_kst(now)})",
                                  extra={"initialized_at_kst": iso_kst(now)})
        state = new_state(cfg, round_no, now)
        state["book"] = book.state
        state["last_fx"] = fx_meta if fx_meta.get("fx_krw") else None
        if fx_meta.get("fx_status") == FX_FINAL:
            _start_meta = {k: fx_meta.get(k) for k in FX_META_KEYS}
            state["last_final_fx"] = _start_meta
            state["last_eval_fx"] = _start_meta
        else:
            # START 스냅샷도 확정 환율이 없으면 잠정(PROVISIONAL)로 두고 유예 60초 안에 정산한다
            _start_ref = int(fx_meta.get("fx_ref_ms") or ts_ms(now))
            state["fx_holds"] = [{"ref_ms": _start_ref, "target_seq": int(start_row["seq"]), "kind": "START",
                                  "created_kst": iso_kst(now), "deadline_ms": fx_eval_window_end_ms(_start_ref),
                                  "fx_exception": FX_EVAL_POLICY}]
        _mark_applied(state, ledger)
        save_state(paths, state)
        return state, book, ledger
    if state is None:
        state = new_state(cfg, round_no, now)
        state["meta"]["last_run_kst"] = None
    book = Book(state["book"], ledger, fee_rates=fee_rates(cfg), extra_rate=extra_rate(cfg), net_liquidation=True)
    return state, book, ledger


def save_state(paths: dict, state: dict) -> None:
    atomic_write_json(paths["state"], state)


def _mark_applied(state: dict, ledger) -> None:
    """state 가 어느 원장 줄까지 반영됐는지 표시한다 — 원장 줄의 seq + 해시(고유 event id) (감사 2a)."""
    rows = ledger.rows if ledger is not None else []
    m = state.setdefault("meta", {})
    if rows:
        m["last_applied_seq"] = int(rows[-1].get("seq") or len(rows))
        m["last_applied_hash"] = rows[-1].get("hash")


def _install_state_persister(paths: dict, state: dict, book: Book, dry: bool) -> None:
    """원장에 줄이 append 될 때마다 그 시점의 state.json 을 원자적으로(임시파일+os.replace) 저장한다(감사 2a).

    Book 은 잔고·포지션·통계를 먼저 바꾼 뒤 원장 줄을 append 하므로, 이 후크가 저장하는 state 는
    그 줄까지 반영된 상태다. 중간에 강제 종료돼도 다음 회차 reconcile_state_with_ledger 가 이어받는다.
    """
    if dry:
        book.on_append = None
        return

    def _persist(row: dict) -> None:
        m = state.setdefault("meta", {})
        m["last_applied_seq"] = int(row.get("seq") or 0)
        m["last_applied_hash"] = row.get("hash")
        state["book"] = book.state
        save_state(paths, state)

    book.on_append = _persist


class _RoundLock:
    """같은 라운드 폴더에서 run_cycle 이 겹쳐 실행되지 않도록 비차단 배타 잠글(fcntl.flock) (감사 2c)."""

    def __init__(self, state_dir: Path):
        self.path = Path(state_dir) / ".run_cycle.lock"
        self.fd: int | None = None

    def acquire(self) -> bool:
        if fcntl is None:  # pragma: no cover
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.path), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            try:
                os.close(fd)
            except OSError:
                pass
            return False
        self.fd = fd
        return True

    def release(self) -> None:
        if self.fd is None:
            return
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.fd = None


# --------------------------------------------------------------------------
# 원장·상태 정합성 복구 (감사 2a·3e) — 강제 종료 뒤 재개
# --------------------------------------------------------------------------
def _reconcile_spot_positions(cfg: dict, state: dict, rows: list[dict]) -> None:
    """원장의 현물 체결(spot_buy/spot_sell, KRW-USDT 제외)로 보유 현물 포지션을 재구성한다.

    v1.5: venue="upbit"(기존) 뿐 아니라 venue="coinone" 현물도 (venue, market) 키로 재구성한다.
    기존 state 의 venue 키가 없는 포지션은 업비트(pos.get("venue", "upbit"))로 본다 — 1R 원장 100% 호환.
    """
    rk = cfg["risk"]
    hard = float(rk.get("hard_stop_pct", 5.0)) / 100.0
    replayed: dict[tuple, dict] = {}
    for r in rows:
        if r.get("type") != "trade":
            continue
        venue = r.get("venue")
        if venue not in ("upbit", "coinone"):
            continue
        sym = r.get("symbol") or ""
        if sym == "KRW-USDT" or r.get("coin") == "USDT":
            continue
        k = r.get("trade_kind")
        key = (venue, sym)
        if k == "spot_buy":
            coin = r.get("coin") or sym.split("-")[-1]
            fee_r = float(r.get("fee_rate") or 0.0) + float(r.get("extra_rate") or 0.0)
            px = float(r.get("price") or 0.0)
            replayed[key] = {
                "venue": venue, "market": sym, "coin": coin, "qty": float(r.get("qty") or 0.0),
                "entry_price": px, "entry_price_eff": px * (1.0 + fee_r),
                "cost_krw": float(r.get("total_cost") or 0.0), "opened_at_kst": r.get("ts_kst"),
                "peak_price": px, "stop_price": round(px * (1.0 - hard), 8),
                "tp1_done": False, "tp2_done": False, "score": r.get("score"),
                "vpd": r.get("vpd"), "wpi5": r.get("wpi5"), "vwpi5": r.get("vwpi5"),
                "vol_ratio": r.get("vol_ratio"), "chg24": r.get("chg24"), "rs_pct": r.get("rs_pct"),
                "spread_pct": r.get("spread_pct"), "book_impact_pct": r.get("book_impact_pct"),
                "regime_at_entry": r.get("regime_at_entry"), "last_price": px,
                "entry_quote_id": r.get("quote_id"),
            }
        elif k == "spot_sell":
            pos = replayed.get(key)
            if pos is None:
                continue
            qty_before = float(pos["qty"])
            sold = float(r.get("qty") or 0.0)
            frac = (sold / qty_before) if qty_before > 0 else 1.0
            pos["cost_krw"] = float(pos.get("cost_krw", 0.0)) * (1.0 - frac)
            pos["qty"] = qty_before - sold
            pos["last_price"] = float(r.get("price") or pos.get("last_price") or pos["entry_price"])
            if pos["qty"] <= max(qty_before * 1e-9, 1e-12):
                replayed.pop(key, None)
    old_by = {(p.get("venue", "upbit"), p.get("market")): p for p in (state.get("spot_positions") or [])}
    out: list[dict] = []
    for key, rp in replayed.items():
        op = old_by.get(key)
        if op is not None and abs(float(op.get("qty", 0.0)) - float(rp["qty"])) <= max(1e-12, abs(rp["qty"]) * 1e-9):
            out.append(op)   # 정상 상태 — 기존 포지션 객체(고점·손절선·tp1_done 등) 그대로 유지
        elif op is not None:
            merged = dict(op)
            merged.update({"qty": rp["qty"], "cost_krw": rp["cost_krw"], "last_price": rp["last_price"]})
            merged.setdefault("venue", rp.get("venue", "upbit"))
            out.append(merged)
        else:
            out.append(rp)
    state["spot_positions"] = out


def _reconcile_totals(rows: list[dict]) -> tuple[dict, dict]:
    """원장만으로 totals·counts 를 다시 합산한다 — 원장-only 상태(저장 전 강제 종료)를 없춘다."""
    t = {"fees_krw": 0.0, "extra_krw": 0.0, "realized_krw": 0.0, "funding_krw": 0.0,
         "fees_usdt": 0.0, "extra_usdt": 0.0, "realized_usdt": 0.0, "funding_usdt": 0.0,
         "fx_trade_krw_adjustment": 0.0}
    c = {"fills": 0, "closed": 0, "wins": 0, "losses": 0}
    for r in rows:
        ty = r.get("type")
        if ty == "trade":
            c["fills"] += 1
            tk = r.get("trade_kind")
            fx = float(r.get("fx_krw") or 0.0)
            if tk in ("spot_buy", "spot_sell"):
                t["fees_krw"] += float(r.get("fee") or 0.0)
                t["extra_krw"] += float(r.get("extra_cost") or 0.0)
            elif tk == "swap_open":
                t["fees_usdt"] += float(r.get("fee_usdt") or 0.0)
                t["extra_usdt"] += float(r.get("extra_usdt") or 0.0)
            elif tk == "swap_close":
                t["fees_usdt"] += float(r.get("fee_usdt") or 0.0)
                t["extra_usdt"] += float(r.get("extra_usdt") or 0.0)
                ru = float(r.get("realized_usdt") or 0.0)
                t["realized_usdt"] += ru
                t["realized_krw"] += ru * fx
                if r.get("closed"):
                    c["closed"] += 1
                    c["wins" if ru > 0 else "losses"] += 1
        elif ty == "liquidation":
            lost = float(r.get("lost_usdt") or 0.0)
            t["realized_usdt"] -= lost
            t["realized_krw"] -= lost * float(r.get("fx_krw") or 0.0)
            c["closed"] += 1
            c["losses"] += 1
        elif ty == "funding":
            amt = float(r.get("amount_usdt") or 0.0)
            t["funding_usdt"] += amt
            t["funding_krw"] += amt * float(r.get("fx_krw") or 0.0)
        elif ty == "fx_trade_settlement":
            adj = float(r.get("krw_adjustment") or 0.0)
            t["fx_trade_krw_adjustment"] += adj
            stn = r.get("krw_stat")
            if stn in ("realized_krw", "funding_krw"):
                t[stn] += adj
    return t, c


def _reconcile_book_balances(cfg: dict, book: Book, rows: list[dict]) -> None:
    """마지막 `balances_after` 로 거래소 잔고·전송중·선물 포지션을 원장과 일치시킨다."""
    last_bal = None
    for r in reversed(rows):
        if isinstance(r.get("balances_after"), dict):
            last_bal = r["balances_after"]
            break
    bs = book.state
    if last_bal is None:
        bs["positions"] = {}
        return
    bs["venues"] = copy.deepcopy(last_bal.get("venues") or bs.get("venues"))
    # v1.5: 구버전 원장 줄(last_bal)에는 coinone 키가 없을 수 있다 — 모든 VENUES 키를 채워 둔다(0 잔고, 동작 불변)
    for v in VENUES:
        bs["venues"].setdefault(v, {"KRW": 0.0, "USDT": 0.0, "coins": {}})
    bs["transit"] = copy.deepcopy(last_bal.get("transit") or [])
    old_pos = bs.get("positions") or {}
    opens: dict[str, dict[int, dict]] = {}
    f_fts: dict[str, list[int]] = {}
    for r in rows:
        if r.get("type") == "trade" and r.get("trade_kind") == "swap_open":
            key = f"{r.get('venue')}:{r.get('symbol')}"
            opens.setdefault(key, {})[int(r.get("order_ts_ms") or r.get("filled_at_ms") or 0)] = r
        elif r.get("type") == "funding":
            key = f"{r.get('venue')}:{r.get('symbol')}"
            f_fts.setdefault(key, []).append(int(r.get("funding_time_ms") or 0))
    new_pos: dict[str, dict] = {}
    for key, bp in (last_bal.get("positions") or {}).items():
        op = old_pos.get(key)
        opened_ms = int(bp.get("opened_ms") or 0)
        side = bp.get("side") or (op or {}).get("side") or "short"
        inst_key = key.split(":", 1)[1] if ":" in key else str(bp.get("inst_id") or (op or {}).get("inst_id") or key)
        row = None
        if op is None or int(op.get("opened_ms") or 0) != opened_ms:
            row = (opens.get(key) or {}).get(opened_ms)
        # v1.4: 슬리브 판별 — 기존 state(op.sleeve) 우선, 없으면 원장 open 줄의 sleeve/extra·reason 으로 복구한다.
        #       둘 다 없는 옛 상태(open 줄도 슬리브 표시도 없는 경우)는 알트 기본 하드스톱 −3.5% 로 떨어질 수 있다
        #       (ASSUMPTIONS_AND_GAPS §2-18 에 공개).
        sleeve = (op or {}).get("sleeve")
        if not sleeve and row is not None:
            ex_row = row.get("extra") if isinstance(row.get("extra"), dict) else {}
            sleeve = row.get("sleeve") or ex_row.get("sleeve")
            if not sleeve and row.get("reason") == "OVERHEAT_SHORT_ENTRY":
                sleeve = st.OVERHEAT_SHORT_SLEEVE
            if not sleeve and row.get("reason") == "BEAR_SHORT_ENTRY":
                sleeve = st.BEAR_SHORT_SLEEVE
        if st.is_major_inst(cfg, inst_key):
            sleeve = st.MAJOR_SLEEVE
        # v1.3·v1.4: 재구성 손절선도 슬리브별 하드 스톱 — 메이저(BTC/ETH/SOL) −5.0%, 과열 숏 −3.0%, 알트 −3.5%
        hs = float(st.hard_stop_for(cfg, inst_key, sleeve)) / 100.0
        entry = float(bp.get("entry_px_usdt") or (op or {}).get("entry_px_usdt") or 0.0)
        if op is None or int(op.get("opened_ms") or 0) != opened_ms:
            if row is not None:
                entry = float(row.get("price") or entry)
                side = row.get("position_side") or side
                op = {
                    "venue": row.get("venue") or "okx", "inst_id": row.get("symbol"),
                    "coin": row.get("coin") or str(row.get("symbol")).split("-")[0].upper(),
                    "side": side, "contracts": float(row.get("contracts") or 0.0),
                    "ct_val": float(row.get("ct_val") or 0.0), "lot_sz": 0.0, "min_sz": 0.0,
                    "size_coin": float(row.get("qty") or 0.0), "entry_px_usdt": entry,
                    "entry_px_eff_usdt": entry, "leverage": float(row.get("leverage") or 0.0),
                    "mmr": float(row.get("mmr") or 0.0), "max_lever": float(row.get("max_lever") or 0.0),
                    "lever_checked_ms": int(row.get("lever_checked_ms") or 0), "tier": row.get("tier"),
                    "margin_mode": row.get("margin_mode") or "isolated", "margin_usdt": 0.0,
                    "funding_usdt": 0.0, "last_funding_ms": opened_ms, "opened_ms": opened_ms,
                    "opened_at_kst": row.get("ts_kst"),
                    "liq_px_usdt": float(row.get("liquidation_price") or 0.0),
                    "stop_px_usdt": round(entry * (1.0 + hs), 10) if side == "short" else round(entry * (1.0 - hs), 10),
                    "extreme_px_usdt": entry, "mark_px_usdt": entry, "tp1_done": False,
                }
            else:
                inst = key.split(":", 1)[1] if ":" in key else key
                op = {
                    "venue": key.split(":", 1)[0] if ":" in key else "okx", "inst_id": inst,
                    "coin": inst.split("-")[0].upper(), "side": side,
                    "contracts": float(bp.get("contracts") or 0.0), "ct_val": float(bp.get("ct_val") or 0.0),
                    "lot_sz": 0.0, "min_sz": 0.0, "size_coin": float(bp.get("size_coin") or 0.0),
                    "entry_px_usdt": entry, "entry_px_eff_usdt": entry,
                    "leverage": float(bp.get("leverage") or 0.0), "mmr": 0.0, "max_lever": 0.0,
                    "lever_checked_ms": 0, "tier": None, "margin_mode": bp.get("margin_mode") or "isolated",
                    "margin_usdt": 0.0, "funding_usdt": 0.0, "last_funding_ms": opened_ms,
                    "opened_ms": opened_ms, "opened_at_kst": None, "liq_px_usdt": 0.0,
                    "stop_px_usdt": round(entry * (1.0 + hs), 10) if side == "short" else round(entry * (1.0 - hs), 10),
                    "extreme_px_usdt": entry, "mark_px_usdt": entry, "tp1_done": False,
                }
        else:
            op = dict(op)
        for k in ("side", "contracts", "ct_val", "size_coin", "entry_px_usdt", "margin_usdt",
                  "margin_mode", "leverage", "funding_usdt"):
            if k in bp:
                op[k] = bp[k]
        fts = [ft for ft in f_fts.get(key, []) if ft > opened_ms]
        if fts:
            op["last_funding_ms"] = max(int(op.get("last_funding_ms") or opened_ms), max(fts))
        if sleeve:
            op["sleeve"] = sleeve
        new_pos[key] = op
    bs["positions"] = new_pos


def _reconcile_mdd_state(state: dict, rows: list[dict]) -> None:
    """원장 스냅샷·fx_settlement 줄로 순위용 MDD 사슬·고점·MDD를 다시 계산한다."""
    chain: list[dict] = []
    for r in rows:
        if r.get("type") == "snapshot":
            chain.append({"seq": int(r.get("seq")), "kind": r.get("snapshot_kind"),
                          "fx_status": r.get("fx_status") or FX_FINAL,
                          "eq": float(r.get("equity_krw") or 0.0)})
        elif r.get("type") == "fx_settlement":
            tsq = int(r.get("target_seq", -1))
            pt = next((p for p in chain if p.get("seq") == tsq), None)
            if pt is None:
                continue
            if r.get("fx_status") == FX_FINAL:
                pt["eq"] = float(r.get("equity_krw") if r.get("equity_krw") is not None else pt["eq"])
                pt["fx_status"] = FX_FINAL
                pt["settled"] = True
            elif r.get("fx_status") == FX_PENDING_HOLD:
                pt["fx_status"] = FX_PENDING_HOLD
                pt["settled"] = FX_PENDING_HOLD
    cur = state["book"].get("mdd_chain")
    same = isinstance(cur, list) and len(cur) == len(chain) and all(
        int(a.get("seq") or -1) == int(b.get("seq") or -1)
        and a.get("fx_status") == b.get("fx_status")
        and abs(float(a.get("eq") or 0.0) - float(b.get("eq") or 0.0)) <= 1e-6
        for a, b in zip(cur, chain))
    if not same:
        state["book"]["mdd_chain"] = chain
        if chain:
            peak, _dd, mdd = Book._mdd_walk(chain)
            state["book"]["peak_equity_krw"] = peak
            state["book"]["mdd_pct"] = mdd
            state["book"]["last_equity_krw"] = float(chain[-1]["eq"])


def reconcile_state_with_ledger(state: dict, book: Book, ledger: Ledger, cfg: dict, now: datetime) -> bool:
    """원장(ledger.jsonl)을 기준으로 state 를 맞춘다 — 원장 줄 추가 뒤 state 저장 전에 강제 종료된 경우 복구(감사 2a·3e).

    원장이 정본이다. 잔고·포지션·현물 포지션·통계·MDD 사슬·보류 큐·펀딩 backfill 완료 키를
    원장 줄에서 다시 맞춰, 다음 회차가 같은 체결을 두 번 기록하거나 원장-상태가 어긋나지 않게 한다.
    정상 회차에서는 모든 값이 그대로라 아무 것도 바뀌지 않는다.
    """
    rows = ledger.rows if ledger is not None else []
    if not rows:
        return False
    bs = book.state
    state["book"] = bs
    _reconcile_book_balances(cfg, book, rows)
    _reconcile_spot_positions(cfg, state, rows)
    # 현물 실현 통계는 원장 realized 줄 합계와 같다
    stats = {"realized_krw": 0.0, "closed": 0, "wins": 0, "losses": 0}
    for r in rows:
        if r.get("type") == "realized":
            pnl = float(r.get("pnl_krw") or 0.0)
            stats["realized_krw"] += pnl
            if r.get("closed"):
                stats["closed"] += 1
                stats["wins" if pnl > 0 else "losses"] += 1
    state["stats"] = stats
    totals, counts = _reconcile_totals(rows)
    bs["totals"] = totals
    bs["counts"] = counts
    _reconcile_mdd_state(state, rows)
    # 이익 락·라운드 종료 상태 (v1.1 PROFIT_TRAIL 포함 — ROUND_LOCK 이벤트의 mode·peak_return_pct 로 복원)
    meta = state.setdefault("meta", {})
    rl = [r for r in rows if r.get("type") == "event" and r.get("event") == "ROUND_LOCK"]
    if rl and not meta.get("round_lock"):
        mode = rl[-1].get("mode")
        if mode in ("STOP_NEW", "PROFIT_TRAIL", "LIQUIDATED"):
            meta["round_lock"] = mode
        else:   # 구버전 원장(mode 없음) 호환
            meta["round_lock"] = "LIQUIDATED" if "전량 청산" in str(rl[-1].get("detail") or "") else "STOP_NEW"
    peaks = [float(r["peak_return_pct"]) for r in rl if r.get("peak_return_pct") is not None]
    if peaks and (meta.get("lock_peak_return_pct") is None
                  or max(peaks) > float(meta["lock_peak_return_pct"])):
        meta["lock_peak_return_pct"] = max(peaks)
    hourly = [r.get("scheduled_kst") for r in rows
              if r.get("type") == "snapshot" and r.get("snapshot_kind") == "HOURLY" and r.get("scheduled_kst")]
    if hourly:
        mx = max(hourly)
        if not meta.get("last_hourly_kst") or to_kst(mx) > to_kst(meta["last_hourly_kst"]):
            meta["last_hourly_kst"] = mx
    d0730 = [str(r.get("scheduled_kst")) for r in rows
             if r.get("type") == "snapshot" and r.get("snapshot_kind") == "DAILY_0730" and r.get("scheduled_kst")]
    if d0730:
        d = to_kst(max(d0730)).date().isoformat()
        if not meta.get("last_0730_date") or d > str(meta.get("last_0730_date")):
            meta["last_0730_date"] = d
    ends = [r for r in rows if r.get("type") == "snapshot" and r.get("snapshot_kind") == "END"]
    if ends and meta.get("status") != "ENDED":
        meta["status"] = "ENDED"
        meta["ended_kst"] = ends[-1].get("ts_kst")
    # 쿨다운(손절·회전·시간종료 매도)도 원장에서 복원
    cd_cfg = (cfg.get("risk") or {}).get("cooldowns") or {}
    cds = state.setdefault("cooldowns", {})
    for r in rows:
        if r.get("type") == "trade" and r.get("trade_kind") == "spot_sell" and r.get("ts_kst"):
            reason = r.get("reason")
            hrs = None
            if reason in ("HARD_STOP", "TRAIL_STOP"):
                hrs = float(cd_cfg.get("after_stop_hours", 24.0))
            elif reason == "SLOT_ROTATION":
                hrs = float(cd_cfg.get("after_rotation_hours", 12.0))
            elif reason == "TIME_STOP":
                hrs = float(cd_cfg.get("after_time_stop_hours", 12.0))
            if hrs:
                sym = r.get("market") or r.get("symbol")
                until = iso_kst(to_kst(r["ts_kst"]) + timedelta(hours=hrs))
                cur = cds.get(sym)
                if cur is None or to_kst(until) > to_kst(cur):
                    cds[sym] = until
    # 잠정 스냅샷 보류 큐(fx_holds): 원장의 미정산 PROVISIONAL 스냅샷과 일치시킨다
    prov_snaps: dict[int, dict] = {}
    settled_snaps: set[int] = set()
    prov_trades: dict[int, dict] = {}
    settled_trades: set[int] = set()
    for r in rows:
        ty = r.get("type")
        if ty == "snapshot" and (r.get("fx_status") or FX_FINAL) == FX_PROVISIONAL:
            prov_snaps[int(r.get("seq"))] = r
        elif ty == "fx_settlement":
            settled_snaps.add(int(r.get("target_seq", -1)))
        elif ty in ("trade", "funding", "liquidation") and (r.get("fx_status") or FX_FINAL) == FX_PROVISIONAL:
            prov_trades[int(r.get("seq"))] = r
        elif ty == FX_TRADE_SETTLEMENT:
            settled_trades.add(int(r.get("target_seq", -1)))
    old_holds = {int(h.get("target_seq")): h for h in (state.get("fx_holds") or [])}
    new_holds = []
    for seq, r in prov_snaps.items():
        if seq in settled_snaps:
            continue
        h = old_holds.get(seq)
        if h is None:
            ref = int(r.get("fx_ref_ms")) if r.get("fx_ref_ms") is not None else ts_ms(now)
            h = _hold_entry(ref, seq, r.get("snapshot_kind") or "PROVISIONAL", now,
                            note="원장 복구로 잠정 스냅샷 보류 재등록")
        new_holds.append(h)
    state["fx_holds"] = new_holds
    old_th = {int(h.get("target_seq")): h for h in (state.get("fx_trade_holds") or [])}
    new_th = []
    for seq, r in prov_trades.items():
        if seq in settled_trades:
            continue
        h = old_th.get(seq)
        if h is None:
            h = trade_hold_entry(r, now, note="원장 복구로 잠정 매매 체결 보류 재등록")
        new_th.append(h)
    state["fx_trade_holds"] = new_th
    # 펀딩 backfill 완료 키·정산된 시각도 원장에서 복원(원장-only 로 남고 두 번 정산되는 것 방지)
    done_keys: list[str] = []
    seen_keys: set[str] = set()
    rec_by_pid = {rec.get("position_id"): rec for rec in (state.get("pending_funding_settlements") or [])}
    for r in rows:
        if r.get("type") != "funding" or not r.get("funding_backfill"):
            continue
        dk = r.get("dedupe_key")
        if dk and dk not in seen_keys:
            seen_keys.add(dk)
            done_keys.append(dk)
        rec = rec_by_pid.get(r.get("position_id"))
        if rec is not None and r.get("funding_time_ms") is not None:
            stt = set(int(x) for x in (rec.get("settled_times") or []))
            stt.add(int(r["funding_time_ms"]))
            rec["settled_times"] = sorted(stt)
    state["funding_backfill_done"] = done_keys
    _mark_applied(state, ledger)
    return True


# --------------------------------------------------------------------------
# 환율 (회람 ③ — 기준시각 직전 완료 1분봉 고정, 60초 수신 유예, 직전 환율 대체 금지)
# --------------------------------------------------------------------------
def provisional_fx(state: dict | None, ref_ms: int, note: str = "FX_AWAITING_FIXED_CANDLE") -> dict:
    """고정 1분봉을 아직 받지 못했을 때의 잠정(PROVISIONAL) 환율 메타.

    fx_krw 자리값은 직전 FINAL 환율(없으면 0)을 쓰되 fx_status=PROVISIONAL 로 표시해
    절대 확정(FINAL) 값으로 쓰지 않는다. 다만 잠정 평가금액도 순위용 MDD 사슬에 포함된다
    (주최자 확정 2026-12-30 00:16 KST — 원장에는 보류 표시 fx_status=PROVISIONAL 유지).
    평가 5분 대기(PROVISIONAL)는 2026-12-30 12:51 KST 변경으로 ‘확정 전 잠정’일 뿐 보류로 남지 않는다
    (원래 분봉 → 이어지는 5개 → 앞선 분봉 순서로 반드시 FINAL 확정).
    """
    last = (state or {}).get("last_final_fx") or (state or {}).get("last_eval_fx") or {}
    fx = float(last.get("fx_krw") or 0.0)
    return {"fx_krw": fx, "source": "provisional_placeholder",
            "fx_source": "provisional_placeholder:" + str(last.get("fx_source") or "none"),
            "candle_kst": None, "candle_ts_ms": None, "candle_end_kst": None, "fallback": False,
            "fx_ref_ms": int(ref_ms), "fx_recv_ms": None,
            "fx_candle_start_ms": None, "fx_candle_end_ms": None,
            "fx_primary_candle_start_ms": (int(ref_ms) // 60_000) * 60_000 - 60_000,
            "fx_primary_candle_end_ms": (int(ref_ms) // 60_000) * 60_000,
            "fx_candle_slot": None, "fx_candle_offset_min": None, "fx_eval_exception_used": False,
            "fx_prior_fallback_used": False,
            "fx_hold_deadline_ms": fx_eval_window_end_ms(ref_ms),
            "fx_grace_ok": False, "fx_status": FX_PROVISIONAL,
            "fx_evidence": {"note": note, "placeheld_from_ref_ms": last.get("fx_ref_ms"),
                            "placeheld_fx_krw": fx if fx > 0 else None,
                            "fx_eval_policy": FX_EVAL_POLICY,
                            "fx_eval_window_end_ms": fx_eval_window_end_ms(ref_ms),
                            "eval_5min_fallback_pending": True}}


def _with_fx_slot_defaults(fx: dict | None, ref: int | None = None) -> dict | None:
    """구버전·공통시험 입력에도 분봉 슬롯·offset·평가 예외 여부 기본값을 채운다(원래 분봉=offset 0)."""
    if fx is None:
        return None
    fx = dict(fx)
    fx.setdefault("fx_candle_slot", "primary")
    fx.setdefault("fx_candle_offset_min", 0)
    fx.setdefault("fx_eval_exception_used", False)
    if fx.get("fx_ref_ms") is None and ref is not None:
        fx["fx_ref_ms"] = int(ref)
    # 앞선 분봉은 받는 기한이 없다(fx_hold_deadline_ms=None 유지) — 5분 기한을 붙이지 않는다.
    if (fx.get("fx_hold_deadline_ms") is None and fx.get("fx_ref_ms") is not None
            and not fx.get("fx_prior_fallback_used")):
        fx["fx_hold_deadline_ms"] = fx_eval_window_end_ms(fx["fx_ref_ms"])
    if fx.get("fx_source") is None:
        fx["fx_source"] = fx.get("source")
    return fx


def get_fx(md: FinalsMarket, state: dict, now: datetime, ref_ms: int | None = None) -> dict | None:
    """기준시각 직전 완료 업비트 1분봉(원래 분봉, offset 0) 환율만 반환한다(60초 유예 판정).

    반환된 fx_status 가 FINAL 이 아니면(유예 초과 PENDING_HOLD) 또는 None 이면 원래 분봉을 60초 안에
    받지 못한 것이다. 그때는 2026-12-30 11:06·12:51 KST 확정(매매원칙 3-4)에 따라:
    - 평가는 이어지는 1분봉 5개(k=1..5)를 먼저 보고, 모두 못 받으면 업비트 기록의 앞선 분봉으로 확정한다.
    - 매매 체결 환산은 60초 유예 안이면 trade_fx_for 가 잠정(PROVISIONAL·placeholder)으로 두고(매매·청산 계속),
      원래 분봉이 60초 안에 오면 그 종가로, 안 오면 기한 경과 뒤 업비트 기록의 앞선 분봉으로
      settle_fx_trade_holds 가 append-only fx_trade_settlement 정산 줄로 확정한다(2026-12-30 수정).
    """
    ref = ts_ms(now) if ref_ms is None else int(ref_ms)
    try:
        fx = md.fx_previous_close(ref_ms=ref)
    except Exception:  # noqa: BLE001
        fx = None
    fx = _with_fx_slot_defaults(fx, ref)
    if fx is not None and fx.get("fx_status") == FX_FINAL:
        state["last_final_fx"] = {k: fx.get(k) for k in FX_META_KEYS}
    return fx


def _remember_final_eval_fx(state: dict, fx_meta: dict) -> None:
    """평가가 FINAL 로 확정되면 직전 평가 환율로 기억한다.

    - last_eval_fx: 원래 분봉·평가 5분 예외·앞선 분봉 모두(평가 참고용).
    - last_final_fx: 원래 분봉(offset 0)·앞선 분봉(업비트 기록)처럼 매매 체결 환산에도 쓸 수 있는
      FINAL 만. 평가 5분 예외 분봉(k>=1)은 평가 예외를 매매에 간접 사용하지 않도록 넣지 않는다.
      (2026-12-30 12:51 KST 이후 이 값은 잠정 스냅샷의 자리값으로만 쓰이고,
       매매 체결 환산은 md.fx_prior_close 로 업비트 기록을 매번 다시 조회한다.)
    """
    meta = {k: fx_meta.get(k) for k in FX_META_KEYS}
    state["last_eval_fx"] = meta
    state["last_fx"] = meta
    if not meta.get("fx_eval_exception_used"):
        state["last_final_fx"] = meta


def _trade_ref_ms(now_ms: int) -> int:
    """매매 체결 환산의 기준시각 = 실행 시각이 속한 분의 경계(원래 분봉 종료 시각).

    예: 09:00:03 실행 → 기준시각 09:00:00(원래 분봉 08:59~09:00), 60초 유예 기한 09:01:00.
    """
    return (int(now_ms) // 60_000) * 60_000


def _provisional_trade_fx(state: dict, ref_ms: int, now_ms: int, md=None) -> dict:
    """매매 체결 60초 유예 중 잠정(PROVISIONAL) 환율 메타 (2026-12-30 주최자 수정).

    자리값은 업비트 기록의 앞선 분봉 종가를 우선 참고해 쓰고(있으면), 없으면 기존 자리값(직전 FINAL, 없으면 0)을 쓴다.
    fx_status=PROVISIONAL · fx_candle_slot=placeholder · fx_prior_fallback_used=False — 확정(FINAL)이 아니다.
    """
    prior = _prior_fx_meta(md, ref_ms, now_ms)
    prov = provisional_fx(state, ref_ms, note="trade_grace_waiting_primary_candle")
    ref_fx = float(prov.get("fx_krw") or 0.0)
    if prior is not None:
        ref_fx = float(prior["fx_krw"])
        prov["fx_krw"] = ref_fx
        prov["source"] = "provisional_placeholder:prior_upbit_reference"
        prov["fx_source"] = "provisional_placeholder:prior_upbit_reference"
    prov["fx_evidence"] = {
        "note": "trade_grace_provisional_placeholder",
        "placeholder_kind": ("prior_upbit_reference" if prior is not None else "last_final_reference"),
        "placeheld_krw": ref_fx,
        "placeheld_from_ref_ms": ((state or {}).get("last_final_fx") or {}).get("fx_ref_ms") if prior is None else None,
        "fx_grace_deadline_ms": int(ref_ms) + FX_GRACE_MS,
        "fx_primary_candle_start_ms": int(ref_ms) - 60_000,
        "fx_primary_candle_end_ms": int(ref_ms),
        "prior_reference": ({k: prior.get(k) for k in (
            "fx_krw", "fx_source", "fx_candle_slot", "fx_candle_start_ms", "fx_candle_end_ms",
            "fx_candle_offset_min")} if prior is not None else None),
        "note2": ("확정 아님 — 잠정 자리값으로만 쓰고, 60초 유예 안 원래 분봉(primary) 또는 60초 초과 뒤 "
                  "업비트 기록의 앞선 분봉(prior_upbit)으로 fx_trade_settlement 정산 줄에서 확정한다"),
        "rule": "2026-12-30 주최자 수정: 매매 체결 환율 60초 유예 잠정 처리",
    }
    prov["fx_status"] = FX_PROVISIONAL
    prov["fx_ref_ms"] = int(ref_ms)
    prov["fx_recv_ms"] = int(now_ms)
    prov["fx_candle_start_ms"] = None
    prov["fx_candle_end_ms"] = None
    prov["fx_primary_candle_start_ms"] = int(ref_ms) - 60_000
    prov["fx_primary_candle_end_ms"] = int(ref_ms)
    prov["fx_candle_slot"] = FX_PLACEHOLDER_SLOT
    prov["fx_candle_offset_min"] = 0
    prov["fx_eval_exception_used"] = False
    prov["fx_prior_fallback_used"] = False
    prov["fx_grace_ok"] = False
    prov["fx_hold_deadline_ms"] = int(ref_ms) + FX_GRACE_MS
    return prov


def trade_fx_for(state: dict, primary: dict | None, now: datetime, md=None,
                 ref_ms: int | None = None) -> tuple[dict, bool]:
    """매매 체결 환산 전용 환율 (2026-12-30 주최자 수정 — 60초 유예 잠정 처리).

    1) 이번 회차 원래 분봉(offset 0)을 FINAL 로 받았으면 그것을 쓴다.
    2) 아직 없고 60초 유예 안(now_ms <= ref_ms + 60_000)이면: 매매는 멈추지 않고 체결하되 환산금액만
       잠정(PROVISIONAL · fx_candle_slot=placeholder · fx_prior_fallback_used=false)으로 기록한다.
       자리값은 업비트 기록의 앞선 분봉 종가를 우선 참고한다(없으면 직전 FINAL 자리값).
       이 60초 안에는 앞선 분봉으로 조기 확정하지 않는다. True(매매·청산 계속)를 돌려준다.
    3) 유예 60초를 넘긴 뒤(호출 측이 옛 기준시각을 넘긴 경우)에만 업비트 기록의 앞선 분봉을 쓴다(허용).
       앞선 분봉도 얻지 못하면 자리값(PROVISIONAL)을 쓰고 False(신규 진입 보류, 보유 청산·강제청산 확인은 계속).
    매매 체결 줄에 적히는 실제 확정(FINAL)은 뒤 회차의 settle_fx_trade_holds 가 fx_trade_settlement 줄로 남긴다.
    뒤에 나온 분봉(k>=1)·평가 5분 예외 분봉은 절대 쓰지 않는다.

    기준시각(ref_ms)은 실행 시각이 속한 분의 경계(원래 분봉 종료 시각): 09:00:03 실행 → ref 09:00:00, 기한 09:01:00.
    """
    now_ms = ts_ms(now)
    if (primary is not None and primary.get("fx_status") == FX_FINAL
            and not primary.get("fx_eval_exception_used") and not primary.get("fx_prior_fallback_used")):
        fx = _with_fx_slot_defaults(primary, now_ms)
        return fx, True
    ref = _trade_ref_ms(now_ms) if ref_ms is None else int(ref_ms)
    if now_ms <= ref + FX_GRACE_MS:
        # 60초 유예 진행 중 + 원래 분봉 미확보 → 매매는 계속, 환산만 잠정. 앞선 분봉으로 조기 확정 금지.
        return _provisional_trade_fx(state, ref, now_ms, md=md), True
    # 유예 60초 경과 — 그때 비로소 업비트 기록의 앞선 분봉으로 확정한다.
    prior = _prior_fx_meta(md, ref, now_ms)
    if prior is not None:
        return _with_fx_slot_defaults(prior, ref), True
    prov = _provisional_trade_fx(state, ref, now_ms, md=None)
    prov["fx_evidence"]["note"] = "trade_grace_expired_no_prior"
    return prov, False


def _prior_fx_meta(md, ref_ms: int, recv_ms: int) -> dict | None:
    """업비트 기록의 앞선 분봉 조회(2026-12-30 12:51 KST). md에 fx_prior_close 가 없으면 None."""
    if md is None or not hasattr(md, "fx_prior_close"):
        return None
    try:
        fx = md.fx_prior_close(ref_ms=int(ref_ms), recv_ms=int(recv_ms))
    except Exception:  # noqa: BLE001
        return None
    return fx if (isinstance(fx, dict) and fx.get("fx_krw")) else None


def fx_for_boundary(md, fx_info: dict | None, boundary: datetime, now: datetime,
                    state: dict | None = None) -> tuple[dict | None, str, int]:
    """예정 평가시각(boundary) 직전 고정 1분봉을 우선 적용한다 (회람 ③ · 감사 보완 2항).

    - lag = now - boundary 가 FX_GRACE_MS(60초) 이내면: 경계 시각을 기준시각(ref_ms)으로
      업비트 KRW-USDT 1분봉을 조회해 그 직전 완료 봉(예: 10:00 → 09:59~10:00)을 고정한다.
      수신시각이 경계 + 60초 이내이므로 FINAL. basis="scheduled".
      아직 그 봉을 못 받았으면 잠정 스냅샷용 PROVISIONAL 메타(ref=b_ms)를 돌려주고, 호출 측이 보류를 등록해
      2026-12-30 11:06 KST 평가 5분 예외(이어지는 1분봉 5개)로 정산한다.
    - 60초를 넘긴 실행이면: 경계 봉은 유예 밖에 받은 것이라 규칙상 확정(FINAL)할 수 없고, 그 시각의
      시세(마크)도 소급 재현할 수 없다. 따라서 실제 실행 시각 기준 fx_info 로 평가하되
      basis="actual_run_delayed" 와 scheduled_lag_ms 를 원장에 남긴다(잠정 누락 없이 FINAL 포함).
    """
    b_ms = int(ts_ms(boundary))
    lag = int(ts_ms(now)) - b_ms
    if 0 <= lag <= FX_GRACE_MS and md is not None and hasattr(md, "fx_previous_close"):
        try:
            fx = md.fx_previous_close(ref_ms=b_ms)
        except Exception:  # noqa: BLE001
            fx = None
        fx = _with_fx_slot_defaults(fx, b_ms)
        if fx is not None and fx.get("fx_status") == FX_FINAL:
            recv = fx.get("fx_recv_ms")
            if recv is None or int(recv) <= b_ms + FX_GRACE_MS:
                return fx, "scheduled", lag
        prov = provisional_fx(state, b_ms, note="scheduled_boundary_primary_missing_eval_5min_exception")
        prov["fx_ref_basis"] = "scheduled"
        prov["scheduled_lag_ms"] = int(lag)
        return prov, "scheduled", lag
    basis = "actual_run_delayed" if lag > FX_GRACE_MS else "actual_run"
    return fx_info, basis, lag


def _hold_entry(ref_ms: int, target_seq: int, kind: str, now: datetime, note: str = "") -> dict:
    ref_ms = int(ref_ms)
    return {"ref_ms": ref_ms, "target_seq": int(target_seq), "kind": kind,
            "created_kst": iso_kst(now), "deadline_ms": fx_eval_window_end_ms(ref_ms),
            "fx_exception": FX_EVAL_POLICY, "note": note}


def _register_provisional_hold(book: Book, state: dict, snap_row: dict, fx_meta: dict,
                               now: datetime, kind: str = "PROVISIONAL") -> dict | None:
    if snap_row.get("fx_status") != FX_PROVISIONAL:
        return None
    ref = fx_meta.get("fx_ref_ms") if fx_meta.get("fx_ref_ms") is not None else snap_row.get("fx_ref_ms")
    ref = int(ref) if ref is not None else ts_ms(now)
    h = _hold_entry(ref, int(snap_row["seq"]), kind, now,
                    note="평가 5분 예외 감시 — 원래 분봉 60초(확정 전이면 우선), 이어지는 1분봉 5개(다섯째 종료+60초까지)")
    state.setdefault("fx_holds", []).append(h)
    _event(book, now, "FX_PROVISIONAL",
           f"{kind} 스냅샷 seq {snap_row['seq']} 기준시각 {ref}ms 직전 완료 1분봉 미확보 — 잠정(PROVISIONAL) 기록, "
           f"평가 5분 예외 감시 시작(기한 {iso_kst(datetime.fromtimestamp(h['deadline_ms'] / 1000.0, KST))}). "
           f"평가금액은 순위용 MDD 포함, 매매·청산 확인은 중단하지 않음",
           target_seq=int(snap_row["seq"]), fx_ref_ms=ref, deadline_ms=h["deadline_ms"],
           fx_eval_policy=FX_EVAL_POLICY)
    return h


def _register_missing_provisional_holds(book: Book, state: dict, now: datetime) -> int:
    """이 회차에 생긴 모든 PROVISIONAL 스냅샷(체결 직후 FILL 등)을 빠짐없이 5분 예외 보류 목록에 올린다."""
    held = {int(h.get("target_seq")) for h in (state.get("fx_holds") or [])}
    settled = {int(r.get("target_seq")) for r in (book.ledger.rows if book.ledger else [])
               if r.get("type") == "fx_settlement"}
    added = 0
    for r in (book.ledger.rows if book.ledger else []):
        if r.get("type") != "snapshot" or (r.get("fx_status") or FX_FINAL) != FX_PROVISIONAL:
            continue
        seq = int(r.get("seq"))
        if seq in held or seq in settled:
            continue
        ref = int(r.get("fx_ref_ms")) if r.get("fx_ref_ms") is not None else ts_ms(now)
        h = _hold_entry(ref, seq, r.get("snapshot_kind") or "PROVISIONAL", now,
                        note="PROVISIONAL 스냅샷 자동 보류 등록(5분 예외)")
        state.setdefault("fx_holds", []).append(h)
        held.add(seq)
        added += 1
    return added


def _provisional_summary(ledger: Ledger, book: Book | None = None) -> list[dict]:
    """잠정(PROVISIONAL)·보류(PENDING_HOLD) 스냅샷 현황 (감사 보완 4항 · 2026-12-30 00:16 KST 확정 반영).

    이 스냅샷들의 평가금액도 순위용 MDD에 포함된다(official_mdd_included=True).
    조용히 사라지지 않도록 상태·브리핑·원장에 그대로 명시 공개한다. FINAL 정산이 붙은 잠정 스냅샷은
    정산 줄 seq 와 편입 여부를 함께 적는다(2026-12-30 12:51 KST 변경으로 PENDING_HOLD 없이 반드시 FINAL 정산).
    """
    settles: dict[int, dict] = {}
    for r in ledger.rows:
        if r.get("type") == "fx_settlement":
            settles[int(r.get("target_seq", -1))] = r
    out: list[dict] = []
    for r in ledger.rows:
        if r.get("type") != "snapshot":
            continue
        st = r.get("fx_status") or FX_FINAL
        if st == FX_FINAL:
            continue
        s = settles.get(int(r.get("seq")))
        out.append({"seq": int(r.get("seq")), "snapshot_kind": r.get("snapshot_kind"),
                    "scheduled_kst": r.get("scheduled_kst"), "ts_kst": r.get("ts_kst"),
                    "fx_status": st, "fx_ref_ms": r.get("fx_ref_ms"),
                    "equity_krw": r.get("equity_krw"),
                    "official_mdd_included": True,
                    "settlement_seq": (int(s["seq"]) if s else None),
                    "settlement_status": (s.get("fx_status") if s else None),
                    "official_mdd_included_after_settlement": True})
    return out


def settle_fx_holds(md, book: Book, state: dict, now: datetime) -> list[dict]:
    """잠정(PROVISIONAL) 스냅샷의 평가 환율을 append-only 정산 줄로 마무리한다.

    2026-12-30 11:06 KST 주최자 확정(매매원칙 3-4 평가의 5분 예외) + 12:51 KST 변경(보류 없이 확정):
    - 원래 분봉(k=0)을 기준시각 + 60초 안에 받으면 그 종가로 FINAL.
    - 못 받으면 이어지는 1분봉 5개(k=1..5) 가운데 시간이 가장 빠른 완료 분봉으로 바로 확정.
      각 봉은 끝난 뒤부터 다섯 번째 봉 종료 + 60초(기준 분 경계 + 360초)까지 수신할 수 있다
      (2026-12-30 16:40 최종본·v4 확정 해석: 봉별 종료+60초 마감 폐지).
    - 확정 전에 원래 분봉이 들어오면 원래 분봉을 먼저 쓰고(k 최소 우선), 확정 후에는 바꾸지 않는다(목록에서 제거).
    - k=0..5 모두 기한 안에 못 받으면(기한 경과) **보류하지 않고** 업비트 기록의 앞선 분봉(원래 분봉보다 먼저 끝난
      1분봉 중 가장 최근, 받는 기한 없음)으로 FINAL 확정한다(fx_candle_slot=prior_upbit·offset<0·fx_prior_fallback_used).
    - 앞선 분봉도 아직 얻지 못하면(업비트·빗썸 장애 등) 기한이 없으므로 보류를 닫지 않고 다음 회차에 다시 시도한다.
    - 구버전 md(fx_eval_candles/fx_prior_close 없음)는 종전 60초 규칙으로 동작한다.
    """
    holds = list(state.get("fx_holds") or [])
    if not holds:
        return []
    now_ms = ts_ms(now)
    out: list[dict] = []
    remaining: list[dict] = []
    has_eval = md is not None and hasattr(md, "fx_eval_candles")
    for h in holds:
        ref = int(h["ref_ms"])
        target = int(h["target_seq"])
        kind = h.get("kind") or "PROVISIONAL"
        deadline = int(h.get("deadline_ms") or fx_eval_window_end_ms(ref))
        if has_eval:
            try:
                cand, cands, err = md.fx_eval_candles(ref, now_ms)
            except Exception as e:  # noqa: BLE001
                cand, cands, err = None, [], f"{type(e).__name__}: {e}"
            if cand is not None:
                row = book.settle_fx_hold(
                    target, now, cand,
                    note=(f"잠정 스냅샷 seq {target} 평가 환율 FINAL 확정 — 평가 5분 예외 "
                          f"offset {cand.get('fx_candle_offset_min')} ({cand.get('fx_candle_slot')}) 분봉 종가"))
                _event(book, now, "FX_SETTLED",
                       f"잠정 스냅샷 seq {target} 환율 정산 FINAL — 분봉 offset {cand.get('fx_candle_offset_min')} "
                       f"({cand.get('fx_candle_slot')}), 봉 {cand.get('fx_candle_start_ms')}~{cand.get('fx_candle_end_ms')}ms, "
                       f"수신 {cand.get('fx_recv_ms')}ms, 평가 예외 사용 {bool(cand.get('fx_eval_exception_used'))}",
                       target_seq=target, fx_ref_ms=ref, fx_recv_ms=cand.get("fx_recv_ms"),
                       fx_candle_start_ms=cand.get("fx_candle_start_ms"), fx_candle_end_ms=cand.get("fx_candle_end_ms"),
                       fx_candle_offset_min=cand.get("fx_candle_offset_min"),
                       fx_candle_slot=cand.get("fx_candle_slot"),
                       fx_eval_exception_used=bool(cand.get("fx_eval_exception_used")),
                       fx_prior_fallback_used=bool(cand.get("fx_prior_fallback_used")),
                       eval_rule=FX_EVAL_POLICY)
                _remember_final_eval_fx(state, cand)
                out.append(row)
                continue
            if now_ms > deadline:
                # 2026-12-30 12:51 KST: k=0..5 모두 못 받아도 보류하지 않고 업비트 기록의 앞선 분봉으로 확정
                prior = _prior_fx_meta(md, ref, now_ms)
                if prior is not None:
                    row = book.settle_fx_hold(
                        target, now, prior,
                        note=(f"잠정 스냅샷 seq {target} 평가 환율 FINAL 확정 — 5분 예외 5개 모두 미수신 → "
                              f"업비트 기록의 앞선 분봉 offset {prior.get('fx_candle_offset_min')} "
                              f"({prior.get('fx_candle_slot')}) 종가(받는 기한 없음 · 2026-12-30 12:51 KST)"))
                    _event(book, now, "FX_PRIOR_SETTLED",
                           f"잠정 스냅샷 seq {target} 기준시각 {ref}ms — 원래 분봉·이어지는 5개 모두 못 받아 "
                           f"보류하지 않고 업비트 기록의 앞선 분봉으로 FINAL 확정: offset {prior.get('fx_candle_offset_min')} "
                           f"({prior.get('fx_candle_slot')}), 봉 {prior.get('fx_candle_start_ms')}~{prior.get('fx_candle_end_ms')}ms "
                           f"(원래 분봉 {prior.get('fx_primary_candle_start_ms')}~{prior.get('fx_primary_candle_end_ms')}ms), "
                           f"수신 {prior.get('fx_recv_ms')}ms, fx {prior.get('fx_krw')}",
                           target_seq=target, fx_ref_ms=ref, fx_recv_ms=prior.get("fx_recv_ms"),
                           fx_krw=prior.get("fx_krw"),
                           fx_candle_start_ms=prior.get("fx_candle_start_ms"),
                           fx_candle_end_ms=prior.get("fx_candle_end_ms"),
                           fx_primary_candle_start_ms=prior.get("fx_primary_candle_start_ms"),
                           fx_primary_candle_end_ms=prior.get("fx_primary_candle_end_ms"),
                           fx_candle_offset_min=prior.get("fx_candle_offset_min"),
                           fx_candle_slot=prior.get("fx_candle_slot"),
                           fx_prior_fallback_used=True, deadline_ms=deadline,
                           eval_candidates_checked=len(cands), upbit_error=err, prior_rule=FX_PRIOR_POLICY)
                    _remember_final_eval_fx(state, prior)
                    out.append(row)
                    continue
                if hasattr(md, "fx_prior_close"):
                    # 앞선 분봉도 아직 얻지 못함(업비트·빗썸 장애 등) — 받는 기한이 없으므로 보류를 닫지 않고 다음 회차에 재시도
                    remaining.append(h)
                    continue
                # 구버전 md(fx_prior_close 없음): 종전 PENDING_HOLD
                pend: dict = {"fx_status": FX_PENDING_HOLD, "fx_ref_ms": ref, "fx_grace_ok": False,
                              "source": "pending_hold_no_eval_candle", "fx_source": "pending_hold_no_eval_candle",
                              "fx_eval_policy": FX_EVAL_POLICY, "fx_hold_deadline_ms": deadline,
                              "fx_evidence": {"fx_eval_policy": FX_EVAL_POLICY, "ref_ms": ref, "deadline_ms": deadline,
                                              "checked_ms": now_ms, "checked_kst": iso_kst(now),
                                              "eval_candidates_checked": cands, "upbit_error": err,
                                              "late_candle_applied": False}}
                row = book.settle_fx_hold(
                    target, now, pend,
                    note=(f"FX_EVAL_WINDOW_EXPIRED: 기준시각 {ref}ms — 원래 분봉 60초·이어지는 1분봉 5개"
                          f"(평가 5분 기한: 기준 분 경계 + 360초 = {iso_kst(datetime.fromtimestamp(deadline / 1000.0, KST))}, v4 확정 해석)"
                          f" 안에 어느 분봉도 받지 못해 잠정 보류(PENDING_HOLD) — 잠정 평가금액은 순위용 MDD 포함"))
                _event(book, now, "FX_PENDING_HOLD",
                       f"잠정 스냅샷 seq {target} 기준시각 {ref}ms — 원래 분봉+이어지는 1분봉 5개 모두 기한 내 미수신, "
                       f"잠정 보류(PENDING_HOLD). 잠정 평가금액은 순위용 MDD 포함(늦은 분봉 소급 미적용)",
                       target_seq=target, fx_ref_ms=ref, deadline_ms=deadline,
                       eval_candidates_checked=len(cands), upbit_error=err)
                out.append(row)
                continue
            remaining.append(h)
            continue
        # --- 구버전 md 호환: 종전 60초 규칙 그대로 ---
        if now_ms <= ref + FX_GRACE_MS:
            try:
                fx = md.fx_previous_close(ref_ms=ref) if md is not None else None
            except Exception:  # noqa: BLE001
                fx = None
            if fx is not None and fx.get("fx_status") == FX_FINAL:
                row = book.settle_fx_hold(target, now, fx)
                _event(book, now, "FX_SETTLED",
                       f"잠정 스냅샷 seq {target} 환율 정산 FINAL (기준시각 {ref}ms, 수신 {fx.get('fx_recv_ms')}ms)",
                       target_seq=target, fx_ref_ms=ref, fx_recv_ms=fx.get("fx_recv_ms"),
                       fx_candle_end_ms=fx.get("fx_candle_end_ms"))
                out.append(row)
                continue
            remaining.append(h)
            continue
        # 유예 60초 초과 — 고정 1분봉이 있더라도 늦게 받은 것은 확정에 쓰지 않는다(증빙만 남김)
        late = None
        if md is not None:
            try:
                late = md.fx_previous_close(ref_ms=ref)
            except Exception:  # noqa: BLE001
                late = None
        pend = {"fx_status": FX_PENDING_HOLD, "fx_ref_ms": ref, "fx_grace_ok": False}
        if late:
            for k in ("fx_krw", "source", "fx_source", "fx_recv_ms", "fx_candle_start_ms",
                      "fx_candle_end_ms", "fx_evidence"):
                pend[k] = late.get(k)
            pend["fx_status"] = FX_PENDING_HOLD
            pend["fx_grace_ok"] = False
        row = book.settle_fx_hold(
            target, now, pend,
            note=f"FX_GRACE_EXPIRED: 기준시각 +{FX_GRACE_MS // 1000}초 안에 고정 1분봉을 받지 못해 잠정 보류(PENDING_HOLD)")
        _event(book, now, "FX_PENDING_HOLD",
               f"잠정 스냅샷 seq {target} 기준시각 {ref}ms 유예 60초 초과 — 임의·직전 환율로 확정하지 않고 보류",
               target_seq=target, fx_ref_ms=ref)
        out.append(row)
    state["fx_holds"] = remaining
    return out


# --------------------------------------------------------------------------
# 매매 체결 환율 60초 유예 잠정 처리 (2026-12-30 주최자 수정)
# - 60초 유예 안 원래 분봉 미확보 → 매매는 계속, 환산만 PROVISIONAL(placeholder) + fx_trade_holds 등록
# - 유예 안 원래 분봉 도착 → 그 종가로 FINAL(primary · offset 0) append-only 정산
# - 60초 초과 → 그때 비로소 업비트 기록의 앞선 분봉(prior_upbit)으로 FINAL 정산 (확정 후 불변)
# --------------------------------------------------------------------------
def trade_hold_entry(row: dict, now: datetime, note: str = "") -> dict:
    """잠정(PROVISIONAL) 매매 체결·펀딩·강제청산 원장 줄 1개에 대한 매매 전용 보류 항목."""
    seq = int(row["seq"])
    ref = int(row.get("fx_ref_ms")) if row.get("fx_ref_ms") is not None else _trade_ref_ms(ts_ms(now))
    deadline = int(row.get("fx_hold_deadline_ms") or (ref + FX_GRACE_MS))
    bucket = _trade_ref_ms(ref)
    exposure, stat = trade_fx_krw_exposure(row)
    return {
        "target_seq": seq, "row_type": row.get("type"), "trade_kind": row.get("trade_kind"),
        "symbol": row.get("symbol"),
        "fx_ref_ms": ref, "fx_grace_deadline_ms": deadline, "deadline_ms": deadline,
        "fx_primary_candle_start_ms": (int(row.get("fx_primary_candle_start_ms"))
                                       if row.get("fx_primary_candle_start_ms") is not None else bucket - 60_000),
        "fx_primary_candle_end_ms": (int(row.get("fx_primary_candle_end_ms"))
                                     if row.get("fx_primary_candle_end_ms") is not None else bucket),
        "fx_provisional_krw": row.get("fx_krw"),
        "fx_provisional_source": row.get("fx_source") or row.get("source"),
        "krw_stat": stat, "exposure_usdt": exposure,
        "created_kst": iso_kst(now), "note": note,
    }


def _register_missing_trade_holds(book: Book, state: dict, now: datetime) -> int:
    """이 회차까지 원장에 생긴 PROVISIONAL 매매 체결·펀딩·강제청산 줄을 빠짐없이 fx_trade_holds 에 올린다."""
    held = {int(h.get("target_seq")) for h in (state.get("fx_trade_holds") or [])}
    settled = {int(r.get("target_seq")) for r in (book.ledger.rows if book.ledger else [])
               if r.get("type") == FX_TRADE_SETTLEMENT}
    added = 0
    for r in (book.ledger.rows if book.ledger else []):
        if r.get("type") not in ("trade", "funding", "liquidation"):
            continue
        if (r.get("fx_status") or FX_FINAL) != FX_PROVISIONAL:
            continue
        seq = int(r.get("seq"))
        if seq in held or seq in settled:
            continue
        h = trade_hold_entry(r, now, note="매매 체결 환율 잠정(PROVISIONAL) — 60초 유예 기한 감시")
        state.setdefault("fx_trade_holds", []).append(h)
        held.add(seq)
        added += 1
        dl = iso_kst(datetime.fromtimestamp(int(h["fx_grace_deadline_ms"]) / 1000.0, KST))
        _event(book, now, "FX_TRADE_HOLD",
               f"매매 체결 원장 seq {seq} ({r.get('type')}·{r.get('trade_kind')} {r.get('symbol')}) "
               f"환산 잠정(PROVISIONAL, 자리값 {h.get('fx_provisional_krw')}) — 기준시각 {h['fx_ref_ms']}ms "
               f"원래 분봉(primary {h['fx_primary_candle_start_ms']}~{h['fx_primary_candle_end_ms']}ms) 미확보. "
               f"매매·청산은 계속하고, 60초 유예 기한 {dl} 안 원래 분봉 도착 시 그 종가로, "
               f"미도착 시 업비트 기록의 앞선 분봉으로 append-only 정산(fx_trade_settlement)한다. "
               f"앞선 분봉으로 조기 확정하지 않는다.",
               target_seq=seq, fx_ref_ms=h["fx_ref_ms"], fx_grace_deadline_ms=h["fx_grace_deadline_ms"],
               fx_primary_candle_start_ms=h["fx_primary_candle_start_ms"],
               fx_primary_candle_end_ms=h["fx_primary_candle_end_ms"],
               fx_provisional_krw=h.get("fx_provisional_krw"), fx_status=FX_PROVISIONAL)
    return added


def _primary_trade_fx(md, ref_ms: int, now_ms: int) -> dict | None:
    """기준시각(ref_ms) 직전 완료 원래 분봉(offset 0)만 조회한다(매매 체결 정산 전용, k>=1·앞선 분봉 불허)."""
    if md is None or not hasattr(md, "fx_previous_close"):
        return None
    try:
        fx = md.fx_previous_close(ref_ms=int(ref_ms), recv_ms=int(now_ms))
    except Exception:  # noqa: BLE001
        return None
    fx = _with_fx_slot_defaults(fx, int(ref_ms))
    if fx is None or fx.get("fx_status") != FX_FINAL:
        return None
    if fx.get("fx_eval_exception_used") is True or is_prior_fx(fx):
        return None
    bucket = _trade_ref_ms(ref_ms)
    if fx.get("fallback") is True and fx.get("fx_candle_end_ms") is None:
        return fx      # 업비트 장애 증빙 시 빗썸 폴백(기존 규칙)
    if fx.get("fx_candle_end_ms") is None or int(fx["fx_candle_end_ms"]) != bucket:
        return None    # 원래 분봉(기준 분 경계에 끝난 봉)이 아니다
    recv = fx.get("fx_recv_ms")
    if recv is not None and int(recv) > int(ref_ms) + FX_GRACE_MS:
        return None    # 60초 유예 밖 수신은 원래 분봉으로 쓸 수 없다
    return fx


def settle_fx_trade_holds(md, book: Book, state: dict, now: datetime) -> list[dict]:
    """잠정(PROVISIONAL) 매매 체결·펀딩·강제청산 환산을 append-only fx_trade_settlement 줄로 확정한다.

    매 회차 settle_fx_holds 와 함께 실행한다(2026-12-30 주최자 수정 — 60초 유예 잠정 처리).
    - now_ms <= fx_grace_deadline_ms(기준시각+60초): 원래 분봉(k=0)이 오면 그 종가로 FINAL(primary·offset 0) 정산.
      아직 없으면 잠정 유지(앞선 분봉으로 조기 확정 금지). k>=1·평가 예외 분봉은 쓰지 않는다.
    - now_ms > 기한: 원래 분봉을 못 받은 것이므로 그때 비로소 업비트 기록의 앞선 분봉(prior_upbit·offset<0·
      fx_prior_fallback_used=true)으로 FINAL 정산. 업비트 장애 증빙 시 빗썸 폴백은 fx_prior_close 가 처리한다.
      앞선 분봉조차 얻지 못하면 보류를 닫지 않고 다음 회차에 다시 시도한다(기한 없음).
    - 한 번 FINAL 로 확정한 매매 체결 환산은 보류 목록에서 제거되어 이후 늦은 분봉으로 바꾸지 않는다(확정 후 불변).
    """
    holds = list(state.get("fx_trade_holds") or [])
    if not holds:
        return []
    now_ms = ts_ms(now)
    out: list[dict] = []
    remaining: list[dict] = []
    for h in holds:
        target = int(h["target_seq"])
        ref = int(h["fx_ref_ms"])
        deadline = int(h.get("fx_grace_deadline_ms") or h.get("deadline_ms") or (ref + FX_GRACE_MS))
        if now_ms <= deadline:
            fx = _primary_trade_fx(md, ref, now_ms)
            if fx is not None:
                row = book.settle_fx_trade_hold(
                    target, now, fx,
                    note=(f"매매 체결 seq {target} 환산 FINAL 확정 — 60초 유예 안 원래 분봉(primary, offset 0) "
                          f"종가 {fx.get('fx_krw')} (수신 {fx.get('fx_recv_ms')}ms, 기한 {deadline}ms 안)"))
                _event(book, now, "FX_TRADE_SETTLED_PRIMARY",
                       f"잠정 매매 체결 seq {target} 환산 FINAL — 60초 유예 안 원래 분봉 종가 {fx.get('fx_krw')} "
                       f"(offset 0, primary, 봉 {fx.get('fx_candle_start_ms')}~{fx.get('fx_candle_end_ms')}ms, "
                       f"수신 {fx.get('fx_recv_ms')}ms ≤ 기한 {deadline}ms). 잠정 자리값 {h.get('fx_provisional_krw')} → 확정.",
                       target_seq=target, fx_ref_ms=ref, fx_grace_deadline_ms=deadline,
                       fx_krw=fx.get("fx_krw"), fx_recv_ms=fx.get("fx_recv_ms"),
                       fx_candle_start_ms=fx.get("fx_candle_start_ms"),
                       fx_candle_end_ms=fx.get("fx_candle_end_ms"),
                       fx_candle_slot="primary", fx_candle_offset_min=0,
                       fx_provisional_krw=h.get("fx_provisional_krw"),
                       krw_adjustment=row.get("krw_adjustment"))
                out.append(row)
                continue
            remaining.append(h)
            continue
        # 60초 유예 초과 — 그때 비로소 업비트 기록의 앞선 분봉으로 확정
        prior = _prior_fx_meta(md, ref, now_ms)
        if prior is not None:
            row = book.settle_fx_trade_hold(
                target, now, prior,
                note=(f"매매 체결 seq {target} 환산 FINAL 확정 — 60초 유예 초과(미수신), 업비트 기록의 앞선 분봉 "
                      f"offset {prior.get('fx_candle_offset_min')} ({prior.get('fx_candle_slot')}) 종가 "
                      f"{prior.get('fx_krw')} (기한 {deadline}ms 경과 후 {now_ms}ms)"))
            _event(book, now, "FX_TRADE_SETTLED_PRIOR",
                   f"잠정 매매 체결 seq {target} 기준시각 {ref}ms — 60초 유예({deadline}ms) 안에 원래 분봉 미수신, "
                   f"기한 경과 후 업비트 기록의 앞선 분봉으로 FINAL 확정: offset {prior.get('fx_candle_offset_min')} "
                   f"({prior.get('fx_candle_slot')}), 봉 {prior.get('fx_candle_start_ms')}~{prior.get('fx_candle_end_ms')}ms "
                   f"(원래 분봉 {prior.get('fx_primary_candle_start_ms')}~{prior.get('fx_primary_candle_end_ms')}ms), "
                   f"fx {prior.get('fx_krw')}, 잠정 자리값 {h.get('fx_provisional_krw')} → 확정, "
                   f"원화 통계 조정 {row.get('krw_adjustment')}",
                   target_seq=target, fx_ref_ms=ref, fx_grace_deadline_ms=deadline, fx_settled_ms=now_ms,
                   fx_krw=prior.get("fx_krw"), fx_recv_ms=prior.get("fx_recv_ms"),
                   fx_candle_start_ms=prior.get("fx_candle_start_ms"),
                   fx_candle_end_ms=prior.get("fx_candle_end_ms"),
                   fx_primary_candle_start_ms=prior.get("fx_primary_candle_start_ms"),
                   fx_primary_candle_end_ms=prior.get("fx_primary_candle_end_ms"),
                   fx_candle_slot=prior.get("fx_candle_slot"),
                   fx_candle_offset_min=prior.get("fx_candle_offset_min"),
                   fx_prior_fallback_used=True, fx_provisional_krw=h.get("fx_provisional_krw"),
                   krw_adjustment=row.get("krw_adjustment"), prior_rule=FX_PRIOR_POLICY)
            out.append(row)
            continue
        # 앞선 분봉도 아직 못 얻음(업비트·빗썸 장애 등) — 기한 없음, 보류를 닫지 않고 다음 회차에 재시도
        remaining.append(h)
    state["fx_trade_holds"] = remaining
    return out


# --------------------------------------------------------------------------
# 선물 포지션 관리
# --------------------------------------------------------------------------
# 펀딩 미정산 구간 저장·사후 정산 (감사 피드백 3번 — 청산 후 조회 복구 시 실제 시각·요율로 backfill)
# --------------------------------------------------------------------------
def _funding_history_rows(hist) -> list[tuple[int, float]] | None:
    """OKX funding-rate-history 응답 → [(fundingTime ms, realizedRate)] 정렬 목록. 조회 실패(None)면 None."""
    if hist is None:
        return None
    out: list[tuple[int, float]] = []
    for x in hist:
        try:
            ft = int(x.get("fundingTime") or 0)
            rate = float(x.get("realizedRate") or x.get("fundingRate") or 0.0)
        except (TypeError, ValueError, AttributeError):
            continue
        if ft > 0:
            out.append((ft, rate))
    out.sort()
    return out


def _funding_dedupe_key(venue: str, inst: str, ft_ms: int, position_id: str, target: str) -> str:
    return f"{venue}|{inst}|{int(ft_ms)}|{position_id}|{target}"


def _funding_px_at(md, inst: str, ft_ms: int, fallback_px: float) -> float:
    """펀딩 정산 시각의 가격: fundingTime 이하 마지막 OKX 1분봉 종가(없으면 fallback)."""
    try:
        mins = md.okx_candles(inst, "1m", 60) or []
    except Exception:  # noqa: BLE001
        mins = []
    cs = [c["c"] for c in mins if int(c.get("ts", 0)) <= int(ft_ms)]
    return float(cs[-1]) if cs else float(fallback_px)


def _rec_segments(rec: dict) -> list[dict]:
    """미정산 펀딩 구간의 보유수량 조각들. 구버전 레코드(segments 없음)는 전체 구간으로 펼친다."""
    segs = rec.get("segments")
    if segs:
        return list(segs)
    to = int(rec.get("close_ms") or rec.get("to_ms") or rec.get("from_ms", 0))
    return [{"from_ms": int(rec.get("from_ms", 0)), "to_ms": to,
             "qty_coin": float(rec.get("closed_qty_coin", 0.0)) + float(rec.get("remaining_qty_coin", 0.0))}]


def _rec_qty_at(rec: dict, ft_ms: int) -> float:
    """그 fundingTime 시각에 실제로 들고 있던 포지션 수량(코인) — 청산 이벤트 전후 조각에서 고른다(감사 3a)."""
    ft = int(ft_ms)
    for s in _rec_segments(rec):
        if int(s.get("from_ms", 0)) < ft <= int(s.get("to_ms", 0)):
            return float(s.get("qty_coin") or 0.0)
    return 0.0


def _funding_charged_at(ledger_rows: list[dict], venue: str, inst: str, ft_ms: int, pid: str) -> tuple[float, float]:
    """원장에서 이 (symbol, fundingTime) 에 이미 정산된 수량을 구한다 — open(포지션 funding) / closed(지갑 backfill).

    정상 settle_funding 줄은 notional_usd/mark_px 로 수량을 역산한다. 두 번 정산 금지(감사 3b)의 근거다.
    """
    s_open = 0.0
    s_closed = 0.0
    for r in ledger_rows:
        if r.get("type") != "funding" or r.get("venue") != venue or r.get("symbol") != inst:
            continue
        if int(r.get("funding_time_ms") or 0) != int(ft_ms):
            continue
        if r.get("funding_backfill"):
            if r.get("position_id") != pid:
                continue
            q = float(r.get("qty_coin") or 0.0)
            if r.get("funding_target") == "open_remainder":
                s_open += q
            else:
                s_closed += q
        else:
            mp = float(r.get("mark_px") or 0.0)
            if mp > 0:
                s_open += float(r.get("notional_usd") or 0.0) / mp
    return s_open, s_closed


def _funding_interval_ms(rows: list[tuple[int, float]]) -> int:
    """펀딩 정산 간격 추정(보통 8시간). 최근 간격 중 가장 짧은 값을 보수적으로 쓴다."""
    fts = [r[0] for r in rows]
    gaps = [b - a for a, b in zip(fts, fts[1:]) if b > a]
    if not gaps:
        return 8 * 3600_000
    return min(gaps[-3:])


def _next_missing_funding_ms(rows: list[tuple[int, float]], to_ms: int) -> int | None:
    """가장 최근 정산 줄 이후 → to_ms 사이에 반드시 있었어야 하는데 아직 안 올라온 fundingTime."""
    if not rows:
        return None
    last_ft = rows[-1][0]
    if last_ft < int(to_ms):
        nxt = last_ft + _funding_interval_ms(rows)
        if nxt <= int(to_ms):
            return nxt
    return None


def _funding_backfill_complete(rows: list[tuple[int, float]], from_ms: int, to_ms: int,
                               settled_times: list[int]) -> bool:
    """구간 (from_ms, to_ms] 의 펀딩이 모두 실제 응답에 올라와 반영됐을 때만 완료로 본다(감사 3c)."""
    if not rows:
        return False
    if rows[0][0] > int(from_ms):
        return False   # 구간 시작보다 더 이전 시각까지는 받지 못했다 — 구간 전체를 확인할 수 없다
    st = set(int(x) for x in settled_times)
    for ft, _rate in rows:
        if int(from_ms) < ft <= int(to_ms) and ft not in st:
            return False
    if _next_missing_funding_ms(rows, to_ms) is not None:
        return False   # 다음 정산 시각이 지났는데 그 줄이 아직 게시되지 않았다 — 기다린다
    return True


def _merge_pending_funding(state: dict, pos: dict, closed_qty_coin: float, remaining_qty_coin: float,
                           from_ms: int, to_ms: int, now: datetime, close_row: dict | None = None,
                           reason: str = "") -> dict | None:
    """청산(전량·부분)으로 정산하지 못한 펀딩 구간을 state.pending_funding_settlements 에 저장한다.

    청산을 막지 않는다. 같은 position_id·from_ms 에 청산 이벤트가 여러 번이면(부분 청산 뒤 전량 청산 등)
    이벤트마다 구간 조각(segment: 직전 끝→이번 청산 시각, 그 동안 보유 수량)을 따로 남긴다.
    수량을 합쳐 버리면 부분 청산 전 펀딩 시각에 이미 팔린 몫까지 부과된다(감사 3a).
    """
    from_ms = int(from_ms)
    to_ms = int(to_ms)
    if to_ms <= from_ms:
        return None
    q = state.setdefault("pending_funding_settlements", [])
    venue = pos.get("venue", "okx")
    inst = pos["inst_id"]
    opened = int(pos.get("opened_ms") or 0)
    pid = f"{venue}:{inst}:{opened}"
    closed_qty = round(float(closed_qty_coin), 12)
    remaining_qty = round(max(0.0, float(remaining_qty_coin)), 12)
    held_before = round(closed_qty + remaining_qty, 12)
    seq = int(close_row["seq"]) if close_row is not None and close_row.get("seq") is not None else None
    rec = None
    for e in q:
        if (e.get("position_id") == pid and int(e.get("from_ms", -1)) == from_ms
                and e.get("status") == "PENDING_FUNDING_BACKFILL"):
            rec = e
            break
    seg_from = int(rec.get("to_ms", from_ms)) if rec is not None else from_ms
    seg = {"from_ms": seg_from, "to_ms": to_ms, "qty_coin": held_before,
           "closed_qty_coin": closed_qty, "remaining_qty_coin": remaining_qty,
           "close_seq": seq, "reason": reason}
    if rec is not None:
        if not rec.get("segments"):
            # 구버전 레코드 호환: 기존 합산 수량을 한 조각으로 펼쳐 둔다
            rec["segments"] = _rec_segments(rec)
        rec["segments"].append(seg)
        rec["closed_qty_coin"] = round(float(rec.get("closed_qty_coin", 0.0)) + closed_qty, 12)
        rec["remaining_qty_coin"] = remaining_qty
        rec["to_ms"] = max(int(rec.get("to_ms", 0)), to_ms)
        rec["close_ms"] = rec["to_ms"]
        rec["close_seqs"] = list(rec.get("close_seqs") or []) + ([seq] if seq is not None else [])
        rec["reason"] = reason or rec.get("reason")
        rec["updated_kst"] = iso_kst(now)
        return rec
    entry = {
        "id": f"pf:{pid}:{from_ms}-{to_ms}",
        "position_id": pid, "venue": venue, "symbol": inst, "coin": pos.get("coin"),
        "side": pos.get("side"), "opened_ms": opened,
        "from_ms": from_ms, "to_ms": to_ms, "close_ms": to_ms, "last_settled_ms": from_ms,
        "closed_qty_coin": closed_qty, "remaining_qty_coin": remaining_qty,
        "segments": [seg],
        "ct_val": pos.get("ct_val"), "entry_px_usdt": pos.get("entry_px_usdt"),
        "mark_px_usdt": pos.get("mark_px_usdt"), "leverage": pos.get("leverage"),
        "mmr": pos.get("mmr"), "max_lever": pos.get("max_lever"),
        "lever_checked_ms": pos.get("lever_checked_ms"), "margin_mode": pos.get("margin_mode"),
        "reason": reason, "close_seqs": ([seq] if seq is not None else []),
        "created_kst": iso_kst(now), "settled_times": [], "attempts": 0,
        "status": "PENDING_FUNDING_BACKFILL",
    }
    q.append(entry)
    return entry


def _append_funding_backfill(book: Book, state: dict, rec: dict, ft_ms: int, rate: float, px: float,
                             qty_coin: float, target: str, now: datetime, fx_info: dict, dedupe_key: str) -> dict:
    """펀딩 실제 정산 시각·요율을 원장에 append(FUNDING_BACKFILL — 기존 funding 스키마 호환).

    target='closed_portion' → 이미 청산된 몫이라 OKX USDT 지갑에 직접 반영(audit 도 같은 규칙).
    target='open_remainder' → 아직 보유 중인 포지션의 funding_usdt 에 반영.
    """
    venue = rec.get("venue") or "okx"
    inst = rec["symbol"]
    side = rec.get("side", "long")
    sign = -1.0 if side == "short" else 1.0
    amount = -sign * float(qty_coin) * float(px) * float(rate)
    fx = float(fx_info["fx_krw"]) if isinstance(fx_info, dict) else float(fx_info)
    key = f"{venue}:{inst}"
    actual_target = target
    if actual_target == "open_remainder":
        pos = book.state["positions"].get(key)
        if pos is not None and int(pos.get("opened_ms") or 0) == int(rec.get("opened_ms") or 0):
            pos["funding_usdt"] = float(pos.get("funding_usdt", 0.0)) + amount
            pos["last_funding_ms"] = max(int(pos.get("last_funding_ms") or 0), int(ft_ms))
        else:
            actual_target = "closed_portion"
    if actual_target == "closed_portion":
        book._add_asset(venue, "USDT", amount)
    book.state["totals"]["funding_usdt"] = float(book.state["totals"].get("funding_usdt", 0.0)) + amount
    book.state["totals"]["funding_krw"] = float(book.state["totals"].get("funding_krw", 0.0)) + amount * fx
    ft_kst = datetime.fromtimestamp(int(ft_ms) / 1000.0, KST)
    return book._row(
        "funding", now, venue=venue, symbol=inst, coin=rec.get("coin"), position_side=side,
        funding_time_ms=int(ft_ms), funding_time_kst=iso_kst(ft_kst),
        realized_rate=float(rate), mark_px=float(px), notional_usd=float(qty_coin) * float(px),
        qty_coin=float(qty_coin), amount_usdt=round(amount, 10), amount_krw=round(amount * fx, 6),
        fx_krw=fx, funding_backfill=True, backfill_kind="FUNDING_BACKFILL", funding_target=actual_target,
        post_close=(actual_target == "closed_portion"), dedupe_key=dedupe_key,
        position_id=rec.get("position_id"), opened_ms=rec.get("opened_ms"), close_seqs=rec.get("close_seqs") or [],
        note=("펀딩 내역 조회 실패 중 청산 — 조회 복구 후 실제 정산 시각(fundingTime)·요율(realizedRate)로 "
              "사후 정산(FUNDING_BACKFILL)"),
        **_trade_fx_fields(fx_info), balances_after=book.balances_view())


def _settle_pending_funding(cfg: dict, md, book: Book, state: dict, now: datetime, fx_info: dict,
                            marks: dict | None = None) -> list[dict]:
    """state.pending_funding_settlements 의 미정산 구간을 조회 복구 시 실제 시각·요율로 backfill한다.

    - 조회 실패(history None)면 큐를 유지하고 다음 회차에 다시 시도(중복 방지 키는 state·원장에 보관).
    - 각 fundingTime 시각에 **그 시각 실제 보유 수량**(segment)만 부과한다 — 부분 청산 전 수량으로 부풀리지 않는다(3a).
    - 원장에 이미 그 시각 정산된 수량(정상 settle_funding · backfill)이 있으면 남은 만큼만 부과 = 절대 두 번 정산 안 함(3b).
    - 구간의 모든 fundingTime 이 실제 응답에 올라와 반영되고, 다음 정산 시각이 지난 뒤일 때만 큐에서 뺀다(3c).
    """
    q = state.get("pending_funding_settlements")
    if not q:
        return []
    done: list[dict] = []
    hist_cache: dict[str, list | None] = {}
    ledger_rows = book.ledger.rows if book.ledger is not None else []
    ledger_keys = set()
    for r in ledger_rows:
        if r.get("type") == "funding" and r.get("dedupe_key"):
            ledger_keys.add(r["dedupe_key"])
    state_keys = state.setdefault("funding_backfill_done", [])
    done_keys = set(state_keys)
    keep: list[dict] = []
    for rec in q:
        inst = rec.get("symbol")
        venue = rec.get("venue") or "okx"
        if inst not in hist_cache:
            try:
                hist_cache[inst] = md.okx_funding_history(inst, limit=100)
            except Exception:  # noqa: BLE001
                hist_cache[inst] = None
        rows = _funding_history_rows(hist_cache[inst])
        if rows is None:
            rec["last_attempt_kst"] = iso_kst(now)
            rec["attempts"] = int(rec.get("attempts", 0)) + 1
            keep.append(rec)
            continue
        from_ms = int(rec.get("from_ms", 0))
        to_ms = int(rec.get("to_ms", 0))
        pid = rec.get("position_id") or f"{venue}:{inst}:{rec.get('opened_ms', 0)}"
        settled_times = [int(x) for x in (rec.get("settled_times") or [])]
        pos_key = f"{venue}:{inst}"
        pos_now = book.state["positions"].get(pos_key)
        pos_still = (pos_now is not None
                     and int(pos_now.get("opened_ms") or 0) == int(rec.get("opened_ms") or 0))
        for ft, rate in rows:
            if not (from_ms < ft <= to_ms) or ft in settled_times:
                continue
            qty_at = _rec_qty_at(rec, ft)
            if qty_at > 0:
                fb_px = (rec.get("mark_px_usdt") or rec.get("entry_px_usdt")
                         or ((marks or {}).get(pos_key)) or 1.0)
                px = _funding_px_at(md, inst, ft, float(fb_px))
                s_open, s_closed = _funding_charged_at(ledger_rows, venue, inst, ft, pid)
                due = max(0.0, qty_at - s_open - s_closed)   # 그 시각 보유 수량 중 아직 안 부과된 수량
                if due <= 1e-12:
                    due = 0.0
                if due > 0:
                    r_now = float(pos_now.get("size_coin") or 0.0) if pos_still else 0.0
                    open_due = max(0.0, min(qty_at, r_now) - s_open) if pos_still else 0.0
                    open_due = min(open_due, due)
                    if open_due <= 1e-12:
                        open_due = 0.0
                    closed_due = max(0.0, due - open_due)
                    if closed_due <= 1e-12:
                        closed_due = 0.0
                    if closed_due > 0:
                        dk = _funding_dedupe_key(venue, inst, ft, pid, "closed_portion")
                        if dk not in done_keys and dk not in ledger_keys:
                            row = _append_funding_backfill(book, state, rec, ft, rate, px, closed_due,
                                                           "closed_portion", now, fx_info, dk)
                            done.append(row)
                            done_keys.add(dk)
                            ledger_keys.add(dk)
                            state_keys.append(dk)
                    if open_due > 0:
                        dk = _funding_dedupe_key(venue, inst, ft, pid, "open_remainder")
                        if dk not in done_keys and dk not in ledger_keys:
                            row = _append_funding_backfill(book, state, rec, ft, rate, px, open_due,
                                                           "open_remainder", now, fx_info, dk)
                            done.append(row)
                            done_keys.add(dk)
                            ledger_keys.add(dk)
                            state_keys.append(dk)
            settled_times.append(ft)
            rec["last_settled_ms"] = max(int(rec.get("last_settled_ms", 0)), ft)
        rec["settled_times"] = sorted(set(settled_times))
        if _funding_backfill_complete(rows, from_ms, to_ms, rec["settled_times"]):
            rec["status"] = "COMPLETED_BACKFILL"
            rec["completed_kst"] = iso_kst(now)
            rec.pop("awaiting_funding_ms", None)
            continue
        rec["awaiting_funding_ms"] = _next_missing_funding_ms(rows, to_ms)
        rec["last_attempt_kst"] = iso_kst(now)
        rec["attempts"] = int(rec.get("attempts", 0)) + 1
        keep.append(rec)
    state["pending_funding_settlements"] = keep
    return done


def _queue_round_end_funding_pending(state: dict, pos: dict, from_ms: int, to_ms: int, now: datetime) -> dict | None:
    """(from_ms, to_ms] 구간을 같은 포지션의 기존 대기 레코드가 이미 덮고 있으면 새로 만들지 않는다."""
    pid = f"{pos.get('venue', 'okx')}:{pos['inst_id']}:{int(pos.get('opened_ms') or 0)}"
    for e in state.get("pending_funding_settlements") or []:
        if (e.get("position_id") == pid and e.get("status") == "PENDING_FUNDING_BACKFILL"
                and int(e.get("from_ms", -1)) == int(from_ms) and int(e.get("to_ms", 0)) >= int(to_ms)):
            return e
    return _merge_pending_funding(state, pos, 0.0, float(pos.get("size_coin") or 0.0),
                                  int(from_ms), int(to_ms), now, reason="ROUND_END_FUNDING_PENDING")


def _settle_round_end_funding(cfg: dict, md, book: Book, state: dict, now: datetime, fx_info: dict,
                              marks: dict | None = None) -> list[dict]:
    """라운드 종료 시각(round_end_ms)에 아직 보유 중인 선물 포지션의 펀딩을 실제 정산 시각 기준으로 반영한다.

    Claude 재감사 2번(Fix A): 종료 회차(now >= end_kst)는 _manage_perps 를 거치지 않고 END 스냅샷으로 바로 가므로,
    `last_funding_ms < fundingTime <= round_end_ms`(경계 fundingTime == round_end_ms 포함, 09:00 KST) 가
    END 평가금액에서 빠졌고 ENDED 이후 회차도 보유 포지션 펀딩을 정산하지 않았다. 매매원칙 3-3(실제 정산 시각 기준)대로:

    - 이미 게시된 정산 줄은 book.settle_funding 으로 정산한다(원장에 그 시각 정산된 수량이 이미 있으면 건너뜀 — 이중 부과 금지).
    - 아직 게시되지 않은 정산 시각이 남았거나(다음 정산 시각 <= round_end_ms · 응답이 비어 있음) 조회 자체가 실패하면
      (last_funding_ms, round_end_ms] 구간을 state.pending_funding_settlements 에 큐로 남긴다 — ENDED 이후 회차의
      _settle_pending_funding 이 실제 줄이 올라오면 backfill 한다(원장 기반 이중 부과 방지 포함).
    - 가격을 지어내지 않는다: 정산가는 fundingTime 이하 마지막 OKX 1분봉 종가, 없으면 현재 표시가(mark)다.
    """
    done: list[dict] = []
    end = to_kst(state["meta"]["end_kst"])
    end_ms = ts_ms(end)
    for key, pos in list(book.state["positions"].items()):
        inst = pos["inst_id"]
        venue = pos.get("venue") or "okx"
        size_coin = float(pos.get("size_coin") or 0.0)
        last = int(pos.get("last_funding_ms") or pos.get("opened_ms") or 0)
        if size_coin <= 0 or end_ms <= last:
            continue
        try:
            hist = md.okx_funding_history(inst, limit=100)
        except Exception:  # noqa: BLE001
            hist = None
        if hist is None:
            _event(book, now, "FUNDING_HISTORY_FAILED",
                   f"{inst} 펀딩 내역 조회 실패 — 라운드 종료({iso_kst(end)}) 시점 보유분의 미정산 펀딩 구간을 "
                   f"pending_funding_settlements 에 남겨 종료 뒤 조회 복구 시 backfill 한다")
            _queue_round_end_funding_pending(state, pos, last, end_ms, now)
            continue
        rows = _funding_history_rows(hist) or []
        pid = f"{venue}:{inst}:{int(pos.get('opened_ms') or 0)}"
        try:
            for ft, rate in rows:
                if not (last < int(ft) <= end_ms):
                    continue
                ledger_rows = book.ledger.rows if book.ledger is not None else []
                s_open, s_closed = _funding_charged_at(ledger_rows, venue, inst, int(ft), pid)
                if s_open + s_closed >= size_coin - 1e-12:
                    # 원장에 이미 이 시각 보유 수량만큼 정산돼 있다 — 다시 부과하지 않는다
                    pos["last_funding_ms"] = max(int(pos.get("last_funding_ms") or 0), int(ft))
                    continue
                fb_px = float((marks or {}).get(key) or pos.get("mark_px_usdt") or pos.get("entry_px_usdt") or 1.0)
                px = _funding_px_at(md, inst, int(ft), fb_px)
                boundary = " · 경계(fundingTime == round_end)" if int(ft) == end_ms else ""
                row = book.settle_funding(venue, inst, int(ft), float(rate), px, now, fx_info,
                                          note=(f"라운드 종료({iso_kst(end)}) 시점 보유 선물 포지션 펀딩 — "
                                                f"실제 정산 시각(fundingTime) 기준{boundary}"))
                done.append(row)
            last2 = int(pos.get("last_funding_ms") or last)
            missing = _next_missing_funding_ms(rows, end_ms)
            if missing is not None or (not rows and last2 < end_ms):
                _event(book, now, "FUNDING_AWAITING_PUBLICATION",
                       f"{inst} 라운드 종료({iso_kst(end)}) 펀딩 정산 줄이 아직 게시되지 않음"
                       + (f" (awaiting fundingTime {iso_kst(datetime.fromtimestamp(int(missing) / 1000.0, KST))})" if missing else "")
                       + " — pending_funding_settlements 에 남겨 ENDED 이후 회차가 backfill 한다")
                _queue_round_end_funding_pending(state, pos, last2, end_ms, now)
        except Exception as e:  # noqa: BLE001
            _event(book, now, "ROUND_END_FUNDING_ERROR",
                   f"{inst} 라운드 종료 펀딩 정산 실패 — 미정산 구간을 큐에 남긴다: {type(e).__name__}: {e}")
            last3 = int(pos.get("last_funding_ms") or last)
            if end_ms > last3:
                _queue_round_end_funding_pending(state, pos, last3, end_ms, now)
    return done


def _manage_perps(cfg: dict, md, book: Book, state: dict, now: datetime, fx_info: dict,
                  marks: dict, qs: QuoteBook, eval_fx: dict | None = None, clock=None) -> list[dict]:
    pk = cfg["perp"]
    sfx = eval_fx if eval_fx is not None else fx_info   # 평가 스냅샷=FILL용, 체결 환산=fx_info(매매 전용)
    done: list[dict] = []
    if not pk.get("enabled"):
        return done
    clock = clock or _make_order_clock(now)
    # 청산 후 미정산 펀딩 구간이 있으면 조회 복구 시 먼저 backfill (포지션이 없어도 실행)
    done += _settle_pending_funding(cfg, md, book, state, now, fx_info, marks)
    if not book.state["positions"]:
        return done
    now_ms = ts_ms(now)
    prev = state["meta"].get("last_run_kst")
    prev_ms = ts_ms(prev) if prev else now_ms - 3600_000
    # v1.3: 메이저 슬리브 보유 포지션 — 청산 완료 시 major_cooldowns[inst] 24h 재진입 금지
    major_open_before = {k for k, p in book.state["positions"].items()
                         if st.is_major_inst(cfg, p.get("inst_id"))}
    # v1.4: 과열 숏 슬리브 보유 포지션 — 청산 완료 시 overheat_short_cooldowns[inst] 24h 재진입 금지
    overheat_open_before = {k for k, p in book.state["positions"].items()
                            if st._sleeve_name(p) == st.OVERHEAT_SHORT_SLEEVE}
    # v1.7: BEAR 숏 슬리브 보유 포지션 — 청산 완료 시 bear_short_cooldowns[inst] 24h 재진입 금지
    bear_open_before = {k for k, p in book.state["positions"].items()
                        if st._sleeve_name(p) == st.BEAR_SHORT_SLEEVE}

    # (1) 표시가격·호가 (청산 경로: API ctVal 을 못 얻으면 포지션에 저장된 ct_val 로 코인 수 변환)
    for key, pos in list(book.state["positions"].items()):
        inst = pos["inst_id"]
        try:
            mk = md.okx_mark_price(inst)
        except Exception as e:  # noqa: BLE001
            mk = None
            _event(book, now, "QUOTE_FETCH_FAILED",
                   f"{inst} OKX 마크 조회 실패 — 마지막 저장 표시가로 계속: {type(e).__name__}: {e}")
        if mk is None:
            mk = pos.get("mark_px_usdt") or pos["entry_px_usdt"]
        marks[key] = float(mk)
        q = _okx_quote_safe(md, inst, ct_val=pos.get("ct_val"), book=book, now=now)
        if q:
            qs.put(q)

    # (2) 펀딩 정산 — OKX funding-rate-history 의 realizedRate · 정산 시각(fundingTime)
    for key, pos in list(book.state["positions"].items()):
        inst = pos["inst_id"]
        try:
            hist = md.okx_funding_history(inst, limit=20)
        except Exception:  # noqa: BLE001
            hist = None
        last = int(pos.get("last_funding_ms") or pos.get("opened_ms") or 0)
        if hist is None:
            _event(book, now, "FUNDING_HISTORY_FAILED",
                   f"{inst} 펀딩 내역 조회 실패 — 정산 보류(포지션 유지, last_funding_ms {last} 그대로). "
                   f"청산 시 미정산 구간을 state.pending_funding_settlements 에 저장해 조회 복구 후 backfill 한다")
            continue
        items = [(ft, rate) for ft, rate in (_funding_history_rows(hist) or []) if last < ft <= now_ms]
        for ft, rate in sorted(items):
            px = float(marks.get(key) or pos["entry_px_usdt"])
            try:
                mins = md.okx_candles(inst, "1m", 60) or []
            except Exception as e:  # noqa: BLE001
                mins = []
                _event(book, now, "QUOTE_FETCH_FAILED",
                       f"{inst} 펀딩 정산가 1분봉 조회 실패 — 표시가로 대체: {type(e).__name__}: {e}")
            cs = [c["c"] for c in mins if int(c["ts"]) <= ft]
            if cs:
                px = cs[-1]
            row = book.settle_funding(pos["venue"], inst, ft, rate, px, now, fx_info,
                                      note="OKX funding-rate-history realizedRate · 정산 시각 기준")
            done.append(row)

    # (3) 강제청산 판정 (OKX 마크가격)
    pre_liq = {k: dict(v) for k, v in book.state["positions"].items()}
    liq_rows = book.check_liquidation({k: v for k, v in marks.items() if k.startswith("okx:")}, now, fx_info)
    for r in liq_rows:
        done.append(r)
        p_l = pre_liq.get(f"{r.get('venue', 'okx')}:{r.get('symbol')}") or {}
        if p_l:
            _merge_pending_funding(state, p_l, float(r.get("qty") or 0.0), 0.0,
                                   int(p_l.get("last_funding_ms") or p_l.get("opened_ms") or 0),
                                   now_ms, now, close_row=r, reason="LIQUIDATION")
        _snap(book, "FILL", now, marks, sfx, note=f"강제청산 {r.get('symbol')}")

    # (4) 손절·익절·트레일링 (OKX 1분봉 종가 확인 → 주문 직전 새 호가로 청산)
    def _close_pos(key: str, pos: dict, contracts: float, reason: str, note: str = "", extra: dict | None = None):
        """청산 주문: 주문 직전 호가 재조회(ct_val 폴백) → 실제 주문 시각(clock) 기준 나이 기록 → 미정산 펀딩 구간 저장."""
        inst, venue = pos["inst_id"], pos["venue"]
        q = _okx_quote_safe(md, inst, ct_val=pos.get("ct_val"), book=book, now=now)
        if q:
            qs.put(q)
        else:
            _event(book, now, "QUOTE_REFRESH_FAILED", f"{inst} 청산 직전 호가 재조회 실패 — 기존 호가로 계속")
        order_ms = int(clock())
        row = book.swap_close(venue, inst, contracts, qs, now, fx_info, reason=reason, now_ms=order_ms,
                              is_entry=False, note=note, extra=extra)
        last_f = int(pos.get("last_funding_ms") or pos.get("opened_ms") or 0)
        closed_qty = float(row.get("qty", 0.0))
        remain_qty = 0.0 if row.get("closed") else float(pos.get("size_coin", 0.0))
        _merge_pending_funding(state, pos, closed_qty, remain_qty, last_f, order_ms, now,
                               close_row=row, reason=reason)
        return row

    for key in list(book.state["positions"].keys()):
        pos = book.state["positions"].get(key)
        if pos is None:
            continue
        inst, venue = pos["inst_id"], pos["venue"]
        mk = float(marks.get(key) or pos.get("mark_px_usdt") or pos["entry_px_usdt"])
        # v1.3: 포지션별 슬리브 config — 메이저면 perp.major.exit 임계값(−5.0%·+6/+1·+8/4.0·TP1 +10% 40%·72h/+2%)
        # v1.4: 과열 숏 슬리브면 perp.overheat_short.exit 임계값(−3.0%·+3.5/+0.5·+5/2.0·TP1 +7% 50%·12h/+1.5%)
        cfg_pos = st.sleeve_cfg_for(cfg, inst, pos.get("sleeve"))
        try:
            mins = md.okx_candles(inst, "1m", 300) or []
        except Exception as e:  # noqa: BLE001
            mins = []
            _event(book, now, "QUOTE_FETCH_FAILED",
                   f"{inst} 1분봉 조회 실패 — 이 종목의 장중 트리거 확인 건넄뜀: {type(e).__name__}: {e}")
        triggers: list[dict] = []
        if mins:
            triggers = prelim.evaluate_perp_intrabar_sequence(pos, mins, prev_ms, now_ms, cfg_pos)
        partial_done = False
        for res in triggers:
            frac = float(res["fraction"])
            if res["reason"] == "TAKE_PROFIT_1" and pos.get("tp1_remaining_contracts"):
                contracts = min(float(pos["contracts"]), float(pos["tp1_remaining_contracts"]))
            else:
                contracts = pos["contracts"] if frac >= 0.999 else pos["contracts"] * frac
            requested = contracts
            # 선물 evaluate_perp_intrabar 는 trigger_ms 만 돌려준다 — KST 문자열로 변환(감사 1번 KeyError)
            trig_kst = _trigger_kst(res)
            try:
                row = _close_pos(key, pos, contracts, res["reason"],
                                 note=f"OKX 1분봉 트리거 {trig_kst} ({res.get('fill_basis')})",
                                 extra={"trigger_kst": trig_kst, "fill_basis": res.get("fill_basis"),
                                        "trigger_ms": res.get("trigger_ms"), "intrabar": True})
            except Reject as e:
                _event(book, now, "EXIT_REJECTED", f"{inst} {res['reason']} 거절: {e.code} {e.detail}")
                if res["reason"] == "TAKE_PROFIT_1":
                    pos["tp1_done"] = False
                break
            done.append(row)
            if res["reason"] == "TAKE_PROFIT_1":
                if row.get("partial") and not row.get("closed"):
                    # 얇은 호가로 일부만 익절 — 남은 수량은 다음 회차에 새 호가로 (tp1_done 유지 안 함)
                    pos["tp1_remaining_contracts"] = round(max(0.0, requested - float(row["contracts"])), 12)
                    pos["tp1_done"] = False
                else:
                    pos["tp1_done"] = True
                    pos.pop("tp1_remaining_contracts", None)
            _snap(book, "FILL", now, marks, sfx, note=f"선물 {res['reason']} {inst}")
            if book.state["positions"].get(key) is None:
                break
            if row.get("partial"):
                partial_done = True
                break
        if partial_done or book.state["positions"].get(key) is None:
            continue
        pos = book.state["positions"].get(key)
        if pos is None:
            continue
        prelim.update_perp_risk(pos, mk, cfg_pos)
        plan = prelim.plan_perp_exit(pos, mk, now, cfg_pos)
        if plan:
            frac, reason = plan
            if reason == "TAKE_PROFIT_1" and pos.get("tp1_remaining_contracts"):
                contracts = min(float(pos["contracts"]), float(pos["tp1_remaining_contracts"]))
            else:
                contracts = pos["contracts"] if frac >= 0.999 else pos["contracts"] * frac
            requested = contracts
            try:
                row = _close_pos(key, pos, contracts, reason, extra={"fill_basis": "snapshot_mark"})
                done.append(row)
                if reason == "TAKE_PROFIT_1":
                    if row.get("partial") and not row.get("closed"):
                        pos["tp1_remaining_contracts"] = round(max(0.0, requested - float(row["contracts"])), 12)
                        pos["tp1_done"] = False
                    else:
                        pos["tp1_done"] = True
                        pos.pop("tp1_remaining_contracts", None)
                _snap(book, "FILL", now, marks, sfx, note=f"선물 {reason} {inst}")
            except Reject as e:
                _event(book, now, "EXIT_REJECTED", f"{inst} {reason} 거절: {e.code} {e.detail}")
    # v1.3: 이번 회차에 완전히 청산된 메이저 포지션은 같은 inst 24h 재진입 금지(쿨다운)
    for mkey in major_open_before:
        if mkey not in book.state["positions"]:
            inst_c = mkey.split(":", 1)[1] if ":" in mkey else mkey
            _set_major_cooldown(cfg, state, inst_c, now)
    # v1.4: 이번 회차에 완전히 청산된 과열 숏 포지션도 같은 inst 24h 재진입 금지
    for okey in overheat_open_before:
        if okey not in book.state["positions"]:
            inst_c = okey.split(":", 1)[1] if ":" in okey else okey
            _set_overheat_cooldown(cfg, state, inst_c, now)
    # v1.7: 이번 회차에 완전히 청산된 BEAR 숏 포지션도 같은 inst 24h 재진입 금지
    for bkey in bear_open_before:
        if bkey not in book.state["positions"]:
            inst_c = bkey.split(":", 1)[1] if ":" in bkey else bkey
            _set_bear_cooldown(cfg, state, inst_c, now)
    return done


# --------------------------------------------------------------------------
# 현물 포지션 관리
# --------------------------------------------------------------------------
def _refresh_cooldowns(state: dict, now: datetime) -> None:
    cd = state.get("cooldowns") or {}
    for m in list(cd.keys()):
        try:
            if to_kst(cd[m]) <= now:
                cd.pop(m, None)
        except Exception:  # noqa: BLE001
            cd.pop(m, None)


def _set_cooldown(state: dict, market: str, hours: float, now: datetime) -> None:
    state.setdefault("cooldowns", {})[market] = iso_kst(now + timedelta(hours=float(hours)))


def _refresh_major_cooldowns(state: dict, now: datetime) -> None:
    """v1.3: 메이저 슬리브 재진입 쿨다운(state.major_cooldowns inst → 해제 시각 KST) 만료분 정리."""
    cd = state.get("major_cooldowns") or {}
    for inst in list(cd.keys()):
        try:
            if to_kst(cd[inst]) <= now:
                cd.pop(inst, None)
        except Exception:  # noqa: BLE001
            cd.pop(inst, None)


def _set_major_cooldown(cfg: dict, state: dict, inst: str, now: datetime) -> None:
    mj = (cfg.get("perp") or {}).get("major") or {}
    hours = float((mj.get("entry") or {}).get("reentry_cooldown_hours", 24.0))
    state.setdefault("major_cooldowns", {})[inst] = iso_kst(now + timedelta(hours=hours))


def _refresh_bear_cooldowns(state: dict, now: datetime) -> None:
    """v1.7: BEAR 숏 슬리브 재진입 쿨다운(state.bear_short_cooldowns inst → 해제 시각 KST) 만료분 정리."""
    cd = state.get("bear_short_cooldowns") or {}
    for inst in list(cd.keys()):
        try:
            if to_kst(cd[inst]) <= now:
                cd.pop(inst, None)
        except Exception:  # noqa: BLE001
            cd.pop(inst, None)


def _set_bear_cooldown(cfg: dict, state: dict, inst: str, now: datetime) -> None:
    """v1.7: BEAR 숏 슬리브 청산 완료 뒤 같은 inst reentry_cooldown_hours(24h) 재진입 금지."""
    bsh = (cfg.get("perp") or {}).get("bear_short") or {}
    hours = float((bsh.get("entry") or {}).get("reentry_cooldown_hours", 24.0))
    state.setdefault("bear_short_cooldowns", {})[inst] = iso_kst(now + timedelta(hours=hours))


def _refresh_overheat_cooldowns(state: dict, now: datetime) -> None:
    """v1.4: 과열 숏 슬리브 재진입 쿨다운(state.overheat_short_cooldowns inst → 해제 시각 KST) 만료분 정리."""
    cd = state.get("overheat_short_cooldowns") or {}
    for inst in list(cd.keys()):
        try:
            if to_kst(cd[inst]) <= now:
                cd.pop(inst, None)
        except Exception:  # noqa: BLE001
            cd.pop(inst, None)


def _set_overheat_cooldown(cfg: dict, state: dict, inst: str, now: datetime) -> None:
    """v1.4: 과열 숏 슬리브 청산 완료 뒤 같은 inst reentry_cooldown_hours(24h) 재진입 금지."""
    osh = (cfg.get("perp") or {}).get("overheat_short") or {}
    hours = float((osh.get("entry") or {}).get("reentry_cooldown_hours", 24.0))
    state.setdefault("overheat_short_cooldowns", {})[inst] = iso_kst(now + timedelta(hours=hours))


def _apply_spot_sell(cfg: dict, state: dict, pos: dict, row: dict, reason: str, now: datetime) -> dict:
    """현물 매도 체결 뒤 포지션·통계 갱신. append 된 원장 줄은 건드리지 않고 별도 'realized' 줄을 더한다."""
    qty_before = float(pos["qty"])
    sold = float(row["qty"])
    frac = sold / qty_before if qty_before > 0 else 1.0
    cost_part = float(pos.get("cost_krw", 0.0)) * frac
    pnl = float(row.get("proceeds", 0.0)) - cost_part
    pnl_pct = pnl / cost_part * 100.0 if cost_part > 0 else 0.0
    pos["qty"] = qty_before - sold
    pos["cost_krw"] = float(pos.get("cost_krw", 0.0)) - cost_part
    st_ = state.setdefault("stats", {"realized_krw": 0.0, "closed": 0, "wins": 0, "losses": 0})
    st_["realized_krw"] = float(st_.get("realized_krw", 0.0)) + pnl
    out = {"pnl_krw": round(pnl, 4), "pnl_pct": round(pnl_pct, 3), "cost_basis_krw": round(cost_part, 4)}
    cd = cfg["risk"].get("cooldowns") or {}
    if reason in ("HARD_STOP", "TRAIL_STOP"):
        _set_cooldown(state, pos["market"], float(cd.get("after_stop_hours", 24.0)), now)
    elif reason == "SLOT_ROTATION":
        _set_cooldown(state, pos["market"], float(cd.get("after_rotation_hours", 12.0)), now)
    elif reason == "TIME_STOP":
        _set_cooldown(state, pos["market"], float(cd.get("after_time_stop_hours", 12.0)), now)
    if pos["qty"] <= max(qty_before * 1e-9, 1e-12):
        if pos in state["spot_positions"]:
            state["spot_positions"].remove(pos)
        out["closed"] = True
        st_["closed"] = int(st_.get("closed", 0)) + 1
        if pnl > 0:
            st_["wins"] = int(st_.get("wins", 0)) + 1
        else:
            st_["losses"] = int(st_.get("losses", 0)) + 1
    return out


def _manage_spots(cfg: dict, md, book: Book, state: dict, now: datetime, fx_info: dict, marks: dict,
                  qs: QuoteBook, tickers: dict, regime: dict, eval_fx: dict | None = None,
                  clock=None) -> list[dict]:
    rk = cfg["risk"]
    sfx = eval_fx if eval_fx is not None else fx_info
    done: list[dict] = []
    if not state["spot_positions"]:
        return done
    clock = clock or _make_order_clock(now)
    now_ms = ts_ms(now)
    prev = state["meta"].get("last_run_kst")
    prev_dt = to_kst(prev) if prev else (now - timedelta(minutes=int((rk.get("intrabar") or {}).get("minute_count", 60))))
    ib = rk.get("intrabar") or {}

    def _fresh_quote(venue: str, market: str):
        q = (_coinone_quote_safe(md, market, book, now) if venue == "coinone"
             else _upbit_quotes_safe(md, [market], book, now).get(market))
        if q:
            qs.put(q)
        return qs.get(venue, market)

    def _sell(pos: dict, qty: float, reason: str, note: str = "", extra: dict | None = None):
        market = pos["market"]
        venue = pos.get("venue", "upbit")          # v1.5: 매도는 보유 venue 에서만 (업비트/코인원)
        _fresh_quote(venue, market)
        order_ms = int(clock())          # 주문하는 순간의 실제 시각(회차 시작 시각 아님)
        try:
            row = book.spot_sell(venue, market, qty, qs, now, fx_info, reason=reason, is_entry=False,
                                 now_ms=order_ms, note=note, extra=extra)
        except Reject as e:
            _event(book, now, "EXIT_REJECTED", f"{market} {reason} 거절: {e.code} {e.detail}")
            return None
        realized = _apply_spot_sell(cfg, state, pos, row, reason, now)
        done.append(row)
        book._row("realized", now, ref_seq=row.get("seq"), market=market, coin=pos.get("coin"), reason=reason, **realized)
        _snap(book, "FILL", now, marks, sfx, note=f"현물 {reason} {market}")
        return row

    for pos in list(state["spot_positions"]):
        market, coin = pos["market"], pos["coin"]
        venue = pos.get("venue", "upbit")      # v1.5: 기존 포지션은 venue 키가 없으면 업비트
        q = qs.get(venue, market)
        bid = q["bids"][0][0] if (q and q.get("bids")) else None
        t = tickers.get(market) if venue == "upbit" else _coinone_ticker_safe(md, market)
        if t:
            px = float(t["trade_price"] if venue == "upbit" else t.get("last", bid or 0.0))
            mark_ok, mark_source = True, ("upbit_ticker" if venue == "upbit" else "coinone_ticker")
        elif bid is not None:
            # Fix B: v1/ticker 조회 실패 시 종목별 호가 최우선 매수호가로 대체(가격을 지어내지 않음)
            px = float(bid)
            mark_ok, mark_source = True, f"{venue}_orderbook"
        else:
            px = float(pos.get("last_price", pos["entry_price"]))
            mark_ok, mark_source = False, "last_price_only"
        pos["last_price"] = px
        # 2027-01-02: 호가·티커를 읽었으면 그 값을 mark 로, 끝내 못 읽었으면 직전 last_price 를 mark 로 넣지 않고
        # 참고 호가(직전 확인 시세)로만 남겨 확정 보류하게 한다(0원 평가 금지).
        if mark_ok:
            marks[f"{venue}:{coin}"] = float(bid) if bid else px
            _record_mark_ok(book, state, venue, coin, marks[f"{venue}:{coin}"], mark_source, now)
        else:
            _record_mark_fail(book, state, venue, coin, "SPOT_QUOTE_AND_TICKER_UNAVAILABLE")

        if regime.get("regime") == "CRASH" and rk.get("crash_liquidate", True):
            _sell(pos, pos["qty"], "BTC_CRASH_GUARD", note="BTC 급락 국면 방어 청산")
            continue

        triggers: list[dict] = []
        if ib.get("enabled", True):
            since = prev_dt
            opened = to_kst(pos["opened_at_kst"]) if pos.get("opened_at_kst") else None
            if opened is not None and opened > since:
                since = opened
            gap_min = max(0, int((now - since).total_seconds() // 60) + 1)
            count = min(200, max(int(ib.get("minute_count", 60) or 60), gap_min + 2))
            try:
                # v1.5: 코인원 보유 포지션의 장중 1분봉 트리거도 같은 KRW 종목의 업비트 1분봉을 가격 계열로 쓴다
                #      (체결은 항상 보유 venue=coinone 최우선 매수호가·실주문 호가로만 함 — ASSUMPTIONS §2-19 공개)
                mins = md.minute_candles(market, count=count, to=now)
                triggers = prelim.evaluate_intrabar_sequence(pos, mins, since, now, cfg)
            except Exception as e:  # noqa: BLE001
                _event(book, now, "INTRABAR_FALLBACK", f"{market} 1분봉 조회 실패 → 스냅샷 가격 대체: {e}")
        triggered = False
        partial_done = False
        for res in triggers:
            frac = float(res["fraction"])
            if res["reason"] == "TAKE_PROFIT_1" and pos.get("tp1_remaining_qty"):
                qty = min(float(pos["qty"]), float(pos["tp1_remaining_qty"]))
            else:
                qty = pos["qty"] if frac >= 0.999 else pos["qty"] * frac
            requested = qty
            row = _sell(pos, qty, res["reason"],
                        note=f"장중 1분봉 트리거 {res['trigger_kst']} ({res['fill_basis']})",
                        extra={"trigger_kst": res["trigger_kst"], "fill_basis": res["fill_basis"], "intrabar": True})
            if row is None:
                if res["reason"] == "TAKE_PROFIT_1":
                    pos["tp1_done"] = False
                elif res["reason"] == "TAKE_PROFIT_2":
                    pos["tp2_done"] = False
                break
            triggered = True
            if res["reason"] == "TAKE_PROFIT_1":
                if row.get("partial") and pos in state["spot_positions"]:
                    # 얇은 호가로 일부만 익절 — 남은 수량은 다음 회차에 새 호가로
                    pos["tp1_remaining_qty"] = round(max(0.0, requested - float(row["qty"])), 12)
                    pos["tp1_done"] = False
                else:
                    pos["tp1_done"] = True
                    pos.pop("tp1_remaining_qty", None)
            if pos not in state["spot_positions"]:
                break
            if row.get("partial"):
                partial_done = True
                break
        if pos not in state["spot_positions"]:
            continue
        if triggered or partial_done:
            # 같은 창에서 이미 TP/손절이 체결됐어도 남은 포지션의 스냅샷 가격 기준 판정은 건너뛴다
            continue
        prelim.update_risk_levels(pos, px, cfg)
        plan = prelim.plan_exit(pos, px, now, cfg)
        if plan:
            frac, reason = plan
            if reason == "TAKE_PROFIT_1" and pos.get("tp1_remaining_qty"):
                qty = min(float(pos["qty"]), float(pos["tp1_remaining_qty"]))
            else:
                qty = pos["qty"] if frac >= 0.999 else pos["qty"] * frac
            requested = qty
            row = _sell(pos, qty, reason, extra={"fill_basis": "snapshot_ticker"})
            if row is not None and reason == "TAKE_PROFIT_1":
                if row.get("partial") and pos in state["spot_positions"]:
                    pos["tp1_remaining_qty"] = round(max(0.0, requested - float(row["qty"])), 12)
                    pos["tp1_done"] = False
                else:
                    pos["tp1_done"] = True
                    pos.pop("tp1_remaining_qty", None)
            elif row is not None and reason == "TAKE_PROFIT_2":
                pos["tp2_done"] = True
    return done


# --------------------------------------------------------------------------
# 신규 진입 (현물 + 선물)
# --------------------------------------------------------------------------
def _ensure_okx_usdt(cfg: dict, md, book: Book, state: dict, now: datetime, fx_info: dict, qs: QuoteBook,
                     need_usdt: float, marks: dict, eval_fx: dict | None = None, clock=None) -> bool:
    """OKX USDT 가 모자라면 업비트 KRW-USDT 호가로 USDT 를 사서 TRC-20(가정)으로 전송한다.

    감사 피드백 2번: 매수 주문 직전에 KRW-USDT 호가를 다시 받고, 주문하는 순간의 실제 시각(clock)으로
    5초 신선도를 검사해 원장에 order_ts_ms·filled_at_ms·age_ts_ms·age_recv_ms 를 남긴다.
    """
    tx = cfg.get("transfers") or {}
    sfx = eval_fx if eval_fx is not None else fx_info
    if not tx.get("enabled", True):
        return False
    clock = clock or _make_order_clock(now)
    fx = float(fx_info["fx_krw"])
    have = book.asset_balance("okx", "USDT")
    pending = sum(float(t["amount"]) for t in book.state["transit"] if t["to_venue"] == "okx" and t["asset"] == "USDT")
    shortfall = need_usdt - (have + pending)
    if shortfall <= 0:
        return False
    krw_have = book.asset_balance("upbit", "KRW")
    q = _upbit_quotes_safe(md, ["KRW-USDT"], book, now).get("KRW-USDT")
    if q is None or not q.get("asks"):
        return False
    qs.put(q)
    ask = q["asks"][0][0]
    fee_r = fee_rates(cfg)["upbit"] + extra_rate(cfg)
    want_usdt = shortfall * 1.01 + 1.0
    budget = min(krw_have * 0.98, want_usdt * ask * (1.0 + fee_r))
    qty_usdt = budget / (ask * (1.0 + fee_r))
    qty_usdt = floor_step(qty_usdt, 0.0001)
    if qty_usdt < 10:
        return False
    order_ms = int(clock())          # 주문 직전 재조회한 호가를 주문 시점 기준으로 검사
    try:
        row = book.spot_buy("upbit", "KRW-USDT", qty_usdt, qs, now, fx_info, reason="PERP_FUNDING",
                            now_ms=order_ms, note="선물 증거금용 USDT 매수 (업비트 KRW-USDT)")
    except Reject as e:
        _event(book, now, "USDT_FUNDING_REJECTED", f"KRW-USDT 매수 거절: {e.code} {e.detail}")
        return False
    marks["upbit:USDT"] = q["bids"][0][0] if q.get("bids") else ask
    _snap(book, "FILL", now, marks, sfx, note="선물 증거금용 USDT 매수")
    bought = float(row["qty"])
    # 1-5 출금 수수료(2026-12-30 16:21 KST 간소화 합의안): 공식값 우선, 확인 불가(config 값 None) 시
    # 건당 2 USDT 상당액 공통 대체값 — core.resolve_withdrawal_fee 가 대체값·원장 표기 항목을 돌려준다.
    fee_info = resolve_withdrawal_fee("upbit", "USDT", str(tx.get("network") or ""),
                                      official_fee=tx.get("withdrawal_fee_usdt"), checked_kst=now)
    fee = float(fee_info["fee_coin"])
    net = round(bought - fee, 12)          # 거래소 규약: 출금 수수료는 보내는 수량에서 차감
    if net <= 0:
        _event(book, now, "TRANSFER_REJECTED", f"USDT 전송 거절: 출금 수수료 {fee} USDT ≥ 매수량 {bought}")
        return False
    note = (f"USDT 전송(가정: {tx.get('network')} · {tx.get('lock_minutes')}분 잠금 · 수수료 {fee:g} USDT"
            f" · 출처 {fee_info['source']})")
    if fee_info.get("marker"):
        note += (f" · {fee_info['marker']} · 확인 {iso_kst(now)} · 출금 거래소 upbit · 코인 USDT · "
                 f"네트워크 {tx.get('network')}")
    try:
        book.transfer("upbit", "okx", "USDT", net, fee, float(tx.get("lock_minutes", 15.0)), now, note=note)
    except Reject as e:
        _event(book, now, "TRANSFER_REJECTED", f"USDT 전송 거절: {e.code}")
        return False
    _event(book, now, "USDT_FUNDING_STARTED", f"USDT {bought:.4f} 매수 → OKX 전송({tx.get('lock_minutes')}분 잠금)")
    return True


# --------------------------------------------------------------------------
# 전략 v1.5: 코인원 KRW 풀 브릿지 (공정성 — 무비용 즉시 KRW 이동 없음)
#   업비트 KRW → (업비트 KRW-USDT 호가로) USDT 매수 0.05%+0.05% →
#   업비트→코인원 USDT TRC-20 전송: 15분 잠금(주최자 일반 기준), 업비트 출금 수수료 공식 0 USDT
#   (설정이 None 이면 core.resolve_withdrawal_fee 가 2 USDT 공통 대체값·원장 문구를 돌려준다) →
#   도착 전에는 coinone USDT 잔고 0 (transit 에만 계상 — 사용 불가) →
#   도착 후 코인원 KRW-USDT 매수호가로 USDT 매도(코인원 0% + 추가 0.05%) → 코인원 KRW 풀 확보.
#   * 1R 원장의 코인원 KRW 는 0원이라 이 함수는 1R 실거래 사이클에서 자동 호출하지 않는다(라우팅은
#     코인원 KRW 잔고가 부족하면 업비트로 폴백 — 무비용 이체 가정 없음). 2R 자금 배분·호출은 별도 결정 사항.
# --------------------------------------------------------------------------
def _bridge_coinone_usdt_to_krw(cfg: dict, md, book: Book, state: dict, now: datetime, fx_info: dict,
                                qs: QuoteBook, marks: dict, eval_fx: dict | None = None, clock=None) -> list[dict]:
    """도착한 코인원 USDT 를 코인원 KRW-USDT 매수호가로 팔아 KRW 로 바꾼다(수수료 0% + 추가 0.05%)."""
    sfx = eval_fx if eval_fx is not None else fx_info
    done: list[dict] = []
    have = book.asset_balance("coinone", "USDT")
    if have <= 1e-9:
        return done
    clock = clock or _make_order_clock(now)
    q = _coinone_quote_safe(md, "KRW-USDT", book, now)
    if q is None or not q.get("bids"):
        _event(book, now, "BRIDGE_REJECTED", "코인원 KRW-USDT 호가 없음 — USDT→KRW 전환 보류")
        return done
    qs.put(q)
    qty = floor_step(have, 0.0001)
    if qty <= 0:
        return done
    order_ms = int(clock())
    try:
        row = book.spot_sell("coinone", "KRW-USDT", qty, qs, now, fx_info, reason="COINONE_KRW_BRIDGE",
                             is_entry=False, now_ms=order_ms,
                             note="코인원 KRW 풀 조성 — 브릿지 USDT→KRW 매도 (코인원 수수료 0% + 추가 0.05%)")
    except Reject as e:
        _event(book, now, "BRIDGE_REJECTED", f"코인원 USDT→KRW 매도 거절: {e.code} {e.detail}")
        return done
    done.append(row)
    marks["coinone:USDT"] = float(q["bids"][0][0])
    _snap(book, "FILL", now, marks, sfx, note="코인원 브릿지 USDT→KRW")
    return done


def ensure_coinone_krw_bridge(cfg: dict, md, book: Book, state: dict, now: datetime, fx_info: dict,
                              qs: QuoteBook, need_krw: float, marks: dict,
                              eval_fx: dict | None = None, clock=None) -> dict:
    """코인원 KRW 풀이 need_krw 보다 적을 때 공정한 브릿지로 충전한다(전략 v1.5).

    단계(한 호출에서 가능한 데까지):
      1) 코인원에 도착한 USDT 가 있으면 코인원 KRW-USDT 매수호가로 매도 → KRW
      2) 충전 후에도 KRW 가 부족하고 진행 중 전송도 없으면:
         업비트 KRW-USDT 매수 → 업비트→코인원 USDT TRC-20 전송(출금 수수료·15분 잠금)
      3) 도착 전에는 사용 불가 — 다음 회차 `book.settle_transfers(now)` 가 transfer_in 을 남긴 뒤에만
         코인원 USDT→KRW 전환이 된다.

    반환: {"ok", "status", "converted": [...], "transfer": row|None, "usdt_bought": float,
           "withdrawal_fee_usdt": float, "pending_usdt": float, "coinone_krw": float}
    """
    sr = cfg.get("spot_routing") or {}
    tx = cfg.get("transfers") or {}
    res = {"ok": False, "status": "", "converted": [], "transfer": None, "usdt_bought": 0.0,
           "withdrawal_fee_usdt": 0.0, "pending_usdt": 0.0, "coinone_krw": 0.0}
    if not (sr.get("enabled", False) and sr.get("coinone_enabled", False)):
        res["status"] = "ROUTING_DISABLED"
        return res
    if not tx.get("enabled", True):
        res["status"] = "TRANSFERS_DISABLED"
        return res
    sfx = eval_fx if eval_fx is not None else fx_info
    clock = clock or _make_order_clock(now)
    fx = float(fx_info["fx_krw"])
    res["converted"] = _bridge_coinone_usdt_to_krw(cfg, md, book, state, now, fx_info, qs, marks,
                                                    eval_fx=sfx, clock=clock)
    have_krw = book.asset_balance("coinone", "KRW")
    pending_usdt = sum(float(t["amount"]) for t in book.state["transit"]
                       if t["to_venue"] == "coinone" and t["asset"] == "USDT")
    res["pending_usdt"] = pending_usdt
    if have_krw >= need_krw:
        res["ok"] = True
        res["status"] = "CONVERTED" if res["converted"] else "FUNDED"
        res["coinone_krw"] = book.asset_balance("coinone", "KRW")
        return res
    if pending_usdt * fx >= (need_krw - have_krw):
        res["status"] = "PENDING_TRANSFER"
        res["coinone_krw"] = have_krw
        return res
    shortfall_krw = max(0.0, need_krw - have_krw - pending_usdt * fx)
    krw_have = book.asset_balance("upbit", "KRW")
    q = _upbit_quotes_safe(md, ["KRW-USDT"], book, now).get("KRW-USDT")
    if q is None or not q.get("asks"):
        res["status"] = "NO_UPBIT_USDT_QUOTE"
        res["coinone_krw"] = have_krw
        return res
    qs.put(q)
    ask = float(q["asks"][0][0])
    fee_r = fee_rates(cfg)["upbit"] + extra_rate(cfg)
    # 업비트 매수 수수료·추가비용(0.10%)과 도착 뒤 코인원 매도 추가비용(0.05%)을 감안해 0.3% 여유를 더 산다
    want_krw = min(shortfall_krw * 1.003, krw_have * 0.98)
    qty_usdt = floor_step(want_krw / (ask * (1.0 + fee_r)), 0.0001)
    if qty_usdt < 10:
        res["status"] = "AMOUNT_TOO_SMALL"
        res["coinone_krw"] = have_krw
        return res
    order_ms = int(clock())
    try:
        buy = book.spot_buy("upbit", "KRW-USDT", qty_usdt, qs, now, fx_info, reason="COINONE_KRW_BRIDGE",
                            now_ms=order_ms, note="코인원 KRW 풀 조성 — 업비트 KRW-USDT USDT 매수")
    except Reject as e:
        _event(book, now, "BRIDGE_REJECTED", f"코인원 브릿지 USDT 매수 거절: {e.code} {e.detail}")
        res["status"] = "BUY_REJECTED"
        res["coinone_krw"] = have_krw
        return res
    marks["upbit:USDT"] = float(q["bids"][0][0]) if q.get("bids") else ask
    _snap(book, "FILL", now, marks, sfx, note="코인원 브릿지용 USDT 매수")
    bought = float(buy["qty"])
    res["usdt_bought"] = bought
    fee_info = resolve_withdrawal_fee("upbit", "USDT", str(tx.get("network") or ""),
                                      official_fee=tx.get("withdrawal_fee_usdt"), checked_kst=now)
    fee = float(fee_info["fee_coin"])
    res["withdrawal_fee_usdt"] = fee
    net = round(bought - fee, 12)
    if net <= 0:
        _event(book, now, "TRANSFER_REJECTED", f"코인원 브릿지 USDT 전송 거절: 출금 수수료 {fee} USDT ≥ 매수량 {bought}")
        res["status"] = "TRANSFER_REJECTED"
        res["coinone_krw"] = have_krw
        return res
    lock_min = float(tx.get("lock_minutes", 15.0))
    note = (f"USDT 전송(가정: {tx.get('network')} 연결 · {lock_min:g}분 잠금 · 수수료 {fee:g} USDT · 출처 {fee_info['source']}"
            f" · 코인원 KRW 풀 브릿지)")
    if fee_info.get("marker"):
        note += (f" · {fee_info['marker']} · 확인 {iso_kst(now)} · 출금 거래소 upbit · 코인 USDT · "
                 f"네트워크 {tx.get('network')}")
    try:
        tx_row = book.transfer("upbit", "coinone", "USDT", net, fee, lock_min, now, note=note)
    except Reject as e:
        _event(book, now, "TRANSFER_REJECTED", f"코인원 브릿지 USDT 전송 거절: {e.code}")
        res["status"] = "TRANSFER_REJECTED"
        res["coinone_krw"] = have_krw
        return res
    res["transfer"] = tx_row
    res["ok"] = False
    res["status"] = "TRANSFER_STARTED"
    res["coinone_krw"] = have_krw
    _event(book, now, "COINONE_BRIDGE_STARTED",
           f"코인원 KRW 풀 브릿지: 업비트 KRW-USDT 로 USDT {bought:.4f} 매수 → 코인원 TRC-20 전송"
           f"(수수료 {fee:g} USDT · {lock_min:g}분 잠금, 도착 전 사용 불가)")
    return res


def _enter_spots(cfg: dict, md, book: Book, state: dict, now: datetime, fx_info: dict, marks: dict,
                 qs: QuoteBook, tickers: dict, regime: dict, passed: list[dict],
                 eval_fx: dict | None = None, clock=None) -> list[dict]:
    rk = cfg["risk"]
    sfx = eval_fx if eval_fx is not None else fx_info
    done: list[dict] = []
    if regime.get("regime") == "CRASH":
        return done
    # 이익 락(v1.1): STOP_NEW · PROFIT_TRAIL(고점 추적 중) · LIQUIDATED 모두 신규 진입 금지
    if state["meta"].get("round_lock"):
        return done
    # v1.1 ② 이벤트 창(예: 1/8 미국 고용보고서 22:00~23:00 KST) 에는 신규 진입만 금지 — 보유 관리·청산은 정상
    if _note_entry_cooldown(cfg, book, state, now, "현물"):
        return done
    tbl = regime["table"]
    max_pos = int(tbl["max_positions"])
    ok_guard, why_guard = _entry_guard_ok(cfg, "spot")
    if not ok_guard:
        _event(book, now, "ENTRY_GUARD_OFF", f"현물 신규 진입 중지: {why_guard}")
        return done
    clock = clock or _make_order_clock(now)
    now_ms = ts_ms(now)
    _refresh_cooldowns(state, now)
    cd = state.get("cooldowns") or {}
    held = {p["market"] for p in state["spot_positions"]}

    # 정체 슬롯 회전 (슬롯이 정확히 가득 찼을 때만 — 예비 v1.3.1 가드 유지)
    if prelim.rotation_allowed(len(state["spot_positions"]), max_pos):
        view = {"positions": state["spot_positions"], "cooldowns": cd}
        for pos, cand in prelim.plan_rotation(view, passed, tickers, now, cfg):
            pven = pos.get("venue", "upbit")        # v1.5: 매도는 보유 venue 에서만
            q = (_coinone_quote_safe(md, pos["market"], book, now) if pven == "coinone"
                 else _upbit_quotes_safe(md, [pos["market"]], book, now).get(pos["market"]))
            if q:
                qs.put(q)
            order_ms = int(clock())
            try:
                row = book.spot_sell(pven, pos["market"], pos["qty"], qs, now, fx_info, reason="SLOT_ROTATION",
                                     is_entry=False, now_ms=order_ms,
                                     note=f"정체 슬롯 교체 → {cand['coin']} 대기 (보유 {float(pos.get('score', 0)):.1f} / 후보 {float(cand['score']):.1f})")
            except Reject as e:
                _event(book, now, "EXIT_REJECTED", f"{pos['market']} SLOT_ROTATION 거절: {e.code}")
                continue
            realized = _apply_spot_sell(cfg, state, pos, row, "SLOT_ROTATION", now)
            done.append(row)
            book._row("realized", now, ref_seq=row.get("seq"), market=pos["market"], coin=pos.get("coin"),
                      reason="SLOT_ROTATION", **realized)
            _snap(book, "FILL", now, marks, sfx, note=f"현물 SLOT_ROTATION {pos['market']}")
            held.discard(pos["market"])

    held = {p["market"] for p in state["spot_positions"]}
    min_order_krw = float(rk.get("min_order_krw", 100000))
    sr = cfg.get("spot_routing") or {}
    sr_on = bool(sr.get("enabled", False) and sr.get("coinone_enabled", False))
    allow_set = {str(x).upper() for x in (sr.get("coinone_allowlist") or [])}
    for cand in passed:
        if len(state["spot_positions"]) >= max_pos:
            break
        m = cand["market"]
        if m in held or m in cd:
            continue
        val = book.valuation(marks, fx_info)
        equity_now = float(val["equity_krw"])
        invested_now = sum(d["value_krw"] for d in val["coins"])      # v1.5: 전 거래소 현물 평가 합(코인원 포함)
        cash_now = book.asset_balance("upbit", "KRW")
        budget = st.spot_slot_budget(cand, equity_now, invested_now, cash_now, tbl, cfg)
        if budget < min_order_krw:
            continue
        # 감사 피드백 2번: 신규 진입 주문 **직전에 호가를 다시 받아** 주문하는 순간의 시각(clock)으로
        # 발행시각·수신시각 모두 0 <= 나이 <= 5초인지 검사한다(회차 시작 시각 기준은 폐기).
        # 감사 2b: 한 종목 호가 조회가 예외로 실패해도 그 종목만 건너뛰고 다음 후보로 계속한다.
        q = _upbit_quotes_safe(md, [m], book, now).get(m)
        if q is None or not q.get("asks"):
            _event(book, now, "ENTRY_REJECTED", f"{m} 매수 거절: NO_QUOTE (주문 직전 호가 재조회 실패)")
            continue
        qs.put(q)

        # ---- 전략 v1.5: 코인원 0% KRW 현물 스마트 라우팅 ----
        # allowlist 종목만 비교한다(그 외 종목은 기존처럼 업비트 — 어댑터 호출·원장 줄 없음).
        venue = "upbit"
        route = None
        if sr_on and str(cand.get("coin", "")).upper() in allow_set:
            co_q = _coinone_quote_safe(md, m, book, now)
            co_tk = _coinone_ticker_safe(md, m) if co_q is not None else None
            pick = st.pick_spot_venue(cfg, cand.get("coin", ""), q, co_q, tickers.get(m), co_tk,
                                      budget_krw=budget, now_ms=int(clock()))
            route = pick
            if pick["venue"] == "coinone":
                co_cash = book.asset_balance("coinone", "KRW")
                budget_co = st.spot_slot_budget(cand, equity_now, invested_now, co_cash, tbl, cfg)
                if budget_co >= min_order_krw and co_q is not None:
                    venue = "coinone"
                    budget = budget_co
                    q = co_q
                    qs.put(q)
                else:
                    # 공정성: 무비용 즉시 원화 이동 같은 지름길 없음 — 코인원 KRW 풀이 없으면 업비트로 폴백한다.
                    _event(book, now, "SPOT_ROUTE_FALLBACK",
                           f"{m} 코인원 라우팅 조건(실효 {pick.get('coinone_edge_pct')}%p 유리)이지만 "
                           f"코인원 KRW 풀 부족(보유 {co_cash:,.0f}원 · 최소 주문 {min_order_krw:,.0f}원) — "
                           f"무비용 이체 없이 업비트로 폴백(브릿지 미실행)")
                    route = {**pick, "fallback": "COINONE_KRW_INSUFFICIENT"}

        ask1 = float(q["asks"][0][0])
        fee_r = fee_rates(cfg)[venue] + extra_rate(cfg)
        qty = floor_step(budget / (ask1 * (1.0 + fee_r)), 0.00000001)
        if qty <= 0:
            continue
        order_ms = int(clock())
        ex_extra = {"score": cand["score"], "score_pre_flow": cand.get("score_pre_flow", cand["score"]),
                    "score_parts": cand.get("score_parts"),
                    "spread_pct": cand.get("spread_pct"), "book_impact_pct": cand.get("book_impact_pct"),
                    "whale_flow": cand.get("whale_flow"), "okx_crowding": cand.get("okx_crowding")}
        if venue == "coinone" and route is not None:
            # 코인원 0% 현물 라우팅 기록 — 수수료 0.0% + 추가비용 0.05% 는 core.Book 이 원장에 남긴다.
            ex_extra.update({"spread_pct": route.get("coinone_spread_pct"),
                             "book_impact_pct": route.get("checks", {}).get("depth_impact_pct"),
                             "routed_venue": "coinone", "route_edge_pct": route.get("coinone_edge_pct"),
                             "coinone_vol24_krw": route.get("coinone_vol24_krw"),
                             "upbit_eff_cost_krw": route.get("upbit_eff_cost_krw"),
                             "coinone_eff_cost_krw": route.get("coinone_eff_cost_krw")})
        try:
            row = book.spot_buy(venue, m, qty, qs, now, fx_info, reason="ENTRY_SIGNAL", now_ms=order_ms,
                                lot_step=0.00000001, extra=ex_extra)
        except Reject as e:
            _event(book, now, "ENTRY_REJECTED", f"{m} 매수 거절: {e.code} {e.detail}")
            continue
        done.append(row)
        hard = float(rk["hard_stop_pct"]) / 100.0
        # 전략 v1.8 (2027-01-02): 국면별 수익보호 잠금 — 이 신규 진입의 트리거·하한을 포지션에 고정한다.
        # 다음 신규 진입부터 적용(소급 없음): 이 키가 없는 기존 보유 포지션은 기본 8.0→2.0 을 쓴다.
        pl_trig, pl_floor = st.profit_lock_params(cfg, regime.get("regime"))
        pos = {
            "venue": venue, "market": m, "coin": cand["coin"], "qty": float(row["qty"]),
            "entry_price": float(row["price"]), "entry_price_eff": float(row["price"]) * (1.0 + fee_r),
            "cost_krw": float(row["total_cost"]), "opened_at_kst": iso_kst(now),
            "peak_price": float(row["price"]), "stop_price": round(float(row["price"]) * (1.0 - hard), 8),
            "tp1_done": False, "tp2_done": False, "score": cand["score"],
            "vpd": cand.get("vpd"), "wpi5": cand.get("wpi5"), "vwpi5": cand.get("vwpi5"),
            "vol_ratio": cand.get("vol_ratio"), "chg24": cand.get("chg24"), "rs_pct": cand.get("rs_pct"),
            "spread_pct": cand.get("spread_pct") if venue == "upbit" else (route or {}).get("coinone_spread_pct"),
            "book_impact_pct": cand.get("book_impact_pct"),
            "regime_at_entry": regime.get("regime"),
            "entry_regime": regime.get("regime"),
            "profit_lock_trigger_pct": pl_trig, "profit_lock_floor_pct": pl_floor,
            "last_price": float(row["price"]),
            "entry_quote_id": row.get("quote_id"),
        }
        if venue == "coinone" and route is not None:
            pos["route_edge_pct"] = route.get("coinone_edge_pct")
        state["spot_positions"].append(pos)
        held.add(m)
        marks[f"{venue}:{cand['coin']}"] = float(q["bids"][0][0]) if q.get("bids") else ask1
        _record_mark_ok(book, state, venue, cand["coin"], marks[f"{venue}:{cand['coin']}"],
                        f"{venue}_orderbook", now)
        _snap(book, "FILL", now, marks, sfx, note=f"현물 진입 {m} score {cand['score']}" + (" [coinone]" if venue == "coinone" else ""))
    return done


def _enter_perps(cfg: dict, md, book: Book, state: dict, now: datetime, fx_info: dict, marks: dict,
                 qs: QuoteBook, regime: dict, scan_rows: list[dict],
                 eval_fx: dict | None = None, clock=None) -> list[dict]:
    pk = cfg["perp"]
    sfx = eval_fx if eval_fx is not None else fx_info
    done: list[dict] = []
    if not pk.get("enabled") or regime.get("regime") == "CRASH":
        return done
    if state["meta"].get("round_lock"):
        return done
    # v1.1 ② 이벤트 창에는 신규 선물 진입·증거금 USDT 매수(_ensure_okx_usdt) 모두 차단 — 보유 관리·청산은 정상
    if _note_entry_cooldown(cfg, book, state, now, "선물·증거금 USDT 매수"):
        return done
    ok_guard, why_guard = _entry_guard_ok(cfg, "perp")
    if not ok_guard:
        _event(book, now, "ENTRY_GUARD_OFF", f"선물 신규 진입 중지: {why_guard}")
        return done
    clock = clock or _make_order_clock(now)
    now_ms = ts_ms(now)
    fx = float(fx_info["fx_krw"])
    okx_swaps = md.okx_swaps()
    okx_tickers = md.okx_swap_tickers()
    okx_oi = md.okx_open_interest()
    if not (okx_swaps and okx_tickers and okx_oi):
        _event(book, now, "OKX_DATA_FALLBACK", "OKX 공개 데이터 일부 실패 — 선물 신규 진입 보류")
        return done
    max_pos = int(pk.get("max_positions", 2))
    open_coins = {p["coin"] for p in book.state["positions"].values()}
    if len(book.state["positions"]) >= max_pos:
        return done

    # 후보 사전 목록: short(예비 build_short_candidates 하드필터) + long(현물 통과 후보 중 강한 것)
    # v1.3: 알트 선물 후보에서 메이저 코인(BTC/ETH/SOL)은 제외 — 메이저 슬리브와 중복·판별 모호성 방지
    mj = pk.get("major") or {}
    major_on = bool(mj.get("enabled", False))
    major_set = set(st.major_inst_ids(cfg))
    major_coins = {str(x).split("-")[0].upper() for x in major_set}
    # v1.4: 과열 반전 숏 슬리브 — 1차 게이트(국면 BULL·메이저 제외·급등·윗꼬리·거래량비) 통과 종목의 호가도 조회한다
    osh = pk.get("overheat_short") or {}
    osh_on = bool(osh.get("enabled", False))
    osh_pre = st.overheat_short_prelist(cfg, regime, scan_rows, okx_swaps) if osh_on else []
    # v1.7: BEAR 네이티브 OKX 숏 슬리브 — 국면 BEAR 일 때 OKX 스왑을 직접 스캔한 1차 게이트 통과 종목의 호가도 조회한다
    bsh = pk.get("bear_short") or {}
    bsh_on = bool(bsh.get("enabled", False))
    _held_insts_pre = [p.get("inst_id") for p in book.state["positions"].values()]
    bsh_pre = st.bear_short_prelist(cfg, regime, okx_swaps, okx_tickers, okx_oi,
                                    held_insts=_held_insts_pre) if bsh_on else []
    short_base = prelim.build_short_candidates(md, cfg, scan_rows, okx_swaps, okx_tickers, okx_oi) \
        if (pk.get("short") or {}).get("enabled", False) else []
    short_base = [c for c in short_base if float(c.get("score_short", 0)) >= float(pk["short"].get("min_score", 65.0))
                  and str(c.get("okx_inst")) not in major_set and str(c.get("coin", "")).upper() not in major_coins]
    long_base = st.build_long_candidates_finals(cfg, scan_rows, okx_swaps, okx_tickers, okx_oi, regime, {}, now_ms, 0.0) \
        if (pk.get("long") or {}).get("enabled", False) else []
    long_base = [c for c in long_base if str(c.get("okx_inst")) not in major_set
                 and str(c.get("coin", "")).upper() not in major_coins]
    insts = []
    for c in short_base[:12] + long_base[:12]:
        inst = c["okx_inst"]
        if inst not in insts:
            insts.append(inst)
    if major_on:      # v1.3: 메이저 3종목 호가도 같은 경로로 조회(ctVal 확인 실패 시 종목만 건너뜀)
        for inst in st.major_inst_ids(cfg):
            if inst not in insts:
                insts.append(inst)
    if osh_on:        # v1.4: 과열 숏 1차 게이트 통과 종목 호가도 같은 경로로 조회
        for pre in osh_pre:
            if pre["okx_inst"] not in insts:
                insts.append(pre["okx_inst"])
    if bsh_on:        # v1.7: BEAR 숏 1차 게이트 통과 종목 호가도 같은 경로로 조회
        for pre in bsh_pre:
            if pre["okx_inst"] not in insts:
                insts.append(pre["okx_inst"])
    okx_quotes: dict[str, dict] = {}
    for inst in insts:
        sw_c = okx_swaps.get(str(inst).split("-")[0].upper()) or {}
        if float(sw_c.get("ct_val") or 0) <= 0:
            _event(book, now, "CTVAL_UNAVAILABLE",
                   f"{inst} ctVal 확인 불가(OKX instruments) — 선물 신규 진입 안 함 (감사 피드백 1번)")
            continue
        q = _okx_quote_safe(md, inst, book=book, now=now)
        if q:
            okx_quotes[inst] = q
            qs.put(q)
    # 후보 깊이 점검은 "지금" 기준 시각(clock)으로 — 회차 시작 시각으로 재면 방금 받은 호가가 음수 나이가 된다
    eval_ms = int(clock())

    val = book.valuation(marks, fx_info)
    equity_now = float(val["equity_krw"])
    margin_used_krw = sum(float(p.get("margin_usdt", 0.0)) for p in book.state["positions"].values()) * fx
    budget_krw = st.perp_margin_budget(equity_now, margin_used_krw, cfg)
    if budget_krw <= 0:
        return done
    margin_usd_slot = budget_krw / fx

    shorts = st.build_short_candidates_finals(md, cfg, scan_rows, okx_swaps, okx_tickers, okx_oi, regime,
                                              okx_quotes, eval_ms, margin_usd_slot)
    shorts = [c for c in shorts if str(c.get("okx_inst")) not in major_set
              and str(c.get("coin", "")).upper() not in major_coins]
    longs = st.finish_long_candidates(md, cfg, long_base, okx_quotes, eval_ms, margin_usd_slot)
    longs = [c for c in longs if str(c.get("okx_inst")) not in major_set
             and str(c.get("coin", "")).upper() not in major_coins]
    # v1.4: 과열 숏 슬리브 후보 — 1슬롯(10%) 상한·이미 보유 중이면 추가 진입 금지, 메이저 다음·알트보다 먼저
    osh_cands: list[dict] = []
    if osh_on:
        _refresh_overheat_cooldowns(state, now)
        osh_held = sum(1 for p in book.state["positions"].values()
                       if st._sleeve_name(p) == st.OVERHEAT_SHORT_SLEEVE)
        if osh_held < int(osh.get("max_positions", 1)):
            osh_slot_margin_krw = min(float(budget_krw),
                                      equity_now * float(osh.get("margin_pct_per_slot", 10.0)) / 100.0)
            try:
                osh_cands = st.build_overheat_short_candidates(
                    md, cfg, regime, scan_rows, okx_swaps, okx_tickers, okx_oi, okx_quotes, eval_ms,
                    osh_slot_margin_krw, fx, state.get("overheat_short_cooldowns") or {})
            except Exception as e:  # noqa: BLE001
                osh_cands = []
                _event(book, now, "OVERHEAT_SHORT_SCAN_FAILED",
                       f"과열 숏 슬리브 후보 계산 실패 — 이번 회차 과열 숏 진입 없음: {type(e).__name__}: {e}")
        # 기존 알트 숏·롱 후보에서는 과열 숏 후보와 같은 종목을 제외한다(중복 진입 금지)
        osh_insts = {c["okx_inst"] for c in osh_cands}
        osh_coins = {str(c["coin"]).upper() for c in osh_cands}
        shorts = [c for c in shorts if str(c.get("okx_inst")) not in osh_insts
                  and str(c.get("coin", "")).upper() not in osh_coins]
        longs = [c for c in longs if str(c.get("okx_inst")) not in osh_insts
                 and str(c.get("coin", "")).upper() not in osh_coins]
    # v1.7: BEAR 네이티브 OKX 숏 슬리브 후보 — 1슬롯(15%) 상한·이미 보유 중이면 추가 진입 금지, 메이저 다음·알트보다 먼저
    bear_cands: list[dict] = []
    if bsh_on:
        _refresh_bear_cooldowns(state, now)
        bear_held = sum(1 for p in book.state["positions"].values()
                        if st._sleeve_name(p) == st.BEAR_SHORT_SLEEVE)
        if bear_held < int(bsh.get("max_positions", 1)):
            bear_slot_margin_krw = min(float(budget_krw),
                                       equity_now * float(bsh.get("margin_pct_per_slot", 15.0)) / 100.0)
            try:
                bear_cands = st.build_bear_short_candidates(
                    md, cfg, regime, okx_swaps, okx_tickers, okx_oi, okx_quotes, eval_ms,
                    bear_slot_margin_krw, fx, state.get("bear_short_cooldowns") or {},
                    held_insts=[p.get("inst_id") for p in book.state["positions"].values()])
            except Exception as e:  # noqa: BLE001
                bear_cands = []
                _event(book, now, "BEAR_SHORT_SCAN_FAILED",
                       f"BEAR 숏 슬리브 후보 계산 실패 — 이번 회차 BEAR 숏 진입 없음: {type(e).__name__}: {e}")
        # 기존 알트 숏·롱 후보에서는 BEAR 숏 후보와 같은 종목을 제외한다(중복 진입 금지)
        bsh_insts = {c["okx_inst"] for c in bear_cands}
        bsh_coins = {str(c["coin"]).upper() for c in bear_cands}
        shorts = [c for c in shorts if str(c.get("okx_inst")) not in bsh_insts
                  and str(c.get("coin", "")).upper() not in bsh_coins]
        longs = [c for c in longs if str(c.get("okx_inst")) not in bsh_insts
                 and str(c.get("coin", "")).upper() not in bsh_coins]
    # v1.3: 메이저 슬리브 후보 — 1슬롯(15%) 상한·이미 보유 중이면 추가 진입 금지, 알트 후보보다 먼저
    major_cands: list[dict] = []
    if major_on:
        _refresh_major_cooldowns(state, now)
        major_held = sum(1 for p in book.state["positions"].values()
                         if st.is_major_inst(cfg, p.get("inst_id")))
        if major_held < int(mj.get("max_positions", 1)):
            slot_margin_krw = min(float(budget_krw),
                                  equity_now * float(mj.get("margin_pct_per_slot", 15.0)) / 100.0)
            try:
                major_cands = st.build_major_candidates(
                    md, cfg, regime, okx_swaps, okx_tickers, okx_oi, okx_quotes, eval_ms,
                    slot_margin_krw, fx, state.get("major_cooldowns") or {})
            except Exception as e:  # noqa: BLE001
                major_cands = []
                _event(book, now, "MAJOR_SCAN_FAILED",
                       f"메이저 슬리브 후보 계산 실패 — 이번 회차 메이저 진입 없음: {type(e).__name__}: {e}")
    alt = [("short", c, float(c.get("score_short", 0))) for c in shorts] + \
          [("long", c, float(c.get("score_long", 0))) for c in longs]
    alt.sort(key=lambda x: -x[2])
    cands = [(c["side"], c, 0.0) for c in major_cands] + [("short", c, 0.0) for c in osh_cands] + \
            [("short", c, 0.0) for c in bear_cands] + alt
    if major_cands or major_on:
        state.setdefault("signal_state", {})["major_top"] = [
            {"coin": c.get("coin"), "okx_inst": c.get("okx_inst"), "side": c.get("side"),
             "signal": c.get("signal")} for c in major_cands[:5]]
    if osh_cands or osh_on:
        state.setdefault("signal_state", {})["overheat_short_top"] = [
            {"coin": c.get("coin"), "okx_inst": c.get("okx_inst"), "side": c.get("side"),
             "signal": c.get("signal"), "funding_pct_8h": c.get("funding_pct_8h"),
             "spread_pct": c.get("spread_pct"), "book_impact_pct": c.get("book_impact_pct")}
            for c in osh_cands[:5]]
    if bear_cands or bsh_on:
        state.setdefault("signal_state", {})["bear_short_top"] = [
            {"coin": c.get("coin"), "okx_inst": c.get("okx_inst"), "side": c.get("side"),
             "score_bear": c.get("score_bear"), "funding_pct_8h": c.get("funding_pct_8h"),
             "retail_ls": (c.get("signal") or {}).get("retail_ls"),
             "top_ls": (c.get("signal") or {}).get("top_ls"),
             "chg24_roll": (c.get("signal") or {}).get("chg24_roll"),
             "spread_pct": c.get("spread_pct"), "book_impact_pct": c.get("book_impact_pct")}
            for c in bear_cands[:5]]
    state.setdefault("signal_state", {})["short_top"] = [
        {k: c.get(k) for k in ("coin", "score_short", "okx_inst", "funding_pct_8h", "funding_pct_day",
                               "book_impact_pct", "spread_pct")} for c in shorts[:5]]
    state["signal_state"]["long_top"] = [
        {k: c.get(k) for k in ("coin", "score_long", "okx_inst", "funding_pct_8h", "funding_pct_day",
                               "book_impact_pct", "spread_pct")} for c in longs[:5]]

    for side, c, score in cands:
        if len(book.state["positions"]) >= max_pos:
            break
        coin = str(c["coin"]).upper()
        if coin in open_coins:
            continue
        inst = c["okx_inst"]
        is_major = (c.get("sleeve") == st.MAJOR_SLEEVE) or (inst in major_set)
        is_overheat = str(c.get("sleeve") or "") == st.OVERHEAT_SHORT_SLEEVE
        is_bear = str(c.get("sleeve") or "") == st.BEAR_SHORT_SLEEVE
        if is_major:
            held_major = sum(1 for p in book.state["positions"].values()
                             if st.is_major_inst(cfg, p.get("inst_id")))
            if held_major >= int(mj.get("max_positions", 1)):
                continue
        if is_overheat:
            if str(regime.get("regime")) != str(osh.get("require_btc_regime", "BULL")):
                continue
            held_osh = sum(1 for p in book.state["positions"].values()
                           if st._sleeve_name(p) == st.OVERHEAT_SHORT_SLEEVE)
            if held_osh >= int(osh.get("max_positions", 1)):
                continue
        if is_bear:
            if str(regime.get("regime")) != str(bsh.get("require_btc_regime", "BEAR")):
                continue
            held_bear = sum(1 for p in book.state["positions"].values()
                            if st._sleeve_name(p) == st.BEAR_SHORT_SLEEVE)
            if held_bear >= int(bsh.get("max_positions", 1)):
                continue
        # v1.4: 과열 숏 슬리브는 공유 풀 안에서 10% 슬롯(고정 2배) — 증거금을 후보별로 따로 계산한다
        slot_margin_usd = margin_usd_slot
        if is_overheat:
            slot_margin_usd = min(float(budget_krw),
                                  equity_now * float(osh.get("margin_pct_per_slot", 10.0)) / 100.0) / fx
        elif is_bear:
            slot_margin_usd = min(float(budget_krw),
                                  equity_now * float(bsh.get("margin_pct_per_slot", 15.0)) / 100.0) / fx
        sw = okx_swaps.get(coin) or {}
        # 감사 피드백 1번: ctVal 을 OKX instruments 에서 확인할 수 없으면 새로 진입하지 않는다(명확한 거부 사유 기록).
        ct_val = float(sw.get("ct_val") or 0)
        lot = float(sw.get("lot_sz") or 0)
        min_sz = float(sw.get("min_sz") or 0)
        if ct_val <= 0:
            _event(book, now, "CTVAL_UNAVAILABLE",
                   f"{inst} ctVal 확인 불가(OKX instruments) — 선물 신규 진입 안 함 (감사 피드백 1번)")
            continue
        # 감사 피드백 2번: 주문 직전에 호가를 다시 받는다(ctVal → 코인 수 변환은 okx_quote 가 한다).
        q = _okx_quote_safe(md, inst, book=book, now=now)
        if q is None or not q.get("asks") or not q.get("bids"):
            _event(book, now, "ENTRY_REJECTED", f"{inst} {side} 진입 거절: NO_QUOTE (주문 직전 호가 재조회 실패)")
            continue
        if q.get("ct_val") is not None and abs(float(q["ct_val"]) - ct_val) > 1e-12:
            _event(book, now, "CTVAL_MISMATCH",
                   f"{inst} 호가 ctVal {q.get('ct_val')} ≠ instruments ctVal {ct_val} — 선물 신규 진입 안 함")
            continue
        qs.put(q)
        top_px = float(q["asks"][0][0]) if side == "long" else float(q["bids"][0][0])
        # 계약 수 추정 → 구간표(position-tiers)에서 mmr·maxLever 조회 (확인 시각 기록)
        lev_est = st.major_leverage_for(cfg, c, regime) if is_major else (
            st.overheat_short_leverage(cfg) if is_overheat else (
                st.bear_short_leverage(cfg) if is_bear else float(pk.get("leverage", 2.0))))
        est_contracts = (slot_margin_usd * lev_est) / (top_px * ct_val)
        tier = md.okx_tier_for(inst, est_contracts, checked_ms=now_ms)
        if tier is None:
            _event(book, now, "LEVERAGE_NOT_CHECKED", f"{inst} 포지션 구간표 조회 실패 — 진입 안 함 (3-3)")
            continue
        if is_major:
            lev = st.major_leverage_for(cfg, c, regime)
            if float(tier.get("max_lever") or 0) > 0:
                lev = min(lev, float(tier["max_lever"]))
        elif is_overheat:
            lev = st.overheat_short_leverage(cfg)
            if float(tier.get("max_lever") or 0) > 0:
                lev = min(lev, float(tier["max_lever"]))
        elif is_bear:
            lev = st.bear_short_leverage(cfg)
            if float(tier.get("max_lever") or 0) > 0:
                lev = min(lev, float(tier["max_lever"]))
        else:
            lev = st.perp_leverage_for(cfg, score, regime.get("regime"), tier)
        spec = {"ct_val": ct_val, "lot_sz": lot, "min_sz": min_sz, "mmr": float(tier["mmr"]),
                "max_lever": float(tier["max_lever"]), "lever_checked_ms": int(tier["checked_ms"]),
                "tier": tier.get("tier"), "margin_mode": pk.get("margin_mode", "isolated")}
        notional_usd = slot_margin_usd * lev
        contracts = floor_step(notional_usd / (top_px * ct_val), lot) if lot > 0 else notional_usd / (top_px * ct_val)
        if contracts < max(min_sz, 1e-12):
            continue
        need_usdt = (contracts * ct_val * top_px) / lev + (contracts * ct_val * top_px) * (
            fee_rates(cfg)["okx"] + extra_rate(cfg))
        # USDT 부족 → 업비트에서 USDT 매수·전송(잠금) 후 다음 회차부터 거래
        if book.asset_balance("okx", "USDT") + 1e-9 < need_usdt:
            _ensure_okx_usdt(cfg, md, book, state, now, fx_info, qs, need_usdt, marks, eval_fx=sfx, clock=clock)
            break
        order_ms = int(clock())
        if is_major:
            open_reason = "MAJOR_LONG_ENTRY" if side == "long" else "MAJOR_SHORT_ENTRY"
            open_extra = {"sleeve": st.MAJOR_SLEEVE, "signal": c.get("signal"),
                          "funding_pct_8h": c.get("funding_pct_8h"),
                          "funding_pct_day": c.get("funding_pct_day"),
                          "book_impact_pct": c.get("book_impact_pct"), "spread_pct": c.get("spread_pct")}
        elif is_overheat:
            open_reason = "OVERHEAT_SHORT_ENTRY"
            open_extra = {"sleeve": st.OVERHEAT_SHORT_SLEEVE, "signal": c.get("signal"),
                          "funding_pct_8h": c.get("funding_pct_8h"),
                          "funding_pct_day": c.get("funding_pct_day"),
                          "book_impact_pct": c.get("book_impact_pct"), "spread_pct": c.get("spread_pct")}
        elif is_bear:
            open_reason = "BEAR_SHORT_ENTRY"
            open_extra = {"sleeve": st.BEAR_SHORT_SLEEVE, "signal": c.get("signal"),
                          "score_bear": c.get("score_bear"),
                          "funding_pct_8h": c.get("funding_pct_8h"),
                          "funding_pct_day": c.get("funding_pct_day"),
                          "book_impact_pct": c.get("book_impact_pct"), "spread_pct": c.get("spread_pct")}
        else:
            open_reason = "SHORT_ENTRY" if side == "short" else "LONG_ENTRY"
            open_extra = {"score": score, "score_short": c.get("score_short"),
                          "score_long": c.get("score_long"),
                          "funding_pct_8h": c.get("funding_pct_8h"),
                          "funding_pct_day": c.get("funding_pct_day"),
                          "book_impact_pct": c.get("book_impact_pct")}
        try:
            row = book.swap_open("okx", inst, side, contracts, lev, qs, now, fx_info, spec=spec,
                                 reason=open_reason, now_ms=order_ms, extra=open_extra)
        except Reject as e:
            _event(book, now, "ENTRY_REJECTED", f"{inst} {side} 진입 거절: {e.code} {e.detail}")
            continue
        done.append(row)
        pos = book.state["positions"][f"okx:{inst}"]
        hs = float(st.hard_stop_for(cfg, inst, st.OVERHEAT_SHORT_SLEEVE if is_overheat else None)) / 100.0
        sign = -1.0 if side == "short" else 1.0
        hard_px = float(row["price"]) * (1.0 - sign * hs)
        if is_overheat:
            # v1.4: 과열 숏 손절선은 진입가 × (1 + 0.03) 올림(1e-10) — 정확히 +3.0% 종가에서 HARD_STOP 라벨
            stop_px = math.ceil(hard_px * 1e10) / 1e10 if side == "short" else math.floor(hard_px * 1e10) / 1e10
        else:
            stop_px = round(hard_px, 10)
            # 반올림으로 손절선이 하드스톱보다 느슨해지지 않게(롱은 내림·숏은 올림) — 정확히 −5.0%에서 HARD_STOP 으로 판정
            if side == "long" and stop_px > hard_px:
                stop_px = math.floor(hard_px * 1e10) / 1e10
            elif side == "short" and stop_px < hard_px:
                stop_px = math.ceil(hard_px * 1e10) / 1e10
        pos["stop_px_usdt"] = stop_px
        pos["extreme_px_usdt"] = float(row["price"])
        if is_major:
            pos["sleeve"] = st.MAJOR_SLEEVE
        elif is_overheat:
            pos["sleeve"] = st.OVERHEAT_SHORT_SLEEVE
        elif is_bear:
            pos["sleeve"] = st.BEAR_SHORT_SLEEVE
        open_coins.add(coin)
        marks[f"okx:{inst}"] = float(row["price"])
        _snap(book, "FILL", now, marks, sfx, note=f"선물 {side} 진입 {inst} score {score}")
    return done


def _round_lock_liquidate_all(cfg: dict, md, book: Book, state: dict, now: datetime, fx_info: dict,
                              marks: dict, qs: QuoteBook, eval_fx: dict | None = None, clock=None) -> None:
    """이익 락 전량 청산: 현물 → 선물 (라운드 종료까지 현금 보유)."""
    sfx = eval_fx if eval_fx is not None else fx_info
    clock = clock or _make_order_clock(now)
    for pos in list(state["spot_positions"]):
        pven = pos.get("venue", "upbit")      # v1.5: 매도는 보유 venue 에서만
        q = (_coinone_quote_safe(md, pos["market"], book, now) if pven == "coinone"
             else _upbit_quotes_safe(md, [pos["market"]], book, now).get(pos["market"]))
        if q:
            qs.put(q)
        order_ms = int(clock())
        try:
            row = book.spot_sell(pven, pos["market"], pos["qty"], qs, now, fx_info, reason="PROFIT_LOCK",
                                 is_entry=False, now_ms=order_ms)
            realized = _apply_spot_sell(cfg, state, pos, row, "PROFIT_LOCK", now)
            book._row("realized", now, ref_seq=row.get("seq"), market=pos["market"], coin=pos.get("coin"),
                      reason="PROFIT_LOCK", **realized)
            _snap(book, "FILL", now, marks, sfx, note=f"이익 락 전량 청산 {pos['market']}")
        except Reject as e:
            _event(book, now, "EXIT_REJECTED", f"{pos['market']} PROFIT_LOCK 거절: {e.code}")
    for key in list(book.state["positions"].keys()):
        pos = book.state["positions"].get(key)
        if pos is None:
            continue
        inst = pos["inst_id"]
        q = _okx_quote_safe(md, inst, ct_val=pos.get("ct_val"), book=book, now=now)
        if q:
            qs.put(q)
        order_ms = int(clock())
        try:
            row = book.swap_close(pos["venue"], inst, pos["contracts"], qs, now, fx_info, reason="PROFIT_LOCK",
                                  now_ms=order_ms, is_entry=False)
            _merge_pending_funding(state, pos, float(row.get("qty") or 0.0),
                                   0.0 if row.get("closed") else float(pos.get("size_coin", 0.0)),
                                   int(pos.get("last_funding_ms") or pos.get("opened_ms") or 0),
                                   order_ms, now, close_row=row, reason="PROFIT_LOCK")
            _snap(book, "FILL", now, marks, sfx, note=f"이익 락 전량 청산 {inst}")
        except Reject as e:
            _event(book, now, "EXIT_REJECTED", f"{inst} PROFIT_LOCK 거절: {e.code}")


def _round_lock_check(cfg: dict, md, book: Book, state: dict, now: datetime, fx_info: dict, marks: dict,
                      qs: QuoteBook, eval_fx: dict | None = None, clock=None) -> None:
    """라운드 이익 락 (전략 v1.1, 2026-12-31).

    - +15% 도달 → STOP_NEW(신규 진입 중지, 기존 포지션은 청산 규칙 유지) — 기존과 동일.
    - +22% 도달 → 즉시 전량 청산하지 않고 PROFIT_TRAIL 활성화 — 활성화 시점 이후 누적 순청산 수익률
      고점(lock_peak_return_pct)을 추적한다.
    - PROFIT_TRAIL 중 누적 순청산 수익률이 max(lock_floor_pct=18.0%, lock_peak_return_pct − 4.0%p) 이하로
      내려오면 그때 전량 청산 후 라운드 종료까지 현금 보유(LIQUIDATED).
    - config 에 round_lock_trail_drawdown_pct·round_lock_floor_pct 가 없으면 구버전(+22% 즉시 전량 청산)으로 돈다.
    - ROUND_LOCK 이벤트에 mode · peak_return_pct · trigger_pct 를 남긴다.
    """
    pl = cfg.get("profit_lock") or {}
    meta = state["meta"]
    if not pl.get("enabled"):
        return
    sfx = eval_fx if eval_fx is not None else fx_info
    clock = clock or _make_order_clock(now)
    if meta.get("round_lock") == "LIQUIDATED":
        # v1.1.1(2026-12-31): 부분 체결·현물 호가 조회 실패(NO_QUOTE)·선물 호가 없음으로 남은 잔량을
        # 다음 회차부터 다시 전량 청산한다. 다 팔려 잔량이 없으면 아무 것도 하지 않고 바로 반환한다.
        if state["spot_positions"] or book.state["positions"]:
            _round_lock_liquidate_all(cfg, md, book, state, now, fx_info, marks, qs, eval_fx=sfx, clock=clock)
        return
    initial = float(meta["initial_krw"])
    eq = float(book.valuation(marks, fx_info)["equity_krw"])
    # 부동소수점 잡음(예: 6,100,000/5,000,000 → 21.999999999999996%)으로 경계가 빗나가지 않게 1e-6%p 로 반올림
    ret = round((eq / initial - 1.0) * 100.0, 6) if initial > 0 else 0.0
    stop_new_at = float(pl.get("stop_new_return_pct", 15.0))
    liq_at = float(pl.get("liquidate_all_return_pct", 22.0))
    trail_dd = pl.get("round_lock_trail_drawdown_pct")
    floor_pct = pl.get("round_lock_floor_pct")
    trail_enabled = trail_dd is not None and floor_pct is not None
    lock = meta.get("round_lock")

    if trail_enabled and lock == "PROFIT_TRAIL":
        peak = float(meta.get("lock_peak_return_pct")) if meta.get("lock_peak_return_pct") is not None else ret
        if ret > peak:
            peak = ret
            meta["lock_peak_return_pct"] = round(peak, 6)
            _event(book, now, "ROUND_LOCK",
                   f"누적수익률 {ret:+.2f}% — PROFIT_TRAIL 고점 갱신({peak:+.2f}%, 트리거 "
                   f"{max(float(floor_pct), peak - float(trail_dd)):+.2f}%)",
                   mode="PROFIT_TRAIL", peak_return_pct=round(peak, 4),
                   trigger_pct=round(max(float(floor_pct), peak - float(trail_dd)), 4), action="peak_update")
        trigger = max(float(floor_pct), peak - float(trail_dd))
        if ret <= trigger:
            _round_lock_liquidate_all(cfg, md, book, state, now, fx_info, marks, qs, eval_fx=sfx, clock=clock)
            meta["round_lock"] = "LIQUIDATED"
            _event(book, now, "ROUND_LOCK",
                   f"누적수익률 {ret:+.2f}% ≤ 트리거 {trigger:+.2f}%(고점 {peak:+.2f}% − {float(trail_dd):.1f}%p, "
                   f"하한 {float(floor_pct):.1f}%) → 전량 청산·신규 중지",
                   mode="LIQUIDATED", peak_return_pct=round(peak, 4), trigger_pct=round(trigger, 4),
                   return_pct=round(ret, 4), action="liquidate_all")
        return

    if trail_enabled and ret >= liq_at:
        meta["round_lock"] = "PROFIT_TRAIL"
        meta["lock_peak_return_pct"] = round(ret, 6)
        trigger = max(float(floor_pct), ret - float(trail_dd))
        _event(book, now, "ROUND_LOCK",
               f"누적수익률 {ret:+.2f}% ≥ +{liq_at:g}% → PROFIT_TRAIL 활성화(고점 {ret:+.2f}% 추적, "
               f"트리거 {trigger:+.2f}% 이하에서 전량 청산 — 즉시 청산하지 않음)",
               mode="PROFIT_TRAIL", peak_return_pct=round(ret, 4), trigger_pct=round(trigger, 4),
               action="activate")
        return

    if ret >= liq_at:
        # 구버전 config(트레일 파라미터 없음): +22% 즉시 전량 청산
        _round_lock_liquidate_all(cfg, md, book, state, now, fx_info, marks, qs, eval_fx=sfx, clock=clock)
        meta["round_lock"] = "LIQUIDATED"
        _event(book, now, "ROUND_LOCK", f"누적수익률 {ret:+.2f}% ≥ +{liq_at:g}% → 전량 청산·신규 중지",
               mode="LIQUIDATED", peak_return_pct=round(ret, 4), trigger_pct=round(liq_at, 4),
               return_pct=round(ret, 4), action="liquidate_all")
    elif ret >= stop_new_at:
        if lock != "STOP_NEW":
            meta["round_lock"] = "STOP_NEW"
            _event(book, now, "ROUND_LOCK",
                   f"누적수익률 {ret:+.2f}% ≥ +{stop_new_at:g}% → 신규 진입 중지(기존 포지션은 청산 규칙 유지)",
                   mode="STOP_NEW", peak_return_pct=round(ret, 4), trigger_pct=None, action="stop_new")


def entry_cooldown_active(cfg: dict, now: datetime) -> dict | None:
    """v1.1 ② 신규 진입 금지 구간(config.entry_cooldown_windows)이면 그 창을 돌려준다. [start_kst, end_kst)."""
    for w in (cfg.get("entry_cooldown_windows") or []):
        try:
            s = to_kst(w["start_kst"])
            e = to_kst(w["end_kst"])
        except Exception:  # noqa: BLE001
            continue
        if s <= now < e:
            return w
    return None


def _note_entry_cooldown(cfg: dict, book: Book, state: dict, now: datetime, scope: str) -> bool:
    """신규 진입 금지 구간이면 True(차단). 원장에는 같은 창을 1회만 ENTRY_COOLDOWN 이벤트로 남긴다."""
    w = entry_cooldown_active(cfg, now)
    if w is None:
        return False
    key = f"{w.get('start_kst')}|{w.get('end_kst')}"
    noted = state.setdefault("meta", {}).setdefault("entry_cooldown_noted", [])
    if key not in noted:
        noted.append(key)
        _event(book, now, "ENTRY_COOLDOWN",
               f"신규 진입 금지 구간({w.get('reason')}) {w.get('start_kst')} ~ {w.get('end_kst')} — "
               f"{scope} 신규 진입 차단. 보유 포지션 손절·익절·트레일링·강제청산·펀딩 정산·환율 확정·스냅샷은 정상 실행",
               reason=w.get("reason"), window_start_kst=w.get("start_kst"),
               window_end_kst=w.get("end_kst"), scope=scope)
    return True


def warmup_active(cfg: dict, state: dict, now: datetime) -> bool:
    """v1.1 ③ 개막 첫 N시간(워밍업) 안이면 True — round_start <= now < round_start + warmup_hours."""
    w = cfg.get("warmup") or {}
    hours = float(w.get("warmup_hours", 0) or 0)
    if hours <= 0:
        return False
    start = to_kst(state["meta"]["start_kst"])
    return start <= now < start + timedelta(hours=hours)


def apply_warmup_table(cfg: dict, state: dict, now: datetime, table: dict | None) -> dict | None:
    """v1.1 ③ 워밍업 슬롯 상한(기본 2슬롯 × 20% · 최대 노출 40%)과 국면별 표 중 더 작은 쪽을 쓴다(가짜 BULL 방어).

    CRASH(0슬롯)처럼 국면별 표가 이미 더 작으면 그 값을 유지한다. 24시간이 지나면 기존 국면별 표로 자동 복귀.
    """
    if not table:
        return table
    w = cfg.get("warmup") or {}
    if not warmup_active(cfg, state, now):
        return table
    out = dict(table)
    out["max_positions"] = min(int(out.get("max_positions", 0)), int(w.get("warmup_max_slots", 2)))
    out["slot_pct"] = min(float(out.get("slot_pct", 0.0)), float(w.get("warmup_slot_pct", 0.20)) * 100.0)
    out["max_exposure_pct"] = min(float(out.get("max_exposure_pct", 0.0)),
                                  float(w.get("warmup_max_exposure_pct", 0.40)) * 100.0)
    out["warmup_cap_applied"] = True
    return out


# --------------------------------------------------------------------------
# 스케줄 스냅샷 (매시 정각 · 매일 07:30 · 종료 09:00)
# --------------------------------------------------------------------------
def scheduled_snapshots(cfg: dict, book: Book, state: dict, now: datetime, marks: dict, fx_info: dict,
                        md=None) -> list[dict]:
    """매시 정각·매일 07:30 스냅샷. 예정 시각 +60초 이내 실행이면 그 예정 시각을 기준시각(ref_ms)으로
    직전 완료 1분봉을 고정한다(fx_for_boundary). 60초를 넘긴 실행은 실제 시각 기준으로 평가하고
    지연 사실(fx_ref_basis=actual_run_delayed, scheduled_lag_ms)을 원장에 남긴다."""
    meta = state["meta"]
    start = to_kst(meta["start_kst"])
    end = to_kst(meta["end_kst"])
    out: list[dict] = []

    # 매시 정각
    hour = now.replace(minute=0, second=0, microsecond=0)
    last_h = to_kst(meta["last_hourly_kst"]) if meta.get("last_hourly_kst") else start
    b = last_h + timedelta(hours=1)
    while b <= hour:
        if start < b < end:
            if (now - b) <= timedelta(minutes=35):
                fx_b, basis, lag = fx_for_boundary(md, fx_info, b, now, state=state)
                row = book.snapshot("HOURLY", now, marks, fx_b, scheduled_kst=iso_kst(b),
                                    note="매시 정각 스냅샷 (예정 시각 기준 고정 환율 — fx_ref_basis 참조)",
                                    extra={"fx_ref_basis": basis, "scheduled_lag_ms": int(lag)})
                out.append(row)
                _register_provisional_hold(book, state, row, fx_b if fx_b is not None else {}, now, kind="HOURLY")
            else:
                if book.ledger is not None:
                    book.ledger.append({"type": "event", "ts_kst": iso_kst(now), "event": "SNAPSHOT_MISSED",
                                        "detail": f"매시 정각 스냅샷을 남기지 못했다: {iso_kst(b)} (실행 간격 초과)"})
        meta["last_hourly_kst"] = iso_kst(b)
        b += timedelta(hours=1)

    # 매일 07:30
    d0730 = now.replace(hour=7, minute=30, second=0, microsecond=0)
    if now >= d0730 and start <= d0730 < end and meta.get("last_0730_date") != now.date().isoformat():
        if (now - d0730) <= timedelta(hours=3):
            fx_d, basis, lag = fx_for_boundary(md, fx_info, d0730, now, state=state)
            row = book.snapshot("DAILY_0730", now, marks, fx_d, scheduled_kst=iso_kst(d0730),
                                note="매일 07:30 스냅샷 (예정 시각 기준 고정 환율 — fx_ref_basis 참조)",
                                extra={"fx_ref_basis": basis, "scheduled_lag_ms": int(lag)})
            out.append(row)
            _register_provisional_hold(book, state, row, fx_d if fx_d is not None else {}, now, kind="DAILY_0730")
        meta["last_0730_date"] = now.date().isoformat()
    return out


def finalize_end(book: Book, state: dict, now: datetime, marks: dict, fx_info: dict, md=None) -> dict | None:
    meta = state["meta"]
    end = to_kst(meta["end_kst"])
    if now < end or meta.get("status") == "ENDED":
        return None
    fx_e, basis, lag = fx_for_boundary(md, fx_info, end, now, state=state)
    row = book.snapshot("END", now, marks, fx_e, scheduled_kst=iso_kst(end),
                        note="라운드 종료 스냅샷 (종료 시각 09:00 이후 첫 실행 — 예정 시각 기준 고정 환율)",
                        extra={"fx_ref_basis": basis, "scheduled_lag_ms": int(lag)})
    if row.get("fx_status") == FX_PROVISIONAL:
        _register_provisional_hold(book, state, row, fx_e if fx_e is not None else {}, now, kind="END")
    meta["status"] = "ENDED"
    meta["ended_kst"] = iso_kst(now)
    return row


# --------------------------------------------------------------------------
# 본 회차 실행
# --------------------------------------------------------------------------
def run_cycle(cfg: dict, args, md=None, now: datetime | None = None) -> int:
    now = to_kst(args.as_of) if getattr(args, "as_of", None) else (now or datetime.now(KST))
    forced = getattr(args, "round", None)
    round_no, phase = select_round(cfg, forced, now)
    if round_no is None:
        print("라운드를 찾을 수 없습니다.", file=sys.stderr)
        return 2
    paths = round_paths(cfg, round_no, getattr(args, "state_dir", None))
    if phase == "PRE_START":
        print(f"[PRE_START] 라운드 {round_no} 시작 전 ({iso_kst(now)}) — 장부를 만들지 않는다. 시작: {cfg['rounds'][str(round_no)]['start_kst']}")
        return 0

    # 감사 2c: 같은 라운드 폴더에서 회차가 겹쳐 돌면 배타 잠금을 못 잡은 쪽은 아무것도 바꾸지 않고 끝난다.
    lock = _RoundLock(paths["dir"])
    if not lock.acquire():
        print(f"[LOCK] 라운드 {round_no} 이미 실행 중 ({iso_kst(now)}) — 이번 회차는 건너뛴다 (원장·상태 변경 없음)")
        return 0
    try:
        return _run_cycle_locked(cfg, args, md, now, round_no, paths)
    finally:
        lock.release()


def _run_cycle_locked(cfg: dict, args, md, now: datetime, round_no: int, paths: dict) -> int:
    md = md or FinalsMarket(cfg)
    clock = _make_order_clock(now)      # 주문하는 순간의 실제 시각 — 호가 나이 기준 (감사 5번: 실시간 벽시계)
    dry = bool(getattr(args, "dry_run", False))

    state_pre = load_state(paths["state"]) or {"last_fx": None}
    fx_primary = get_fx(md, state_pre, now)       # 기준시각=실행 시각, 직전 완료 1분봉(offset 0) 고정. 직전 회차 대체 없음.
    state, book, ledger = open_round(cfg, round_no, paths, now, fx_primary)
    if dry:
        ledger.path = None
    # 2027-01-02: 호가 누락 0원 평가 방지 — 지난 회차 마지막 호가를 참고값 전용으로 올리고 호가 실패 사유를 추적한다.
    _mark_guard_init(book, state, now)

    # ---- 감사 2a·3e: 원장과 상태 정합성 복구(원장 줄 추가 뒤 상태 저장 전에 강제 종료된 경우) ----
    if not dry:
        try:
            reconcile_state_with_ledger(state, book, ledger, cfg, now)
            save_state(paths, state)
        except Exception as e:  # noqa: BLE001
            _event(book, now, "STATE_RECONCILE_FAILED",
                   f"원장-상태 정합성 복구 실패 — 이번 회차 진행 보류: {type(e).__name__}: {e}")
            print(f"[ERROR] state reconcile failed: {type(e).__name__}: {e}", file=sys.stderr)
            return 2
        _install_state_persister(paths, state, book, dry=False)
    else:
        book.on_append = None

    # 이전 회차의 잠정(PROVISIONAL) 스냅샷 환율 보류 정산 (append-only 줄, 평가 5분 예외 포함)
    settle_fx_holds(md, book, state, now)
    # 이전 회차의 잠정(PROVISIONAL) 매매 체결·펀딩·강제청산 환산 정산 (60초 유예 잠정 → FINAL, append-only)
    settle_fx_trade_holds(md, book, state, now)
    # 밑 빠진 잠정 매매 줄이 있으면 보류 목록에 올린다(지난 회차 보완)
    _register_missing_trade_holds(book, state, now)

    if state["meta"].get("status") == "ENDED":
        # 감사 3d: 라운드가 ENDED 가 된 뒤에도 미정산 펀딩 구간이 남아 있으면 조회 복구되는 대로 계속 정산한다.
        settled_after_end: list[dict] = []
        if state.get("pending_funding_settlements"):
            try:
                tfx_e, tfx_e_ok = trade_fx_for(state, fx_primary, now, md=md)
                if tfx_e_ok:
                    settled_after_end = _settle_pending_funding(cfg, md, book, state, now, tfx_e, None)
            except Exception as e:  # noqa: BLE001
                _event(book, now, "FUNDING_BACKFILL_ERROR",
                       f"종료(ENDED) 뒤 미정산 펀딩 backfill 시도 실패: {type(e).__name__}: {e}")
        if not dry:
            save_state(paths, state)
        print(f"[ENDED] 라운드 {round_no} 종료 상태 (종료 {state['meta']['end_kst']}). 추가 처리 없음."
              + (f" · 종료 뒤 미정산 펀딩 backfill {len(settled_after_end)}건" if settled_after_end else ""))
        return 0

    # ---- 2026-12-30 11:06 KST + 12:51 KST + 매매 60초 유예 잠정 처리 수정: 원래 분봉 미확보 시 평가만
    #      5분 예외로 기다리고(그 뒤 앞선 분봉), 매매 체결 환산은 60초 유예 안 잠정(PROVISIONAL)·기한 초과 뒤 앞선 분봉 확정 ----
    eval_primary_ok = (fx_primary is not None and fx_primary.get("fx_status") == FX_FINAL
                       and not fx_primary.get("fx_eval_exception_used"))
    trade_fx, trade_fx_ok = trade_fx_for(state, fx_primary, now, md=md)
    prov_for_eval: dict | None = None
    if eval_primary_ok:
        state["last_fx"] = fx_primary
        state["last_final_fx"] = {k: fx_primary.get(k) for k in FX_META_KEYS}
        state["last_eval_fx"] = {k: fx_primary.get(k) for k in FX_META_KEYS}
        val_fx = fx_primary
    else:
        ref_ms = ts_ms(now)
        note = "fx_fetch_failed" if fx_primary is None else f"fx_status={fx_primary.get('fx_status')}"
        prov = provisional_fx(state, ref_ms, note=note)
        if fx_primary is not None:
            prov["fx_evidence"] = {**prov.get("fx_evidence", {}),
                                   "late_fx_status": fx_primary.get("fx_status"),
                                   "late_fx_recv_ms": fx_primary.get("fx_recv_ms"),
                                   "late_fx_candle_end_ms": fx_primary.get("fx_candle_end_ms"),
                                   "late_fx_evidence": fx_primary.get("fx_evidence")}
        prov_for_eval = prov
        val_fx = prov
        state["last_fx"] = prov
        if trade_fx.get("fx_status") == FX_PROVISIONAL:
            _ref_tr = trade_fx.get("fx_ref_ms")
            _dl_tr = trade_fx.get("fx_hold_deadline_ms")
            _ev_tr = trade_fx.get("fx_evidence") or {}
            _event(book, now, "FX_TRADE_PROVISIONAL",
                   f"원래 분봉 미확보·60초 유예 진행 중 — 매매·청산은 멈추지 않고 계속하되 체결 환산은 잠정(PROVISIONAL) "
                   f"자리값 {trade_fx.get('fx_krw')} ({_ev_tr.get('placeholder_kind')})으로 기록한다. "
                   f"기준시각 {_ref_tr}ms, 기한 {_dl_tr}ms — 기한 안 원래 분봉 도착 시 그 종가로, 미도착 시 업비트 기록의 "
                   f"앞선 분봉으로 append-only 정산(fx_trade_settlement). 뒤 분봉·평가 예외는 쓰지 않는다."
                   if trade_fx_ok else
                   "60초 유예가 지났는데 업비트 기록의 앞선 분봉도 얻지 못해 신규 진입은 보류하되 "
                   "보유 포지션 청산·강제청산 확인은 계속",
                   fx_ref_ms=_ref_tr, fx_krw=trade_fx.get("fx_krw"), fx_status=FX_PROVISIONAL,
                   fx_candle_slot=trade_fx.get("fx_candle_slot"),
                   fx_hold_deadline_ms=_dl_tr, fx_primary_candle_start_ms=trade_fx.get("fx_primary_candle_start_ms"),
                   fx_primary_candle_end_ms=trade_fx.get("fx_primary_candle_end_ms"),
                   placeholder_kind=_ev_tr.get("placeholder_kind"), trade_fx_ok=bool(trade_fx_ok),
                   later_candle_used_for_trade=False, eval_exception_used_for_trade=False)
        elif trade_fx_ok and is_prior_fx(trade_fx):
            _event(book, now, "FX_TRADE_PRIOR",
                   f"평가 환율 5분 예외 감시(PROVISIONAL) 중 — 매매 체결 환산은 업비트 기록의 앞선 분봉 "
                   f"offset {trade_fx.get('fx_candle_offset_min')} ({trade_fx.get('fx_candle_slot')}) "
                   f"{trade_fx.get('fx_candle_start_ms')}~{trade_fx.get('fx_candle_end_ms')}ms 종가 "
                   f"{trade_fx.get('fx_krw')} 사용(원래 분봉 미수신·받는 기한 없음, 뒤 분봉·평가 예외 미사용). "
                   f"매매·청산 확인 계속",
                   fx_ref_ms=ref_ms, fx_krw=trade_fx.get("fx_krw"),
                   fx_candle_start_ms=trade_fx.get("fx_candle_start_ms"),
                   fx_candle_end_ms=trade_fx.get("fx_candle_end_ms"),
                   fx_primary_candle_start_ms=trade_fx.get("fx_primary_candle_start_ms"),
                   fx_primary_candle_end_ms=trade_fx.get("fx_primary_candle_end_ms"),
                   fx_candle_offset_min=trade_fx.get("fx_candle_offset_min"),
                   fx_candle_slot=trade_fx.get("fx_candle_slot"), fx_prior_fallback_used=True,
                   later_candle_used_for_trade=False, eval_exception_used_for_trade=False)
        elif trade_fx_ok:
            _event(book, now, "FX_TRADE_PRIMARY",
                   f"평가 환율 5분 예외 감시(PROVISIONAL) 중 — 매매 체결 환산은 원래 분봉 "
                   f"({trade_fx.get('fx_candle_slot')}) 종가 {trade_fx.get('fx_krw')} 사용",
                   fx_ref_ms=ref_ms, fx_krw=trade_fx.get("fx_krw"),
                   fx_candle_slot=trade_fx.get("fx_candle_slot"),
                   later_candle_used_for_trade=False, eval_exception_used_for_trade=False)
        else:
            _event(book, now, "FX_TRADE_NO_FX",
                   "업비트 기록의 앞선 분봉도 얻지 못해 신규 진입은 보류하되 보유 포지션 청산·강제청산 확인은 계속",
                   fx_ref_ms=ref_ms)

    # ---- 시장 데이터 ----
    # Claude 재감사 3번(Fix B): 업비트 전역 v1/ticker 조회가 예외로 실패해도 회차 전체를 중단하지 않는다.
    # 티커 의존 작업(후보 스캔·신규 진입·BTC 국면)만 건너뛰고, 보유 포지션 위험 관리(선물 손절·익절·트레일링·
    # 강제청산·펀딩 정산, 현물 청산, 환율 보류 정산)와 상태·원장 저장은 그대로 계속한다. 가격을 지어내지 않는다.
    ticker_fetch_failed = False
    tickers: dict = {}
    btc_tick = None
    regime: dict = {"regime": "UNKNOWN", "btc_price_krw": None, "chg24_pct": None, "chg3_pct": None,
                    "chg7_pct": None, "ma20_krw": None, "ma20_gap_pct": None, "table": None}
    venue_maps = {"binance": None, "bithumb": None,
                  "btc_chg24": {"binance": None, "bithumb": None}}
    try:
        markets = md.krw_markets()
        tickers = dict(md.tickers(markets) or {})
        btc_tick = tickers.get("KRW-BTC")
        if not btc_tick:
            raise RuntimeError("KRW-BTC 시세 없음 (Upbit v1/ticker 응답)")
    except Exception as e:  # noqa: BLE001
        ticker_fetch_failed = True
        tickers = {}
        btc_tick = None
        _event(book, now, "TICKER_FETCH_FAILED",
               f"업비트 v1/ticker 시세 조회 실패 — 이번 회차는 후보 스캔·신규 진입만 건너뛰고 보유 포지션 관리"
               f"(선물 손절·익절·트레일링·강제청산·펀딩 정산·현물 청산·환율 보류 정산)는 그대로 계속한다"
               f"(가격을 지어내지 않음): {type(e).__name__}: {e}")
        print(f"[WARN] Upbit v1/ticker 조회 실패 — 스캔·신규 진입 생략, 보유 포지션 관리만 계속: {type(e).__name__}: {e}",
              file=sys.stderr)
    if not ticker_fetch_failed:
        try:
            btc_price = float(btc_tick["trade_price"])
            btc_candles = md.daily_candles("KRW-BTC", 30)
            regime = prelim.compute_btc_regime(cfg, btc_price, btc_tick, btc_candles[:-1] if btc_candles else [])
            refs = {"binance": md.binance_ref(), "bithumb": md.bithumb_ref()}
            venue_maps = {"binance": md.binance_24h_map(), "bithumb": md.bithumb_24h_map(),
                          "btc_chg24": {"binance": (refs["binance"] or {}).get("btc_chg24_pct"),
                                        "bithumb": (refs["bithumb"] or {}).get("btc_chg24_pct")}}
        except Exception as e:  # noqa: BLE001
            ticker_fetch_failed = True
            _event(book, now, "TICKER_FETCH_FAILED",
                   f"BTC 국면 계산용 시세(일봉·참고 시세) 조회 실패 — 이번 회차는 후보 스캔·신규 진입을 건너뛰고 "
                   f"보유 포지션 관리만 계속한다(가격을 지어내지 않음): {type(e).__name__}: {e}")
            print(f"[WARN] BTC 국면용 시세 조회 실패 — 스캔·신규 진입 생략, 보유 포지션 관리만 계속: {type(e).__name__}: {e}",
                  file=sys.stderr)

    # v1.1 ③ 개막 첫 24시간 워밍업 — BULL 이어도 현물 슬롯 상한(2슬롯 × 20% · 최대 40%, 국면 표가 더 작으면 그 값).
    # 24시간이 지나면 기존 국면별 표(BULL 4슬롯 × 24% · 최대 94% 등)로 자동 복귀한다.
    if not ticker_fetch_failed and regime.get("table"):
        regime["table"] = apply_warmup_table(cfg, state, now, regime["table"])

    qs = QuoteBook(level_fraction=float(cfg["quote_rules"]["level_use_fraction"]))
    marks: dict[str, float] = {}

    # 보유 현물·선물의 호가·시세 먼저
    for pos in state["spot_positions"]:
        m = pos["market"]
        venue_p = pos.get("venue", "upbit")
        if venue_p == "coinone":
            # v1.5: 코인원 보유 마크 — 코인원 티커 마지막 체결가(없으면 아래 호가 bid 로 대체)
            tco = _coinone_ticker_safe(md, m)
            if tco and tco.get("last"):
                marks[f"coinone:{pos['coin']}"] = float(tco["last"])
                _record_mark_ok(book, state, "coinone", pos["coin"], float(tco["last"]), "coinone_ticker", now)
            continue
        t = tickers.get(m)
        if t:
            marks[f"upbit:{pos['coin']}"] = float(t["trade_price"])
            _record_mark_ok(book, state, "upbit", pos["coin"], float(t["trade_price"]), "upbit_ticker", now)
    up_spot = [p for p in state["spot_positions"] if p.get("venue", "upbit") == "upbit"]
    co_spot = [p for p in state["spot_positions"] if p.get("venue", "upbit") == "coinone"]
    # 감사 2b: 한 종목 호가 조회 실패가 회차 전체를 멈추지 않게 종목별로 격리한다.
    # 원칙 6-2: 현물 평가는 최우선 매수호가(bid) 기준 — 호가가 있으면 marks 를 bid 로 바꾼다.
    # 2027-01-02: 호가 실패 시 짧게 재시도(3회) → 웹 시세(티커) 대체. 끝까지 못 읽은 코인만 missing_marks 로 남긴다.
    for p in up_spot:
        m, coin = p["market"], p["coin"]
        res = _spot_mark_with_retry(md, "upbit", m, book=book, now=now,
                                    ticker_hint=marks.get(f"upbit:{coin}"))
        if res.get("quote"):
            qs.put(res["quote"])
        if res.get("price") is not None:
            marks[f"upbit:{coin}"] = float(res["price"])
            _record_mark_ok(book, state, "upbit", coin, float(res["price"]),
                            res.get("source") or "upbit_orderbook", now)
        else:
            _record_mark_fail(book, state, "upbit", coin, res.get("reason"), res.get("attempts"))
    for p in co_spot:
        # v1.5: 코인원 보유 현물 평가 마크 = 코인원 최우선 매수호가(bid1)
        m, coin = p["market"], p["coin"]
        res = _spot_mark_with_retry(md, "coinone", m, book=book, now=now,
                                    ticker_hint=marks.get(f"coinone:{coin}"))
        if res.get("quote"):
            qs.put(res["quote"])
        if res.get("price") is not None:
            marks[f"coinone:{coin}"] = float(res["price"])
            _record_mark_ok(book, state, "coinone", coin, float(res["price"]),
                            res.get("source") or "coinone_orderbook", now)
        else:
            _record_mark_fail(book, state, "coinone", coin, res.get("reason"), res.get("attempts"))
    # 호가 누락으로 확정 보류된 보유 현물이 있으면 주최자 보고 6항목을 남긴다(0원 평가 금지).
    _emit_missing_mark_alerts(book, state, now, marks, val_fx)

    # 평가할 때만 5분 예외: 원래 분봉 미확보 → 현재 시세(marks)로 잠정 스냅샷을 append하고 보류 등록(비차단)
    if prov_for_eval is not None:
        snap = book.snapshot("PROVISIONAL", now, marks, prov_for_eval,
                             note="환율 고정 1분봉 미확보 — 잠정 스냅샷 (평가 5분 예외 감시, 매매·청산 확인 비차단 계속, 평가금액은 순위용 MDD 포함)")
        _register_provisional_hold(book, state, snap, prov_for_eval, now, kind="PROVISIONAL")

    # ---- 종료 시각이면 거래 없이 마무리 ----
    if now >= to_kst(state["meta"]["end_kst"]):
        # 원칙 6-2: END 스냅샷도 현물은 최우선 매수호가(bid) 기준 — 호가를 받아 marks 를 bid 로 맞춘다(감사 2b 격리)
        if state["spot_positions"]:
            up_e = [p for p in state["spot_positions"] if p.get("venue", "upbit") == "upbit"]
            for p in up_e:
                m, coin = p["market"], p["coin"]
                res = _spot_mark_with_retry(md, "upbit", m, book=book, now=now,
                                            ticker_hint=marks.get(f"upbit:{coin}"))
                if res.get("quote"):
                    qs.put(res["quote"])
                if res.get("price") is not None:
                    marks[f"upbit:{coin}"] = float(res["price"])
                    _record_mark_ok(book, state, "upbit", coin, float(res["price"]),
                                    res.get("source") or "upbit_orderbook", now)
                else:
                    _record_mark_fail(book, state, "upbit", coin, res.get("reason"), res.get("attempts"))
            for p in [x for x in state["spot_positions"] if x.get("venue", "upbit") == "coinone"]:
                m, coin = p["market"], p["coin"]
                res = _spot_mark_with_retry(md, "coinone", m, book=book, now=now,
                                            ticker_hint=marks.get(f"coinone:{coin}"))
                if res.get("quote"):
                    qs.put(res["quote"])
                if res.get("price") is not None:
                    marks[f"coinone:{coin}"] = float(res["price"])
                    _record_mark_ok(book, state, "coinone", coin, float(res["price"]),
                                    res.get("source") or "coinone_orderbook", now)
                else:
                    _record_mark_fail(book, state, "coinone", coin, res.get("reason"), res.get("attempts"))
            _emit_missing_mark_alerts(book, state, now, marks, val_fx)
        for key, pos in book.state["positions"].items():
            try:
                mk = md.okx_mark_price(pos["inst_id"])
            except Exception as e:  # noqa: BLE001
                mk = None
                _event(book, now, "QUOTE_FETCH_FAILED",
                       f"{pos['inst_id']} OKX 마크 조회 실패 — 마지막 저장 표시가로 계속: {type(e).__name__}: {e}")
            if mk is None:
                mk = pos.get("mark_px_usdt") or pos["entry_px_usdt"]
            marks[key] = float(mk)
        # Claude 재감사 2번(Fix A): 종료 시각(09:00 KST)까지 보유한 선물 포지션의 펀딩을 실제 정산 시각 기준으로
        # 반영한다(fundingTime <= round_end_ms, 경계 == round_end_ms 포함). 이 회차는 _manage_perps 를 거치지 않으므로
        # 여기서 정산하지 않으면 09:00 정산이 END 평가금액과 이후 09:30 회차에서 영영 빠진다.
        # 09:00 정산 줄이 아직 게시 전이면 큐에 남기고 ENDED 이후 _settle_pending_funding 이 backfill 한다.
        if book.state["positions"]:
            try:
                _settle_round_end_funding(cfg, md, book, state, now, trade_fx, marks)
            except Exception as e:  # noqa: BLE001
                _event(book, now, "ROUND_END_FUNDING_ERROR",
                       f"라운드 종료 펀딩 정산 실패 — 보유 포지션 펀딩 구간을 큐에 남긴다: {type(e).__name__}: {e}")
                end_ms_e = ts_ms(to_kst(state["meta"]["end_kst"]))
                for _k, _p in list(book.state["positions"].items()):
                    _lf = int(_p.get("last_funding_ms") or _p.get("opened_ms") or 0)
                    if end_ms_e > _lf and float(_p.get("size_coin") or 0) > 0:
                        _queue_round_end_funding_pending(state, _p, _lf, end_ms_e, now)
        # 종료 시각에도 미정산 펀딩 구간 backfill 이 남아 있으면 시도한다(조회 실패면 큐 유지)
        try:
            _settle_pending_funding(cfg, md, book, state, now, trade_fx, marks)
        except Exception as e:  # noqa: BLE001
            _event(book, now, "FUNDING_BACKFILL_ERROR",
                   f"종료 시각 미정산 펀딩 backfill 시도 실패: {type(e).__name__}: {e}")
        row = finalize_end(book, state, now, marks, val_fx, md=md)
        if not dry:
            _register_missing_provisional_holds(book, state, now)
            _register_missing_trade_holds(book, state, now)
        _write_outputs(cfg, paths, state, book, ledger, now, regime, marks, val_fx, dry, "종료 스냅샷")
        print(f"[END] 라운드 {round_no} 종료 스냅샷 equity {row['equity_krw']:.2f}원 mdd {row['mdd_pct']:.2f}%")
        return 0

    # ---- 1. 전송 도착 정산 ----
    for r in book.settle_transfers(now):
        pass

    # ---- 2. 보유 포지션 관리 ----
    done: list[dict] = []
    done += _manage_perps(cfg, md, book, state, now, trade_fx, marks, qs, eval_fx=val_fx, clock=clock)
    done += _manage_spots(cfg, md, book, state, now, trade_fx, marks, qs, tickers, regime, eval_fx=val_fx, clock=clock)
    # 보유 현물 시세를 끝내 못 읽었으면 0원 평가 대신 확정 보류로 남기고 주최자 보고 6항목을 기록한다.
    _emit_missing_mark_alerts(book, state, now, marks, val_fx)

    # ---- 3. 후보 스캔 (VPD 스캔 신선도 가중치 — VPD 가중치 0%라 프로파일 무관 동일) ----
    vpd = prelim.load_vpd(cfg)
    sig_state = prelim.resolve_signal_weights(cfg, vpd.get("asof_kst"), now, bool(vpd.get("available")))
    weights = sig_state["weights"]
    scan_rows: list[dict] = []
    passed: list[dict] = []
    if ticker_fetch_failed:
        # v1/ticker 실패 — 티커가 있어야 하는 후보 스캔·필터·신규 진입은 이번 회차만 건너뛴다(가격을 지어내지 않는다)
        state["signal_state"].update({
            "ts_kst": iso_kst(now), "engine_version": cfg["version"], "scan_skipped": "TICKER_FETCH_FAILED",
            "vpd_asof_kst": vpd.get("asof_kst"),
            "vpd_age_hours": sig_state["vpd_age_hours"], "vpd_stale": sig_state["vpd_stale"],
            "weight_profile": sig_state["profile"], "applied_weights": weights,
            "btc_regime": regime["regime"], "btc_price_krw": regime["btc_price_krw"],
            "btc_chg24_pct": regime["chg24_pct"], "btc_chg3_pct": regime["chg3_pct"],
            "btc_ma20_gap_pct": regime["ma20_gap_pct"],
        })
        state["last_scan"] = []
    else:
        scan_rows = prelim.build_candidates(md, cfg, tickers, vpd, now, btc_chg24=regime["chg24_pct"],
                                            venue_maps=venue_maps, weights=weights)
        scan_rows.sort(key=lambda r: -r.get("score", 0))
        state["signal_state"].update({
            "ts_kst": iso_kst(now), "engine_version": cfg["version"], "vpd_asof_kst": vpd.get("asof_kst"),
            "vpd_age_hours": sig_state["vpd_age_hours"], "vpd_stale": sig_state["vpd_stale"],
            "weight_profile": sig_state["profile"], "applied_weights": weights,
            "btc_regime": regime["regime"], "btc_price_krw": regime["btc_price_krw"],
            "btc_chg24_pct": regime["chg24_pct"], "btc_chg3_pct": regime["chg3_pct"],
            "btc_ma20_gap_pct": regime["ma20_gap_pct"],
        })
        state["signal_state"].pop("scan_skipped", None)

    if getattr(args, "scan_only", False):
        if ticker_fetch_failed:
            print("[scan-only] 업비트 v1/ticker 조회 실패 — 후보 스캔을 건너뛴다.", file=sys.stderr)
            return 2
        _print_scan(scan_rows, regime, sig_state, now)
        return 0

    if not ticker_fetch_failed:
        # 본선 깊이·스프레드·쿨다운 필터
        cand_top = [r for r in scan_rows if r["passed"]][:12]
        up_q = _upbit_quotes_safe(md, [r["market"] for r in cand_top], book, now) if cand_top else {}
        for m, q in up_q.items():
            qs.put(q)
        val0 = book.valuation(marks, trade_fx)
        st.apply_spot_finals_filters(scan_rows, up_q, cfg, int(clock()), float(val0["equity_krw"]),
                                     state.get("cooldowns"), now)
        # 전략 v1.6: whale_flow 분배 차단 + okx_crowding 롱 과열 가드 (매집 가산은 shadow)
        # — upbit_trades 메서드가 없는 기존 fake/시험(MD)은 그대로 건너뛴다(100% 호환).
        if callable(getattr(md, "upbit_trades", None)):
            try:
                _wf_held = {p["market"] for p in state["spot_positions"]}
                st.apply_whale_flow_layer(scan_rows, md, cfg, int(clock()), state, _wf_held)
            except Exception as e:  # noqa: BLE001
                _event(book, now, "WHALE_FLOW_ERROR",
                       f"수급 레이어 실패 — 이번 회차는 수급 판단 없이 기존대로 진행(가격을 지어내지 않음): "
                       f"{type(e).__name__}: {e}")
        passed = [r for r in scan_rows if r.get("passed")]
        passed.sort(key=lambda r: -r.get("score", 0))
        state["last_scan"] = [{k: r.get(k) for k in ("market", "coin", "score", "spread_pct", "book_impact_pct",
                                                      "chg24", "wpi5", "rs_pct", "val24_krw", "vol_ratio", "passed",
                                                      "rejects")} for r in scan_rows[:15]]

    # ---- 4. 이익 락 확인 → 신규 진입 ----
    _round_lock_check(cfg, md, book, state, now, trade_fx, marks, qs, eval_fx=val_fx, clock=clock)
    if ((not ticker_fetch_failed) and trade_fx_ok and state["meta"].get("status") == "ACTIVE"
            and regime.get("regime") != "CRASH"):
        done += _enter_spots(cfg, md, book, state, now, trade_fx, marks, qs, tickers, regime, passed,
                             eval_fx=val_fx, clock=clock)
        done += _enter_perps(cfg, md, book, state, now, trade_fx, marks, qs, regime, scan_rows,
                             eval_fx=val_fx, clock=clock)

    # ---- 5. 스케줄 스냅샷 ----
    scheduled_snapshots(cfg, book, state, now, marks, val_fx, md=md)

    # ---- 6. 상태·기록 ----
    state["meta"]["last_run_kst"] = iso_kst(now)
    state["meta"]["runs"] = int(state["meta"].get("runs", 0)) + 1
    state["decision_note"] = _decision_note(regime, scan_rows, passed, done)
    if not dry:
        _register_missing_provisional_holds(book, state, now)
        _register_missing_trade_holds(book, state, now)
    _write_outputs(cfg, paths, state, book, ledger, now, regime, marks, val_fx, dry, state["decision_note"])
    val = book.valuation(marks, val_fx)
    fills = [r for r in done if r.get("type") == "trade"]
    print(f"[{iso_kst(now)}] 본선 라운드 {round_no} | {regime['regime']} | 평가 {val['equity_krw']:,.0f}원 "
          f"({(val['equity_krw']/float(state['meta']['initial_krw'])-1)*100:+.2f}%) | MDD {book.state['mdd_pct']:.2f}% "
          f"| 현물 {len(state['spot_positions'])} · 선물 {len(book.state['positions'])} | 체결 {len(fills)}건 | "
          f"누적줄 {len(ledger.rows)}")
    return 0


def _print_scan(scan_rows: list[dict], regime: dict, sig_state: dict, now: datetime) -> None:
    passed = [r for r in scan_rows if r.get("passed")]
    print(f"[scan-only] {iso_kst(now)} · BTC {regime['regime']} ({regime['chg24_pct']:+.2f}%) · 후보 {len(scan_rows)} · 통과 {len(passed)}")
    print(f"{'coin':10s} {'score':>6s} {'wpi5':>6s} {'rs%p':>7s} {'val24억':>8s} {'24h%':>7s} {'volx':>6s} {'spread':>7s}  status / rejects")
    for r in scan_rows[:25]:
        print(f"{r.get('coin', ''):10s} {r.get('score', 0):6.1f} {r.get('wpi5', 0):6.1f} {r.get('rs_pct', 0):+7.1f} "
              f"{r.get('val24_krw', 0)/1e8:8.1f} {r.get('chg24', 0):+7.2f} {r.get('vol_ratio', 0):6.1f} "
              f"{str(r.get('spread_pct')):>7s}  {'OK' if r.get('passed') else ','.join(r.get('rejects') or [])}")


def _decision_note(regime: dict, scan_rows: list[dict], passed: list[dict], done: list[dict]) -> str:
    trades = [r for r in done if r.get("type") in ("trade", "liquidation")]
    parts = [f"BTC {regime['regime']} · 통과 후보 {len(passed)}/{len(scan_rows)}"]
    for r in trades:
        parts.append(f"{r.get('trade_kind') or r.get('type')} {r.get('symbol')} {r.get('reason')}")
    if not trades:
        parts.append("체결 없음")
    return " | ".join(parts)


def _write_outputs(cfg: dict, paths: dict, state: dict, book: Book, ledger: Ledger, now: datetime,
                   regime: dict, marks: dict, fx_info: dict, dry: bool, note: str) -> None:
    val = book.valuation(marks, fx_info)
    eq = float(val["equity_krw"])
    initial = float(state["meta"]["initial_krw"])
    cum = (eq / initial - 1.0) * 100.0 if initial > 0 else 0.0
    peak = float(book.state.get("peak_equity_krw") or eq)
    dd = (eq / peak - 1.0) * 100.0 if peak > 0 else 0.0
    state["provisional_snapshots"] = _provisional_summary(ledger, book)
    state["last_valuation"] = {"ts_kst": iso_kst(now), "equity_krw": round(eq, 2), "cum_return_pct": round(cum, 3),
                               "drawdown_pct": round(dd, 4), "mdd_pct": round(float(book.state.get("mdd_pct", 0.0)), 4),
                               "fx_krw": float(fx_info["fx_krw"]), "fx_status": fx_info.get("fx_status"),
                               "fx_ref_ms": fx_info.get("fx_ref_ms"), "fx_recv_ms": fx_info.get("fx_recv_ms"),
                               "valuation_status": val.get("valuation_status"),
                               "valuation_official": bool(val.get("valuation_official", True)),
                               "missing_marks": val.get("missing_marks") or []}
    equity_row = {
        "ts_kst": iso_kst(now), "equity_krw": round(eq, 2),
        "cash_krw": round(sum(book.asset_balance(v, "KRW") for v in VENUES), 2),
        "invested_krw": round(sum(d["value_krw"] for d in val["coins"]), 2),
        "cum_return_pct": round(cum, 3), "drawdown_pct": round(dd, 3),
        "mdd_pct": round(float(book.state.get("mdd_pct", 0.0)), 3),
        "positions": len(state["spot_positions"]), "perp_positions": len(book.state["positions"]),
        "fx_krw": float(fx_info["fx_krw"]), "btc_regime": regime.get("regime"), "note": note,
    }
    if dry:
        print("--- DRY-RUN: 파일을 저장하지 않았습니다 ---")
        return
    # equity_curve.csv (헤더 없으면 생성)
    p = paths["equity"]
    p.parent.mkdir(parents=True, exist_ok=True)
    write_header = not p.exists()
    with open(p, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=EQUITY_HEADER)
        if write_header:
            w.writeheader()
        w.writerow(equity_row)
    run_row = {"ts_kst": iso_kst(now), "round": state["meta"]["round"], "equity_krw": round(eq, 2),
               "cum_return_pct": round(cum, 3), "mdd_pct": round(float(book.state.get("mdd_pct", 0.0)), 4),
               "fx_krw": float(fx_info["fx_krw"]), "fx_source": fx_info.get("fx_source") or fx_info.get("source"),
               "fx_status": fx_info.get("fx_status"), "fx_ref_ms": fx_info.get("fx_ref_ms"),
               "btc_regime": regime.get("regime"), "note": note, "ledger_rows": len(ledger.rows)}
    with open(paths["runs"], "a", encoding="utf-8") as f:
        f.write(json.dumps(run_row, ensure_ascii=False) + "\n")
    _mark_applied(state, ledger)
    save_state(paths, state)
    atomic_write_text(paths["briefing"], _briefing(state, book, ledger, now, regime, marks, fx_info, val, eq, cum, dd))


def _whale_flow_brief_line(state: dict) -> str:
    """전략 v1.6 수급 레이어 한 줄 요약 (브리핑용)."""
    wf = (state.get("signal_state") or {}).get("whale_flow") or {}
    if not wf:
        return "- 수급(v1.6): 기록 없음"
    if wf.get("note") == "disabled":
        return "- 수급(v1.6): 비활성(enabled=false)"
    coins = wf.get("coins") or {}
    vetoed = wf.get("vetoed") or []
    ocv = wf.get("okx_crowding_vetoed") or []
    bonus = wf.get("bonus_signals") or []
    held_warn = [c for c, v in coins.items() if v.get("role") == "held" and v.get("veto_signal")]
    parts = [f"- 수급(v1.6 whale_flow): 기록 {len(coins)}종목",
             f"분배차단 {len(vetoed)}" + (f" [{', '.join(vetoed)}]" if vetoed else ""),
             f"롱과열차단 {len(ocv)}" + (f" [{', '.join(ocv)}]" if ocv else ""),
             f"매집신호(shadow) {len(bonus)}" + (f" [{', '.join(bonus[:6])}]" if bonus else "")]
    if held_warn:
        parts.append(f"보유경고 [{', '.join(held_warn)}]")
    if wf.get("errors"):
        parts.append(f"조회오류 {len(wf['errors'])}건")
    return " · ".join(parts)


def _briefing(state: dict, book: Book, ledger: Ledger, now: datetime, regime: dict, marks: dict,
              fx_info: dict, val: dict, eq: float, cum: float, dd: float) -> str:
    meta = state["meta"]
    if regime.get("chg24_pct") is None:
        regime_line = (f"- BTC 국면 {regime.get('regime')} (업비트 v1/ticker 조회 실패 — "
                       f"이번 회차 BTC 국면·24h 변동 계산 생략, 가격 미보간)")
    else:
        regime_line = (f"- BTC 국면 {regime.get('regime')} (24h {regime.get('chg24_pct'):+.2f}%, "
                       f"3일 {regime.get('chg3_pct'):+.2f}%, 20일선 대비 {regime.get('ma20_gap_pct'):+.2f}%)")
    lines = [
        f"# ⚔️ Jene 본선 {meta['round']}라운드 브리핑 — {iso_kst(now)}",
        "",
        f"**누적수익률 {cum:+.2f}% · 평가금액 {eq:,.0f}원 (시작 {meta['initial_krw']:,.0f}원)**",
        "",
        f"- MDD {book.state.get('mdd_pct', 0.0):.2f}% · 현재 낙폭 {dd:+.2f}% · 최고 평가 {book.state.get('peak_equity_krw', 0.0):,.0f}원",
        f"- MDD 기준: 공식(FINAL) 스냅샷·FINAL 정산과 잠정(PROVISIONAL)·구버전 보류(PENDING_HOLD) 평가금액을 모두 포함(주최자 확정 2026-12-30 00:16 KST) · "
        f"2026-12-30 12:51 KST 변경: 잠정은 보류 없이 원래 분봉 → 이어지는 5개 → 업비트 기록의 앞선 분봉으로 확정 · 잠정/미정산 "
        f"{len(state.get('provisional_snapshots') or [])}건은 원장에 잠정 표시를 유지한 채 아래에 명시 공개(순위용 MDD 포함)",
        *[f"  - 잠정/보류 seq {p['seq']} [{p['snapshot_kind']}] {p['ts_kst']} fx_status {p['fx_status']} "
          f"평가 {p.get('equity_krw')}원(scheduled {p.get('scheduled_kst')}) → 정산 {p.get('settlement_status') or '미정산'} · 순위 MDD 포함"
          for p in (state.get('provisional_snapshots') or [])],
        *[f"  - 매매 체결 환산 잠정 seq {h['target_seq']} ({h.get('row_type')}·{h.get('trade_kind')} {h.get('symbol')}) "
          f"자리값 {h.get('fx_provisional_krw')} · 기준시각 {h.get('fx_ref_ms')} · 60초 기한 {h.get('fx_grace_deadline_ms')} "
          f"→ 유예 안 원래 분봉 또는 기한 초과 뒤 앞선 분봉으로 fx_trade_settlement 정산(매매·청산은 계속)"
          for h in (state.get('fx_trade_holds') or [])],
        regime_line,
        f"- USDT/KRW {fx_info.get('fx_krw')} ({fx_info.get('fx_source') or fx_info.get('source')}, 봉 {fx_info.get('candle_kst')}, 상태 {fx_info.get('fx_status')}, 수신 {fx_info.get('fx_recv_ms')})",
        f"- 원장 {len(ledger.rows)}줄 · 누적 수수료 {book.state['totals']['fees_krw'] + book.state['totals']['fees_usdt'] * float(fx_info['fx_krw']):,.0f}원 · 추가 비용 {book.state['totals']['extra_krw'] + book.state['totals']['extra_usdt'] * float(fx_info['fx_krw']):,.0f}원",
        f"- 상태 {meta['status']} · 실행 {meta.get('runs', 0)}회 · 이익락 {meta.get('round_lock')}",
        *([] if not (val.get("missing_marks") or []) else
          [f"- ⚠️ 호가 누락으로 평가 확정 보류({val.get('valuation_status')}) {len(val.get('missing_marks') or [])}건 — "
           + " ; ".join(f"거래소 {m.get('venue')} · 코인 {m.get('coin')} · 수량 {m.get('qty')} · 시각 {m.get('ts_kst')} · "
                        f"실패 이유 {m.get('reason')} · 마지막 호가 {m.get('last_mark')} ({m.get('last_mark_ts_kst')})"
                        for m in (val.get("missing_marks") or []))]),
        _whale_flow_brief_line(state),
        "",
        "## 거래소별 잔고",
    ]
    for v in VENUES:
        b = book.state["venues"][v]
        coins = ", ".join(f"{c} {q:,.6f}" for c, q in (b.get("coins") or {}).items()) or "—"
        lines.append(f"- {v}: KRW {b['KRW']:,.2f} · USDT {b['USDT']:,.4f} · 코인 {coins}")
    if book.state["transit"]:
        for t in book.state["transit"]:
            lines.append(f"- 전송 중: {t['amount']:.4f} {t['asset']} {t['from_venue']}→{t['to_venue']} (도착 {iso_kst(datetime.fromtimestamp(t['eta_ms']/1000.0, KST))})")
    lines += ["", "## 현물 포지션"]
    if not state["spot_positions"]:
        lines.append("- 없음")
    for p in state["spot_positions"]:
        pven = p.get("venue", "upbit")
        px = marks.get(f"{pven}:{p['coin']}", p.get("last_price"))
        lines.append(f"- {p['coin']} ({pven} {p['market']}) qty {p['qty']:,.6f} · 진입 {p['entry_price']:,.6g} · 현재 {px:,.6g} · "
                     f"손절선 {p.get('stop_price')} · 점수 {p.get('score')} · 진입 {p.get('opened_at_kst')}")
    lines += ["", "## 선물 포지션"]
    if not book.state["positions"]:
        lines.append("- 없음")
    for key, p in book.state["positions"].items():
        mk = marks.get(key, p.get("mark_px_usdt"))
        tag = "[major] " if p.get("sleeve") == st.MAJOR_SLEEVE else (
            "[overheat_short] " if p.get("sleeve") == st.OVERHEAT_SHORT_SLEEVE else "")
        lines.append(f"- {tag}{p['side']} {p['inst_id']} {p['contracts']}계약(ctVal {p['ct_val']}) · 진입 {p['entry_px_usdt']:.8g} · "
                     f"표시 {mk} · 배율 {p['leverage']}x(한도 {p['max_lever']}, 확인 {p['lever_checked_ms']}) · mmr {p['mmr']} · "
                     f"청산가 {p['liq_px_usdt']} · 펀딩누계 {p.get('funding_usdt', 0):+.6f} USDT · 손절 {p.get('stop_px_usdt')}")
    lines += ["", "## 최근 스냅샷(원장 마지막 5줄)"]
    for r in ledger.rows[-5:]:
        if r.get("type") == "snapshot":
            lines.append(f"- seq {r['seq']} {r['ts_kst']} [{r.get('snapshot_kind')}] 평가 {r['equity_krw']:,.2f}원 낙폭 {r.get('drawdown_pct'):.3f}% MDD {r.get('mdd_pct'):.3f}%")
        else:
            lines.append(f"- seq {r['seq']} {r['ts_kst']} {r.get('type')} {r.get('trade_kind') or r.get('event') or ''} {r.get('symbol') or ''} {r.get('reason') or ''}")
    lines += ["", "## 후보 상위 (이번 회차 스캔)", "| 종목 | 점수 | 통과 | 사유 |", "| --- | ---: | --- | --- |"]
    for r in state.get("last_scan", [])[:12]:
        lines.append(f"| {r.get('coin')} | {r.get('score')} | {'OK' if r.get('passed') else '—'} | {','.join(r.get('rejects') or []) or '—'} |")
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def record_strategy_change(cfg: dict, round_no: int, state_dir: str | None, note: str,
                           now: datetime | None = None) -> int:
    """4-3: 전략을 바꿨을 때 시각과 이유를 append-only 원장에 남긴다."""
    now = now or datetime.now(KST)
    paths = round_paths(cfg, round_no, state_dir)
    led = Ledger(paths["ledger"]).load()
    if not led.rows:
        print("아직 라운드 원장이 없습니다 (라운드 시작 전).", file=sys.stderr)
        return 2
    row = led.append({"type": "strategy_change", "ts_kst": iso_kst(now), "round": int(round_no),
                      "engine_version": cfg["version"], "note": note})
    print(f"strategy_change seq {row['seq']} 기록: {note}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Jene 본선 엔진 (PAPER ONLY · 공개 API)")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--round", type=int, default=None, help="라운드 번호 (기본: 현재 시각으로 자동)")
    ap.add_argument("--state-dir", default=None, help="출력 폴더 (기본: jene/finals/rounds/roundN)")
    ap.add_argument("--dry-run", action="store_true", help="파일 저장 없이 결과만 출력")
    ap.add_argument("--scan-only", action="store_true", help="후보 스캔만 출력")
    ap.add_argument("--as-of", default=None, help="기준 시각 KST ISO (시험용)")
    ap.add_argument("--log-change", default=None, help="전략 변경 시각·이유를 원장에 한 줄 추가하고 끝낸다")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    if args.log_change:
        round_no = args.round or select_round(cfg, None, datetime.now(KST))[0]
        return record_strategy_change(cfg, round_no, args.state_dir, args.log_change)
    return run_cycle(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
