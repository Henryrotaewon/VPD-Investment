#!/usr/bin/env python3
"""장부 브랜치의 인계. 앞 작업이 장부를 다 올리지 못했으면, 그 장부를 되찾아 원격과 맞춘 뒤에만 다음 작업이 매매한다. 봇의 계산에는 관여하지 않는다.

  handoff.py open --seconds N   매매를 시작하기 전. 0 매매해도 됨, 3 시간 안에 맞추지 못해 이 작업은 매매하지 않음
  handoff.py close              작업을 넘기기 전. 0 원격과 같음을 확인하고 넘김 표시까지 올림, 1 올리지 못함
  handoff.py keep               작업의 마지막 단계(실패나 취소 때도). 올리지 못한 장부가 있으면 다른 브랜치와 산출물로 남긴다

원격 장부의 lease.json이 누가 장부를 쥐고 있는지를 말한다. 매매 전에 '쥠'을 올리고, 끝까지 올린 뒤에만 '넘김'(released)을 올린다.
  넘김이면 바로 이어 간다. 조회할 것이 없으므로 다른 조회의 실패가 정상 라운드를 멈추지 않는다.
  쥔 채로 끝났으면 그 작업이 남긴 장부(브랜치 `장부-unsent-작업번호`, 산출물 `unsent-ledger`)를 찾는다.
    찾음: 원격의 모든 줄이 그 장부의 앞부분과 같을 때만 뒤의 줄을 이어 올리고 재개. 갈라졌으면 막고 사람을 기다림
    남기려다 실패함: 막고 사람을 기다림
    남길 것이 없었음(취소, 컴퓨터 소실): 원격 장부 그대로 재개하고 handoff.jsonl에 적음
  예약으로 켜진 작업도 같은 문을 지난다.
"""
import argparse, io, json, os, shutil, subprocess, sys, tempfile, time, zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

UPLOAD, KEEP, ARTIFACT = "Upload unsent ledger", "Keep ledger", "unsent-ledger"
kst = lambda: datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="seconds")


class Wait(Exception):
    """아직 알 수 없음. 다시 물어본다."""


class Block(Exception):
    """올리지 못한 장부가 있는데 맞출 수 없음."""


def api(path, raw=False):
    """깃허브 조회. 없으면(404) None, 그 밖의 실패는 Wait."""
    try:
        p = subprocess.run(["gh", "api", path], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Wait(f"깃허브 조회 실패: {type(e).__name__}")
    if p.returncode:
        if b"HTTP 404" in p.stderr:
            return None
        raise Wait("깃허브 조회 실패: " + p.stderr.decode(errors="replace").strip()[:160])
    try:
        return p.stdout if raw else json.loads(p.stdout)
    except ValueError:
        raise Wait("깃허브의 답을 읽지 못함")


class Handoff:
    def __init__(self, dir, branch, me, repo="", ask=api, sleep=time.sleep, clock=time.time):
        self.every = float(os.environ.get("HANDOFF_EVERY", 20)); self.d, self.branch, self.me, self.repo, self.ask, self.sleep, self.clock = Path(dir), branch, str(me), repo, ask, sleep, clock

    # ---------------------------------------------------------------- git
    def git(self, *a, ok=True, cwd=None):
        try:
            p = subprocess.run(["git", "-C", str(cwd or self.d), *a], capture_output=True, text=True, timeout=90)
        except subprocess.TimeoutExpired:
            raise Wait(f"git {a[0]}이 90초 안에 끝나지 않음")
        if ok and p.returncode:
            raise Wait(f"git {a[0]} 실패: {' '.join((p.stderr or p.stdout).split())[-160:]}")
        return p

    def head(self):
        return self.git("rev-parse", "-q", "--verify", "HEAD", ok=False).stdout.strip()

    def remote(self, branch=None):
        """원격 브랜치의 끝. 없으면 빈 글. 물어보지 못하면 Wait."""
        return (self.git("ls-remote", "--heads", "origin", f"refs/heads/{branch or self.branch}").stdout.split() or [""])[0]

    def commit(self, text):
        self.git("add", "-A")
        if self.git("diff", "--cached", "--quiet", ok=False).returncode:
            self.git("commit", "-qm", text)

    def same(self):
        """우리 장부의 끝이 원격에 그대로 있는지 원격에 물어 확인한다. push의 답은 믿지 않는다."""
        return bool(self.head()) and not self.git("status", "--porcelain").stdout and self.remote() == self.head()

    def push(self, to=None):
        self.git("push", "-q", "origin", f"HEAD:refs/heads/{to or self.branch}")

    def sync(self):
        """원격의 끝을 그대로 받는다. 이 작업이 아직 아무것도 적지 않았을 때만 부른다."""
        if self.remote():
            self.git("fetch", "-q", "--depth", "1", "origin", f"refs/heads/{self.branch}"); self.git("reset", "-q", "--hard", "FETCH_HEAD"); self.git("clean", "-qfd")

    # ---------------------------------------------------------------- 쥠과 넘김
    def lease(self):
        f = self.d / "lease.json"
        try:
            return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
        except ValueError:
            raise Block("lease.json을 읽을 수 없음")

    def write(self, **x):
        (self.d / "lease.json").write_text(json.dumps(x, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    def log(self, **x):
        with open(self.d / "handoff.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(time_kst=kst(), run=self.me, **x), ensure_ascii=False) + "\n")

    def lines(self, root=None):
        root = Path(root or self.d); return {str(f.relative_to(root)): f.read_bytes().count(b"\n") for f in sorted(root.glob("*/ledger.jsonl"))}

    # ---------------------------------------------------------------- 여는 쪽
    def left_by(self, run):
        """쥔 채로 끝난 작업이 남긴 장부의 폴더. 남길 것이 없었으면 까닭(글)."""
        tmp = Path(tempfile.mkdtemp(prefix="unsent-")); side = f"{self.branch}-unsent-{run.replace('/', '-')}"
        if self.remote(side):
            self.git("fetch", "-q", "--depth", "1", "origin", f"refs/heads/{side}"); self.git("--work-tree", str(tmp), "checkout", "FETCH_HEAD", "--", "."); self.git("reset", "-q"); return tmp
        i, n = (run.split("/") + ["1"])[:2]; r = self.ask(f"repos/{self.repo}/actions/runs/{i}/attempts/{n}")
        if r is None:
            return "그 작업의 기록이 깃허브에 없음"
        if r.get("status") != "completed":
            raise Wait(f"앞 작업 {run}이 아직 끝나지 않음")
        steps = {s["name"]: s.get("conclusion") for j in (self.ask(f"repos/{self.repo}/actions/runs/{i}/attempts/{n}/jobs") or {}).get("jobs", []) for s in j.get("steps", [])}
        if steps.get(UPLOAD) == "success":
            a = [x for x in (self.ask(f"repos/{self.repo}/actions/runs/{i}/artifacts") or {}).get("artifacts", []) if x["name"] == f"{ARTIFACT}-{n}"]
            if not a or a[0].get("expired"):
                raise Block(f"앞 작업 {run}이 남긴 장부 산출물이 없어졌음")
            z = self.ask(f"repos/{self.repo}/actions/artifacts/{a[0]['id']}/zip", True)
            try:
                zipfile.ZipFile(io.BytesIO(z or b"")).extractall(tmp)
            except zipfile.BadZipFile:
                raise Wait("남긴 장부를 온전히 받지 못함")
            return tmp
        if "failure" in (steps.get(UPLOAD), steps.get(KEEP)):
            raise Block(f"앞 작업 {run}이 장부를 올리지도 남기지도 못했음")
        return "올리지 못한 장부를 남긴 기록이 없음 (작업 컴퓨터가 사라졌거나 마지막 단계를 돌지 못함)"

    def merge(self, src, run):
        """원격의 모든 줄이 남긴 장부의 앞부분과 같을 때만 남긴 장부로 바꾼다. 줄을 고치거나 지우는 일은 없다."""
        grow = lambda root: {str(f.relative_to(root)): f for k in ("*/*.jsonl", "*/*.csv") for f in Path(root).glob(k)}
        ours, theirs = grow(self.d), grow(src); ahead, behind = [], []
        for n in sorted({*ours, *theirs}):
            a, b = (x[n].read_bytes() if n in x else b"" for x in (ours, theirs))
            if not b.startswith(a) and not a.startswith(b):
                raise Block(f"원격 장부와 앞 작업 {run}이 남긴 장부가 갈라짐: {n}")
            if len(a) != len(b):
                (ahead if len(b) > len(a) else behind).append(n)
        if ahead and behind:
            raise Block(f"앞 작업 {run}이 남긴 장부가 파일마다 앞뒤가 다름: {ahead + behind}")
        if not ahead:
            return None
        before = self.lines()
        for d in (x for x in Path(src).iterdir() if x.is_dir() and x.name != ".git"):
            shutil.copytree(d, self.d / d.name, dirs_exist_ok=True)
            for f in (self.d / d.name).iterdir():                    # 저장 도중의 저널처럼 한쪽에만 있는 상태 파일은 남긴 쪽을 따른다
                if not (d / f.name).exists():
                    f.unlink()
        return dict(before=before, after=self.lines())

    def step(self):
        """한 번 맞춰 본다. 끝나면 돌아오고, 아니면 Wait나 Block."""
        self.sync(); x = self.lease(); note = "처음 엶"
        if x and not x.get("released") and x["run"] != self.me:
            src = self.left_by(x["run"])
            if isinstance(src, str):
                note = f"앞 작업 {x['run']}이 넘김 표시 없이 끝남. {src}. 원격 장부 그대로 재개"
            else:
                got = self.merge(src, x["run"]); note = f"앞 작업 {x['run']}이 올리지 못한 장부를 되찾아 이음: {got}" if got else f"앞 작업 {x['run']}이 남긴 장부가 원격에 이미 모두 있음"
        elif x and x["run"] != self.me:
            note = f"앞 작업 {x['run']}에게서 넘겨받음"
        self.log(event="엶", note=note, lines=self.lines()); self.write(run=self.me, released=False, since_kst=kst()); self.commit("장부 쥠: " + note[:80]); self.push()
        if not self.same():
            raise Wait("올린 뒤 원격의 끝이 우리 장부와 다름")
        return note

    def open(self, seconds):
        every = min(15, self.every)
        end = self.clock() + seconds; said = None
        while True:
            try:
                print("장부 인계:", self.step(), flush=True); return 0
            except (Wait, Block) as e:
                kind = "막음" if isinstance(e, Block) else "기다림"
                if said != (kind, str(e)):
                    print(f"::{'error' if kind == '막음' else 'warning'}::매매 {kind}. {e}", flush=True); said = (kind, str(e))
            if self.clock() + every > end:
                return 3
            self.sleep(every)

    # ---------------------------------------------------------------- 닫는 쪽
    def mine(self):
        x = self.lease(); return bool(x) and x.get("run") == self.me

    def close(self, tries=10, every=None):
        """남은 줄과 넘김 표시를 함께 올리고 원격에 물어 확인한다. 못 올리면 표시를 되돌려, 뒤늦은 push가 넘김으로 읽히지 않게 한다."""
        if not self.mine():
            return 0
        x = self.lease()
        try:
            if x.get("released") and self.same():
                return 0
        except Wait:
            pass
        self.log(event="넘김", lines=self.lines()); self.write(**dict(x, released=True, released_kst=kst()))
        for i in range(tries):
            try:
                self.commit("장부 넘김"); self.push()
            except Wait as e:
                print(f"::warning::장부를 올리지 못함 ({i + 1}번째). {e}", flush=True)
            try:
                if self.same():
                    return 0
            except Wait:
                pass
            if i + 1 < tries:
                self.sleep(self.every if every is None else every)
        self.write(**dict(x, released=False)); self.log(event="넘기지 못함", lines=self.lines())
        try:
            self.commit("장부 넘기지 못함")
        except Wait as e:
            print("::warning::", e, flush=True)
        return 1

    def keep(self, out):
        """이 작업이 쥔 장부가 원격에 다 있는지 마지막으로 본다. 아니면 다른 브랜치와 산출물 폴더에 남긴다. 남긴 것이 있으면 True."""
        if not self.mine():
            return False
        if self.close(3, min(5, self.every)) == 0:                                    # 취소되거나 중간에 깨진 작업도 여기서 넘김까지 마친다
            return False
        side = f"{self.branch}-unsent-{self.me.replace('/', '-')}"
        try:
            self.push(side); print(f"::error::장부를 올리지 못해 {side}에 남김", flush=True)
        except Wait as e:
            print("::error::다른 브랜치에도 남기지 못함.", e, flush=True)
        shutil.rmtree(out, ignore_errors=True); shutil.copytree(self.d, out, ignore=shutil.ignore_patterns(".git")); return True


def main():
    a = argparse.ArgumentParser(); a.add_argument("what", choices=("open", "close", "keep")); a.add_argument("--seconds", type=int, default=0); a.add_argument("--tries", type=int, default=10); a = a.parse_args(); e = os.environ; root = Path(e["RUNNER_TEMP"])
    h = Handoff(root / "ledger", e.get("LEDGER") or "claude-finals-arena", f"{e.get('GITHUB_RUN_ID', '0')}/{e.get('GITHUB_RUN_ATTEMPT', '1')}", e.get("GITHUB_REPOSITORY", ""))
    if a.what == "open":
        return h.open(a.seconds)
    if a.what == "close":
        return h.close(a.tries)
    if h.keep(root / "unsent"):
        with open(e["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write("unsent=1\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
