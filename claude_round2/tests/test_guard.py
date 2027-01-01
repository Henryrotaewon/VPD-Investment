"""지키는 2안: 1,000만원이 멀어졌을 때만 켜지고, 원금의 102%를 넘으면 닫고 더 걸지 않는지. 이미 들고 있던 거래는 건드리지 않는지."""
import json, unittest
from pathlib import Path
from test_bot import B, CFG, Fake, H, M, S, T0, X, Whole as Base

G = [[0.5, 60], [1.0, 14], [2.0, 0]]; ON = dict(CFG["strategy"], min_score=1.0, guard=G)


class Guard(Base):
    def make(self, path=lambda m: 100.0, hours=168, **k):
        self.mk = Fake(path); b = B.Bot(dict(CFG, strategy=dict(ON, **k)), self.mk, self.d.name, True, sleep=self.mk.sleep); b.start(T0, T0 + hours * H); return b
    def swaps(self): return [x for x in self.rows() if x["kind"] == "swap"]

    def test_table(self):
        p = S.params(dict(strategy=ON)); self.assertTrue(S.guarded(p, .3, 60)); self.assertFalse(S.guarded(p, .3, 61)); self.assertTrue(S.guarded(p, .75, 37)); self.assertFalse(S.guarded(p, .75, 37.1)); self.assertTrue(S.guarded(p, 1.0, 14)); self.assertFalse(S.guarded(p, 1.5, 7.1)); self.assertFalse(S.guarded(p, 2.5, .1))
        self.assertFalse(S.guarded(S.params({}), .1, 1))                                             # 설정이 없으면 꺼져 있음

    def test_far_from_the_end_the_first_plan_runs_to_the_goal(self):
        b = self.make(lambda m: 100 if m < 62 else 103); self.run_min(b, 90); t = b.m["trade"]; self.assertTrue(t); self.assertNotIn("2안", self.swaps()[0]["reason"]); self.assertGreater(b.m["equity"], CFG["start_krw"] * 1.03); self.clean()

    def test_first_plan_trade_is_also_kept_once_the_goal_is_out_of_reach(self):
        b = self.make(lambda m: 100 if m < 62 else 103, hours=20); self.run_min(b, 75); self.assertTrue(b.m["trade"]); b.flush(); b.m["end"] = self.mk.t + 3 * H; self.run_min(b, 3); self.assertEqual(self.swaps()[-1]["reason"], "2안 지키기"); self.assertFalse(b.b.s["pos"]); self.clean()

    def test_late_entry_closes_at_the_near_goal_and_stays_in_cash(self):
        b = self.make(lambda m: 100 if m < 62 else 103, hours=10); self.run_min(b, 61); self.assertTrue(b.m["trade"]["guard"]); self.assertIn("2안", self.swaps()[0]["reason"]); self.run_min(b, 150); r = self.swaps()
        self.assertEqual(r[-1]["reason"], "2안 지키기"); self.assertFalse(b.b.s["pos"]); self.assertGreaterEqual(b.m["equity"], CFG["start_krw"] * 1.02); self.assertEqual([x for x in r if not x["reduce_only"] and x["ms"] > T0 + 63 * M], []); self.clean()

    def test_position_from_before_is_left_alone(self):
        b = self.make(lambda m: 100 if m < 62 else 103, guard=None, hours=10); self.run_min(b, 61); b.p = dict(b.p, guard=G); self.run_min(b, 30); self.assertTrue(b.m["trade"]); self.assertNotIn("guard", b.m["trade"]); self.clean()

    def test_mark_survives_restart(self):
        b = self.make(hours=10); self.run_min(b, 61); b.flush(); c = B.Bot(b.cfg, self.mk, self.d.name, True, sleep=self.mk.sleep); self.assertTrue(c.m["trade"]["guard"])

    def test_good_cash_near_the_end_is_not_risked_again(self):
        b = self.make(guard=[[0, 168], [2, 168]], guard_goal=.9); self.run_min(b, 70); self.assertEqual(self.swaps(), []); self.clean()

    def test_live_table_falls_as_money_grows(self):
        p = S.params(json.loads((Path(__file__).parents[1] / "settings.json").read_text(encoding="utf-8"))); g = p["guard"]; self.assertEqual([x for x, _ in g], sorted(x for x, _ in g)); self.assertEqual([h for _, h in g], sorted((h for _, h in g), reverse=True)); self.assertFalse(S.guarded(p, 1.0, 168)); self.assertFalse(S.guarded(p, .89, 120)); self.assertGreater(p["guard_goal"], 1)


for n in [n for n in dir(Base) if n.startswith("test")]: setattr(Guard, n, None)
del Base
if __name__ == "__main__": unittest.main()
