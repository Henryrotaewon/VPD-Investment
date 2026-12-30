#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jene 본선 공식 공통시험 v3(간소화 13사례) 독립 실행 어댑터.

- 입력: `common_test/v3_lean_fixture.json` (고정 커밋 d4795f7… 의 common_fixture_v3_lean_draft.json
  원본 바이트 그대로. SHA256 40b4bf284f9ccf9c48bac33d5aed4c4ed9c323478c5dfa24d64ca744efd5fc33).
- 주최자 확정(2026-12-29 23:01 KST): 5인 전원 동의로 이 간소화 시험안 v3가 본선 1라운드의
  공식 공통 시험이 되었다(고정 커밋·SHA256의 파일만 사용). 원본 파일 안의 PROPOSAL_NOT_OFFICIAL
  표시는 확정 전에 적힌 것이라 그대로 둔다.
- 시험안 확정이 각 참가자의 합격을 뜻하지는 않는다 — 이 결과는 Jene 독립 실행이며
  교차 확인·합격 판정은 1/1~1/2 절차에 따른다.
- 계산은 Jene 본선 계산 커널(core.Book / QuoteBook / Ledger, market.select_fx_candle·build_upbit_fx,
  FinalsMarket.fx_previous_close, audit.audit_rows, core.arb_pair_check)만 사용한다. 오로라 코드 복제 없음.

실행:  python3 jene/finals/common_test/run_v3_lean.py            (결과 요약 + v3_lean_result.json 저장)
       python3 jene/finals/common_test/run_v3_lean.py --no-write (저장 없이 요약만)
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
FINALS = HERE.parent
for p in (str(FINALS), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

from core import (Book, QuoteBook, Ledger, Reject, make_quote, EXTRA_RATE,  # noqa: E402
                  ENTRY_MAX_AGE_MS, ARB_SIMULTANEITY_MS, LEVEL_FRACTION, FX_GRACE_MS,
                  arb_pair_check, floor_step, iso_kst, ts_ms, to_kst)
import audit as finals_audit  # noqa: E402
import market as finals_market  # noqa: E402

KST = timezone(timedelta(hours=9))

FIXTURE_COMMIT = "d4795f72ea5e7c5bc95c3db208cf7b09bfc90aa8"
FIXTURE_URL = ("https://raw.githubusercontent.com/Henryrotaewon/MAGI-Microstructure/"
               f"{FIXTURE_COMMIT}/chatgpt_aurora/main_round/common_fixture_v3_lean_draft.json")
DOC_URL = ("https://raw.githubusercontent.com/Henryrotaewon/MAGI-Microstructure/"
           f"{FIXTURE_COMMIT}/chatgpt_aurora/main_round/COMMON_TEST_LEAN_DRAFT.md")
EXPECTED_SHA256 = "40b4bf284f9ccf9c48bac33d5aed4c4ed9c323478c5dfa24d64ca744efd5fc33"
DEFAULT_FIXTURE = HERE / "v3_lean_fixture.json"
DEFAULT_OUT = HERE / "v3_lean_result.json"

# 공식 v3 고정 시험(2026-12-29 23:01 확정, 커밋 d4795f72)의 기대값은 빗썸 KRW 0.25% 기준으로 계산됐다.
# 주최자 확정 2026-12-30 15:48 KST: "이미 제출한 v3 공통 시험은 빗썸 0.25%로 계산한 결과를 그대로 인정하고,
# 본선 계산기에만 새 요율을 넣습니다." → 본선 계산기(core.FEE_RATES·config.fees)는 빗썸 0.04%이고,
# 이 고정 v3 어댑터는 제출·인정된 v3 결과(common_test/v3_lean_result.json)를 재현하도록 당시 요율표를 고정한다.
V3_FEE_RATES = {"upbit": 0.0005, "bithumb": 0.0025, "okx": 0.0005}

TOL_KRW = 1.0          # 최종 원화 금액 허용 오차 1원
COIN = "BTC"           # 현물 시험 공통 코인 이름(기대 잔고에 BTC 표기)
INST = "X-USDT-SWAP"   # 선물 시험 공통 종목 이름


def frac(x) -> Fraction:
    return Fraction(str(x))


def fnum(x) -> float:
    return float(frac(x))


def _fx(fx: float = 1350.0, **kw) -> dict:
    d = {"fx_krw": float(fx), "source": "v3_fixture", "fx_source": "v3_fixture",
         "fx_status": "FINAL", "fallback": False}
    d.update(kw)
    return d


def _ledger_summary(b: Book) -> dict:
    aud = finals_audit.audit_rows(b.ledger.rows)
    rows = b.ledger.rows
    return {"rows": len(rows), "head_hash": (rows[-1]["hash"] if rows else None),
            "chain_ok": Ledger.verify_rows(rows)["ok"], "audit_ok": aud["ok"],
            "audit_errors": aud["errors"][:5], "balance_checks": aud["balance_checks"],
            "official_snapshots": aud.get("official_snapshots"),
            "held_snapshots": [e["seq"] for e in aud.get("held_snapshots", [])],
            "pending_hold_count": aud.get("pending_hold_count")}


def _mk_result(case_id: str, group: str, theme: str, expected: dict, jene: dict, diffs: list[str],
               notes: list[str] | None = None, actions: list[dict] | None = None, ledger: dict | None = None,
               unsupported: list[str] | None = None) -> dict:
    status = "unsupported" if unsupported else ("fail" if diffs else "pass")
    return {"id": case_id, "group": group, "theme": theme, "status": status,
            "expected": expected, "jene": jene, "differences": diffs,
            "unsupported_reasons": unsupported or [], "notes": notes or [],
            "actions": actions or [], "ledger": ledger}


# ---------------------------------------------------------------------------
# 1) 현물 5사례 — core.Book + QuoteBook (호가 스냅샷별 10% 한도·신선도·신호 후 수신·10% 전량 체결 게이트)
# ---------------------------------------------------------------------------
def _capacity_10pct(qs: QuoteBook, venue: str, symbol: str, side_name: str) -> float:
    """그 호가 스냅샷에서 아직 쓸 수 있는 10% 잔량 합계 (core.QuoteBook 사용량 기준)."""
    q = qs.get(venue, symbol)
    if not q:
        return 0.0
    levels = q["asks"] if side_name == "ask" else q["bids"]
    cap = 0.0
    for px, sz in levels:
        cap += max(0.0, LEVEL_FRACTION * float(sz) - qs.used_at(venue, symbol, side_name, px))
    return cap


def run_spot_case(case: dict, T0: datetime, initial: float, fx_tol: float) -> dict:
    base_ms = ts_ms(T0)
    books: dict = case["books"]
    b = Book(ledger=Ledger(None), fee_rates=V3_FEE_RATES)
    b.deposit("upbit", "KRW", initial, T0, reason="v3 공통시험 시작")
    fx_info = _fx(1350.0)

    # 책 이름 하나 = 독립된 호가 스냅샷 1장 (각자 QuoteBook → 그 스냅샷 안에서만 10% 사용량 누적)
    qs_by_book: dict[str, QuoteBook] = {}
    for idx, (name, bk) in enumerate(books.items(), 1):
        qs = QuoteBook(level_fraction=LEVEL_FRACTION)
        q = make_quote(bk["venue"], f"KRW-{COIN}", "spot",
                       [[float(bk["ask"]), float(bk["depth"])]], [[float(bk["bid"]), float(bk["depth"])]],
                       base_ms + int(bk["ts"]) * 1000, base_ms + int(bk["receipt"]) * 1000, seq=idx)
        qs.put(q)
        qs_by_book[name] = qs

    actions_out: list[dict] = []
    diffs: list[str] = []
    notes: list[str] = []
    transfer_ids: dict[str, str] = {}
    arrivals: dict[str, dict] = {}

    for i, act in enumerate(case["actions"], 1):
        op = act["op"]
        at_s = float(act["at"])
        now_dt = T0 + timedelta(seconds=at_s)
        at_ms = base_ms + int(round(at_s * 1000))
        rec: dict = {"n": i, "op": op, "at": act["at"], "expected": "blocked" if act.get("blocked") else "ok"}
        if op == "spot":
            bn = act["book"]
            bk = books[bn]
            venue = bk["venue"]
            symbol = f"KRW-{COIN}"
            q = qs_by_book[bn].get(venue, symbol)
            side = act["side"]
            qty = float(act["qty"])
            sig = act.get("signal")
            signal_ms = None if sig is None else base_ms + int(sig) * 1000
            reasons: list[str] = []
            # 원칙 2-1: 신호가 나온 뒤에 받은 실제 호가 (recv > signal)
            if signal_ms is not None and int(q["recv_ms"]) <= signal_ms:
                reasons.append(f"NOT_AFTER_SIGNAL(recv {int(q['recv_ms']) - base_ms}ms <= signal {signal_ms - base_ms}ms)")
            # 원칙 2-5: 5초 초과 호가 신규 진입 금지 (발행·수신 중 이른 시각 기준, 5초 포함)
            age_ts = at_ms - int(q["ts_ms"])
            age_recv = at_ms - int(q["recv_ms"])
            age = max(age_ts, age_recv)
            if age > ENTRY_MAX_AGE_MS:
                reasons.append(f"STALE_QUOTE(age {age}ms > {ENTRY_MAX_AGE_MS}ms)")
            # v3 판정: 요청 전량이 10% 잔량 한도 안에서 소화돼야 체결, 아니면 blocked (부분 체결 아님)
            cap = _capacity_10pct(qs_by_book[bn], venue, symbol, "ask" if side == "buy" else "bid")
            if cap + 1e-9 < qty:
                reasons.append(f"INSUFFICIENT_DEPTH_10PCT(cap {cap:g} < {qty:g})")
            row = None
            if not reasons:
                try:
                    if side == "buy":
                        row = b.spot_buy(venue, symbol, qty, qs_by_book[bn], now_dt, fx_info, now_ms=at_ms,
                                         reason="v3_common_test")
                    else:
                        row = b.spot_sell(venue, symbol, qty, qs_by_book[bn], now_dt, fx_info, now_ms=at_ms,
                                          is_entry=True, reason="v3_common_test")
                except Reject as e:
                    reasons.append(f"REJECT:{e.code}")
            got_blocked = row is None
            rec.update({"book": bn, "venue": venue, "side": side, "qty": qty,
                        "jene": "blocked" if got_blocked else "filled", "reasons": reasons,
                        "age_ts_ms": age_ts, "age_recv_ms": age_recv, "age_ms": age})
            if row is not None:
                rec.update({"price": row["price"], "gross": row["notional"], "fee": row["fee"],
                            "extra_cost": row["extra_cost"], "cost": row["fee"] + row["extra_cost"],
                            "quote_ts_ms": row["quote_ts_ms"], "quote_recv_ms": row["quote_recv_ms"],
                            "age_ms_recorded": row["age_ms"]})
                if "gross" in act and abs(row["notional"] - fnum(act["gross"])) > 1e-6:
                    diffs.append(f"#{i} gross {row['notional']} ≠ {act['gross']}")
                if "cost" in act and abs((row["fee"] + row["extra_cost"]) - fnum(act["cost"])) > 1e-4:
                    diffs.append(f"#{i} cost {row['fee'] + row['extra_cost']} ≠ {act['cost']}")
            exp_blocked = bool(act.get("blocked", False))
            if exp_blocked != got_blocked:
                diffs.append(f"#{i} {op} {bn}: Jene={'blocked' if got_blocked else 'filled'} vs "
                             f"기대={'blocked' if exp_blocked else 'filled'} ({'; '.join(reasons)})")
        elif op == "transfer":
            src, dest, asset = act["src"], act["dest"], act["asset"]
            qty, fee = float(act["qty"]), float(act["fee"])
            minutes = (float(act["arrival"]) - float(act["at"])) / 60.0
            # 거래소 규약: 출금 수수료는 보내는 수량에서 차감 → 출발 거래소 차감 qty, 도착 수령 qty-fee.
            # core.Book.transfer(amount=도착 수령액, fee=수수료) 는 출발에서 amount+fee 를 빼므로
            # amount = qty - fee 로 넣으면 출발 차감 qty · 잠금/도착 qty-fee 와 같아진다.
            row = b.transfer(src, dest, asset, qty - fee, fee, minutes, now_dt, note="v3 synthetic transfer")
            transfer_ids[act["id"]] = row["id"]
            tr = [t for t in b.state["transit"] if t["id"] == row["id"]][0]
            locked = float(act.get("locked", tr["amount"]))
            rec.update({"id": act["id"], "ledger_id": row["id"], "src": src, "dest": dest, "asset": asset,
                        "qty": qty, "fee": fee, "arrival_s": act["arrival"],
                        "jene": "transferred", "locked": tr["amount"], "eta_ms": tr["eta_ms"],
                        "source_debit": qty, "jene_ledger_row": row["seq"]})
            if abs(tr["amount"] - locked) > 1e-9:
                diffs.append(f"#{i} transfer locked {tr['amount']} ≠ {locked}")
            if int(tr["eta_ms"]) != base_ms + int(act["arrival"]) * 1000:
                diffs.append(f"#{i} transfer eta {tr['eta_ms']} ≠ {base_ms + int(act['arrival']) * 1000}")
        elif op == "arrival":
            rows = b.settle_transfers(now_dt)
            arrived = [r for r in rows if r["id"] == transfer_ids.get(act["id"])]
            got_blocked = not arrived
            rec.update({"id": act["id"], "jene": "blocked" if got_blocked else "arrived", "evidence": act.get("evidence")})
            exp_blocked = bool(act.get("blocked", False))
            if exp_blocked != got_blocked:
                diffs.append(f"#{i} arrival {act['id']}: Jene={'blocked' if got_blocked else 'arrived'} vs "
                             f"기대={'blocked' if exp_blocked else 'arrived'}")
            if arrived:
                arrivals[act["id"]] = {"seq": arrived[0]["seq"], "amount": arrived[0]["amount"]}
                rec.update({"arrived_amount": arrived[0]["amount"], "settle_seq": arrived[0]["seq"]})
            if "locked" in act and abs(float(act["locked"]) - sum(t["amount"] for t in b.state["transit"])) > 1e-9:
                diffs.append(f"#{i} arrival 후 잠금 {sum(t['amount'] for t in b.state['transit'])} ≠ {act['locked']}")
        elif op == "pair":
            lb, rb = act["left"], act["right"]
            ql = qs_by_book[lb].get(books[lb]["venue"], f"KRW-{COIN}")
            qr = qs_by_book[rb].get(books[rb]["venue"], f"KRW-{COIN}")
            sig = act.get("signal")
            signal_ms = None if sig is None else base_ms + int(sig) * 1000
            chk = arb_pair_check(ql, qr, at_ms, signal_ms=signal_ms)
            got_blocked = not chk["ok"]
            rec.update({"left": lb, "right": rb, "jene": "blocked" if got_blocked else "pass",
                        "reasons": chk["reasons"], "recv_skew_ms": chk["recv_skew_ms"],
                        "ts_skew_ms": chk["ts_skew_ms"], "ts_skew_gate": chk["ts_skew_gate"],
                        "ages": chk["ages"]})
            exp_blocked = bool(act.get("blocked", False))
            if exp_blocked != got_blocked:
                diffs.append(f"#{i} pair {lb}/{rb}: Jene={'blocked' if got_blocked else 'pass'} vs "
                             f"기대={'blocked' if exp_blocked else 'pass'} ({'; '.join(chk['reasons'])})")
        else:
            raise ValueError(f"알 수 없는 op: {op}")
        actions_out.append(rec)

    # 기대 잔고
    jene_balances: dict[str, float] = {}
    exp_balances: dict[str, float] = {}
    for key, text in (case.get("expected_balances") or {}).items():
        venue, asset = key.split("/", 1)
        want = fnum(text)
        got = b.asset_balance(venue, asset)
        exp_balances[key] = want
        jene_balances[key] = round(got, 12)
        tol = TOL_KRW if asset == "KRW" else 1e-9
        if abs(got - want) > tol:
            diffs.append(f"잔고 {key}: {got:.10f} ≠ 기대 {want:.10f}")

    total_krw = sum(b.asset_balance(v, "KRW") for v in ("upbit", "bithumb", "okx"))
    exp_cash = fnum(case.get("expected_final_cash_krw", total_krw))
    if abs(total_krw - exp_cash) > TOL_KRW:
        diffs.append(f"최종 KRW 현금 {total_krw:.6f} ≠ 기대 {exp_cash:.6f}")
    pnl = total_krw - initial
    exp_pnl = case.get("expected_final_pnl_krw")
    if exp_pnl is not None and abs(pnl - fnum(exp_pnl)) > TOL_KRW:
        diffs.append(f"최종 손익 {pnl:.6f} ≠ 기대 {fnum(exp_pnl):.6f}")

    expected = {"balances": exp_balances, "final_cash_krw": exp_cash,
                "final_pnl_krw": (fnum(exp_pnl) if exp_pnl is not None else None)}
    jene = {"balances": jene_balances, "final_cash_krw": round(total_krw, 6),
            "final_pnl_krw": round(pnl, 6)}
    return _mk_result(case["id"], "basic", "spot(spot_cases)", expected, jene, diffs, notes,
                      actions_out, _ledger_summary(b))


# ---------------------------------------------------------------------------
# 2) 선물 4사례 — core.Book (swap_open · settle_funding · check_liquidation)
# ---------------------------------------------------------------------------
def _open_perp(b: Book, side: str, contracts: float, leverage: float, spec: dict, px_ask: float, px_bid: float,
               qs: QuoteBook, T0: datetime, fx_info: dict, depth: float = 1000.0):
    t0ms = ts_ms(T0)
    qs.put(make_quote("okx", INST, "swap", [[px_ask, depth]], [[px_bid, depth]], t0ms, t0ms, seq=1))
    row = b.swap_open("okx", INST, side, contracts, leverage, qs, T0, fx_info, spec=spec, now_ms=t0ms,
                      reason="v3_common_test")
    return row


def run_contract_floor(c: dict, T0: datetime) -> dict:
    unit, lot, mn, mx = fnum(c["unit"]), fnum(c["lot"]), fnum(c["min"]), fnum(c["max"])
    lev, max_lev, mmr = fnum(c["leverage"]), fnum(c["max_leverage"]), fnum(c["mmr"])
    requested = fnum(c["requested"])
    fx_info = _fx(1350.0)
    b = Book(ledger=Ledger(None), fee_rates=V3_FEE_RATES)
    b.deposit("okx", "USDT", 1000.0, T0, reason="v3")
    spec = {"ct_val": unit, "lot_sz": lot, "min_sz": mn, "mmr": mmr, "max_lever": max_lev,
            "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}
    contracts_req = requested / unit          # 코인 수량 요청 → 계약 수 환산 (예: 0.037 / 0.01 = 3.7계약)
    qs = QuoteBook()
    row = _open_perp(b, "long", contracts_req, lev, spec, 100.0, 100.0, qs, T0, fx_info)
    qty = float(row["qty"])
    contracts = float(row["contracts"])
    exp_qty = fnum(c["expected_quantity"])
    diffs: list[str] = []
    if abs(qty - exp_qty) > 1e-9:
        diffs.append(f"수량 {qty} ≠ 기대 {exp_qty}")
    if not (contracts <= mx + 1e-9):
        diffs.append(f"계약 수 {contracts} > 최대 {mx}")
    if contracts < mn - 1e-9:
        diffs.append(f"계약 수 {contracts} < 최소 {mn}")
    notes = ["요청 0.037(코인 수량) ÷ ctVal 0.01 = 3.7계약 → lotSz 1로 내림(절사) 3계약 → "
             "qty = 3 × 0.01 = 0.03. Jene core.floor_step·swap_open 이 같은 결과를 냄"]
    expected = {"expected_quantity": exp_qty, "contracts_req": round(contracts_req, 10), "unit": unit,
                "lot": lot, "min": mn, "max": mx, "leverage": lev, "max_leverage": max_lev, "mmr": mmr}
    jene = {"quantity": qty, "contracts": contracts, "liquidation_price": row["liquidation_price"],
            "notional_usdt": row["notional"], "margin_usdt": row["margin_usdt"], "within_max": contracts <= mx}
    return _mk_result(c["id"], "basic", "derivative(derivative_cases)", expected, jene, diffs, notes,
                      [{"n": 1, "op": "swap_open", "jene": "filled", "contracts": contracts, "qty": qty}],
                      _ledger_summary(b))


def run_funding(c: dict, T0: datetime) -> dict:
    side = int(c["side"])
    qty, mark = fnum(c["qty"]), fnum(c["mark"])
    rate, fx = fnum(c["realized_rate"]), fnum(c["fx"])
    fx_info = _fx(fx)
    b = Book(ledger=Ledger(None), fee_rates=V3_FEE_RATES)
    b.deposit("okx", "USDT", 1000.0, T0, reason="v3")
    spec = {"ct_val": 1.0, "lot_sz": 1.0, "min_sz": 0.0, "mmr": 0.0125, "max_lever": 50.0,
            "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}
    qs = QuoteBook()
    _open_perp(b, "long" if side > 0 else "short", qty, 2.0, spec, mark, mark, qs, T0, fx_info)
    t0ms = ts_ms(T0)
    now = T0 + timedelta(hours=1)
    row = b.settle_funding("okx", INST, t0ms + 3_600_000, rate, mark, now, fx_info)
    exp_usdt, exp_krw = fnum(c["expected_usdt"]), fnum(c["expected_krw"])
    diffs: list[str] = []
    if abs(float(row["amount_usdt"]) - exp_usdt) > 1e-9:
        diffs.append(f"펀딩 USDT {row['amount_usdt']} ≠ 기대 {exp_usdt}")
    if abs(float(row["amount_krw"]) - exp_krw) > 1e-6:
        diffs.append(f"펀딩 KRW {row['amount_krw']} ≠ 기대 {exp_krw}")
    notes = [("롱은 양의 실현 펀딩률을 지급(부호 −), 숏은 수취(부호 +)" if side > 0
              else "숏은 양의 실현 펀딩률을 수취(부호 +)") +
             f" · notional = qty {qty:g} × mark {mark:g} = {row['notional_usd']:g} USDT, × {rate:g} × fx {fx:g}"]
    expected = {"side": side, "qty": qty, "mark": mark, "realized_rate": rate, "fx": fx,
                "expected_usdt": exp_usdt, "expected_krw": exp_krw}
    jene = {"amount_usdt": float(row["amount_usdt"]), "amount_krw": float(row["amount_krw"]),
            "notional_usd": float(row["notional_usd"]), "position_side": row["position_side"]}
    return _mk_result(c["id"], "basic", "derivative(derivative_cases)", expected, jene, diffs, notes,
                      [{"n": 1, "op": "swap_open", "jene": "filled", "side": side, "qty": qty},
                       {"n": 2, "op": "settle_funding", "jene": "filled", "amount_usdt": float(row["amount_usdt"]),
                        "amount_krw": float(row["amount_krw"])}],
                      _ledger_summary(b))


def run_forced_liquidation(c: dict, T0: datetime) -> dict:
    side = int(c["side"])
    qty, entry, mark = fnum(c["qty"]), fnum(c["entry"]), fnum(c["mark"])
    margin, mmr = fnum(c["margin"]), fnum(c["mmr"])
    close_fee_rate = fnum(c["close_fee_rate"])
    accrued = fnum(c["accrued_funding"])
    entry_cost = fnum(c["entry_cost_usdt"])
    credit = fnum(c["settlement_credit_usdt"])
    confirmed = bool(c["settlement_confirmed"])
    fx = fnum(c["fx"])
    exp_cash, exp_pnl = fnum(c["expected_cash_krw"]), fnum(c["expected_pnl_krw"])
    initial_total = exp_cash - exp_pnl                    # 5,000,000 (시작 500만원 상당, fx 1250)
    fx_info = _fx(fx)

    b = Book(ledger=Ledger(None), fee_rates=V3_FEE_RATES)
    # 시작: KRW 현금 + (증거금+진입비용) USDT 를 fx 1250 으로 환산한 총액이 500만원
    usdt_start = margin + entry_cost                    # 101 USDT
    krw_start = initial_total - usdt_start * fx         # 4,873,750
    b.deposit("upbit", "KRW", krw_start, T0, reason="v3")
    b.deposit("okx", "USDT", usdt_start, T0, reason="v3")
    spec = {"ct_val": 1.0, "lot_sz": 1.0, "min_sz": 0.0, "mmr": mmr, "max_lever": 50.0,
            "lever_checked_ms": ts_ms(T0), "tier": "1", "margin_mode": "isolated"}
    lev = (qty * entry) / margin                        # 1000 / 100 = 10배
    qs = QuoteBook()
    open_row = _open_perp(b, "long" if side > 0 else "short", qty, lev, spec, entry, entry, qs, T0, fx_info)
    t0ms = ts_ms(T0)
    # accrued_funding −1 USDT: 롱이 mark 500 에서 1 USDT 지급 = realizedRate 0.001
    fund_rate = -accrued / (qty * entry) * (1.0 if side > 0 else -1.0)
    fund_row = b.settle_funding("okx", INST, t0ms + 1, fund_rate, entry, T0 + timedelta(seconds=1), fx_info)
    liq_rows = b.check_liquidation({f"okx:{INST}": mark}, T0 + timedelta(seconds=2), fx_info)
    trigger = bool(liq_rows)
    liq = liq_rows[0] if liq_rows else {}

    total_krw_cash = sum(b.asset_balance(v, "KRW") for v in ("upbit", "bithumb", "okx"))
    final_eq = b.valuation({}, fx_info)["equity_krw"]
    pnl = final_eq - initial_total
    diffs: list[str] = []
    if trigger != bool(c["expected_trigger"]):
        diffs.append(f"청산 발동 {trigger} ≠ 기대 {c['expected_trigger']}")
    if abs(float(open_row["fee_usdt"]) + float(open_row["extra_usdt"]) - entry_cost) > 1e-9:
        diffs.append(f"진입 비용 {open_row['fee_usdt'] + open_row['extra_usdt']} ≠ {entry_cost}")
    if abs(float(fund_row["amount_usdt"]) - accrued) > 1e-9:
        diffs.append(f"누적 펀딩 {fund_row['amount_usdt']} ≠ {accrued}")
    if trigger and abs(float(liq.get("returned_usdt", 0.0)) - credit) > 1e-9:
        diffs.append(f"청산 반환 USDT {liq.get('returned_usdt')} ≠ 기대 {credit}")
    if abs(total_krw_cash - exp_cash) > TOL_KRW:
        diffs.append(f"최종 KRW 현금 {total_krw_cash:.4f} ≠ 기대 {exp_cash:.4f}")
    if abs(pnl - exp_pnl) > TOL_KRW:
        diffs.append(f"최종 손익 {pnl:.4f} ≠ 기대 {exp_pnl:.4f}")

    # 청산 직전 격리 지갑 산술: margin + upnl + accrued_funding − close_fee
    upnl = (mark - entry) * qty if side > 0 else (entry - mark) * qty
    close_fee = qty * mark * close_fee_rate
    settle_arith = margin + upnl + accrued - close_fee
    notes = [f"격리 롱: 진입 {entry:g}×{qty:g}={qty * entry:g} USDT, 증거금 {margin:g}(배율 {lev:g}x), "
             f"mmr {mmr:g} → Jene 청산가 {open_row['liquidation_price']:.6f} ≥ 표시가 {mark:g} → 발동",
             f"청산 직전 격리 잔여 산술 = 증거금 {margin:g} + 미실현 {upnl:+g} + 누적펀딩 {accrued:+g} − "
             f"청산수수료 {close_fee:g} = {settle_arith:+g} USDT ≤ 0 → 거래소 반환 {credit:g} USDT "
             f"(settlement_confirmed={confirmed}). Jene 격리 청산 = 증거금 전액 손실·반환 0으로 기대와 일치",
             f"진입 비용(수수료 0.05% + 추가 0.05%) = {entry_cost:g} USDT, 시작 USDT = 증거금+진입비용 = {usdt_start:g}, "
             f"KRW 시작 {krw_start:,.0f}원 → 총 시작 평가 {initial_total:,.0f}원"]
    expected = {"trigger": bool(c["expected_trigger"]), "entry_cost_usdt": entry_cost,
                "settlement_credit_usdt": credit, "settlement_confirmed": confirmed,
                "cash_krw": exp_cash, "pnl_krw": exp_pnl}
    jene = {"trigger": trigger, "liquidation_price": open_row["liquidation_price"], "entry_cost_usdt":
            round(float(open_row["fee_usdt"]) + float(open_row["extra_usdt"]), 8),
            "returned_usdt": float(liq.get("returned_usdt", 0.0)),
            "lost_usdt": float(liq.get("lost_usdt", 0.0)),
            "final_cash_krw": round(total_krw_cash, 6), "final_equity_krw": round(final_eq, 6),
            "pnl_krw": round(pnl, 6), "settlement_arith_usdt": settle_arith}
    actions = [{"n": 1, "op": "swap_open", "jene": "filled", "contracts": qty, "price": open_row["price"]},
               {"n": 2, "op": "settle_funding", "jene": "filled", "amount_usdt": float(fund_row["amount_usdt"])},
               {"n": 3, "op": "check_liquidation", "jene": "liquidation" if trigger else "hold"}]
    return _mk_result(c["id"], "basic", "derivative(derivative_cases)", expected, jene, diffs, notes,
                      actions, _ledger_summary(b))


# ---------------------------------------------------------------------------
# 3) 평가·순위 MDD 1사례 — core.Book.snapshot 의 공식 MDD 사슬 + 1%p 동점 MDD 규칙
# ---------------------------------------------------------------------------
def run_mdd(c: dict, T0: datetime) -> dict:
    fx = fnum(c["fx"])
    dur = int(c["duration_hours"])
    initial = 5_000_000.0
    fx_info = _fx(fx)
    comps_out = []
    diffs: list[str] = []
    total_rows = 0
    all_chain_ok = True
    all_audit_ok = True
    for comp in c["competitors"]:
        daily = fnum(comp["daily_nav"])
        end_nav = fnum(comp["end_nav"])
        overrides = comp.get("hourly_overrides") or {}

        def build(include_0730: bool) -> dict:
            b = Book(ledger=Ledger(None), fee_rates=V3_FEE_RATES)
            b.deposit("upbit", "NAV", 1.0, T0, reason="v3 MDD NAV 경로 (시세 1개 = NAV)")
            pts: list[tuple[datetime, str, float]] = [(T0, "START", initial)]
            for h in range(1, dur):
                nav = fnum(overrides.get(str(h), initial))
                pts.append((T0 + timedelta(hours=h), "HOURLY", nav))
            if include_0730 and dur > 22.5:
                pts.append((T0 + timedelta(hours=22, minutes=30), "DAILY_0730", daily))
            pts.append((T0 + timedelta(hours=dur), "END", end_nav))
            pts.sort(key=lambda x: x[0])
            for t, kind, nav in pts:
                b.snapshot(kind, t, {"upbit:NAV": nav}, fx_info)
            return b

        b_with = build(True)
        b_without = build(False)
        aud_w = finals_audit.audit_rows(b_with.ledger.rows)
        total_rows += len(b_with.ledger.rows)
        all_chain_ok = all_chain_ok and Ledger.verify_rows(b_with.ledger.rows)["ok"]
        all_audit_ok = all_audit_ok and aud_w["ok"]
        mdd = abs(float(b_with.state["mdd_pct"]))
        mdd_wo = abs(float(b_without.state["mdd_pct"]))
        exp_mdd = fnum(comp["expected_mdd"])
        if abs(mdd - exp_mdd) > 1e-6:
            diffs.append(f"{comp['name']} MDD {mdd:.6f}% ≠ 기대 {exp_mdd}%")
        comps_out.append({"name": comp["name"], "daily_nav_0730": daily, "end_nav": end_nav,
                          "hourly_overrides": overrides,
                          "return_pct": round((end_nav / initial - 1.0) * 100.0, 6),
                          "mdd_pct": round(mdd, 6), "expected_mdd": exp_mdd,
                          "mdd_pct_without_0730": round(mdd_wo, 6),
                          "peak_equity_krw": round(float(b_with.state["peak_equity_krw"]), 4),
                          "official_snapshots": aud_w["official_snapshots"],
                          "audit_ok": aud_w["ok"]})

    # 순위: 누적수익률 차이가 1%p 이내면 MDD가 작은 쪽을 앞에 둔다 (원칙 6-5)
    comps_sorted = sorted(comps_out, key=lambda x: -x["return_pct"])
    top = comps_sorted[0]
    rest = comps_sorted[1:]
    order: list[str] = []
    tie_applied = False
    if rest and abs(top["return_pct"] - rest[0]["return_pct"]) <= 1.0:
        tie_applied = True
        order = [x["name"] for x in sorted(comps_out, key=lambda x: (x["mdd_pct"], -x["return_pct"]))]
    else:
        order = [x["name"] for x in comps_sorted]
    exp_order = list(c["expected_order"])
    if order != exp_order:
        diffs.append(f"순위 {order} ≠ 기대 {exp_order}")

    expected = {"expected_order": exp_order,
                "mdd": {cp["name"]: fnum(cp["expected_mdd"]) for cp in c["competitors"]}}
    jene = {"order": order, "tie_by_mdd_applied": tie_applied,
            "competitors": comps_out,
            "mdd_with_0730": {x["name"]: x["mdd_pct"] for x in comps_out},
            "mdd_without_0730": {x["name"]: x["mdd_pct_without_0730"] for x in comps_out}}
    notes = ["A: 시작 5,000,000 → 매시 5,000,000 → 07:30 4,900,000(−2.0%) → 종료 5,040,000(+0.8%). "
             "07:30 제외 시 A MDD 0.0%, 포함 시 2.0% — 회람 ② 예시와 같은 순위 반전",
             "B: 시작 5,000,000 → 1시간째 4,950,000(−1.0%) → 나머지 5,000,000 → 종료 5,000,000(0%). "
             "수익률 차이 0.8%p ≤ 1%p → MDD 작은 B(1%)가 A(2%) 앞 → 순위 [B, A]",
             "매시 기본 NAV는 시작 NAV 5,000,000(변동 없음), hourly_overrides만 지정값, daily_nav는 07:30 스냅샷, end_nav는 종료 스냅샷으로 해석"]
    return _mk_result(c["id"], "basic", "valuation_mdd(mdd_cases)", expected, jene, diffs, notes,
                      [], {"rows": total_rows, "chain_ok": all_chain_ok, "audit_ok": all_audit_ok,
                           "note": "경쟁자별 core.Book.snapshot 사슬(52줄) + 해시 체인·감사(audit_rows) 통과"})


# ---------------------------------------------------------------------------
# 4) 환율 3사례 — market.select_fx_candle · build_upbit_fx · FinalsMarket.fx_previous_close
# ---------------------------------------------------------------------------
class _FakeFxMD:
    """fx_previous_close 의 _get 만 흉내내는 가짜 어댑터 (사례의 status/응답을 그대로 재현)."""

    def __init__(self, base_ms: int, primary: dict, fallback: dict | None = None):
        self.base_ms = base_ms
        self.primary = primary
        self.fallback = fallback
        self.calls: list[dict] = []
        self.upbit = "https://api.upbit.com"
        self.bithumb = "https://api.bithumb.com"

    def _candle_row(self, recv_ms: int, rate: float, candle_start_ms: int) -> dict:
        start = datetime.fromtimestamp((self.base_ms + candle_start_ms) / 1000.0, KST)
        return {"candle_date_time_kst": start.strftime("%Y-%m-%dT%H:%M:%S"),
                "trade_price": rate, "timestamp": self.base_ms + candle_start_ms}

    def _get(self, url: str, params=None, timeout=15, retries=4):
        self.calls.append({"url": url, "params": params})
        if "candles" in url:
            p = self.primary
            if int(p.get("status", 200)) != 200:
                raise RuntimeError(f"HTTP {p.get('status')} (documented server failure)")
            rate = fnum(p["rate"])
            return [self._candle_row(int(p["received_ms"]), rate, int(p["candle_start_ms"]))]
        if "bithumb" in url:
            fb = self.fallback
            if fb is None:
                raise RuntimeError("no fallback")
            dt_ms = self.base_ms + int(fb["received_ms"])
            return {"data": {"closing_price": str(fnum(fb["rate"])), "date": str(dt_ms)}}
        raise AssertionError(url)


def run_fx_case(c: dict, T0: datetime) -> dict:
    base_ms = ts_ms(T0)
    primary = c["primary"]
    fb = c.get("fallback")
    md = _FakeFxMD(base_ms, primary, fb)
    finalized_ms = int(c["finalized_ms"])
    fx = finals_market.FinalsMarket.fx_previous_close(md, ref_ms=base_ms, recv_ms=base_ms + finalized_ms)
    exp_blocked = bool(c.get("blocked", False))
    diffs: list[str] = []
    notes: list[str] = []
    jene: dict = {"finalized_ms": finalized_ms, "calls": md.calls}
    if fx is None:
        jene["fx"] = None
        got_blocked = True
    else:
        got_blocked = fx.get("fx_status") != "FINAL"
        jene["fx"] = {k: fx.get(k) for k in ("fx_krw", "fx_status", "fx_grace_ok", "fallback", "fx_source",
                                              "source", "fx_ref_ms", "fx_recv_ms", "fx_candle_start_ms",
                                              "fx_candle_end_ms", "candle_kst", "candle_end_kst")}
    expected: dict = {"finalized_ms": finalized_ms, "blocked": exp_blocked}
    if "expected_rate" in c:
        expected["expected_rate"] = fnum(c["expected_rate"])
        if got_blocked or fx is None or abs(float(fx["fx_krw"]) - fnum(c["expected_rate"])) > 1e-9:
            diffs.append(f"환율 {None if not fx else fx.get('fx_krw')} ≠ 기대 {c['expected_rate']}")
    if got_blocked != exp_blocked:
        diffs.append(f"blocked {got_blocked} ≠ 기대 {exp_blocked}")
    # 봉 고정 검증: ref(09:00) 직전 완료 1분봉(08:59~09:00)만 채택, 후속 봉 금지
    if fx is not None:
        if fx.get("fx_candle_start_ms") is not None and int(fx["fx_candle_start_ms"]) != base_ms + int(primary["candle_start_ms"]):
            diffs.append(f"봉 시작 {fx['fx_candle_start_ms']} ≠ 기대 {base_ms + int(primary['candle_start_ms'])}")
        if fx.get("fx_candle_end_ms") is not None and int(fx["fx_candle_end_ms"]) > base_ms:
            diffs.append(f"기준시각 이후 완료 봉을 썼다: end {fx['fx_candle_end_ms']} > ref {base_ms}")
    if exp_blocked and fx is not None and fx.get("fx_status") == "PENDING_HOLD":
        notes.append(f"유예 {FX_GRACE_MS // 1000}초 경계: finalized +{finalized_ms}ms > {FX_GRACE_MS}ms → "
                     "fx_status=PENDING_HOLD (확정 환율로 쓰지 않음 → blocked)")
    if fx is not None and fx.get("fallback"):
        notes.append("업비트 호출 예외(HTTP 503) 증빙 후 빗썸 USDT_KRW 동일 고정 분봉(종가) 폴백 — "
                     f"fx_evidence.upbit_error={fx.get('fx_evidence', {}).get('upbit_error')!r}")
    if not exp_blocked and fx is not None and not fx.get("fallback"):
        notes.append("ref(09:00) 직전 완료 1분봉(08:59~09:00) 고정, 수신 +2,000ms ≤ +60,000ms → FINAL")
    group = "illustrative_exception" if c["id"] in ("fixed-minute-at-60s-plus-1ms",
                                                    "fallback-after-documented-server-failure") else "basic"
    return _mk_result(c["id"], group, "fx(fx_cases)", expected, jene, diffs, notes, [],
                      {"select_fx_candle": None, "calls": md.calls})


# ---------------------------------------------------------------------------
def run_all(fixture_path: Path, write: bool = True) -> dict:
    raw = fixture_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw.decode("utf-8"))
    T0 = to_kst(data["base_time"])
    initial = fnum(data.get("initial_cash_krw", "5000000"))
    fx_tol = fnum(data.get("final_krw_tolerance", "1"))

    groups = {}
    for g in data.get("test_groups", []):
        for cid in g["cases"]:
            groups[cid] = g["id"]
    exceptions = set(data.get("illustrative_exception_cases", []))

    cases: list[dict] = []
    for c in data.get("spot_cases", []):
        r = run_spot_case(c, T0, initial, fx_tol)
        r["theme_group"] = groups.get(c["id"], r["theme"])
        cases.append(r)
    for c in data.get("derivative_cases", []):
        op = c["op"]
        if op == "contracts":
            r = run_contract_floor(c, T0)
        elif op == "funding":
            r = run_funding(c, T0)
        elif op == "liquidation":
            r = run_forced_liquidation(c, T0)
        else:
            r = _mk_result(c["id"], "basic", "derivative", {}, {}, [], unsupported=[f"미지원 op {op}"])
        r["theme_group"] = groups.get(c["id"], r["theme"])
        cases.append(r)
    for c in data.get("mdd_cases", []):
        r = run_mdd(c, T0)
        r["theme_group"] = groups.get(c["id"], r["theme"])
        cases.append(r)
    for c in data.get("fx_cases", []):
        r = run_fx_case(c, T0)
        r["theme_group"] = groups.get(c["id"], r["theme"])
        cases.append(r)

    summary = {"total": len(cases),
               "pass": sum(1 for r in cases if r["status"] == "pass"),
               "fail": sum(1 for r in cases if r["status"] == "fail"),
               "unsupported": sum(1 for r in cases if r["status"] == "unsupported")}
    result = {
        "test_id": "AURORA-LEAN-COMMON-AUDIT-20261229-v3",
        "status": "OFFICIAL_V3_FIXED_FIXTURE_INDEPENDENT_RUN",
        "status_note": ("주최자 확정(2026-12-29 23:01 KST, 5인 전원 동의)으로 공식 공통시험이 된 "
                        "간소화 v3(고정 커밋 d4795f72…, SHA256 40b4bf28…)에 대한 Jene 독립 실행 결과다. "
                        "시험안 확정이 각 참가자의 합격을 뜻하지는 않으며, 교차 확인·합격 판정은 1/1~1/2 절차에 따른다."),
        "generated_at_kst": iso_kst(datetime.now(KST)),
        "calculator": "jene/finals core.Book·QuoteBook·Ledger + market.select_fx_candle/build_upbit_fx/"
                      "FinalsMarket.fx_previous_close + core.arb_pair_check + audit.audit_rows "
                      "(engine f2.0.0-preflight, 독립 어댑터 run_v3_lean.py)",
        "source": {"commit": FIXTURE_COMMIT, "fixture_url": FIXTURE_URL, "draft_doc_url": DOC_URL,
                   "fixture_file": fixture_path.name, "fixture_bytes": len(raw),
                   "sha256": sha, "sha256_expected": EXPECTED_SHA256,
                   "sha256_match": sha == EXPECTED_SHA256,
                   "draft_doc_sha256": "1aedcba806cbb8aea65d07c7e0c839824fcef91517be99d5d557c6e3ad6a7f1c",
                   "base_time": data["base_time"], "initial_cash_krw": data.get("initial_cash_krw"),
                   "final_krw_tolerance": data.get("final_krw_tolerance")},
        "summary": summary,
        "sandbox": {"entry_max_age_ms": ENTRY_MAX_AGE_MS, "arb_simultaneity_ms": ARB_SIMULTANEITY_MS,
                    "level_fraction": LEVEL_FRACTION, "fx_grace_ms": FX_GRACE_MS,
                    "fees": dict(V3_FEE_RATES), "extra_rate": EXTRA_RATE},
        "adapter_notes": [
            "현물 5사례: 책 이름 하나를 독립된 호가 스냅샷 1장으로 보고 각자 QuoteBook에 넣어 10% 사용량을 추적했다. "
            "v3 판정은 요청 전량이 10% 잔량 한도 안에서 소화돼야 체결(아니면 blocked)이므로, 어댑터가 core.QuoteBook "
            "사용량으로 가용 10% 잔량을 먼저 계산해 전량 미달이면 거절로 처리했다(Jene 실엔진 Book 은 부분 체결을 "
            "허용하지만, 실엔진은 진입 전 깊이 점검으로 전량 체결 가능한 주문만 낸다).",
            "신호 후 수신(원칙 2-1): 각 현물·pair 동작의 신호 시각(signal)보다 호가 수신시각(receipt)이 늦어야 통과"
            "(receipt > signal, 동시각은 불통과). Jene 실엔진은 스캔(신호) 뒤에 호가를 조회하므로 구조적으로 충족한다.",
            "5초 신선도(원칙 2-5): 거래소 발행시각(ts)과 수신시각(recv) 중 이른 시각 기준(둘 다 5초 이내, 5초 포함). "
            "수신 차 2초 동시성(원칙 2-4)은 core.arb_pair_check 로 판정하며, 발행시각 차이(ts_skew_ms)는 공통 조건이 "
            "아니라 증빙으로만 남긴다 — quote-freshness-and-pair-skew 의 u_lag+b3(발행 차 3초·수신 차 0초)는 통과한다.",
            "전송: 거래소 규약대로 출금 수수료를 보내는 수량에서 차감(qty 2 − fee 0.01 = 도착 1.99)했다. "
            "core.Book.transfer(amount=도착 수령액, fee)로 옮겨 출발 차감 2.00 · 잠금/도착 1.99 · eta 도착 시각 일치를 확인했다. "
            "10% 잔량 갱신 해석: 새 타임스탬프의 호가 스냅샷은 '호가 갱신'으로 보아 사용량을 0에서 새로 시작하고, 같은 스냅샷 재등록은 사용량을 유지한다"
            "(spot-depth-no-reuse 의 u2: u1과 같은 가격·잔량이지만 새로 받은 스냅샷 → 10% 한도 새로 시작).",
            "선물: 계약 수 절사는 core.floor_step·swap_open, 펀딩은 settle_funding(realizedRate 부호), 강제청산은 "
            "check_liquidation(OKX 격리 공식, 증거금 전액 손실·반환 0)로 계산했다.",
            "MDD: 경쟁자별로 core.Book.snapshot 사슬(START·매시 정각·07:30·END)을 만들어 mdd_pct를 계산하고, "
            "수익률 1%p 이내 동점이면 MDD 작은 쪽 우선 규칙으로 순위를 정했다. 매시 기본 NAV는 시작 NAV, "
            "hourly_overrides 만 지정값, daily_nav=07:30, end_nav=END 로 해석했다.",
            "환율: market.select_fx_candle·build_upbit_fx·FinalsMarket.fx_previous_close 를 그대로 사용해 ref=09:00 "
            "직전 완료 1분봉 선택과 60초 유예(FINAL/PENDING_HOLD), 업비트 503 장애 증빙 후 빗썸 동일 고정 분봉 폴백을 확인했다.",
        ],
        "cases": cases,
        "self_checks_not_covered": data.get("separate_self_checks", []),
    }
    if write:
        out = DEFAULT_OUT
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result["_written"] = str(out)
    return result


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    write = "--no-write" not in argv
    fixture = DEFAULT_FIXTURE
    for i, a in enumerate(argv):
        if a == "--fixture" and i + 1 < len(argv):
            fixture = Path(argv[i + 1])
    res = run_all(fixture, write=write)
    s = res["summary"]
    print(f"[v3 공식 공통시험 독립 실행] SHA256 {res['source']['sha256']} "
          f"(match={res['source']['sha256_match']})")
    for r in res["cases"]:
        mark = {"pass": "통과", "fail": "불일치", "unsupported": "미지원"}[r["status"]]
        print(f"{mark:4s} {r['id']:40s} [{r['theme_group']}]")
        for d in r["differences"]:
            print("     -", d)
    print(f"요약: {s['pass']}/{s['total']} 통과 · 불일치 {s['fail']} · 미지원 {s['unsupported']}")
    if res.get("_written"):
        print("결과 파일:", res["_written"])
    return 0 if (s["fail"] == 0 and s["unsupported"] == 0 and res["source"]["sha256_match"]) else 1


if __name__ == "__main__":
    sys.exit(main())
