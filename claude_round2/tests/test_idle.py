"""오래 현금일 때: 진입 조건을 스스로 낮추는 장치와 예비용 초단타. 빈 시간이 재시작과 이어받기 뒤에도 이어지는지, 정각 평가와 2초 점검과 5초 호가 한도를 지키는지."""
import json, math, unittest
from pathlib import Path
from test_bot import B, BTC, CFG, Fake, Gap, H, KX, M, S, T0, X, Whole as Base

EASE = dict(CFG["strategy"], min_score=99.0, ease_after_h=12, ease_score=0.0, free_after_h=24)
QUICK = dict(CFG["strategy"], min_score=99.0, quick=True, quick_after_h=2, quick_size=.5, quick_hold_min=15, quick_stop=3.0, quick_volume=3.0)


class Burst(Fake):
    """X가 burst로 정한 5분봉에서만 거래대금을 늘리며 앞 2시간을 뚫는다."""
    burst, side = (), 1
    def candles(self, sym, bar, since=None, limit=100, mark=False):
        if bar != "5m": return super().candles(sym, bar, since, limit, mark)
        self.ok(); w = 5 * M; out = []
        for t in range(self.t // w * w - limit * w, self.t // w * w, w):
            hot = sym == X and (t - T0) // w in self.burst; c = 100 * (1 + .01 * self.side * hot); v = 1e8 / 288
            out.append((t, 100, max(c, 100.1), min(c, 99.9), c, v * (30 if hot else 1)))
        return out


class Idle(Base):
    def make(self, path=lambda m: 100.0, kind=Fake, **k):
        self.mk = kind(path); b = B.Bot(dict(CFG, **k), self.mk, self.d.name, True, sleep=self.mk.sleep); b.start(T0, T0 + 168 * H); return b
    def again(self, b): return B.Bot(b.cfg, self.mk, self.d.name, True, sleep=self.mk.sleep)
    def swaps(self): return [x for x in self.rows() if x["kind"] == "swap"]
    def jump(self, b, hours):
        """시간을 건너뛴 뒤 한 시간만 돈다. 그 사이는 작업이 꺼져 있던 것과 같다."""
        b.flush(); self.mk.t = T0 + int(hours * H) + 10_000

    def test_condition_is_eased_only_after_the_set_hours(self):
        p = S.params(dict(strategy=EASE)); self.assertEqual((S.eased(p, 11.9)["min_score"], S.eased(p, 11.9)["btc_filter"]), (99.0, True)); self.assertEqual((S.eased(p, 12)["min_score"], S.eased(p, 12)["btc_filter"]), (0.0, True)); self.assertFalse(S.eased(p, 24)["btc_filter"])
        self.assertEqual({k for k in p if S.eased(p, 99)[k] != p[k]}, {"min_score", "btc_filter"}); q = S.params({}); self.assertEqual(S.eased(q, 999), q); self.assertFalse(q["quick"])      # 손절, 크기, 호가 조건은 그대로. 설정이 없으면 꺼져 있음

    def test_flat_coin_without_a_trend_is_never_picked(self):
        up = [(0, 1, 1, 1, 100 * math.exp(.004 * i + .006 * (i % 2)), 1) for i in range(80)]; no = [(0, 1, 1, 1, 100 * math.exp((.004 * i if i < 54 else .004 * 54 - .004 * (i - 54)) + .006 * (i % 2)), 1) for i in range(80)]
        p = S.eased(S.params(dict(strategy=EASE)), 99); z = S.signal(no, p)[0]; self.assertEqual(z, 0.0); self.assertEqual([c[0] for c in S.rank({"BTC-USDT-SWAP": up, X: no}, p)[0]], ["BTC-USDT-SWAP"])

    def test_no_entry_before_and_entry_after_twelve_hours(self):
        b = self.make(strategy=EASE); self.run_min(b, 30); self.jump(b, 11.05); self.run_min(b, 30); self.assertEqual(self.swaps(), []); self.assertEqual(b.m["scan"]["min_score"], 99.0)
        self.run_min(b, 30); self.assertEqual(b.m["scan"]["min_score"], 0.0); self.assertTrue(b.m["trade"]); self.assertIn("12시간 현금이라", self.swaps()[0]["reason"]); self.assertGreaterEqual(self.swaps()[0]["ms"], T0 + 12 * H); self.clean()

    def test_idle_clock_survives_restart_and_handover(self):
        b = self.make(strategy=EASE); self.run_min(b, 30); self.jump(b, 6); c = self.again(b); self.run_min(c, 2); self.assertAlmostEqual(c.idle(self.mk.t), 6, delta=.1); self.jump(c, 11.98); d = self.again(c); self.run_min(d, 8); self.assertTrue(d.m["trade"]); self.clean()

    def test_state_from_before_this_feature_uses_the_ledger_or_the_round_start(self):
        b = self.make(strategy=EASE); self.run_min(b, 30); b.m.pop("flat"); self.jump(b, 5); c = self.again(b); self.assertNotIn("flat", c.m); self.assertAlmostEqual(c.idle(self.mk.t), 5, delta=.01)
        b.m.pop("flat", None); b.p = dict(b.p, min_score=0.0); self.jump(b, 6); self.run_min(b, 3); self.assertTrue(b.m["trade"]); b.exit("시험"); at = self.swaps()[-1]["ms"]; b.m.pop("flat"); self.jump(b, 9); c = self.again(b); self.assertNotIn("flat", c.m); self.assertAlmostEqual(c.idle(self.mk.t), (self.mk.t - at) / H, places=6)

    def test_clock_restarts_when_a_position_was_held(self):
        b = self.make(strategy=dict(EASE, min_score=0.0)); self.run_min(b, 45); self.assertTrue(b.m["trade"]); self.assertLess(b.idle(self.mk.t), .001); b.flush(); self.mk.t += 3 * H; c = self.again(b); self.run_min(c, 2); self.assertTrue(c.m["trade"]); self.assertLess(c.idle(self.mk.t), .001)
        c.p = dict(c.p, min_score=99.0); c.exit("시험"); t = self.mk.t; self.mk.t += 2 * H; self.assertAlmostEqual(c.idle(self.mk.t), 2, delta=.02); self.mk.t = t

    def test_new_round_starts_its_own_clock(self):
        b = self.make(strategy=EASE); self.jump(b, 20); self.run_min(b, 1); self.assertGreater(b.idle(self.mk.t), 19); b.start(self.mk.t, self.mk.t + 168 * H); self.assertLess(b.idle(self.mk.t), .001)

    def test_thin_strong_coin_is_passed_over_for_the_next_deep_one_even_when_eased(self):
        b = self.make(strategy=EASE); book = self.mk.book
        def thin(sym, sz=400):
            q = book(sym)
            if sym == X: q["bids"] = [(p, .1) for p, _ in q["bids"]]
            return q
        self.mk.book = thin; self.run_min(b, 30); self.jump(b, 12); self.run_min(b, .5); self.assertEqual(b.m["scan"]["too_thin"], [X]); self.assertEqual(b.m["scan"]["pick"], BTC); self.assertEqual(b.m["trade"]["sym"], BTC); self.clean()      # 가짜 거래소의 분봉은 X 가격뿐이라 여기서 그친다

    # ---- 이익이 나면 전량 확정하고 바로 다음 자리 (설정으로 켤 때만)
    def quick_win(self, **k): b = self.make(lambda m: 100 if m < 62 else 112, strategy=dict(CFG["strategy"], min_score=1.0, take_at=.75, take_frac=1.0, **k)); self.run_min(b, 70); return b

    def test_full_take_closes_everything_and_looks_again_at_once(self):
        b = self.quick_win(take_again=True); r = self.swaps(); i = next(i for i, x in enumerate(r) if x["reduce_only"]); self.assertEqual(r[i]["reason"], "이익 확정"); self.assertAlmostEqual(r[i]["positions"].get(KX, {}).get("qty", 0) if isinstance(r[i].get("positions"), dict) else 0, 0)
        n = [x for x in r if not x["reduce_only"] and x["ms"] > r[i]["ms"]]; self.assertTrue(n); self.assertLess(n[0]["ms"] - r[i]["ms"], 2 * M); self.assertLess(n[0]["ms"], T0 + 2 * H); self.clean()

    def test_full_take_without_the_setting_waits_for_the_next_hour(self):
        b = self.quick_win(); r = self.swaps(); i = next(i for i, x in enumerate(r) if x["reduce_only"]); self.assertEqual(r[i]["reason"], "이익 확정"); self.assertEqual([x for x in r[i:] if not x["reduce_only"]], []); self.assertFalse(b.b.s["pos"]); self.clean()

    # ---- 초단타
    def fast(self, start=2, minute=20, side=1, path=lambda m: 100.0, **k):
        b = self.make(path, Burst, strategy=dict(QUICK, **k)); self.mk.side = side; self.run_min(b, 30); self.jump(b, start); self.mk.burst = {start * 12 + minute // 5 - 1}; return b

    def test_quick_signal_needs_breakout_and_volume(self):
        p = S.params({}); flat = [(i, 100, 100.1, 99.9, 100, 1.0) for i in range(24)]; day = 288.0
        self.assertGreater(S.burst(flat + [(24, 100, 101, 100, 101, 40)], day, p), 3); self.assertLess(S.burst(flat + [(24, 100, 100, 99, 99, 40)], day, p), -3)
        self.assertEqual(S.burst(flat + [(24, 100, 101, 100, 101, 2.9)], day, p), 0); self.assertEqual(S.burst(flat + [(24, 100, 101, 100, 101, 20)], day, p), 0); self.assertEqual(S.burst(flat + [(24, 100, 100.05, 100, 100.05, 40)], day, p), 0); self.assertEqual(S.burst(flat[:20], day, p), 0)

    def test_quick_trade_is_small_short_and_keeps_the_idle_clock(self):
        b = self.fast(); self.run_min(b, 22); t = b.m["trade"]; self.assertTrue(t); self.assertEqual(t["sym"], X); self.assertEqual(t["side"], 1); n = abs(b.b.s["pos"][KX]["qty"]) * 100 / b.b.bal("binance", "USDT"); self.assertAlmostEqual(n, .5, delta=.01)
        self.assertGreater(b.idle(self.mk.t), 2.3); self.run_min(b, 15); self.assertIsNone(b.m["trade"]); self.assertFalse(b.b.s["pos"]); r = self.swaps(); self.assertIn("초단타", r[0]["reason"]); self.assertEqual(r[-1]["reason"], "초단타 시간 끝"); self.assertLessEqual(r[-1]["ms"], T0 + 2 * H + 35 * M); self.assertGreater(b.idle(self.mk.t), 2.5); self.clean()

    def test_quick_short_side(self):
        b = self.fast(side=-1); self.run_min(b, 22); self.assertEqual(b.m["trade"]["side"], -1); self.run_min(b, 15); self.assertFalse(b.b.s["pos"]); self.clean()

    def test_quick_stop_closes_early(self):
        b = self.fast(path=lambda m: 100 if m < 143 else 90); self.run_min(b, 25); r = self.swaps(); self.assertFalse(b.b.s["pos"]); self.assertIn("손절", r[-1]["reason"]); self.assertLess(r[-1]["ms"], T0 + 144 * M); self.clean()

    def test_live_settings_keep_the_fallback_small(self):
        p = S.params(json.loads((Path(__file__).parents[1] / "settings.json").read_text(encoding="utf-8"))); self.assertLessEqual(p["quick_size"], 1); self.assertGreaterEqual(p["quick_after_h"], p["ease_after_h"]); self.assertGreater(p["ease_after_h"], 0); self.assertLessEqual(p["quick_hold_min"], 30)

    def test_quick_is_off_without_its_setting(self):
        b = self.fast(quick=False); self.run_min(b, 40); self.assertEqual(self.swaps(), [])
    def test_quick_waits_for_the_idle_hours(self):
        b = self.fast(quick_after_h=3); self.run_min(b, 40); self.assertEqual(self.swaps(), [])

    def test_quick_never_runs_into_the_hour_and_the_main_strategy_takes_over(self):
        b = self.fast(minute=45); self.run_min(b, 50); self.assertEqual(self.swaps(), [])              # 45분 신호는 정각에 걸릴 수 있어 들어가지 않는다
        self.mk.burst = {3 * 12 + 40 // 5 - 1}; self.jump(b, 3); self.run_min(b, 42); self.assertTrue(b.m["trade"]["until"]); b.p = dict(b.p, min_score=1.0); self.run_min(b, 20)
        self.assertTrue(b.m["trade"]); self.assertFalse(b.m["trade"].get("until")); r = self.swaps(); self.assertEqual(r[1]["reason"], "초단타 시간 끝"); self.assertIn("추세 점수", r[2]["reason"]); self.assertLess(r[2]["ms"], T0 + 4 * H + M); self.assertLess(r[1]["ms"], T0 + 4 * H - 5 * M + 1)
        hour = [x for x in self.marks() if B.ms(x["at_kst"]) == T0 + 4 * H]; self.assertEqual(len(hour), 1); self.clean()

    def test_checks_and_quote_limit_hold_while_a_quick_trade_is_open(self):
        b = self.fast(); seen, mark = [], self.mk.mark; self.mk.mark = lambda sym: (seen.append(self.mk.t), mark(sym))[1]; self.run_min(b, 34, every=1.5); gaps = [y - x for x, y in zip(seen, seen[1:])]; self.assertGreater(len(seen), 300); self.assertLessEqual(max(gaps), 3000)
        for x in self.swaps(): self.assertLessEqual(x["ms"] - B.ms(x["quote"]["received_kst"]), 5000)
        self.clean()

    def test_quick_trade_is_picked_up_and_closed_after_a_restart(self):
        b = self.fast(); self.run_min(b, 22); self.assertTrue(b.m["trade"]["until"]); b.flush(); self.mk.t += 20 * M; c = self.again(b); self.run_min(c, 2); self.assertFalse(c.b.s["pos"]); self.assertEqual(self.swaps()[-1]["reason"], "초단타 시간 끝"); self.assertGreater(c.idle(self.mk.t), 2.5); self.clean()

    def test_quick_entry_cut_in_the_middle_keeps_its_time_limit(self):
        b = self.fast(); b.adopt = lambda: (_ for _ in ()).throw(KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt): self.run_min(b, 25)
        c = self.again(b); self.run_min(c, 1); self.assertTrue(c.m["trade"]["until"]); self.run_min(c, 16); self.assertFalse(c.b.s["pos"]); self.clean()

    def test_quick_scan_failure_does_not_stop_the_hourly_valuation(self):
        b = self.fast(); c5 = self.mk.candles
        def bad(sym, bar, **k):
            if bar == "5m": raise Gap("끊김")
            return c5(sym, bar, **k)
        self.mk.candles = bad; self.run_min(b, 65); self.assertEqual(self.swaps(), []); self.assertEqual(len([x for x in self.marks() if B.ms(x["at_kst"]) == T0 + 3 * H]), 1); self.clean()


for n in [n for n in dir(Base) if n.startswith("test")]: setattr(Idle, n, None)
del Base
if __name__ == "__main__": unittest.main()
