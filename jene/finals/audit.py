#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jene 본선 원장 감사기 (교차 감사·자체 검산용)

1) 해시 체인·감사 순번 연속성 검증 (core.Ledger.verify_rows)
2) 원장 줄만으로 모든 거래소 잔고·선물 포지션을 처음부터 다시 계산(replay)해,
   각 줄의 balances_after 와 대조 (허용 오차 0.01 단위 / 계약 1e-9)
3) 스냅샷 줄의 balances·marks·fx 만으로 평가금액을 다시 계산해 equity_krw 와 대조 (허용 오차 1원)
   → 고점·낙폭·MDD 사슬을 재계산해 drawdown_pct·mdd_pct 와 대조 (허용 오차 0.001%p)

순위용 MDD (주최자 확정 2026-12-30 00:16 KST, 매매원칙 6-5):
- 60초 유예를 넘겨 잠정 보류(PENDING_HOLD)된 평가금액과 잠정(PROVISIONAL) 스냅샷의 평가금액도
  순위용 MDD 사슬에 포함한다(official_mdd_included=true). 원장의 보류 표시(fx_status)는 그대로 두고,
  PENDING_HOLD 확정 뒤의 늦은 1분봉은 증빙으로만 쓰며 평가금액에 소급 적용하지 않는다.
- 평가의 5분 예외(주최자 확정 2026-12-30 11:06 KST, 매매원칙 3-4): 평가 스냅샷의 잠정 정산은 원래 분봉(offset 0)을
  60초 안에 못 받았을 때 이어지는 1분봉 5개(offset 1~5, 각 봉 종료 뒤 60초까지) 중 시간이 가장 빠른 분봉으로
  FINAL 가능(fx_candle_slot=eval_fallback·fx_candle_offset_min·fx_eval_exception_used). 매매 체결·펀딩·강제청산 줄에는
  이 예외·기준시각 이후 분봉이 절대 없어야 한다(audit이 검증).
- 앞선 분봉(주최자 확정 2026-12-30 12:51 KST, 매매원칙 3-4 재변경): 분봉이 없어도 보류(PENDING_HOLD)하지 않고
  업비트 기록의 '앞선 분봉'(원래 분봉보다 먼저 끝난 업비트 KRW-USDT 1분봉 중 가장 최근, 받는 기한 없음)으로 확정한다.
  fx_candle_slot=prior_upbit · fx_candle_offset_min <= -1 (= (봉 종료 - 기준 분 경계)/60000) · fx_prior_fallback_used=true ·
  fx_candle_end_ms <= 기준 분 경계 - 60000, fx_recv_ms 제한 없음. 매매 체결 줄에도 같은 앞선 분봉은 허용하되
  offset>0·eval_fallback·원래 분봉 종료 이후에 끝난 봉(뒤에 나온 분봉)은 계속 오류다. fx_prior_settled 로 목록 공개.
- 매매 체결 60초 유예 잠정 처리(2026-12-30 주최자 수정): 60초 유예 안에 원래 분봉이 아직 없으면 매매 체결·펀딩·
  강제청산 줄은 fx_status=PROVISIONAL · fx_candle_slot=placeholder · fx_prior_fallback_used=false · fx_hold_deadline_ms=
  fx_ref_ms+60000(60초 기한)으로 남고, 앞선 분봉으로 조기 확정하면 오류다. 매 회차 settle_fx_trade_holds 가 남기는
  fx_trade_settlement 줄로만 FINAL 확정한다 — 60초 유예 안 원래 분봉(primary·offset 0·fx_grace_ok=true·fx_recv_ms≤기한
  ·fx_settled_ms≤기한), 또는 60초 초과 뒤에만 업비트 기록의 앞선 분봉(prior_upbit·offset<0·fx_prior_fallback_used=true·
  fx_settled_ms>기한). 같은 target_seq 를 두 번 정산하면 확정 후 불변 위반 오류다. krw_adjustment(환율에 따른 원화 통계
  차액)도 검증한다. 결과에 fx_trade_settled·fx_trade_prior_settled·provisional_trades_unsettled 를 남긴다.
- 60초 안에 FINAL 정산된 잠정 스냅샷은 같은 평가 포인트의 금액이 확정 환율 값으로 바뀐다(새 포인트 아님).
- 보류·잠정 스냅샷은 held_snapshots(목록) · held_snapshot_count · pending_hold_count 로 투명 공개한다.

교차 감사 (매매원칙 5-2·5-3, 주최자 결정 2026-12-29 23:27 KST):
- 일일 순번 교차 감사 로테이션은 폐지 — 누적수익률이 하루 ±15%p 초과로 급등·급락할 때에만
  다른 참가자 한 명이 원장으로 평가금액을 다시 계산한다(config.json audit).
- 원장 공개·자기 원장 감사 금지·1,000만원 달성 시 검산·라운드 사이 하루 최종 검산은 유지한다.
  이 감사기가 그 재계산 도구다(로테이션 배정·호출은 대회 운영 절차).

실행:  python3 jene/finals/audit.py jene/finals/rounds/round1/ledger.jsonl
       python3 jene/finals/audit.py <ledger> --json
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from core import (Ledger, to_kst, ts_ms, snapshot_equity, snapshot_exit_cost, snap_valuation_kwargs,
                  FX_FINAL, FX_PROVISIONAL, FX_PENDING_HOLD,
                  FX_GRACE_MS, FX_EVAL_FALLBACK_CANDLES, FX_EVAL_POLICY, fx_eval_window_end_ms,
                  FX_EVAL_WINDOW_MS,
                  FX_PRIOR_SLOTS, FX_PLACEHOLDER_SLOT, FX_TRADE_SETTLEMENT, trade_fx_krw_exposure,
                  is_prior_fx)  # noqa: E402


def _bal(venues: dict, venue: str, asset: str) -> float:
    b = venues[venue]
    if asset == "KRW":
        return float(b["KRW"])
    if asset == "USDT":
        return float(b["USDT"])
    return float((b.get("coins") or {}).get(asset, 0.0))


def _add(venues: dict, venue: str, asset: str, delta: float) -> None:
    b = venues[venue]
    if asset == "KRW":
        b["KRW"] = float(b["KRW"]) + delta
    elif asset == "USDT":
        b["USDT"] = float(b["USDT"]) + delta
    else:
        b["coins"][asset] = float(b["coins"].get(asset, 0.0)) + delta
        if abs(b["coins"][asset]) < 1e-12:
            b["coins"].pop(asset, None)


def _empty_venues() -> dict:
    # v1.5: 코인원 KRW 현물(venue="coinone") 원장 replay 지원 — 기존 3개 거래소와 같은 잔고 구조다.
    return {v: {"KRW": 0.0, "USDT": 0.0, "coins": {}} for v in ("upbit", "bithumb", "okx", "coinone")}


def _snapshot_equity(balances: dict, marks: dict, fx: float, **kw) -> float:
    return snapshot_equity(balances, marks, fx, **kw)


def _mdd_walk(points: list[dict]) -> list[tuple[float, float, float]]:
    """순위용 MDD 사슬 — 모든 평가 포인트(FINAL·PROVISIONAL·PENDING_HOLD)를 시점 순서대로.
    포인트별 (그 시점까지의 고점, 현재 낙폭%, 그 시점까지의 MDD%) 목록을 돌려준다."""
    peak = 0.0
    mdd = 0.0
    out: list[tuple[float, float, float]] = []
    for p in points:
        eq = float(p.get("eq") or 0.0)
        peak = max(peak, eq)
        dd = (eq / peak - 1.0) * 100.0 if peak > 0 else 0.0
        mdd = min(mdd, dd)
        out.append((peak, dd, mdd))
    return out


def audit_rows(rows: list[dict], tol_krw: float = 1.0) -> dict:
    chain = Ledger.verify_rows(rows)
    errors = list(chain["errors"])
    venues = _empty_venues()
    positions: dict[str, dict] = {}
    transit: list[dict] = []
    n_checked_bal = 0
    n_snaps = 0
    official_snaps = 0
    provisional: dict[int, dict] = {}
    pending_hold: list[int] = []
    fx_settled: list[int] = []
    fx_prior_settled: list[int] = []   # 2026-12-30 12:51 KST: 앞선 분봉(업비트 기록)으로 FINAL 정산한 seq
    fx_trade_settled: list[int] = []          # 60초 유예 잠정 매매 체결 환산을 FINAL 정산한 매매 줄 seq
    fx_trade_prior_settled: list[int] = []    # 그 가운데 60초 초과 뒤 앞선 분봉으로 정산한 seq
    trade_holds: dict[int, dict] = {}         # 잠정(PROVISIONAL) 매매 체결·펀딩·강제청산 줄 (seq → row)
    missing_mark_snaps: list[dict] = []       # 2027-01-02: 호가 누락으로 확정 보류(PROVISIONAL_MARK_HOLD)된 스냅샷
    seen_funding_keys: set[str] = set()       # 펀딩 중복 정산 방지 키(FUNDING_BACKFILL 포함)
    held: dict[int, dict] = {}       # 잠정·보류 스냅샷 (순위용 MDD 포함 — 명시 공개용)
    mdd_chain: list[dict] = []       # 순위용 MDD 사슬: {"seq", "eq", "fx_status"}
    mdd_states: list[tuple[float, float, float]] = []
    peak = 0.0
    mdd = 0.0

    for r in rows:
        t = r.get("type")
        # 거래·펀딩·강제청산(매매 체결 환산)에는 평가의 5분 예외·기준시각 이후(뒤에 나온) 분봉을 절대 쓰지 않는다.
        # 2026-12-30 12:51 KST(매매원칙 3-4): 원래 분봉을 60초 안에 못 받으면 업비트 기록의 '앞선 분봉'
        # (원래 분봉보다 먼저 끝난 1분봉 중 가장 최근, offset<0 · slot=prior_upbit, 받는 기한 없음)은 허용한다.
        if t in ("trade", "funding", "liquidation"):
            # 2026-12-30 주최자 수정(매매 체결 60초 유예 잠정 처리):
            # - 60초 유예 안에 원래 분봉이 아직 없으면 매매는 계속하되 체결 줄은 fx_status=PROVISIONAL·
            #   fx_candle_slot=placeholder·fx_prior_fallback_used=false 로 남긴다(앞선 분봉으로 조기 확정 금지).
            # - 그 확정은 60초 유예 안 원래 분봉(primary · offset 0) 또는 60초 초과 뒤 앞선 분봉(prior_upbit ·
            #   offset<0)으로 append-only fx_trade_settlement 정산 줄에서만 남긴다.
            # 평가 5분 예외·기준시각 이후(뒤에 나온) 분봉은 계속 오류다.
            st_tr = r.get("fx_status") or FX_FINAL
            if r.get("fx_eval_exception_used") is True or r.get("fx_candle_slot") == "eval_fallback":
                errors.append(f"seq {r.get('seq')}: 매매 체결 환산에 평가 5분 예외(후속 분봉)를 썼다")
            off = r.get("fx_candle_offset_min")
            fx_end = r.get("fx_candle_end_ms")
            fx_ref = r.get("fx_ref_ms")
            slot = r.get("fx_candle_slot")
            if off is not None and int(off) > 0:
                errors.append(f"seq {r.get('seq')}: 매매 체결 환산에 offset {off} 분봉을 썼다")
            if off is not None and int(off) < 0:
                if slot not in FX_PRIOR_SLOTS or r.get("fx_prior_fallback_used") is not True:
                    errors.append(f"seq {r.get('seq')}: 앞선 분봉 slot/표시 없이 offset {off} 를 썼다")
                if fx_end is not None and fx_ref is not None:
                    bucket = (int(fx_ref) // 60_000) * 60_000
                    if int(fx_end) != bucket + int(off) * 60_000:
                        errors.append(f"seq {r.get('seq')}: 매매 앞선 분봉 종료시각 {fx_end} ≠ 기준 분 경계+offset 기대")
                    if int(fx_end) > bucket - 60_000:
                        errors.append(f"seq {r.get('seq')}: 매매 앞선 분봉 {fx_end} 가 원래 분봉보다 먼저 끝나지 않았다")
            if fx_end is not None and fx_ref is not None:
                bucket = (int(fx_ref) // 60_000) * 60_000
                if int(fx_end) > bucket:
                    errors.append(f"seq {r.get('seq')}: 매매 체결 환산에 기준시각 이후 완료된 분봉을 썼다")
            if st_tr == FX_PROVISIONAL:
                if slot != FX_PLACEHOLDER_SLOT:
                    errors.append(f"seq {r.get('seq')}: PROVISIONAL 매매 체결인데 fx_candle_slot {slot!r} 이 placeholder 가 아니다")
                if r.get("fx_prior_fallback_used") is True:
                    errors.append(f"seq {r.get('seq')}: PROVISIONAL 매매 체결인데 fx_prior_fallback_used=true 다(잠정 표시 아님)")
                if (fx_ref is None or r.get("fx_hold_deadline_ms") is None
                        or int(r.get("fx_hold_deadline_ms")) != int(fx_ref) + FX_GRACE_MS):
                    errors.append(f"seq {r.get('seq')}: PROVISIONAL 매매 체결의 60초 유예 기한(fx_hold_deadline_ms)이 기준시각 + 60초가 아니다")
                if fx_end is not None or r.get("fx_candle_start_ms") is not None:
                    errors.append(f"seq {r.get('seq')}: PROVISIONAL 매매 체결인데 분봉 시각을 확정 분봉처럼 적었다")
                if r.get("fx_grace_ok") is True:
                    errors.append(f"seq {r.get('seq')}: PROVISIONAL 매매 체결인데 fx_grace_ok=true 다")
                trade_holds[int(r.get("seq"))] = r
            elif st_tr == FX_FINAL:
                is_prior_tr = (slot in FX_PRIOR_SLOTS or r.get("fx_prior_fallback_used") is True
                               or (off is not None and int(off) < 0))
                if is_prior_tr:
                    # 60초 유예 안에 앞선 분봉으로 조기 확정 금지 — 앞선 분봉 확정은 60초 경과 뒤 정산 줄로만 남긴다.
                    errors.append(f"seq {r.get('seq')}: 매매 체결 줄이 60초 유예를 기다리지 않고 앞선 분봉으로 조기 확정됐다"
                                  f"(slot {slot!r}, offset {off}) — 확정은 fx_trade_settlement 정산 줄로 남겨야 한다")
                else:
                    if (fx_ref is not None and r.get("fx_recv_ms") is not None
                            and int(r["fx_recv_ms"]) > int(fx_ref) + FX_GRACE_MS):
                        errors.append(f"seq {r.get('seq')}: 매매 체결 환산을 60초 유예 밖 수신 분봉으로 확정했다")
                    if (fx_ref is not None and fx_end is not None
                            and int(fx_end) != (int(fx_ref) // 60_000) * 60_000 and r.get("fallback") is not True):
                        errors.append(f"seq {r.get('seq')}: 매매 체결 환산이 원래 분봉(기준 분 경계에 끝난 봉)이 아니다")
                    if slot not in (None, "primary") or (off is not None and int(off) != 0):
                        errors.append(f"seq {r.get('seq')}: 매매 체결 환산 slot/offset({slot!r}, {off}) 이 원래 분봉(primary, 0)이 아니다")
            else:
                errors.append(f"seq {r.get('seq')}: 알 수 없는 매매 체결 fx_status {st_tr}")
        bal_after = r.get("balances_after")
        if t == "deposit":
            _add(venues, r["venue"], r["asset"], float(r["amount"]))
        elif t == "trade":
            k = r.get("trade_kind")
            v = r["venue"]
            if k == "spot_buy":
                _add(venues, v, "KRW", -float(r["total_cost"]))
                _add(venues, v, r["coin"], float(r["qty"]))
            elif k == "spot_sell":
                _add(venues, v, r["coin"], -float(r["qty"]))
                _add(venues, v, "KRW", float(r["proceeds"]))
            elif k == "swap_open":
                key = f"{v}:{r['symbol']}"
                if r.get("margin_mode", "isolated") == "isolated":
                    _add(venues, v, "USDT", -(float(r["margin_usdt"]) + float(r["fee_usdt"]) + float(r["extra_usdt"])))
                    margin = float(r["margin_usdt"])
                else:
                    _add(venues, v, "USDT", -(float(r["fee_usdt"]) + float(r["extra_usdt"])))
                    margin = 0.0
                positions[key] = {"side": r["position_side"], "contracts": float(r["contracts"]),
                                  "ct_val": float(r["ct_val"]), "size_coin": float(r["qty"]),
                                  "entry_px_usdt": float(r["price"]), "margin_usdt": margin,
                                  "margin_mode": r.get("margin_mode", "isolated"), "funding_usdt": 0.0}
            elif k == "swap_close":
                key = f"{v}:{r['symbol']}"
                mm = positions.get(key, {}).get("margin_mode", "isolated")
                add = float(r.get("margin_release_usdt", 0.0)) + float(r["realized_usdt"]) if mm == "isolated" \
                    else float(r["realized_usdt"])
                _add(venues, v, "USDT", add)
                p = positions.get(key)
                if p is not None:
                    if r.get("closed"):
                        positions.pop(key, None)
                    else:
                        p["contracts"] = round(p["contracts"] - float(r["contracts"]), 12)
                        p["size_coin"] = round(p["size_coin"] - float(r["qty"]), 12)
                        p["margin_usdt"] = round(p["margin_usdt"] - float(r.get("margin_release_usdt", 0.0)), 12)
                        p["funding_usdt"] = round(p["funding_usdt"] - float(r.get("funding_part_usdt", 0.0)), 12)
            else:
                errors.append(f"seq {r.get('seq')}: 알 수 없는 trade_kind {k}")
        elif t == "funding":
            key = f"{r['venue']}:{r['symbol']}"
            dk = r.get("dedupe_key")
            if dk:
                if dk in seen_funding_keys:
                    errors.append(f"seq {r.get('seq')}: 펀딩 중복 정산 키 {dk} 가 이미 사용됐다")
                seen_funding_keys.add(dk)
            if r.get("funding_backfill") is True and r.get("funding_target") == "closed_portion":
                # 청산된 몫의 사후 펀딩 정산(FUNDING_BACKFILL) — OKX USDT 지갑에 직접 반영된다.
                _add(venues, r["venue"], "USDT", float(r["amount_usdt"]))
            elif key in positions:
                positions[key]["funding_usdt"] = float(positions[key]["funding_usdt"]) + float(r["amount_usdt"])
            elif r.get("funding_backfill") is True:
                _add(venues, r["venue"], "USDT", float(r["amount_usdt"]))
        elif t == "liquidation":
            key = f"{r['venue']}:{r['symbol']}"
            positions.pop(key, None)
            if float(r.get("returned_usdt") or 0.0) > 0:
                _add(venues, r["venue"], "USDT", float(r["returned_usdt"]))
        elif t == "transfer_out":
            _add(venues, r["from_venue"], r["asset"], -(float(r["amount"]) + float(r["fee"])))
            transit.append({"id": r["id"], "asset": r["asset"], "amount": float(r["amount"]), "to_venue": r["to_venue"]})
        elif t == "transfer_in":
            _add(venues, r["to_venue"], r["asset"], float(r["amount"]))
            transit = [x for x in transit if x["id"] != r["id"]]
        elif t == "snapshot":
            n_snaps += 1
            b = r.get("balances") or {}
            fx = float(r.get("fx_krw") or 0.0)
            vk = snap_valuation_kwargs(r)
            eq = _snapshot_equity(b, r.get("marks") or {}, fx, **vk)
            if abs(eq - float(r.get("equity_krw", 0.0))) > tol_krw:
                errors.append(f"seq {r.get('seq')}: 스냅샷 평가 재계산 {eq:.4f} ≠ 기록 {r.get('equity_krw')}")
            # 2027-01-02: 호가 누락 현물이 있으면 평가금액은 확정이 아니라 잠정 보류다(0원 확정 금지).
            if r.get("missing_marks"):
                if r.get("valuation_provisional") is not True or r.get("valuation_official") is not False:
                    errors.append(f"seq {r.get('seq')}: 호가 누락(missing_marks) 스냅샷인데 확정 보류 표시가 없다")
                for mm in r.get("missing_marks") or []:
                    lack = [k for k in ("venue", "coin", "qty", "ts_kst", "reason") if mm.get(k) is None]
                    if "last_mark" not in mm or "last_mark_ts_kst" not in mm:
                        lack.append("last_mark/last_mark_ts_kst")
                    elif (mm.get("last_mark") is None) != (mm.get("last_mark_ts_kst") is None):
                        lack.append("last_mark_ts_kst" if mm.get("last_mark") is not None else "last_mark")
                    if lack:
                        errors.append(f"seq {r.get('seq')}: missing_marks 보고 6항목 누락 {lack}")
                missing_mark_snaps.append({"seq": int(r.get("seq")), "snapshot_kind": r.get("snapshot_kind"),
                                           "valuation_status": r.get("valuation_status"),
                                           "missing_marks": r.get("missing_marks")})
            # 원칙 6-2: 청산비용 추정은 원화(현물 KRW · 선물 USDT×환율)이고, 순청산 스냅샷은 equity = 총평가 − 청산비용이다.
            if r.get("exit_cost_est_krw") is not None:
                exp_exit = snapshot_exit_cost(b, r.get("marks") or {}, fx,
                                              fee_rates=vk.get("fee_rates"), extra_rate=vk.get("extra_rate"),
                                              reference_marks=vk.get("reference_marks"))
                if abs(exp_exit - float(r.get("exit_cost_est_krw") or 0.0)) > tol_krw:
                    errors.append(f"seq {r.get('seq')}: 청산비용 추정 재계산 {exp_exit:.4f} ≠ 기록 {r.get('exit_cost_est_krw')}")
                if vk.get("basis") == "net_liquidation":
                    gross = _snapshot_equity(b, r.get("marks") or {}, fx, basis="mark_to_market",
                                             fee_rates=vk.get("fee_rates"), extra_rate=vk.get("extra_rate"),
                                             reference_marks=vk.get("reference_marks"))
                    if abs((gross - exp_exit) - eq) > tol_krw:
                        errors.append(f"seq {r.get('seq')}: 순청산 평가 {eq:.4f} ≠ 총평가 {gross:.4f} − 청산비용 {exp_exit:.4f}")
                    if r.get("gross_equity_krw") is not None and abs(gross - float(r.get("gross_equity_krw"))) > tol_krw:
                        errors.append(f"seq {r.get('seq')}: 총평가 재계산 {gross:.4f} ≠ 기록 {r.get('gross_equity_krw')}")
            st = r.get("fx_status") or FX_FINAL
            if st not in (FX_FINAL, FX_PROVISIONAL, FX_PENDING_HOLD):
                errors.append(f"seq {r.get('seq')}: 알 수 없는 fx_status {st}")
            # 주최자 확정(2026-12-30 00:16 KST, 6-5): 잠정(PROVISIONAL)·보류(PENDING_HOLD) 평가금액도
            # 순위용 MDD 사슬에 포함한다. 원장의 보류 표시(fx_status)는 그대로 유지된다.
            if r.get("official_mdd_included") is not True:
                errors.append(f"seq {r.get('seq')}: {st} 스냅샷인데 official_mdd_included=true 가 아니다")
            mdd_chain.append({"seq": int(r.get("seq")), "eq": eq, "fx_status": st})
            mdd_states = _mdd_walk(mdd_chain)
            peak, dd, mdd = mdd_states[-1]
            if abs(peak - float(r.get("peak_equity_krw", peak))) > tol_krw:
                errors.append(f"seq {r.get('seq')}: 고점 재계산 {peak:.4f} ≠ 기록 {r.get('peak_equity_krw')}")
            if abs(dd - float(r.get("drawdown_pct", 0.0))) > 0.001:
                errors.append(f"seq {r.get('seq')}: 낙폭 재계산 {dd:.4f}% ≠ 기록 {r.get('drawdown_pct')}%")
            if abs(mdd - float(r.get("mdd_pct", 0.0))) > 0.001:
                errors.append(f"seq {r.get('seq')}: MDD 재계산 {mdd:.4f}% ≠ 기록 {r.get('mdd_pct')}%")
            official_snaps += 1
            if st != FX_FINAL:
                provisional[int(r.get("seq"))] = r
                held[int(r.get("seq"))] = {
                    "seq": int(r.get("seq")), "snapshot_kind": r.get("snapshot_kind"),
                    "scheduled_kst": r.get("scheduled_kst"), "ts_kst": r.get("ts_kst"),
                    "fx_status": st, "fx_ref_ms": r.get("fx_ref_ms"),
                    "equity_krw": r.get("equity_krw"),
                    "official_mdd_included": True, "settlement": None}
            continue
        elif t == "fx_settlement":
            # 잠정 스냅샷의 환율 정산 줄 (append-only). 대상 스냅샷은 고치지 않고 여기서 다시 검증한다.
            tsq = int(r.get("target_seq", -1))
            tgt = provisional.pop(tsq, None)
            if tgt is None:
                errors.append(f"seq {r.get('seq')}: fx_settlement 대상 seq {tsq} 가 잠정 스냅샷이 아니다")
                continue
            st = r.get("fx_status")
            ref_ms = r.get("fx_ref_ms")
            if tgt.get("fx_ref_ms") is not None and ref_ms is not None and int(ref_ms) != int(tgt.get("fx_ref_ms")):
                errors.append(f"seq {r.get('seq')}: fx_settlement 기준시각 {ref_ms} ≠ 잠정 스냅샷 기준시각 {tgt.get('fx_ref_ms')}")
            idx = next((i for i, p in enumerate(mdd_chain) if p["seq"] == tsq), None)
            if idx is None:
                errors.append(f"seq {r.get('seq')}: fx_settlement 대상 seq {tsq} 가 순위용 MDD 사슬에 없다")
                continue
            if st == FX_FINAL:
                if r.get("official_mdd_included") is not True:
                    errors.append(f"seq {r.get('seq')}: FINAL 정산인데 official_mdd_included=true 가 아니다")
                off = r.get("fx_candle_offset_min")
                slot = r.get("fx_candle_slot")
                is_eval_fb = (r.get("fx_eval_exception_used") is True or slot == "eval_fallback"
                              or (off is not None and int(off) > 0))
                is_prior = (not is_eval_fb) and (is_prior_fx(r) or slot in FX_PRIOR_SLOTS
                                                or (off is not None and int(off) < 0))
                # 2026-12-30 12:51 KST: 앞선 분봉은 받는 기한이 없어 fx_grace_ok(60초 유예)을 요구하지 않는다.
                if not is_prior and r.get("fx_grace_ok") is not True:
                    errors.append(f"seq {r.get('seq')}: FINAL 정산인데 fx_grace_ok=true 가 아니다")
                if is_eval_fb:
                    # 2026-12-30 16:40 최종 매매원칙 3-4 (v4): 이어지는 1분봉 5개(k=1~5)는 끝난 뒤부터
                    # 다섯 번째 봉 종료 + 60초(기준 분 경계 + 360초)까지 수신할 수 있다(봉별 종료+60초 마감 아님).
                    if off is None or not (1 <= int(off) <= FX_EVAL_FALLBACK_CANDLES):
                        errors.append(f"seq {r.get('seq')}: 평가 5분 예외인데 offset {off} 가 1~{FX_EVAL_FALLBACK_CANDLES} 밖이다")
                    elif slot != "eval_fallback" or r.get("fx_eval_exception_used") is not True:
                        errors.append(f"seq {r.get('seq')}: 평가 5분 예외 분봉인데 slot/eval_exception 표시가 맞지 않는다")
                    else:
                        bucket = (int(ref_ms) // 60_000) * 60_000 if ref_ms is not None else None
                        want_end = bucket + int(off) * 60_000 if bucket is not None else None
                        if want_end is not None and r.get("fx_candle_end_ms") is not None and int(r["fx_candle_end_ms"]) != want_end:
                            errors.append(f"seq {r.get('seq')}: 평가 예외 분봉 종료시각 {r.get('fx_candle_end_ms')} ≠ 기대 {want_end}")
                        recv = r.get("fx_recv_ms"); cend = r.get("fx_candle_end_ms")
                        if recv is not None and cend is not None:
                            if int(recv) < int(cend):
                                errors.append(f"seq {r.get('seq')}: 끝나지 않은 분봉을 평가 정산에 썼다")
                            if ref_ms is not None and int(recv) > fx_eval_window_end_ms(int(ref_ms)):
                                errors.append(f"seq {r.get('seq')}: 평가 5분 기한(기준 분 경계 + {FX_EVAL_WINDOW_MS // 1000}초) 초과 수신을 FINAL 로 정산했다")
                elif is_prior:
                    # 2026-12-30 12:51 KST: 원래 분봉·이어지는 5개 모두 못 받아 업비트 기록의 앞선 분봉으로 확정.
                    # 받는 기한이 없으므로 fx_recv_ms 에 60초 제한을 두지 않는다. 대신 원래 분봉보다 먼저 끝난
                    # 업비트 KRW-USDT 1분봉(offset = (봉 종료 - 기준 분 경계)/60000 <= -1)인지 검증한다.
                    if r.get("fx_prior_fallback_used") is not True:
                        errors.append(f"seq {r.get('seq')}: 앞선 분봉 정산인데 fx_prior_fallback_used=true 가 아니다")
                    if r.get("fx_eval_exception_used") is True:
                        errors.append(f"seq {r.get('seq')}: 앞선 분봉 정산에 fx_eval_exception_used=true 가 붙었다")
                    if slot == "prior_upbit" or (off is not None and int(off) < 0):
                        if slot != "prior_upbit":
                            errors.append(f"seq {r.get('seq')}: 앞선 분봉 slot {slot!r} 이 prior_upbit 가 아니다")
                        if off is None or int(off) > -1:
                            errors.append(f"seq {r.get('seq')}: 앞선 분봉 offset {off} 가 음수(-1 이하)가 아니다")
                        elif ref_ms is not None and r.get("fx_candle_end_ms") is not None:
                            bucket = (int(ref_ms) // 60_000) * 60_000
                            want_end = bucket + int(off) * 60_000
                            if int(r["fx_candle_end_ms"]) != want_end:
                                errors.append(f"seq {r.get('seq')}: 앞선 분봉 종료시각 {r.get('fx_candle_end_ms')} ≠ 기대 {want_end}")
                            if int(r["fx_candle_end_ms"]) > bucket - 60_000:
                                errors.append(f"seq {r.get('seq')}: 앞선 분봉이 원래 분봉보다 먼저 끝나지 않았다")
                            recv = r.get("fx_recv_ms")
                            if recv is not None and int(recv) < int(r["fx_candle_end_ms"]):
                                errors.append(f"seq {r.get('seq')}: 끝나지 않은 앞선 분봉을 평가 정산에 썼다")
                    else:
                        # 업비트 장애 증빙 시 빗썸 폴백(기존 규칙)
                        if slot not in FX_PRIOR_SLOTS:
                            errors.append(f"seq {r.get('seq')}: 앞선 분봉 정산 slot {slot!r} 을 알 수 없다")
                        if not r.get("fallback") and (r.get("fx_evidence") or {}).get("api") != "bithumb /public/ticker/USDT_KRW":
                            errors.append(f"seq {r.get('seq')}: 앞선 분봉 정산인데 업비트 기록·빗썸 장애 증빙이 없다")
                    fx_prior_settled.append(tsq)
                else:
                    # 2026-12-30 16:40 최종 매매원칙 3-4 (v4): 원래 분봉(k=0)은 확정 전에 들어오면 우선하므로
                    # 평가 5분 기한(기준 분 경계 + 360초) 안 수신이면 FINAL 정산으로 본다(60초 초과라도 허용).
                    if (ref_ms is not None and r.get("fx_recv_ms") is not None
                            and int(r["fx_recv_ms"]) > fx_eval_window_end_ms(int(ref_ms))):
                        errors.append(f"seq {r.get('seq')}: 평가 5분 기한(기준 분 경계 + {FX_EVAL_WINDOW_MS // 1000}초) 초과 수신을 FINAL 로 정산했다")
                    if r.get("fx_candle_end_ms") is not None and ref_ms is not None and int(r["fx_candle_end_ms"]) > int(ref_ms):
                        errors.append(f"seq {r.get('seq')}: 기준시각 이후에 끝난 분봉을 정산에 썼다")
                    off0 = r.get("fx_candle_offset_min")
                    if off0 is not None and int(off0) != 0:
                        errors.append(f"seq {r.get('seq')}: 원래 분봉 정산인데 offset {off0} 이다")
                fx = float(r.get("fx_krw") or 0.0)
                eq = _snapshot_equity(tgt.get("balances") or {}, tgt.get("marks") or {}, fx,
                                      **snap_valuation_kwargs(tgt))
                if abs(eq - float(r.get("equity_krw", 0.0))) > tol_krw:
                    errors.append(f"seq {r.get('seq')}: 정산 평가 재계산 {eq:.4f} ≠ 기록 {r.get('equity_krw')}")
                # 잠정 포인트의 평가금액을 확정 환율 값으로 바꿔 사슬을 다시 계산한다(같은 시점, 새 포인트 아님).
                mdd_chain[idx]["eq"] = eq
                mdd_chain[idx]["fx_status"] = FX_FINAL
                mdd_states = _mdd_walk(mdd_chain)
                peak, dd, mdd = mdd_states[idx]
                if abs(peak - float(r.get("peak_equity_krw", peak))) > tol_krw:
                    errors.append(f"seq {r.get('seq')}: 정산 고점 재계산 {peak:.4f} ≠ 기록 {r.get('peak_equity_krw')}")
                if abs(dd - float(r.get("drawdown_pct", 0.0))) > 0.001:
                    errors.append(f"seq {r.get('seq')}: 정산 낙폭 재계산 {dd:.4f}% ≠ 기록 {r.get('drawdown_pct')}%")
                if abs(mdd - float(r.get("mdd_pct", 0.0))) > 0.001:
                    errors.append(f"seq {r.get('seq')}: 정산 MDD 재계산 {mdd:.4f}% ≠ 기록 {r.get('mdd_pct')}%")
                fx_settled.append(tsq)
                if tsq in held:
                    held[tsq]["settlement"] = {"seq": int(r.get("seq")), "fx_status": FX_FINAL,
                                               "official_mdd_included": True,
                                               "fx_candle_slot": slot, "fx_candle_offset_min": off,
                                               "fx_eval_exception_used": bool(r.get("fx_eval_exception_used") or False),
                                               "fx_krw": r.get("fx_krw"),
                                               "fx_candle_end_ms": r.get("fx_candle_end_ms")}
                    held[tsq]["settled_equity_krw"] = round(eq, 6)
            elif st == FX_PENDING_HOLD:
                if r.get("official_mdd_included") is not True:
                    errors.append(f"seq {r.get('seq')}: PENDING_HOLD 정산인데 official_mdd_included=true 가 아니다")
                if r.get("fx_grace_ok") is True:
                    errors.append(f"seq {r.get('seq')}: PENDING_HOLD 정산인데 fx_grace_ok=true 가 아니다")
                if ref_ms is not None and r.get("fx_recv_ms") is not None and int(r["fx_recv_ms"]) <= int(ref_ms) + FX_GRACE_MS:
                    errors.append(f"seq {r.get('seq')}: 유예 {FX_GRACE_MS // 1000}초 안 수신인데 PENDING_HOLD 로 닫았다")
                if r.get("fx_eval_policy") == FX_EVAL_POLICY and ref_ms is not None and r.get("ts_kst"):
                    deadline = int(r.get("fx_hold_deadline_ms") or fx_eval_window_end_ms(ref_ms))
                    # ts_kst는 초 단위 표기라 기한 정각(예: 09:06:00.xxx)은 허용, 그보다 이른 초만 오류로 본다.
                    if ts_ms(r["ts_kst"]) < deadline:
                        errors.append(f"seq {r.get('seq')}: 평가 5분 예외 기한({deadline}ms) 전인데 PENDING_HOLD 로 닫았다")
                # 잠정 보류: 늦은 분봉은 증빙으로만. 평가금액은 잠정 스냅샷의 값(그 줄의 자리값 환율)을
                # 그대로 순위용 MDD에 포함한다(소급 적용 없음 — 정산 줄의 fx_krw를 평가에 쓰지 않는다).
                eq = _snapshot_equity(tgt.get("balances") or {}, tgt.get("marks") or {},
                                      float(tgt.get("fx_krw") or 0.0), **snap_valuation_kwargs(tgt))
                if abs(eq - float(tgt.get("equity_krw", 0.0))) > tol_krw:
                    errors.append(f"seq {r.get('seq')}: 보류 평가금액 재계산 {eq:.4f} ≠ 잠정 스냅샷 {tgt.get('equity_krw')}")
                if r.get("equity_krw") is not None and abs(eq - float(r.get("equity_krw", 0.0))) > tol_krw:
                    errors.append(f"seq {r.get('seq')}: PENDING_HOLD 평가금액 {r.get('equity_krw')} ≠ 잠정 스냅샷 평가금액 {eq:.4f}")
                mdd_chain[idx]["fx_status"] = FX_PENDING_HOLD   # 금액은 유지 — 늦은 분봉 소급 적용 없음
                mdd_states = _mdd_walk(mdd_chain)
                peak, dd, mdd = mdd_states[idx]
                if r.get("peak_equity_krw") is not None and abs(peak - float(r["peak_equity_krw"])) > tol_krw:
                    errors.append(f"seq {r.get('seq')}: 보류 고점 재계산 {peak:.4f} ≠ 기록 {r.get('peak_equity_krw')}")
                if r.get("drawdown_pct") is not None and abs(dd - float(r["drawdown_pct"])) > 0.001:
                    errors.append(f"seq {r.get('seq')}: 보류 낙폭 재계산 {dd:.4f}% ≠ 기록 {r.get('drawdown_pct')}%")
                if r.get("mdd_pct") is not None and abs(mdd - float(r["mdd_pct"])) > 0.001:
                    errors.append(f"seq {r.get('seq')}: 보류 MDD 재계산 {mdd:.4f}% ≠ 기록 {r.get('mdd_pct')}%")
                pending_hold.append(tsq)
                if tsq in held:
                    held[tsq]["settlement"] = {"seq": int(r.get("seq")), "fx_status": st,
                                               "official_mdd_included": True}
            else:
                errors.append(f"seq {r.get('seq')}: 알 수 없는 fx_settlement 상태 {st}")
            continue
        elif t == FX_TRADE_SETTLEMENT:
            # 잠정(PROVISIONAL) 매매 체결·펀딩·강제청산 환산의 append-only FINAL 정산 줄.
            # - 60초 유예 안 원래 분봉(primary · offset 0 · fx_grace_ok=true · fx_recv_ms ≤ 기한): FINAL
            # - 60초 초과 뒤에만 업비트 기록의 앞선 분봉(prior_upbit · offset<0 · fx_prior_fallback_used=true): FINAL
            # - 뒤 분봉(k>=1)·평가 5분 예외는 계속 오류. 확정 후 불변(같은 target_seq 두 번 정산 금지).
            tsq = int(r.get("target_seq", -1))
            tgt = trade_holds.pop(tsq, None)
            if tgt is None:
                if tsq in fx_trade_settled:
                    errors.append(f"seq {r.get('seq')}: 이미 FINAL 확정된 매매 체결 seq {tsq} 를 다시 정산했다(확정 후 불변 위반)")
                else:
                    errors.append(f"seq {r.get('seq')}: fx_trade_settlement 대상 seq {tsq} 가 잠정(PROVISIONAL) 매매 체결이 아니다")
                continue
            st = r.get("fx_status")
            if st != FX_FINAL:
                errors.append(f"seq {r.get('seq')}: fx_trade_settlement 는 FINAL 만 허용한다 ({st})")
            ref_ms = r.get("fx_ref_ms")
            if tgt.get("fx_ref_ms") is not None and ref_ms is not None and int(ref_ms) != int(tgt.get("fx_ref_ms")):
                errors.append(f"seq {r.get('seq')}: 매매 정산 기준시각 {ref_ms} ≠ 잠정 체결 줄 기준시각 {tgt.get('fx_ref_ms')}")
            deadline = None
            if ref_ms is not None:
                deadline = int(tgt.get("fx_hold_deadline_ms") or (int(ref_ms) + FX_GRACE_MS))
                if r.get("fx_grace_deadline_ms") is not None and int(r["fx_grace_deadline_ms"]) != int(ref_ms) + FX_GRACE_MS:
                    errors.append(f"seq {r.get('seq')}: 매매 정산 60초 유예 기한 {r.get('fx_grace_deadline_ms')} ≠ 기준시각 + 60000")
                if int(deadline) != int(ref_ms) + FX_GRACE_MS:
                    errors.append(f"seq {r.get('seq')}: 대상 잠정 체결 줄의 60초 유예 기한 {deadline} ≠ 기준시각 + 60000")
            settled_ms = r.get("fx_settled_ms")
            if settled_ms is None and r.get("ts_kst"):
                settled_ms = ts_ms(r["ts_kst"])
            off = r.get("fx_candle_offset_min")
            slot = r.get("fx_candle_slot")
            if r.get("fx_eval_exception_used") is True or slot == "eval_fallback":
                errors.append(f"seq {r.get('seq')}: 매매 체결 정산에 평가 5분 예외(후속 분봉)를 썼다")
            if off is not None and int(off) > 0:
                errors.append(f"seq {r.get('seq')}: 매매 체결 정산에 offset {off} 분봉(뒤에 나온 분봉)을 썼다")
            is_eval_fb = (r.get("fx_eval_exception_used") is True or slot == "eval_fallback"
                          or (off is not None and int(off) > 0))
            is_prior = (not is_eval_fb) and (is_prior_fx(r) or slot in FX_PRIOR_SLOTS
                                            or (off is not None and int(off) < 0))
            if is_prior:
                # 60초 유예가 끝난 뒤에만 앞선 분봉으로 확정할 수 있다(60초 유예 중 확정 금지).
                if settled_ms is not None and deadline is not None and int(settled_ms) <= int(deadline):
                    errors.append(f"seq {r.get('seq')}: 60초 유예가 끝나기 전(fx_settled_ms {settled_ms} ≤ 기한 {deadline})에 앞선 분봉으로 확정했다")
                if r.get("fx_prior_fallback_used") is not True:
                    errors.append(f"seq {r.get('seq')}: 앞선 분봉 매매 정산인데 fx_prior_fallback_used=true 가 아니다")
                if slot == "prior_upbit" or (off is not None and int(off) < 0):
                    if slot != "prior_upbit":
                        errors.append(f"seq {r.get('seq')}: 앞선 분봉 매매 정산 slot {slot!r} 이 prior_upbit 가 아니다")
                    if off is None or int(off) > -1:
                        errors.append(f"seq {r.get('seq')}: 앞선 분봉 매매 정산 offset {off} 가 음수(-1 이하)가 아니다")
                    elif ref_ms is not None and r.get("fx_candle_end_ms") is not None:
                        bucket = (int(ref_ms) // 60_000) * 60_000
                        want_end = bucket + int(off) * 60_000
                        if int(r["fx_candle_end_ms"]) != want_end:
                            errors.append(f"seq {r.get('seq')}: 앞선 분봉 종료시각 {r.get('fx_candle_end_ms')} ≠ 기대 {want_end}")
                        if int(r["fx_candle_end_ms"]) > bucket - 60_000:
                            errors.append(f"seq {r.get('seq')}: 매매 앞선 분봉이 원래 분봉보다 먼저 끝나지 않았다")
                        recv = r.get("fx_recv_ms")
                        if recv is not None and int(recv) < int(r["fx_candle_end_ms"]):
                            errors.append(f"seq {r.get('seq')}: 끝나지 않은 앞선 분봉을 매매 정산에 썼다")
                else:
                    # 업비트 장애 증빙 시 빗썸 폴백(기존 규칙)
                    if slot not in FX_PRIOR_SLOTS:
                        errors.append(f"seq {r.get('seq')}: 앞선 분봉 매매 정산 slot {slot!r} 을 알 수 없다")
                    if not r.get("fallback") and (r.get("fx_evidence") or {}).get("api") != "bithumb /public/ticker/USDT_KRW":
                        errors.append(f"seq {r.get('seq')}: 앞선 분봉 매매 정산인데 업비트 기록·빗썸 장애 증빙이 없다")
                fx_trade_prior_settled.append(tsq)
            elif not is_eval_fb:
                # 원래 분봉(primary · offset 0)으로 정산 — 60초 유예 안 수신만
                if slot not in (None, "primary") or (off is not None and int(off) != 0):
                    errors.append(f"seq {r.get('seq')}: 원래 분봉 매매 정산인데 slot/offset({slot!r}, {off}) 이 primary/0 이 아니다")
                if r.get("fx_grace_ok") is not True:
                    errors.append(f"seq {r.get('seq')}: 원래 분봉 매매 정산인데 fx_grace_ok=true 가 아니다")
                if ref_ms is not None:
                    recv = r.get("fx_recv_ms")
                    if recv is not None and (int(recv) > int(ref_ms) + FX_GRACE_MS or int(recv) < int(ref_ms)):
                        errors.append(f"seq {r.get('seq')}: 원래 분봉 매매 정산 수신시각 {recv} 이 기준시각 + 60초 밖이다")
                    if settled_ms is not None and deadline is not None and int(settled_ms) > int(deadline):
                        errors.append(f"seq {r.get('seq')}: 60초 유예 기한이 지난 뒤(fx_settled_ms {settled_ms} > 기한 {deadline})에 원래 분봉으로 정산했다")
                    if r.get("fx_candle_end_ms") is not None and int(r["fx_candle_end_ms"]) != (int(ref_ms) // 60_000) * 60_000:
                        errors.append(f"seq {r.get('seq')}: 원래 분봉 매매 정산 종료시각 {r.get('fx_candle_end_ms')} ≠ 기준 분 경계")
                    if (recv is not None and r.get("fx_candle_end_ms") is not None
                            and int(recv) < int(r["fx_candle_end_ms"])):
                        errors.append(f"seq {r.get('seq')}: 끝나지 않은 원래 분봉을 매매 정산에 썼다")
            # 잠정→확정 원화 통계 차액 검증 (KRW 현금·잔고는 잠정 시점에 이미 정확 — 바꾸지 않는다)
            exp_usdt, exp_stat = trade_fx_krw_exposure(tgt)
            prov_fx = float(tgt.get("fx_krw") or 0.0)
            fin_fx = float(r.get("fx_krw") or 0.0)
            exp_adj = exp_usdt * (fin_fx - prov_fx)
            if r.get("krw_adjustment") is not None and abs(float(r.get("krw_adjustment")) - exp_adj) > 0.05:
                errors.append(f"seq {r.get('seq')}: 매매 정산 원화 차액 {r.get('krw_adjustment')} ≠ 기대 {exp_adj:.6f}")
            if (r.get("krw_stat") or None) != exp_stat:
                errors.append(f"seq {r.get('seq')}: 매매 정산 원화 통계 {r.get('krw_stat')!r} ≠ 기대 {exp_stat!r}")
            fx_trade_settled.append(tsq)
        if bal_after is not None:
            n_checked_bal += 1
            for v, b in bal_after["venues"].items():
                for asset in ["KRW", "USDT"] + list((b.get("coins") or {}).keys()):
                    got = _bal(venues, v, asset)
                    want = _bal(bal_after["venues"], v, asset)
                    if abs(got - want) > 0.01 * (1 if asset in ("KRW",) else 1):
                        errors.append(f"seq {r.get('seq')} {v} {asset}: 재계산 {got:.8f} ≠ 기록 {want:.8f}")
                for asset in list((venues[v].get("coins") or {}).keys()):
                    if asset not in (b.get("coins") or {}) and abs(venues[v]["coins"][asset]) > 0.01:
                        errors.append(f"seq {r.get('seq')} {v} {asset}: 잔고에 남았는데 기록엔 없음 {venues[v]['coins'][asset]:.8f}")
            for key, p in (bal_after.get("positions") or {}).items():
                q = positions.get(key)
                if q is None:
                    errors.append(f"seq {r.get('seq')}: 포지션 {key} 가 재계산엔 없음")
                    continue
                if abs(q["contracts"] - float(p["contracts"])) > 1e-6:
                    errors.append(f"seq {r.get('seq')}: {key} 계약 재계산 {q['contracts']} ≠ 기록 {p['contracts']}")
                if abs(q["funding_usdt"] - float(p.get("funding_usdt", 0.0))) > 1e-4:
                    errors.append(f"seq {r.get('seq')}: {key} 펀딩 재계산 {q['funding_usdt']} ≠ 기록 {p.get('funding_usdt')}")
            if len(transit) != len(bal_after.get("transit") or []):
                errors.append(f"seq {r.get('seq')}: 전송중 개수 재계산 {len(transit)} ≠ 기록 {len(bal_after.get('transit') or [])}")
            for key in positions:
                if key not in (bal_after.get("positions") or {}):
                    errors.append(f"seq {r.get('seq')}: 재계산 포지션 {key} 가 기록엔 없음")
    if mdd_states:
        peak, _, mdd = mdd_states[-1]
    return {"ok": not errors, "rows": len(rows), "snapshots": n_snaps, "balance_checks": n_checked_bal,
            "errors": errors[:50], "error_count": len(errors),
            "official_snapshots": official_snaps, "official_mdd_peak_krw": round(peak, 6),
            "official_mdd_pct": round(mdd, 6),
            "official_mdd_basis": "FINAL + PROVISIONAL + PENDING_HOLD 평가 포인트 모두 포함 (주최자 확정 2026-12-30 00:16 KST)",
            "held_snapshots": [held[k] for k in sorted(held)],
            "held_snapshot_count": len(held), "pending_hold_count": len(pending_hold),
            "provisional_unsettled": sorted(provisional.keys()),
            "provisional_unsettled_count": len(provisional),
            "pending_hold": pending_hold,
            "fx_settled": fx_settled,
            "fx_prior_settled": sorted(fx_prior_settled),
            "fx_trade_settled": fx_trade_settled,
            "fx_trade_prior_settled": sorted(fx_trade_prior_settled),
            "provisional_trades_unsettled": sorted(trade_holds.keys()),
            "provisional_trades_unsettled_count": len(trade_holds),
            "missing_mark_snapshots": missing_mark_snaps,
            "missing_mark_snapshot_count": len(missing_mark_snaps),
            "final_venues": venues, "final_positions": list(positions.keys()),
            "final_equity": round(_snapshot_equity({"venues": venues, "positions": positions, "transit": transit},
                                                   {}, 0.0), 4)}


def audit_file(path: str | Path) -> dict:
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return audit_rows(rows)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(__doc__)
        return 2
    res = audit_file(argv[0])
    print(json.dumps({k: v for k, v in res.items() if k not in ("final_venues",)}, ensure_ascii=False, indent=1))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
