#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Jene 본선 원장 감사기 (교차 감사·자체 검산용)

1) 해시 체인·감사 순번 연속성 검증 (core.Ledger.verify_rows)
2) 원장 줄만으로 모든 거래소 잔고·선물 포지션을 처음부터 다시 계산(replay)해,
   각 줄의 balances_after 와 대조 (허용 오차 0.01 단위 / 계약 1e-9)
3) 스냅샷 줄의 balances·marks·fx 만으로 평가금액을 다시 계산해 equity_krw 와 대조 (허용 오차 1원)
   → 고점·낙폭·MDD 사슬을 재계산해 drawdown_pct·mdd_pct 와 대조 (허용 오차 0.001%p)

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

from core import Ledger, to_kst, snapshot_equity, FX_FINAL, FX_PROVISIONAL, FX_PENDING_HOLD, FX_GRACE_MS  # noqa: E402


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
    return {v: {"KRW": 0.0, "USDT": 0.0, "coins": {}} for v in ("upbit", "bithumb", "okx")}


def _snapshot_equity(balances: dict, marks: dict, fx: float) -> float:
    return snapshot_equity(balances, marks, fx)


def audit_rows(rows: list[dict], tol_krw: float = 1.0) -> dict:
    chain = Ledger.verify_rows(rows)
    errors = list(chain["errors"])
    venues = _empty_venues()
    positions: dict[str, dict] = {}
    transit: list[dict] = []
    n_checked_bal = 0
    n_snaps = 0
    peak = 0.0
    mdd = 0.0
    official_snaps = 0
    provisional: dict[int, dict] = {}
    pending_hold: list[int] = []
    fx_settled: list[int] = []
    excluded: dict[int, dict] = {}   # 공식 순위 MDD 에서 제외된 잠정·보류 스냅샷 (명시 공개용)

    for r in rows:
        t = r.get("type")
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
            if key in positions:
                positions[key]["funding_usdt"] = float(positions[key]["funding_usdt"]) + float(r["amount_usdt"])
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
            eq = _snapshot_equity(b, r.get("marks") or {}, fx)
            if abs(eq - float(r.get("equity_krw", 0.0))) > tol_krw:
                errors.append(f"seq {r.get('seq')}: 스냅샷 평가 재계산 {eq:.4f} ≠ 기록 {r.get('equity_krw')}")
            st = r.get("fx_status") or FX_FINAL
            if st != FX_FINAL:
                # 잠정(PROVISIONAL)·보류(PENDING_HOLD)는 공식 순위 MDD 사슬에서 제외 — 정산 줄에서 다시 검증
                if st not in (FX_PROVISIONAL, FX_PENDING_HOLD):
                    errors.append(f"seq {r.get('seq')}: 알 수 없는 fx_status {st}")
                if r.get("official_mdd_included") is not False:
                    errors.append(f"seq {r.get('seq')}: {st} 스냅샷인데 official_mdd_included=false 가 아니다")
                provisional[int(r.get("seq"))] = r
                excluded[int(r.get("seq"))] = {
                    "seq": int(r.get("seq")), "snapshot_kind": r.get("snapshot_kind"),
                    "scheduled_kst": r.get("scheduled_kst"), "ts_kst": r.get("ts_kst"),
                    "fx_status": st, "fx_ref_ms": r.get("fx_ref_ms"),
                    "official_mdd_included": False, "settlement": None}
                continue
            official_snaps += 1
            peak = max(peak, eq)
            dd = (eq / peak - 1.0) * 100.0 if peak > 0 else 0.0
            mdd = min(mdd, dd)
            if abs(dd - float(r.get("drawdown_pct", 0.0))) > 0.001:
                errors.append(f"seq {r.get('seq')}: 낙폭 재계산 {dd:.4f}% ≠ 기록 {r.get('drawdown_pct')}%")
            if abs(mdd - float(r.get("mdd_pct", 0.0))) > 0.001:
                errors.append(f"seq {r.get('seq')}: MDD 재계산 {mdd:.4f}% ≠ 기록 {r.get('mdd_pct')}%")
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
            if st == FX_FINAL:
                if r.get("official_mdd_included") is not True:
                    errors.append(f"seq {r.get('seq')}: FINAL 정산인데 official_mdd_included=true 가 아니다")
                if r.get("fx_grace_ok") is not True:
                    errors.append(f"seq {r.get('seq')}: FINAL 정산인데 fx_grace_ok=true 가 아니다")
                if ref_ms is not None and r.get("fx_recv_ms") is not None and int(r["fx_recv_ms"]) > int(ref_ms) + FX_GRACE_MS:
                    errors.append(f"seq {r.get('seq')}: 유예 {FX_GRACE_MS // 1000}초 초과 수신을 FINAL 로 정산했다")
                if r.get("fx_candle_end_ms") is not None and ref_ms is not None and int(r["fx_candle_end_ms"]) > int(ref_ms):
                    errors.append(f"seq {r.get('seq')}: 기준시각 이후에 끝난 분봉을 정산에 썼다")
                fx = float(r.get("fx_krw") or 0.0)
                eq = _snapshot_equity(tgt.get("balances") or {}, tgt.get("marks") or {}, fx)
                if abs(eq - float(r.get("equity_krw", 0.0))) > tol_krw:
                    errors.append(f"seq {r.get('seq')}: 정산 평가 재계산 {eq:.4f} ≠ 기록 {r.get('equity_krw')}")
                peak = max(peak, eq)
                dd = (eq / peak - 1.0) * 100.0 if peak > 0 else 0.0
                mdd = min(mdd, dd)
                if abs(dd - float(r.get("drawdown_pct", 0.0))) > 0.001:
                    errors.append(f"seq {r.get('seq')}: 정산 낙폭 재계산 {dd:.4f}% ≠ 기록 {r.get('drawdown_pct')}%")
                if abs(mdd - float(r.get("mdd_pct", 0.0))) > 0.001:
                    errors.append(f"seq {r.get('seq')}: 정산 MDD 재계산 {mdd:.4f}% ≠ 기록 {r.get('mdd_pct')}%")
                fx_settled.append(tsq)
                official_snaps += 1
                excluded.pop(tsq, None)   # FINAL 정산으로 공식 MDD 사슬에 편입
            elif st == FX_PENDING_HOLD:
                if r.get("official_mdd_included") is not False:
                    errors.append(f"seq {r.get('seq')}: PENDING_HOLD 정산인데 official_mdd_included=false 가 아니다")
                pending_hold.append(tsq)
                if tsq in excluded:
                    excluded[tsq]["settlement"] = {"seq": int(r.get("seq")), "fx_status": st,
                                                    "official_mdd_included": False}
            else:
                errors.append(f"seq {r.get('seq')}: 알 수 없는 fx_settlement 상태 {st}")
            continue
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
    return {"ok": not errors, "rows": len(rows), "snapshots": n_snaps, "balance_checks": n_checked_bal,
            "errors": errors[:50], "error_count": len(errors),
            "official_snapshots": official_snaps, "official_mdd_peak_krw": round(peak, 6),
            "official_mdd_pct": round(mdd, 6),
            "excluded_snapshots": [excluded[k] for k in sorted(excluded)],
            "provisional_unsettled": sorted(provisional.keys()), "pending_hold": pending_hold,
            "fx_settled": fx_settled,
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
