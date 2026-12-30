"""가짜 거래소와 가짜 시계로 봇 전체를 돌린다: 시작, 전송 잠금, 진입, 손절, 이익 확정, 청산, 끊김, 이어받기, 확정 전 시작 금지."""
import contextlib, copy, hashlib, io, json, math, shutil, sys, tempfile, time, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1]))
import audit, bot as B, rounds as R, strategy as S
from core import Reject, canon, quote
from market import Gap

CFG = json.loads((Path(__file__).parents[1] / "settings.json").read_text(encoding="utf-8")); H = 3_600_000; M = 60_000
T0 = 1_800_000_000_000 // H * H; X, BTC = "UNI-USDT-SWAP", "BTC-USDT-SWAP"; KX = "binance|UNIUSDT"
NEW = CFG["clarify"]; CFG = dict(CFG, clarify={}, strategy=dict(leverage=5.0, stop_days=1.5, min_stop=.02, max_stop=.18, take_at=1.0, min_score=2.0, reinvest_below=.75))


def rounds(*times, **k):
    """시험용 짧은 라운드들. (시작, 종료) ms를 차례로 받는다."""
    return dict(CFG, rounds=[dict(CFG["rounds"][i], start_kst=B.iso(a), end_kst=B.iso(z)) for i, (a, z) in enumerate(times)], **k)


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
    def usdt_book(self): self.ok(); self.t += 100; return quote("upbit", "USDT", [(1345, 1e6)], [(1346, 1e6)], self.t, self.t)
    lag, up_down, bit_down, empty = 0, False, False, ()                    # 분봉이 늦게 나오는 시간(ms), 업비트·빗썸 장애, 체결이 없던 분(시작 ms)
    def krw_candles(self, name, close, late):
        if self.down or (self.up_down if name == "upbit" else self.bit_down): g = Gap(name + " 끊김"); g.outage = True; raise g
        last = (self.t - self.lag) // M * M - (M if self.lag else 0); n = 12 if late else 5; to = min(last, close + 5 * M if late else last)                              # 아직 닫히지 않은 봉까지 보임
        return [dict(candle_date_time_utc=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(s / 1000)), trade_price=self.krw(s + M) + (0 if name == "upbit" else 1)) for s in [s for s in range(to, to - 600 * M, -M) if s not in self.empty][:n]], self.t      # 거래소처럼 있는 봉만 세어 n개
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
    def fills(self): f = Path(self.d.name, "fill_fx.jsonl"); return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []
    def clean(self):
        bad, _ = audit.audit(self.rows(), CFG); self.assertEqual(bad, []); self.assertEqual(audit.check_marks(self.rows(), self.marks(), CFG, self.fills())[0], [])

    def test_cash_moves_before_any_trade_and_entry_stays_inside_margin(self):
        b = self.make(); self.run_min(b, 14); self.assertIsNone(b.m["trade"]); self.assertEqual(b.b.bal("binance", "USDT"), 0); self.assertTrue(b.b.s["transit"])
        self.run_min(b, 10); r = self.rows(); self.assertEqual([x["kind"] for x in r[:4]], ["deposit", "spot", "transfer_out", "transfer_in"]); self.assertEqual(r[2]["minutes"], 15); self.assertGreaterEqual(r[3]["ms"] - r[2]["ms"], 15 * M); self.assertTrue(all(x["ms"] >= r[3]["ms"] for x in r if x["kind"] == "swap")); self.assertEqual(b.m["trade"]["side"], 1)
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
        b = self.make(lambda m: 100 * (1 if m < 60 else 1.003 ** (m - 60)), strategy=dict(CFG["strategy"], take_at=0)); self.run_min(b, 240); self.assertTrue(b.m["goal_at"]); self.assertGreaterEqual(b.m["equity"], 1e7); self.assertFalse(b.b.s["pos"])
        n = len(self.rows()); self.run_min(b, 130); self.assertEqual(len(self.rows()), n); self.assertEqual(b.m["status"], "running")      # 새 거래 없이 종료 시각까지 평가만 이어 감
        b.m["end"] = self.mk.t + M; self.run_min(b, 2); self.assertEqual(b.m["status"], "round_finished"); self.assertGreaterEqual(b.m["equity"], 1e7); self.assertTrue(b.briefing(self.mk.t)["goal_reached_kst"]); self.clean()

    def test_end_of_round_closes_before_the_end_and_marks_at_the_end(self):
        b = self.make(); end = b.m["end"] = T0 + 2 * H; self.run_min(b, 125); self.assertEqual(b.m["status"], "round_finished"); self.assertFalse(b.b.s["pos"]); self.clean()
        r = self.rows()[-1]; self.assertEqual(r["reason"], "라운드 종료"); self.assertLess(r["ms"], end); m = self.marks()[-1]; self.assertEqual((m["basis"], B.ms(m["at_kst"])), ("라운드 종료", end))
        self.assertEqual(json.loads(Path(self.d.name, "daily.jsonl").read_text().splitlines()[-1])["equity_krw"], m["equity_krw"]); self.assertEqual(b.m["equity"], m["equity_krw"])

    def test_drawdown_uses_only_start_hour_marks_fills_and_the_end(self):
        b = self.make(lambda m: 100 if not 70 <= m < 75 else 96); self.run_min(b, 100); self.assertTrue(b.m["trade"])      # 정각과 정각 사이에 잠깐 내렸다 돌아옴
        self.assertGreater(b.m["live_mdd"], b.m["mdd"] + .05); self.assertEqual({x["basis"] for x in self.marks()}, {"시작", "체결 직후", "매시 정각"}); self.assertTrue(all({"time_kst", "usdtkrw", "equity_krw", "peak_krw", "drawdown_pct"} <= set(x) for x in self.marks())); self.assertEqual([B.ms(x["at_kst"]) for x in self.marks() if x["basis"] == "매시 정각"], [T0 + H]); self.clean()

    def test_marks_missed_while_offline_are_filled_from_the_candle_that_ended_then(self):
        b = self.make(lambda m: 100 if m < 100 else 101); self.run_min(b, 50); b.flush(); self.mk.t = T0 + 3 * H + 20 * M
        c = B.Bot(b.cfg, self.mk, self.d.name, True, sleep=self.mk.sleep); self.run_min(c, 1); x = [m for m in self.marks() if m["basis"] == "매시 정각"]
        self.assertEqual([B.ms(m["at_kst"]) for m in x], [T0 + H, T0 + 2 * H, T0 + 3 * H]); self.assertTrue(all("끊겨" in m["how"] for m in x)); self.assertEqual([round(m["close_prices"][KX], 6) for m in x], [99.99, 100.9899, 100.9899]); self.clean()      # 종가 100, 101, 101에 닫을 때의 벌어짐을 더함

    def test_krw_rate_is_the_candle_that_ended_just_before(self):
        b = self.make(); self.mk.krw = lambda t: 1300 + (t - T0) / M; self.run_min(b, 65); h = next(m for m in self.marks() if m["basis"] == "매시 정각"); self.assertEqual(h["usdtkrw"]["rate"], 1360)
        for r in self.rows():
            if r["kind"] == "swap": self.assertEqual(r["usdtkrw"]["rate"], 1300 + (r["ms"] // M * M - T0) / M)
        self.clean()

    def test_daily_mark_is_the_0730_value(self):
        b = self.make(); self.mk.t = (self.mk.t // (24 * H)) * 24 * H + 22 * H + 29 * M; b.m["marked"] = self.mk.t; self.run_min(b, 3); d = json.loads(Path(self.d.name, "daily.jsonl").read_text().splitlines()[0]); self.assertEqual(d["at_kst"][11:16], "07:30")
        self.assertEqual([m["basis"] for m in self.marks()].count("07:30"), 1)

    def test_lower_target_from_settings_stops_there(self):
        b = self.make(lambda m: 100 * (1 if m < 60 else 1.003 ** (m - 60)), goal_krw=6_000_000); self.run_min(b, 120); self.assertTrue(b.m["goal_at"]); self.assertTrue(6e6 <= b.m["equity"] < 6.3e6); self.assertEqual([x for x in self.rows() if x["kind"] == "swap"][-1]["reason"], "목표 600만원"); self.clean()

    def test_values_are_still_marked_after_the_target_is_reached(self):
        b = self.make(lambda m: 100 * (1 if m < 60 else 1.003 ** (m - 60)), strategy=dict(CFG["strategy"], take_at=0)); self.run_min(b, 240); self.assertTrue(b.m["goal_at"]); n = len(self.rows()); end = b.m["end"] = T0 + 9 * H
        self.mk.t = end + 17 * M; self.run_min(b, 1); self.assertTrue(b.m["closed"]); self.assertEqual(b.m["status"], "round_finished"); self.assertEqual([m["basis"] for m in self.marks()[-3:]], ["매시 정각", "매시 정각", "라운드 종료"]); self.assertEqual(len(self.rows()), n); self.assertEqual(self.marks()[-1]["basis"], "라운드 종료"); self.clean()

    def test_audit_catches_an_edited_line(self):
        b = self.make(); self.run_min(b, 45); r = self.rows(); r[1]["price"] *= .99; self.assertTrue(audit.audit(r, CFG)[0])

    def test_contest_does_not_start_before_confirmation_or_start_time(self):
        mk = Fake(); keep, argv = B.Live, sys.argv; self.addCleanup(lambda: (setattr(B, "Live", keep), setattr(sys, "argv", argv))); B.Live = lambda: mk
        for cfg in (rounds((mk.t - H, mk.t + H), confirmed=False), rounds((mk.t + 9 * H, mk.t + 99 * H))):
            f = Path(self.d.name) / "s.json"; f.write_text(json.dumps(cfg)); sys.argv = ["bot.py", "--out", self.d.name + "/round1", "--seconds", "1", "--settings", str(f)]; self.assertEqual(B.main(), 0); self.assertFalse((Path(self.d.name) / "round1" / "ledger.jsonl").exists())

    def test_job_started_early_waits_and_opens_the_ledger_at_the_exact_time(self):
        mk = Fake(); keep = (B.Live, B.time.sleep, sys.argv); self.addCleanup(lambda: (setattr(B, "Live", keep[0]), setattr(B.time, "sleep", keep[1]), setattr(sys, "argv", keep[2])))
        B.Live = lambda: mk; B.time.sleep = mk.sleep; start = mk.t + 3 * H; keep_loop = B.Bot.loop; self.addCleanup(lambda: setattr(B.Bot, "loop", keep_loop)); B.Bot.loop = lambda s, n, f=None: s.tick()
        f = Path(self.d.name) / "s.json"; f.write_text(json.dumps(rounds((start, start + 168 * H))))
        sys.argv = ["bot.py", "--out", self.d.name + "/round1", "--seconds", "1", "--settings", str(f), "--wait", "19000"]; self.assertEqual(B.main(), 0)
        r = [json.loads(x) for x in Path(self.d.name, "round1", "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertGreaterEqual(r[0]["ms"], start); self.assertLess(r[0]["ms"], start + 2000); self.assertEqual(r[0]["amount"], 5e6); self.assertNotIn("dry_run", r[-1]); self.assertEqual(audit.audit(r, CFG)[0], [])

    def test_funding_due_at_the_closing_time_is_paid_before_the_round_ends(self):
        b = self.make(close_before_end_s=0); self.run_min(b, 60); nf = b.m["trade"]["funding"]; b.m["end"] = nf; self.mk.t = nf - 30_000; late = self.mk.funding_history      # 미리 닫지 못해 종료 시각까지 들고 있던 경우
        self.mk.funding_history = lambda s, since: late(s, since) if self.mk.t > nf + 2 * M else {}                # 확정 요율은 2분 늦게 나옴
        self.run_min(b, 1.2); self.assertFalse(b.b.s["pos"]); self.assertEqual(b.m["status"], "running"); self.run_min(b, 5)
        self.assertEqual(b.m["status"], "round_finished"); r = self.rows(); self.assertEqual(r[-1]["kind"], "funding"); self.assertEqual(B.ms(r[-1]["funding_time_kst"]), nf); self.assertEqual(sum(x["kind"] == "funding" for x in r), 1); self.clean()


class Clarified(Whole):
    """추가 회람 ②③을 켠 봇. 위 시험을 모두 새 기준으로 한 번 더 돌리고, 아래에서 늦음, 장애, 보류를 본다."""
    OPT = dict(mdd_include_0730=True, fx_fixed_60s=True, fx_eval_next_candles=5)
    def setUp(self):
        super().setUp(); global CFG; keep = CFG; CFG = dict(CFG, clarify=self.OPT); self.addCleanup(lambda: globals().update(CFG=keep))
    def st(self, basis=None): return [m["status"] for m in self.marks() if basis in (None, m["basis"])]
    def set(self, **o): global CFG; CFG = dict(CFG, clarify=dict(self.OPT, **o))
    def mdd(self): return audit.check_marks(self.rows(), self.marks(), CFG, self.fills())[1]

    def test_drawdown_uses_only_start_hour_marks_fills_and_the_end(self): super().test_drawdown_uses_only_start_hour_marks_fills_and_the_end()

    def test_marks_missed_while_offline_are_filled_from_the_candle_that_ended_then(self):
        """기한이 지나도록 끊겼던 정각은 앞선 분봉으로 금액을 낸다. 보류로 남기지 않고 낙폭에도 들어간다."""
        b = self.make(lambda m: 100 if m < 100 else 99); self.run_min(b, 50); self.assertTrue(b.m["trade"]); b.flush(); self.mk.t = T0 + 3 * H + 20 * M; self.mk.krw = lambda t: 1345.5 - (t - T0) / M / 1000; c = B.Bot(b.cfg, self.mk, self.d.name, True, sleep=self.mk.sleep); self.run_min(c, 2); x = self.hour()
        self.assertEqual([m["status"] for m in x], ["잠정"] * 3 + ["정산 완료"] * 3); self.assertEqual([(m["usdtkrw"]["earlier"], m["usdtkrw"]["rate"]) for m in x[3:]], [(1, 1345.5 - (60 * h - 1) / 1000) for h in (1, 2, 3)]); self.assertEqual((c.m["tail"], c.m["wait"]), ([], []))
        self.assertGreater(c.m["mdd"], .04); self.assertIn("벌어짐", x[-1]["how"]); self.assertLess(x[-1]["close_prices"][KX], 99); self.assertGreater(x[-1]["close_prices"][KX], 98.9); self.assertAlmostEqual(self.mdd(), c.m["mdd"] * 100, 3); self.clean()

    def test_normal_marks_are_final_at_once_with_the_evidence(self):
        b = self.make(); self.run_min(b, 65); x = next(m for m in self.marks() if m["basis"] == "매시 정각"); self.assertEqual(x["status"], "확정"); f = x["usdtkrw"]; at = T0 + H
        self.assertEqual([B.ms(f[k]) for k in ("basis_kst", "candle_start_kst", "candle_close_kst")], [at, at - M, at]); self.assertLessEqual(B.ms(f["received_kst"]), at + M); self.assertEqual(f["raw"]["trade_price"], f["rate"]); self.clean()

    def test_late_candle_is_provisional_then_settled_with_the_same_candle(self):
        b = self.make(); self.run_min(b, 50); self.mk.krw = lambda t: 1300 + (t - T0) / M; self.mk.lag = 40_000; self.run_min(b, 13); x = [m for m in self.marks() if m["basis"] == "매시 정각"]
        self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); self.assertEqual(x[1]["settles"], x[0]["no"]); self.assertEqual(x[1]["usdtkrw"]["rate"], 1360); r = B.ms(x[1]["usdtkrw"]["received_kst"]) - T0 - H; self.assertTrue(40_000 <= r <= 60_000); self.assertNotEqual(x[0]["usdtkrw"]["rate"], 1360)
        self.assertEqual(b.m["wait"], []); self.assertEqual(b.m["tail"], []); self.clean()

    def hour(self): return [m for m in self.marks() if m["basis"] == "매시 정각"]
    def broken(self, no, f):
        m = self.marks(); x = next(x for x in m if x["no"] == no); f(x, x["usdtkrw"]); return " ".join(audit.check_marks(self.rows(), m, CFG, self.fills())[0])
    def broken_fill(self, f): x = self.fills(); f(x[0], x[0]["usdtkrw"]); return " ".join(audit.check_marks(self.rows(), self.marks(), CFG, x)[0])

    def test_original_candle_after_sixty_seconds_still_wins_for_the_mark(self):
        b = self.make(); self.run_min(b, 58); self.mk.lag = 75_000; self.mk.krw = lambda t: 900 + (t - T0) / M; self.run_min(b, 6); x = self.hour()
        self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); f = x[1]["usdtkrw"]; self.assertEqual((f["rate"], f["used"], f.get("later")), (960, "원래 분봉", None)); self.assertGreater(B.ms(f["received_kst"]), T0 + H + M); self.assertGreater(x[1]["max_drawdown_pct"], 20); self.assertEqual(b.m["wait"], []); self.clean()
        self.assertIn("받을 기한을 넘긴", self.broken(x[1]["no"], lambda m, f: f.update(received_kst=B.iso(T0 + H + 6 * M + 1)))); self.assertEqual(len(self.hour()), 2)

    def test_first_later_candle_confirms_at_once_and_never_changes(self):
        """09:00 평가에서 08:59~09:00 분봉이 없으면 09:00~09:01 분봉. 60초가 지나야 확정한다."""
        b = self.make(); self.run_min(b, 58); self.mk.empty = (T0 + H - M,); self.mk.krw = lambda t: 1300 + (t - T0) / M; self.run_min(b, 5); x = self.hour(); f = x[1]["usdtkrw"]
        self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); self.assertEqual((f["later"], f["rate"], f["used"]), (1, 1361, "이어지는 1번째 분봉")); self.assertEqual(B.ms(f["candle_close_kst"]), T0 + H + M); self.assertTrue(T0 + H + M < B.ms(x[1]["time_kst"]) < T0 + H + M + 15_000)
        self.mk.empty = (); self.run_min(b, 10); self.assertEqual(len(self.hour()), 2); self.assertEqual((b.m["wait"], b.m["tail"]), ([], [])); self.clean()      # 원래 분봉이 나중에 나타나도 그대로
        n = x[1]["no"]; self.assertIn("60초가 지나기 전에", self.broken(n, lambda m, f: m.update(time_kst=B.iso(T0 + H + 50_000)))); self.assertIn("더 빠른 분봉이", self.broken(n, lambda m, f: f["candles_seen_utc"].insert(0, B.iso(T0 + H - M - 9 * H)[:19]))); self.assertIn("고정 분봉이 아닌", self.broken(n, lambda m, f: f.pop("later")))
        self.assertTrue(audit.check_marks(self.rows(), self.marks(), dict(CFG, clarify=dict(self.OPT, fx_eval_next_candles=0)), self.fills())[0])

    def test_a_gap_then_the_third_candle(self):
        b = self.make(); self.run_min(b, 58); self.mk.empty = tuple(T0 + H + k * M for k in (-1, 0, 1)); self.run_min(b, 8); x = self.hour(); f = x[1]["usdtkrw"]
        self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); self.assertEqual((f["later"], B.ms(f["candle_close_kst"])), (3, T0 + H + 3 * M)); self.assertTrue(T0 + H + 3 * M < B.ms(x[1]["time_kst"]) < T0 + H + 3 * M + 15_000); self.assertEqual(len(f["candles_seen_utc"]), 1); self.clean()

    def test_the_fifth_candle_may_come_sixty_seconds_after_it_closes(self):
        for lag, want in ((45_000, dict(later=5)), (75_000, dict(earlier=1))):
            with self.subTest(lag), tempfile.TemporaryDirectory() as d:
                self.d = type("D", (), dict(name=d)); b = self.make(); self.run_min(b, 58); self.mk.lag = lag; self.mk.empty = tuple(T0 + H + k * M for k in range(-1, 4)); self.run_min(b, 9); x = self.hour()
                self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); self.assertEqual({k: x[1]["usdtkrw"][k] for k in ("later", "earlier") if k in x[1]["usdtkrw"]}, want); self.clean()

    def test_all_six_missing_takes_the_latest_earlier_candle_of_the_record(self):
        """원래 분봉과 이어지는 5개, 바로 앞의 두 분봉까지 없으면 그보다 앞의 것. 봇이 마지막으로 받은 값이 아니라 업비트 기록에 있는 것을 쓴다."""
        b = self.make(lambda m: 100 if m < 59 else 97); self.run_min(b, 52); self.mk.krw = lambda t: 1300 + (t - T0) / M; self.mk.empty = tuple(T0 + H + k * M for k in (-3, -2, -1, 0, 1, 2, 3, 4, 5, 6)); self.run_min(b, 25); x = self.hour(); f = x[1]["usdtkrw"]
        self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); self.assertEqual((f["earlier"], f["rate"], B.ms(f["candle_close_kst"])), (3, 1357, T0 + H - 3 * M)); self.assertTrue(T0 + H + 8 * M < B.ms(x[1]["time_kst"]) < T0 + H + 8 * M + 30_000); self.assertAlmostEqual(self.mdd(), b.m["mdd"] * 100, 3); self.assertGreater(b.m["mdd"], .1); self.assertEqual((b.m["wait"], b.m["tail"]), ([], [])); self.clean()
        n = x[1]["no"]; utc = lambda k: B.iso(T0 + H + k * M - 9 * H)[:19]
        self.assertIn("기한이 지나기 전", self.broken(n, lambda m, f: m.update(time_kst=B.iso(T0 + H + 5 * M)))); self.assertIn("건너뜀", self.broken(n, lambda m, f: f["candles_seen_utc"].insert(1, utc(-2)))); self.assertIn("자리를 지나기 전", self.broken(n, lambda m, f: f.update(record_reached_utc=utc(5), candles_seen_utc=f["candles_seen_utc"][:1])))
        self.assertIn("기한 안에 받은", self.broken(n, lambda m, f: f.update(received_kst=B.iso(T0 + H + 5 * M)))); self.assertIn("고정 분봉이 아닌", self.broken(n, lambda m, f: f.pop("earlier"))); self.run_min(b, 45); self.clean(); self.assertIn("정산이 없음", " ".join(audit.check_marks(self.rows(), [m for m in self.marks() if m["no"] != n], CFG, self.fills())[0]))

    def test_the_earlier_candle_waits_until_the_record_has_moved_past(self):
        """업비트 기록이 통째로 늦으면, 지금 보이는 마지막 봉이 앞선 분봉이라는 증거가 없다. 원래 자리 뒤의 봉이 보일 때까지 기다린다."""
        b = self.make(); self.run_min(b, 58); self.mk.empty = (T0 + H - M,); self.mk.lag = 10 * M; self.run_min(b, 10); self.assertEqual([m["status"] for m in self.hour()], ["잠정"]); self.mk.lag = 0; self.run_min(b, 1); x = self.hour()
        self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); self.assertEqual(x[1]["usdtkrw"]["earlier"], 1); self.clean()

    def test_a_fill_in_the_gap_takes_the_earlier_candle_and_never_a_later_one(self):
        b = self.make(lambda m: 100 if m < 55 else 90); self.run_min(b, 50); self.mk.empty = tuple(T0 + k * M for k in (52, 53, 54, 55)); self.mk.krw = lambda t: 1300 + (t - T0) / M; self.run_min(b, 10); self.assertFalse(b.b.s["pos"])
        sold = [r for r in self.rows() if r["kind"] == "swap" and r["reduce_only"]]; self.assertTrue(all(r["usdtkrw"]["status"] == "잠정" and B.ms(r["usdtkrw"]["candle_close_kst"]) <= r["ms"] and "later" not in r["usdtkrw"] for r in sold))
        f = self.fills(); self.assertEqual([x["ledger_n"] for x in f], [r["n"] for r in sold]); y = f[0]["usdtkrw"]; self.assertEqual((y["earlier"], y["rate"], B.ms(y["candle_close_kst"])), (3, 1352, T0 + 52 * M)); self.assertLess(B.ms(f[0]["time_kst"]) - sold[0]["ms"], 160_000)
        s = [m for m in self.marks() if m["ledger_n"] == sold[0]["n"] and m["basis"] == "체결 직후"]; self.assertEqual([m["status"] for m in s], ["잠정", "정산 완료"]); self.assertGreaterEqual(s[1]["usdtkrw"]["later"], 1); self.assertEqual(b.m["fills"], []); self.clean()      # 같은 시각의 평가는 이어지는 분봉을 쓴다
        self.run_min(b, 65); f = self.fills(); self.clean(); self.assertIn("쓸 수 없는 뒤 분봉", self.broken_fill(lambda m, x: x.update(dict(s[1]["usdtkrw"])))); self.assertIn("기한이 지나기 전", self.broken_fill(lambda m, x: m.update(time_kst=B.iso(sold[0]["ms"] + 30_000)))); self.assertIn("두 번 정산함", " ".join(audit.check_marks(self.rows(), self.marks(), CFG, f + f[:1])[0])); self.assertIn("잠정인데 정산이 없음", " ".join(audit.check_marks(self.rows(), self.marks(), CFG, f[1:])[0]))
        r = self.rows(); r[sold[0]["n"] - 1]["usdtkrw"] = dict(s[1]["usdtkrw"], status="확정"); self.assertTrue(audit.check_marks(r, self.marks(), CFG, f)[0])

    def test_a_late_rate_for_a_fill_counts_only_within_sixty_seconds(self):
        for lag, want in ((50_000, None), (110_000, 1)):
            with self.subTest(lag), tempfile.TemporaryDirectory() as d:
                self.d = type("D", (), dict(name=d)); b = self.make(lambda m: 100 if m < 55 else 90); self.run_min(b, 54.5); self.mk.lag = lag; self.run_min(b, 6); f = self.fills(); n = [r["n"] for r in self.rows() if r["kind"] == "swap" and r["reduce_only"]]
                self.assertEqual([x["ledger_n"] for x in f], n); self.assertEqual(f[0]["usdtkrw"].get("earlier"), want); s = [m for m in self.marks() if m["ledger_n"] == n[0] and m["basis"] == "체결 직후"]; self.assertEqual(s[1]["usdtkrw"]["used"], "원래 분봉"); self.clean()      # 평가는 60초 뒤에 온 원래 분봉도 쓴다

    def test_restart_while_a_fill_waits(self):
        b = self.make(lambda m: 100 if m < 55 else 90); self.run_min(b, 54.5); self.mk.lag = 58_000; self.mk.empty = tuple(T0 + k * M for k in (54, 55)); self.run_min(b, 1); n = [p["ledger_n"] for p in b.m["fills"]]; self.assertTrue(n); b.flush()
        self.mk.lag = 0; self.mk.t += 40 * M; c = B.Bot(b.cfg, self.mk, self.d.name, True, sleep=self.mk.sleep); self.run_min(c, 2); f = self.fills(); self.assertEqual([x["ledger_n"] for x in f if x["ledger_n"] in n and x["usdtkrw"]["earlier"] >= 1], n); self.assertEqual((c.m["fills"], c.m["wait"]), ([], [])); self.clean()

    def test_an_outage_past_the_limit_waits_for_upbit_and_uses_the_earlier_candle(self):
        b = self.make(); self.run_min(b, 59.5); self.mk.up_down = self.mk.bit_down = True; self.run_min(b, 12); self.mk.bit_down = False; self.run_min(b, 2); self.assertEqual([m["status"] for m in self.hour()], ["잠정"]); self.mk.up_down = False; self.run_min(b, 1); x = self.hour()      # 앞선 분봉은 업비트 기록에서만 찾는다
        self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); self.assertEqual((x[1]["usdtkrw"]["earlier"], x[1]["usdtkrw"]["source"][:5]), (1, "upbit")); self.clean()

    def test_restart_while_waiting_goes_on_with_the_same_order(self):
        for empty, want in (((), None), ((-1,), 1), ((-1, 0, 1), 3)):
            with self.subTest(empty), tempfile.TemporaryDirectory() as d:
                self.d = type("D", (), dict(name=d)); b = self.make(); self.run_min(b, 58); self.mk.lag = 58_000; self.mk.empty = tuple(T0 + H + k * M for k in empty); self.run_min(b, 2.3); self.assertEqual(len(b.m["wait"]), 1); b.flush()
                self.mk.lag = 0; self.mk.t = T0 + H + 3 * M + 20_000; c = B.Bot(b.cfg, self.mk, self.d.name, True, sleep=self.mk.sleep); self.run_min(c, 1); x = self.hour()
                self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); self.assertEqual(x[1]["usdtkrw"].get("later"), want); self.assertEqual(c.m["wait"], []); self.clean()

    def test_a_missed_hour_within_the_limit_is_confirmed_after_the_restart(self):
        b = self.make(); self.run_min(b, 58); b.flush(); self.mk.t = T0 + H + 4 * M; self.mk.krw = lambda t: 1300 + (t - T0) / M; c = B.Bot(b.cfg, self.mk, self.d.name, True, sleep=self.mk.sleep); self.run_min(c, 1); x = self.hour()
        self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); self.assertEqual(x[1]["usdtkrw"]["rate"], 1360); self.assertLessEqual(B.ms(x[0]["usdtkrw"]["candle_close_kst"]), T0 + H); self.assertIn("벌어짐", x[1]["how"]); self.clean()

    def test_an_answer_that_does_not_reach_back_is_no_proof_of_absence(self):
        """4분 뒤의 새 분봉을 물은 답에는 최근 5개만 들어 있어 원래 분봉의 자리까지 가지 않는다. 그것만 보고 뒤 분봉으로 확정하면 안 된다."""
        from fxdesk import Desk
        mk = Fake(); d = Desk(mk, later=5); mk.t = T0 + 4 * M + 10_000; d.want = [T0]; d.take(T0 + 4 * M, "upbit", mk.krw_candles("upbit", T0 + 4 * M, False)); self.assertIsNone(d.pick(T0, mk.t)); d.poke(mk.t, [T0]); self.assertEqual(d.pick(T0, mk.t)["used"], "원래 분봉")

    def test_both_exchanges_down_then_the_original_is_taken_when_they_return(self):
        b = self.make(); self.run_min(b, 59.5); self.mk.up_down = self.mk.bit_down = True; self.run_min(b, 3); self.assertEqual([m["status"] for m in self.hour()], ["잠정"]); self.mk.up_down = False; self.run_min(b, 1); x = self.hour()
        self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); self.assertEqual((x[1]["usdtkrw"]["used"], x[1]["usdtkrw"]["source"][:5]), ("원래 분봉", "upbit")); self.clean()

    def test_end_of_round_follows_the_same_order(self):
        for empty, want, rate in (((-1,), dict(later=1), 1421), (range(-1, 5), dict(earlier=1), 1419)):
            with self.subTest(want), tempfile.TemporaryDirectory() as d:
                self.d = type("D", (), dict(name=d)); b = self.make(); end = b.m["end"] = T0 + 2 * H; self.run_min(b, 115); self.mk.krw = lambda t: 1300 + (t - T0) / M; self.mk.empty = tuple(end + k * M for k in empty); self.run_min(b, 20); x = [m for m in self.marks() if m["basis"] == "라운드 종료"]
                self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); f = x[1]["usdtkrw"]; self.assertEqual(({k: f[k] for k in ("later", "earlier") if k in f}, f["rate"]), (want, rate)); self.assertEqual((b.m["status"], b.m["equity"]), ("round_finished", x[1]["equity_krw"])); self.clean()

    def test_bithumb_only_with_evidence_that_upbit_is_down(self):
        b = self.make(); self.run_min(b, 59.5); self.mk.up_down = True; self.run_min(b, 2); x = [m for m in self.marks() if m["basis"] == "매시 정각"]
        self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); f = x[1]["usdtkrw"]; self.assertTrue(f["source"].startswith("bithumb")); self.assertGreaterEqual(len(f["upbit_outage"]), 3); self.assertGreaterEqual(B.ms(f["upbit_outage"][-1]["at_kst"]) - B.ms(f["upbit_outage"][0]["at_kst"]), 10_000); self.clean()
        m = self.marks(); m[-1]["usdtkrw"].pop("upbit_outage"); y = next(i for i, z in enumerate(m) if z["status"] == "정산 완료" and z["usdtkrw"]["source"].startswith("bithumb")); m[y]["usdtkrw"].pop("upbit_outage", None); self.assertIn("장애 증빙 없이", " ".join(audit.check_marks(self.rows(), m, CFG)[0]))

    def test_common_rule_takes_one_server_error_as_evidence_and_our_bot_wants_more(self):
        for own, n in ((dict(fx_outage_failures=1, fx_outage_ms=0), 1), (CFG["own_limits"], 3)):
            with self.subTest(n), tempfile.TemporaryDirectory() as d:
                self.d = type("D", (), dict(name=d)); b = self.make(own_limits=own); self.run_min(b, 59.5); self.mk.up_down = True; self.run_min(b, 2); f = [m for m in self.marks() if m["basis"] == "매시 정각"][-1]["usdtkrw"]
                self.assertTrue(f["source"].startswith("bithumb")); self.assertEqual(len(f["upbit_outage"]) >= 3, n == 3); self.assertEqual(audit.check_marks(self.rows(), self.marks(), dict(CFG, own_limits=own), self.fills())[0], [])
                if n == 1: self.assertTrue(audit.check_marks(self.rows(), self.marks(), CFG, self.fills())[0])

    def test_without_accepted_transfer_evidence_the_round_stays_in_cash(self):
        b = self.make(funding_in=dict(CFG["funding_in"], allowed=False)); self.run_min(b, 90); self.assertEqual([r["kind"] for r in self.rows()], ["deposit"]); self.assertEqual(b.m["equity"], 5_000_000); self.assertIn("전송이 제외", " ".join(b.briefing(self.mk.t)["notes"])); self.clean()

    def test_stop_and_fill_go_on_while_the_rate_is_late_and_later_marks_are_recounted_in_order(self):
        b = self.make(lambda m: 100 if m < 55 else 90); self.run_min(b, 54.5); self.mk.lag = 50_000; self.run_min(b, 5); self.assertFalse(b.b.s["pos"])
        sold = [r for r in self.rows() if r["kind"] == "swap" and r["reduce_only"]]; self.assertLess(sold[0]["ms"], T0 + 55 * M + 10_000); self.assertEqual(sold[0]["usdtkrw"]["status"], "잠정"); s = [m for m in self.marks() if m["ledger_n"] == sold[-1]["n"]]; self.assertEqual([m["status"] for m in s], ["잠정", "정산 완료"]); self.assertGreater(b.m["mdd"], .4); self.clean()

    def test_end_of_round_waits_for_its_candle_and_the_final_value_uses_it(self):
        b = self.make(); end = b.m["end"] = T0 + 2 * H; self.run_min(b, 115); self.mk.krw = lambda t: 1345.5 + (0 if t < end else 5) + (0 if t <= end else 50); self.mk.lag = 25_000; self.run_min(b, 6); x = [m for m in self.marks() if m["basis"] == "라운드 종료"]
        self.assertEqual([m["status"] for m in x], ["잠정", "정산 완료"]); self.assertEqual(x[1]["usdtkrw"]["rate"], 1350.5); self.assertEqual((b.m["status"], b.m["equity"]), ("round_finished", x[1]["equity_krw"])); d = [json.loads(y) for y in Path(self.d.name, "daily.jsonl").read_text().splitlines()]; self.assertEqual([y["status"] for y in d], ["잠정", "정산 완료"]); self.clean()

    def test_audit_rejects_the_wrong_candle_or_a_late_receipt(self):
        b = self.make(); self.run_min(b, 65); m = self.marks(); i = next(i for i, x in enumerate(m) if x["basis"] == "매시 정각")
        def broken(f): x = copy.deepcopy(m); f(x[i]["usdtkrw"]); return " ".join(audit.check_marks(self.rows(), x, CFG)[0])
        self.assertIn("받을 기한을 넘긴", broken(lambda f: f.update(received_kst=B.iso(T0 + H + M + 1)))); self.assertIn("원본 증빙과 다름", broken(lambda f: f["raw"].update(trade_price=1)))
        def older(f): f["raw"]["candle_date_time_utc"] = "2027-01-15T08:58:00"; f.update(candle_start_kst=B.iso(T0 + H - 2 * M), candle_close_kst=B.iso(T0 + H - M))
        self.assertEqual(time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime((T0 + H - 2 * M) / 1000)), "2027-01-15T08:58:00"); self.assertIn("고정 분봉이 아닌", broken(older))

    def test_circular_example_for_0730(self):
        """회람 ②의 예: 07:30을 빼면 A 0% B 1%라 A가 앞서고, 넣으면 A 2% B 1%라 B가 앞선다. 수익률 차이는 0.8%p."""
        def run(on, series):
            with tempfile.TemporaryDirectory() as d:
                self.set(mdd_include_0730=on); mk = Fake(); b = B.Bot(CFG, mk, d, True, sleep=mk.sleep); b.start(mk.t, T0 + 168 * H)
                for basis, eq in series: mk.t += 10 * M; b.desk.poke(mk.t, [mk.t // M * M]); b.point(basis, eq, mk.t, b.fx_of(mk.t))
                return eq / 5e6 - 1, round(b.m["mdd"], 10)
        A, C = [("매시 정각", 5e6), ("07:30", 4.9e6), ("라운드 종료", 5.04e6)], [("매시 정각", 4.95e6), ("07:30", 5e6), ("라운드 종료", 5e6)]
        for on, want, first in ((False, (0, .01), "A"), (True, (.02, .01), "B")):
            a, c = run(on, A), run(on, C); self.assertEqual((a[1], c[1]), want); self.assertAlmostEqual(a[0] - c[0], .008); self.assertEqual("A" if a[1] < c[1] else "B", first)


class Rounds(unittest.TestCase):
    """본선 세 라운드: 일정, 라운드 고르기, 원장 분리."""
    def setUp(self): self.d = tempfile.TemporaryDirectory(); self.addCleanup(self.d.cleanup); self.root = Path(self.d.name)
    def put(self, name, status): (self.root / name).mkdir(exist_ok=True); (self.root / name / "state.json").write_text(json.dumps(dict(bot=dict(status=status))))

    def test_schedule_and_points_match_the_agreement(self):
        t = [(r["start_kst"], r["end_kst"], r["points"]) for r in CFG["rounds"]]
        self.assertEqual(t, [("2027-01-03T09:00:00+09:00", "2027-01-10T09:00:00+09:00", [5, 4, 3, 2, 1]), ("2027-01-11T09:00:00+09:00", "2027-01-18T09:00:00+09:00", [10, 8, 6, 4, 2]),
                             ("2027-01-19T09:00:00+09:00", "2027-01-26T09:00:00+09:00", [15, 12, 9, 6, 3])])
        self.assertEqual(CFG["start_krw"], 5_000_000); self.assertEqual(len({r["ledger"] for r in CFG["rounds"]}), 3)

    def test_pick_follows_the_calendar(self):
        at = lambda x: (R.pick(CFG, self.root, B.ms(x + "+09:00")) or dict(ledger=None))["ledger"]
        self.assertEqual(at("2027-01-02T10:00:00"), "round1"); self.put("round1", "running"); self.assertEqual(at("2027-01-10T09:00:30"), "round1")      # 종료 직후에도 1라운드를 마무리
        self.put("round1", "round_finished"); self.assertEqual(at("2027-01-10T09:05:00"), "round2"); self.assertEqual(at("2027-01-11T09:00:00"), "round2")
        self.put("round2", "eliminated"); self.assertEqual(at("2027-01-13T00:00:00"), "round3"); self.put("round3", "round_finished"); self.assertIsNone(at("2027-01-26T09:01:00"))

    def test_a_missed_or_stuck_round_does_not_block_the_next_one(self):
        at = lambda x: (R.pick(CFG, self.root, B.ms(x + "+09:00")) or dict(ledger=None))["ledger"]
        self.assertEqual(at("2027-01-10T09:00:00"), "round2"); self.put("round1", "running"); self.assertEqual(at("2027-01-11T08:59:59"), "round1"); self.assertEqual(at("2027-01-11T09:00:00"), "round2")
        (self.root / "round2").mkdir(); (self.root / "round2" / "ledger.jsonl").write_text("{}\n"); self.assertEqual(R.status(self.root / "round2"), "broken"); self.assertEqual(at("2027-01-19T09:00:00"), "round3")

    def main(self, mk, cfg, name, until):
        """봇의 main을 그대로 부른다. 가짜 시계가 until에 닿으면 작업이 끝난 것으로 본다."""
        keep = (B.Live, B.time.sleep, sys.argv, B.Bot.loop); f = self.root / "s.json"; f.write_text(json.dumps(cfg))
        def loop(s, n, stop=None):
            s.sleep = mk.sleep
            while mk.t < until and s.m["status"] == "running":
                s.tick(); mk.sleep(2 if s.m["trade"] else 20)
            s.flush()
        try:
            B.Live, B.time.sleep, B.Bot.loop = (lambda: mk), mk.sleep, loop; sys.argv = ["bot.py", "--out", str(self.root / name), "--seconds", "9", "--wait", "99999", "--settings", str(f)]
            with contextlib.redirect_stdout(io.StringIO()): return B.main()
        finally:
            B.Live, B.time.sleep, sys.argv, B.Bot.loop = keep
    def rows(self, name): return [json.loads(x) for x in (self.root / name / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_three_rounds_run_in_order_with_nothing_carried_over(self):
        mk = Fake(lambda m: 100 * (1 + .0002 * m) if m < 200 else 104 - .02 * (m - 200)); a = T0 + 10 * M; w = [(a, a + 90 * M), (a + 120 * M, a + 210 * M), (a + 240 * M, a + 330 * M)]; cfg = rounds(*w); before = {}
        for i, (s, e) in enumerate(w, 1):
            r = R.pick(cfg, self.root, mk.t); self.assertEqual(r["ledger"], f"round{i}"); self.main(mk, cfg, r["ledger"], e - 5 * M)
            x = json.loads((self.root / r["ledger"] / "state.json").read_text(encoding="utf-8")); self.assertTrue(x["book"]["pos"])          # 종료 직전까지 포지션을 들고 있음
            self.main(mk, cfg, r["ledger"], e + 5 * M); x = json.loads((self.root / r["ledger"] / "state.json").read_text(encoding="utf-8")); rows = self.rows(r["ledger"])
            self.assertEqual((x["bot"]["status"], x["bot"]["round"], x["book"]["pos"]), ("round_finished", i, {}))
            d = rows[0]; self.assertEqual((d["n"], d["prev"], d["kind"], d["amount"], d["balances"], d["positions"], d["in_transit"]), (1, "0" * 64, "deposit", 5e6, {"upbit": {"KRW": 5e6}}, {}, []))
            self.assertGreaterEqual(d["ms"], s); self.assertLess(d["ms"], s + 2000); self.assertEqual(sum(y["kind"] == "deposit" for y in rows), 1); self.assertIn(f"본선 {i}라운드", d["reason"])
            last = [y for y in rows if y["kind"] == "swap"][-1]; self.assertEqual(last["reason"], "라운드 종료"); self.assertLess(last["ms"], e)
            b = json.loads((self.root / r["ledger"] / "equity.csv").read_text(encoding="utf-8").splitlines()[1].split(",")[1]); self.assertAlmostEqual(b, 5_000_000, delta=20_000)      # 첫 평가는 500만원에서 USDT를 산 비용만 뺀 값
            self.assertLess(x["bot"]["mdd"], .2); self.assertNotEqual(x["bot"]["equity"], 5_000_000); self.assertEqual(audit.audit(rows, cfg, (s, e))[0], [])
            for n, old in before.items(): self.assertEqual((self.root / n / "ledger.jsonl").read_bytes(), old)                                  # 앞 라운드 원장은 그대로
            before[r["ledger"]] = (self.root / r["ledger"] / "ledger.jsonl").read_bytes()
        self.assertIsNone(R.pick(cfg, self.root, mk.t))

    def test_a_ledger_from_another_round_is_refused(self):
        mk = Fake(); cfg = rounds((mk.t, mk.t + 60 * M), (mk.t + 90 * M, mk.t + 150 * M)); self.main(mk, cfg, "round1", mk.t + 40 * M); shutil.copytree(self.root / "round1", self.root / "round2"); mk.t += 60 * M; n = len(self.rows("round2"))
        with self.assertRaises(SystemExit): self.main(mk, cfg, "round2", mk.t + 40 * M)
        self.assertEqual(len(self.rows("round2")), n); (self.root / "round2" / "state.json").unlink()
        with self.assertRaises(SystemExit): self.main(mk, cfg, "round2", mk.t + 40 * M)
        with self.assertRaises(SystemExit): self.main(mk, cfg, "other", mk.t + 40 * M)

    def test_audit_finds_money_or_positions_brought_from_an_earlier_round(self):
        mk = Fake(); cfg = rounds((mk.t, mk.t + 60 * M)); s = mk.t; self.main(mk, cfg, "round1", mk.t + 40 * M); r = self.rows("round1"); self.assertEqual(audit.audit(r, cfg, (s, s + 60 * M))[0], [])
        def broken(f, win=(s, s + 60 * M)):
            x = copy.deepcopy(r); f(x); prev = "0" * 64
            for y in x:                                                    # 해시까지 새로 맞춰도 드러나야 한다
                y["prev"] = prev; y.pop("hash"); prev = y["hash"] = hashlib.sha256(canon(y).encode()).hexdigest()
            return " ".join(audit.audit(x, cfg, win)[0])
        self.assertIn("시작 금액이 다름", broken(lambda x: x[0].update(amount=7e6))); self.assertIn("출처가 없음", broken(lambda x: x[0]["balances"].update(binance={"USDT": 100.0})))
        self.assertIn("포지션이 다름", broken(lambda x: x[0]["positions"].update({KX: dict(qty=1, entry=100)}))); self.assertIn("시작 전의 줄", broken(lambda x: None, (s + M, s + 60 * M))); self.assertIn("종료 뒤의 새 거래", broken(lambda x: None, (s, s + 10 * M)))


if __name__ == "__main__":
    unittest.main()
