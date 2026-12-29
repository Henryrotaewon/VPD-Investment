#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jene 본선 공통 시험 하네스 — common_test/cases.json 을 core.Book 에 그대로 넣어 기대값과
1원(또는 0.0001%p) 안에서 비교한다.

실행:  python3 jene/finals/common_test/run.py            (통과 실패 출력, 실패 시 exit 1)
       python3 jene/finals/common_test/run.py --json     (요약 JSON)
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from core import Book, QuoteBook, Ledger, Reject, make_quote  # noqa: E402
import audit as finals_audit  # noqa: E402

KST = timezone(timedelta(hours=9))
T0 = datetime(2027, 1, 3, 9, 0, 0, tzinfo=KST)


def exact(text) -> Fraction:
    """숫자·사칙연산·괄호만 허용하는 정확 분수 계산 (“(5050000/5100000 - 1)*100” 등)."""
    if isinstance(text, (int, float)):
        return Fraction(str(text))
    s = str(text).strip()
    if not re.fullmatch(r"[\d.+\-*/() eE]+", s):
        raise ValueError(f"허용되지 않은 식: {text!r}")
    return eval(re.sub(r"\d+(\.\d+)?", lambda m: f"Fraction('{m[0]}')", s),
                {"Fraction": Fraction, "__builtins__": {}})


def _num(v) -> float:
    return float(exact(v))


def _step_time(step: dict) -> datetime:
    ms = int(round((float(step.get("분", 0)) * 60.0 + float(step.get("초", 0.0))) * 1000.0))
    return T0 + timedelta(milliseconds=ms)


def run_case(case: dict) -> dict:
    fx = float(case.get("환율", 1350))
    fx_info = lambda: {"fx_krw": fx, "source": "common_test", "candle_kst": None, "fallback": False}
    b = Book(ledger=Ledger(None))
    qs = QuoteBook()
    for venue, assets in case.get("시작", {}).items():
        for asset, n in assets.items():
            b.deposit(venue, asset, float(n), T0, reason="공통 시험 시작")
    checks: list[str] = []
    fails: list[str] = []
    last_marks: dict = {}

    def check_close(label: str, got: float, want_expr, tol: float, unit: str = "원"):
        want = float(exact(want_expr))
        checks.append(label)
        if abs(got - want) > tol:
            fails.append(f"{label}: {got:.6f}{unit} ≠ 기대 {want:.6f}{unit}")

    for i, step in enumerate(case["순서"], 1):
        now = _step_time(step)
        now_ms = int(now.timestamp() * 1000)
        b.settle_transfers(now)   # 도착 시각이 된 전송금은 그 시각부터 쓸 수 있다
        kind = step["일"]
        got = None
        row = None
        try:
            if kind == "호가":
                venue, sym = step["거래소"], step["종목"]
                qq = make_quote(venue, sym, "spot" if sym.startswith("KRW-") else "swap",
                                step.get("매도호가", []), step.get("매수호가", []), now_ms, now_ms, seq=i)
                qs.put(qq)
                last_marks.update(_marks_from_quote(qq))
                continue
            if kind == "환율":
                fx = float(step["환율"])
                continue
            if kind == "대기":
                continue
            if kind == "현물":
                venue = step.get("거래소", "upbit")
                sym = step.get("종목") or f"KRW-{step['코인']}"
                if "매도호가" in step or "매수호가" in step:
                    qq = make_quote(venue, sym, "spot", step.get("매도호가", []), step.get("매수호가", []),
                                    now_ms, now_ms, seq=i)
                    qs.put(qq)
                    last_marks.update(_marks_from_quote(qq))
                if step["방향"] == "매수":
                    row = b.spot_buy(venue, sym, float(step["수량"]), qs, now, fx_info(), now_ms=now_ms, reason="공통시험")
                else:
                    row = b.spot_sell(venue, sym, float(step["수량"]), qs, now, fx_info(), now_ms=now_ms, reason="공통시험")
                got = "체결"
            elif kind == "선물":
                venue = step.get("거래소", "okx")
                inst = step["종목"]
                if "매도호가" in step or "매수호가" in step:
                    qq = make_quote(venue, inst, "swap", step.get("매도호가", []), step.get("매수호가", []),
                                    now_ms, now_ms, seq=i)
                    qs.put(qq)
                    last_marks.update(_marks_from_quote(qq))
                if step.get("닫기"):
                    row = b.swap_close(venue, inst, float(step["수량"]), qs, now, fx_info(), now_ms=now_ms, reason="공통시험")
                else:
                    side = "long" if step["방향"] == "매수" else "short"
                    spec = {"ct_val": float(step.get("ctVal", 1.0)), "lot_sz": float(step.get("주문 단위", 0.0)),
                            "min_sz": float(step.get("최소수량", 0.0)), "mmr": float(step.get("유지증거금률", 0.0125)),
                            "max_lever": float(step.get("최대배율", 50.0)), "lever_checked_ms": now_ms,
                            "tier": "1", "margin_mode": "cross" if step.get("교차") else "isolated"}
                    row = b.swap_open(venue, inst, side, float(step["수량"]), float(step.get("배율", 2)),
                                      qs, now, fx_info(), spec=spec, now_ms=now_ms, reason="공통시험")
                got = "체결"
                if row is not None:
                    if "기대 수량" in step:
                        check_close(f"{i}번째 계약수", float(row["contracts"]), step["기대 수량"], 1e-9, "계약")
                    if "기대 청산가" in step:
                        check_close(f"{i}번째 청산가", float(row["liquidation_price"]), step["기대 청산가"], 1e-5, " USDT")
            elif kind == "전송":
                b.transfer(step["보냄"], step["받음"], step.get("자산", "USDT"), float(step["수량"]),
                           float(step["수수료"]), float(step["걸리는 분"]), now)
                got = "체결"
            elif kind == "펀딩":
                b.settle_funding(step.get("거래소", "okx"), step["종목"], now_ms, float(step["요율"]),
                                 float(step["표시가격"]), now, fx_info())
                got = "체결"
            elif kind == "표시가격":
                venue, inst = step.get("거래소", "okx"), step["종목"]
                rows = b.check_liquidation({f"{venue}:{inst}": float(step["값"])}, now, fx_info())
                last_marks[f"{venue}:{inst}"] = float(step["값"])
                got = "청산" if rows else "유지"
            elif kind == "평가":
                marks = dict(last_marks)
                marks.update(step.get("시세", {}))
                val = b.valuation(marks, fx_info())["equity_krw"]
                check_close(f"{i}번째 평가", val, step["기대 원화"], 1.0)
                got = "체결"
            elif kind == "스냅샷":
                marks = dict(last_marks)
                marks.update(step.get("시세", {}))
                srow = b.snapshot(step.get("종류", "HOURLY"), now, marks, fx_info())
                if "기대 평가" in step:
                    check_close(f"{i}번째 스냅샷 평가", float(srow["equity_krw"]), step["기대 평가"], 1.0)
                if "기대 낙폭%" in step:
                    check_close(f"{i}번째 낙폭%", float(srow["drawdown_pct"]), step["기대 낙폭%"], 1e-4, "%p")
                if "기대 MDD%" in step:
                    check_close(f"{i}번째 MDD%", float(srow["mdd_pct"]), step["기대 MDD%"], 1e-4, "%p")
                got = "체결"
            else:
                raise ValueError(f"알 수 없는 단계: {kind}")
        except Reject:
            got = "거절"
        if "기대" in step and got is not None and got != step["기대"]:
            fails.append(f"{i}번째: {got}, 기대는 {step['기대']} ({step.get('까닭', '')})")
        if row is not None and kind == "선물" and "기대 수량" in step and not step.get("닫기"):
            pass
        if row is not None and "기대 체결가" in step:
            check_close(f"{i}번째 체결가", float(row["price"]), step["기대 체결가"], 1e-6, " 가격")
        if row is not None and "기대 수량" in step and kind == "현물":
            check_close(f"{i}번째 수량", float(row["qty"]), step["기대 수량"], 1e-9, "개")
        if row is not None and "기대 수량" in step and kind == "선물" and step.get("닫기"):
            check_close(f"{i}번째 청산 계약수", float(row["contracts"]), step["기대 수량"], 1e-9, "계약")

    for venue, assets in case.get("기대 잔고", {}).items():
        for asset, text in assets.items():
            got = b.asset_balance(venue, asset)
            tol = 1.0 / (fx if asset == "USDT" else 1.0) if False else (1.0 if asset in ("KRW",) else 1.0 / fx)
            want = float(exact(text))
            checks.append(f"잔고 {venue} {asset}")
            if abs(got - want) > tol:
                fails.append(f"잔고 {venue} {asset}: {got:.8f} ≠ 기대 {want:.8f}")
    if "기대 원화" in case:
        marks = dict(last_marks)
        eq = b.valuation(marks, fx_info())["equity_krw"]
        check_close("최종 평가", eq, case["기대 원화"], 1.0)

    # 원장 해시 체인 + 재계산 감사 (모든 시험에 포함)
    ver = b.ledger.verify()
    if not ver["ok"]:
        fails.append("원장 해시 체인 오류: " + "; ".join(ver["errors"][:3]))
    aud = finals_audit.audit_rows(b.ledger.rows)
    if not aud["ok"]:
        fails.append("원장 감사 오류: " + "; ".join(aud["errors"][:3]))
    checks.append("원장 해시체인+재계산 감사")
    return {"name": case["이름"], "ok": not fails, "fails": fails, "checks": len(checks),
            "equity": round(b.valuation(dict(last_marks), fx_info())["equity_krw"], 4)}


def _marks_from_quote(qq: dict) -> dict:
    """평가용 시세: 현물 코인은 최우선 매수호가(팔 때 받는 가격), 선물은 호가 중간값."""
    if qq["kind"] == "spot":
        px = qq["bids"][0][0] if qq["bids"] else (qq["asks"][0][0] if qq["asks"] else 0.0)
        coin = qq["symbol"].split("-")[-1]
        return {f"{qq['venue']}:{coin}": px, qq["symbol"]: px, coin: px}
    mid = ((qq["asks"][0][0] + qq["bids"][0][0]) / 2.0) if (qq["asks"] and qq["bids"]) else (
        qq["asks"][0][0] if qq["asks"] else (qq["bids"][0][0] if qq["bids"] else 0.0))
    return {f"{qq['venue']}:{qq['symbol']}": mid, qq["symbol"]: mid}


def run_all(path: str | Path | None = None) -> list[dict]:
    p = Path(path) if path else (HERE / "cases.json")
    data = json.loads(p.read_text(encoding="utf-8"))
    return [run_case(c) for c in data["시험"]]


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    out = run_all()
    for r in out:
        print(("통과 " if r["ok"] else "실패 ") + r["name"], f"(검증 {r['checks']}건, 평가 {r['equity']:,.2f}원)")
        for f in r["fails"]:
            print("   -", f)
    if "--json" in argv:
        print(json.dumps(out, ensure_ascii=False))
    return 1 if any(not r["ok"] for r in out) else 0


if __name__ == "__main__":
    sys.exit(main())
