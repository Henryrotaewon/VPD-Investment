"""장부 인계(handoff.py)와 run_contest.sh: 올리지 못한 장부가 있으면 매매를 막고 되찾아 잇는지, 정상 라운드를 괜히 멈추지 않는지. 임시 원격 저장소로만 돌린다."""
import io, json, os, shutil, subprocess, sys, tempfile, time, unittest, zipfile
from pathlib import Path
ROOT = Path(__file__).parents[1]; sys.path.insert(0, str(ROOT))
import handoff as F
from handoff import Block, Handoff, Wait

ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid"); os.environ.update({k: v for k, v in ENV.items() if k.startswith("GIT_")})
sh = lambda *a, cwd=None: subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.t = Path(t.name); self.bare = self.t / "remote.git"; sh("git", "init", "-q", "--bare", str(self.bare)); self.api = {}; self.asked = []; self.n = 0

    def job(self, run):
        """작업 하나: open_ledger.sh처럼 원격의 끝에서 새 폴더를 연다."""
        self.n += 1; d = self.t / f"job{self.n}"; sh("git", "init", "-q", "-b", "led", str(d)); sh("git", "remote", "add", "origin", str(self.bare), cwd=d)
        if sh("git", "ls-remote", "--heads", "origin", "led", cwd=d): sh("git", "fetch", "-q", "--depth", "1", "origin", "led", cwd=d); sh("git", "reset", "-q", "--hard", "FETCH_HEAD", cwd=d)
        self.now = 0.0
        def nap(s): self.now += s
        return Handoff(d, "led", run, "o/r", self.ask, nap, lambda: self.now)

    def ask(self, path, raw=False):
        self.asked.append(path); x = self.api.get(path.replace("repos/o/r/actions/", ""))
        if isinstance(x, list): x = x.pop(0) if len(x) > 1 else x[0]
        if isinstance(x, Exception): raise x
        return x

    def over(self, run, **steps):
        i, n = run.split("/"); self.api[f"runs/{i}/attempts/{n}"] = dict(status="completed"); self.api[f"runs/{i}/attempts/{n}/jobs"] = dict(jobs=[dict(steps=[dict(name=k.replace("_", " "), conclusion=v) for k, v in steps.items()])])

    def fill(self, h, *rows, name="round1/ledger.jsonl"):
        f = h.d / name; f.parent.mkdir(exist_ok=True)
        with open(f, "a") as x: x.write("".join(r + "\n" for r in rows))
        (f.parent / "state.json").write_text(json.dumps(dict(n=len(f.read_text().splitlines()))))

    def refuse(self, on=True, only=None):
        """원격이 push를 거절한다. only: 이 브랜치만."""
        k = self.bare / "hooks/pre-receive"; k.unlink(missing_ok=True)
        if on: k.write_text("#!/bin/sh\n" + (f"while read a b c; do [ \"$c\" = refs/heads/{only} ] && exit 1; done; exit 0\n" if only else "exit 1\n")); k.chmod(0o755)

    def far(self, name="round1/ledger.jsonl", branch="led"):
        return sh("git", "--git-dir", str(self.bare), "show", f"{branch}:{name}").splitlines()

    def started(self):
        a = self.job("1/1"); self.assertEqual(a.open(0), 0); self.fill(a, "r1", "r2"); a.commit("x"); a.push(); return a


class Handover(Base):
    def test_a_clean_handover_needs_no_lookup(self):
        a = self.started(); self.fill(a, "r3"); self.assertEqual(a.close(), 0); self.assertTrue(json.loads("\n".join(self.far("lease.json")))["released"])
        b = self.job("2/1"); self.assertEqual(b.open(0), 0); self.assertEqual(self.asked, []); self.assertEqual(self.far(), ["r1", "r2", "r3"]); self.assertIn("넘겨받음", self.far("handoff.jsonl")[-1]); self.assertEqual(json.loads("\n".join(self.far("lease.json")))["run"], "2/1")

    def test_all_pushes_refused_blocks_the_next_job_until_the_kept_ledger_is_restored(self):
        a = self.started(); self.refuse(); self.fill(a, "r3"); self.assertEqual(a.close(3), 1); out = self.t / "unsent"; self.assertTrue(a.keep(out)); self.assertEqual((out / "round1/ledger.jsonl").read_text().split(), ["r1", "r2", "r3"]); self.assertEqual(self.far(), ["r1", "r2"])
        self.over("1/1", Keep_ledger="success", Upload_unsent_ledger="success"); z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as w: [w.write(f, f.relative_to(out)) for f in out.rglob("*") if f.is_file()]
        self.api["runs/1/artifacts"] = dict(artifacts=[dict(id=7, name="unsent-ledger-1", expired=False)]); self.api["artifacts/7/zip"] = z.getvalue()
        b = self.job("2/1"); self.assertEqual(b.open(60), 3); self.assertEqual(self.far(), ["r1", "r2"]); self.assertEqual(json.loads("\n".join(self.far("lease.json")))["run"], "1/1")      # 원격이 아직 거절: 매매하지 못함
        self.refuse(False); c = self.job("3/1"); self.assertEqual(c.open(0), 0); self.assertEqual(self.far(), ["r1", "r2", "r3"]); self.assertEqual(json.loads((c.d / "round1/state.json").read_text()), dict(n=3)); self.assertTrue(c.same()); self.assertIn("되찾아 이음", self.far("handoff.jsonl")[-1])

    def test_a_refusal_of_only_the_ledger_branch_is_kept_in_a_side_branch(self):
        a = self.started(); self.refuse(only="led"); self.fill(a, "r3"); self.assertEqual(a.close(2), 1); self.assertTrue(a.keep(self.t / "u")); self.assertEqual(self.far(branch="led-unsent-1-1"), ["r1", "r2", "r3"]); self.refuse(False)
        b = self.job("2/1"); self.assertEqual(b.open(0), 0); self.assertEqual(self.far(), ["r1", "r2", "r3"]); self.assertEqual(self.asked, [])

    def test_a_ledger_that_does_not_match_is_never_merged(self):
        a = self.started(); self.refuse(only="led"); self.fill(a, "r3"); a.close(1); a.keep(self.t / "u"); self.refuse(False); x = self.job("9/9"); self.fill(x, "other"); x.commit("x"); x.push(); n = self.far()
        b = self.job("2/1"); self.assertEqual(b.open(120), 3); self.assertEqual(self.far(), n); self.assertRaises(Block, b.step)

    def test_a_ledger_that_could_not_even_be_kept_blocks(self):
        self.started(); self.over("1/1", Keep_ledger="success", Upload_unsent_ledger="failure"); b = self.job("2/1"); self.assertRaises(Block, b.step); self.assertEqual(b.open(60), 3)

    def test_a_cancelled_job_with_nothing_unsent_does_not_block(self):
        a = self.started(); self.fill(a, "r3"); self.assertFalse(a.keep(self.t / "u")); b = self.job("2/1"); self.assertEqual(b.open(0), 0); self.assertEqual(self.far(), ["r1", "r2", "r3"]); self.assertEqual(self.asked, [])      # 취소돼도 마지막 단계가 올리고 넘김

    def test_a_vanished_job_resumes_from_the_remote_ledger_with_a_note(self):
        self.started(); self.over("1/1", Keep_ledger="cancelled", Upload_unsent_ledger="skipped"); b = self.job("2/1"); self.assertEqual(b.open(0), 0); self.assertIn("넘김 표시 없이 끝남", self.far("handoff.jsonl")[-1]); self.assertEqual(self.far(), ["r1", "r2"])

    def test_one_failed_lookup_is_asked_again(self):
        self.started(); self.over("1/1", Keep_ledger="cancelled"); self.api["runs/1/attempts/1"] = [Wait("끊김"), Wait("끊김"), dict(status="completed")]; b = self.job("2/1"); self.assertEqual(b.open(60), 0)

    def test_it_waits_while_the_other_job_is_still_running(self):
        self.started(); self.over("1/1"); self.api["runs/1/attempts/1"] = [dict(status="in_progress")]; b = self.job("2/1"); self.assertEqual(b.open(45), 3); self.api["runs/1/attempts/1"] = [dict(status="completed")]; self.assertEqual(b.open(0), 0)

    def test_an_older_kept_copy_changes_nothing(self):
        a = self.started(); shutil.copytree(a.d, self.t / "old", ignore=shutil.ignore_patterns(".git")); self.fill(a, "r3"); a.commit("x"); a.push(); b = self.job("2/1"); self.assertIsNone(b.merge(self.t / "old", "1/1")); self.assertEqual(len((b.d / "round1/ledger.jsonl").read_text().split()), 3)

    def test_an_unanswered_first_claim_is_retried(self):
        a = self.job("1/1"); self.refuse(); self.assertEqual(a.open(30), 3); self.refuse(False); self.assertEqual(a.open(0), 0); self.assertTrue(a.same())

    def test_a_late_push_is_not_read_as_a_handover(self):
        a = self.started(); self.refuse(); self.fill(a, "r3"); self.assertEqual(a.close(1), 1); self.refuse(False); a.push(); self.assertFalse(json.loads("\n".join(self.far("lease.json")))["released"])


BOT = '''import json, os, subprocess, sys, time
from pathlib import Path
c = Path(os.environ["RUNNER_TEMP"]) / "crash"
if c.exists(): c.unlink(); sys.exit(9)
a = sys.argv; out = Path(a[a.index("--out") + 1]); git = a[a.index("--git") + 1]; out.mkdir(exist_ok=True); f = out / "ledger.jsonl"; n = len(f.read_text().splitlines()) if f.exists() else 0
open(f, "a").write(f"row{n + 1}\\n"); (out / "state.json").write_text(json.dumps(dict(bot=dict(status="running"))))
subprocess.run(["git", "-C", git, "add", "-A"]); subprocess.run(["git", "-C", git, "commit", "-qm", "bot"]); subprocess.run(["git", "-C", git, "push", "-q", "origin", "HEAD"], capture_output=True); time.sleep(.6)
'''


class Contest(Base):
    """run_contest.sh를 그대로 돌린다. 봇만 한 바퀴에 한 줄 적는 가짜로 바꾼다."""
    def run_job(self, run, hard="100", total="62", files=(), extra=None):
        w = self.t / f"work{run}"; shutil.copytree(ROOT, w / "claude_round2", ignore=shutil.ignore_patterns("research", "common_test", "__pycache__", "tests", "*.md")); (w / "claude_round2/bot.py").write_text(BOT); (w / "claude_round2/audit.py").write_text("")
        s = json.loads((w / "claude_round2/settings.json").read_text()); from core import iso; now = int(time.time() * 1000)
        for i, r in enumerate(s["rounds"]): r["start_kst"], r["end_kst"] = iso(now - 60_000 + i * 10**9), iso(now + 9 * 10**8 + i * 10**9)
        (w / "claude_round2/settings.json").write_text(json.dumps(s)); b = w / "bin"; b.mkdir(); (b / "sleep").write_text('#!/bin/sh\n[ "$1" -ge 1000 ] 2>/dev/null && exec /bin/sleep "$1"\nexec /bin/sleep 0.05\n')
        (b / "gh").write_text(f'#!/bin/sh\n[ -f "{self.t}/api/$(echo "$2" | tr / _)" ] && cat "{self.t}/api/$(echo "$2" | tr / _)" && exit 0\necho "HTTP 404" >&2; exit 1\n'); [os.chmod(b / x, 0o755) for x in ("sleep", "gh")]
        tmp = w / "tmp"; tmp.mkdir(); [(tmp / x).touch() for x in files]; out = w / "output"; out.touch(); sh("git", "init", "-q", str(w)); sh("git", "remote", "add", "origin", str(self.bare), cwd=w); sh("git", "add", "claude_round2", cwd=w); sh("git", "commit", "-qm", "code", cwd=w)
        env = dict(ENV, PATH=f"{b}:{os.environ['PATH']}", RUNNER_TEMP=str(tmp), GITHUB_OUTPUT=str(out), GITHUB_RUN_ID=run, GITHUB_RUN_ATTEMPT="1", GITHUB_REPOSITORY="o/r", LEDGER="led", TOTAL=total, HARD=hard, HANDOFF_EVERY="0.05", GH_TOKEN="x", **(dict(EXTRA=extra) if extra else {}))
        go = lambda *c: subprocess.run(c, cwd=w, env=env, capture_output=True, text=True, timeout=120); o = go("claude_round2/open_ledger.sh", "led"); self.assertEqual(o.returncode, 0, o.stderr); p = go("claude_round2/run_contest.sh"); k = go(sys.executable, "claude_round2/handoff.py", "keep"); self.assertEqual(k.returncode, 0, k.stderr)
        return p, dict(x.split("=") for x in out.read_text().split()), tmp, p.stdout + p.stderr + k.stdout

    def test_refused_pushes_stop_the_next_job_and_the_scheduled_one_and_then_resume(self):
        p, out, _, log = self.run_job("1"); self.assertEqual((p.returncode, out), (0, {"again": "1"}), log); n = len(self.far()); self.assertGreaterEqual(n, 1)
        # 2번 작업: 쥠을 올린 뒤 원격이 모두 거절하기 시작한다
        k = self.bare / "hooks/pre-receive"; k.write_text(f'#!/bin/sh\nc=$(cat "{self.t}/count" 2>/dev/null || echo 0); echo $((c + 1)) > "{self.t}/count"; [ $c -lt 1 ]\n'); k.chmod(0o755)
        p, out, tmp, log = self.run_job("2"); self.assertEqual((p.returncode, out), (1, {"unsent": "1", "again": "1"}), log); local = (tmp / "ledger/round1/ledger.jsonl").read_text().splitlines(); self.assertGreater(len(local), n); self.assertEqual(self.far(), local[:n]); self.assertEqual((tmp / "unsent/round1/ledger.jsonl").read_text().splitlines(), local)
        api = self.t / "api"; api.mkdir(); a = lambda name, x: (api / ("repos/o/r/actions/" + name).replace("/", "_")).write_bytes(x if isinstance(x, bytes) else json.dumps(x).encode()); a("runs/2/attempts/1", dict(status="completed")); a("runs/2/attempts/1/jobs", dict(jobs=[dict(steps=[dict(name=F.UPLOAD, conclusion="success")])]))
        a("runs/2/artifacts", dict(artifacts=[dict(id=5, name="unsent-ledger-1", expired=False)])); z = io.BytesIO()
        with zipfile.ZipFile(z, "w") as w: [w.write(f, f.relative_to(tmp / "unsent")) for f in (tmp / "unsent").rglob("*") if f.is_file()]
        # 3번(이어 부른 작업이든 예약이든 같은 문): 산출물을 아직 못 받으면 한 줄도 매매하지 않는다
        k.unlink(); a("artifacts/5/zip", b"half"); p, out, tmp3, log = self.run_job("3"); self.assertEqual((p.returncode, out), (1, {"again": "1"}), log); self.assertEqual((tmp3 / "ledger/round1/ledger.jsonl").read_text().splitlines(), local[:n]); self.assertEqual(self.far(), local[:n])
        a("artifacts/5/zip", z.getvalue()); p, out, _, log = self.run_job("4"); self.assertEqual((p.returncode, out), (0, {"again": "1"}), log); got = self.far(); self.assertEqual(got[:len(local)], local); self.assertEqual(got, [f"row{i + 1}" for i in range(len(got))]); self.assertGreater(len(got), len(local))

    def test_a_job_that_cannot_push_keeps_watching_until_the_remote_is_back(self):
        k = self.bare / "hooks/pre-receive"; k.write_text(f'#!/bin/sh\nc=$(cat "{self.t}/count" 2>/dev/null || echo 0); echo $((c + 1)) > "{self.t}/count"; [ $c -lt 1 ] || [ $c -gt 9 ]\n'); k.chmod(0o755)
        p, out, tmp, log = self.run_job("1", hard="2000", total="61"); self.assertEqual((p.returncode, out), (0, {"again": "1"}), log); self.assertIn("5분 더", log); self.assertEqual(self.far(), (tmp / "ledger/round1/ledger.jsonl").read_text().splitlines())

    def test_only_a_planned_fault_of_a_rehearsal_is_not_a_failed_job(self):
        for i, (files, extra, code) in enumerate(((("crash", "planned"), "--dry", 0), (("crash",), "--dry", 1), (("crash", "planned"), None, 1), (("crash",), None, 1))):
            p, out, _, log = self.run_job(str(i + 1), files=files, extra=extra); self.assertEqual((p.returncode, out), (code, {"again": "1"}), log); self.assertIn("봇이 멈춤", log)


if __name__ == "__main__":
    unittest.main()
