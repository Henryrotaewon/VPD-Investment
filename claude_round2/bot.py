"""본선 모의투자 봇. 공개 호가로만 체결한 것으로 기록한다. 실제 주문, 키, 계좌 연결이 없다.

  python3 bot.py --out ROOT/round2 --seconds N    본선. 폴더 이름으로 라운드를 정한다 (confirmed가 true이고 그 라운드의 시작 시각이 지난 뒤에만)
  python3 bot.py --out DIR --seconds N --dry      예행. 모든 줄에 dry_run이 찍히고 대회 성적이 아니다. 폴더 이름이 round1~3이면 라운드 시각도 지킨다
  python3 bot.py --out DIR --seconds N --drill    예행 + 신호와 관계없이 몇 종목을 열고 닫아 체결 부분을 시험
"""
import argparse, copy, json, math, os, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import rounds as R
import strategy as S
from core import KST, Book, Reject, Short, iso, ms
from fxdesk import Desk
from market import SOURCE, VENUE, Gap, Live, contract

HERE = Path(__file__).parent
MIN = 60_000
HOUR = 60 * MIN
AFTER_END = "늦은 평가 (종료 뒤)"      # 종료 시각을 놓친 뒤 실제로 본 값. 순위용 낙폭과 종료 평가금액에 넣지 않는다
ON_TIME = 5_000          # 정각, 07:30, 종료 시각의 평가로 인정하는 호가: 그 시각부터 5초 안에 받은 것. 원칙의 호가 나이 5초(2-5)를 그대로 쓴 자체 기준이고, 넘으면 '누락'이다
OWN_MIN_USDT = 10                                    # 자체 제한: 이보다 적은 증거금으로는 새로 열지 않는다. 탈락 기준이 아니다
won = lambda x: math.floor(x + .5)                  # 마지막 원화 금액만 1원 단위로 반올림한다
K = lambda sym: f"{VENUE}|{contract(sym)[0]}"      # OKX 종목 이름 -> 장부의 포지션 이름


def put(path, obj):
    tmp = path.with_name(path.name + ".tmp"); tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"); os.replace(tmp, path)


def solid(path, text, mode="w"):
    """디스크에 닿을 때까지 기다려 쓴다."""
    with open(path, mode, encoding="utf-8") as f:
        f.write(text); f.flush(); os.fsync(f.fileno())


class Bot:
    m, route_at = None, 0

    def __init__(self, cfg, mk, out, dry=False, git=None, sleep=time.sleep, pool=None, looker=None, looker_mk=None):
        self.cfg, self.mk, self.out, self.dry, self.git, self.sleep = cfg, mk, Path(out), dry, git, sleep
        self.p = S.params(cfg); self.out.mkdir(parents=True, exist_ok=True); self.round = cfg.get("round") or dict(id=0, name="예행")
        self.box, self.lines = {}, {}; self.recover(); f = self.out / "state.json"
        if f.exists():
            d = json.loads(f.read_text(encoding="utf-8")); last = (self.out / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
            if d["book"]["n"] != len(last) or d["book"]["prev"] != json.loads(last[-1])["hash"] or d["dry_run"] != dry:
                raise SystemExit("state.json과 ledger.jsonl이 맞지 않아 멈춤")
            if d["bot"]["round"] != self.round["id"]:
                raise SystemExit("다른 라운드의 원장이라 멈춤")
            self.b, self.m = Book(cfg, d["book"]), d["bot"]; self.m["marks"] = (self.out / "marks.jsonl").read_text(encoding="utf-8").count("\n") if (self.out / "marks.jsonl").exists() else 0
        elif (self.out / "ledger.jsonl").exists():
            raise SystemExit("ledger.jsonl만 있고 state.json이 없어 멈춤")
        else:
            self.b, self.m = Book(cfg), None                      # 새 원장은 언제나 빈 계좌에서 시작한다. 다른 라운드의 폴더는 읽지 않는다
        c = cfg.get("clarify", {}); self.fixed, self.with_0730 = c.get("fx_fixed_60s"), c.get("mdd_include_0730")      # 추가 회람 ②③
        self.looker, self.looker_mk, self.look_job, self.look_hour, self.rest = looker, looker_mk, None, None, time.sleep
        self.desk = Desk(mk, pool, cfg.get("own_limits"), c.get("fx_eval_next_candles", 0)) if self.fixed else None
        self.fx = self.m and self.m["fx"]; self.fx_min = None; self.pub = 0.0; self.sent = None; self.notes = []
        if self.desk and self.m:
            self.desk.load(self.m.get("desk") or {})

    # ------------------------------------------------------------ 저장
    JOURNAL = "journal.json"

    def note(self, text):
        self.__dict__.setdefault("notes", []).append(str(text))

    def count(self, file):
        """그 파일에 온전히 적힌 줄 수."""
        if file not in self.lines:
            f = self.out / file; self.lines[file] = f.read_bytes().count(b"\n") if f.exists() else 0
        return self.lines[file]

    def append(self, file, base, rows):
        """base줄 뒤에 rows가 있게 한다. 이미 적힌 줄은 건너뛰고, 쓰다 끊긴 반쪽 줄만 잘라 낸다. 온전한 줄은 고치지 않는다."""
        f = self.out / file; old = f.read_bytes() if f.exists() else b""; whole = old[:old.rfind(b"\n") + 1]
        if len(whole) < len(old):
            os.truncate(f, len(whole))
        have = whole.count(b"\n")
        if not base <= have <= base + len(rows):
            raise SystemExit(f"{file}의 줄 수가 기록과 맞지 않아 멈춤 ({have}줄, 기록은 {base}줄 뒤 {len(rows)}줄)")
        if rows[have - base:]:
            solid(f, "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows[have - base:]), "a")
        self.lines[file] = base + len(rows)

    def recover(self):
        """줄을 붙이다 끊긴 작업의 나머지를 마저 한다. 저널에는 붙일 줄과 그 뒤의 상태가 모두 있어, 몇 번을 되풀이해도 줄이 빠지거나 두 번 적히지 않는다."""
        f = self.out / self.JOURNAL
        if f.exists():
            j = json.loads(f.read_text(encoding="utf-8"))
            for file, x in j["files"].items():
                self.append(file, x["base"], x["rows"])
            put(self.out / "state.json", j["state"]); f.unlink()

    def flush(self):
        """새 줄과 상태를 한 묶음으로 저장한다: 저널 -> 장부와 평가 줄 붙이기 -> 상태 -> 저널 지우기. 어디서 끊겨도 recover가 이어서 끝낸다. 앞줄은 고치지 않는다."""
        if self.b.lines:
            self.box["ledger.jsonl"] = self.box.get("ledger.jsonl", []) + list(self.b.lines)
        if self.fixed and self.desk and self.m:
            self.m["desk"] = self.desk.dump({p["at"] // MIN * MIN for p in self.m.get("wait", []) + self.m.get("fills", [])} | {max(self.desk.done, default=0)})
        state = dict(dry_run=self.dry, book=self.b.s, bot=self.m)
        if self.box:
            files = {k: dict(base=self.count(k), rows=v) for k, v in self.box.items()}; tmp = self.out / (self.JOURNAL + ".tmp")
            solid(tmp, json.dumps(dict(files=files, state=state), ensure_ascii=False)); os.replace(tmp, self.out / self.JOURNAL); self.b.lines.clear(); self.box = {}
            for k, x in files.items():
                self.append(k, x["base"], x["rows"])
        put(self.out / "state.json", state); (self.out / self.JOURNAL).unlink(missing_ok=True)

    def log(self, file, row):
        """다음 flush에서 상태와 함께 적힐 줄."""
        self.box.setdefault(file, []).append(row)

    def publish(self, why="", every=300):
        n = self.b.s["n"] if self.b else None
        if not self.git or (not why and time.time() - self.pub < (every if n == self.sent else 30)):      # 아직 올리지 못한 거래 줄이 있으면 30초마다. 작업 컴퓨터가 통째로 사라져도 잃는 것을 줄인다
            return
        self.pub = time.time()

        def r(*a):
            try:
                return subprocess.run(["git", "-C", self.git, *a], capture_output=True, text=True, timeout=45)
            except subprocess.TimeoutExpired:
                return subprocess.CompletedProcess(a, 124)

        r("add", "-A")
        if r("diff", "--cached", "--quiet").returncode:
            r("commit", "-qm", f"{'예행 ' if self.dry else ''}{self.round['name']} 장부 {iso(self.mk.now())[:16]} {why}".strip())
        for i in range(3):
            if r("push", "-q", "origin", "HEAD").returncode == 0:
                self.sent = n; return
            self.sleep(2)
        print("::warning::장부를 올리지 못함, 다음에 다시 시도", flush=True)

    # ------------------------------------------------------------ 값
    def rate(self):
        """지금 직전에 끝난 1분봉의 환율. 1분에 한 번만 새로 받는다."""
        now = self.mk.now()
        if self.fixed:
            self.settle_fx(now); self.fx = self.m["fx"] = self.fx_of(now); k = self.m.setdefault("known", [])
            if self.fx["status"] == "확정" and (not k or k[-1]["candle_close_kst"] != self.fx["candle_close_kst"]):
                k.append({x: self.fx[x] for x in ("rate", "source", "candle_close_kst")}); del k[:-10]
            return self.fx
        if self.fx_min != now // MIN:
            try:
                self.fx = self.m["fx"] = self.mk.fx(now)
            except Gap as e:                                      # 환율이 끊겨도 손절은 해야 하므로 마지막 값을 쓰고 적어 둔다
                if not self.fx:
                    raise
                self.fx = self.m["fx"] = dict(self.fx, stale=True); self.notes.append(f"환율이 끊겨 {self.fx['candle_close_kst']} 값을 씀: {e}")
            self.fx_min = now // MIN
        return self.fx

    def fx_of(self, at):
        """기준시각 at의 원래 분봉 환율. 60초 안에 받은 것이 없으면 그 시각 전에 알던 마지막 값에 '잠정'을 붙인다. 체결 줄도 이것을 쓰므로 뒤에 나온 분봉은 넣지 않는다. 잠정 값은 손절 같은 판단에만 쓴다."""
        f = self.desk.get(at)
        if f and not self.desk.late(at):
            return dict(f, status="확정", basis_kst=iso(at))
        ok = lambda k: bool(k) and k.get("rate") is not None and k.get("candle_close_kst") and ms(k["candle_close_kst"]) <= at      # 끊겼다 이어진 뒤에는 지금 환율이 at보다 뒤의 것일 수 있다. 기준시각 뒤에 끝난 분봉은 어떤 경우에도 쓰지 않는다
        x = next((k for k in [*reversed((self.m or {}).get("known") or []), self.fx, *sorted([*self.desk.done.values(), *self.desk.prev.values()], key=lambda k: ms(k["candle_close_kst"]), reverse=True)] if ok(k)), None)
        if not x:                                                   # 기준시각 전의 분봉을 하나도 모름: 라운드 시작부터 환율이 끊김. 원화만 있는 동안은 환율 없이도 평가금액이 정해지고, 첫 환율을 받기 전에는 거래하지 않는다
            return dict(rate=None, source=None, used="아직 받은 분봉이 없음", candle_close_kst=None, status="잠정", basis_kst=iso(at), fixed_close_kst=iso(at // MIN * MIN))
        return dict(rate=x["rate"], source=x["source"], used="그 전에 알던 마지막 분봉", candle_close_kst=x["candle_close_kst"], status="잠정", basis_kst=iso(at), fixed_close_kst=iso(at // MIN * MIN))

    def settle_fx(self, now):
        """기다리던 평가와 체결에 쓸 분봉이 정해졌으면 정산 줄을 더한다: 평가는 marks.jsonl, 체결은 fill_fx.jsonl. 앞줄은 고치지 않는다."""
        wait, fills, c = self.m["wait"], self.m["fills"], lambda p: p["at"] // MIN * MIN
        self.desk.poke(now, [now // MIN * MIN] + [c(p) for p in wait + fills] + [int(k) for k, x in self.m.setdefault("snap", {}).items() if x], {c(p) for p in wait if now > self.desk.limit(p["at"])} | {int(k) for k, x in self.m["snap"].items() if x and now > self.desk.limit(int(k))} | {c(p) for p in fills if now > p["at"] + MIN})
        for p in list(fills):
            f = self.desk.pick_fill(p["at"], now)
            if f:
                fills.remove(p); self.log("fill_fx.jsonl", dict(ledger_n=p["ledger_n"], at_kst=iso(p["at"]), time_kst=iso(now), status="정산 완료", usdtkrw=dict(f, basis_kst=iso(p["at"])), dry_run=self.dry)); self.flush()
        for p in list(wait):
            f = self.desk.pick(p["at"], now)
            if f:
                wait.remove(p); self.mark_row(p, dict(f, basis_kst=iso(p["at"])), "정산 완료", now)

    def equity(self, quotes, fx=None):
        fx = fx or self.rate()
        if fx["rate"] is None and (self.b.s["pos"] or self.b.s["transit"] or any(a != "KRW" and x > 1e-9 for b in self.b.s["bal"].values() for a, x in b.items())):
            raise Gap("환율을 한 번도 받지 못해 원화로 잴 수 없음")
        return self.b.value_krw(fx["rate"], quotes)

    def mark_equity(self, eq, by, now):
        """실행 중 약 2초마다 본 값. 성적에 쓰는 최대 낙폭은 point()의 것이고, 이것은 더 촘촘히 본 참고값이다."""
        m = self.m; m["live_peak"] = max(m["live_peak"], eq); m["live_mdd"] = max(m["live_mdd"], 1 - eq / m["live_peak"]); m["equity"], m["by"], m["equity_at"] = won(eq), by, now

    def point(self, basis, eq, now, fx, at=None, how="호가", quotes=None, snap=None):
        """공통 기준의 평가 시점: 시작, 매시 정각, 체결 직후, 매일 07:30, 라운드 종료 (6-3). 장부 줄 번호와 닫는다고 본 가격, 쓴 호가의 시각을 남겨 누구나 다시 계산할 수 있다."""
        m = self.m; at = at or now; krw = sum(b.get("KRW", 0.0) for b in self.b.s["bal"].values())
        p = dict(no=m["marks"] + 1, basis=basis, at=at, ledger_n=self.b.s["n"], closes=self.b.closes, how=how, krw=krw, per=(eq - krw) / fx["rate"] if fx["rate"] else 0.0,      # 평가금액 = 원화 + 환율 x per
                 quotes=self.seen(quotes))
        p.update(snap or {})
        m["tail"].append(dict(no=p["no"], vals=[], count=basis != AFTER_END and (basis != "07:30" or bool(self.with_0730)), done=False)); st = fx.get("status", "확정")
        if st == "잠정":
            m["wait"].append(p)
        self.mark_row(p, fx, st, now, eq)

    def seen(self, quotes):
        return {k: dict(symbol=q["source_symbol"], exchange_time_kst=iso(q["ts"]), received_kst=iso(q["recv"]), best_bid=q["bids"][0][0], best_ask=q["asks"][0][0]) for k, q in (quotes or {}).items()}

    def mark_row(self, p, fx, status, now, eq=None):
        """평가 줄 하나. 최대 낙폭은 시점 순서대로 모든 스냅샷을 센다. 환율이 잠정인 금액도 그대로 세고(6-3), 정산되면 같은 시점에 정산 금액을 하나 더 넣어 뒤의 시점까지 다시 센다."""
        m = self.m; first = eq is not None; eq = eq if first else p["krw"] + p["per"] * fx["rate"]; peak, mdd = m["base"]; own = None
        e = next(x for x in m["tail"] if x["no"] == p["no"]); e["vals"].append(eq); e["done"] = status != "잠정"
        for x in m["tail"]:
            if x["count"]:
                for v in x["vals"]:
                    peak = max(peak, v); mdd = max(mdd, 1 - v / peak)
            if x["no"] == p["no"]:
                own = peak
        m["peak"], m["mdd"] = peak, mdd
        while m["tail"] and m["tail"][0]["done"]:
            x = m["tail"].pop(0)
            for v in x["vals"] if x["count"] else ():
                k = max(m["base"][0], v); m["base"] = [k, max(m["base"][1], 1 - v / k)]
        m["marks"] += 1; more = {} if not self.fixed else dict(no=m["marks"], status=status, **({} if first else dict(settles=p["no"])))
        self.log("marks.jsonl", dict(basis=p["basis"], at_kst=iso(p["at"]), time_kst=iso(now), ledger_n=p["ledger_n"], equity_krw=won(eq), usdtkrw=fx, close_prices=p["closes"], how=p["how"], quotes=p.get("quotes", {}),
                                     peak_krw=won(own), drawdown_pct=round(max(0.0, 1 - eq / own) * 100, 4), max_drawdown_pct=round(mdd * 100, 4), **more, dry_run=self.dry))
        if p["basis"] in ("07:30", "라운드 종료"):                       # 6-1
            self.log("daily.jsonl", dict(date=iso(p["at"])[:10], at_kst=iso(p["at"]), time_kst=iso(now), equity_krw=won(eq), usdtkrw=fx, return_pct=round((eq / self.cfg["start_krw"] - 1) * 100, 2),
                                         max_drawdown_pct=round(mdd * 100, 2), orders=m["orders"], how=p["how"], **more, dry_run=self.dry))
        if p["basis"] == "라운드 종료":
            m["end_fx"] = fx; m["equity"] = won(eq)
        self.flush()                                                  # 평가 줄과 상태가 어긋나지 않게 바로 저장

    def miss(self, basis, at, why):
        """실제 호가로 금액을 낼 수 없던 시점. 가격을 지어내지 않고 '누락'으로 적는다 (6-2, 6-3). 다음 바퀴에서 실제 호가를 받는 대로 '늦은 평가'를 남긴다."""
        m = self.m; m["marks"] += 1; m["late"] = f"{iso(at)[11:19]} {basis} 누락"; self.note(f"{basis} {iso(at)[:19]} 평가 누락: {why}")
        row = dict(at_kst=iso(at), time_kst=iso(self.mk.now()), equity_krw=None, usdtkrw=None, how=f"누락: {why}", no=m["marks"], status="누락", dry_run=self.dry)
        self.log("marks.jsonl", dict(basis=basis, ledger_n=self.b.s["n"], close_prices={}, peak_krw=won(m["peak"]), drawdown_pct=None, max_drawdown_pct=round(m["mdd"] * 100, 4), **row))
        if basis in ("07:30", "라운드 종료"):
            self.log("daily.jsonl", dict(date=iso(at)[:10], return_pct=None, max_drawdown_pct=round(m["mdd"] * 100, 2), orders=m["orders"], **row))
        self.flush()

    def books(self):
        """들고 있는 포지션마다 지금 받은 실제 호가."""
        return {k: self.mk.book(p["source_symbol"]) for k, p in self.b.s["pos"].items()}

    def after_fill(self, quotes, at=None):
        """at: 체결 시각. 고정 분봉 기준에서는 체결 줄과 그 직후 평가가 같은 기준시각, 같은 환율을 쓴다."""
        now = self.mk.now(); fx = self.fx_of(at) if self.fixed else self.rate()
        if fx.get("status") == "잠정":
            self.m["fills"].append(dict(ledger_n=self.b.s["n"], at=at))
        for again in (True, False):
            try:
                eq, by = self.equity(quotes, fx); break
            except Short as e:                                       # 방금 쓴 물량을 빼면 이 호가로는 나머지를 다 닫을 수 없음. 새 호가를 한 번 더 받아 본다
                try:
                    if not again:
                        raise Gap(str(e))
                    quotes = self.books()
                except Gap as g:
                    return self.miss("체결 직후", at or now, str(g))
        self.mark_equity(eq, by, now); self.point("체결 직후", eq, now, fx, at if self.fixed else None, quotes={k: q for k, q in quotes.items() if k in self.b.s["pos"]})

    def slots(self, now):
        """아직 적지 않은 평가 시각 가운데 now까지 온 것: (시각, 구분). 30분 자리 가운데 정각과 07:30, 그리고 종료 시각."""
        m = self.m or {}; half = 30 * MIN
        if m.get("closed", True):                                    # 라운드가 없거나 끝났으면 적을 시각도 없다
            return []
        name = lambda x: "라운드 종료" if x >= m["end"] else "07:30" if x % (24 * HOUR) == 22 * HOUR + half else "매시 정각" if x % HOUR == 0 else None      # 07:30 KST
        return [(x, name(x)) for x in sorted({*range((m["marked"] // half + 1) * half, m["end"], half), m["end"]}) if x <= now and name(x)]

    def take(self, now, quotes=None, final=False):
        """평가 시각이 되면 그때의 잔고와 호가를 잡아 둔다. 금액은 환율이 정해질 3초 뒤에 적는다. 잔고나 포지션이 바뀌기 전에도 먼저 불러, 바뀐 뒤의 값이 그 시각의 평가로 들어가지 않게 한다.
        포지션이 있으면 그 시각부터 5초 안에 받은 실제 호가여야 한다. 못 받으면 '누락'이다. quotes: 방금 받은 호가. final: 곧 포지션이 바뀌므로 더 기다릴 수 없음."""
        hold = bool(self.b.s["pos"])
        for x, basis in self.slots(now):
            snap = self.m.setdefault("snap", {})
            if str(x) in snap:
                continue
            why = "그 시각의 실제 호가를 5초 안에 받지 못함"; q = {}
            if hold and now - x <= ON_TIME:
                try:
                    q = quotes if quotes and set(quotes) == set(self.b.s["pos"]) else self.books()
                    if not all(x <= k["recv"] <= x + ON_TIME and k["ts"] >= x - ON_TIME for k in q.values()):
                        raise Gap("호가를 받은 시각이 그 시각부터 5초 안이 아님")
                    self.b.value_krw(1.0, q)
                except (Gap, Reject) as e:
                    if not final and self.mk.now() - x <= ON_TIME:
                        self.note(e); continue                       # 5초가 지나기 전이면 다음 바퀴에서 새 호가로 다시
                    self.miss(basis, x, f"{why} ({e})"); snap[str(x)] = None; continue
            elif hold:
                self.miss(basis, x, why); snap[str(x)] = None; continue
            one, _ = self.b.value_krw(1.0, q); krw = sum(b.get("KRW", 0.0) for b in self.b.s["bal"].values())      # 평가금액 = 원화 + 환율 x per
            snap[str(x)] = dict(ledger_n=self.b.s["n"], krw=krw, per=one - krw, closes=self.b.closes, quotes=self.seen(q), usdt=self.usdt())

    def usdt(self):
        return sum(b.get("USDT", 0.0) for b in self.b.s["bal"].values()) + sum(t["amount"] for t in self.b.s["transit"] if t["asset"] == "USDT")

    def due_points(self, now):
        """지난 점검 뒤에 온 정각과 07:30, 종료 시각의 평가. 그 시각에 잡아 둔 잔고와 호가로만 적는다. 놓친 시각은 '누락'으로 남기고, 지금 실제 호가로 잰 것은 지금 시각의 '늦은 평가'로 따로 적는다.
        종료 시각을 놓치면 종료 평가금액을 정하지 않는다. 주최자가 확인할 때까지 '종료 미확정'으로 끝낸다."""
        m = self.m; self.take(now); snap = m.setdefault("snap", {})
        for x, basis in self.slots(now):
            if x > now - 3000 or str(x) not in snap:
                break
            z = snap[str(x)]; last = x >= m["end"]
            if z:
                fx = self.fx_of(x) if self.fixed else self.mk.fx(x)
                if fx["rate"] is None and z["per"]:                  # 그 시각 전의 분봉을 하나도 모르면 업비트 기록에서 정해질 때까지 기다린다
                    f = self.fixed and self.desk.pick(x, now)
                    if not f:
                        break
                    fx = dict(f, status="확정", basis_kst=iso(x))
                eq = z["krw"] + z["per"] * (fx["rate"] or 0.0); m["late"] = None
                if last:
                    m["end_at"] = z
                m["marked"] = x; del snap[str(x)]; self.point(basis, eq, now, fx, x, "호가" if z["closes"] else "현금만 있어 호가가 필요 없음", snap={k: z[k] for k in ("ledger_n", "krw", "per", "closes", "quotes")})
            else:
                m["marked"] = x; del snap[str(x)]
                if last:
                    m["unconfirmed"] = f"종료 시각 {iso(x)[:19]}의 실제 호가를 받지 못함. 주최자 확인 전에는 종료 평가금액을 정하지 않음"
            if last:
                m["closed"] = True
        if m.get("late") and (not m["closed"] or m.get("unconfirmed")):
            quotes = self.books(); at = self.mk.now(); fx = self.fx_of(at) if self.fixed else self.rate(); eq, by = self.equity(quotes, fx)
            why, m["late"] = m["late"], None; self.mark_equity(eq, by, at); self.point(AFTER_END if m["closed"] else "늦은 평가", eq, at, fx, at, f"{why}, 받는 대로 지금 실제 호가로 평가" + (" (종료 평가금액이 아님, 주최자 확인용)" if m["closed"] else ""), quotes)

    # ------------------------------------------------------------ 주문 실행: 호가가 갱신될 때마다 보이는 잔량의 10% 안에서 나눠 체결
    def work(self, sym, side, qty, reason, reduce, band, seconds, lev=None, tiers=None, note=None, own=None):
        signal = self.mk.now(); end = signal + seconds * 1000; i = self.mk.instruments()[sym]; step = i["lot"] * i["ct"]; done = cash = 0.0; key = K(sym)
        first = None; wide = band; f = self.cfg["fees"][VENUE]["swap"] + self.cfg["extra_cost"]; tier_rows, tier_ms = tiers or (None, None)
        while qty - done >= max(step, i["min"] * i["ct"] if not done else step) * (1 - 1e-6):
            now = self.mk.now()
            if now > end and not reduce:
                break
            if reduce and (key not in self.b.s["pos"] or now - signal > 600_000):      # 10분 넘게 못 닫으면 다음 바퀴에서 다시
                break
            try:
                fx = self.rate(); q = self.mk.book(sym); now = self.mk.now(); self.expect(now); self.take(now, {key: q}, True)
                if now >= (self.m or {}).get("end", math.inf):                         # 종료 시각 뒤에는 닫는 체결도 하지 않는다. 남은 포지션은 종료 시각의 호가로 평가한다
                    break
                fx = self.fx_of(now) if self.fixed else fx; top = q["asks" if side == "buy" else "bids"][0][0]; first = first or top
                want = qty - done
                if not reduce:                                   # 개시증거금과 비용이 평가금액 안에 들어가는 만큼만
                    out = q["bids" if side == "buy" else "asks"][0][0]; mk = {key: out}; eq = self.b.bal(VENUE, "USDT") + self.b.upnl(VENUE, mk)
                    have = abs(self.b.s["pos"].get(key, {}).get("qty", 0.0)) * out
                    want = min(want, .998 * (eq - have / lev) / (top * (1 / lev + f + abs(top / out - 1) + wide)))
                if want < step * (1 - 1e-6):
                    break
                row = self.b.swap(now, q, side, want, signal, reason, tiers=tier_rows, tiers_ms=tier_ms, own=own, lev=lev, reduce_only=reduce,
                                  limit=top * (1 + wide if side == "buy" else 1 - wide), step=step, note=dict(note or {}, usdtkrw=fx, contract=dict(quote_contract_coins=i["ct"], lot_contracts=i["lot"], contracts_rounded="내림"), **(dict(dry_run=True) if self.dry else {})))
                done += row["qty"]; cash += row["qty"] * row["price"]; self.after_fill({key: q}, now)      # 체결 줄과 그 직후 평가는 한 묶음으로 저장된다
            except Reject as e:
                self.note(f"{sym} {e}")
            except Gap as e:
                self.note(e)
            if reduce and self.mk.now() - signal > 20_000:
                wide = min(.02, wide * 1.2)                      # 닫는 일이 늦어지면 더 불리한 단계까지 쓴다
            if qty - done >= step * (1 - 1e-6):
                self.sleep(.6)
                if reduce and key in self.b.s["pos"]:
                    try:
                        self.check_liquidation(sym)
                    except Gap as e:                             # 표시가격이 끊겨도 닫는 일은 이어 간다
                        self.note(e)
        if done:
            self.log("orders.jsonl", dict(time_kst=iso(signal), symbol=sym, side=side, reduce_only=reduce, asked=qty, filled=done, average=cash / done, first_best=first,
                                          impact_bp=round((cash / done / first - 1) * (1e4 if side == "buy" else -1e4), 2), seconds=round((self.mk.now() - signal) / 1000, 1),
                                          notional_usdt=round(cash), reason=reason, dry_run=self.dry))
        return done

    # ------------------------------------------------------------ 시작: 원화 500만원 -> USDT -> 바이낸스
    def start(self, at, end):
        """at: 라운드 시작 시각. 작업이 늦게 켜졌거나 환율이 끊겨도 현금 500만원의 시작 줄과 시작 평가는 언제나 만든다. 평가 기준시각은 at이고, 실제로 적은 시각도 함께 남는다."""
        self.m = dict(round=self.round["id"], started=at, end=end, status="running", goal_at=None, trade=None, flat=at, hour=None, due=[], fx=None, marked=at, closed=False, peak=float(self.cfg["start_krw"]), mdd=0.0, live_peak=float(self.cfg["start_krw"]), live_mdd=0.0, equity=self.cfg["start_krw"],
                      base=[float(self.cfg["start_krw"]), 0.0], tail=[], wait=[], fills=[], marks=0, end_fx=None, over=None, late=None, snap={}, end_at=None, unconfirmed=None,
                      by={}, equity_at=at, csv=0, scan=None, orders=0, strategy=self.p["name"])
        first = self.mk.now()
        while self.fixed and not self.desk.get(at) and self.mk.now() <= min(at + MIN, first + 20_000):      # 시작 시각의 고정 분봉을 20초까지 기다린다. 못 받으면 잠정으로 적고 나중에 정산한다
            self.desk.poke(self.mk.now(), [at // MIN * MIN]); self.sleep(.5)
        now = self.mk.now() if self.fixed else at; late = now - at > 60_000
        self.fx = self.m["fx"] = self.fx_of(at) if self.fixed else self.rate()
        self.b.deposit(now, "upbit", "KRW", float(self.cfg["start_krw"]), f"{self.round['name']} 시작, 전액 현금 (1-1, 1-3)" + (f", 시작 시각은 {iso(at)[:19]}이고 작업이 늦게 켜져 {iso(now)[11:19]}에 적음" if late else "") + (", 예행이며 대회 아님" if self.dry else ""))
        self.point("시작", float(self.cfg["start_krw"]), now, self.fx, at, "현금만 있어 호가가 필요 없음")

    def route(self, now, amount=0.0):
        """업비트에서 바이낸스로 지금 보내도 되는지 (1-5). 막혔거나 확인되지 않았으면 현금으로 기다리고 1분마다 다시 본다."""
        c = self.cfg["funding_in"]; x = self.mk.route_open("upbit", VENUE, "USDT", c["network"], amount); x = x if isinstance(x, dict) else dict(ok=bool(x), why=[] if x else ["입출금 경로가 막힘"], evidence={})
        self.route_at = 0 if x["ok"] else now
        for w in x["why"]:
            self.note("전송 보류: " + w)
        return x

    def bring_cash(self, now):
        """업비트 실제 매도호가로 USDT를 사고, 시간과 수수료를 들여 바이낸스로 옮긴다. 도착 전에는 쓰지 못한다."""
        krw = self.b.bal("upbit", "KRW"); c = self.cfg["funding_in"]
        if not c.get("allowed", True):                              # 전송 근거가 인정되지 않으면 보내지 않는다. 선물 증거금이 없으므로 현금으로 라운드를 마친다
            self.note("전송이 제외되어 현금으로 있음"); return True
        if krw > 10_000:
            q = self.mk.usdt_book(); f = 1 + self.cfg["fees"]["upbit"]["spot"] + self.cfg["extra_cost"]; px = q["asks"][0][0]
            t = self.mk.now(); self.take(t); self.b.spot(t, q, "buy", krw / f / px * (1 - 1e-9), "KRW", now, "증거금용 USDT 매수", limit=px, step=1e-4, note=dict(usdtkrw=self.fx_of(t) if self.fixed else self.rate())); self.after_fill({}, t); return True
        usdt = self.b.bal("upbit", "USDT")
        if usdt > 10:
            x = self.route(now, usdt - c["fee_usdt"])                 # 보내기 바로 전에 출금·입금 가능 여부와 최소 수량을 다시 본다
            if x["ok"]:
                self.b.transfer(self.mk.now(), "upbit", VENUE, "USDT", usdt - c["fee_usdt"], c["fee_usdt"], c["minutes"], network=c["network"], proof=x["evidence"]); self.flush()
            return True
        return False

    # ------------------------------------------------------------ 보유 중 점검
    def liquidate(self, sym, mark, basis):
        """표시가격이 청산 조건에 닿았으면 OKX 단계대로 처리하고 평가를 남긴다. 부분청산이면 남은 포지션을 이어서 관리한다."""
        k = K(sym); self.take(self.mk.now(), None, True); row = self.b.liquidate_if_needed(self.mk.now(), VENUE, {k: mark}, basis)
        if row:
            gone = k not in self.b.s["pos"]
            if gone:
                self.m["trade"] = None
            try:
                quotes = self.books(); at = self.mk.now(); fx = self.fx_of(row["ms"]) if self.fixed else self.rate(); eq, by = self.equity(quotes, fx); self.mark_equity(eq, by, at); self.point("체결 직후", eq, at, fx, row["ms"] if self.fixed else None, quotes=quotes)
            except (Gap, Short) as e:
                self.miss("체결 직후", row["ms"], str(e))
            self.publish("강제청산" if gone else "부분청산")
        return bool(row)

    def check_liquidation(self, sym):
        mark, ts = self.mark = self.mk.mark(sym); return self.liquidate(sym, mark, f"OKX 표시가격 {mark} ({iso(ts)})")

    def minute_check(self, now):
        """지난 점검 뒤에 닫힌 1분봉으로, 그 사이 표시가격이 청산가를 넘었는지와 가격이 손절선을 넘었는지 다시 본다. 실행이 끊겼던 동안도 여기서 잡힌다."""
        t = self.m["trade"]; sym = t["sym"]; k = K(sym); upto = now // MIN * MIN
        if upto <= t["checked"]:
            return False
        since = t["checked"]; s = t["side"]
        rows = [r for r in self.mk.candles(sym, "1m", since=since, mark=True) if r[0] < upto]; last = [r for r in self.mk.candles(sym, "1m", since=since) if r[0] < upto]
        if not rows or rows[-1][0] < upto - MIN or not last or last[-1][0] < upto - MIN:
            if now - since > 5 * MIN:
                self.note(f"{sym} 1분봉이 늦음")
            return False
        for r in rows:
            w = r[3] if s > 0 else r[2]
            if r[0] >= t["opened"] and s * (w - self.b.liquidation_price(k)) <= 0 and self.liquidate(sym, w, f"{iso(r[0])} OKX 1분봉 표시가격 {w}"):
                if not self.m["trade"]:
                    return True
                t["checked"] = r[0] + MIN; self.flush()          # 부분청산된 분은 다시 보지 않는다
        hit = any(r[0] >= t["opened"] and s * ((r[3] if s > 0 else r[2]) - t["line0"]) <= 0 for r in last)
        t["checked"], t["line0"] = upto, S.stop_line(t, self.p)
        if hit:
            t["hit"] = "추적 손절 (1분봉이 손절선을 넘음)"
        return False

    def funding(self, now):
        self.expect(now); self.collect(now)

    def expect(self, now):
        """정산 시각이 지나면 그때의 수량을 적어 둔다. 거래소에 묻지 않으므로 조회가 끊겨도 멈추지 않는다. 다음 정산 시각은 받기 전까지 1시간 뒤(OKX의 가장 짧은 간격)로 잡아, 끊긴 동안의 정산도 빠뜨리지 않는다."""
        t = self.m and (self.m["trade"] or self.m.get("pending"))
        while t and now >= t.get("funding", math.inf):
            p = self.b.s["pos"].get(K(t["sym"])); at = t["funding"]
            if p and not any((d["sym"], d["since"]) == (t["sym"], at) for d in self.m["due"]):
                self.m["due"].append(dict(sym=t["sym"], qty=p["qty"], since=at, guess=bool(t.get("guess"))))
            t["funding"], t["guess"] = at + HOUR, True

    def collect(self, now):
        """거래소가 확정한 요율과 정산 시각에 시작한 표시가격 1분봉이 모두 나오면 뺀다. 그 전에는 몇 시간이 지나도 지우지 않고 20초마다 다시 묻는다. 그 사이 닫았어도 낸다."""
        t = self.m["trade"] or self.m.get("pending")
        if t and t.get("guess") and now - t.get("asked", 0) >= 5_000:
            t["asked"] = now
            try:
                n = self.mk.next_funding(t["sym"])[0]
                if n > now:
                    t["funding"], t["guess"] = n, False
            except Gap as e:
                self.note(e)
        for d in list(self.m["due"]):
            if now - d.get("tried", 0) < 20_000:
                continue
            d["tried"] = now; x = d["since"]
            try:
                h = self.mk.funding_history(d["sym"], x)
                if x not in h:
                    if any(y > x for y in h):                        # 거래소 기록이 이 시각을 지나갔는데 정산이 없다: 간격이 바뀌었거나, 끊긴 동안 어림한 시각이다
                        self.m["due"].remove(d); self.note(f"{d['sym']} {iso(x)[:16]}에는 펀딩 정산이 없었음")
                    continue
                c = next((y for y in self.mk.candles(d["sym"], "1m", since=x - 2 * MIN, mark=True) if y[0] == x), None)
            except Gap as e:
                self.note(e); continue
            if not c:
                self.note(f"{d['sym']} {iso(x)[:16]} 정산 시각의 표시가격 봉을 기다림"); continue
            self.take(now, None, True); self.b.funding(now, K(d["sym"]), d["qty"], c[1], h[x], x, SOURCE, dict(mark="정산 시각에 시작한 OKX 표시가격 1분봉의 시가", checked_kst=iso(now), realized_rate=h[x]))
            self.m["due"].remove(d); self.flush()

    def exit(self, reason, frac=1.0):
        t = self.m["trade"]; sym = t["sym"]; p = self.b.s["pos"][K(sym)]; i = self.mk.instruments()[sym]; step = i["lot"] * i["ct"]
        if frac == 1.0:
            t["hit"] = t.get("hit") or reason                    # 닫다가 끊겨도 이어서 끝까지 닫는다
        qty = abs(p["qty"]) if frac == 1.0 else max(step, int(abs(p["qty"]) * frac / step) * step)
        self.work(sym, "sell" if t["side"] > 0 else "buy", qty, reason, True, self.p["exit_band"], 60)
        if K(sym) not in self.b.s["pos"]:
            self.m["trade"] = None
            if t.get("hit") == "이익 확정" and self.p["take_again"]:
                self.m["hour"] = None                                # 전부 확정했으면 정각을 기다리지 않고 바로 다음 자리를 본다
        self.flush(); self.publish(reason)

    def manage(self, now):
        t = self.m["trade"]; sym = t["sym"]; k = K(sym)
        if self.check_liquidation(sym) or self.minute_check(now):
            return
        q = self.mk.book(sym); now = self.mk.now(); s = t["side"]; px = q["bids" if s > 0 else "asks"][0][0]
        self.b.usable(q, now, 0, True)
        try:
            eq, by = self.equity({k: q}); self.mark_equity(eq, by, now)
        except Short as e:                                           # 잔량이 모자라 금액을 낼 수 없어도 손절은 본다
            eq = 0.0; self.note(e)
        t["entry"] = self.b.s["pos"][k]["entry"]; t["px"] = px
        if eq >= self.cfg["goal_krw"] * 1.002:
            return self.exit(f"목표 {self.cfg['goal_krw'] // 10_000:,}만원")
        if t.get("guard") and self.keep(eq / 1.002, now):            # 2안 설정이 생긴 뒤에 연 거래만. 그 전에 들고 있던 거래는 1안 그대로
            return self.exit("2안 지키기")
        line = S.stop_line(t, self.p)
        if t.get("hit") or s * (px - line) <= 0:
            return self.exit(t.get("hit") or ("본전 손절" if t["took"] else "추적 손절"))
        if t.get("until"):                                           # 초단타: 정해 둔 시간이 되면 닫고, 늘리거나 나눠 닫지 않는다
            return self.exit("초단타 시간 끝") if now >= t["until"] else None
        if s * (px - t["best"]) > 0:
            t["best"] = px
        tl = S.take_line(t, self.p)
        if tl and s * (px - tl) >= 0:
            full = self.p["take_frac"] >= 1; t["took"] = True; self.exit("이익 확정" if full else "이익 일부 확정", 1.0 if full else self.p["take_frac"])
            if self.m["trade"]:
                t["line0"] = S.stop_line(t, self.p)
            return
        hour = now // 3_600_000
        if hour != self.m["hour"] and self.p["reinvest_below"] and not t["took"]:
            self.m["hour"] = hour; tiers = self.mk.tiers(sym, px); own = self.mk.own_limit(sym, tiers[0], px); eq = self.b.bal(VENUE, "USDT") + self.b.upnl(VENUE, {k: px}); have = abs(self.b.s["pos"][k]["qty"]) * px
            lev = min(t["lev"], self.cap(own, eq * t["lev"] / px))
            if have < self.p["reinvest_below"] * eq * lev:
                self.work(sym, "buy" if s > 0 else "sell", (eq * lev - have) / px, "이익 재투자", False, self.p["entry_band"], 45, lev, tiers, own=own); self.publish("이익 재투자")

    # ------------------------------------------------------------ 진입
    def cap(self, own, qty):
        """이 크기에 쓸 수 있는 배율. OKX 공식 한도와 자체 제한 가운데 낮은 쪽이고, 진입 크기에만 쓴다."""
        lev = Book.tier(own, qty)[0]; c = self.cfg.get("common_leverage_cap")
        return min(lev, c) if c else lev

    def idle(self, now):
        """본 전략이 포지션 없이 지난 시간(시간 단위). 기준 시각은 state.json에 있어 재시작과 이어받기 뒤에도 이어지고, 새 라운드는 시작 시각부터 센다. 초단타는 이 시계를 되돌리지 않는다."""
        m = self.m; t = m["trade"] or m.get("pending")
        if t and not t.get("until"):
            m["flat"] = now
        elif "flat" not in m:                                    # 이 기능이 없던 때의 상태를 이어받음: 마지막으로 닫은 체결, 없으면 라운드 시작
            f = self.out / "ledger.jsonl"; rows = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []
            m["flat"] = max([r["ms"] for r in rows if r["kind"] in ("swap", "liquidation")], default=m["started"])
        return (now - m["flat"]) / HOUR

    def left(self, now):
        return (self.m["end"] - now) / HOUR

    def near(self, now):
        """지금 가진 돈과 남은 시간으로는 1,000만원이 너무 멀어 2안으로 들어갈 자리인지."""
        return S.guarded(self.p, self.m["equity"] / self.cfg["start_krw"], self.left(now))

    def keep(self, eq, now):
        """2안에서 더 걸지 않고 지킬 때: 원금의 guard_goal배를 넘었고, 그 금액과 남은 시간으로는 1,000만원이 너무 멀다."""
        x = eq / self.cfg["start_krw"]; return bool(self.p["guard"]) and x >= self.p["guard_goal"] and S.guarded(self.p, x, self.left(now))

    def enter(self, sym, side, dv, reason, seconds=None, quick=None):
        q = self.mk.book(sym); px = q["asks" if side > 0 else "bids"][0][0]; tiers = self.mk.tiers(sym, px); own = self.mk.own_limit(sym, tiers[0], px); eq = self.b.bal(VENUE, "USDT"); stop = S.stop_width(dv, self.p)
        lev = S.leverage(stop, self.cap(own, 0), self.p)
        for _ in range(4):                                       # 크기가 커지면 한도가 내려가는 구간표를 맞춘다
            lev = S.leverage(stop, self.cap(own, eq * lev / px), self.p)
        size = lev
        if quick:
            stop, size = quick["stop"], min(quick["size"], lev); lev = max(1.0, size)
        if lev < 1:
            self.note(f"{sym} 배율 {lev}, 열지 않음"); return False
        nf = self.mk.next_funding(sym)[0]; now = self.mk.now()
        self.m["pending"] = dict(sym=sym, side=side, stop=stop, lev=lev, funding=nf, **(dict(until=quick["until"]) if quick else {}), **(dict(guard=True) if self.p["guard"] else {})); self.flush()
        self.work(sym, "buy" if side > 0 else "sell", eq * size / px, reason, False, self.p["entry_band"], seconds or self.p["entry_seconds"], lev, tiers, dict(strategy=self.p["name"], stop_frac=stop), own)
        return self.adopt()

    def adopt(self):
        """체결된 포지션에 손절선을 붙인다. 진입하는 도중에 작업이 끊겼어도 다음 작업이 여기서 이어받는다."""
        d = self.m.pop("pending", None)
        if not d or K(d['sym']) not in self.b.s["pos"]:
            self.flush(); return False
        e = self.b.s["pos"][K(d['sym'])]["entry"]; now = self.mk.now(); self.m["orders"] += 1
        t = self.m["trade"] = dict(sym=d["sym"], side=d["side"], stop=d["stop"], best=e, took=False, entry=e, lev=d["lev"], opened=now, checked=now // MIN * MIN + MIN, funding=d["funding"], guess=d.get("guess", False), px=e, **{x: d[x] for x in ("until", "guard") if d.get(x)})
        t["line0"] = S.stop_line(t, self.p); self.flush(); self.publish(f"{d['sym']} 진입"); return True

    def quick(self, now):
        """예비용 초단타. 본 전략이 quick_after_h 동안 들어가지 못했을 때만, 작은 크기로 quick_hold_min분만 잡는다.
        매시 5분부터 시작해 정각 전에 반드시 닫으므로 정각 평가와 본 전략의 판단을 막지 않는다. 포지션을 들고 있을 때는 이 함수를 부르지 않아 청산과 손절 점검 간격도 그대로다."""
        p, five = self.p, 5 * MIN; slot = now // five * five; hold = p["quick_hold_min"]
        if not p["quick"] or self.idle(now) < p["quick_after_h"] or slot == self.m.get("slot") or not 3000 <= now - slot <= 60_000 or not 5 <= slot % HOUR // MIN < 60 - hold:
            return
        vol = {n: v for n, v in self.mk.volumes() if v >= p["min_volume"] and n.split("-")[0] not in S.STABLE}; out = []
        for n in list(vol)[:p["universe"]]:
            rows = self.mk.candles(n, "5m", limit=30)
            if rows and rows[-1][0] == slot - five:
                x = S.burst(rows, vol[n], p)
                if x:
                    out.append((n, x))
        self.m["slot"] = slot
        for n, x in sorted(out, key=lambda c: -abs(c[1])):
            dv = S.signal(self.mk.candles(n, "1H", limit=p["slow"] + 5), p)[1]
            try:
                ok = dv and self.deep((n, x, dv))
            except Reject:
                ok = False
            now = self.mk.now()
            if now - slot > 75_000:
                break
            if ok:
                self.log("scans.jsonl", dict(time_kst=iso(now), quick=True, pick=n, score=round(x, 2), idle_h=round(self.idle(now), 1), dry_run=self.dry))
                self.enter(n, 1 if x > 0 else -1, dv, f"초단타 2시간 돌파 {x:.1f}배", 15, dict(size=p["quick_size"], stop=p["quick_stop"] * dv / 96 ** .5, until=slot + hold * MIN - 20_000)); break

    def deep(self, c):
        """지금 보이는 잔량의 10%만으로 포지션 전체를 한 번에 닫아도 평균 밀림이 max_impact 안인지. 양쪽 호가를 모두 본다."""
        q = self.mk.book(c[0]); eq = self.b.bal(VENUE, "USDT"); top = q["asks"][0][0]; rows = self.mk.own_limit(c[0], self.mk.tiers(c[0], top)[0], top); lev = self.cap(rows, 0); bad = []
        for _ in range(4):
            lev = S.leverage(S.stop_width(c[2], self.p), self.cap(rows, eq * lev / top), self.p)
        for side, k in (("sell", "bids"), ("buy", "asks")):
            top = q[k][0][0]; n = eq * lev / top; got, px, _ = self.b.walk(q, side, n)
            bad.append(abs(px / top - 1) if px and got >= n * (1 - 1e-9) else 1.0)
        return max(bad) <= self.p["max_impact"]

    def look(self, now):
        """새 1시간봉이 닫힌 뒤 한 번 신호를 계산한다."""
        hour = now // 3_600_000
        if hour == self.m["hour"] or now % 3_600_000 < 4000:
            return
        names = [n for n, v in self.mk.volumes() if v >= self.p["min_volume"] and n.split("-")[0] not in S.STABLE][:self.p["universe"]]
        names = ["BTC-USDT-SWAP"] + [n for n in names if n != "BTC-USDT-SWAP"]; hours = {}
        for n in names:
            rows = self.mk.candles(n, "1H", limit=self.p["slow"] + 5)
            if rows and rows[-1][0] == (hour - 1) * 3_600_000:
                hours[n] = rows
        if "BTC-USDT-SWAP" not in hours or len(hours) < len(names) * .8:
            if now % 3_600_000 > 5 * MIN:
                self.m["hour"] = hour; self.note("1시간봉이 5분 넘게 비어 이번 시간은 건너뜀")
            return
        idle = self.idle(now); p = S.eased(self.p, idle); easy = "" if (p["min_score"], p["btc_filter"]) == (self.p["min_score"], self.p["btc_filter"]) else f", {idle:.0f}시간 현금이라 조건을 낮춤"
        cands, btc = S.rank(hours, p); self.m["hour"] = hour; best, thin = None, []
        for c in cands:                                      # 호가가 얇아 급할 때 빠져나오기 어려운 종목은 건너뛰고 다음으로 강한 것을 본다
            try:
                ok = self.deep(c)
            except Reject:
                ok = False
            except Gap:
                self.m["hour"] = None; raise
            if ok:
                best = c; break
            thin.append(c[0])
        self.m["scan"] = dict(time_kst=iso(self.mk.now()), coins=len(hours), btc_24h_pct=round((2.718281828459045 ** btc - 1) * 100, 2), pick=best and best[0], score=best and round(best[1], 2), too_thin=thin, idle_h=round(idle, 1), min_score=p["min_score"], btc_filter=p["btc_filter"])
        self.log("scans.jsonl", dict(self.m["scan"], dry_run=self.dry))
        if best:
            try:
                self.enter(best[0], 1 if best[1] > 0 else -1, best[2], f"추세 점수 {best[1]:.2f}{easy}{', 2안' if self.near(now) else ''}")
            except Gap:
                if not self.m.get("pending"):
                    self.m["hour"] = None                        # 열기 전에 끊겼으면 이번 시간에 다시 본다
                raise

    # ------------------------------------------------------------ 한 바퀴
    def ready(self, now):
        """새 거래를 해도 되는지: 환율을 한 번은 받았고, 아직 원화면 전송 경로가 열려 있어야 USDT를 산다."""
        if not self.fx["rate"]:
            return False
        if self.b.bal("upbit", "KRW") <= 10_000 or not self.cfg["funding_in"].get("allowed", True):
            return True
        return now - self.route_at >= MIN and self.route(now)["ok"]

    def scan_held(self, mk, hour, held):
        """들고 있는 동안의 후보 표. 따로 도는 실에서 읽기만 하고, 장부와 상태를 건드리지 않는다."""
        names = [n for n, v in mk.volumes() if v >= self.p["min_volume"] and n.split("-")[0] not in S.STABLE][:self.p["universe"]]; hours = {}
        for n in dict.fromkeys(["BTC-USDT-SWAP", held] + names):
            rows = mk.candles(n, "1H", limit=self.p["slow"] + 5)
            if rows and rows[-1][0] == (hour - 1) * HOUR:
                hours[n] = rows
            self.rest(.2)
        cands, btc = S.rank(hours, self.p); own = S.signal(hours[held], self.p)[0] if held in hours else None
        return dict(time_kst=iso(mk.now()), holding=held, held_score=own and round(own, 2), coins=len(hours), btc_24h_pct=round((2.718281828459045 ** btc - 1) * 100, 2), others=[[n, round(z, 2)] for n, z, _ in cands if n != held][:5])

    def watch(self, now):
        """들고 있는 동안에도 매시 다른 코인의 점수를 기록한다. 기록만 하고 매매에는 쓰지 않는다. 정각 일이 끝난 3분 뒤에, 2초마다 도는 손절 점검과 따로 돈다. 실패하면 그 시간은 건너뛴다."""
        job = self.look_job
        if job and job.done():
            self.look_job = None
            try:
                self.m["watch"] = job.result(); self.log("scans.jsonl", dict(self.m["watch"], dry_run=self.dry))
            except Exception as e:
                self.note(f"들고 있는 동안의 후보 기록을 건너뜀: {type(e).__name__}")
        t, hour = self.m["trade"], now // HOUR
        if self.p["watch"] and self.looker and t and not self.look_job and hour != self.look_hour and 3 * MIN <= now % HOUR < 50 * MIN:
            self.look_hour = hour; self.look_job = self.looker.submit(self.scan_held, self.looker_mk, hour, t["sym"])

    def aside(self, f, now):
        """평가나 펀딩 조회가 끊겨도 손절과 청산 점검은 이어 간다."""
        try:
            f(now)
        except (Gap, Reject) as e:
            self.note(e)

    def tick(self):
        if self.fixed:
            self.rate()                                              # 새 분봉 요청과 정산을 먼저 돌린다. 기다리지 않는다
        now = self.mk.now(); m = self.m; last = m["end"] - self.cfg["close_before_end_s"] * 1000; self.b.settle(now); self.expect(now); self.aside(self.due_points, now)
        if m["trade"] and K(m["trade"]["sym"]) not in self.b.s["pos"]:      # 다 닫은 체결은 저장됐는데 그 바로 뒤에 작업이 꺼진 경우
            m["trade"] = None
        if m.get("pending") and not m["trade"]:
            self.adopt()
        self.idle(now)
        try:
            if m["trade"] and now < m["end"]:
                if now >= last:                                      # 종료 시각 뒤에 체결하지 않도록 조금 먼저 닫는다
                    self.exit("라운드 종료")
                else:
                    self.manage(now)
            elif now < last and not m["goal_at"] and not m["over"] and not (m["orders"] and m["equity"] >= self.cfg["goal_krw"]) and not self.b.s["transit"] and self.ready(now) and not self.bring_cash(now) and self.b.bal(VENUE, "USDT") > OWN_MIN_USDT and not self.keep(m["equity"], now):
                self.look(now)
                if not m["trade"]:
                    self.quick(self.mk.now())
        finally:
            self.aside(self.collect, self.mk.now())                  # 펀딩비 조회는 언제나 손절과 청산 점검 뒤에
            self.watch(self.mk.now())
        if not m["trade"] or m.get("closed"):
            live = self.rate(); fx = (m["end_fx"] or live) if self.fixed else live
            if not self.b.s["pos"]:
                eq, by = self.equity({}, fx); self.mark_equity(eq, by, self.mk.now())      # 끝난 뒤에는 종료 시각의 환율로 본다
            elif m.get("end_at"):                                    # 종료 시각까지 다 닫지 못함: 그 시각의 실제 호가로 잰 금액에서, 그 시각에 정산된 펀딩비만 뺀다
                z = m["end_at"]; eq = z["krw"] + max(0.0, z["per"] - (z["usdt"] - self.usdt()) * (1 - self.cfg["fees"]["upbit"]["spot"] - self.cfg["extra_cost"])) * fx["rate"]; self.mark_equity(eq, m["by"], self.mk.now())
            else:
                eq = m["equity"]
            if m["orders"] and eq >= self.cfg["goal_krw"] and not m["goal_at"] and fx.get("status") != "잠정":
                m["goal_at"] = self.mk.now()                      # 6-4. 순위는 종료 시점에 정하므로 새 거래 없이 끝까지 평가만 적는다
            if won(eq) <= 0 and not m.get("unconfirmed"):                                         # 6-4: 탈락은 평가금액 0원일 때만. 새로 거래하기에 너무 작은 돈은 그대로 들고 평가만 이어 간다
                m["over"] = "eliminated"
            elif m["closed"] and not m["due"] and not m.get("late"):  # 종료 시각의 평가를 남기고, 밀린 펀딩비까지 뺀 뒤 끝낸다. 종료 시각을 놓쳤으면 확정하지 않고 끝낸다
                m["over"] = "end_unconfirmed" if m.get("unconfirmed") else "round_finished"
            if m["over"] and not m["wait"] and not m["fills"] and (m["closed"] or m["marked"] >= self.mk.now() // HOUR * HOUR):       # 환율을 기다리는 평가나 체결, 막 지난 정각의 평가가 남았으면 마치고 끝낸다
                m["status"] = m["over"]
            if m["status"] != "running":
                m["finished"] = self.mk.now()
        self.report(now)

    def report(self, now):
        m = self.m
        if now - m["csv"] >= 10 * MIN or m["status"] != "running":
            m["csv"] = now; f = self.out / "equity.csv"; new = not f.exists()
            with open(f, "a", encoding="utf-8") as h:
                h.write(("time_kst,equity_krw,usdtkrw,drawdown_pct,dry_run\n" if new else "") + f"{iso(m['equity_at'])},{m['equity']},{m['fx']['rate']},{(1 - m['equity'] / m['live_peak']) * 100:.2f},{int(self.dry)}\n")
            put(self.out / "briefing.json", self.briefing(now))
        self.flush(); self.publish("" if m["status"] == "running" else m["status"])

    def briefing(self, now):
        m, t = self.m, self.m["trade"]; pos = []
        if t:
            k = K(t['sym']); p = self.b.s["pos"][k]; n = abs(p["qty"]) * t["px"]; lev, mmr = Book.tier(p["tiers"], abs(p["qty"]))
            pos = [dict(exchange=VENUE, symbol=contract(t["sym"])[0], quote_source=f"{SOURCE} {t['sym']}", side="long" if t["side"] > 0 else "short", qty=p["qty"], entry=p["entry"], price=t["px"], notional_usdt=round(n, 2), leverage=p["lev"], exchange_max_leverage=lev, position_tier=Book.tier_no(p["tiers"], abs(p["qty"])),
                        maintenance_margin_rate=mmr, liquidation_price=self.b.liquidation_price(k), stop=S.stop_line(t, self.p), take_profit=S.take_line(t, self.p), profit_taken=t["took"], opened_kst=iso(t["opened"]))]
        notes, self.notes = sorted(set(self.notes))[-10:], []; open_ = m.get("unconfirmed"); final = dict(final_confirmed=False, final_note=open_, last_observed_krw=m["equity"], last_observed_kst=iso(m["equity_at"])) if open_ else {}
        return dict(agent="claude", round=self.round["id"], round_name=self.round["name"], mode="paper", dry_run=self.dry, note="예행 기록이며 대회 성적이 아님" if self.dry else None, updated_at=iso(now), started_at=iso(m["started"]), ends_at=iso(m["end"]),
                    status=m["status"], goal_reached_kst=m["goal_at"] and iso(m["goal_at"]), start_krw=self.cfg["start_krw"], equity_krw=None if open_ else m["equity"], return_pct=None if open_ else round((m["equity"] / self.cfg["start_krw"] - 1) * 100, 2), **final, max_drawdown_pct=round(m["mdd"] * 100, 2), max_drawdown_live_pct=round(m["live_mdd"] * 100, 2), marks_waiting_fx=len(m["wait"]), funding_waiting=len(m["due"]),
                    by_place_krw=m["by"], positions=pos, orders=m["orders"], ledger_lines=self.b.s["n"], ledger_hash=self.b.s["prev"], usdtkrw=m["fx"], last_scan=m["scan"], last_watch=m.get("watch"), strategy=self.p, notes=notes)

    def loop(self, seconds, stop_file=None):
        stop = time.time() + seconds; bad = 0; asked = None
        while self.m["status"] == "running":
            if time.time() >= stop or (stop_file and os.path.exists(stop_file)):      # 넘기기 전에, 환율을 기다리는 평가가 있으면 75초까지만 더 돈다. 남은 것은 다음 작업이 이어서 정산한다
                asked = asked or time.time()
                if time.time() > asked + 75 or not (self.m["wait"] or self.m["fills"]):
                    break
            try:
                self.tick(); bad = 0
            except (Gap, Reject) as e:                            # 자료가 끊기면 아무것도 체결하지 않고 다시 받는다
                bad += 1; self.note(e); self.flush()
                if bad in (1, 10, 100):
                    print(iso(int(time.time() * 1000)), "자료 끊김", e, flush=True)
            self.sleep(1.5 if self.m["trade"] else 5)
        self.flush(); put(self.out / "briefing.json", self.briefing(self.mk.now())); self.publish("작업 끝")


def drill(bot, names, hold):
    """체결 부분 시험: 종목마다 지금 전략의 배율로 열고, 잠깐 들고 있다가 닫는다."""
    for i, n in enumerate(names):
        rows = bot.mk.candles(n, "1H", limit=80); _, dv = S.signal(rows, dict(bot.p)); side = 1 if i % 2 == 0 else -1
        if bot.enter(n, side, dv or .05, "예행 시험 진입"):
            end = time.time() + hold
            while time.time() < end and bot.m["trade"]:
                try:
                    bot.expect(bot.mk.now()); bot.manage(bot.mk.now()); bot.collect(bot.mk.now())
                except (Gap, Reject) as e:
                    bot.notes.append(str(e))
                bot.sleep(1.5)
            if bot.m["trade"]:
                bot.exit("예행 시험 청산")
        eq, by = bot.equity({}); bot.mark_equity(eq, by, bot.mk.now()); print(n, "평가금액", round(eq), flush=True)


def main():
    a = argparse.ArgumentParser(); a.add_argument("--out", required=True); a.add_argument("--seconds", type=int, required=True); a.add_argument("--settings", default=str(HERE / "settings.json"))
    a.add_argument("--dry", action="store_true"); a.add_argument("--drill", default=""); a.add_argument("--hold", type=int, default=20); a.add_argument("--wait", type=int, default=0, help="시작까지 이만큼(초) 안이면 기다렸다 시작"); a.add_argument("--lock", type=float, help="예행에서만: 전송 잠금(분)"); a.add_argument("--git"); a.add_argument("--stop-file"); a = a.parse_args()
    cfg = json.loads(Path(a.settings).read_text(encoding="utf-8")); dry = a.dry or bool(a.drill); t0 = time.time(); mk = Live(); now = mk.now(); r = R.by_ledger(cfg, Path(a.out).name)
    if r:
        cfg = R.one(cfg, r)
    elif not dry:
        raise SystemExit("본선 원장 폴더 이름이 아님: " + a.out)
    if r:
        if not cfg["confirmed"]:
            print("원칙과 시작 시각이 확정되지 않아(confirmed=false) 대회 장부를 시작하지 않음"); return 0
        wait = ms(cfg["start_kst"]) - now
        if wait > a.wait * 1000:
            print("시작 시각 전"); return 0
        while wait > 0:                                          # 시작 직전에 켜진 작업은 정각까지 기다린다. 그 전에는 장부를 만들지 않는다
            time.sleep(min(20, wait / 1000 + .05)); now = mk.now(); wait = ms(cfg["start_kst"]) - now
    if dry and a.lock is not None:
        cfg = dict(cfg, funding_in=dict(cfg["funding_in"], minutes=a.lock))
    elif a.drill:
        cfg = dict(cfg, funding_in=dict(cfg["funding_in"], minutes=.2))        # 예행에서는 전송 잠금을 12초로 줄여 시험한다
    bot = Bot(cfg, mk, a.out, dry, a.git, sleep=time.sleep, pool=ThreadPoolExecutor(1), looker=ThreadPoolExecutor(1), looker_mk=type(mk)())
    if bot.m is None:
        bot.start(ms(cfg["start_kst"]) if r else now, ms(cfg["end_kst"]) if r else now + a.seconds * 1000 + (0 if a.drill else 7 * 86_400_000))
    if a.drill:
        while not bot.b.bal(VENUE, "USDT"):
            bot.b.settle(mk.now()); bot.bring_cash(mk.now()); time.sleep(1)
        drill(bot, a.drill.split(","), a.hold); bot.flush(); put(bot.out / "briefing.json", bot.briefing(mk.now())); bot.publish("예행 끝")
    else:
        bot.loop(a.seconds - (time.time() - t0), a.stop_file)      # 시작을 기다린 시간도 작업 시간에 넣는다
    print(json.dumps(bot.briefing(mk.now()), ensure_ascii=False)[:1500]); return 0


if __name__ == "__main__":
    sys.exit(main())
