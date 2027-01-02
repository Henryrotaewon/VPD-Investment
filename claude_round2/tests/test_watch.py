"""들고 있는 동안의 후보 기록: 기록만 하고, 장부와 매매와 2초 점검을 바꾸지 않는지."""
import json, unittest
from concurrent.futures import Future
from test_bot import B, BTC, CFG, Fake, Gap, H, M, S, X
from test_bot import Whole as Base


class Now:
    """부르면 그 자리에서 끝내는 실. held가 켜져 있으면 끝나지 않은 채로 둔다."""
    def __init__(self, stuck=False): self.n, self.stuck, self.jobs = 0, stuck, []
    def submit(self, f, *a):
        self.n += 1; j = Future(); self.jobs.append(j)
        if self.stuck: return j
        try: j.set_result(f(*a))
        except Exception as e: j.set_exception(e)
        return j


class Watch(Base):
    def go(self, looker, minutes=130, on=True, eye=Fake):
        self.mk = Fake(lambda m: 100.0 + m * .002); b = B.Bot(dict(CFG, strategy=dict(CFG["strategy"], watch=on)), self.mk, self.d.name, True, sleep=self.mk.sleep, looker=looker)
        b.rest = lambda x: None; b.start(self.mk.t, self.mk.t + 168 * H); e = eye(lambda m: 100.0); b.looker_mk = e; e.__dict__["now"] = lambda: self.mk.t
        for f in ("volumes", "candles"):
            if eye is Fake: e.__dict__[f] = getattr(self.mk, f)
        self.run_min(b, minutes); return b
    def scans(self):
        from pathlib import Path
        return [json.loads(x) for x in Path(self.d.name, "scans.jsonl").read_text().splitlines()]

    def test_it_writes_one_line_an_hour_and_trades_the_same(self):
        b = self.go(Now()); self.assertTrue(b.m["trade"]); a = [x for x in self.scans() if x.get("holding")]; self.assertEqual(len(a), b.looker.n); self.assertGreaterEqual(len(a), 1)
        self.assertEqual(a[0]["holding"], b.m["trade"]["sym"]); self.assertNotIn(a[0]["holding"], [x[0] for x in a[0]["others"]]); self.assertEqual(len({x["time_kst"][:13] for x in a}), len(a)); self.assertEqual(b.m["watch"], {k: v for k, v in a[-1].items() if k != "dry_run"})
        one = (self.rows(), dict(b.b.s["pos"]), b.m["equity"], b.m["hour"]); self.tearDown(); self.setUp(); c = self.go(None); strip = lambda r: [{k: v for k, v in x.items() if k not in ("hash", "prev")} for x in r]
        self.assertEqual(strip(one[0]), strip(self.rows())); self.assertEqual(one[1:], (dict(c.b.s["pos"]), c.m["equity"], c.m["hour"]))

    def test_a_stuck_or_broken_lookup_never_touches_the_trade(self):
        w = Now(stuck=True); b = self.go(w); self.assertEqual(w.n, 1); self.assertTrue(b.m["trade"]); self.assertEqual([x for x in self.scans() if x.get("holding")], [])
        self.tearDown(); self.setUp()
        class Broken(Fake):
            def volumes(self): raise Gap("끊김")
        b = self.go(Now(), eye=Broken); self.assertTrue(b.m["trade"]); self.assertEqual([x for x in self.scans() if x.get("holding")], [])

    def test_it_is_off_unless_set(self):
        w = Now(); self.go(w, 70, on=False); self.assertEqual(w.n, 0)


for n in [n for n in dir(Base) if n.startswith("test")]:
    setattr(Watch, n, None)
del Base
if __name__ == "__main__":
    unittest.main()
