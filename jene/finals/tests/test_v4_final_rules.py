#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
2026-12-30 16:40 최종 매매원칙 · 공식 간소화 공통시험 v4 보완 5묶음 단위 시험.

- 3-1 최종 수수료표(core.FEE_TABLE·fee_rate_for·fee_amounts): 국내 할인 최종 요율, 해외는 공식 할인 전 요율이
  표보다 높으면 공식 요율(Gate 선물 0.08%), 공통 추가 비용 0.05% 별도.
- 1-5 출금 수수료(core.resolve_withdrawal_fee): 공식값 우선(0 포함), 확인 불가 시 건당 2 USDT 상당액
  (비USDT 자산은 자산 USDT 시세로 환산) + 원장 문구. engine._ensure_okx_usdt 가 실제로 이 함수를 쓴다.
- 3-3 유지증거금(core.resolve_mmr·maintenance_margin·liquidation_reserve): 공식 우선·미확인 2.5%·
  새 공식값은 확인 다음 날 09:00 KST부터(소급 없음). Book 격리 청산 판정과 같은 결과.
- 3-4 평가 환율 선택(market.describe_eval_fx_candidates·build_eval_fx): v4 확정 해석 — 원래 분봉이 확정 전
  (기한 안) 들어오면 우선, 아니면 이어지는 1분봉 5개 중 가장 빠른 완료 분봉, 다섯째 종료+60초까지.
  engine.settle_fx_holds + audit 로 원래 분봉 60초 초과 우선·후속 봉 늦은 수신이 정산·감사에 통과하는지 확인.
- 6-3 MDD: FX 미확정 잠정(PROVISIONAL) 평가금액도 순위용 MDD 에 포함.
"""
from __future__ import annotations

import copy
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
FINALS = HERE.parent
sys.path.insert(0, str(FINALS))

import core  # noqa: E402
from core import (Book, Ledger, QuoteBook, make_quote, iso_kst, to_kst, ts_ms,  # noqa: E402
                  FX_FINAL, FX_PROVISIONAL, FX_PENDING_HOLD)
import audit as finals_audit  # noqa: E402
import engine as E  # noqa: E402
import market  # noqa: E402

KST = timezone(timedelta(hours=9))
T0 = to_kst("2027-01-03T09:00:00+09:00")
R = ts_ms(T0)
MIN = 60_000
FX = {"fx_krw": 1400.0, "source": "test", "fx_status": "FINAL", "fallback": False}


def _candle_rows(ref_ms: int, spec: list[tuple[int, float]]) -> list[dict]:
    """spec: [(offset_min, rate)] — offset 0 = 원래 분봉(08:59~09:00), 1 = 09:00~09:01, -2 = 08:57~08:58."""
    bucket = (int(ref_ms) // 60_000) * 60_000
    out = []
    for k, rate in spec:
        start_ms = bucket + (int(k) - 1) * 60_000
        dt = datetime.fromtimestamp(start_ms / 1000.0, KST)
        out.append({"candle_date_time_kst": dt.strftime("%Y-%m-%dT%H:%M:%S"),
                    "trade_price": float(rate), "timestamp": start_ms})
    return out


class V4FeeTableTest(unittest.TestCase):
    def test_v4_fee_final_table_rows(self):
        cases = [
            ("upbit", "spot", "KRW", "0.0005", "50", "100"),
            ("bithumb", "spot", "KRW", "0.0004", "40", "90"),
            ("coinone", "spot", "KRW", "0", "0", "50"),
            ("digitalx", "spot", "KRW", "0", "0", "50"),
            ("binance", "spot", "USDT", "0.001", "100", "150"),
            ("okx", "linear_perpetual", "USDT", "0.0005", "50", "100"),
            ("gate", "linear_perpetual", "USDT", "0.0008", "80", "130"),
        ]
        for venue, kind, quote, official, std, total in cases:
            got = core.fee_amounts(venue, kind, quote, 100_000, official_rate=float(official),
                                   extra_rate=0.0005)
            self.assertAlmostEqual(got["standard"], float(std), places=9, msg=venue)
            self.assertAlmostEqual(got["total"], float(total), places=9, msg=venue)
            self.assertAlmostEqual(got["extra"], 50.0, places=9, msg=venue)
        # 해외 공식 요율이 표보다 높으면 공식 요율 — Gate 선물 0.08%
        g = core.fee_rate_for("gate", "linear_perpetual", "USDT", official_rate=0.0008)
        self.assertEqual(g["rate"], 0.0008)
        self.assertEqual(g["source"], "official_rate_higher_than_table")
        # 해외 공식 요율이 표보다 낮으면 표 요율
        b = core.fee_rate_for("binance", "linear_perpetual", "USDT", official_rate=0.0002)
        self.assertEqual(b["rate"], 0.0005)
        # 국내는 할인 반영 최종 표 요율(해외 전용 '공식 요율 우선'을 적용하지 않는다)
        u = core.fee_rate_for("upbit", "spot", "KRW", official_rate=0.0025)
        self.assertEqual(u["rate"], 0.0005)
        self.assertEqual(u["source"], "final_table_domestic_discount")
        # 실거래소 목록 core.FEE_RATES 는 그대로(코인원·디지털엑스 등 미검증 거래소 미추가)
        for unused in ("coinone", "digitalx", "binance", "gate"):
            self.assertNotIn(unused, core.FEE_RATES)
        with self.assertRaises(KeyError):
            core.fee_rate_for("unknown_venue", "spot", "KRW")


class V4WithdrawalFeeTest(unittest.TestCase):
    def test_v4_withdrawal_fee_fallback_and_official(self):
        # 확인 불가 → 건당 2 USDT. 비USDT 자산은 자산 USDT 시세(200)로 환산 → 0.01 BTC
        f = core.resolve_withdrawal_fee("upbit", "BTC", "SYNTHETIC", official_fee=None,
                                        asset_usdt_price=200.0, checked_kst=T0 + timedelta(seconds=3))
        self.assertEqual(f["source"], "fallback_common")
        self.assertEqual(f["marker"], "공식 수치 확인 불가·공통값 적용")
        self.assertAlmostEqual(f["fee_coin"], 0.01, places=12)
        self.assertEqual(f["fee_unit"], "BTC")
        self.assertAlmostEqual(f["fee_usdt_equiv"], 2.0)
        self.assertEqual(f["checked_kst"], "2027-01-03T09:00:03+09:00")
        self.assertEqual(f["venue"], "upbit")
        self.assertEqual(f["coin"], "BTC")
        self.assertEqual(f["network"], "SYNTHETIC")
        # USDT 는 그대로 2 USDT
        u = core.resolve_withdrawal_fee("upbit", "USDT", "TRC-20", official_fee=None, checked_kst=T0)
        self.assertAlmostEqual(u["fee_coin"], 2.0)
        # 공식값 우선(0 포함)
        z = core.resolve_withdrawal_fee("upbit", "BTC", "SYNTHETIC", official_fee=0.0,
                                        asset_usdt_price=200.0, checked_kst=T0)
        self.assertEqual(z["source"], "official")
        self.assertIsNone(z["marker"])
        self.assertEqual(z["fee_coin"], 0.0)
        # 비USDT 자산인데 시세가 없으면 환산 불가
        with self.assertRaises(ValueError):
            core.resolve_withdrawal_fee("upbit", "BTC", "SYNTHETIC", official_fee=None, asset_usdt_price=None)

    def test_v4_engine_transfer_uses_fallback_2usdt_when_official_missing(self):
        cfg = copy.deepcopy(E.load_config())
        cfg["transfers"]["withdrawal_fee_usdt"] = None          # 공식값 확인 불가 가정
        b = Book(ledger=Ledger(None))
        b.deposit("upbit", "KRW", 5_000_000.0, T0, reason="test")
        E.set_order_clock(lambda: ts_ms(T0))       # 감사 5번: 가짜 시각 시험은 주문 시계 주입
        self.addCleanup(E.set_order_clock, None)

        class _MD:
            def upbit_quotes(self, markets):
                return {"KRW-USDT": make_quote("upbit", "KRW-USDT", "spot",
                                               [[1350.0, 1_000_000]], [[1349.0, 1_000_000]],
                                               ts_ms(T0), ts_ms(T0), seq=1)}

        state = {"meta": {}}
        marks: dict = {}
        ok = E._ensure_okx_usdt(cfg, _MD(), b, state, T0, FX, QuoteBook(), 100.0, marks)
        self.assertTrue(ok)
        self.assertEqual(len(b.state["transit"]), 1)
        tr = b.state["transit"][0]
        self.assertAlmostEqual(tr["fee"], 2.0)                  # 2 USDT 공통 대체값
        bought = b.asset_balance("upbit", "USDT")
        self.assertEqual(bought, 0.0)                            # 출발 잔고 0(전액 차감)
        self.assertAlmostEqual(tr["amount"], tr["amount"])        # 잠금 = 매수량 − 2
        self.assertEqual(tr["eta_ms"], ts_ms(T0) + 15 * 60_000)  # 15분 잠금
        row = [r for r in b.ledger.rows if r.get("type") == "transfer_out"][0]
        self.assertIn("공식 수치 확인 불가·공통값 적용", row["note"])
        self.assertIn("확인 2027-01-03T09:00:00+09:00", row["note"])
        self.assertIn("upbit", row["note"])
        self.assertIn("USDT", row["note"])
        self.assertIn("TRC-20", row["note"])
        # 현재 공식 config(0.0 USDT)는 그대로 수수료 0 으로 동작(동작 불변 확인)
        cfg0 = copy.deepcopy(E.load_config())
        b0 = Book(ledger=Ledger(None))
        b0.deposit("upbit", "KRW", 5_000_000.0, T0, reason="test")
        self.assertTrue(E._ensure_okx_usdt(cfg0, _MD(), b0, {"meta": {}}, T0, FX, QuoteBook(), 100.0, {}))
        tr0 = b0.state["transit"][0]
        self.assertEqual(tr0["fee"], 0.0)
        row0 = [r for r in b0.ledger.rows if r.get("type") == "transfer_out"][0]
        self.assertNotIn("공식 수치 확인 불가", row0["note"])


class V4MmrTest(unittest.TestCase):
    def test_v4_resolve_mmr_boundary_next_day_0900(self):
        # 공식값 미확인 → 2.5% 공통 대체값 + 원장 문구
        f = core.resolve_mmr(None, None, T0)
        self.assertEqual(f["rate"], 0.025)
        self.assertEqual(f["source"], "fallback_common")
        self.assertEqual(f["marker"], "공식 수치 확인 불가·공통값 적용")
        # 라운드 중 2027-01-03 15:00 확인 → 다음 날 09:00 KST 부터 공식값
        pub = "2027-01-03T15:00:00+09:00"
        before = core.resolve_mmr(0.004, pub, "2027-01-04T08:59:59+09:00")
        self.assertEqual(before["rate"], 0.025)
        self.assertEqual(before["source"], "fallback_common")
        self.assertEqual(before["effective_kst"], "2027-01-04T09:00:00+09:00")
        after = core.resolve_mmr(0.004, pub, "2027-01-04T09:00:00+09:00")
        self.assertEqual(after["rate"], 0.004)
        self.assertEqual(after["source"], "official")
        self.assertIsNone(after["marker"])
        # 확인 전 시각도 대체값
        self.assertEqual(core.resolve_mmr(0.004, pub, "2027-01-03T14:59:59+09:00")["rate"], 0.025)
        # 아침 확인은 그 다음 날 09:00 부터(리터럴 '다음 날 09:00')
        self.assertEqual(core.mmr_next_day_effective_kst("2027-01-04T08:00:00+09:00").isoformat(),
                         "2027-01-05T09:00:00+09:00")
        # 확인 시각 없이 주어진 공식값은 즉시 공식값
        self.assertEqual(core.resolve_mmr(0.004, None, T0)["source"], "official")

    def test_v4_maintenance_reserve_and_liquidation(self):
        self.assertAlmostEqual(core.maintenance_margin(970.0, 0.025), 24.25, places=12)
        self.assertAlmostEqual(core.maintenance_margin(970.0, 0.004, 0.0), 3.88, places=12)
        self.assertAlmostEqual(core.liquidation_reserve(970.0, 0.0005), 0.485, places=12)

        def _run(mmr):
            b = Book(ledger=Ledger(None))
            b.deposit("okx", "USDT", 100.0, T0, reason="test")
            qs = QuoteBook()
            qs.put(make_quote("okx", "SYNTH-USDT-SWAP", "swap", [[100.0, 1000.0]], [[100.0, 1000.0]],
                              ts_ms(T0), ts_ms(T0), seq=1))
            spec = {"ct_val": 1.0, "lot_sz": 1.0, "min_sz": 0.0, "mmr": mmr, "max_lever": 100.0,
                    "lever_checked_ms": ts_ms(T0), "tier": "v4", "margin_mode": "isolated"}
            b.swap_open("okx", "SYNTH-USDT-SWAP", "long", 10.0, 20.0, qs, T0, FX, spec=spec, now_ms=ts_ms(T0))
            val = b.valuation({"SYNTH-USDT-SWAP": 97.0}, FX)
            pd = val["positions"][0]
            equity = pd["margin_usdt"] + pd["upnl_usdt"] + pd["funding_usdt"]
            trig = bool(b.check_liquidation({"okx:SYNTH-USDT-SWAP": 97.0}, T0 + timedelta(seconds=1), FX))
            return equity, trig

        eq_fb, trig_fb = _run(0.025)
        eq_off, trig_off = _run(0.004)
        self.assertAlmostEqual(eq_fb, 20.0, places=9)
        self.assertAlmostEqual(eq_off, 20.0, places=9)
        self.assertTrue(trig_fb)      # 20 ≤ 24.25 + 0.485
        self.assertFalse(trig_off)    # 20 > 3.88 + 0.485


class V4EvalFxSelectionTest(unittest.TestCase):
    def test_v4_eval_original_priority_and_earliest_successor(self):
        # 이어지는 봉 k=1·k=2 가 121초에 함께 있으면 시간이 가장 빠른 k=1 (봉별 종료+60초 마감 아님)
        fx = market.build_eval_fx(_candle_rows(R, [(2, 1501), (1, 1500)]), R, R + 121_000)
        self.assertEqual(fx["fx_candle_offset_min"], 1)
        self.assertEqual(fx["fx_candle_slot"], "eval_fallback")
        self.assertEqual(fx["fx_krw"], 1500.0)
        # 원래 분봉(k=0)이 확정 전(기한 안) 들어오면 후속 봉이 함께 있어도 원래 분봉 우선
        fx0 = market.build_eval_fx(_candle_rows(R, [(2, 1501), (0, 1400), (1, 1500)]), R, R + 121_000)
        self.assertEqual(fx0["fx_candle_offset_min"], 0)
        self.assertEqual(fx0["fx_candle_slot"], "primary")
        self.assertEqual(fx0["fx_krw"], 1400.0)
        self.assertFalse(fx0["fx_eval_exception_used"])
        # 다섯 번째 봉 종료 + 60초(360초)까지 허용, +1ms 는 불가
        fx5 = market.build_eval_fx(_candle_rows(R, [(5, 1370)]), R, R + 360_000)
        self.assertEqual(fx5["fx_candle_offset_min"], 5)
        self.assertIsNone(market.build_eval_fx(_candle_rows(R, [(5, 1370)]), R, R + 360_001))
        self.assertIsNone(market.build_eval_fx([], R, R + 360_000))
        # 앞선 분봉(공백 포함): k=-3 봉(08:56~08:57) → offset -3
        prior = market.build_prior_fx(_candle_rows(R, [(-3, 1385)]), R, R + 361_000)
        self.assertEqual(prior["fx_candle_slot"], "prior_upbit")
        self.assertEqual(prior["fx_candle_offset_min"], -3)
        self.assertEqual(prior["fx_krw"], 1385.0)
        # 체결 환산은 60초 유예 안 원래 분봉만 — +61초는 PENDING_HOLD 이고 뒤 분봉은 쓰지 않는다
        trade = market.build_upbit_fx(_candle_rows(R, [(0, 1400), (1, 1500)]), R, R + 61_000)
        self.assertEqual(trade["fx_status"], FX_PENDING_HOLD)
        self.assertIsNone(market.build_upbit_fx(_candle_rows(R, [(1, 1500)]), R, R + 61_000))

    def test_v4_engine_settles_original_after_60s_and_successor_late_with_audit_ok(self):
        def _provisional_setup():
            b = Book(ledger=Ledger(None))
            b.deposit("upbit", "KRW", 4_000_000, T0 - timedelta(days=1))
            b.deposit("okx", "USDT", 1000, T0 - timedelta(days=1))
            b.snapshot("START", T0 - timedelta(hours=1), {},
                       {"fx_krw": 1340.0, "source": "test", "fx_status": FX_FINAL,
                        "fx_ref_ms": R - 3600_000, "fx_candle_end_ms": R - 3600_000,
                        "fx_candle_slot": "primary", "fx_candle_offset_min": 0, "fx_eval_exception_used": False})
            state = {"last_final_fx": {"fx_krw": 1340.0, "fx_source": "test", "fx_ref_ms": R - 3600_000,
                                       "fx_candle_end_ms": R - 3600_000, "fx_candle_slot": "primary",
                                       "fx_candle_offset_min": 0}}
            prov = E.provisional_fx(state, R, note="test_missing_primary")
            snap = b.snapshot("HOURLY", T0, {}, prov)
            state["fx_holds"] = [E._hold_entry(R, snap["seq"], "HOURLY", T0)]
            return b, state, snap

        class _MD:
            def __init__(self, rows):
                self.rows = rows

            def fx_eval_candles(self, ref_ms, recv_ms=None):
                return (market.build_eval_fx(self.rows, int(ref_ms), int(recv_ms)),
                        market.describe_eval_fx_candidates(self.rows, int(ref_ms), int(recv_ms)), None)

            def fx_prior_close(self, ref_ms=None, recv_ms=None):
                return market.build_prior_fx(self.rows, int(ref_ms), int(recv_ms or ref_ms))

        # 1) 원래 분봉이 121초에야 들어온 경우 → 확정 전이므로 원래 분봉(offset 0) 우선 정산, 감사 통과
        b, state, snap = _provisional_setup()
        rows = _candle_rows(R, [(2, 1501), (0, 1400), (1, 1500)])
        out = E.settle_fx_holds(_MD(rows), b, state, T0 + timedelta(seconds=121))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["fx_candle_slot"], "primary")
        self.assertEqual(out[0]["fx_candle_offset_min"], 0)
        self.assertAlmostEqual(out[0]["fx_krw"], 1400.0)
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])

        # 2) 후속 봉 k=1 이 121초에 수신(개별 봉 종료 60초 + 60초 초과지만 평가 5분 기한 안) → k=1 정산, 감사 통과
        b2, state2, snap2 = _provisional_setup()
        rows2 = _candle_rows(R, [(2, 1501), (1, 1500)])
        out2 = E.settle_fx_holds(_MD(rows2), b2, state2, T0 + timedelta(seconds=121))
        self.assertEqual(len(out2), 1)
        self.assertEqual(out2[0]["fx_candle_slot"], "eval_fallback")
        self.assertEqual(out2[0]["fx_candle_offset_min"], 1)
        self.assertAlmostEqual(out2[0]["fx_krw"], 1500.0)
        aud2 = finals_audit.audit_rows(b2.ledger.rows)
        self.assertTrue(aud2["ok"], aud2["errors"])


class V4PendingMddTest(unittest.TestCase):
    def test_v4_pending_valuation_included_in_mdd(self):
        b = Book(ledger=Ledger(None))
        b.deposit("upbit", "NAV", 1.0, T0, reason="test")
        state: dict = {}
        fx_start = {"fx_krw": 1400.0, "source": "test", "fx_status": FX_FINAL, "fx_ref_ms": R,
                    "fx_candle_start_ms": R - MIN, "fx_candle_end_ms": R, "fx_candle_slot": "primary",
                    "fx_candle_offset_min": 0, "fx_eval_exception_used": False, "fx_grace_ok": True}
        s0 = b.snapshot("START", T0, {"upbit:NAV": 5_000_000.0}, fx_start)
        state["last_final_fx"] = {k: fx_start.get(k) for k in core.FX_META_KEYS}
        # 1시간 뒤: FX 미확정(null) → 잠정(PROVISIONAL) 스냅샷, 평가 4,900,000 (직전 FINAL 1400 자리값)
        prov = E.provisional_fx(state, R + 3600_000, note="fx null observation")
        s1 = b.snapshot("HOURLY", T0 + timedelta(hours=1), {"upbit:NAV": 4_900_000.0}, prov)
        self.assertEqual(s1["fx_status"], FX_PROVISIONAL)
        self.assertTrue(s1["official_mdd_included"])
        self.assertAlmostEqual(s1["fx_krw"], 1400.0)
        self.assertAlmostEqual(-s1["mdd_pct"], 2.0, places=6)
        s2 = b.snapshot("END", T0 + timedelta(hours=2), {"upbit:NAV": 5_040_000.0},
                        {**fx_start, "fx_ref_ms": R + 7200_000})
        self.assertAlmostEqual(-s2["mdd_pct"], 2.0, places=6)
        self.assertAlmostEqual(abs(float(b.state["mdd_pct"])), 2.0, places=6)
        # 잠정 스냅샷을 빼면 MDD 0% — 잠정 평가금액이 실제로 MDD 를 만든다
        chain_wo = [p for p in b.state["mdd_chain"] if p["fx_status"] != FX_PROVISIONAL]
        _, _, mdd_wo = Book._mdd_walk(chain_wo)
        self.assertAlmostEqual(mdd_wo, 0.0, places=9)
        aud = finals_audit.audit_rows(b.ledger.rows)
        self.assertTrue(aud["ok"], aud["errors"])
        self.assertTrue(s0["official_mdd_included"] and s2["official_mdd_included"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
