"""가짜 거래소와 가짜 시계로 봇 전체를 돌린다: 시작, 전송 잠금, 진입, 손절, 이익 확정, 청산, 끊김, 이어받기, 확정 전 시작 금지."""
import json, math, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1]))
import audit, bot as B, strategy as S
from core import Reject, quote
from market import Gap

CFG = json.loads((Path(__file__).parents[1] / "settings.json").read_text(encoding="utf-8")); H = 3_600_000; M = 60_000
T0 = 1_800_000_000_000 // H * H; X, BTC = "UNI-USDT-SWAP", "BTC-USDT-SWAP"; KX = "binance|UNIUSDT"
CFG = dict(CFG, strategy=dict(leverage=5.0, stop_days=1.5, min_stop=.02, max_stop=.18, take_at=1.0, min_score=2.0, reinvest_below=.75))


class Fake:
    """X는 path(분) 가격을 따라가고, 신호가 잡히도록 과거 봉은 꾸준히 오른다."""
    def __init__(self, path=lambda m: 100.0):
        self.krw = lambda t: 1345.5; self.t, self.path, self.seq, self.down, self.rate = T0 + 10_000, path, 0, False, .0001
    def now(self): return self.t
    def sleep(self, s): self.t += int(s * 1000)
    def px(self, t=None): return self.path(((t or self.t) - T0) / M)
    def ok(self):
        if self.down: raise Gap("끊김")
    def instruments(self): return {X: dict(ct=.1, lot=1, min=1, lever=50), BTC: dict(ct=.01, lot=1, min=1, lever=100)}
    def book(self, sym, sz=400):
        self.ok(); self.t += 100; self.seq += 1; p = self.px() if sym == X else 5e4; z = 3000 + self.seq % 7
        return quote("binance", sym.split("-")[0] + "USDT", [(p * (1 - .0001 * (i + 1)), z) for i in range(50)], [(p * (1 + .0001 * (i + 1)), z) for i in range(50)], self.t - 60, self.t, self.seq, "okx", sym)
    def tiers(self, sym, px): self.ok(); o = dict(okx_live=50.0, binance_table=75.0); return [[1e4, 50.0, .01, o], [1e6, 10.0, .05, dict(o, okx_live=10.0)]], self.t
    def mark(self, sym): self.ok(); return (self.px() if sym == X else 5e4), self.t
    def next_funding(self, sym): self.ok(); return (self.t // (8 * H) + 1) * 8 * H, self.rate
    def funding_history(self, sym, since): self.ok(); return {t: self.rate for t in range(-(-since // (8 * H)) * 8 * H, self.t + 1, 8 * H)}
    def volumes(self): self.ok(); return [(BTC, 1e9), (X, 1e8)]
    def candles(self, sym, bar, since=None, limit=100, mark=False):
        self.ok(); w = M if bar == "1m" else H; out = []
        for t in range(since if since is not None else self.t // w * w - limit * w, self.t // w * w, w):
            if bar == "1H": n = (t - T0) // H; c = (100 if sym == X else 5e4) * math.exp(.004 * n + (.006 if sym == X else .03) * (n % 2)); out.append((t, c, c, c, c, 1e7))
            else:
                v = [self.px(t + i * 10_000) for i in range(6)]; out.append((t, v[0], max(v), min(v), v[-1], 1e6))
        return out
    def usdt_book(self): self.ok(); return quote("upbit", "USDT", [(1345, 1e6)], [(1346, 1e6)], self.t, self.t)
    def fx(self, at): self.ok(); return dict(rate=self.krw(at // M * M), source="upbit KRW-USDT 1분봉 종가", candle_close_kst=B.iso(at // M * M))


class Whole(unittest.TestCase):
    def setUp(self): self.d = tempfile.TemporaryDirectory(); self.addCleanup(self.d.cleanup)
    def make(self, path=lambda m: 100.0, **k):
        self.mk = Fake(path); b = B.Bot(dict(CFG, **k), self.mk, self.d.name, True, sleep=self.mk.sleep); b.start(self.mk.t, T0 + 168 * H); return b
    def run_min(self, b, m, every=2):
        end = self.mk.t + m * M
        while self.mk.t < end and b.m["status"] == "running":
            try: b.tick()
            except (Gap, Reject): b.flush()
            self.mk.sleep(every if b.m["trade"] else 20)
    def rows(self): return [json.loads(x) for x in Path(self.d.name, "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
    def marks(self): return [json.loads(x) for x in Path(self.d.name, "marks.jsonl").read_text(encoding="utf-8").splitlines()]
    def clean(self):
        bad, _ = audit.audit(self.rows(), CFG); self.assertEqual(bad, []); self.assertEqual(audit.check_marks(self.rows(), self.marks(), CFG)[0], [])

    def test_cash_moves_before_any_trade_and_entry_stays_inside_margin(self):
        b = self.make(); self.run_min(b, 25); self.assertIsNone(b.m["trade"]); self.assertEqual(b.b.bal("binance", "USDT"), 0); self.assertTrue(b.b.s["transit"])
        self.run_min(b, 10); r = self.rows(); self.assertEqual([x["kind"] for x in r[:4]], ["deposit", "spot", "transfer_out", "transfer_in"]); self.assertEqual(b.m["trade"]["side"], 1)
        p = b.b.s["pos"][KX]; e = next(x for x in r if x["kind"] == "swap"); self.assertEqual((e["venue"], e["symbol"], e["quote"]["source"], e["quote"]["symbol"]), ("binance", "UNIUSDT", "okx", X)); self.assertAlmostEqual(p["qty"] * 100 / b.b.bal("binance", "USDT"), 5, delta=.1); self.assertGreater(sum(x["kind"] == "swap" for x in r), 0); self.clean()

    def test_stop_fills_at_the_bid_after_the_signal(self):
        b = self.make(lambda m: 100 if m < 55 else 90); self.run_min(b, 57); r = [x for x in self.rows() if x["kind"] == "swap" and x["reduce_only"]]
        self.assertTrue(r); self.assertIn("손절", r[0]["reason"]); self.assertLessEqual(r[0]["price"], 90); self.assertGreaterEqual(B.ms(r[0]["quote"]["received_kst"]), r[0]["signal_ms"]); self.assertIsNone(b.m["trade"]); self.clean()

    def test_half_is_taken_and_rest_stops_above_entry(self):
        b = self.make(lambda m: 100 if m < 62 else (112 if m < 70 else 100)); self.run_min(b, 45); st = b.m["trade"]["stop"]; self.assertLess(st, .11)
        self.run_min(b, 20); self.assertTrue(b.m["trade"]["took"]); self.assertGreater(S.stop_line(b.m["trade"], b.p), b.m["trade"]["entry"]); self.run_min(b, 7)
        r = [x for x in self.rows() if x["kind"] == "swap" and x["reduce_only"]]; self.assertEqual({x["reason"] for x in r}, {"이익 일부 확정", "추적 손절"} if r[-1]["reason"] == "추적 손절" else {"이익 일부 확정", "본전 손절"}); self.assertIsNone(b.m["trade"]); self.assertGreater(b.m["equity"], 5e6); self.clean()

    def test_crash_through_liquidation_while_offline_is_found_afterwards(self):
        b = self.make(lambda m: 100 if not 60 <= m < 62 else 70); self.run_min(b, 50); self.assertTrue(b.m["trade"]); b.flush(); self.mk.t += 20 * M      # 20분 끊김, 그 사이 급락 뒤 회복
        c = B.Bot(b.cfg, self.mk, self.d.name, True, sleep=self.mk.sleep); self.run_min(c, 3); self.assertEqual(c.m["status"], "eliminated"); r = self.rows()[-1]; self.assertEqual(r["kind"], "liquidation"); self.assertIn("1분봉", r["basis"]); self.assertEqual(c.m["equity"], 0); self.clean()

    def test_stop_crossed_while_offline_closes_at_the_next_real_quote(self):
        b = self.make(lambda m: 100 if not 60 <= m < 62 else 88); self.run_min(b, 50); w = b.m["trade"]["stop"]; self.assertLess(w, .12); b.flush(); self.mk.t += 20 * M
        c = B.Bot(b.cfg, self.mk, self.d.name, True, sleep=self.mk.sleep); self.run_min(c, 3); r = [x for x in self.rows() if x["kind"] == "swap" and x["reduce_only"]]
        self.assertIn("1분봉", r[0]["reason"]); self.assertAlmostEqual(r[0]["price"], 100, delta=.3); self.clean()

    def test_job_killed_while_entering_is_picked_up_with_its_stop(self):
        b = self.make(); keep = b.adopt; b.adopt = lambda: (_ for _ in ()).throw(KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt): self.run_min(b, 45)
        self.assertTrue(b.b.s["pos"]); self.assertIsNone(b.m["trade"]); n = len(self.rows())
        c = B.Bot(b.cfg, self.mk, self.d.name, True, sleep=self.mk.sleep); self.run_min(c, 2); self.assertEqual(c.m["trade"]["sym"], X); self.assertEqual(len(self.rows()), n); self.assertEqual(len(c.b.s["pos"]), 1); self.clean()

    def test_stop_still_works_when_the_krw_rate_is_down(self):
        b = self.make(lambda m: 100 if m < 55 else 90); self.run_min(b, 50); self.assertTrue(b.m["trade"])
        def down(at): raise Gap("업비트 끊김")
        self.mk.fx = down; b.fx_min = None; self.run_min(b, 7); self.assertFalse(b.b.s["pos"]); self.clean()

    def test_closing_continues_after_an_outage_in_the_middle(self):
        b = self.make(lambda m: 100 if not 55 <= m < 55.2 else 94); self.run_min(b, 54); full = abs(b.b.s["pos"][KX]["qty"]); book, n = self.mk.book, [0]
        def thin(sym, sz=400):
            q = book(sym); q["bids"] = [(p, 5.0 + self.mk.seq % 3) for p, _ in q["bids"]]; n[0] += 1
            if b.m["trade"] and b.m["trade"].get("hit") and n[0] % 5 == 0: raise Gap("끊김")
            return q
        self.mk.book = thin; self.run_min(b, 5); self.assertFalse(b.b.s["pos"]); r = [x for x in self.rows() if x["kind"] == "swap" and x["reduce_only"]]; self.assertGreater(len(r), 1); self.assertAlmostEqual(sum(x["qty"] for x in r), full); self.clean()

    def test_coin_with_a_thin_book_is_skipped(self):
        b = self.make(); book = self.mk.book
        def thin(sym, sz=400):
            q = book(sym)
            if sym == X: q["bids"] = [(p, .1) for p, _ in q["bids"]]
            return q
        self.mk.book = thin; self.run_min(b, 40); self.assertEqual(b.m["scan"]["too_thin"], [X]); self.assertNotIn(KX, b.b.s["pos"]); self.clean()

    def test_no_trade_while_data_is_down(self):
        b = self.make(); self.run_min(b, 45); n = len(self.rows()); self.mk.down = True; self.run_min(b, 5); self.assertEqual(len(self.rows()), n); self.mk.down = False; self.run_min(b, 2); self.assertTrue(b.m["trade"]); self.clean()

    def test_funding_is_charged_at_the_exchange_rate_and_time(self):
        b = self.make(); self.run_min(b, 60); nf = b.m["trade"]["funding"]; self.mk.t = nf - 30_000; self.run_min(b, 3); f = [x for x in self.rows() if x["kind"] == "funding"]
        self.assertEqual(len(f), 1); self.assertEqual(B.ms(f[0]["funding_time_kst"]), nf); self.assertAlmostEqual(f[0]["paid_usdt"], f[0]["qty"] * 100 * .0001); self.clean()

    def test_target_closes_everything_and_stops(self):
        b = self.make(lambda m: 100 * (1 if m < 60 else 1.003 ** (m - 60)), strategy=dict(CFG["strategy"], take_at=0)); self.run_min(b, 240); self.assertEqual(b.m["status"], "target_reached"); self.assertGreaterEqual(b.m["equity"], 1e7); self.assertFalse(b.b.s["pos"]); self.clean()

    def test_end_of_round_closes_before_the_end_and_marks_at_the_end(self):
        b = self.make(); end = b.m["end"] = T0 + 2 * H; self.run_min(b, 125); self.assertEqual(b.m["status"], "round_finished"); self.assertFalse(b.b.s["pos"]); self.clean()
        r = self.rows()[-1]; self.assertEqual(r["reason"], "라운드 종료"); self.assertLess(r["ms"], end); m = self.marks()[-1]; self.assertEqual((m["basis"], B.ms(m["at_kst"])), ("라운드 종료", end))
        self.assertEqual(json.loads(Path(self.d.name, "daily.jsonl").read_text().splitlines()[-1])["equity_krw"], m["equity_krw"]); self.assertEqual(b.m["equity"], m["equity_krw"])

    def test_drawdown_uses_only_start_hour_marks_fills_and_the_end(self):
        b = self.make(lambda m: 100 if not 70 <= m < 75 else 96); self.run_min(b, 100); self.assertTrue(b.m["trade"])      # 정각과 정각 사이에 잠깐 내렸다 돌아옴
        self.assertGreater(b.m["live_mdd"], b.m["mdd"] + .05); self.assertEqual({x["basis"] for x in self.marks()}, {"시작", "체결 직후", "매시 정각"}); self.assertEqual([B.ms(x["at_kst"]) for x in self.marks() if x["basis"] == "매시 정각"], [T0 + H]); self.clean()

    def test_marks_missed_while_offline_are_filled_from_the_candle_that_ended_then(self):
        b = self.make(lambda m: 100 if m < 100 else 101); self.run_min(b, 50); b.flush(); self.mk.t = T0 + 3 * H + 20 * M
        c = B.Bot(b.cfg, self.mk, self.d.name, True, sleep=self.mk.sleep); self.run_min(c, 1); x = [m for m in self.marks() if m["basis"] == "매시 정각"]
        self.assertEqual([B.ms(m["at_kst"]) for m in x], [T0 + H, T0 + 2 * H, T0 + 3 * H]); self.assertTrue(all("끊겨" in m["how"] for m in x)); self.assertEqual([round(m["close_prices"][KX], 6) for m in x], [100, 101, 101]); self.clean()

    def test_krw_rate_is_the_candle_that_ended_just_before(self):
        b = self.make(); self.mk.krw = lambda t: 1300 + (t - T0) / M; self.run_min(b, 65); h = next(m for m in self.marks() if m["basis"] == "매시 정각"); self.assertEqual(h["usdtkrw"]["rate"], 1360)
        for r in self.rows():
            if r["kind"] == "swap": self.assertEqual(r["usdtkrw"]["rate"], 1300 + (r["ms"] // M * M - T0) / M)
        self.clean()

    def test_daily_mark_is_the_0730_value(self):
        b = self.make(); self.mk.t = (self.mk.t // (24 * H)) * 24 * H + 22 * H + 29 * M; b.m["marked"] = self.mk.t; self.run_min(b, 3); d = json.loads(Path(self.d.name, "daily.jsonl").read_text().splitlines()[0]); self.assertEqual(d["at_kst"][11:16], "07:30")
        self.assertEqual([m["basis"] for m in self.marks()].count("07:30"), 1)

    def test_lower_target_from_settings_stops_there(self):
        b = self.make(lambda m: 100 * (1 if m < 60 else 1.003 ** (m - 60)), goal_krw=6_000_000); self.run_min(b, 120); self.assertEqual(b.m["status"], "target_reached"); self.assertTrue(6e6 <= b.m["equity"] < 6.3e6); self.assertEqual([x for x in self.rows() if x["kind"] == "swap"][-1]["reason"], "목표 600만원"); self.clean()

    def test_values_are_still_marked_after_the_target_is_reached(self):
        b = self.make(lambda m: 100 * (1 if m < 60 else 1.003 ** (m - 60)), strategy=dict(CFG["strategy"], take_at=0)); self.run_min(b, 240); self.assertEqual(b.m["status"], "target_reached"); n = len(self.rows()); end = b.m["end"] = T0 + 9 * H
        self.mk.t = end + 17 * M; b.loop(5); self.assertTrue(b.m["closed"]); self.assertEqual(b.m["status"], "target_reached"); self.assertEqual(len(self.rows()), n); self.assertEqual(self.marks()[-1]["basis"], "라운드 종료"); self.clean()

    def test_audit_catches_an_edited_line(self):
        b = self.make(); self.run_min(b, 45); r = self.rows(); r[1]["price"] *= .99; self.assertTrue(audit.audit(r, CFG)[0])

    def test_contest_does_not_start_before_confirmation_or_start_time(self):
        mk = Fake(); keep, argv = B.Live, sys.argv; self.addCleanup(lambda: (setattr(B, "Live", keep), setattr(sys, "argv", argv))); B.Live = lambda: mk
        for cfg in (dict(CFG, confirmed=False, start_kst="2020-01-01T00:00:00+09:00"), dict(CFG, confirmed=True, start_kst="2099-01-01T00:00:00+09:00")):
            f = Path(self.d.name) / "s.json"; f.write_text(json.dumps(cfg)); sys.argv = ["bot.py", "--out", self.d.name + "/real", "--seconds", "1", "--settings", str(f)]; self.assertEqual(B.main(), 0); self.assertFalse((Path(self.d.name) / "real" / "ledger.jsonl").exists())

    def test_job_started_early_waits_and_opens_the_ledger_at_the_exact_time(self):
        mk = Fake(); keep = (B.Live, B.time.sleep, sys.argv); self.addCleanup(lambda: (setattr(B, "Live", keep[0]), setattr(B.time, "sleep", keep[1]), setattr(sys, "argv", keep[2])))
        B.Live = lambda: mk; B.time.sleep = mk.sleep; start = mk.t + 3 * H; keep_loop = B.Bot.loop; self.addCleanup(lambda: setattr(B.Bot, "loop", keep_loop)); B.Bot.loop = lambda s, n, f=None: s.tick()
        f = Path(self.d.name) / "s.json"; f.write_text(json.dumps(dict(CFG, confirmed=True, start_kst=B.iso(start), end_kst=B.iso(start + 168 * H))))
        sys.argv = ["bot.py", "--out", self.d.name + "/real", "--seconds", "1", "--settings", str(f), "--wait", "19000"]; self.assertEqual(B.main(), 0)
        r = [json.loads(x) for x in Path(self.d.name, "real", "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertGreaterEqual(r[0]["ms"], start); self.assertLess(r[0]["ms"], start + 2000); self.assertEqual(r[0]["amount"], 5e6); self.assertNotIn("dry_run", r[-1]); self.assertEqual(audit.audit(r, CFG)[0], [])


if __name__ == "__main__":
    unittest.main()
