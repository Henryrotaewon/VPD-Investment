"""오로라의 독립 감사(2026-12-30)에서 나온 경우: 펀딩, 끊김 중의 위험관리, 재시작, 평가, 늦은 개막."""
import contextlib, io, json, os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).parents[1])); sys.path.insert(0, str(Path(__file__).parent))
import audit, bot as B, test_bot as T_
from core import Reject, quote
from market import Gap
from test_bot import H, KX, M, T0, X, Fake

CFG = dict(T_.CFG, clarify=dict(mdd_include_0730=True, fx_fixed_60s=True, fx_eval_next_candles=5))


class Base(unittest.TestCase):
    def setUp(self): self.d = tempfile.TemporaryDirectory(); self.addCleanup(self.d.cleanup)
    def make(self, path=lambda m: 100.0, **k): self.mk = Fake(path); b = B.Bot(dict(CFG, **k), self.mk, self.d.name, True, sleep=self.mk.sleep); b.start(self.mk.t, T0 + 168 * H); return b
    def again(self, b): return B.Bot(b.cfg, self.mk, self.d.name, True, sleep=self.mk.sleep)
    def go(self, b, m):
        end = self.mk.t + m * M
        while self.mk.t < end and b.m["status"] == "running":
            try: b.tick()
            except (Gap, Reject): b.flush()
            self.mk.sleep(2 if b.m["trade"] else 20)
    def read(self, n): f = Path(self.d.name, n); return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []
    rows = lambda s: s.read("ledger.jsonl"); marks = lambda s: s.read("marks.jsonl")
    def kind(self, k): return [x for x in self.rows() if x["kind"] == k]
    def clean(self): self.assertEqual(audit.audit(self.rows(), CFG)[0], []); self.assertEqual(audit.check_marks(self.rows(), self.marks(), CFG, self.read("fill_fx.jsonl"))[0], [])


class Funding(Base):
    def ready(self, **k): b = self.make(**k); self.go(b, 60); self.assertTrue(b.m["trade"]); self.nf = b.m["trade"]["funding"]; self.mk.t = self.nf - 20_000; return b
    def down(self, name, until):
        f = getattr(self.mk, name)
        def g(*a, **k):
            if self.mk.t < until and (name != "candles" or k.get("mark")): raise Gap("끊김")
            return f(*a, **k)
        setattr(self.mk, name, g)

    def test_next_time_outage_does_not_charge_twice(self):
        b = self.ready(); self.down("next_funding", self.nf + 5 * M); self.go(b, 10); f = self.kind("funding"); self.assertEqual(len(f), 1); self.assertEqual(B.ms(f[0]["funding_time_kst"]), self.nf); self.assertEqual((b.m["due"], b.m["trade"]["funding"], b.m["trade"]["guess"]), ([], self.nf + 8 * H, False)); self.clean()

    def test_history_that_comes_three_hours_late_is_still_charged_at_the_settlement_price(self):
        b = self.ready(path=lambda m: 100 + (m > 8 * 60 + 5) * .5); self.nf0 = self.nf; self.down("funding_history", self.nf + 3 * H); self.go(b, 60 * 3 + 5); f = self.kind("funding"); self.assertEqual(len(f), 1); self.assertEqual(f[0]["mark"], 100); self.assertEqual(f[0]["proof"]["realized_rate"], .0001); self.clean()

    def test_missing_settlement_candle_waits_instead_of_using_an_older_price(self):
        b = self.ready(); c = self.mk.candles; self.mk.candles = lambda s, bar, since=None, limit=100, mark=False: [r for r in c(s, bar, since, limit, mark) if not (mark and r[0] == self.nf and self.mk.t < self.nf + 20 * M)]
        self.go(b, 10); self.assertEqual(self.kind("funding"), []); self.assertEqual(len(b.m["due"]), 1); self.go(b, 15); self.assertEqual(len(self.kind("funding")), 1); self.assertEqual(self.kind("funding")[0]["mark"], 100); self.clean()

    def test_stops_and_marks_keep_running_while_funding_is_down(self):
        b = self.ready(path=lambda m: 100 if m < 8 * 60 + 3 else 85); start = self.nf; self.down("funding_history", start + H); self.down("next_funding", start + H); self.go(b, 8)
        self.assertFalse(b.b.s["pos"]); r = [x for x in self.kind("swap") if x["reduce_only"]]; self.assertLess(r[-1]["ms"], start + 5 * M); self.assertIn(start, [B.ms(m["at_kst"]) for m in self.marks() if m["basis"] == "매시 정각"]); q = -sum(x["qty"] * (-1 if x["side"] == "buy" else 1) for x in self.kind("swap") if not x["reduce_only"])
        self.go(b, 60); f = self.kind("funding"); self.assertEqual(len(f), 1); self.assertAlmostEqual(f[0]["qty"], q); self.clean()                                                                        # 닫은 뒤에도 정산 때의 수량으로 낸다

    def test_settlements_during_a_long_outage_are_all_found(self):
        b = self.ready(); every = lambda t: [x for x in range(-(-t // H) * H, self.mk.t + 1, H)]; self.mk.funding_history = lambda s, since: {t: .0001 for t in every(since)}; self.mk.next_funding = lambda s: ((self.mk.t // H + 1) * H, .0001); b.flush(); self.mk.t = self.nf + 3 * H + 10 * M      # 정산 간격이 1시간으로 바뀐 동안 작업이 꺼져 있었음
        c = self.again(b); self.go(c, 3); self.assertEqual([B.ms(x["funding_time_kst"]) for x in self.kind("funding")], [self.nf + k * H for k in range(4)]); self.assertEqual(c.m["due"], []); self.clean()

    def test_guessed_times_without_a_settlement_are_dropped(self):
        b = self.ready(); self.down("next_funding", self.nf + 2 * H + M); self.go(b, 60 * 2 + 5); self.assertEqual(len(self.kind("funding")), 1); self.assertEqual([d["since"] for d in b.m["due"]], [self.nf + H, self.nf + 2 * H]); self.mk.t = self.nf + 8 * H - 10_000; self.go(b, 3)
        self.assertEqual([B.ms(x["funding_time_kst"]) for x in self.kind("funding")], [self.nf, self.nf + 8 * H]); self.assertEqual(b.m["due"], []); self.clean()


class Restart(Base):
    def crash(self, b, step):
        """flush의 step번째 디스크 쓰기에서 작업이 죽는다."""
        n = [0]; keep = (B.solid, B.put)
        def wrap(f):
            def g(*a, **k):
                n[0] += 1
                if n[0] == step: raise OSError("작업이 죽음")
                return f(*a, **k)
            return g
        with patch.object(B, "solid", wrap(keep[0])), patch.object(B, "put", wrap(keep[1])):
            with self.assertRaises(OSError): b.flush()
        return n[0]

    def test_dying_at_any_point_of_a_save_loses_and_repeats_nothing(self):
        for step in (1, 2, 3, 4, 5):
            with self.subTest(step), tempfile.TemporaryDirectory() as d:
                self.d = type("D", (), dict(name=d)); b = self.make(); self.go(b, 1); n = len(self.rows()); k = len(self.marks()); b.b.deposit(self.mk.t, "upbit", "X", 1.0, "시험"); b.log("marks.jsonl", dict(시험=1)); b.log("fill_fx.jsonl", dict(시험=2)); self.crash(b, step)
                c = self.again(b); kept = step > 1                                   # 저널을 다 쓰기 전에 죽으면 그 줄은 없던 일, 다 쓴 뒤면 모두 살아난다
                self.assertEqual((len(self.rows()), len(self.marks()), len(self.read("fill_fx.jsonl")), c.b.bal("upbit", "X"), c.b.s["n"]), (n + kept, k + kept, int(kept), float(kept), n + kept)); c2 = self.again(c); self.assertEqual(c2.b.s, c.b.s); self.assertFalse(Path(d, "journal.json").exists())

    def test_a_half_written_line_is_finished_from_the_journal(self):
        b = self.make(); self.go(b, 1); b.b.deposit(self.mk.t, "upbit", "X", 1.0, "시험"); self.crash(b, 3 if len(b.box) else 2); f = Path(self.d.name, "ledger.jsonl"); whole = f.read_bytes(); n = whole.count(b"\n"); f.write_bytes(whole + b'{"n": 99, "ti'); c = self.again(b); self.assertEqual(len(self.rows()), n + 1); self.assertEqual(c.b.bal("upbit", "X"), 1)

    def test_an_edited_ledger_still_stops(self):
        b = self.make(); self.go(b, 1); f = Path(self.d.name, "ledger.jsonl"); f.write_text(f.read_text(encoding="utf-8") + "{}\n", encoding="utf-8")
        with self.assertRaises((SystemExit, KeyError)): self.again(b)

    def test_fill_rate_is_settled_once_even_if_the_job_dies_there(self):
        b = self.make(lambda m: 100 if m < 55 else 90); self.go(b, 50); self.mk.empty = tuple(T0 + k * M for k in (54, 55, 56)); real = B.Bot.flush; hit = [0]
        def flush(s):
            if any(k == "fill_fx.jsonl" for k in s.box) and not hit[0]:
                hit[0] = 1; self.crash(s, 3); raise KeyboardInterrupt
            return real(s)
        with patch.object(B.Bot, "flush", flush):
            with self.assertRaises(KeyboardInterrupt): self.go(b, 12)
        c = self.again(b); self.go(c, 12); f = [x["ledger_n"] for x in self.read("fill_fx.jsonl")]; self.assertTrue(f); self.assertEqual(len(f), len(set(f))); self.assertEqual(c.m["fills"], []); self.clean()

    def test_a_candle_received_in_time_survives_the_restart(self):
        """체결 뒤 60초 안에 원래 분봉을 받았지만 아직 적기 전에 작업이 바뀐 경우. 다음 작업이 늦게 다시 받아도 제때 받은 값을 쓴다."""
        b = self.make(); at = T0 + 5 * M; self.mk.t = at + 5_000; b.desk.take(at, "upbit", self.mk.krw_candles("upbit", at, False)); self.assertFalse(b.desk.late(at)); b.m["fills"].append(dict(ledger_n=1, at=at)); b.flush(); self.mk.t = at + 4 * M; self.mk.krw = lambda t: 999.0
        c = self.again(b); f = c.desk.pick_fill(at, self.mk.t); self.assertEqual((f["rate"], f["used"]), (1345.5, "원래 분봉")); self.assertLessEqual(f["received_ms"], at + M)

    def test_dying_right_after_the_last_closing_fill_is_picked_up(self):
        b = self.make(lambda m: 100 if m < 55 else 90); real = B.Bot.after_fill
        def die(s, *a, **k):
            if s.m["trade"] and not s.b.s["pos"]: raise KeyboardInterrupt
            return real(s, *a, **k)
        with patch.object(B.Bot, "after_fill", die):
            with self.assertRaises(KeyboardInterrupt): self.go(b, 60)
        self.assertTrue(json.loads(Path(self.d.name, "state.json").read_text(encoding="utf-8"))["bot"]["trade"]); c = self.again(b); self.go(c, 3); self.assertIsNone(c.m["trade"]); self.assertEqual(c.m["status"], "running"); self.assertEqual(audit.audit(self.rows(), CFG)[0], [])

    def test_an_old_state_without_the_new_fields_still_loads(self):
        b = self.make(); self.go(b, 45); f = Path(self.d.name, "state.json"); x = json.loads(f.read_text(encoding="utf-8")); [x["bot"].pop(k, None) for k in ("desk", "late")]; x["book"].pop("funded", None); f.write_text(json.dumps(x), encoding="utf-8"); c = self.again(b); self.go(c, 3); self.assertTrue(c.m["trade"]); self.clean()


class Marks(Base):
    def test_provisional_value_counts_in_the_drawdown_and_stays_after_settlement(self):
        b = self.make(); at = T0 + H; b.point("매시 정각", 4_900_000.0, at, dict(rate=1300.0, source="x", candle_close_kst=B.iso(at), status="잠정", basis_kst=B.iso(at)), at); self.assertAlmostEqual(b.m["mdd"], .02); self.assertEqual(self.marks()[-1]["max_drawdown_pct"], 2.0); self.assertEqual(self.marks()[-1]["status"], "잠정")
        p = b.m["wait"].pop(); b.mark_row(p, dict(rate=1300.0), "정산 완료", at + M); self.assertAlmostEqual(b.m["mdd"], .02); b.point("매시 정각", 5_000_000.0, at + H, dict(rate=1300.0), at + H); self.assertAlmostEqual(b.m["mdd"], .02); self.assertEqual(b.m["tail"], [])

    def test_hours_without_a_real_quote_are_missing_and_the_next_real_quote_is_marked(self):
        b = self.make(lambda m: 100 if m < 100 else 97); self.go(b, 50); b.flush(); self.mk.t = T0 + 3 * H + 20 * M; c = self.again(b); self.go(c, 2); x = [m for m in self.marks() if m["status"] == "누락"]
        self.assertEqual([B.ms(m["at_kst"]) for m in x], [T0 + H, T0 + 2 * H, T0 + 3 * H]); self.assertTrue(all(m["equity_krw"] is None and m["close_prices"] == {} for m in x)); y = next(m for m in self.marks() if m["basis"] == "늦은 평가")
        self.assertAlmostEqual(y["close_prices"][KX], 97 * .9999, places=6); self.assertGreaterEqual(B.ms(y["at_kst"]), T0 + 3 * H + 20 * M); self.assertGreater(c.m["mdd"], .1); q = y["quotes"][KX]; self.assertLessEqual(abs(B.ms(q["received_kst"]) - B.ms(y["at_kst"])), 1000); self.clean()

    def test_cash_hours_missed_while_offline_are_valued_with_the_earlier_candle(self):
        b = self.make(); self.go(b, 5); self.assertTrue(b.b.s["transit"]); b.flush(); self.mk.t = T0 + 3 * H + 20 * M; self.mk.krw = lambda t: 1345.5 - (t - T0) / M / 1000; c = self.again(b); self.go(c, 1.2); x = [m for m in self.marks() if m["basis"] == "매시 정각"]
        self.assertEqual(sorted(m["status"] for m in x), ["잠정"] * 3 + ["정산 완료"] * 3); self.assertEqual([m["usdtkrw"]["earlier"] for m in x if m["status"] == "정산 완료"], [1, 1, 1]); self.assertEqual(c.m["wait"], []); self.clean()

    def test_a_missed_end_is_never_settled_by_itself(self):
        """종료 시각의 호가를 놓침: 금액 없는 누락, 실제로 본 시각의 늦은 평가, 종료 뒤 체결 없음, 종료 평가금액은 미확정."""
        for late in (90_000, 3 * M, 20 * M):
            with self.subTest(late), tempfile.TemporaryDirectory() as d:
                self.d = type("D", (), dict(name=d)); end = T0 + 2 * H; b = self.make(lambda m: 100 if m < 118 else 50); b.m["end"] = end; self.go(b, 60); self.assertTrue(b.m["trade"]); b.flush(); n = len(self.kind("swap")); self.mk.t = end + late; c = self.again(b); self.go(c, 3); z = self.marks()
                e = [x for x in z if x["basis"] == "라운드 종료"]; self.assertEqual([(x["status"], x["equity_krw"], B.ms(x["at_kst"])) for x in e], [("누락", None, end)]); y = [x for x in z if x["basis"] == B.AFTER_END]; self.assertEqual(y[0]["at_kst"], y[0]["time_kst"]); self.assertGreaterEqual(B.ms(y[0]["at_kst"]), end + late); self.assertIn("주최자 확인용", y[0]["how"])
                self.assertEqual(len(self.kind("swap")), n); self.assertEqual(c.m["status"], "end_unconfirmed"); f = c.briefing(self.mk.t); self.assertEqual((f["equity_krw"], f["return_pct"], f["final_confirmed"]), (None, None, False)); self.assertLess(f["last_observed_krw"], 4e6); self.assertLess(f["max_drawdown_pct"], 10); self.clean()
                q = [x for x in self.read("daily.jsonl") if B.ms(x["at_kst"]) == end]; self.assertEqual([(x["equity_krw"], x["status"]) for x in q], [(None, "누락")])

    def test_a_position_that_could_not_be_closed_is_valued_with_the_quote_at_the_end(self):
        b = self.make(close_before_end_s=0); end = b.m["end"] = T0 + 2 * H; self.go(b, 125); m = [x for x in self.marks() if x["basis"] == "라운드 종료"]; q = m[0]["quotes"][KX]; self.assertTrue(end <= B.ms(q["received_kst"]) <= end + 5000); self.assertEqual((m[0]["status"], b.m["status"]), ("확정", "round_finished")); self.assertTrue(b.b.s["pos"]); self.assertEqual(b.m["equity"], m[-1]["equity_krw"]); self.assertTrue(all(x["ms"] < end for x in self.kind("swap"))); self.assertNotIn("final_confirmed", b.briefing(self.mk.t)); self.clean()

    def test_only_a_quote_within_five_seconds_counts_as_the_hour(self):
        for late, want in ((0, False), (5_000, False), (5_001, True), (90_000, True)):
            with self.subTest(late), tempfile.TemporaryDirectory() as d:
                self.d = type("D", (), dict(name=d)); b = self.make(lambda m: 100 if m < 60 else 97); self.go(b, 55); self.assertTrue(b.m["trade"]); x = T0 + H; book = self.mk.book; self.mk.t = x + late
                def fixed(s): q = book(s); q["recv"] = self.mk.t = max(q["recv"] if late > 5001 else x + late, x + late); q["ts"] = q["recv"] - 100; return q
                self.mk.book = fixed; b.due_points(self.mk.t); self.mk.book = book; b.desk.take(x, "upbit", self.mk.krw_candles("upbit", x, False)); self.mk.t = max(self.mk.t, x + 3000); b.due_points(self.mk.t); m = [y for y in self.marks() if y["basis"] == "매시 정각"]; self.assertEqual(m[0]["status"] == "누락", want)
                if want: y = self.marks()[-1]; self.assertEqual(y["basis"], "늦은 평가"); self.assertEqual(y["at_kst"], y["time_kst"]); self.assertGreater(B.ms(y["at_kst"]), x + 5000)
                else: self.assertEqual(B.ms(m[0]["quotes"][KX]["received_kst"]), x + late)
                self.clean()

    def test_the_hour_is_taken_before_a_fill_changes_the_position(self):
        """진입하는 도중에 정각이 지나면, 정각의 평가는 그 앞까지 체결된 수량으로 잰다."""
        b = self.make()
        with patch.object(B.Bot, "look", lambda *a: None): self.go(b, 25)
        self.mk.t = T0 + H - 1_500; b.m["marked"] = T0; book = self.mk.book
        def thin(s): q = book(s); q["asks"] = [(p, 60.0 + self.mk.seq % 5) for p, _ in q["asks"]]; q["bids"] = [(p, 60_000.0) for p, _ in q["bids"]]; return q
        self.mk.book = thin; b.enter(X, 1, .05, "시험"); self.go(b, 1)
        r = self.kind("swap"); before = [x for x in r if x["ms"] < T0 + H]; after = [x for x in r if x["ms"] >= T0 + H]; self.assertTrue(before and after); m = next(x for x in self.marks() if x["basis"] == "매시 정각"); self.assertEqual(m["ledger_n"], before[-1]["n"]); self.assertEqual(B.ms(m["at_kst"]), T0 + H); self.assertNotEqual(m["status"], "누락"); self.clean()

    def test_the_audit_rejects_a_late_quote_written_as_the_hour(self):
        b = self.make(); self.go(b, 65); m = self.marks(); x = next(y for y in m if y["basis"] == "매시 정각"); self.assertTrue(x["close_prices"]); x["quotes"][KX]["received_kst"] = B.iso(T0 + H + 90_000); self.assertTrue(any("5초 안에" in t for t in audit.check_marks(self.rows(), m, CFG, self.read("fill_fx.jsonl"))[0]))


class Rate(Base):
    def test_no_candle_after_the_reference_time_is_ever_provisional(self):
        b = self.make(); C = T0 + H; f = lambda k, r: dict(rate=r, source="upbit", candle_close_kst=B.iso(C + k * M)); b.desk.done.clear(); b.desk.prev.clear()
        b.m["known"], b.fx = [], f(1, 1400.0); x = b.fx_of(C); self.assertEqual((x["rate"], x["candle_close_kst"], x["status"]), (None, None, "잠정"))
        b.m["known"] = [f(-3, 1300.0), f(1, 1400.0)]; self.assertEqual(b.fx_of(C)["rate"], 1300.0); b.m["known"], b.fx = [], f(0, 1350.0); self.assertEqual(b.fx_of(C)["rate"], 1350.0)
        b.fx = f(2, 1400.0); b.desk.done = {C - 5 * M: dict(f(-5, 1290.0), received_ms=C), C + M: dict(f(1, 1410.0), received_ms=C + M)}; self.assertEqual(b.fx_of(C)["rate"], 1290.0)

    def test_dollars_without_any_earlier_candle_wait_for_the_record(self):
        """기준시각 전의 분봉을 하나도 모르면 뒤의 환율로 재지 않고, 업비트 기록에서 정해질 때까지 기다렸다 확정한다."""
        b = self.make(); self.go(b, 50); x = T0 + H; self.mk.t = x + 1000; b.take(self.mk.t); b.m["known"] = []; b.desk.done.clear(); b.desk.prev.clear(); b.desk.alts.clear(); b.fx = dict(rate=1400.0, source="upbit", candle_close_kst=B.iso(x + M)); self.mk.t = x + 4000; n = len(self.marks()); b.due_points(self.mk.t); self.assertEqual(len(self.marks()), n)
        self.mk.krw = lambda t: 1345.5 if t <= x else 1400.0; self.go(b, 12); m = [y for y in self.marks() if y["basis"] == "매시 정각"]; self.assertEqual(B.ms(m[0]["at_kst"]), x); self.assertTrue(m[0]["usdtkrw"]["rate"]); self.assertEqual(m[0]["status"], "확정"); self.clean()


class MarksMore(Base):

    def test_unpushed_ledger_lines_go_out_within_half_a_minute(self):
        """작업 컴퓨터가 사라져도 거래 줄을 잃지 않게, 올리지 못한 줄이 있으면 300초를 기다리지 않는다."""
        import subprocess, unittest.mock as um
        b = self.make(); b.git = "x"; sent = []; ok = [0]; run = lambda a, **k: (sent.append(a[3]), subprocess.CompletedProcess(a, 1 if a[3] == "diff" else ok[0]))[1]; clock = [1000.0]
        with um.patch.object(B.subprocess, "run", run), um.patch.object(B.time, "time", lambda: clock[0]):
            n = lambda: (sent.clear(), b.publish(), sent.count("push"))[2]
            self.assertEqual(n(), 1); clock[0] += 31; self.assertEqual(n(), 0); b.b.s["n"] += 1; self.assertEqual(n(), 1)
            b.b.s["n"] += 1; clock[0] += 10; self.assertEqual(n(), 0); clock[0] += 21; ok[0] = 1; self.assertEqual(n(), 3); clock[0] += 31; ok[0] = 0; self.assertEqual(n(), 1); clock[0] += 31; self.assertEqual(n(), 0); clock[0] += 270; self.assertEqual(n(), 1)

    def test_a_book_too_thin_to_close_gives_no_value_but_the_stop_still_works(self):
        b = self.make(lambda m: 100 if m < 62 else 88); self.go(b, 55); book = self.mk.book
        def thin(sym, sz=400): q = book(sym); q["bids"] = [(p, 20.0 + self.mk.seq % 5) for p, _ in q["bids"][:40]]; return q
        self.mk.book = thin; self.go(b, 6.8); x = [m for m in self.marks() if B.ms(m["at_kst"]) == T0 + H]; self.assertEqual([m["status"] for m in x], ["누락"]) if T0 + H + 2 * M < self.mk.t else None; self.go(b, 12); self.assertFalse(b.b.s["pos"]); self.assertTrue(all("마지막 가격" not in m["how"] for m in self.marks())); self.clean()

    def test_only_zero_is_elimination(self):
        for krw, want in ((9_000.0, "running"), (.09, "eliminated")):
            with self.subTest(krw), tempfile.TemporaryDirectory() as d:
                self.d = type("D", (), dict(name=d)); b = self.make(); b.b.s["bal"]["upbit"]["KRW"] = krw; b.tick(); self.assertEqual((b.m["status"], b.m["equity"]), (want, round(krw)))

    def test_partial_liquidation_keeps_the_trade_and_its_stop(self):
        b = self.make(lambda m: 100 if m < 58 else 100 - (m - 58) * 40, strategy=dict(CFG["strategy"], leverage=5.0, min_stop=.18, max_stop=.18)); t = self.mk.tiers; self.mk.tiers = lambda s, px=None: ([[40, 50, .01], [80, 50, .02], [120, 40, .05], [1e6, 10, .1]], self.mk.t); self.go(b, 57); self.assertEqual(b.b.tier_no(b.b.s["pos"][KX]["tiers"], abs(b.b.s["pos"][KX]["qty"])), 4)
        self.go(b, 3); r = self.kind("liquidation"); self.assertTrue(r); self.assertEqual(r[0]["stage"], "부분청산"); self.assertEqual(r[0]["tier_after"], 2); self.assertFalse(b.b.s["pos"]); self.assertGreaterEqual(b.b.bal("binance", "USDT"), 0); self.clean()


class Opening(Base):
    def main(self, mk, start, wait="0"):
        f = Path(self.d.name) / "s.json"; f.write_text(json.dumps(dict(T_.rounds((start, start + 168 * H)), clarify=CFG["clarify"]))); argv = ["bot.py", "--out", self.d.name + "/round1", "--seconds", "1", "--settings", str(f), "--wait", wait]
        with patch.object(B, "Live", lambda: mk), patch.object(B.time, "sleep", mk.sleep), patch.object(sys, "argv", argv), patch.object(B.Bot, "loop", lambda s, n, f=None: s.tick()), contextlib.redirect_stdout(io.StringIO()): return B.main()
    def file(self, n): return [json.loads(x) for x in Path(self.d.name, "round1", n).read_text(encoding="utf-8").splitlines()]

    def test_a_job_that_starts_late_still_opens_at_nine(self):
        mk = Fake(); at = mk.t - 91_000; self.assertEqual(self.main(mk, at), 0); r, m = self.file("ledger.jsonl"), self.file("marks.jsonl"); self.assertEqual((m[0]["basis"], B.ms(m[0]["at_kst"]), m[0]["equity_krw"]), ("시작", at, 5_000_000)); self.assertGreaterEqual(r[0]["ms"], at + 91_000); self.assertIn("늦게 켜져", r[0]["reason"])
        self.assertEqual(audit.audit(r, CFG, (at, at + 168 * H))[0], [])

    def test_the_ledger_opens_without_any_rate_and_trades_only_after_the_first_one(self):
        mk = Fake(); at = mk.t; mk.up_down = mk.bit_down = True; mk.fx = lambda t: (_ for _ in ()).throw(Gap("환율 끊김")); self.main(mk, at); m = self.file("marks.jsonl"); self.assertEqual([x["kind"] for x in self.file("ledger.jsonl")], ["deposit"]); self.assertEqual((m[0]["basis"], m[0]["status"], m[0]["equity_krw"], m[0]["usdtkrw"]["rate"]), ("시작", "잠정", 5_000_000, None))
        mk.t += 2 * M; self.main(mk, at); self.assertEqual(len(self.file("ledger.jsonl")), 1); mk.up_down = mk.bit_down = False
        for _ in range(30): mk.t += 10_000; self.main(mk, at)
        self.assertEqual([x["kind"] for x in self.file("ledger.jsonl")][:3], ["deposit", "spot", "transfer_out"]); m = self.file("marks.jsonl"); s = next(x for x in m if x.get("settles") == 1); self.assertEqual((s["status"], s["equity_krw"]), ("정산 완료", 5_000_000)); self.assertEqual(audit.check_marks(self.file("ledger.jsonl"), m, CFG, [])[0], [])

    def test_a_closed_route_keeps_the_cash_and_goes_on_when_it_opens(self):
        b = self.make(); self.mk.route = False; b2 = b; self.go(b2, 5); self.assertEqual([x["kind"] for x in self.rows()], ["deposit"]); self.assertEqual(b.b.bal("upbit", "KRW"), 5e6); self.mk.route = True; self.go(b, 3); self.assertEqual([x["kind"] for x in self.rows()], ["deposit", "spot", "transfer_out"]); self.assertTrue(self.rows()[2]["proof"]["note"]["deposit_open"]); self.clean()

    def test_a_route_that_closes_after_the_purchase_holds_the_usdt(self):
        b = self.make(); b.fx = b.rate(); self.mk.t += 1000; b.bring_cash(self.mk.t); self.mk.route = False; self.go(b, 3); self.assertEqual([x["kind"] for x in self.rows()], ["deposit", "spot"]); self.assertGreater(b.b.bal("upbit", "USDT"), 3000); self.assertEqual(b.b.s["transit"], [])


if __name__ == "__main__":
    unittest.main()
