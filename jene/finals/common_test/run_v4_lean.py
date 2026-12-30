#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jene 본선 공식 공통시험 v4(간소화 15사례 = 기존 v3 10사례 + 보완 5묶음) 독립 실행 어댑터.

- 입력: `common_test/v4_lean_fixture.json` (고정 커밋 6134ca1a09cdd4ad012cd43dadd35d7d4efb3b63 의
  chatgpt_aurora/main_round/common_fixture_v4_lean.json 원본 바이트 그대로.
  SHA256 17a8c85c8df55d98b25d3c40a5b8d898d693c129137f787ac4f11c32cfc87b90).
- v4는 2026-12-30 16:40 최종 매매원칙(henry-2026-12-30-final-1640)을 반영한 공식 간소화 시험안이다.
  기존 v3(고정 커밋 d4795f72…, 입력 SHA256 40b4bf28…fc33)와 제출 결과는 수정하지 않는다.
- 계산은 Jene 본선 계산 커널(core.Book/QuoteBook/Ledger·core v4 계산기 함수·market.build_*_fx·
  engine.provisional_fx·audit.audit_rows)만 사용한다. 오로라 코드 복제 없음.
- 보완 5묶음은 실제 Jene 엔진·코어 함수로 계산한다:
  1) v4-fee-final-table      → core.fee_rate_for / core.fee_amounts (3-1 최종 수수료표 + 3-2 추가 비용)
  2) v4-transfer-15m-fee     → core.resolve_withdrawal_fee + core.Book.spot_buy/transfer/settle_transfers/spot_sell
  3) v4-mmr-official-vs-2-5  → core.resolve_mmr + core.maintenance_margin/liquidation_reserve +
                                core.Book.swap_open·valuation·check_liquidation(OKX 격리 공식)
  4) v4-fx-final-selection   → market.build_upbit_fx(체결) / market.build_eval_fx(평가) / market.build_prior_fx(앞선 분봉)
  5) v4-mdd-pending-included → v3 run_mdd(순위 뒤집힘) + engine.provisional_fx·core.Book.snapshot(잠정 평가 MDD 포함)
- 변경 없는 기존 10사례는 v3 어댑터(run_v3_lean)로 재실행해 회귀가 없음을 확인한다.

실행:  python3 jene/finals/common_test/run_v4_lean.py            (결과 요약 + v4_lean_result.json 저장)
       python3 jene/finals/common_test/run_v4_lean.py --no-write (저장 없이 요약만)
       python3 jene/finals/common_test/run_v4_lean.py --delta-only (보완 5묶음만 실행)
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

import core  # noqa: E402
from core import (Book, QuoteBook, Ledger, make_quote, iso_kst, ts_ms, to_kst, KST,  # noqa: E402
                  FX_FINAL, FX_PROVISIONAL, EXTRA_RATE, FX_GRACE_MS, fx_eval_window_end_ms)
import audit as finals_audit  # noqa: E402
import engine as finals_engine  # noqa: E402
import market as finals_market  # noqa: E402
import run_v3_lean as v3run  # noqa: E402

FIXTURE_COMMIT = "6134ca1a09cdd4ad012cd43dadd35d7d4efb3b63"
FIXTURE_URL = ("https://raw.githubusercontent.com/Henryrotaewon/MAGI-Microstructure/"
               f"{FIXTURE_COMMIT}/chatgpt_aurora/main_round/common_fixture_v4_lean.json")
V4_DOC_URL = ("https://raw.githubusercontent.com/Henryrotaewon/MAGI-Microstructure/"
              f"{FIXTURE_COMMIT}/chatgpt_aurora/main_round/COMMON_TEST_LEAN_V4.md")
EXPECTED_SHA256 = "17a8c85c8df55d98b25d3c40a5b8d898d693c129137f787ac4f11c32cfc87b90"
DEFAULT_FIXTURE = HERE / "v4_lean_fixture.json"
DEFAULT_OUT = HERE / "v4_lean_result.json"

TOL = 1e-6


def frac(x) -> Fraction:
    return Fraction(str(x))


def fnum(x) -> float:
    return float(frac(x))


def _fx(fx: float = 1400.0, **kw) -> dict:
    d = {"fx_krw": float(fx), "source": "v4_fixture", "fx_source": "v4_fixture",
         "fx_status": FX_FINAL, "fallback": False}
    d.update(kw)
    return d


def _ledger_summary(b: Book) -> dict:
    aud = finals_audit.audit_rows(b.ledger.rows)
    rows = b.ledger.rows
    return {"rows": len(rows), "head_hash": (rows[-1]["hash"] if rows else None),
            "chain_ok": Ledger.verify_rows(rows)["ok"], "audit_ok": aud["ok"],
            "audit_errors": aud["errors"][:5], "official_snapshots": aud.get("official_snapshots")}


def _mk_result(case_id: str, group: str, theme: str, expected: dict, jene: dict, diffs: list[str],
               notes: list[str] | None = None, steps: list[dict] | None = None, ledger: dict | None = None,
               unsupported: list[str] | None = None) -> dict:
    status = "unsupported" if unsupported else ("fail" if diffs else "pass")
    return {"id": case_id, "group": group, "theme": theme, "status": status,
            "expected": expected, "jene": jene, "differences": diffs,
            "unsupported_reasons": unsupported or [], "notes": notes or [],
            "steps": steps or [], "ledger": ledger}


# ---------------------------------------------------------------------------
# 보완 1) v4-fee-final-table — 3-1 최종 수수료표 + 3-2 공통 추가 비용
# ---------------------------------------------------------------------------
def run_delta_fee_table(c: dict) -> dict:
    notional = fnum(c["notional"])
    extra_rate = fnum(c["extra_rate"])
    rows_out: list[dict] = []
    diffs: list[str] = []
    for r in c["rows"]:
        got = core.fee_amounts(r["venue"], r["kind"], r["quote"], notional,
                               official_rate=fnum(r["official_rate"]), extra_rate=extra_rate)
        exp_std, exp_tot = fnum(r["expected_standard"]), fnum(r["expected_total"])
        if abs(got["standard"] - exp_std) > TOL:
            diffs.append(f"{r['venue']}/{r['kind']} standard {got['standard']} ≠ 기대 {exp_std}")
        if abs(got["total"] - exp_tot) > TOL:
            diffs.append(f"{r['venue']}/{r['kind']} total {got['total']} ≠ 기대 {exp_tot}")
        rows_out.append({"venue": r["venue"], "kind": r["kind"], "quote": r["quote"],
                         "official_rate": fnum(r["official_rate"]), "rate": got["rate"],
                         "rate_source": got["rate_source"], "standard": round(got["standard"], 6),
                         "extra": round(got["extra"], 6), "total": round(got["total"], 6),
                         "expected_standard": exp_std, "expected_total": exp_tot})
    expected = {"notional": notional, "extra_rate": extra_rate,
                "rows": [{"venue": r["venue"], "kind": r["kind"],
                          "standard": fnum(r["expected_standard"]), "total": fnum(r["expected_total"])}
                         for r in c["rows"]]}
    jene = {"notional": notional, "extra_rate": extra_rate, "rows": rows_out}
    notes = ["core.FEE_TABLE(3-1 최종 표) + core.fee_rate_for: 국내 KRW 현물은 할인 반영 최종 요율, "
             "해외 상품은 표 요율과 공식 할인 전 시장가 요율(official_rate) 중 높은 쪽을 적용",
             "Gate 선물 official 0.0008 > 표 0.0005 → 공식 요율 0.0008 채택(80 + 추가 50 = 130)",
             "코인원·디지털엑스 0%는 확정 요율만 계산기 표에 기록(Jene 실거래소 목록 FEE_RATES 에는 넣지 않음)",
             "공통 추가 비용은 편도 0.05%(0.0005) 별도 — 수수료와 중복 차감 없음"]
    return _mk_result(c["id"], "delta_v4", "fee_table", expected, jene, diffs, notes,
                      [{"op": "fee_amounts", "rows": len(rows_out)}], None)


# ---------------------------------------------------------------------------
# 보완 2) v4-transfer-15m-fee — 15분 잠금 · 2 USDT 상당액 공통 출금 수수료 · 공식 0 우선
# ---------------------------------------------------------------------------
def run_delta_transfer(c: dict, T0: datetime, initial: float) -> dict:
    cfg = finals_engine.load_config()
    lock_min = float(cfg["transfers"]["lock_minutes"])
    diffs: list[str] = []
    notes: list[str] = []
    steps: list[dict] = []

    src, dest, asset = c["src"], c["dest"], c["asset"]
    qty = fnum(c["qty"])
    buy_px, sell_px = fnum(c["buy_price_krw"]), fnum(c["sell_price_krw"])
    depth = fnum(c["depth"])
    wd_min, dep_min = fnum(c["withdrawal_min"]), fnum(c["deposit_min"])
    usdt_fee = fnum(c["unavailable_usdt_fee"])
    asset_usdt_px = fnum(c["asset_usdt_price"])
    depart_s, early_s, arrive_s = int(c["depart_seconds"]), int(c["early_arrival_seconds"]), int(c["arrival_seconds"])
    base_ms = ts_ms(T0)

    b = Book(ledger=Ledger(None))
    b.deposit(src, "KRW", initial, T0, reason="v4 delta transfer 시작")
    fx_info = _fx(1400.0)

    # 1) 업비트에서 BTC 매수 (t=0): 2 BTC × 100,000 = 200,000, 수수료 0.05% + 추가 0.05%
    qs = QuoteBook()
    qs.put(make_quote(src, "KRW-BTC", "spot", [[buy_px, depth]], [[buy_px * 0.999, depth]],
                      base_ms, base_ms, seq=1))
    buy_row = b.spot_buy(src, "KRW-BTC", qty, qs, T0, fx_info, now_ms=base_ms, reason="v4_delta_buy")
    src_cash = b.asset_balance(src, "KRW")
    steps.append({"n": 1, "op": "spot_buy", "at_s": 0, "venue": src, "qty": qty, "notional": buy_row["notional"],
                  "cost": buy_row["fee"] + buy_row["extra_cost"], "source_cash_krw": round(src_cash, 6)})
    if abs(src_cash - fnum(c["expected_source_cash"])) > TOL:
        diffs.append(f"매수 후 출발 거래소 KRW {src_cash} ≠ 기대 {c['expected_source_cash']}")

    # 2) 15분 잠금 전송 (t=3): 공식 수치 확인 불가 → 건당 2 USDT 상당액을 자산 USDT 시세로 환산
    depart_dt = T0 + timedelta(seconds=depart_s)
    fee_info = core.resolve_withdrawal_fee(src, asset, c["network"], official_fee=None,
                                           asset_usdt_price=asset_usdt_px, checked_kst=depart_dt,
                                           fallback_usdt=usdt_fee)
    fee = float(fee_info["fee_coin"])
    net = qty - fee
    if abs(fee - fnum(c["expected_fee_asset"])) > TOL:
        diffs.append(f"수수료 자산 수량 {fee} ≠ 기대 {c['expected_fee_asset']}")
    if qty < wd_min:
        diffs.append(f"요청 수량 {qty} < 최소 출금 {wd_min}")
    if net < dep_min:
        diffs.append(f"도착 수량 {net} < 최소 입금 {dep_min}")
    note = (f"v4 delta transfer · {fee_info.get('marker')} · 확인 {iso_kst(depart_dt)} · "
            f"출금 거래소 {src} · 코인 {asset} · 네트워크 {c['network']}")
    tx = b.transfer(src, dest, asset, net, fee, lock_min, depart_dt, note=note)
    tr = [t for t in b.state["transit"] if t["id"] == tx["id"]][0]
    steps.append({"n": 2, "op": "transfer", "at_s": depart_s, "src": src, "dest": dest, "asset": asset,
                  "quantity": qty, "fee_asset": fee, "fee_status": fee_info.get("marker"),
                  "fee_source": fee_info["source"], "fee_usdt_equiv": fee_info.get("fee_usdt_equiv"),
                  "asset_usdt_price": asset_usdt_px, "locked": tr["amount"], "lock_minutes": lock_min,
                  "eta_ms": tr["eta_ms"], "eta_s": (tr["eta_ms"] - base_ms) / 1000.0})
    if abs(tr["amount"] - fnum(c["expected_locked"])) > TOL:
        diffs.append(f"전송 잠금 {tr['amount']} ≠ 기대 {c['expected_locked']}")
    if int(tr["eta_ms"]) != base_ms + arrive_s * 1000:
        diffs.append(f"도착 예정 {tr['eta_ms']} ≠ 기대 {base_ms + arrive_s * 1000}")
    if abs(b.asset_balance(src, asset)) > TOL:
        diffs.append(f"출발 거래소 BTC 잔고 {b.asset_balance(src, asset)} ≠ 0")

    # 3) 조기 도착 시도 (t=902, eta 903 이전) → 잠금 유지·미도착
    early_dt = T0 + timedelta(seconds=early_s)
    early_rows = b.settle_transfers(early_dt)
    early_blocked = not early_rows
    locked_early = sum(t["amount"] for t in b.state["transit"])
    steps.append({"n": 3, "op": "settle_transfers_early", "at_s": early_s, "blocked": early_blocked,
                  "still_locked": locked_early, "dest_balance": b.asset_balance(dest, asset)})
    if not early_blocked:
        diffs.append(f"{early_s}초에 조기 도착 처리됐다(eta {arrive_s}초)")
    if abs(locked_early - fnum(c["expected_locked"])) > TOL:
        diffs.append(f"조기 시도 후 잠금 {locked_early} ≠ 기대 {c['expected_locked']}")
    if abs(b.asset_balance(dest, asset)) > TOL:
        diffs.append("도착 전인데 도착 거래소 BTC 잔고가 0이 아니다")

    # 4) 도착 (t=903)
    arrive_dt = T0 + timedelta(seconds=arrive_s)
    arr_rows = b.settle_transfers(arrive_dt)
    arrived = [r for r in arr_rows if r["id"] == tx["id"]]
    steps.append({"n": 4, "op": "settle_transfers_arrival", "at_s": arrive_s,
                  "arrived": bool(arrived), "amount": (arrived[0]["amount"] if arrived else None),
                  "transit_after": b.state["transit"]})
    if not arrived:
        diffs.append(f"{arrive_s}초에 도착하지 않았다")
    elif abs(arrived[0]["amount"] - fnum(c["expected_locked"])) > TOL:
        diffs.append(f"도착 수령량 {arrived[0]['amount']} ≠ 기대 {c['expected_locked']}")

    # 5) 빗썸에서 매도 (t=903): gross 1.99×110,000 = 218,900, 수수료 0.04% + 추가 0.05% = 197.01
    qs2 = QuoteBook()
    ams = ts_ms(arrive_dt)
    qs2.put(make_quote(dest, "KRW-BTC", "spot", [[sell_px * 1.001, depth]], [[sell_px, depth]],
                       ams, ams, seq=2))
    sell_row = b.spot_sell(dest, "KRW-BTC", net, qs2, arrive_dt, fx_info, is_entry=True, now_ms=ams,
                           reason="v4_delta_sell")
    sell_cost = sell_row["fee"] + sell_row["extra_cost"]
    dest_cash = b.asset_balance(dest, "KRW")
    steps.append({"n": 5, "op": "spot_sell", "at_s": arrive_s, "venue": dest, "qty": net,
                  "gross": sell_row["notional"], "fee": sell_row["fee"], "extra": sell_row["extra_cost"],
                  "cost": sell_cost, "destination_cash_krw": round(dest_cash, 6)})
    if abs(sell_row["notional"] - fnum(c["expected_sell_gross"])) > TOL:
        diffs.append(f"매도 gross {sell_row['notional']} ≠ 기대 {c['expected_sell_gross']}")
    if abs(sell_cost - fnum(c["expected_sell_cost"])) > TOL:
        diffs.append(f"매도 비용 {sell_cost} ≠ 기대 {c['expected_sell_cost']}")
    if abs(dest_cash - fnum(c["expected_destination_cash"])) > TOL:
        diffs.append(f"도착 거래소 KRW {dest_cash} ≠ 기대 {c['expected_destination_cash']}")

    total_cash = sum(b.asset_balance(v, "KRW") for v in core.VENUES)
    pnl = total_cash - initial
    if abs(total_cash - fnum(c["expected_final_cash_krw"])) > TOL:
        diffs.append(f"최종 KRW {total_cash} ≠ 기대 {c['expected_final_cash_krw']}")
    if abs(pnl - fnum(c["expected_pnl_krw"])) > TOL:
        diffs.append(f"손익 {pnl} ≠ 기대 {c['expected_pnl_krw']}")

    # 6) 공식 출금 수수료 0 우선 경로: official 0 → 수수료 0, 도착 2 BTC
    off_fee_info = core.resolve_withdrawal_fee(src, asset, c["network"],
                                               official_fee=fnum(c["official_zero_fee"]),
                                               asset_usdt_price=asset_usdt_px, checked_kst=depart_dt,
                                               fallback_usdt=usdt_fee)
    official_zero_net = qty - float(off_fee_info["fee_coin"])
    steps.append({"n": 6, "op": "resolve_withdrawal_fee_official", "official_fee": fnum(c["official_zero_fee"]),
                  "source": off_fee_info["source"], "marker": off_fee_info["marker"],
                  "net_if_official_zero": official_zero_net})
    if off_fee_info["source"] != "official" or off_fee_info["marker"] is not None:
        diffs.append("공식값 0 인데 공통 대체값으로 처리했다")
    if abs(official_zero_net - fnum(c["expected_net_if_official_zero"])) > TOL:
        diffs.append(f"공식 0 수수료 도착량 {official_zero_net} ≠ 기대 {c['expected_net_if_official_zero']}")

    if fee_info["source"] != "fallback_common" or fee_info["marker"] != core.WITHDRAWAL_FEE_FALLBACK_MARKER:
        diffs.append("공식 수치 확인 불가 경로인데 공통 대체값 표기(원장 문구)가 없다")

    expected = {k: fnum(c[k]) for k in ("qty", "expected_fee_asset", "expected_locked", "expected_source_cash",
                                         "expected_sell_gross", "expected_sell_cost", "expected_destination_cash",
                                         "expected_final_cash_krw", "expected_pnl_krw",
                                         "expected_net_if_official_zero")}
    expected.update({"official_zero_fee": fnum(c["official_zero_fee"]), "unavailable_usdt_fee": usdt_fee,
                     "asset_usdt_price": asset_usdt_px, "early_arrival_seconds": early_s,
                     "arrival_seconds": arrive_s})
    jene = {"fee": fee, "fee_status": fee_info.get("marker"), "locked": tr["amount"],
            "early_arrival_blocked": early_blocked, "arrival_seconds": (arrived[0]["eta_ms"] - base_ms) / 1000.0
            if arrived else None, "official_zero_net": official_zero_net,
            "final_cash_krw": round(total_cash, 6), "pnl_krw": round(pnl, 6)}
    notes = ["core.resolve_withdrawal_fee: 공식 출금 수수료 우선(공식 0 이면 0), 확인 불가 시 건당 2 USDT 상당액을 "
             "전송 시점 자산 USDT 시세(200)로 환산 → 2 / 200 = 0.01 BTC(원장 문구 '공식 수치 확인 불가·공통값 적용·"
             "확인 시각·출금 거래소·코인·네트워크' 포함)",
             f"core.Book.transfer(lock_minutes={lock_min}, fee=0.01, amount=1.99): 출발에서 2 BTC 차감, 잠금/도착 1.99, "
             "eta = 출발 + 900초 = 903초",
             "902초 settle_transfers → 미도착(잠금 유지·거래소에 잔고 없음, 평가 1회만), 903초 → 도착 1.99 BTC",
             "수수료율은 Jene 최종 표: 업비트 KRW 현물 0.05% · 빗썸 KRW 현물 0.04% + 공통 추가 0.05%"]
    return _mk_result(c["id"], "delta_v4", "transfer", expected, jene, diffs, notes, steps, _ledger_summary(b))


# ---------------------------------------------------------------------------
# 보완 3) v4-mmr-official-vs-2-5 — 공식 0.4% vs 미확인 2.5% 공통 대체값, 다음 날 09:00 적용 경계
# ---------------------------------------------------------------------------
def run_delta_mmr(c: dict, T0: datetime) -> dict:
    diffs: list[str] = []
    notes: list[str] = []
    steps: list[dict] = []

    entry, mark = fnum(c["entry"]), fnum(c["mark"])
    qty, margin, lev = fnum(c["qty"]), fnum(c["margin"]), fnum(c["leverage"])
    maxlev = fnum(c["max_leverage"])
    liq_fee_rate = fnum(c["liquidation_fee_rate"])
    off_mmr, deduction, fb_rate = fnum(c["official_mmr"]), fnum(c["official_deduction"]), fnum(c["fallback_rate"])
    notional_at_mark = qty * mark

    # 3-3 다음 날 09:00 KST 적용 경계 (공식값은 published_at 확인 → 다음 날 09:00 부터)
    r_before = core.resolve_mmr(off_mmr, c["published_at"], c["before_effective"], fallback_rate=fb_rate)
    r_after = core.resolve_mmr(off_mmr, c["published_at"], c["effective"], fallback_rate=fb_rate)
    steps.append({"n": 1, "op": "resolve_mmr", "published_at": c["published_at"],
                  "at": c["before_effective"], "rate": r_before["rate"], "source": r_before["source"],
                  "marker": r_before["marker"], "effective_kst": r_before["effective_kst"]})
    steps.append({"n": 2, "op": "resolve_mmr", "published_at": c["published_at"],
                  "at": c["effective"], "rate": r_after["rate"], "source": r_after["source"],
                  "marker": r_after["marker"], "effective_kst": r_after["effective_kst"]})
    if abs(r_before["rate"] - fnum(c["expected_rate_before"])) > 1e-12:
        diffs.append(f"적용 전 유지증거금률 {r_before['rate']} ≠ 기대 {c['expected_rate_before']}")
    if abs(r_after["rate"] - fnum(c["expected_rate_after"])) > 1e-12:
        diffs.append(f"적용 후 유지증거금률 {r_after['rate']} ≠ 기대 {c['expected_rate_after']}")
    if r_before["source"] != "fallback_common" or r_before["marker"] != core.MMR_FALLBACK_MARKER:
        diffs.append("적용 전 경로가 2.5% 공통 대체값(원장 표기 포함)이 아니다")
    if r_after["source"] != "official":
        diffs.append("다음 날 09:00 이후인데 공식값이 아니다")

    fx_info = _fx(1400.0)
    inst = v3run.INST
    base_ms = ts_ms(T0)

    def _margin_case(rate: float, tag: str) -> dict:
        b = Book(ledger=Ledger(None))
        b.deposit("okx", "USDT", 100.0, T0, reason="v4 delta margin")
        qs = QuoteBook()
        qs.put(make_quote("okx", inst, "swap", [[entry, 1000.0]], [[entry, 1000.0]], base_ms, base_ms, seq=1))
        spec = {"ct_val": 1.0, "lot_sz": 1.0, "min_sz": 0.0, "mmr": rate, "max_lever": maxlev,
                "lever_checked_ms": base_ms, "tier": "v4", "margin_mode": "isolated"}
        open_row = b.swap_open("okx", inst, "long", qty, lev, qs, T0, fx_info, spec=spec, now_ms=base_ms,
                               reason="v4_delta_margin")
        val = b.valuation({inst: mark}, fx_info)
        pd = val["positions"][0]
        equity = pd["margin_usdt"] + pd["upnl_usdt"] + pd["funding_usdt"]
        liq_rows = b.check_liquidation({f"okx:{inst}": mark}, T0 + timedelta(seconds=1), fx_info)
        trigger = bool(liq_rows)
        maint = core.maintenance_margin(notional_at_mark, rate, deduction)
        reserve = core.liquidation_reserve(notional_at_mark, liq_fee_rate)
        aud = finals_audit.audit_rows(b.ledger.rows)
        return {"tag": tag, "mmr_rate": rate, "marker": (core.MMR_FALLBACK_MARKER if tag == "fallback" else None),
                "notional_at_mark": notional_at_mark, "maintenance": maint, "reserve": reserve,
                "equity": equity, "trigger": trigger, "liquidation_price": open_row["liquidation_price"],
                "margin_usdt": open_row["margin_usdt"], "leverage": open_row["leverage"],
                "positions_after": len(b.state["positions"]), "audit_ok": aud["ok"],
                "ledger_rows": len(b.ledger.rows)}

    fb_case = _margin_case(float(r_before["rate"]), "fallback")
    off_case = _margin_case(float(r_after["rate"]), "official")
    steps.append({"n": 3, "op": "margin_case", **fb_case})
    steps.append({"n": 4, "op": "margin_case", **off_case})

    if abs(fb_case["maintenance"] - fnum(c["expected_fallback_maintenance"])) > TOL:
        diffs.append(f"대체값 유지증거금 {fb_case['maintenance']} ≠ 기대 {c['expected_fallback_maintenance']}")
    if abs(off_case["maintenance"] - fnum(c["expected_official_maintenance"])) > TOL:
        diffs.append(f"공식값 유지증거금 {off_case['maintenance']} ≠ 기대 {c['expected_official_maintenance']}")
    if abs(fb_case["reserve"] - fnum(c["expected_reserve"])) > TOL:
        diffs.append(f"청산 준비금 {fb_case['reserve']} ≠ 기대 {c['expected_reserve']}")
    if abs(fb_case["equity"] - fnum(c["expected_equity"])) > TOL:
        diffs.append(f"포지션 자본 {fb_case['equity']} ≠ 기대 {c['expected_equity']}")
    if abs(off_case["equity"] - fnum(c["expected_equity"])) > TOL:
        diffs.append(f"공식값 포지션 자본 {off_case['equity']} ≠ 기대 {c['expected_equity']}")
    if fb_case["trigger"] != bool(c["expected_fallback_trigger"]):
        diffs.append(f"2.5% 대체값 청산 판정 {fb_case['trigger']} ≠ 기대 {c['expected_fallback_trigger']}")
    if off_case["trigger"] != bool(c["expected_official_trigger"]):
        diffs.append(f"공식 0.4% 청산 판정 {off_case['trigger']} ≠ 기대 {c['expected_official_trigger']}")
    if abs(fb_case["margin_usdt"] - margin) > TOL:
        diffs.append(f"증거금 {fb_case['margin_usdt']} ≠ 사례 증거금 {margin}")

    expected = {k: fnum(c[k]) for k in ("entry", "mark", "qty", "margin", "leverage", "max_leverage",
                                         "liquidation_fee_rate", "official_mmr", "official_deduction",
                                         "fallback_rate", "expected_notional", "expected_fallback_maintenance",
                                         "expected_official_maintenance", "expected_reserve", "expected_equity",
                                         "expected_rate_before", "expected_rate_after")}
    expected.update({"expected_fallback_trigger": bool(c["expected_fallback_trigger"]),
                     "expected_official_trigger": bool(c["expected_official_trigger"]),
                     "published_at": c["published_at"], "before_effective": c["before_effective"],
                     "effective": c["effective"]})
    jene = {"notional_at_mark": notional_at_mark, "fallback_maintenance": fb_case["maintenance"],
            "official_maintenance": off_case["maintenance"], "reserve": fb_case["reserve"],
            "equity": fb_case["equity"], "fallback_trigger": fb_case["trigger"],
            "official_trigger": off_case["trigger"], "rate_before": r_before["rate"], "rate_after": r_after["rate"],
            "effective_kst": r_after["effective_kst"],
            "liquidation_price_fallback": fb_case["liquidation_price"],
            "liquidation_price_official": off_case["liquidation_price"]}
    notes = ["core.resolve_mmr: 공식값 우선, 공식값이 라운드 중 새로 확인되면 확인 시각의 다음 날 09:00 KST부터 "
             "적용(소급 없음). 2027-01-03 15:00 확인 → 2027-01-04 09:00 적용. 그 전에는 2.5% 공통 대체값"
             "('공식 수치 확인 불가·공통값 적용' 원장 표기)",
             "유지증거금 = 마크가격 명목가치 970 × rate (대체 2.5% → 24.25 / 공식 0.4% → 3.88, 공제액 0), "
             "청산 준비금 = 970 × 청산수수료율 0.0005 = 0.485",
             "core.Book.swap_open(OKX 격리, 증거금 50·20배) + valuation + check_liquidation(OKX 공식 격리 청산가): "
             "마크 97에서 자본 20 ≤ 유지증거금+준비금(24.735) → 2.5%는 강제청산 발동, 3.88+0.485=4.365 < 20 → "
             "공식 0.4%는 미발동",
             "사례는 거래소 기록 binance·시세 제공 okx(2-2 대체 시세 예외)지만, 정산·유지증거금·청산 조건은 시세 제공 "
             "거래소(OKX) 기준이다. Jene 실거래는 2-2 예외 미사용(OKX 단일)이며, 이 계산은 같은 OKX 격리 공식과 "
             "단계별 Book 으로 독립 검산했다(거래 수수료율은 청산 판정에 들어가지 않음)"]
    return _mk_result(c["id"], "delta_v4", "margin", expected, jene, diffs, notes, steps,
                      {"audit_ok": bool(fb_case["audit_ok"] and off_case["audit_ok"]),
                       "fallback_rows": fb_case["ledger_rows"], "official_rows": off_case["ledger_rows"]})


# ---------------------------------------------------------------------------
# 보완 4) v4-fx-final-selection — 체결·평가 환율 최종 분봉 결정
# ---------------------------------------------------------------------------
def _candle_rows(base_ms: int, offsets: list, rates: list) -> list[dict]:
    """offsets: 원래 분봉 종료(분 경계 bucket) 대비 분 오프셋. k=0 원래 봉(08:59~09:00), k=1 09:00~09:01 …
    k=-2 는 08:57~08:58. start = bucket + (k-1)*60초."""
    bucket = (int(base_ms) // 60_000) * 60_000
    out = []
    for off, rate in zip(offsets, rates):
        k = int(off)
        start_ms = bucket + (k - 1) * 60_000
        dt = datetime.fromtimestamp(start_ms / 1000.0, KST)
        out.append({"candle_date_time_kst": dt.strftime("%Y-%m-%dT%H:%M:%S"),
                    "trade_price": fnum(rate), "timestamp": start_ms})
    return out


def run_delta_fx_selection(c: dict, T0: datetime) -> dict:
    base_ms = ts_ms(T0)
    ref = (base_ms // 60_000) * 60_000
    amount = fnum(c["settlement_amount_usdt"])
    diffs: list[str] = []
    notes: list[str] = []
    scenarios_out: list[dict] = []

    for sc in c["scenarios"]:
        steps_out: list[dict] = []
        for i, st in enumerate(sc["steps"], 1):
            recv_ms = ref + int(st["receive_s"]) * 1000
            rows = _candle_rows(base_ms, st.get("offsets") or [], st.get("rates") or [])
            kind = st["kind"]
            info: dict = {"n": i, "kind": kind, "receive_s": st["receive_s"],
                          "offsets": st.get("offsets") or [], "rates": [fnum(r) for r in (st.get("rates") or [])]}
            if kind == "fx":
                # 매매 체결 환산: 원래 분봉 60초 유예 안에만. 뒤에 나온 분봉(k>=1)은 절대 쓰지 않는다.
                fx = finals_market.build_upbit_fx(rows, ref, recv_ms)
                get_status = None if fx is None else fx.get("fx_status")
                if fx is not None and fx.get("fx_status") == FX_FINAL:
                    sel, off, rate = "original", fx["fx_candle_offset_min"], fx["fx_krw"]
                else:
                    sel, off, rate = None, None, None
                info.update({"status": get_status, "selection": sel, "offset": off, "rate": rate,
                             "later_candles_ignored": True, "converted_krw": (amount * rate if rate is not None else None)})
                notes.append("매매 체결(원칙 3-4): 기준시각 +60초 안 원래 분봉만 사용. +61초 수신은 PENDING_HOLD 로 "
                             "확정 불가(후속 k=1 봉은 매매 환산 금지) → selection null, 이어서 앞선 분봉(prior) 사용")
            elif kind == "prior":
                fx = finals_market.build_prior_fx(rows, ref, recv_ms)
                if fx is None:
                    sel, off, rate = None, None, None
                else:
                    sel, off, rate = fx.get("fx_candle_slot"), fx["fx_candle_offset_min"], fx["fx_krw"]
                info.update({"selection": sel, "offset": off, "rate": rate,
                             "converted_krw": (amount * rate if rate is not None else None),
                             "source": None if fx is None else fx.get("fx_source"),
                             "no_deadline": True})
            elif kind == "fx_eval":
                fx = finals_market.build_eval_fx(rows, ref, recv_ms)
                if fx is None:
                    sel, off, rate = None, None, None
                else:
                    off, rate = fx["fx_candle_offset_min"], fx["fx_krw"]
                    sel = "original" if off == 0 else "successor"
                info.update({"selection": sel, "offset": off, "rate": rate,
                             "converted_krw": (amount * rate if rate is not None else None),
                             "slot": None if fx is None else fx.get("fx_candle_slot"),
                             "eval_exception_used": None if fx is None else fx.get("fx_eval_exception_used"),
                             "candidates": finals_market.describe_eval_fx_candidates(rows, ref, recv_ms)})
            else:
                diffs.append(f"{sc['name']} step {i}: 알 수 없는 kind {kind}")
                steps_out.append(info)
                continue

            exp_sel = st.get("expected_selection")
            exp_off = st.get("expected_offset")
            exp_rate = st.get("expected_rate")
            exp_krw = st.get("expected_krw")
            if sel != exp_sel:
                diffs.append(f"{sc['name']} step {i}: selection {sel} ≠ 기대 {exp_sel}")
            if exp_off is not None and (off is None or int(off) != int(exp_off)):
                diffs.append(f"{sc['name']} step {i}: offset {off} ≠ 기대 {exp_off}")
            if exp_rate is not None and (rate is None or abs(rate - fnum(exp_rate)) > TOL):
                diffs.append(f"{sc['name']} step {i}: rate {rate} ≠ 기대 {exp_rate}")
            if exp_krw is not None and (rate is None or abs(amount * rate - fnum(exp_krw)) > TOL):
                diffs.append(f"{sc['name']} step {i}: 환산 {None if rate is None else amount * rate} ≠ 기대 {exp_krw}")
            steps_out.append(info)
        scenarios_out.append({"name": sc["name"], "mode": sc["mode"], "steps": steps_out})

    notes.append("평가(원칙 3-4 · 2026-12-30 16:40 최종본 · v4 확정 해석): 원래 분봉(k=0)이 확정 전에 들어오면 "
                 "원래 분봉 우선(60초 이후라도 확정 전이고 기한 안이면 우선), 아니면 이어지는 1분봉 5개(k=1..5) "
                 "중 가장 빠른 완료 분봉, 다섯째 봉 종료+60초(기준 분 경계+360초)까지 모두 못 받으면 앞선 분봉")
    expected = {"settlement_amount_usdt": amount,
                "scenarios": [{"name": sc["name"], "steps": sc["steps"]} for sc in c["scenarios"]]}
    jene = {"settlement_amount_usdt": amount, "scenarios": scenarios_out}
    return _mk_result(c["id"], "delta_v4", "fx_selection", expected, jene, diffs, notes, scenarios_out, None)


# ---------------------------------------------------------------------------
# 보완 5) v4-mdd-pending-included — 잠정 평가금액 MDD 포함 (+ 07:30 순위 뒤집힘 보존)
# ---------------------------------------------------------------------------
def run_delta_mdd(c: dict, T0: datetime) -> dict:
    diffs: list[str] = []
    notes: list[str] = []
    steps: list[dict] = []

    rank = c["rank_case"]
    rank_res = v3run.run_mdd(rank, T0)
    steps.append({"n": 1, "op": "rank_case(daily-rank-flip)", "status": rank_res["status"],
                  "mdd": rank_res["jene"].get("mdd_with_0730"), "order": rank_res["jene"].get("order"),
                  "expected_order": rank["expected_order"]})
    if rank_res["status"] != "pass":
        diffs.append(f"07:30 포함 순위 사례 불일치: {rank_res['differences']}")

    pc = c["pending_case"]
    b = Book(ledger=Ledger(None))
    b.deposit("upbit", "NAV", 1.0, T0, reason="v4 pending MDD NAV 경로")
    state: dict = {}
    timeline: list[dict] = []
    base_ms = ts_ms(T0)
    for i, o in enumerate(pc["observations"], 1):
        t = T0 + timedelta(hours=float(o["offset_h"]))
        nav = fnum(o["nav_krw"])
        kind = {"start": "START", "hourly": "HOURLY", "end": "END"}.get(o["kind"], str(o["kind"]).upper())
        if o.get("fx") is None:
            # FX 미확정 → engine.provisional_fx (직전 FINAL 1400 자리값 · fx_status=PROVISIONAL)
            fx_info = finals_engine.provisional_fx(state, ts_ms(t), note="v4 pending observation")
            pending = True
        else:
            fx_info = _fx(fnum(o["fx"]), fx_ref_ms=ts_ms(t),
                          fx_candle_start_ms=(ts_ms(t) // 60_000) * 60_000 - 60_000,
                          fx_candle_end_ms=(ts_ms(t) // 60_000) * 60_000,
                          fx_candle_slot="primary", fx_candle_offset_min=0,
                          fx_eval_exception_used=False, fx_grace_ok=True)
            state["last_final_fx"] = {k: fx_info.get(k) for k in core.FX_META_KEYS}
            pending = False
        row = b.snapshot(kind, t, {"upbit:NAV": nav}, fx_info)
        timeline.append({"n": i, "offset_h": o["offset_h"], "kind": kind, "nav_krw": nav, "fx": o.get("fx"),
                         "fx_status": row.get("fx_status"), "fx_krw": row.get("fx_krw"),
                         "equity_krw": row.get("equity_krw"), "peak_equity_krw": row.get("peak_equity_krw"),
                         "drawdown_pct": row.get("drawdown_pct"), "mdd_pct": row.get("mdd_pct"),
                         "official_mdd_included": row.get("official_mdd_included"), "seq": row.get("seq"),
                         "pending": pending})
    mdd = abs(float(b.state["mdd_pct"]))
    pending_rows = [r for r in timeline if r["pending"]]
    pending_included = bool(pending_rows) and all(r["official_mdd_included"] is True and r["fx_status"] == FX_PROVISIONAL
                                                  for r in pending_rows)
    chain = list(b.state.get("mdd_chain") or [])
    chain_wo = [p for p in chain if p.get("fx_status") != FX_PROVISIONAL]
    _, _, mdd_wo = Book._mdd_walk(chain_wo)
    mdd_without_pending = abs(float(mdd_wo))
    aud = finals_audit.audit_rows(b.ledger.rows)
    steps.append({"n": 2, "op": "pending_case", "timeline": timeline, "mdd_pct": mdd,
                  "mdd_without_pending_pct": mdd_without_pending, "pending_included": pending_included,
                  "official_mdd_included_all": all(r.get("official_mdd_included") is True for r in timeline),
                  "final_peak_equity_krw": b.state.get("peak_equity_krw"), "audit_ok": aud["ok"]})

    if abs(mdd - fnum(pc["expected_mdd_pct"])) > 1e-6:
        diffs.append(f"잠정 포함 MDD {mdd}% ≠ 기대 {pc['expected_mdd_pct']}%")
    if pending_included != bool(pc["expected_pending_included"]):
        diffs.append(f"잠정 평가 MDD 포함 {pending_included} ≠ 기대 {pc['expected_pending_included']}")
    if abs(mdd_without_pending - 0.0) > 1e-9:
        diffs.append(f"잠정 제외 시 MDD {mdd_without_pending}% (기대 0%) — 포함 검증이 성립하지 않는다")
    if not aud["ok"]:
        diffs.append(f"원장 감사 실패: {aud['errors'][:3]}")

    expected = {"mdd_pct": fnum(pc["expected_mdd_pct"]), "pending_included": bool(pc["expected_pending_included"]),
                "rank_expected_order": rank["expected_order"],
                "rank_expected_mdd": {cp["name"]: fnum(cp["expected_mdd"]) for cp in rank["competitors"]}}
    jene = {"mdd_pct": round(mdd, 6), "pending_included": pending_included,
            "mdd_without_pending_pct": round(mdd_without_pending, 6),
            "rank_order": rank_res["jene"].get("order"), "rank_mdd": rank_res["jene"].get("mdd_with_0730"),
            "timeline": timeline, "audit_ok": aud["ok"]}
    notes = ["07:30 포함 순위 뒤집힘 사례(daily-rank-flip)는 v3 어댑터 run_mdd 로 재실행해 그대로 통과 확인",
             "pending_case: 1시간째 관측은 FX 미확정(null) → engine.provisional_fx(직전 FINAL 1400 자리값 · "
             "fx_status=PROVISIONAL)로 core.Book.snapshot(HOURLY) → 평가금액 4,900,000원이 순위용 MDD 사슬에 "
             "official_mdd_included=true 로 포함 → 고점 5,000,000 대비 2% 하락이 MDD 에 남는다",
             "같은 관측을 제외하면 MDD 0% — 잠정 평가를 MDD 에서 빼지 않음을 확인"]
    return _mk_result(c["id"], "delta_v4", "mdd", expected, jene, diffs, notes, steps,
                      {"audit_ok": aud["ok"], "snapshots": len(timeline), "mdd_chain": len(chain)})


# ---------------------------------------------------------------------------
# 실행
# ---------------------------------------------------------------------------
def run_all(fixture_path: Path, write: bool = True, delta_only: bool = False) -> dict:
    raw = fixture_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw.decode("utf-8"))
    T0 = to_kst(data["base_time"])
    initial = fnum(data.get("initial_cash_krw", "5000000"))
    fx_tol = fnum(data.get("final_krw_tolerance", "1"))

    cases: list[dict] = []
    if not delta_only:
        for c in data.get("retained_spot_cases", []):
            r = v3run.run_spot_case(c, T0, initial, fx_tol)
            r["group"] = "retained_v3_unchanged"
            r["theme"] = "retained_spot"
            cases.append(r)
        for c in data.get("retained_derivative_cases", []):
            op = c["op"]
            if op == "contracts":
                r = v3run.run_contract_floor(c, T0)
            elif op == "funding":
                r = v3run.run_funding(c, T0)
            elif op == "liquidation":
                r = v3run.run_forced_liquidation(c, T0)
            else:
                r = _mk_result(c["id"], "retained_v3_unchanged", "retained_derivative", {}, {}, [],
                               unsupported=[f"미지원 op {op}"])
            r["group"] = "retained_v3_unchanged"
            r["theme"] = "retained_derivative"
            cases.append(r)
        for c in data.get("retained_fx_cases", []):
            r = v3run.run_fx_case(c, T0)
            r["group"] = "retained_v3_unchanged"
            r["theme"] = "retained_fx"
            cases.append(r)

    for c in data.get("delta_cases", []):
        op = c["op"]
        if op == "fee_table":
            r = run_delta_fee_table(c)
        elif op == "transfer":
            r = run_delta_transfer(c, T0, initial)
        elif op == "margin":
            r = run_delta_mmr(c, T0)
        elif op == "fx_selection":
            r = run_delta_fx_selection(c, T0)
        elif op == "mdd":
            r = run_delta_mdd(c, T0)
        else:
            r = _mk_result(c["id"], "delta_v4", op, {}, {}, [], unsupported=[f"미지원 op {op}"])
        cases.append(r)

    delta = [r for r in cases if r["group"] == "delta_v4"]
    retained = [r for r in cases if r["group"] == "retained_v3_unchanged"]
    summary = {"total": len(cases),
               "pass": sum(1 for r in cases if r["status"] == "pass"),
               "fail": sum(1 for r in cases if r["status"] == "fail"),
               "unsupported": sum(1 for r in cases if r["status"] == "unsupported"),
               "delta_total": len(delta), "delta_pass": sum(1 for r in delta if r["status"] == "pass"),
               "retained_total": len(retained), "retained_pass": sum(1 for r in retained if r["status"] == "pass")}
    result = {
        "test_id": "AURORA-COMMON-20261230-v4-lean / JENE-INDEPENDENT",
        "status": "OFFICIAL_V4_FIXTURE_INDEPENDENT_RUN",
        "status_note": ("2026-12-30 16:40 최종 매매원칙(henry-2026-12-30-final-1640)을 반영한 공식 간소화 "
                        "공통시험 v4(고정 커밋 6134ca1a…, SHA256 17a8c85c…7b90)의 Jene 독립 실행 결과다. "
                        "기존 v3 13/13 결과와 파일(v3_lean_result.json SHA256 1193dcf6…a3f)은 변경하지 않았다. "
                        "보완 5묶음만 추가 제출하면 되며, 이 결과는 교차 확인·공식 합격 판정을 대신하지 않는다."),
        "generated_at_kst": iso_kst(datetime.now(KST)),
        "calculator": ("jene/finals core.Book·QuoteBook·Ledger + core.fee_rate_for/fee_amounts/resolve_withdrawal_fee/"
                       "resolve_mmr/maintenance_margin/liquidation_reserve + market.build_upbit_fx/build_eval_fx/"
                       "build_prior_fx + engine.provisional_fx + audit.audit_rows (독립 어댑터 run_v4_lean.py)"),
        "source": {"commit": FIXTURE_COMMIT, "fixture_url": FIXTURE_URL, "v4_doc_url": V4_DOC_URL,
                   "fixture_file": fixture_path.name, "fixture_bytes": len(raw), "sha256": sha,
                   "sha256_expected": EXPECTED_SHA256, "sha256_match": sha == EXPECTED_SHA256,
                   "version": data.get("version"), "rules_version": data.get("rules_version"),
                   "rules_url": data.get("rules_url"), "base_time": data.get("base_time"),
                   "initial_cash_krw": data.get("initial_cash_krw"),
                   "final_krw_tolerance": data.get("final_krw_tolerance"),
                   "baseline_v3_commit": (data.get("baseline") or {}).get("commit"),
                   "baseline_v3_sha256": (data.get("baseline") or {}).get("sha256")},
        "summary": summary,
        "delta_only": bool(delta_only),
        "sandbox": {"fees_core_FEE_RATES": dict(core.FEE_RATES), "fee_table": {"/".join(k): v for k, v in core.FEE_TABLE.items()},
                    "extra_rate": EXTRA_RATE, "withdrawal_fee_fallback_usdt": core.WITHDRAWAL_FEE_FALLBACK_USDT,
                    "mmr_fallback_rate": core.MMR_FALLBACK_RATE, "fx_grace_ms": FX_GRACE_MS,
                    "fx_eval_window_end_ms_example": fx_eval_window_end_ms(ts_ms(T0))},
        "code_changes_v4": [
            "core.py: v4 계산기 함수 추가 — FEE_TABLE(3-1 최종 표, 국내 4사+해외 6상품)·fee_rate_for·fee_amounts"
            "(해외 공식 요율이 표보다 높으면 공식 요율), resolve_withdrawal_fee(공식 우선·확인 불가 시 건당 2 USDT "
            "상당액 자산 환산·원장 문구), resolve_mmr(공식 우선·미확인 2.5%·새 공식값 다음 날 09:00 KST 적용), "
            "maintenance_margin·liquidation_reserve. FEE_RATES(실거래소 목록)는 그대로.",
            "engine.py: _ensure_okx_usdt 가 core.resolve_withdrawal_fee 로 출금 수수료를 결정(현재 공식값 0.0 USDT "
            "→ 동작 불변; config 값이 None 이면 2 USDT 공통 대체값 차감 + 원장 문구 기록). 전송 수량은 수수료 차감 후 도착량.",
            "market.py: 평가 환율 선택을 2026-12-30 16:40 최종 매매원칙 3-4(v4)에 맞춤 — 원래 분봉(k=0)은 확정 전 "
            "기한 안에 들어오면 우선(60초 이후라도), 아니면 이어지는 1분봉 5개 중 가장 빠른 완료 분봉, 다섯째 봉 "
            "종료+60초(기준 분 경계+360초)까지 허용(봉별 종료+60초 마감 폐지). 매매 체결 60초 규칙·뒤 분봉 금지는 불변.",
            "audit.py: 평가 분봉(fx_settlement FINAL) 수신 기한 검증을 봉별 종료+60초 → 평가 5분 기한(기준 분 경계+360초)으로 갱신.",
            "tests/test_fx_5min_eval.py: v4 확정 해석에 맞춰 60초+1ms 원래 분봉 우선 경계 시험 갱신 + "
            "tests/test_v4_final_rules.py 신규(v4 계산기·평가 선택·출금 폴백·MDD 잠정 포함 단위시험).",
        ],
        "adapter_notes": [
            "보완 5묶음은 모두 Jene의 실제 core/market/engine 함수를 호출해 계산했다(어댑터에서 기대값을 직접 만들지 않음).",
            "v4-fee-final-table: core.fee_amounts 로 7행(업비트·빗썸·코인원·디지털엑스·바이낸스 현물·OKX 선물·Gate 선물) 계산. "
            "국내는 최종 할인 요율, 해외는 표 요율과 official_rate 중 높은 쪽.",
            "v4-transfer-15m-fee: 업비트 BTC 매수 → core.resolve_withdrawal_fee(확인 불가 → 2 USDT / 200 = 0.01 BTC) → "
            "core.Book.transfer(15분 잠금) → 902초 미도착/903초 도착 → 빗썸 매도. 공식 출금 수수료 0 경로는 별도로 "
            "resolve_withdrawal_fee(official_fee=0) 로 확인(도착 2 BTC).",
            "v4-mmr-official-vs-2-5: core.resolve_mmr 로 다음 날 09:00 경계 확인 후, 2.5%·0.4% 각각 core.Book.swap_open"
            "(OKX 격리)·valuation·check_liquidation 으로 유지증거금·청산준비금·자본·청산 판정을 계산했다. "
            "사례의 거래소 binance·시세 okx(2-2 예외)는 Jene 실거래 미사용 경로이므로 OKX 격리 공식으로 같은 산식을 적용했다.",
            "v4-fx-final-selection: 체결은 market.build_upbit_fx(60초 유예), 평가는 market.build_eval_fx(v4 선택 규칙), "
            "앞선 분봉은 market.build_prior_fx 로 각각 계산했다.",
            "v4-mdd-pending-included: 순위 사례는 v3 run_mdd 재실행, 잠정 사례는 engine.provisional_fx + core.Book.snapshot "
            "으로 잠정 평가금액을 MDD 사슬에 포함시켜 검산했다.",
            "변경 없는 기존 10사례는 v3 어댑터(run_v3_lean, 고정 V3_FEE_RATES)로 재실행해 회귀 없음을 확인했다. "
            "그 10사례에서 실제 체결되는 거래소는 업비트·OKX 뿐이라 현재 수수료표(빗썸 0.04%)와 어긋나지 않는다.",
        ],
        "notes": data.get("notes"),
        "cases": cases,
    }
    if write:
        out = DEFAULT_OUT
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result["_written"] = str(out)
    return result


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    write = "--no-write" not in argv
    delta_only = "--delta-only" in argv
    fixture = DEFAULT_FIXTURE
    for i, a in enumerate(argv):
        if a == "--fixture" and i + 1 < len(argv):
            fixture = Path(argv[i + 1])
    res = run_all(fixture, write=write, delta_only=delta_only)
    s = res["summary"]
    print(f"[v4 공식 공통시험 독립 실행] SHA256 {res['source']['sha256']} (match={res['source']['sha256_match']})")
    for r in res["cases"]:
        mark = {"pass": "통과", "fail": "불일치", "unsupported": "미지원"}[r["status"]]
        print(f"{mark:4s} {r['id']:40s} [{r['group']}]")
        for d in r["differences"]:
            print("     -", d)
    print(f"요약: 전체 {s['pass']}/{s['total']} 통과 · 불일치 {s['fail']} · 미지원 {s['unsupported']} "
          f"(보완 {s['delta_pass']}/{s['delta_total']} · 기존 {s['retained_pass']}/{s['retained_total']})")
    if res.get("_written"):
        print("결과 파일:", res["_written"])
    return 0 if (s["fail"] == 0 and s["unsupported"] == 0 and res["source"]["sha256_match"]) else 1


if __name__ == "__main__":
    sys.exit(main())
