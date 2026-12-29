#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
상대(Claude)가 공개한 '본선 1라운드 공통 시험 초안'(claude_round2/common_test/cases.json)을
Jene 본선 계산 커널(core.Book)에 그대로 넣어 보는 호환 검증 어댑터.

- Claude 초안은 아직 전원 합의된 공식 묶음이 아니다(초안). 그래도 같은 사양(수수료 0.05%+추가
  0.05%, 10% 잔량 상한, 계약수 절사, 환율 1450, 1원 오차)을 우리 커널이 똑같이 재현하는지
  교차 확인하는 용도다.
- 초안의 'binance' 거래소 이름은 우리 원장의 OKX USDT 무기한(수수료 0.05%)으로 매핑한다.
- 초안 5번(강제청산)은 '교차 증거금' 시나리오라 margin_mode='cross' 로 실행한다.
  우리 실전 기본은 OKX 격리(isolated)이며, 격리 강제청산은 우리 common_test/cases.json 에서 따로 시험한다.
"""
from __future__ import annotations

import json
import re
import sys
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from core import Book, QuoteBook, Reject, make_quote  # noqa: E402

T0_MS = 1_800_000_000_000  # 고정 시각(시험 재현용)
FX = 1450.0
VENUE_MAP = {"binance": "okx", "okx": "okx", "upbit": "upbit", "bithumb": "bithumb"}


def exact(text: str) -> Fraction:
    """'5*(101-100)' 같은 식을 분수로 정확히 계산한다."""
    if not re.fullmatch(r"[\d.+\-*/() ]+", str(text)):
        raise ValueError(text)
    return eval(re.sub(r"\d+(\.\d+)?", lambda m: f"Fraction('{m[0]}')", str(text)),
                {"Fraction": Fraction, "__builtins__": {}})


def _quote(venue: str, symbol: str, kind: str, step: dict, i: int, now_ms: int) -> dict:
    asks = [[float(p), float(s)] for p, s in step.get("매도호가", [])]
    bids = [[float(p), float(s)] for p, s in step.get("매수호가", [])]
    # 초안 사양: 각 단계의 호가는 그 단계 시각에 받은 것(recv = 단계 시각)으로 본다.
    return make_quote(venue, symbol, kind, asks, bids, now_ms, now_ms, seq=i)


def run_case(case: dict) -> tuple[list[str], float]:
    """반환: (어긋난 것 목록, 최종 평가금액 KRW)."""
    bad: list[str] = []
    cross = "교차" in str(case.get("메모", ""))
    b = Book(fee_rates={"upbit": 0.0005, "okx": 0.0005}, extra_rate=0.0005)
    fx_info = {"fx_krw": FX, "source": "common_test", "candle_kst": None}
    for venue, assets in case["시작"].items():
        v = VENUE_MAP.get(venue, venue)
        for asset, n in assets.items():
            b.deposit(v, asset, float(n), "2027-01-03T09:00:00+09:00", reason="공통 시험")
    for i, step in enumerate(case["순서"], 1):
        now = T0_MS / 1000.0 + step["분"] * 60
        from datetime import datetime, timezone, timedelta
        kst = timezone(timedelta(hours=9))
        now_dt = datetime.fromtimestamp(now, kst)
        now_ms = int(now * 1000)
        b.settle_transfers(now_dt)  # 도착 시각이 된 전송금은 그 시각부터 쓸 수 있다
        got = None
        try:
            kind = step["일"]
            if kind == "현물":
                venue = VENUE_MAP.get(step["거래소"], step["거래소"])
                coin = step["코인"]
                symbol = f"KRW-{coin}"
                qs = QuoteBook()
                qs.put(_quote(venue, symbol, "spot", step, i, now_ms))
                if step["방향"] == "매수":
                    row = b.spot_buy(venue, symbol, float(step["수량"]), qs, now_dt, fx_info,
                                     now_ms=now_ms, reason="공통시험")
                else:
                    row = b.spot_sell(venue, symbol, float(step["수량"]), qs, now_dt, fx_info,
                                      now_ms=now_ms, reason="공통시험")
                got = "체결"
            elif kind == "선물":
                venue = VENUE_MAP.get(step["거래소"], step["거래소"])
                inst = step["종목"]
                qs = QuoteBook()
                qs.put(_quote(venue, inst, "swap", step, i, now_ms))
                spec = {"ct_val": 1.0, "lot_sz": float(step.get("주문 단위", 0.0)), "min_sz": 0.0,
                        "mmr": 0.01, "max_lever": 50.0, "lever_checked_ms": now_ms, "tier": "1",
                        "margin_mode": "cross" if cross else "isolated"}
                if step.get("닫기"):
                    row = b.swap_close(venue, inst, float(step["수량"]), qs, now_dt, fx_info,
                                       now_ms=now_ms, reason="공통시험")
                    got = "체결"
                else:
                    side = "long" if step["방향"] == "매수" else "short"
                    row = b.swap_open(venue, inst, side, float(step["수량"]), float(step.get("배율", 2)),
                                      qs, now_dt, fx_info, spec=spec, now_ms=now_ms, reason="공통시험")
                    got = "체결"
                    if "기대 청산가" in step:
                        want = float(exact(step["기대 청산가"]))
                        if abs(row["liquidation_price"] - want) > 1e-4:
                            bad.append(f"{i}번째: 청산가 {row['liquidation_price']} ≠ {want}")
                    if "기대 수량" in step and abs(row["contracts"] - float(step["기대 수량"])) > 1e-9:
                        bad.append(f"{i}번째: 수량 {row['contracts']} ≠ {step['기대 수량']}")
            elif kind == "전송":
                b.transfer(VENUE_MAP.get(step["보냄"], step["보냄"]), VENUE_MAP.get(step["받음"], step["받음"]),
                           "USDT", float(step["수량"]), float(step["수수료"]), float(step["걸리는 분"]), now_dt)
                got = "체결"
            elif kind == "펀딩":
                venue = VENUE_MAP.get(step["거래소"], step["거래소"])
                inst = step["종목"]
                b.settle_funding(venue, inst, now_ms, float(step["요율"]), float(step["표시가격"]), now_dt, fx_info)
                got = "체결"
            elif kind == "표시가격":
                venue = VENUE_MAP.get(step["거래소"], step["거래소"])
                inst = step["종목"]
                liq_rows = b.check_liquidation({f"{venue}:{inst}": float(step["값"])}, now_dt, fx_info)
                got = "청산" if liq_rows else "유지"
            elif kind == "평가":
                val = b.valuation({}, fx_info)["equity_krw"]
                want = float(exact(step["기대 원화"]))
                if abs(val - want) > 1.0:
                    bad.append(f"{i}번째: 평가 {val:.4f} ≠ {want:.4f}")
                got = "체결"
            else:
                raise ValueError(kind)
        except Reject:
            got = "거절"
        if "기대" in step and got != step["기대"]:
            bad.append(f"{i}번째: {got}, 기대는 {step['기대']} ({step.get('까닭', '')})")
        # 전송 도착 처리: 같은 분·그 이후 액션 전에 settle
        b.settle_transfers(now_dt)
    for venue, assets in case.get("기대 잔고", {}).items():
        v = VENUE_MAP.get(venue, venue)
        for asset, text in assets.items():
            want = float(exact(text))
            got = b.asset_balance(v, asset)
            scale = 1.0 if asset == "KRW" else FX
            if abs(got - want) * scale > 1.0:
                bad.append(f"{venue} {asset} {got:.6f} ≠ {want:.6f}")
    equity = b.valuation({}, fx_info)["equity_krw"]
    want_eq = float(exact(case["기대 원화"]))
    if abs(equity - want_eq) > 1.0:
        bad.append(f"최종 평가 {equity:.4f} ≠ {want_eq:.4f}")
    return bad, equity


def main() -> int:
    src = HERE.parents[2] / "claude_round2" / "common_test" / "cases.json"
    if len(sys.argv) > 1:
        src = Path(sys.argv[1])
    data = json.loads(src.read_text(encoding="utf-8"))
    fail = 0
    for c in data["시험"]:
        bad, eq = run_case(c)
        fail += bool(bad)
        print(("통과 " if not bad else "실패 ") + c["이름"], f"{eq:,.2f}원", *bad)
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
