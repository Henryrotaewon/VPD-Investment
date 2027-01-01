#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jene 본선 엔진 — 계산 커널 (회계·호가 체결·원장·MDD)  · PAPER ONLY

본선 1라운드 매매원칙(확정, 2026-12-28 / 일정 변경 2026-12-29)의 "돈과 재고(1조)·체결(2조)·
비용과 선물(3조)·원장과 MDD 스냅샷(5조·6조)"을 그대로 코드로 옮긴 순수 계산 커널이다.
네트워크 호출은 전혀 없다 — 시세·호가는 market.py 가 가져와 Quote 로 넘긴다.

핵심 규칙 구현
- 1-4  음수 잔고 불허: 현금/코인/USDT/증거금이 모자라면 그 거래를 거절한다(Reject).
- 1-5  전송 중 잠금: 출발 거래소에서 (금액+수수료)를 즉시 빼고 도착 전까지 transit 에 묶어
        평가금액에는 정확히 한 번만 센다.
- 2-1  실제 호가 체결: 살 때는 매도호가(asks), 팔 때는 매수호가(bids)를 단계별로 소화한다.
- 2-3  호가 잔량 10% 상한: 단계(가격)마다 보이는 잔량의 10%까지만 쓴다. 이미 쓴 물량은
        호가가 갱신되기 전까지(같은 가격·같은 표시 잔량이면) 다시 쓰지 않는다.
- 2-5  5초 신선도: recv_ms 기준 5초를 넘긴 호가로는 새로 진입하지 않는다.
- 3-1  수수료: 거래소별 VIP0 시장가 + 국내 원화마켓은 누구나 무료로 신청해 받는 할인(2026-12-30 15:48 KST 주최자 변경):
        업비트 0.05%, 빗썸 0.04%(기존 0.25% → 변경), OKX USDT 무기한 0.05%. 코인원 0%·디지털엑스(구 코빗) 0%는
        확정 요율만 기록(Jene 미검증·미사용 — 계산기 거래소 목록 미포함).
        Gate BTC_USDT 무기한선물도 0.05%로 확정(2026-12-30 08:54 KST)됐으나 Jene은 Gate를 거래하지 않는다(참고).
- 3-2  추가 비용: 체결 금액의 편도 0.05%를 수수료와 별도로 뺀다.
- 3-3  선물: 격리(OKX 공식) 강제청산가, 유지증거금률(mmr), 배율·거래소 한도·확인 시각 기록.
        한도를 확인하지 못했거나 한도 초과면 진입하지 않는다.
- 5-1  append-only 원장: 감사 순번(seq) + 해시 체인(prev_hash) + 호가/수신 시각/잔고 스냅샷.
- 6-5  MDD: 시작 500만원·매시 정각·체결 직후·매일 07:30·종료 09:00 평가 스냅샷의 고점 대비 최대 하락률.
        60초 유예 초과로 잠정 보류(PENDING_HOLD)·잠정(PROVISIONAL)된 평가금액도 순위용 MDD에 포함(주최자 확정 2026-12-30 00:16 KST).
        평가의 5분 예외(주최자 확정 2026-12-30 11:06 KST, 매매원칙 3-4): 평가만 원래 분봉을 60초 안에 못 받으면
        이어지는 1분봉 5개(끝난 뒤부터 다섯째 봉 종료+60초=기준 분 경계+360초까지; 2026-12-30 16:40 최종본·v4 확정 해석으로
        봉별 종료+60초 마감 폐지) 중 가장 빠른 완료 분봉으로 확정하고(확정 전이면 60초 이후라도 원래 분봉 우선) 어느 분봉을 썼는지
        원장에 적는다. 매매 체결·펀딩·강제청산 환산에는 이 예외·기준시각 뒤 분봉을 절대 쓰지 않는다(validate_trade_fx).
        주최자 확정 2026-12-30 12:51 KST(매매원칙 3-4 재변경): 분봉이 없어도 보류(PENDING_HOLD)하지 않고 금액을 확정한다.
        매매 체결은 원래 분봉이 아직 없고 60초 유예 안이면 매매를 멈추지 않고 환산금액만 잠정(PROVISIONAL ·
        fx_candle_slot=placeholder · fx_prior_fallback_used=false)으로 두고(state.fx_trade_holds), 60초 안 원래 분봉이 오면
        그 종가로, 기한을 넘기면 그때 비로소 업비트 기록의 앞선 분봉(원래 분봉보다 먼저 끝난 업비트 KRW-USDT 1분봉 가운데
        가장 최근 것, 받는 기한 없음)으로 fx_trade_settlement append-only 정산 줄에서 FINAL 확정한다(확정 후 불변).
        잠정→확정 시 KRW/USDT 잔고는 그대로이고, 환율에 따라 원화 환산액이 바뀌는 통계(realized_krw·funding_krw)만
        차액(krw_adjustment)을 더해 맞춘다. 평가는 원래 분봉 → 이어지는 5개 → 앞선 분봉 순서로 확정한다.
        뒤에 나온 분봉은 지금처럼 쓸 수 없다(fx_candle_slot=prior_upbit·fx_candle_offset_min<0·fx_prior_fallback_used).

숫자 규칙: 중간 계산은 반올림하지 않는다(부동소수 그대로). 계약 수는 주문 단위(lotSz)로 내림(절사).
원장·평가 표시만 원 단위로 반올림한다(원 단위 오차 ≤ 1원).
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

KST = timezone(timedelta(hours=9))

# 주입 가능한 시계(주문 시점 시각, ms) — 2026-12-30 감사 피드백 2번 보완.
# 시험에서는 core.set_clock(lambda: ...) 로 실제 주문 시점을 고정할 수 있다.
_CLOCK = [time.time]
_CLOCK_INJECTED = [False]


def set_clock(fn=None) -> None:
    """주문 시점 시계를 주입한다(None 이면 실제 time.time 으로 되돌림)."""
    _CLOCK[0] = fn if fn is not None else time.time
    _CLOCK_INJECTED[0] = fn is not None


def clock_injected() -> bool:
    return bool(_CLOCK_INJECTED[0])


def get_clock():
    return _CLOCK[0]


def clock_ms() -> int:
    """현재 시계의 ms 시각(주문 시점)."""
    return int(_CLOCK[0]() * 1000)

# 3-1 확정 수수료표 (일반계정 VIP0 시장가 + 국내 원화마켓 무료 신청 할인, 주최자 확정 2026-12-28 · 국내 할인 요율 2026-12-30 15:48 KST 변경)
# 국내 4사 확정: 업비트 0.05% · 빗썸 0.04% · 코인원 0% · 디지털엑스(구 코빗) 0% (공통 추가 비용 편도 0.05%는 네 곳 모두 별도).
# 거래량 등급·거래소 코인 할인 제외.
# 전략 v1.5 (2027-01-01): 코인원 KRW 현물(0%)을 스마트 라우팅 거래소로 연결한다 — 요율은 config.fees.coinone_krw_taker_pct
# 를 engine.fee_rates(cfg)가 읽어 Book.fee_rates["coinone"]=0.0 으로 넣는다(core.FEE_RATES 실거래소 목록은 기존 3곳 그대로 —
# 기존 단위시험 test_finals·test_v4_final_rules 가 "coinone not in FEE_RATES" 를 단언하므로 유지). 디지털엑스는 확정 요율만 기록(미사용).
FEE_RATES: dict[str, float] = {
    "upbit": 0.0005,    # 업비트 KRW 0.05%
    "bithumb": 0.0004,  # 빗썸 KRW 0.04% (2026-12-30 15:48 KST 변경, 기존 0.25%)
    "okx": 0.0005,      # OKX USDT 무기한 0.05%
}
EXTRA_RATE = 0.0005        # 3-2 편도 추가 비용 0.05%
LEVEL_FRACTION = 0.10      # 2-3 호가 잔량 10% 상한
ENTRY_MAX_AGE_MS = 5000    # 2-5 진입 5초 신선도
ARB_SIMULTANEITY_MS = 2000  # 2-4 차익거래 양쪽 호가 동시성 (참고 상수)
FX_GRACE_MS = 60_000       # 회람 ③ USDT/KRW 고정 1분봉 수신·정산 유예 60초 (호가 5초·차익 2초와 별개)
FX_FINAL = "FINAL"
FX_PROVISIONAL = "PROVISIONAL"
FX_PENDING_HOLD = "PENDING_HOLD"
FX_PLACEHOLDER_SLOT = "placeholder"      # 매매 체결 환산 잠정(PROVISIONAL) 자리값 슬롯 (분봉 확정 아님)
FX_TRADE_SETTLEMENT = "fx_trade_settlement"   # 잠정 매매 체결 환산의 append-only FINAL 정산 줄
FX_CARRY_LAST_FINAL = "CARRY_LAST_FINAL"   # (구버전 원장 호환) 12:51 변경 전 직전 FINAL 환율 캐리 표시 — 새로 생성하지 않는다
# 2026-12-30 11:06 KST 주최자 확정(매매원칙 3-4 평가의 5분 예외): 평가에 한해 원래 분봉을 60초 안에
# 못 받으면 이어지는 1분봉 5개를 쓴다. 다섯 번째 봉 종료 뒤 60초(기준시각 + 360초)가 전체 기한이다.
FX_EVAL_FALLBACK_CANDLES = 5
FX_EVAL_WINDOW_MS = (FX_EVAL_FALLBACK_CANDLES + 1) * FX_GRACE_MS   # ref(분 경계) + 360초
FX_EVAL_POLICY = "5min_eval_fallback_v1"
# 2026-12-30 12:51 KST 주최자 확정(매매원칙 3-4 재변경): 앞선 분봉(원래 분봉보다 먼저 끝난 업비트 1분봉 중 가장 최근,
# 업비트 기록 기준·받는 기한 없음)으로 매매 체결·평가를 확정한다. fx_candle_slot 이 아래 슬롯이면 앞선 분봉이다.
FX_PRIOR_SLOTS = ("prior_upbit", "prior_bithumb_fallback")
FX_PRIOR_POLICY = "prior_upbit_candle_v1"
FX_META_KEYS = ("fx_krw", "source", "fx_source", "candle_kst", "candle_ts_ms", "candle_end_kst",
                "fallback", "fx_ref_ms", "fx_recv_ms", "fx_candle_start_ms", "fx_candle_end_ms",
                "fx_primary_candle_start_ms", "fx_primary_candle_end_ms",
                "fx_candle_slot", "fx_candle_offset_min", "fx_eval_exception_used", "fx_prior_fallback_used",
                "fx_hold_deadline_ms", "fx_grace_ok", "fx_status", "fx_evidence")


def fx_eval_window_end_ms(ref_ms: int) -> int:
    """평가 5분 예외의 전체 기한(ms): 원래 분봉 분 경계 + 360초(다섯 번째 봉 종료 + 60초)."""
    bucket = (int(ref_ms) // 60_000) * 60_000
    return max(int(ref_ms) + FX_GRACE_MS, bucket + FX_EVAL_WINDOW_MS)


def is_prior_fx(fx_info) -> bool:
    """앞선 분봉(2026-12-30 12:51 KST · 매매원칙 3-4)으로 확정된 환율 메타인가."""
    if not isinstance(fx_info, dict):
        return False
    if fx_info.get("fx_prior_fallback_used") is True:
        return True
    if fx_info.get("fx_candle_slot") in FX_PRIOR_SLOTS:
        return True
    off = fx_info.get("fx_candle_offset_min")
    return off is not None and int(off) < 0


def validate_trade_fx(fx_info) -> None:
    """매매 체결 환산에는 평가의 5분 예외(뒤 분봉)를 절대 쓰지 못하게 강제한다.

    2026-12-30 12:51 KST 주최자 확정(매매원칙 3-4): 원래 분봉(offset 0)을 60초 안에 못 받으면
    '앞선 분봉'(원래 분봉보다 먼저 끝난 업비트 1분봉 중 가장 최근, offset<0 · slot=prior_upbit)을
    쓰는 것은 허용한다. 뒤에 나온 분봉(offset>0 · eval_fallback · 원래 분봉 종료 이후 완료 봉)은 계속 거부한다.

    2026-12-30 주최자 수정(매매 체결 60초 유예 잠정 처리): 60초 유예가 끝나기 전 원래 분봉이 아직 없으면
    매매는 계속하되 환산은 잠정(PROVISIONAL · fx_candle_slot=placeholder · fx_prior_fallback_used=false)으로만
    기록한다. 잠정 자리값이 확정(FINAL) 분봉을 사칭하지 못하도록 slot=placeholder 를 요구한다.
    """
    if not isinstance(fx_info, dict):
        return
    if fx_info.get("fx_eval_exception_used") is True or fx_info.get("fx_candle_slot") == "eval_fallback":
        raise Reject("EVAL_FX_EXCEPTION_FORBIDDEN_FOR_TRADE",
                     {"fx_candle_slot": fx_info.get("fx_candle_slot"),
                      "fx_candle_offset_min": fx_info.get("fx_candle_offset_min")})
    off = fx_info.get("fx_candle_offset_min")
    slot = fx_info.get("fx_candle_slot")
    if off is not None and int(off) > 0:
        raise Reject("LATER_CANDLE_FORBIDDEN_FOR_TRADE", {"fx_candle_offset_min": off})
    if off is not None and int(off) < 0:
        if slot not in FX_PRIOR_SLOTS or fx_info.get("fx_prior_fallback_used") is not True:
            raise Reject("PRIOR_CANDLE_SLOT_REQUIRED",
                         {"fx_candle_slot": slot, "fx_candle_offset_min": off})
    end = fx_info.get("fx_candle_end_ms")
    ref = fx_info.get("fx_ref_ms")
    if end is not None and ref is not None:
        bucket = (int(ref) // 60_000) * 60_000
        # 원래 분봉의 종료(분 경계) 이후에 끝난 봉은 '뒤에 나온 분봉'이다 — 매매 환산 금지
        if int(end) > bucket:
            raise Reject("LATER_CANDLE_FORBIDDEN_FOR_TRADE",
                         {"fx_candle_end_ms": end, "fx_ref_ms": ref, "primary_bucket_ms": bucket})
        if off is not None and int(off) < 0 and int(end) != bucket + int(off) * 60_000:
            raise Reject("PRIOR_CANDLE_OFFSET_MISMATCH",
                         {"fx_candle_end_ms": end, "fx_ref_ms": ref, "fx_candle_offset_min": off})
        if slot == "prior_upbit" and int(end) > bucket - 60_000:
            raise Reject("PRIOR_CANDLE_NOT_BEFORE_PRIMARY",
                         {"fx_candle_end_ms": end, "primary_bucket_ms": bucket})
    if (fx_info.get("fx_status") or FX_FINAL) == FX_PROVISIONAL:
        # 잠정 자리값은 반드시 placeholder 슬롯 — 확정 분봉(primary/prior)이나 앞선 분봉 표시를 달 수 없다.
        if slot != FX_PLACEHOLDER_SLOT or fx_info.get("fx_prior_fallback_used") is True:
            raise Reject("PROVISIONAL_SLOT_REQUIRED",
                         {"fx_candle_slot": slot, "fx_prior_fallback_used": fx_info.get("fx_prior_fallback_used")})
        if off is not None and int(off) != 0:
            raise Reject("PROVISIONAL_SLOT_REQUIRED", {"fx_candle_offset_min": off})


def trade_fx_krw_exposure(row: dict) -> tuple[float, str | None]:
    """매매 체결·펀딩·강제청산 줄 가운데 환율에 따라 원화 환산액이 바뀌는 금액(USDT 기준, 부호 포함)과
    해당 원화 통계 이름을 돌려준다.

    - swap_close: realized_usdt × fx → totals.realized_krw (실현손익)
    - liquidation: -lost_usdt × fx → totals.realized_krw (강제청산 손실)
    - funding: amount_usdt × fx → totals.funding_krw (펀딩 수취/지급)
    - spot_buy/spot_sell(KRW 시장)·swap_open(증거금은 USDT 그대로): 환율이 원화 잔고·통계를 바꾸지 않는다(0).
    KRW 현금 자체는 어떤 체결에서도 바뀌지 않으므로, 잠정→확정 정산은 위 원화 통계만 차액만큼 조정한다.
    """
    t = row.get("type")
    k = row.get("trade_kind")
    if t == "trade" and k == "swap_close":
        return float(row.get("realized_usdt") or 0.0), "realized_krw"
    if t == "liquidation":
        return -float(row.get("lost_usdt") or 0.0), "realized_krw"
    if t == "funding":
        return float(row.get("amount_usdt") or 0.0), "funding_krw"
    return 0.0, None


def _trade_fx_fields(fx_info) -> dict:
    """체결·펀딩·청산 줄에 남기는 환율 메타(어느 분봉을 쓴 매매 환산인지 증빙)."""
    out: dict[str, Any] = {"fx_trade_later_candle_forbidden": True}
    if isinstance(fx_info, dict):
        out.update({
            "fx_source": fx_info.get("fx_source") or fx_info.get("source"),
            "fx_ref_ms": fx_info.get("fx_ref_ms"),
            "fx_recv_ms": fx_info.get("fx_recv_ms"),
            "fx_candle_start_ms": fx_info.get("fx_candle_start_ms"),
            "fx_candle_end_ms": fx_info.get("fx_candle_end_ms"),
            "fx_primary_candle_start_ms": fx_info.get("fx_primary_candle_start_ms"),
            "fx_primary_candle_end_ms": fx_info.get("fx_primary_candle_end_ms"),
            "fx_candle_slot": fx_info.get("fx_candle_slot"),
            "fx_candle_offset_min": fx_info.get("fx_candle_offset_min"),
            "fx_eval_exception_used": bool(fx_info.get("fx_eval_exception_used") or False),
            "fx_prior_fallback_used": bool(fx_info.get("fx_prior_fallback_used") or False),
            "fx_hold_deadline_ms": fx_info.get("fx_hold_deadline_ms"),
            "fx_grace_ok": fx_info.get("fx_grace_ok"),
            "fx_status": fx_info.get("fx_status") or FX_FINAL,
            "fx_evidence": fx_info.get("fx_evidence"),
        })
    return out

VENUES = ("upbit", "bithumb", "okx", "coinone")   # v1.5: 코인원 KRW 현물 추가(기존 3곳 동작 불변)
EPS = 1e-9


def _walk_reject_detail(res: dict, **base) -> dict:
    """호가 체결 거절의 상세(기본 + 주문 시점·나이 근거)를 만든다 — STALE_QUOTE 등 거부 사유 추적용."""
    d = dict(base)
    for k in ("quote_id", "quote_ts_ms", "quote_recv_ms", "order_ts_ms", "filled_at_ms",
              "age_ms", "age_ts_ms", "age_recv_ms", "requested"):
        if res.get(k) is not None:
            d[k] = res.get(k)
    return d


class Reject(Exception):
    """규칙(음수 잔고·잔량 10% 상한·신선도·배율 등)으로 거래를 실행하지 않는다."""

    def __init__(self, code: str, detail: Any = None):
        super().__init__(code if detail is None else f"{code}: {detail}")
        self.code = code
        self.detail = detail


# --------------------------------------------------------------------------
# 시간·숫자 유틸 (예비 엔진 jene/engine.py 와 같은 규약)
# --------------------------------------------------------------------------
def to_kst(dt: datetime | str) -> datetime:
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=KST)
    return dt.astimezone(KST)


def iso_kst(dt: datetime | str) -> str:
    return to_kst(dt).isoformat(timespec="seconds")


def ts_ms(dt: datetime | str) -> int:
    return int(round(to_kst(dt).timestamp() * 1000))


def floor_step(x: float, step: float) -> float:
    """주문 단위(step)로 내림(절사). 부동소수 오차는 1e-9 완충."""
    if not step or step <= 0:
        return float(x)
    n = math.floor(float(x) / float(step) + 1e-9)
    return round(n * float(step), 12)


def fmt_px(px: float) -> str:
    return f"{float(px):.12g}"


def atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def atomic_write_json(path: Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


# --------------------------------------------------------------------------
# 호가 (Quote) · 호가 사용량 (10% 상한 · 갱신 전 재사용 금지)
# --------------------------------------------------------------------------
def make_quote(venue: str, symbol: str, kind: str, asks: list, bids: list,
               ts_ms_: int, recv_ms: int, seq: Any = None) -> dict:
    """asks: [[price, size], ...] 오름차순, bids: [[price, size], ...] 내림차순."""
    a = [[float(p), float(s)] for p, s in asks if float(s) > 0 and float(p) > 0]
    b = [[float(p), float(s)] for p, s in bids if float(s) > 0 and float(p) > 0]
    a.sort(key=lambda x: x[0])
    b.sort(key=lambda x: -x[0])
    q = {
        "quote_id": f"{venue}:{symbol}:{int(ts_ms_)}:{seq if seq is not None else ''}",
        "venue": venue, "symbol": symbol, "kind": kind,
        "ts_ms": int(ts_ms_), "recv_ms": int(recv_ms),
        "asks": a, "bids": b, "seq": seq,
    }
    return q


class QuoteBook:
    """한 회차(또는 시험 시나리오)의 호가 스냅샷과 단계별 사용량.

    사용량 규칙(2-3): 단계 가격마다 min(보이는 잔량의 10%, 남은 필요량)만 쓴다.
    새 호가 스냅샷(새 타임스탬프·새 quote_id)을 받으면 "호가가 새로 갱신"된 것이므로 사용량을
    0에서 새로 시작한다. 같은 스냅샷을 다시 넣는 경우(quote_id 동일)에는 이미 쓴 물량을 그대로
    이어 붙여 "갱신 전 재사용 금지"를 지킨다.
    """

    def __init__(self, level_fraction: float = LEVEL_FRACTION):
        self.level_fraction = float(level_fraction)
        self.quotes: dict[tuple[str, str], dict] = {}
        self.usage: dict[tuple[str, str], dict] = {}

    def put(self, quote: dict) -> None:
        key = (quote["venue"], quote["symbol"])
        prev_q = self.quotes.get(key)
        if prev_q is not None and prev_q.get("quote_id") == quote.get("quote_id"):
            # 같은 스냅샷 재등록 → 사용량 유지 (갱신 전 재사용 금지)
            self.quotes[key] = quote
            return
        # 새 스냅샷(갱신) → 단계별 사용량을 0에서 새로 시작
        nu: dict[str, dict] = {"ask": {}, "bid": {}}
        for side_name, levels in (("ask", quote["asks"]), ("bid", quote["bids"])):
            for px, sz in levels:
                nu[side_name][fmt_px(px)] = {"size": sz, "used": 0.0}
        self.usage[key] = nu
        self.quotes[key] = quote

    def get(self, venue: str, symbol: str) -> dict | None:
        return self.quotes.get((venue, symbol))

    def used_at(self, venue: str, symbol: str, side_name: str, price: float) -> float:
        u = self.usage.get((venue, symbol), {}).get(side_name, {}).get(fmt_px(price))
        return float(u["used"]) if u else 0.0

    def walk(self, venue: str, symbol: str, side: str, qty: float, now_ms: int,
             is_entry: bool = True, max_age_ms: int = ENTRY_MAX_AGE_MS,
             commit: bool = False, from_book: bool = True) -> dict:
        """실제 호가 단계를 소화하는 체결 시뮬레이션.

        side: "buy" → 매도호가(asks) 소화 / "sell" → 매수호가(bids) 소화
        qty: 살(팔) 코인 수량 (선물은 계약수×ctVal 로 환산한 코인 수량).
        반환: {"ok": bool, "reject": code|None, "filled", "notional", "vwap", "levels", "partial", ...}
        """
        q = self.quotes.get((venue, symbol))
        if q is None:
            return {"ok": False, "reject": "NO_QUOTE", "filled": 0.0, "notional": 0.0, "vwap": 0.0,
                    "levels": [], "partial": True, "requested": float(qty)}
        # 나이: 거래소 발행시각(ts)과 수신시각(recv) 중 이른 시각 기준 → 둘 다 5초 이내여야 통과.
        # 나이: 주문하는 순간의 실제 시각(now_ms=order_ts_ms) 기준으로 발행시각(ts)·수신시각(recv)을 각각 계산.
        age_ts = int(now_ms) - int(q["ts_ms"])
        age_recv = int(now_ms) - int(q["recv_ms"])
        age = max(age_ts, age_recv)
        base = {"quote_id": q["quote_id"], "quote_ts_ms": q["ts_ms"], "quote_recv_ms": q["recv_ms"],
                "order_ts_ms": int(now_ms), "filled_at_ms": int(now_ms),
                "age_ms": age, "age_ts_ms": age_ts, "age_recv_ms": age_recv, "requested": float(qty)}
        if is_entry:
            # 감사 피드백 2번: 신규 진입은 발행시각·수신시각 모두 0 <= 나이 <= 5초(5초 포함)여야 한다.
            # 음수 나이(발행·수신 시각이 주문 시점보다 미래)는 오래된 호가·시계 오류를 숨기므로 거절한다.
            if age_ts < 0 or age_recv < 0:
                return {"ok": False, "reject": "QUOTE_TIMESTAMP_IN_FUTURE", "filled": 0.0, "notional": 0.0,
                        "vwap": 0.0, "levels": [], "partial": True, **base}
            if age > int(max_age_ms):
                return {"ok": False, "reject": "STALE_QUOTE", "filled": 0.0, "notional": 0.0, "vwap": 0.0,
                        "levels": [], "partial": True, **base}
        if qty <= 0:
            return {"ok": False, "reject": "ZERO_QTY", "filled": 0.0, "notional": 0.0, "vwap": 0.0,
                    "levels": [], "partial": True, **base}
        side_name = "ask" if side == "buy" else "bid"
        key = (venue, symbol)
        levels = q["asks"] if side == "buy" else q["bids"]
        usage = self.usage.setdefault(key, {"ask": {}, "bid": {}}).setdefault(side_name, {})
        remaining = float(qty)
        filled = 0.0
        notional = 0.0
        detail: list[dict] = []
        tol = max(float(qty) * 1e-9, 1e-12)
        for i, (px, sz) in enumerate(levels):
            if remaining <= tol:
                break
            pk = fmt_px(px)
            u = usage.get(pk)
            if u is None or abs(u["size"] - sz) > 1e-12 * max(1.0, abs(sz)):
                u = {"size": sz, "used": 0.0}
                usage[pk] = u
            cap = self.level_fraction * sz - float(u["used"])
            if cap <= tol:
                continue
            take = min(remaining, cap)
            u["used"] = float(u["used"]) + take
            filled += take
            notional += take * px
            detail.append({"level": i, "price": px, "visible": sz, "used_before": round(u["used"] - take, 12),
                           "taken": take})
            remaining -= take
        partial = remaining > tol
        if filled <= tol:
            return {"ok": False, "reject": "NO_LIQUIDITY_AT_10PCT", "filled": 0.0, "notional": 0.0, "vwap": 0.0,
                    "levels": detail, "partial": True, **base}
        return {"ok": True, "reject": None, "filled": filled, "notional": notional,
                "vwap": notional / filled, "levels": detail, "partial": partial, "remaining": max(remaining, 0.0),
                **base}

    # 사용량 되돌리기: Book 은 주문 전 `copy.deepcopy(qs.usage[key])` 를 떠 두고, 거절되면
    # 그 값으로 usage[key] 를 되돌린다(거절 = 호가 미소모). 정상 체결이면 walk 가 갱신한
    # 사용량이 그대로 남는다.


def arb_pair_check(q_left: dict | None, q_right: dict | None, decision_ms: int,
                   signal_ms: int | None = None, max_age_ms: int = ENTRY_MAX_AGE_MS,
                   simultaneity_ms: int = ARB_SIMULTANEITY_MS) -> dict:
    """차익거래 양쪽 호가의 동시성·신선도 판정 (원칙 2-1·2-4·2-5, 2026-12-29 확정).

    - 동시성: 두 호가의 **수신시각 차이** ≤ 2초. 거래소 발행시각 차이는 공통 합격 조건이 아니며
      판정에 쓰지 않고 증빙(ts_skew_ms)으로만 남긴다.
    - 신선도: 각 호가 독립적으로 판단시각 기준 5초 이하(5초 포함). 나이는 발행·수신 중 이른 시각 기준.
    - 신호 후 수신: signal_ms 가 주어지면 각 호가 recv_ms > signal_ms 여야 한다(원칙 2-1).
    """
    if q_left is None or q_right is None:
        return {"ok": False, "reasons": ["NO_QUOTE"], "recv_skew_ms": None, "ts_skew_ms": None}
    reasons: list[str] = []
    ages: dict[str, dict] = {}
    for tag, q in (("left", q_left), ("right", q_right)):
        age_ts = int(decision_ms) - int(q["ts_ms"])
        age_recv = int(decision_ms) - int(q["recv_ms"])
        age = max(age_ts, age_recv)
        ages[tag] = {"quote_ts_ms": int(q["ts_ms"]), "quote_recv_ms": int(q["recv_ms"]),
                     "age_ts_ms": age_ts, "age_recv_ms": age_recv, "age_ms": age}
        if age > int(max_age_ms):
            reasons.append(f"{tag}_STALE_QUOTE age {age}ms > {int(max_age_ms)}ms")
        if signal_ms is not None and int(q["recv_ms"]) <= int(signal_ms):
            reasons.append(f"{tag}_NOT_AFTER_SIGNAL recv {int(q['recv_ms'])}ms <= signal {int(signal_ms)}ms")
    recv_skew = abs(int(q_left["recv_ms"]) - int(q_right["recv_ms"]))
    ts_skew = abs(int(q_left["ts_ms"]) - int(q_right["ts_ms"]))
    if recv_skew > int(simultaneity_ms):
        reasons.append(f"RECV_SKEW {recv_skew}ms > {int(simultaneity_ms)}ms")
    return {"ok": not reasons, "reasons": reasons, "recv_skew_ms": recv_skew, "ts_skew_ms": ts_skew,
            "ts_skew_gate": False, "ages": ages,
            "note": "발행시각 차이(ts_skew_ms)는 공통 합격 조건이 아니며 증빙용으로만 기록"}


# --------------------------------------------------------------------------
# append-only 원장 (감사 순번 + 해시 체인)
# --------------------------------------------------------------------------
def canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def row_hash(row_without_hash: dict) -> str:
    return hashlib.sha256(canonical(row_without_hash).encode("utf-8")).hexdigest()


class Ledger:
    GENESIS = "GENESIS"

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else None
        self.rows: list[dict] = []

    # ---- 파일 ----
    def load(self) -> "Ledger":
        self.rows = []
        if self.path is not None and self.path.exists():
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        self.rows.append(json.loads(line))
        return self

    def append(self, row: dict) -> dict:
        r = copy.deepcopy(row)
        r.pop("hash", None)
        prev = self.rows[-1] if self.rows else None
        r["seq"] = (int(prev["seq"]) + 1) if prev else 1
        r["prev_hash"] = prev["hash"] if prev else self.GENESIS
        r["hash"] = row_hash(r)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
        self.rows.append(r)
        return r

    def append_correction(self, target_seq: int, note: str, now_kst: str, correction: dict | None = None) -> dict:
        """기존 줄은 고치지 않고 정정 줄을 더한다(5-1 append-only)."""
        return self.append({"type": "correction", "ts_kst": now_kst, "target_seq": int(target_seq),
                            "note": note, "correction": correction or {}})

    # ---- 검증 ----
    @staticmethod
    def verify_rows(rows: list[dict]) -> dict:
        """해시 체인·감사 순번 연속성 검사."""
        errors: list[str] = []
        prev_hash = Ledger.GENESIS
        for i, r in enumerate(rows):
            if int(r.get("seq", -1)) != i + 1:
                errors.append(f"seq 불연속: {i + 1}번째 줄 seq={r.get('seq')}")
            if r.get("prev_hash") != prev_hash:
                errors.append(f"prev_hash 불일치: seq={r.get('seq')}")
            body = {k: v for k, v in r.items() if k != "hash"}
            if row_hash(body) != r.get("hash"):
                errors.append(f"hash 불일치: seq={r.get('seq')}")
            prev_hash = r.get("hash", "")
        return {"ok": not errors, "rows": len(rows), "errors": errors}

    def verify(self) -> dict:
        return self.verify_rows(self.rows)


# --------------------------------------------------------------------------
# 통합 원장(Book) — 500만원 단일 원장, 거래소별 현금·코인·증거금
# --------------------------------------------------------------------------
def new_book_state() -> dict:
    return {
        "venues": {
            "upbit": {"KRW": 0.0, "USDT": 0.0, "coins": {}},
            "bithumb": {"KRW": 0.0, "USDT": 0.0, "coins": {}},
            "okx": {"KRW": 0.0, "USDT": 0.0, "coins": {}},
            "coinone": {"KRW": 0.0, "USDT": 0.0, "coins": {}},   # v1.5
        },
        "positions": {},   # "okx:BTC-USDT-SWAP" → perp position
        "transit": [],     # [{"id","asset","amount","to_venue","from_venue","eta_ms","created_ms"}]
        "totals": {"fees_krw": 0.0, "extra_krw": 0.0, "realized_krw": 0.0, "funding_krw": 0.0,
                   "fees_usdt": 0.0, "extra_usdt": 0.0, "realized_usdt": 0.0, "funding_usdt": 0.0},
        "peak_equity_krw": 0.0,
        "mdd_pct": 0.0,
        "last_equity_krw": 0.0,
        # 순위용 MDD 사슬: 모든 평가 포인트(FINAL·PROVISIONAL·PENDING_HOLD 포함)를 시점 순서대로.
        # 항목: {"seq", "kind", "fx_status", "eq"} — seq 는 그 평가 포인트의 snapshot 줄 seq.
        "mdd_chain": [],
        "counts": {"fills": 0, "closed": 0, "wins": 0, "losses": 0},
    }


def valuation_fee_map(fee_rates: dict | None = None) -> dict:
    """평가(순청산)에 쓰는 거래소별 편도 매매수수료율 표 — 기본은 3-1 최종 수수료표(FEE_RATES)."""
    m = dict(FEE_RATES)
    if fee_rates:
        for k, v in fee_rates.items():
            m[k] = float(v)
    return m


# --------------------------------------------------------------------------
# 2027-01-02 07:45 KST 주최자 확정 규칙 — 호가 누락 시 현물을 0원으로 평가하지 않는다
#   1) 호가를 못 읽어 0원이 되는 것은 진짜 0원이 아니므로 원장·성적표 기록 전에 여러 번 재시도·웹 시세 대체로 최대한 산출
#   2) 재시도와 웹 화면으로도 못 읽은 코인이 있으면 그 시각의 평가금액을 확정하지 않는다(PROVISIONAL_MARK_HOLD)
#   3) 주최자에게 알릴 6항목: 거래소·코인·수량·시각·실패 이유·마지막으로 읽은 호가와 그 시각
#   4) 주최자 회신은 원장에 '주최자 회신' 항목으로 적어 반영한다(수동 기록)
# --------------------------------------------------------------------------
VALUATION_STATUS_OFFICIAL = "OFFICIAL"
VALUATION_STATUS_PROVISIONAL_MARK_HOLD = "PROVISIONAL_MARK_HOLD"


def _ref_mark_price(ref) -> float | None:
    """참고 호가(직전 확인 호가)에서 가격만 꺼낸다 — 숫자 또는 {"price": ...} 딕셔너리."""
    if ref is None:
        return None
    if isinstance(ref, dict):
        for k in ("price", "mark", "last_mark"):
            if ref.get(k) is not None:
                try:
                    px = float(ref[k])
                except (TypeError, ValueError):
                    return None
                return px if px > 0 else None
        return None
    try:
        px = float(ref)
    except (TypeError, ValueError):
        return None
    return px if px > 0 else None


def _ref_mark_meta(key: str, ref) -> dict | None:
    """참고 호가를 '참고값 전용' 메타로 정리한다(확정 호가가 아니다)."""
    px = _ref_mark_price(ref)
    if px is None:
        return None
    d = ref if isinstance(ref, dict) else {}
    return {"key": key, "price": px, "ts_ms": d.get("ts_ms"), "ts_kst": d.get("ts_kst"),
            "source": d.get("source") or "last_mark", "reference_only": True}


def missing_mark_alert(venue: str, coin: str, qty: float, now, reason: str | None,
                       last_mark=None, attempts: int | None = None) -> dict:
    """주최자에게 알릴 6항목(거래소·코인·수량·시각·실패 이유·마지막으로 읽은 호가와 그 시각)."""
    now_ms = ts_ms(now) if now is not None else None
    now_kst = iso_kst(now) if now is not None else None
    meta = _ref_mark_meta(f"{venue}:{coin}", last_mark)
    return {
        "venue": venue, "coin": coin, "qty": float(qty),
        "ts_kst": now_kst, "ts_ms": now_ms,
        "reason": reason or "MARK_NOT_AVAILABLE",
        "last_mark": meta["price"] if meta else None,
        "last_mark_ts_kst": meta.get("ts_kst") if meta else None,
        "last_mark_ts_ms": meta.get("ts_ms") if meta else None,
        "last_mark_source": meta.get("source") if meta else None,
        "attempts": attempts,
    }


def snapshot_exit_cost(balances: dict, marks: dict, fx: float, fee_rates: dict | None = None,
                       extra_rate: float | None = EXTRA_RATE, reference_marks: dict | None = None) -> float:
    """'지금 모두 청산할 때' 비용(수수료 + 추가 비용) 추정을 **원화**로 계산한다 (원칙 6-2).

    - 현물: 수량 × 시세(매수호가) × (거래소 편도 수수료율 + 편도 추가비용률)  [KRW]
    - 선물: 코인 수량 × 표시가격(USDT) × (OKX 편도 수수료율 + 편도 추가비용률) × 환율  [KRW]
    현물 marks 가 없으면 reference_marks(참고 호가 전용)로만 잠정 계산한다 — 0원 고정 금지(2027-01-02).
    """
    fr = valuation_fee_map(fee_rates)
    ex = EXTRA_RATE if extra_rate is None else float(extra_rate)
    refs = reference_marks or {}
    total = 0.0
    for v, b in (balances.get("venues") or {}).items():
        r = float(fr.get(v, 0.0)) + ex
        for coin, q in (b.get("coins") or {}).items():
            if abs(float(q)) <= 0:
                continue
            mk = marks.get(f"{v}:{coin}", marks.get(coin))
            if mk is None:
                mk = _ref_mark_price(refs.get(f"{v}:{coin}", refs.get(coin))) or 0.0
            total += float(q) * float(mk) * r
    for key, p in (balances.get("positions") or {}).items():
        venue = key.split(":", 1)[0] if ":" in key else "okx"
        inst = key.split(":", 1)[1] if ":" in key else key
        mk = marks.get(key, marks.get(inst, marks.get(f"okx:{inst}")))
        if mk is None:
            mk = p.get("entry_px_usdt", 0.0)
        r = float(fr.get(venue, 0.0)) + ex
        total += float(p.get("size_coin", 0.0)) * float(mk) * r * float(fx)
    return total


def snap_valuation_kwargs(row: dict | None) -> dict:
    """스냅샷 줄에 기록된 평가 기준(valuation_basis·fee_rates·extra_rate·reference_marks)을 snapshot_equity 인자로 돌려준다.
    기준 표시가 없는 구버전 줄·공통시험 줄은 mark_to_market(비용 미차감)으로 본다."""
    row = row or {}
    return {"basis": row.get("valuation_basis") or "mark_to_market",
            "fee_rates": row.get("valuation_fee_rates"),
            "extra_rate": row.get("valuation_extra_rate"),
            "reference_marks": row.get("reference_marks") or None}


def snapshot_equity(balances: dict, marks: dict, fx: float, basis: str = "mark_to_market",
                    fee_rates: dict | None = None, extra_rate: float | None = None,
                    reference_marks: dict | None = None) -> float:
    """저장된 스냅샷 잔고(balances)·시세(marks)·환율(fx)만으로 평가금액을 다시 계산한다.
    audit.py 의 재계산과 Book.settle_fx_hold(잠정 스냅샷 정산)가 같은 식을 쓴다.

    basis='net_liquidation' 이면 원칙 6-2 의 순청산 평가금액(현물: 매수호가 − 수수료 − 추가비용,
    선물: (증거금+미실현+펀딩)×환율 − 청산 수수료·추가비용(원화 환산))을 돌려준다.
    basis='mark_to_market'(기본·구버전·공통시험)은 비용을 차감하지 않는다.
    현물 marks 가 없으면 reference_marks(참고 호가 전용)로만 잠정 계산한다 — 0원 고정 금지(2027-01-02).
    """
    fr = valuation_fee_map(fee_rates)
    ex = EXTRA_RATE if extra_rate is None else float(extra_rate)
    refs = reference_marks or {}
    net = (basis == "net_liquidation")
    total = 0.0
    for v, b in (balances.get("venues") or {}).items():
        total += float(b["KRW"]) + float(b["USDT"]) * fx
        rate = float(fr.get(v, 0.0)) + ex
        for coin, q in (b.get("coins") or {}).items():
            mk = marks.get(f"{v}:{coin}", marks.get(coin))
            if mk is None:
                mk = _ref_mark_price(refs.get(f"{v}:{coin}", refs.get(coin))) or 0.0
            val = float(q) * float(mk)
            if net:
                val -= val * rate
            total += val
    for key, p in (balances.get("positions") or {}).items():
        venue = key.split(":", 1)[0] if ":" in key else "okx"
        inst = key.split(":", 1)[1] if ":" in key else key
        mk = marks.get(key, marks.get(inst, marks.get(f"okx:{inst}")))
        if mk is None:
            mk = p.get("entry_px_usdt", 0.0)
        sign = -1.0 if p.get("side") == "short" else 1.0
        upnl = sign * (float(mk) - float(p.get("entry_px_usdt", 0.0))) * float(p.get("size_coin", 0.0))
        fund = float(p.get("funding_usdt", 0.0))
        if p.get("margin_mode", "isolated") == "isolated":
            val = (float(p.get("margin_usdt", 0.0)) + upnl + fund) * fx
        else:
            val = (upnl + fund) * fx
        if net:
            rate = float(fr.get(venue, 0.0)) + ex
            val -= float(p.get("size_coin", 0.0)) * float(mk) * rate * float(fx)
        total += val
    for t in balances.get("transit") or []:
        if t["asset"] == "USDT":
            total += float(t["amount"]) * fx
        elif t["asset"] == "KRW":
            total += float(t["amount"])
        else:
            total += float(t["amount"]) * float(marks.get(t["asset"], 0.0))
    return total


def perp_liquidation_price(side: str, entry_px: float, size_coin: float, margin_usdt: float,
                           mmr: float, fee_rate: float) -> float:
    """OKX USDT 무기한선물 격리 추정 강제청산가 (OKX 공개 공식).

    롱 : (M − n·P) / (n·(mmr + fee − 1))
    숏 : (M + n·P) / (n·(mmr + fee + 1))
    n = 코인 수량(size_coin), P = 진입가, M = 격리 증거금.
    """
    n = float(size_coin)
    if n <= 0:
        return 0.0
    sign = 1.0 if side == "short" else -1.0
    den = n * (mmr + fee_rate + sign)
    if abs(den) < 1e-18:
        return 0.0
    num = (margin_usdt + n * entry_px) if side == "short" else (margin_usdt - n * entry_px)
    return round(num / den, 10)


class Book:
    """본선 통합 원장. 모든 잔고 변동은 여기서만 일어나고 원장에 append 된다."""

    def __init__(self, state: dict | None = None, ledger: Ledger | None = None,
                 fee_rates: dict | None = None, extra_rate: float = EXTRA_RATE,
                 level_fraction: float = LEVEL_FRACTION, net_liquidation: bool = False):
        self.state = state if state is not None else new_book_state()
        # 원칙 6-2 순청산 평가(현물 매수호가 − 수수료 − 추가비용, 선물 청산비용 차감): 본선 엔진은 켠다.
        # 공통시험 v3/v4 고정 계산(core.Book 직접 생성)은 기본값(mark_to_market, 비용 미차감) 그대로다.
        self.net_liquidation = bool(net_liquidation)
        # 원장 줄이 append 될 때마다 같은 시점 상태를 저장하는 콜백(감사 2a — engine.run_cycle 이 설치)
        self.on_append = None
        # 구버전 상태에 키가 없을 수 있어 보강
        base = new_book_state()
        for k, v in base.items():
            self.state.setdefault(k, copy.deepcopy(v))
        for v in VENUES:
            self.state["venues"].setdefault(v, {"KRW": 0.0, "USDT": 0.0, "coins": {}})
            self.state["venues"][v].setdefault("KRW", 0.0)
            self.state["venues"][v].setdefault("USDT", 0.0)
            self.state["venues"][v].setdefault("coins", {})
        for k, v in base["totals"].items():
            self.state["totals"].setdefault(k, v)
        for k, v in base["counts"].items():
            self.state["counts"].setdefault(k, v)
        self.ledger = ledger
        self.fee_rates = dict(FEE_RATES)
        if fee_rates:
            self.fee_rates.update({k: float(v) for k, v in fee_rates.items()})
        self.extra_rate = float(extra_rate)
        self.level_fraction = float(level_fraction)

    # ---------- 내부 도우미 ----------
    def _fx(self, fx_info: dict | float) -> float:
        return float(fx_info["fx_krw"]) if isinstance(fx_info, dict) else float(fx_info)

    def _fx_meta(self, fx_info: dict | float) -> dict:
        if isinstance(fx_info, dict):
            meta = {k: fx_info.get(k) for k in FX_META_KEYS}
            if not meta.get("fx_status"):
                meta["fx_status"] = FX_FINAL   # 구버전·공통시험 입력은 확정으로 본다
            if not meta.get("fx_source"):
                meta["fx_source"] = meta.get("source")
            return meta
        return {"fx_krw": float(fx_info), "fx_status": FX_FINAL}

    def _row(self, kind: str, now: datetime | str, **kw) -> dict:
        row = {"type": kind, "ts_kst": iso_kst(now) if not isinstance(now, str) else now}
        row.update(kw)
        if self.ledger is not None:
            r = self.ledger.append(row)
            cb = getattr(self, "on_append", None)
            if cb is not None:
                cb(r)   # 원장 append 직후 같은 시점 state 를 원자적으로 저장(감사 2a)
            return r
        return row

    def _snap_quote(self, qs: QuoteBook, venue: str, symbol: str) -> dict | None:
        """거절 시 호가 사용량 되돌리기용: 사용량 상태를 값으로 복사해 둔다."""
        key = (venue, symbol)
        return copy.deepcopy(qs.usage.get(key))

    @staticmethod
    def _restore_quote(qs: QuoteBook, venue: str, symbol: str, usage_snapshot: dict | None) -> None:
        if usage_snapshot is None:
            return
        qs.usage[(venue, symbol)] = usage_snapshot

    def balances_view(self) -> dict:
        return {
            "venues": copy.deepcopy(self.state["venues"]),
            "positions": {k: {kk: p.get(kk) for kk in (
                "side", "contracts", "ct_val", "size_coin", "entry_px_usdt", "margin_usdt",
                "margin_mode", "leverage", "funding_usdt", "opened_ms")} for k, p in self.state["positions"].items()},
            "transit": copy.deepcopy(self.state["transit"]),
        }

    def asset_balance(self, venue: str, asset: str) -> float:
        b = self.state["venues"][venue]
        if asset == "KRW":
            return float(b["KRW"])
        if asset == "USDT":
            return float(b["USDT"])
        return float(b["coins"].get(asset, 0.0))

    def _add_asset(self, venue: str, asset: str, delta: float) -> None:
        b = self.state["venues"][venue]
        if asset == "KRW":
            b["KRW"] = float(b["KRW"]) + delta
        elif asset == "USDT":
            b["USDT"] = float(b["USDT"]) + delta
        else:
            b["coins"][asset] = float(b["coins"].get(asset, 0.0)) + delta
            if abs(b["coins"][asset]) < 1e-12:
                b["coins"].pop(asset, None)

    # ---------- 1. 입금(라운드 시작 전액 현금) ----------
    def deposit(self, venue: str, asset: str, amount: float, now: datetime | str, reason: str = "ROUND_INIT") -> dict:
        if amount <= 0:
            raise Reject("NON_POSITIVE_DEPOSIT")
        self._add_asset(venue, asset, float(amount))
        return self._row("deposit", now, venue=venue, asset=asset, amount=float(amount), reason=reason,
                         balances_after=self.balances_view())

    # ---------- 2. 현물 체결 ----------
    def spot_buy(self, venue: str, symbol: str, qty: float, qs: QuoteBook, now: datetime, fx_info,
                 reason: str = "ENTRY", is_entry: bool = True, max_age_ms: int = ENTRY_MAX_AGE_MS,
                 now_ms: int | None = None, note: str = "", lot_step: float = 0.0,
                 check_cash: bool = True, extra: dict | None = None) -> dict:
        """현물 매수. symbol 예: 'KRW-BTC' → 코인 BTC. 수량은 코인 수량(qty)."""
        now_ms = ts_ms(now) if now_ms is None else int(now_ms)
        validate_trade_fx(fx_info)
        fx = self._fx(fx_info)
        coin = symbol.split("-")[-1].upper()
        q = qty if not lot_step else floor_step(qty, lot_step)
        usage_before = self._snap_quote(qs, venue, symbol)
        res = qs.walk(venue, symbol, "buy", q, now_ms, is_entry=is_entry, max_age_ms=max_age_ms)
        if not res.get("ok"):
            self._restore_quote(qs, venue, symbol, usage_before)
            raise Reject(res.get("reject") or "NO_FILL",
                         _walk_reject_detail(res, venue=venue, symbol=symbol, qty=q))
        notional = res["notional"]
        fee_rate = self.fee_rates[venue]
        fee = notional * fee_rate
        extra_cost = notional * self.extra_rate
        total = notional + fee + extra_cost
        bal = float(self.state["venues"][venue]["KRW"])
        if bal + 1e-7 < total:
            self._restore_quote(qs, venue, symbol, usage_before)
            raise Reject("INSUFFICIENT_CASH", {"need": total, "have": bal})
        self._add_asset(venue, "KRW", -total)
        self._add_asset(venue, coin, res["filled"])
        self.state["totals"]["fees_krw"] += fee * 1.0
        self.state["totals"]["extra_krw"] += extra_cost
        self.state["counts"]["fills"] += 1
        row = self._row(
            "trade", now, trade_kind="spot_buy", venue=venue, symbol=symbol, coin=coin, side="buy",
            qty=res["filled"], requested=q, price=res["vwap"], notional=notional,
            fee=round(fee, 8), fee_rate=fee_rate, extra_cost=round(extra_cost, 8), extra_rate=self.extra_rate,
            total_cost=total, levels=res["levels"], partial=bool(res["partial"]),
            quote_id=res["quote_id"], quote_ts_ms=res["quote_ts_ms"], quote_recv_ms=res["quote_recv_ms"],
            order_ts_ms=res["order_ts_ms"], filled_at_ms=res["filled_at_ms"],
            age_ms=res["age_ms"], age_ts_ms=res["age_ts_ms"], age_recv_ms=res["age_recv_ms"],
            fx_krw=fx, reason=reason, note=note, **_trade_fx_fields(fx_info),
            balances_after=self.balances_view(), **(extra or {}))
        return row

    def spot_sell(self, venue: str, symbol: str, qty: float, qs: QuoteBook, now: datetime, fx_info,
                  reason: str = "EXIT", is_entry: bool = False, max_age_ms: int = ENTRY_MAX_AGE_MS,
                  now_ms: int | None = None, note: str = "", lot_step: float = 0.0,
                  extra: dict | None = None) -> dict:
        """현물 매도. 보유 코인이 모자라면 거절(1-4: 없는 코인을 팔 수 없음)."""
        now_ms = ts_ms(now) if now_ms is None else int(now_ms)
        validate_trade_fx(fx_info)
        fx = self._fx(fx_info)
        coin = symbol.split("-")[-1].upper()
        q = qty if not lot_step else floor_step(qty, lot_step)
        # v1.5: USDT 보유는 coins 사전이 아니라 거래소 USDT 현금 필드에 있다 — 코인원 KRW-USDT 매도(브릿지)를 위해
        # asset_balance 로 조회한다(일반 코인은 coins.get(coin) 과 동일, 기존 동작 불변).
        held = self.asset_balance(venue, coin)
        if q <= 0:
            raise Reject("ZERO_QTY")
        if held + 1e-9 < q:
            raise Reject("INSUFFICIENT_COIN", {"need": q, "have": held, "coin": coin})
        usage_before = self._snap_quote(qs, venue, symbol)
        res = qs.walk(venue, symbol, "sell", q, now_ms, is_entry=is_entry, max_age_ms=max_age_ms)
        if not res.get("ok"):
            self._restore_quote(qs, venue, symbol, usage_before)
            raise Reject(res.get("reject") or "NO_FILL",
                         _walk_reject_detail(res, venue=venue, symbol=symbol, qty=q))
        notional = res["notional"]
        fee_rate = self.fee_rates[venue]
        fee = notional * fee_rate
        extra_cost = notional * self.extra_rate
        proceeds = notional - fee - extra_cost
        self._add_asset(venue, coin, -res["filled"])
        self._add_asset(venue, "KRW", proceeds)
        self.state["totals"]["fees_krw"] += fee
        self.state["totals"]["extra_krw"] += extra_cost
        self.state["counts"]["fills"] += 1
        row = self._row(
            "trade", now, trade_kind="spot_sell", venue=venue, symbol=symbol, coin=coin, side="sell",
            qty=res["filled"], requested=q, price=res["vwap"], notional=notional,
            fee=round(fee, 8), fee_rate=fee_rate, extra_cost=round(extra_cost, 8), extra_rate=self.extra_rate,
            proceeds=proceeds, levels=res["levels"], partial=bool(res["partial"]),
            quote_id=res["quote_id"], quote_ts_ms=res["quote_ts_ms"], quote_recv_ms=res["quote_recv_ms"],
            order_ts_ms=res["order_ts_ms"], filled_at_ms=res["filled_at_ms"],
            age_ms=res["age_ms"], age_ts_ms=res["age_ts_ms"], age_recv_ms=res["age_recv_ms"],
            fx_krw=fx, reason=reason, note=note, **_trade_fx_fields(fx_info),
            balances_after=self.balances_view(), **(extra or {}))
        return row

    # ---------- 3. 선물 체결 (OKX USDT 무기한, linear) ----------
    def swap_open(self, venue: str, inst: str, side: str, contracts: float, leverage: float,
                  qs: QuoteBook, now: datetime, fx_info, spec: dict, reason: str = "ENTRY",
                  now_ms: int | None = None, note: str = "", max_age_ms: int = ENTRY_MAX_AGE_MS,
                  margin_mode: str | None = None, extra: dict | None = None) -> dict:
        """선물 진입. contracts 는 계약 수(주문 단위 lotSz 로 절사).

        spec 필수 키: ct_val, lot_sz, min_sz, mmr, max_lever, lever_checked_ms, tier(선택), margin_mode(선택)
        """
        now_ms = ts_ms(now) if now_ms is None else int(now_ms)
        validate_trade_fx(fx_info)
        fx = self._fx(fx_info)
        if side not in ("long", "short"):
            raise Reject("BAD_SIDE", side)
        ct_val = float(spec.get("ct_val") or 0.0)
        if ct_val <= 0:
            raise Reject("NO_CT_VAL")
        lot = float(spec.get("lot_sz") or 0.0)
        min_sz = float(spec.get("min_sz") or 0.0)
        c = floor_step(contracts, lot) if lot > 0 else float(contracts)
        if c <= 0 or c < min_sz - 1e-12:
            raise Reject("LOT_TOO_SMALL", {"contracts": c, "min_sz": min_sz, "lot_sz": lot})
        lev = float(leverage)
        max_lever = float(spec.get("max_lever") or 0.0)
        checked_ms = int(spec.get("lever_checked_ms") or 0)
        if max_lever <= 0 or checked_ms <= 0:
            raise Reject("LEVERAGE_NOT_CHECKED")
        if lev <= 0 or lev > max_lever + 1e-9:
            raise Reject("LEVERAGE_EXCEEDS_EXCHANGE_MAX", {"leverage": lev, "max_lever": max_lever})
        mmr = float(spec.get("mmr") or 0.0)
        if mmr <= 0:
            raise Reject("MMR_MISSING")
        mm = margin_mode or spec.get("margin_mode") or "isolated"
        if mm not in ("isolated", "cross"):
            raise Reject("BAD_MARGIN_MODE", mm)
        key = f"{venue}:{inst}"
        if key in self.state["positions"]:
            raise Reject("POSITION_EXISTS", key)
        size_coin = c * ct_val
        book_side = "buy" if side == "long" else "sell"
        usage_before = self._snap_quote(qs, venue, inst)
        res = qs.walk(venue, inst, book_side, size_coin, now_ms, is_entry=True, max_age_ms=max_age_ms)
        if not res.get("ok"):
            self._restore_quote(qs, venue, inst, usage_before)
            raise Reject(res.get("reject") or "NO_FILL",
                         _walk_reject_detail(res, inst=inst, contracts=c))
        # 부분 체결: 실제로 소화된 코인 수량만 포지션으로 잡는다 (10% 상한 때문에 모자랄 수 있음).
        filled_coin = float(res["filled"])
        c = round(filled_coin / ct_val, 12)
        if lot > 0:
            c = floor_step(c, lot)
            filled_coin = round(c * ct_val, 12)
        if c <= 0 or (min_sz > 0 and c < min_sz - 1e-12):
            self._restore_quote(qs, venue, inst, usage_before)
            raise Reject("FILLED_BELOW_MIN_SZ", {"contracts": c, "min_sz": min_sz})
        size_coin = filled_coin
        notional = res["notional"]
        vwap = res["vwap"]
        fee_rate = self.fee_rates[venue]
        fee = notional * fee_rate
        extra_cost = notional * self.extra_rate
        margin = notional / lev
        usdt = float(self.state["venues"][venue]["USDT"])
        wallet_for_liq = usdt - fee - extra_cost
        if mm == "isolated":
            need = margin + fee + extra_cost
            if usdt + 1e-7 < need:
                self._restore_quote(qs, venue, inst, usage_before)
                raise Reject("INSUFFICIENT_MARGIN", {"need": need, "have": usdt})
            self._add_asset(venue, "USDT", -need)
            liq_margin = margin
        else:  # cross: 수수료만 지갑에서 빼고 지갑 전체가 증거금
            need = fee + extra_cost
            if usdt + 1e-7 < need:
                self._restore_quote(qs, venue, inst, usage_before)
                raise Reject("INSUFFICIENT_CASH", {"need": need, "have": usdt})
            self._add_asset(venue, "USDT", -need)
            liq_margin = wallet_for_liq
        liq = perp_liquidation_price(side, vwap, size_coin, liq_margin, mmr, fee_rate)
        pos = {
            "venue": venue, "inst_id": inst, "coin": inst.split("-")[0].upper(), "side": side,
            "contracts": c, "ct_val": ct_val, "lot_sz": lot, "min_sz": min_sz, "size_coin": size_coin,
            "entry_px_usdt": vwap, "entry_px_eff_usdt": vwap,
            "leverage": lev, "mmr": mmr, "max_lever": max_lever, "lever_checked_ms": checked_ms,
            "tier": spec.get("tier"), "margin_mode": mm, "margin_usdt": margin if mm == "isolated" else 0.0,
            "funding_usdt": 0.0, "last_funding_ms": now_ms, "opened_ms": now_ms, "opened_at_kst": iso_kst(now),
            "liq_px_usdt": liq, "stop_px_usdt": None, "extreme_px_usdt": vwap, "mark_px_usdt": vwap,
            "tp1_done": False,
        }
        self.state["positions"][key] = pos
        self.state["totals"]["fees_usdt"] += fee
        self.state["totals"]["extra_usdt"] += extra_cost
        self.state["counts"]["fills"] += 1
        row = self._row(
            "trade", now, trade_kind="swap_open", venue=venue, symbol=inst, coin=pos["coin"], side=book_side,
            position_side=side, contracts=c, ct_val=ct_val, qty=size_coin, price=vwap, notional=notional,
            notional_usdt=notional, fee_usdt=round(fee, 8), fee_rate=fee_rate,
            extra_usdt=round(extra_cost, 8), extra_rate=self.extra_rate,
            margin_usdt=round(margin, 8) if mm == "isolated" else None, margin_mode=mm,
            leverage=lev, max_lever=max_lever, lever_checked_ms=checked_ms, mmr=mmr, tier=spec.get("tier"),
            liquidation_price=liq, levels=res["levels"], partial=bool(res["partial"]),
            quote_id=res["quote_id"], quote_ts_ms=res["quote_ts_ms"], quote_recv_ms=res["quote_recv_ms"],
            order_ts_ms=res["order_ts_ms"], filled_at_ms=res["filled_at_ms"],
            age_ms=res["age_ms"], age_ts_ms=res["age_ts_ms"], age_recv_ms=res["age_recv_ms"],
            fx_krw=fx, reason=reason, note=note, **_trade_fx_fields(fx_info),
            balances_after=self.balances_view(), **(extra or {}))
        return row

    def swap_close(self, venue: str, inst: str, contracts: float, qs: QuoteBook, now: datetime, fx_info,
                   reason: str = "EXIT", now_ms: int | None = None, note: str = "",
                   max_age_ms: int = 24 * 3600 * 1000, is_entry: bool = False,
                   extra: dict | None = None) -> dict:
        """선물 청산(부분 청산 가능). contracts 를 생략하거나 보유보다 크면 전량 청산."""
        now_ms = ts_ms(now) if now_ms is None else int(now_ms)
        validate_trade_fx(fx_info)
        fx = self._fx(fx_info)
        key = f"{venue}:{inst}"
        pos = self.state["positions"].get(key)
        if pos is None:
            raise Reject("NO_POSITION", key)
        lot = float(pos.get("lot_sz") or 0.0)
        c = floor_step(contracts, lot) if lot > 0 else float(contracts)
        held_c = float(pos["contracts"])
        if c <= 0:
            raise Reject("ZERO_QTY")
        closed = False
        if c >= held_c - 1e-9:
            c = held_c
            closed = True
        frac = c / held_c
        ct_val = float(pos["ct_val"])
        size = c * ct_val
        side = pos["side"]
        sign = -1.0 if side == "short" else 1.0
        book_side = "sell" if side == "long" else "buy"
        usage_before = self._snap_quote(qs, venue, inst)
        res = qs.walk(venue, inst, book_side, size, now_ms, is_entry=is_entry, max_age_ms=max_age_ms)
        if not res.get("ok"):
            self._restore_quote(qs, venue, inst, usage_before)
            raise Reject(res.get("reject") or "NO_FILL",
                         _walk_reject_detail(res, inst=inst, contracts=c))
        # 부분 체결: 실제 소화된 수량만큼만 청산한다.
        filled_coin = float(res["filled"])
        c = round(filled_coin / ct_val, 12)
        if lot > 0:
            c = floor_step(c, lot)
            filled_coin = round(c * ct_val, 12)
        if c <= 0:
            self._restore_quote(qs, venue, inst, usage_before)
            raise Reject("FILLED_BELOW_LOT", {"contracts": c})
        size = filled_coin
        closed = c >= held_c - 1e-9
        if closed:
            c = held_c
            size = round(held_c * ct_val, 12)
        frac = c / held_c
        notional = res["notional"]
        exit_vwap = res["vwap"]
        fee_rate = self.fee_rates[venue]
        fee = notional * fee_rate
        extra_cost = notional * self.extra_rate
        upnl = sign * (exit_vwap - float(pos["entry_px_usdt"])) * size
        funding_part = float(pos.get("funding_usdt", 0.0)) * frac
        realized = upnl + funding_part - fee - extra_cost
        mm = pos["margin_mode"]
        if mm == "isolated":
            margin_rel = float(pos["margin_usdt"]) * frac
            self._add_asset(venue, "USDT", margin_rel + realized)
        else:
            margin_rel = 0.0
            self._add_asset(venue, "USDT", realized)
        # 포지션 갱신
        if closed:
            self.state["positions"].pop(key, None)
        else:
            pos["contracts"] = round(held_c - c, 12)
            pos["size_coin"] = round(float(pos["size_coin"]) - size, 12)
            pos["margin_usdt"] = round(float(pos["margin_usdt"]) - margin_rel, 12)
            pos["funding_usdt"] = round(float(pos["funding_usdt"]) - funding_part, 12)
        self.state["totals"]["fees_usdt"] += fee
        self.state["totals"]["extra_usdt"] += extra_cost
        self.state["totals"]["realized_usdt"] += realized
        self.state["totals"]["realized_krw"] += realized * fx
        self.state["counts"]["fills"] += 1
        if closed:
            self.state["counts"]["closed"] += 1
            if realized > 0:
                self.state["counts"]["wins"] += 1
            else:
                self.state["counts"]["losses"] += 1
        row = self._row(
            "trade", now, trade_kind="swap_close", venue=venue, symbol=inst, coin=pos["coin"], side=book_side,
            position_side=side, contracts=c, ct_val=ct_val, qty=size, price=exit_vwap, notional=notional,
            fee_usdt=round(fee, 8), fee_rate=fee_rate, extra_usdt=round(extra_cost, 8), extra_rate=self.extra_rate,
            margin_release_usdt=round(margin_rel, 8), upnl_usdt=round(upnl, 8),
            funding_part_usdt=round(funding_part, 8), realized_usdt=round(realized, 8),
            realized_krw=round(realized * fx, 4), fraction=round(frac, 8), closed=closed,
            leverage=pos["leverage"], liquidation_price=pos["liq_px_usdt"], level_checked_ms=pos["lever_checked_ms"],
            levels=res["levels"], partial=bool(res["partial"]), quote_id=res["quote_id"],
            quote_ts_ms=res["quote_ts_ms"], quote_recv_ms=res["quote_recv_ms"],
            order_ts_ms=res["order_ts_ms"], filled_at_ms=res["filled_at_ms"], age_ms=res["age_ms"],
            age_ts_ms=res["age_ts_ms"], age_recv_ms=res["age_recv_ms"],
            fx_krw=fx, reason=reason, note=note, **_trade_fx_fields(fx_info),
            balances_after=self.balances_view(), **(extra or {}))
        return row

    # ---------- 4. 펀딩 정산 (실현 펀딩률 · 정산 시각) ----------
    def settle_funding(self, venue: str, inst: str, funding_time_ms: int, realized_rate: float,
                       mark_px: float, now: datetime, fx_info, note: str = "") -> dict:
        """OKX funding-rate-history 의 실현율(realizedRate)로 정산. 양수 요율이면 롱이 지급·숏이 수취."""
        validate_trade_fx(fx_info)
        fx = self._fx(fx_info)
        key = f"{venue}:{inst}"
        pos = self.state["positions"].get(key)
        if pos is None:
            raise Reject("NO_POSITION", key)
        sign = -1.0 if pos["side"] == "short" else 1.0
        notional_usd = float(pos["size_coin"]) * float(mark_px)
        amount = -sign * notional_usd * float(realized_rate)
        pos["funding_usdt"] = float(pos.get("funding_usdt", 0.0)) + amount
        pos["last_funding_ms"] = max(int(pos.get("last_funding_ms") or 0), int(funding_time_ms))
        self.state["totals"]["funding_usdt"] += amount
        self.state["totals"]["funding_krw"] += amount * fx
        ft_kst = datetime.fromtimestamp(int(funding_time_ms) / 1000.0, KST)
        return self._row(
            "funding", now, venue=venue, symbol=inst, coin=pos["coin"], position_side=pos["side"],
            funding_time_ms=int(funding_time_ms), funding_time_kst=iso_kst(ft_kst),
            realized_rate=float(realized_rate), mark_px=float(mark_px), notional_usd=notional_usd,
            amount_usdt=round(amount, 10), amount_krw=round(amount * fx, 6), fx_krw=fx, note=note,
            **_trade_fx_fields(fx_info), balances_after=self.balances_view())

    # ---------- 5. 강제청산 ----------
    def check_liquidation(self, marks: dict, now: datetime, fx_info) -> list[dict]:
        """보유 선물 포지션의 강제청산 판정. marks: 'okx:INST' 또는 INST 또는 inst_id → 표시가격(USDT)."""
        validate_trade_fx(fx_info)
        fx = self._fx(fx_info)
        out: list[dict] = []
        for key in list(self.state["positions"].keys()):
            pos = self.state["positions"][key]
            inst = pos["inst_id"]
            mk = marks.get(key) or marks.get(inst) or marks.get(f"okx:{inst}")
            if mk is None:
                continue
            mk = float(mk)
            pos["mark_px_usdt"] = mk
            side = pos["side"]
            sign = -1.0 if side == "short" else 1.0
            hit = False
            if pos["margin_mode"] == "isolated":
                liq = float(pos["liq_px_usdt"])
                if side == "long" and mk <= liq:
                    hit = True
                elif side == "short" and mk >= liq:
                    hit = True
            else:
                venue = pos["venue"]
                wallet = float(self.state["venues"][venue]["USDT"])
                upnl = sign * (mk - float(pos["entry_px_usdt"])) * float(pos["size_coin"])
                notional = float(pos["size_coin"]) * mk
                if wallet + upnl + float(pos["funding_usdt"]) <= notional * (float(pos["mmr"]) + self.fee_rates[venue]):
                    hit = True
            if not hit:
                continue
            row = self._liquidate(key, pos, mk, now, fx, fx_info)
            out.append(row)
        return out

    def _liquidate(self, key: str, pos: dict, mark_px: float, now: datetime, fx: float, fx_info) -> dict:
        inst = pos["inst_id"]
        venue = pos["venue"]
        sign = -1.0 if pos["side"] == "short" else 1.0
        if pos["margin_mode"] == "isolated":
            # 격리: 그 포지션의 증거금을 전액 잃는다 (강제청산 = 전액 손실, 부분 청산 없음 / 보수 처리).
            lost = float(pos["margin_usdt"])
            returned = 0.0
        else:
            wallet = float(self.state["venues"][venue]["USDT"])
            lost = max(wallet + float(pos.get("funding_usdt", 0.0)) + sign * (mark_px - float(pos["entry_px_usdt"])) * float(pos["size_coin"]), 0.0)
            self.state["venues"][venue]["USDT"] = 0.0
            returned = 0.0
        self.state["totals"]["realized_krw"] -= lost * fx
        self.state["totals"]["realized_usdt"] -= lost
        self.state["positions"].pop(key, None)
        self.state["counts"]["closed"] += 1
        self.state["counts"]["losses"] += 1
        row = self._row(
            "liquidation", now, venue=venue, symbol=inst, coin=pos["coin"], position_side=pos["side"],
            contracts=pos["contracts"], ct_val=pos["ct_val"], qty=pos["size_coin"],
            entry_px_usdt=pos["entry_px_usdt"], mark_px_usdt=mark_px, liquidation_price=pos["liq_px_usdt"],
            margin_mode=pos["margin_mode"], leverage=pos["leverage"], mmr=pos["mmr"],
            max_lever=pos["max_lever"], lever_checked_ms=pos["lever_checked_ms"],
            lost_usdt=round(lost, 8), lost_krw=round(lost * fx, 4), returned_usdt=returned, fx_krw=fx,
            reason="LIQUIDATION", **_trade_fx_fields(fx_info), balances_after=self.balances_view())
        return row

    # ---------- 6. 거래소 간 전송 (전송 중 잠금) ----------
    def transfer(self, from_venue: str, to_venue: str, asset: str, amount: float, fee: float,
                 minutes: float, now: datetime, note: str = "") -> dict:
        """출발 거래소에서 (amount + fee)를 즉시 빼고, amount 는 도착 시각(eta)까지 transit 에 잠근다."""
        now_ms = ts_ms(now)
        have = self.asset_balance(from_venue, asset)
        if amount <= 0 or have + 1e-9 < amount + fee:
            raise Reject("INSUFFICIENT_BALANCE", {"asset": asset, "need": amount + fee, "have": have})
        self._add_asset(from_venue, asset, -(amount + fee))
        eta_ms = now_ms + int(round(minutes * 60_000))
        entry = {"id": f"tx-{now_ms}-{len(self.state['transit']) + 1}", "asset": asset, "amount": float(amount),
                 "fee": float(fee), "from_venue": from_venue, "to_venue": to_venue,
                 "created_ms": now_ms, "eta_ms": eta_ms}
        self.state["transit"].append(entry)
        return self._row("transfer_out", now, **entry,
                         eta_kst=iso_kst(datetime.fromtimestamp(eta_ms / 1000.0, KST)),
                         note=note, balances_after=self.balances_view())

    def settle_transfers(self, now: datetime) -> list[dict]:
        """도착 시각이 지난 전송을 도착 거래소 잔고로 옮긴다."""
        now_ms = ts_ms(now)
        out: list[dict] = []
        arrived = [t for t in self.state["transit"] if int(t["eta_ms"]) <= now_ms]
        keep = [t for t in self.state["transit"] if int(t["eta_ms"]) > now_ms]
        self.state["transit"] = keep
        for t in arrived:
            self._add_asset(t["to_venue"], t["asset"], float(t["amount"]))
            out.append(self._row("transfer_in", now, **{k: t[k] for k in (
                "id", "asset", "amount", "fee", "from_venue", "to_venue", "created_ms", "eta_ms")},
                balances_after=self.balances_view()))
        return out

    # ---------- 7. 평가 ----------
    def valuation(self, marks: dict, fx_info, now=None, reference_marks: dict | None = None,
                  mark_failures: dict | None = None) -> dict:
        """평가금액 = Σ거래소 현금 + Σ현물 + Σ선물(증거금+미실현+펀딩누계)×환율 + 전송중(한 번만).

        net_liquidation=True(본선 엔진) 이면 원칙 6-2 의 **순청산 평가금액**을 equity_krw 로 돌려준다:
        현물 = 수량 × 매수호가(marks) × (1 − 거래소 수수료율 − 추가비용률),
        선물 = (증거금+미실현+펀딩) × 환율 − 코인수량 × 표시가격 × (OKX 수수료율 + 추가비용률) × 환율.
        금액이 바뀌지 않은 현금(KRW)·USDT·전송중은 그대로다. exit_cost_est_krw 는 두 모드 모두 원화로 계산한다.

        marks: {"upbit:BTC": KRW가격, "okx:BTC-USDT-SWAP": USDT 표시가격}
               또는 {"BTC": KRW가격, "BTC-USDT-SWAP": USDT가격}. 없으면 취득단가로 대체.

        2027-01-02 07:45 KST 주최자 확정 규칙 — 호가 누락 현물을 0원으로 평가하지 않는다:
        보유 현물의 mark 가 없으면 0.0 으로 폴백하지 않고, 직전에 확인한 호가(reference_marks·last_mark)를
        **참고값 전용**으로만 써서 잠정 평가하고, missing_marks 에 주최자 보고 6항목(거래소·코인·수량·시각·
        실패 이유·마지막으로 읽은 호가와 그 시각)을 남기며 valuation_provisional=True / valuation_official=False
        (valuation_status=PROVISIONAL_MARK_HOLD)로 확정 보류한다. 참고 호가조차 없으면 그 코인은 금액에 넣지 않고
        (0원 확정이 아니다) 잠정 보류로 표시한다. 정상 marks 만 있으면 기존 계산과 100% 동일하다.
        """
        ctx = getattr(self, "valuation_context", None) or {}
        if reference_marks is None:
            reference_marks = ctx.get("reference_marks") or {}
        if mark_failures is None:
            mark_failures = ctx.get("mark_failures") or {}
        if now is None:
            now = ctx.get("now")
        fx = self._fx(fx_info)
        net = self.net_liquidation
        venues_val: dict[str, float] = {}
        coin_detail: list[dict] = []
        missing_marks: list[dict] = []
        reference_used: dict[str, dict] = {}
        total = 0.0
        exit_cost = 0.0
        for v in VENUES:
            b = self.state["venues"][v]
            v_krw = float(b["KRW"]) + float(b["USDT"]) * fx
            rate_v = float(self.fee_rates.get(v, 0.0)) + self.extra_rate
            for coin, qty in (b.get("coins") or {}).items():
                if abs(qty) <= 0:
                    continue
                mk = marks.get(f"{v}:{coin}")
                if mk is None and v == "upbit":
                    mk = marks.get(coin)
                mark_source = "mark"
                if mk is None:
                    # 2027-01-02: 호가 누락을 0.0 으로 폴백하지 않는다 — 참고 호가만 잠정 표시 + 확정 보류.
                    ref = reference_marks.get(f"{v}:{coin}")
                    if ref is None and v == "upbit":
                        ref = reference_marks.get(coin)
                    fail = mark_failures.get(f"{v}:{coin}") or {}
                    missing_marks.append(missing_mark_alert(
                        v, coin, float(qty), now, fail.get("reason") or "MARK_NOT_AVAILABLE",
                        last_mark=ref, attempts=fail.get("attempts")))
                    ref_px = _ref_mark_price(ref)
                    if ref_px is not None:
                        mk = ref_px
                        mark_source = "reference_only"
                        meta = _ref_mark_meta(f"{v}:{coin}", ref)
                        if meta is not None:
                            reference_used[f"{v}:{coin}"] = meta
                    else:
                        mk = None
                        mark_source = "missing"
                gross = float(qty) * float(mk) if mk is not None else 0.0
                ex = gross * rate_v
                val = gross - ex if net else gross
                exit_cost += ex
                v_krw += val
                coin_detail.append({"venue": v, "coin": coin, "qty": float(qty),
                                    "mark": float(mk) if mk is not None else None,
                                    "mark_source": mark_source,
                                    "gross_value_krw": gross, "exit_cost_krw": ex, "value_krw": val})
            venues_val[v] = v_krw
            total += v_krw
        pos_val = 0.0
        pos_detail: list[dict] = []
        for key, p in self.state["positions"].items():
            inst = p["inst_id"]
            mk = marks.get(key) or marks.get(inst) or marks.get(f"okx:{inst}")
            if mk is None:
                mk = float(p.get("mark_px_usdt") or p["entry_px_usdt"])
            mk = float(mk)
            sign = -1.0 if p["side"] == "short" else 1.0
            upnl = sign * (mk - float(p["entry_px_usdt"])) * float(p["size_coin"])
            fund = float(p.get("funding_usdt", 0.0))
            if p["margin_mode"] == "isolated":
                gross_krw = (float(p["margin_usdt"]) + upnl + fund) * fx
            else:
                gross_krw = (upnl + fund) * fx
            rate_p = float(self.fee_rates.get(p["venue"], 0.0)) + self.extra_rate
            ex = float(p["size_coin"]) * mk * rate_p * fx       # 청산 비용 — USDT → 원화 환산(감사 4번 단위 버그)
            exit_cost += ex
            val_krw = gross_krw - ex if net else gross_krw
            pos_val += val_krw
            pos_detail.append({"key": key, "side": p["side"], "size_coin": float(p["size_coin"]), "mark": mk,
                               "upnl_usdt": upnl, "funding_usdt": fund, "margin_usdt": float(p.get("margin_usdt", 0.0)),
                               "margin_mode": p["margin_mode"], "gross_value_krw": gross_krw,
                               "exit_cost_krw": ex, "value_krw": val_krw})
        transit_val = 0.0
        for t in self.state["transit"]:
            if t["asset"] == "USDT":
                transit_val += float(t["amount"]) * fx
            elif t["asset"] == "KRW":
                transit_val += float(t["amount"])
            else:
                transit_val += float(t["amount"]) * float(marks.get(t["asset"], 0.0))
        total += pos_val + transit_val
        provisional = bool(missing_marks)
        return {"equity_krw": total, "gross_equity_krw": total + exit_cost if net else total,
                "exit_cost_est_krw": exit_cost,
                "valuation_basis": "net_liquidation" if net else "mark_to_market",
                "valuation_status": (VALUATION_STATUS_PROVISIONAL_MARK_HOLD if provisional
                                     else VALUATION_STATUS_OFFICIAL),
                "valuation_official": not provisional, "valuation_provisional": provisional,
                "missing_marks": missing_marks, "reference_marks": reference_used,
                "venues_krw": venues_val, "positions_krw": pos_val,
                "transit_krw": transit_val, "coins": coin_detail, "positions": pos_detail, "fx_krw": fx}

    # ---------- 8. MDD 스냅샷 ----------
    # 2026-12-30 00:16 KST 주최자 확정(매매원칙 6-5): 3-4에 따라 60초 유예를 넘겨 잠정 보류
    # (PENDING_HOLD)된 평가금액과 잠정(PROVISIONAL) 스냅샷의 평가금액도 순위용 MDD에 포함한다.
    # 원장에는 보류 표시(fx_status)를 그대로 남기고, PENDING_HOLD 확정 뒤의 늦은 분봉은 증빙으로만 쓴다.
    # 순위용 MDD 사슬은 모든 평가 포인트를 시점 순서대로 담은 state["book"]["mdd_chain"] 하나다.
    # PROVISIONAL 포인트가 원래 분봉(offset 0) 또는 평가 5분 예외 분봉(offset 1~5, 평가 5분 기한=기준 분 경계+360초 안)으로 FINAL 정산되면
    # 같은 포인트의 평가금액만 확정 환율로 바꿔 다시 계산한다.
    def _mdd_chain(self) -> list[dict]:
        chain = self.state.get("mdd_chain")
        if not isinstance(chain, list):
            chain = []
            self.state["mdd_chain"] = chain
        return chain

    @staticmethod
    def _mdd_walk(points: list[dict]) -> tuple[float, float, float]:
        """(마지막 포인트까지의 고점, 마지막 포인트의 현재 낙폭%, 그때까지의 MDD%) — 시점 순서대로."""
        peak = 0.0
        mdd = 0.0
        dd = 0.0
        for p in points:
            eq = float(p.get("eq") or 0.0)
            peak = max(peak, eq)
            dd = (eq / peak - 1.0) * 100.0 if peak > 0 else 0.0
            mdd = min(mdd, dd)
        return peak, dd, mdd

    def _mdd_point_index(self, seq) -> int | None:
        if seq is None:
            return None
        for i, p in enumerate(self._mdd_chain()):
            if p.get("seq") is not None and int(p["seq"]) == int(seq):
                return i
        return None

    def _mdd_apply(self) -> tuple[float, float, float]:
        peak, dd, mdd = self._mdd_walk(self._mdd_chain())
        self.state["peak_equity_krw"] = peak
        self.state["mdd_pct"] = mdd
        return peak, dd, mdd

    def snapshot(self, kind: str, now: datetime | str, marks: dict, fx_info,
                 scheduled_kst: str | None = None, note: str = "", extra: dict | None = None) -> dict:
        """평가 스냅샷 1줄을 append 하고 고점·낙폭·MDD를 갱신한다.

        kind: START / HOURLY / FILL / DAILY_0730 / END / MANUAL / PROVISIONAL
        모든 fx_status(FINAL·PROVISIONAL·PENDING_HOLD)의 평가금액이 순위용 MDD 사슬에 들어간다
        (official_mdd_included=True). 잠정 스냅샷의 환율 자리값은 직전 FINAL 환율(없으면 0)이다.
        """
        val = self.valuation(marks, fx_info, now=now)
        eq = float(val["equity_krw"])
        exit_cost = float(val.get("exit_cost_est_krw") or 0.0)
        gross_eq = float(val.get("gross_equity_krw", eq))
        meta = self._fx_meta(fx_info)
        fx_status = meta.get("fx_status") or FX_FINAL
        if self.ledger is not None:
            seq = (int(self.ledger.rows[-1]["seq"]) + 1) if self.ledger.rows else 1
        else:
            seq = None
        # 순위용 MDD 사슬에 이 평가 포인트를 시점 순서대로 넣는다(잠정·보류 포함).
        self._mdd_chain().append({"seq": seq, "kind": kind, "fx_status": fx_status, "eq": eq})
        peak, dd, mdd = self._mdd_apply()
        self.state["last_equity_krw"] = eq
        # '모두 팔았을 때' 비용(수수료+추가비용) 추정은 valuation 이 원화로 계산한다(현물 KRW · 선물 USDT×환율).
        net_kwargs: dict = {}
        if self.net_liquidation:
            net_kwargs = {"valuation_basis": "net_liquidation",
                          "valuation_fee_rates": {v: float(self.fee_rates.get(v, 0.0)) for v in VENUES},
                          "valuation_extra_rate": float(self.extra_rate),
                          "gross_equity_krw": round(gross_eq, 6)}
        liq_equity = eq if self.net_liquidation else (eq - exit_cost)
        # 2027-01-02: 호가 누락 현물은 참고 호가로만 잠정 평가하고 '확정'으로 기록하지 않는다.
        # 정상 스냅샷에는 이 필드를 붙이지 않는다(기존 원장 스키마·계산 100% 동일).
        mark_guard: dict = {}
        if val.get("missing_marks"):
            mark_guard = {"valuation_status": val.get("valuation_status"),
                          "valuation_official": False, "valuation_provisional": True,
                          "missing_marks": val.get("missing_marks") or [],
                          "reference_marks": val.get("reference_marks") or {}}
        row = self._row(
            "snapshot", now, snapshot_kind=kind, scheduled_kst=scheduled_kst,
            fx_krw=meta.get("fx_krw"), fx_source=meta.get("fx_source") or meta.get("source"),
            fx_candle_kst=meta.get("candle_kst"), fx_fallback=meta.get("fallback"),
            fx_ref_ms=meta.get("fx_ref_ms"), fx_recv_ms=meta.get("fx_recv_ms"),
            fx_candle_start_ms=meta.get("fx_candle_start_ms"), fx_candle_end_ms=meta.get("fx_candle_end_ms"),
            fx_primary_candle_start_ms=meta.get("fx_primary_candle_start_ms"),
            fx_primary_candle_end_ms=meta.get("fx_primary_candle_end_ms"),
            fx_candle_slot=meta.get("fx_candle_slot"), fx_candle_offset_min=meta.get("fx_candle_offset_min"),
            fx_eval_exception_used=bool(meta.get("fx_eval_exception_used") or False),
            fx_prior_fallback_used=bool(meta.get("fx_prior_fallback_used") or False),
            fx_hold_deadline_ms=meta.get("fx_hold_deadline_ms"),
            fx_grace_ok=meta.get("fx_grace_ok"), fx_status=fx_status, fx_evidence=meta.get("fx_evidence"),
            official_mdd_included=True,   # 잠정·보류 포함 순위용 MDD 편입(주최자 확정 2026-12-30 00:16 KST)
            equity_krw=round(eq, 6), equity_krw_rounded=int(round(eq)),
            exit_cost_est_krw=round(exit_cost, 6), liquidation_equity_krw=round(liq_equity, 6),
            peak_equity_krw=round(peak, 6), drawdown_pct=round(dd, 6), mdd_pct=round(mdd, 6),
            marks=copy.deepcopy(marks), balances=self.balances_view(), note=note,
            **net_kwargs, **mark_guard, **(extra or {}))
        return row

    def settle_fx_hold(self, target_seq: int, now: datetime | str, fx_info: dict, note: str = "") -> dict:
        """잠정(PROVISIONAL) 스냅샷의 환율 정산 완료 줄을 append-only 로 남긴다 (회람 ③).

        - fx_info["fx_status"] == FINAL: 확정 분봉(원래 분봉 offset 0 또는 평가 5분 예외 offset 1~5) 환율로
          같은 잔고·시세의 평가를 다시 계산해 잠정 포인트의 평가금액을 확정 값으로 바꾸고 사슬을 다시 계산한다.
          원래 스냅샷 줄은 고치지 않는다. 확정 뒤에는 바꾸지 않는다.
        - fx_info["fx_status"] == PENDING_HOLD: 유예 60초 안에 고정 분봉을 확보하지 못한 사실을 남긴다.
          평가금액은 잠정 스냅샷의 값(그 줄의 자리값 환율)을 그대로 순위용 MDD에 포함하고,
          늦게 받은 1분봉은 증빙으로만 남기며 평가에 소급 적용하지 않는다(임의·직전 환율로 확정하지 않는다).
        """
        target = None
        if self.ledger is not None:
            for r in self.ledger.rows:
                if int(r.get("seq", -1)) == int(target_seq):
                    target = r
                    break
        if target is None or target.get("type") != "snapshot":
            raise Reject("FX_HOLD_TARGET_NOT_FOUND", {"target_seq": target_seq})
        if target.get("fx_status") != FX_PROVISIONAL:
            raise Reject("FX_HOLD_TARGET_NOT_PROVISIONAL",
                         {"target_seq": target_seq, "fx_status": target.get("fx_status")})
        meta = self._fx_meta(fx_info)
        status = meta.get("fx_status") or FX_PENDING_HOLD
        vk = snap_valuation_kwargs(target)
        if status == FX_FINAL:
            fx = float(meta["fx_krw"])
            eq = snapshot_equity(target.get("balances") or {}, target.get("marks") or {}, fx, **vk)
            chain = self._mdd_chain()
            idx = self._mdd_point_index(target_seq)
            if idx is None:
                # 구버전 상태 호환: 사슬에 포인트가 없으면 확정 평가금액으로 새로 넣는다
                chain.append({"seq": int(target_seq), "kind": target.get("snapshot_kind"),
                              "fx_status": FX_FINAL, "eq": eq, "settled": True})
                idx = len(chain) - 1
            else:
                chain[idx]["eq"] = eq                 # 같은 평가 포인트를 확정 환율 값으로 바꾼다
                chain[idx]["fx_status"] = FX_FINAL
                chain[idx]["settled"] = True
            peak_all, _, mdd_all = self._mdd_walk(chain)
            peak, dd, mdd = self._mdd_walk(chain[:idx + 1])
            self.state["peak_equity_krw"] = peak_all
            self.state["mdd_pct"] = mdd_all
            self.state["last_equity_krw"] = eq
            off = meta.get("fx_candle_offset_min")
            slot = meta.get("fx_candle_slot") or (
                "eval_fallback" if (off is not None and int(off) > 0) else
                ("prior_upbit" if is_prior_fx(meta) else "primary"))
            if is_prior_fx(meta):
                def_note = "잠정 스냅샷 환율 정산 완료 (FINAL · 앞선 분봉 — 2026-12-30 12:51 KST)"
            elif off not in (None, 0):
                def_note = "잠정 스냅샷 환율 정산 완료 (FINAL · 평가 5분 예외)"
            else:
                def_note = "잠정 스냅샷 환율 정산 완료 (FINAL)"
            return self._row(
                "fx_settlement", now, target_seq=int(target_seq), fx_status=FX_FINAL,
                official_mdd_included=True, equity_krw=round(eq, 6), equity_krw_rounded=int(round(eq)),
                peak_equity_krw=round(peak, 6), drawdown_pct=round(dd, 6), mdd_pct=round(mdd, 6),
                fx_krw=meta.get("fx_krw"), fx_source=meta.get("fx_source") or meta.get("source"),
                fx_ref_ms=meta.get("fx_ref_ms"), fx_recv_ms=meta.get("fx_recv_ms"),
                fx_candle_start_ms=meta.get("fx_candle_start_ms"), fx_candle_end_ms=meta.get("fx_candle_end_ms"),
                fx_primary_candle_start_ms=meta.get("fx_primary_candle_start_ms"),
                fx_primary_candle_end_ms=meta.get("fx_primary_candle_end_ms"),
                fx_candle_slot=slot, fx_candle_offset_min=off,
                fx_eval_exception_used=bool(meta.get("fx_eval_exception_used") or False),
                fx_prior_fallback_used=bool(meta.get("fx_prior_fallback_used") or is_prior_fx(meta)),
                fx_hold_deadline_ms=meta.get("fx_hold_deadline_ms"),
                fx_grace_ok=meta.get("fx_grace_ok"), fx_evidence=meta.get("fx_evidence"),
                fx_eval_policy=FX_EVAL_POLICY,
                note=note or def_note)
        # PENDING_HOLD — 잠정 스냅샷의 평가금액(그 줄의 자리값 환율)을 그대로 순위용 MDD에 포함한다.
        # 늦게 받은 1분봉(meta)은 증빙으로만 남기고 평가에 소급 적용하지 않는다.
        eq = snapshot_equity(target.get("balances") or {}, target.get("marks") or {},
                             float(target.get("fx_krw") or 0.0), **vk)
        chain = self._mdd_chain()
        idx = self._mdd_point_index(target_seq)
        if idx is None:
            chain.append({"seq": int(target_seq), "kind": target.get("snapshot_kind"),
                          "fx_status": FX_PENDING_HOLD, "eq": eq, "settled": FX_PENDING_HOLD})
            idx = len(chain) - 1
        else:
            chain[idx]["fx_status"] = FX_PENDING_HOLD
            chain[idx]["settled"] = FX_PENDING_HOLD
        peak_all, _, mdd_all = self._mdd_walk(chain)
        peak, dd, mdd = self._mdd_walk(chain[:idx + 1])
        self.state["peak_equity_krw"] = peak_all
        self.state["mdd_pct"] = mdd_all
        extra_hold = {}
        hold_ref = meta.get("fx_ref_ms") if meta.get("fx_ref_ms") is not None else target.get("fx_ref_ms")
        if meta.get("fx_eval_policy") == FX_EVAL_POLICY or meta.get("fx_hold_deadline_ms") is not None:
            extra_hold = {"fx_eval_policy": FX_EVAL_POLICY,
                          "fx_hold_deadline_ms": meta.get("fx_hold_deadline_ms") or (
                              fx_eval_window_end_ms(hold_ref) if hold_ref is not None else None)}
        return self._row(
            "fx_settlement", now, target_seq=int(target_seq), fx_status=FX_PENDING_HOLD,
            official_mdd_included=True,
            equity_krw=round(eq, 6), equity_krw_rounded=int(round(eq)),
            peak_equity_krw=round(peak, 6), drawdown_pct=round(dd, 6), mdd_pct=round(mdd, 6),
            fx_krw=target.get("fx_krw"), fx_source=target.get("fx_source") or target.get("source"),
            fx_ref_ms=target.get("fx_ref_ms"), fx_recv_ms=target.get("fx_recv_ms"),
            fx_candle_start_ms=target.get("fx_candle_start_ms"), fx_candle_end_ms=target.get("fx_candle_end_ms"),
            fx_candle_slot=target.get("fx_candle_slot"), fx_candle_offset_min=target.get("fx_candle_offset_min"),
            fx_eval_exception_used=False, fx_grace_ok=False,
            fx_evidence={"held_equity_fx_source": target.get("fx_source"), "late_candle_applied": False,
                         "late_candle_evidence": meta.get("fx_evidence"),
                         "eval_evidence": meta.get("fx_evidence"),
                         "late_fx_krw": meta.get("fx_krw"), "late_fx_recv_ms": meta.get("fx_recv_ms"),
                         "late_fx_candle_start_ms": meta.get("fx_candle_start_ms"),
                         "late_fx_candle_end_ms": meta.get("fx_candle_end_ms"),
                         "late_fx_source": meta.get("fx_source") or meta.get("source")},
            note=note or f"유예 {FX_GRACE_MS // 1000}초 초과 — 고정 1분봉 미확보, 잠정 보류(PENDING_HOLD) — 잠정 평가금액은 순위용 MDD에 포함(늦은 분봉 소급 적용 안 함)",
            **extra_hold)

    def settle_fx_trade_hold(self, target_seq: int, now: datetime | str, fx_info: dict, note: str = "") -> dict:
        """잠정(PROVISIONAL) 매매 체결·펀딩·강제청산 줄의 환율을 append-only 정산 줄로 확정한다.

        2026-12-30 주최자 수정(매매 체결 60초 유예 잠정 처리):
        - 대상 줄(type trade/funding/liquidation · fx_status=PROVISIONAL)은 고치지 않는다.
        - 확정(FINAL) 분봉(원래 분봉 offset 0 · 60초 안 수신, 또는 60초 초과 뒤 업비트 기록의 앞선 분봉)으로
          환율만 확정하고, 환율에 따라 원화 환산액이 바뀌는 통계(realized_krw·funding_krw)만 차액을 더해 맞춘다.
          KRW/USDT/코인/증거금 잔고는 잠정 시점에 이미 정확히 반영되어 있어 바꾸지 않는다(현물 KRW 시장·선물 증거금은
          USDT 그대로 · 평가금액은 별도 스냅샷 정산 fx_settlement 가 담당한다).
        - 이미 fx_trade_settlement 가 있는 대상은 다시 정산하지 않는다(확정 후 불변 → Reject FX_TRADE_ALREADY_SETTLED).
        """
        target = None
        if self.ledger is not None:
            for r in self.ledger.rows:
                if int(r.get("seq", -1)) == int(target_seq):
                    target = r
                    break
        if target is None or target.get("type") not in ("trade", "funding", "liquidation"):
            raise Reject("FX_TRADE_HOLD_TARGET_NOT_FOUND", {"target_seq": int(target_seq)})
        if (target.get("fx_status") or FX_FINAL) != FX_PROVISIONAL:
            raise Reject("FX_TRADE_HOLD_TARGET_NOT_PROVISIONAL",
                         {"target_seq": int(target_seq), "fx_status": target.get("fx_status")})
        if self.ledger is not None and any(
                r.get("type") == FX_TRADE_SETTLEMENT and int(r.get("target_seq", -1)) == int(target_seq)
                for r in self.ledger.rows):
            raise Reject("FX_TRADE_ALREADY_SETTLED", {"target_seq": int(target_seq)})
        meta = self._fx_meta(fx_info)
        if (meta.get("fx_status") or "") != FX_FINAL:
            raise Reject("FX_TRADE_SETTLEMENT_NOT_FINAL",
                         {"target_seq": int(target_seq), "fx_status": meta.get("fx_status")})
        prov_fx = float(target.get("fx_krw") or 0.0)
        final_fx = float(meta.get("fx_krw") or 0.0)
        exposure_usdt, stat = trade_fx_krw_exposure(target)
        krw_before = exposure_usdt * prov_fx
        krw_after = exposure_usdt * final_fx
        adj = krw_after - krw_before
        if stat:
            self.state["totals"][stat] = float(self.state["totals"].get(stat, 0.0)) + adj
        self.state["totals"]["fx_trade_krw_adjustment"] = float(
            self.state["totals"].get("fx_trade_krw_adjustment", 0.0)) + adj
        ref_ms = meta.get("fx_ref_ms") if meta.get("fx_ref_ms") is not None else target.get("fx_ref_ms")
        deadline = target.get("fx_hold_deadline_ms") or (
            int(ref_ms) + FX_GRACE_MS if ref_ms is not None else None)
        off = meta.get("fx_candle_offset_min")
        slot = meta.get("fx_candle_slot") or (
            "prior_upbit" if is_prior_fx(meta) else "primary")
        prior = is_prior_fx(meta)
        if prior:
            def_note = (f"매매 체결 seq {target_seq} 환산 정산 완료 — 60초 유예 초과, 업비트 기록의 앞선 분봉 "
                        f"offset {off} ({slot}) 종가")
        else:
            def_note = f"매매 체결 seq {target_seq} 환산 정산 완료 — 60초 유예 안 원래 분봉 종가(offset 0)"
        return self._row(
            FX_TRADE_SETTLEMENT, now, target_seq=int(target_seq), target_type=target.get("type"),
            target_trade_kind=target.get("trade_kind"), target_ts_kst=target.get("ts_kst"),
            target_symbol=target.get("symbol"),
            fx_status=FX_FINAL, fx_krw=final_fx, fx_provisional_krw=prov_fx,
            fx_source=meta.get("fx_source") or meta.get("source"),
            fallback=bool(meta.get("fallback") or False),
            fx_ref_ms=ref_ms, fx_recv_ms=meta.get("fx_recv_ms"),
            fx_candle_start_ms=meta.get("fx_candle_start_ms"), fx_candle_end_ms=meta.get("fx_candle_end_ms"),
            fx_primary_candle_start_ms=meta.get("fx_primary_candle_start_ms"),
            fx_primary_candle_end_ms=meta.get("fx_primary_candle_end_ms"),
            fx_candle_slot=slot, fx_candle_offset_min=off,
            fx_eval_exception_used=False,
            fx_prior_fallback_used=bool(meta.get("fx_prior_fallback_used") or prior),
            fx_grace_ok=bool(meta.get("fx_grace_ok") or False),
            fx_hold_deadline_ms=deadline, fx_grace_deadline_ms=deadline, fx_settled_ms=ts_ms(now),
            fx_evidence=meta.get("fx_evidence"),
            krw_stat=stat, exposure_usdt=round(exposure_usdt, 10),
            krw_before=round(krw_before, 6), krw_after=round(krw_after, 6),
            krw_adjustment=round(adj, 6),
            balances_after=self.balances_view(), note=note or def_note)


# --------------------------------------------------------------------------
# v4 공통 계산기 함수 — 2026-12-30 16:40 최종 매매원칙(공식 간소화 공통시험 v4)
#   · 3-1 최종 수수료표(국내 할인 반영·해외 공식 할인 전 요율 우선) + 3-2 공통 추가 비용
#   · 1-5 출금 수수료: 공식값 우선, 확인 불가 시 건당 2 USDT 상당액 공통 대체값(원장 표기)
#   · 3-3 유지증거금률: 공식값 우선, 미확인 시 2.5% 공통 대체값, 새 공식값은 다음 날 09:00 KST부터(소급 없음)
# 순수 계산 함수만 둔다(네트워크·파일 접근 없음). 실거래 경로는 engine._ensure_okx_usdt 가
# resolve_withdrawal_fee 를 호출하고, 유지증거금은 engine._enter_perps 가 공식 OKX 구간표를 우선 쓴다.
# --------------------------------------------------------------------------
FEE_TABLE: dict[tuple[str, str, str], float] = {
    # 국내 KRW 현물 — 무료 신청 할인 요율까지 반영한 최종 요율(거래량 등급·코인 할인 제외)
    ("upbit", "spot", "KRW"): 0.0005,
    ("bithumb", "spot", "KRW"): 0.0004,
    ("coinone", "spot", "KRW"): 0.0,
    ("digitalx", "spot", "KRW"): 0.0,
    # 해외 — 표 요율(공식 할인 전 시장가 요율이 더 높으면 그 요율 적용)
    ("binance", "spot", "USDT"): 0.001,
    ("okx", "spot", "USDT"): 0.001,
    ("gate", "spot", "USDT"): 0.001,
    ("binance", "linear_perpetual", "USDT"): 0.0005,
    ("okx", "linear_perpetual", "USDT"): 0.0005,
    ("gate", "linear_perpetual", "USDT"): 0.0005,
}
WITHDRAWAL_FEE_FALLBACK_USDT = 2.0          # 1-5 공식 출금 수수료 확인 불가 시 건당 2 USDT 상당액
WITHDRAWAL_FEE_FALLBACK_MARKER = "공식 수치 확인 불가·공통값 적용"
MMR_FALLBACK_RATE = 0.025                   # 3-3 공식 유지증거금률 미확인 시 2.5%(× 0.025, 공제액 없음)
MMR_FALLBACK_MARKER = "공식 수치 확인 불가·공통값 적용"
MMR_NEXT_DAY_EFFECTIVE_HOUR_KST = 9         # 새 공식 수치 적용 시각: 확인 다음 날 09:00 KST(소급 없음)


def fee_rate_for(venue: str, kind: str = "spot", quote: str = "KRW",
                 official_rate: float | None = None) -> dict:
    """3-1 최종 수수료표에서 상품의 편도 매매수수료율을 고른다(추가 비용 0.05% 별도).

    - 국내 KRW 현물: 최종 표 요율(무료 신청 할인 반영). 공식 할인 전 요율이 더 높다는 규칙은 해외 표에만 적용한다.
    - 해외 상품: 표 요율과 official_rate(공식 할인 전 시장가 요율) 중 높은 쪽. official_rate 가 None 이면 표 요율.
    """
    key = (str(venue).lower(), str(kind), str(quote).upper())
    if key not in FEE_TABLE:
        raise KeyError(f"수수료표에 없는 거래소·상품: {key}")
    base = float(FEE_TABLE[key])
    off = None if official_rate is None else float(official_rate)
    if key[2] == "KRW":
        rate, source = base, "final_table_domestic_discount"
    elif off is not None and off > base + 1e-15:
        rate, source = off, "official_rate_higher_than_table"
    else:
        rate, source = base, "final_table_overseas"
    return {"venue": key[0], "kind": key[1], "quote": key[2], "rate": rate, "base_rate": base,
            "official_rate": off, "source": source}


def fee_amounts(venue: str, kind: str, quote: str, notional: float,
                official_rate: float | None = None, extra_rate: float | None = None) -> dict:
    """편도 수수료·공통 추가 비용·합계(중간 반올림 없음). extra_rate 기본 EXTRA_RATE(0.0005)."""
    r = fee_rate_for(venue, kind, quote, official_rate=official_rate)
    ex = EXTRA_RATE if extra_rate is None else float(extra_rate)
    n = float(notional)
    standard = n * r["rate"]
    extra = n * ex
    return {"venue": r["venue"], "kind": r["kind"], "quote": r["quote"], "notional": n,
            "rate": r["rate"], "rate_source": r["source"], "official_rate": r["official_rate"],
            "standard": standard, "extra_rate": ex, "extra": extra, "total": standard + extra}


def resolve_withdrawal_fee(venue: str, coin: str, network: str, official_fee: float | None = None,
                           asset_usdt_price: float | None = None, checked_kst: Any = None,
                           fallback_usdt: float = WITHDRAWAL_FEE_FALLBACK_USDT) -> dict:
    """1-5 출금 수수료 결정: 거래소 공식값 우선, 확인 불가(None) 시 건당 2 USDT 상당액 공통 모의값.

    - official_fee 가 주어지면 그 값(코인 단위 수량)을 그대로 쓴다(0 포함).
    - 확인 불가: USDT 는 2 USDT, 그 밖의 자산은 전송 시점의 증빙 가능한 자산 USDT 시세(asset_usdt_price)로
      환산한 수량(2 / asset_usdt_price). 대체값 사용 시 원장에 '공식 수치 확인 불가·공통값 적용'과
      확인 시각·출금 거래소·코인·네트워크를 남기도록 marker·필드를 함께 돌려준다.
    """
    coin_u = str(coin).upper()
    base = {"venue": str(venue).lower(), "coin": coin_u, "network": network,
            "checked_kst": (iso_kst(checked_kst) if checked_kst is not None else None)}
    if official_fee is not None:
        fee_coin = float(official_fee)
        return {**base, "fee_coin": fee_coin, "fee_unit": coin_u, "source": "official", "marker": None,
                "official_fee": fee_coin, "fee_usdt_equiv": (fee_coin if coin_u == "USDT" else None),
                "asset_usdt_price": None, "fallback_common_usdt": None}
    if coin_u == "USDT":
        fee_coin, px = float(fallback_usdt), None
    else:
        if asset_usdt_price is None or float(asset_usdt_price) <= 0:
            raise ValueError("USDT 이외 자산의 공통 출금 수수료 환산에는 asset_usdt_price(USDT)가 필요하다")
        px = float(asset_usdt_price)
        fee_coin = float(fallback_usdt) / px
    return {**base, "fee_coin": fee_coin, "fee_unit": coin_u, "source": "fallback_common",
            "marker": WITHDRAWAL_FEE_FALLBACK_MARKER, "official_fee": None,
            "fee_usdt_equiv": float(fallback_usdt), "asset_usdt_price": px,
            "fallback_common_usdt": float(fallback_usdt)}


def mmr_next_day_effective_kst(checked_at: Any) -> datetime:
    """라운드 중 새로 확인한 공식 유지증거금률의 적용 시각: 확인 시각(KST)의 다음 날 09:00 KST."""
    d = to_kst(checked_at).date() + timedelta(days=1)
    return datetime(d.year, d.month, d.day, MMR_NEXT_DAY_EFFECTIVE_HOUR_KST, 0, 0, tzinfo=KST)


def resolve_mmr(official_mmr: float | None = None, official_checked_at: Any = None, at: Any = None,
                fallback_rate: float = MMR_FALLBACK_RATE) -> dict:
    """3-3 유지증거금률 결정: 공식값 우선, 미확인 시 2.5% 공통 대체값, 새 공식값은 다음 날 09:00 KST부터.

    - official_mmr 이 None → 2.5% 공통 대체값(marker 포함).
    - official_mmr 이 있고 official_checked_at 이 없으면 → 즉시 공식값(라운드 시작 전부터 확인된 값).
    - official_checked_at 이 있으면 → 그 시각의 다음 날 09:00 KST 전까지는 대체값, 그 시각부터 공식값(소급 없음).
    """
    fb = float(fallback_rate)
    off = None if official_mmr is None else float(official_mmr)
    at_s = iso_kst(at) if at is not None else None
    if off is None:
        return {"rate": fb, "source": "fallback_common", "marker": MMR_FALLBACK_MARKER, "official_mmr": None,
                "fallback_rate": fb, "effective_kst": None, "at_kst": at_s}
    if official_checked_at is None:
        return {"rate": off, "source": "official", "marker": None, "official_mmr": off, "fallback_rate": fb,
                "effective_kst": None, "at_kst": at_s}
    eff = mmr_next_day_effective_kst(official_checked_at)
    t = to_kst(at) if at is not None else to_kst(official_checked_at)
    if t < eff:
        return {"rate": fb, "source": "fallback_common", "marker": MMR_FALLBACK_MARKER, "official_mmr": off,
                "fallback_rate": fb, "effective_kst": iso_kst(eff), "at_kst": iso_kst(t)}
    return {"rate": off, "source": "official", "marker": None, "official_mmr": off, "fallback_rate": fb,
            "effective_kst": iso_kst(eff), "at_kst": iso_kst(t)}


def maintenance_margin(notional: float, mmr: float, deduction: float = 0.0) -> float:
    """3-3 유지증거금 = 마크가격 기준 포지션 명목가치 × 유지증거금률 − 공식 공제액(공통 대체값은 공제 없음)."""
    return float(notional) * float(mmr) - float(deduction)


def liquidation_reserve(notional: float, liquidation_fee_rate: float) -> float:
    """강제청산 비용 준비금 = 명목가치 × 청산 수수료율(0.05% 등)."""
    return float(notional) * float(liquidation_fee_rate)


# --------------------------------------------------------------------------
# 예비 엔진과의 호환: 'isolated' 공식 강제청산가 함수 export
# --------------------------------------------------------------------------
__all__ = [
    "FEE_TABLE", "WITHDRAWAL_FEE_FALLBACK_USDT", "WITHDRAWAL_FEE_FALLBACK_MARKER",
    "MMR_FALLBACK_RATE", "MMR_FALLBACK_MARKER", "fee_rate_for", "fee_amounts",
    "resolve_withdrawal_fee", "mmr_next_day_effective_kst", "resolve_mmr",
    "maintenance_margin", "liquidation_reserve",
    "KST", "FEE_RATES", "EXTRA_RATE", "LEVEL_FRACTION", "ENTRY_MAX_AGE_MS", "ARB_SIMULTANEITY_MS",
    "FX_GRACE_MS", "FX_FINAL", "FX_PROVISIONAL", "FX_PENDING_HOLD", "FX_CARRY_LAST_FINAL",
    "FX_PLACEHOLDER_SLOT", "FX_TRADE_SETTLEMENT", "trade_fx_krw_exposure",
    "FX_EVAL_FALLBACK_CANDLES", "FX_EVAL_WINDOW_MS", "FX_EVAL_POLICY", "FX_META_KEYS",
    "FX_PRIOR_SLOTS", "FX_PRIOR_POLICY", "is_prior_fx",
    "fx_eval_window_end_ms", "validate_trade_fx", "snapshot_equity", "snapshot_exit_cost",
    "valuation_fee_map", "snap_valuation_kwargs", "arb_pair_check",
    "VALUATION_STATUS_OFFICIAL", "VALUATION_STATUS_PROVISIONAL_MARK_HOLD", "missing_mark_alert",
    "Reject", "to_kst", "iso_kst", "ts_ms", "floor_step", "fmt_px", "atomic_write_text",
    "set_clock", "get_clock", "clock_ms", "clock_injected", "ENTRY_MAX_AGE_MS",
    "atomic_write_json", "make_quote", "QuoteBook", "Ledger", "canonical", "row_hash",
    "Book", "new_book_state", "perp_liquidation_price",
]
