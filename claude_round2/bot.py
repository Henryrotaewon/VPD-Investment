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
from core import KST, Book, Reject, iso, ms, quote
from fxdesk import Desk
from market import SOURCE, VENUE, Gap, Live, contract

HERE = Path(__file__).parent
MIN = 60_000
HOUR = 60 * MIN
won = lambda x: math.floor(x + .5)                  # 마지막 원화 금액만 1원 단위로 반올림한다
K = lambda sym: f"{VENUE}|{contract(sym)[0]}"      # OKX 종목 이름 -> 장부의 포지션 이름


def put(path, obj):
    tmp = path.with_name(path.name + ".tmp"); tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"); os.replace(tmp, path)


class Bot:
    def __init__(self, cfg, mk, out, dry=False, git=None, sleep=time.sleep, pool=None):
        self.cfg, self.mk, self.out, self.dry, self.git, self.sleep = cfg, mk, Path(out), dry, git, sleep
        self.p = S.params(cfg); self.out.mkdir(parents=True, exist_ok=True); self.round = cfg.get("round") or dict(id=0, name="예행")
        f = self.out / "state.json"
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
        self.desk = Desk(mk, pool, cfg.get("own_limits"), c.get("fx_eval_next_candles", 0)) if self.fixed else None
        self.fx = self.m and self.m["fx"]; self.fx_min = None; self.pub = 0.0; self.notes = []

    # ------------------------------------------------------------ 저장
    def flush(self):
        """새 줄을 장부 끝에 붙이고 상태를 저장한다. 앞줄은 고치지 않는다."""
        if self.b.lines:
            with open(self.out / "ledger.jsonl", "a", encoding="utf-8") as f:
                f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in self.b.lines)
            self.b.lines.clear()
        put(self.out / "state.json", dict(dry_run=self.dry, book=self.b.s, bot=self.m))

    def log(self, file, row):
        with open(self.out / file, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def publish(self, why="", every=600):
        if not self.git or (not why and time.time() - self.pub < every):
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
                return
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
        x = next((k for k in reversed((self.m or {}).get("known") or []) if ms(k["candle_close_kst"]) <= at), self.fx)      # 끊겼다 이어진 뒤에는 지금 환율이 at보다 뒤의 것일 수 있다
        return dict(rate=x["rate"], source=x["source"], used="그 전에 알던 마지막 분봉", candle_close_kst=x["candle_close_kst"], status="잠정", basis_kst=iso(at), fixed_close_kst=iso(at // MIN * MIN))

    def settle_fx(self, now):
        """기다리던 평가에 쓸 분봉이 정해졌으면 정산 줄을, 이어지는 5개까지 받지 못했으면 보류 줄을 marks.jsonl 끝에 더한다. 앞줄은 고치지 않는다."""
        wait = self.m["wait"]; self.desk.poke(now, [now // MIN * MIN] + [p["at"] // MIN * MIN for p in wait])
        for p in list(wait):
            at = p["at"]; f = self.desk.pick(at, now) if p["state"] == "잠정" else None; end = self.desk.limit(at)
            if f:
                wait.remove(p); self.mark_row(p, dict(f, basis_kst=iso(at)), "정산 완료", now); continue
            if p["state"] == "잠정" and now > end and not self.desk.waiting(at, end, now):
                p["state"] = "보류"
                self.mark_row(p, dict(self.fx_of(p["at"]), tried=self.desk.why(p["at"])), "잠정 보류", now)
            if p["state"] == "보류" and self.desk.get(at):                 # 늦게라도 원래 분봉을 받으면 참고 줄을 더한다. 보류는 그대로다
                wait.remove(p); self.mark_row(p, dict(self.desk.get(at), basis_kst=iso(at)), "보류 참고", now)
            elif p["state"] == "보류" and now > max(end, p["since"]) + HOUR:      # 한 시간 더 물어도 없으면 그만 묻는다
                wait.remove(p); next(x for x in self.m["tail"] if x["no"] == p["no"])["dead"] = True

    def equity(self, quotes, fx=None):
        return self.b.value_krw((fx or self.rate())["rate"], quotes)

    def mark_equity(self, eq, by, now):
        """실행 중 약 2초마다 본 값. 성적에 쓰는 최대 낙폭은 point()의 것이고, 이것은 더 촘촘히 본 참고값이다."""
        m = self.m; m["live_peak"] = max(m["live_peak"], eq); m["live_mdd"] = max(m["live_mdd"], 1 - eq / m["live_peak"]); m["equity"], m["by"], m["equity_at"] = won(eq), by, now

    def point(self, basis, eq, now, fx, at=None, how="호가"):
        """공통 기준의 평가 시점: 시작, 매시 정각, 체결 직후, 매일 07:30, 라운드 종료 (6-5, 추가 회람 ②). 장부 줄 번호와 닫는다고 본 가격을 남겨 누구나 다시 계산할 수 있다."""
        m = self.m; at = at or now; krw = sum(b.get("KRW", 0.0) for b in self.b.s["bal"].values())
        p = dict(no=m["marks"] + 1, basis=basis, at=at, ledger_n=self.b.s["n"], closes=self.b.closes, how=how, krw=krw, per=(eq - krw) / fx["rate"], since=now)      # 평가금액 = 원화 + 환율 x per
        m["tail"].append(dict(no=p["no"], eq=None, count=basis != "07:30" or bool(self.with_0730), done=False)); st = fx.get("status", "확정")
        if st == "잠정" and now > self.desk.limit(at):                 # 작업이 끊겼던 동안의 시점: 이어지는 5개를 받을 기한도 지났다
            st = "잠정 보류"; fx = dict(fx, tried=self.desk.why(at))
        if st in ("잠정", "잠정 보류"):
            m["wait"].append(dict(p, state=st[-2:]))
        self.mark_row(p, fx, st, now, eq)

    def mark_row(self, p, fx, status, now, eq=None):
        """평가 줄 하나. 순위에 쓰는 최대 낙폭(m["mdd"])은 보류된 값까지 넣어 시점 순서대로 센다 (주최자 확정, 2026-12-30). `잠정 보류` 줄에 적은 금액을 그대로 쓰고, 뒤에 붙는 `보류 참고` 값으로는 바꾸지 않는다. 확정된 값만 센 것(m["mdd_confirmed"])은 참고로 남긴다. 기다리는 앞 시점이 있으면 그 뒤의 값들을 들고 있다가 정산되는 대로 다시 센다."""
        m = self.m; first = eq is not None; eq = eq if first else p["krw"] + p["per"] * fx["rate"]; peak, mdd = m["base"]; peak_h, mdd_h = m["base_held"]; own = None
        e = next(x for x in m["tail"] if x["no"] == p["no"]); e["eq"] = e["eq"] if status == "보류 참고" else eq; e["done"] = status in ("확정", "정산 완료"); e["dead"] = status == "보류 참고"; e["held"] = e["dead"] or status == "잠정 보류"
        for x in m["tail"]:
            if x["no"] == p["no"]:
                own = max(peak_h, eq) if x["count"] else peak_h
            if x["done"] and x["count"]:
                peak = max(peak, x["eq"]); mdd = max(mdd, 1 - x["eq"] / peak)
            if (x["done"] or x.get("held")) and x["count"]:
                peak_h = max(peak_h, x["eq"]); mdd_h = max(mdd_h, 1 - x["eq"] / peak_h)
        m["peak"], m["mdd"], m["mdd_confirmed"] = peak_h, mdd_h, mdd; m["held"] = m.get("held", 0) + (status == "잠정 보류")
        while m["tail"] and (m["tail"][0]["done"] or m["tail"][0].get("dead")):
            x = m["tail"].pop(0)
            for b in ("base", "base_held") if x["done"] else ("base_held",):
                if x["count"]:
                    k = max(m[b][0], x["eq"]); m[b] = [k, max(m[b][1], 1 - x["eq"] / k)]
        m["marks"] += 1; more = {} if not self.fixed else dict(no=m["marks"], status=status, **({} if first else dict(settles=p["no"])))
        if self.fixed and not first and p["basis"] == "체결 직후" and status != "보류 참고":      # 체결의 환산은 60초 안에 받은 원래 분봉으로만 확정한다. 5분 예외는 평가에만 쓴다
            more["fill_fx_status"] = "확정" if status == "정산 완료" and not fx.get("later") and fx["received_ms"] <= p["at"] + 60_000 else "잠정 보류"
        self.log("marks.jsonl", dict(basis=p["basis"], at_kst=iso(p["at"]), time_kst=iso(now), ledger_n=p["ledger_n"], equity_krw=won(eq), usdtkrw=fx, close_prices=p["closes"], how=p["how"],
                                     peak_krw=won(own), drawdown_pct=round(max(0.0, 1 - eq / own) * 100, 4), max_drawdown_pct=round(mdd_h * 100, 4), max_drawdown_excluding_held_pct=round(mdd * 100, 4), **more, dry_run=self.dry))
        if p["basis"] in ("07:30", "라운드 종료"):                       # 6-1
            self.log("daily.jsonl", dict(date=iso(p["at"])[:10], at_kst=iso(p["at"]), time_kst=iso(now), equity_krw=won(eq), usdtkrw=fx, return_pct=round((eq / self.cfg["start_krw"] - 1) * 100, 2),
                                         max_drawdown_pct=round(mdd_h * 100, 2), max_drawdown_excluding_held_pct=round(mdd * 100, 2), held_marks=m["held"], orders=m["orders"], **more, dry_run=self.dry))
        if p["basis"] == "라운드 종료":
            m["end_fx"] = fx; m["equity"] = won(eq)
        self.flush()                                                  # 평가 줄과 상태가 어긋나지 않게 바로 저장

    def after_fill(self, quotes, at=None):
        """at: 체결 시각. 고정 분봉 기준에서는 체결 줄과 그 직후 평가가 같은 기준시각, 같은 환율을 쓴다."""
        now = self.mk.now(); fx = self.fx_of(at) if self.fixed else self.rate(); eq, by = self.equity(quotes, fx); self.mark_equity(eq, by, now); self.point("체결 직후", eq, now, fx, at if self.fixed else None)

    def due_points(self, now):
        """지난 점검 뒤에 온 정각과 07:30의 평가금액을 남긴다. 2분 넘게 늦었으면(작업이 끊겼던 동안) 그 시각에 끝난 1분봉 종가에 지금 호가의 벌어짐을 더한 값으로 닫는다고 보고, 그렇게 했다고 적는다."""
        m = self.m; half = 30 * MIN
        for x in sorted({*range((m["marked"] // half + 1) * half, m["end"], half), m["end"]}):
            if x > now - 3000 or m["closed"]:
                break
            day0730 = x % (24 * HOUR) == 22 * HOUR + half            # 07:30 KST
            if x % HOUR and not day0730 and x != m["end"]:
                m["marked"] = x; continue
            quotes, how, keep = {}, "호가", copy.deepcopy(self.b.s["used"]); fx = self.fx_of(x) if self.fixed else self.mk.fx(x)
            if m["trade"]:
                sym = m["trade"]["sym"]; k = K(sym)
                if now - x < 2 * MIN:
                    quotes[k] = self.mk.book(sym)
                else:
                    c = next((r[4] for r in self.mk.candles(sym, "1m", since=x - 3 * MIN) if r[0] == x - MIN), None)
                    if c is None:
                        raise Gap(f"{sym} {iso(x)} 1분봉 없음")
                    q = self.mk.book(sym); r = c / ((q["bids"][0][0] + q["asks"][0][0]) / 2)      # 종가만 쓰면 닫을 때의 벌어짐과 밀림이 빠져 좋게 나온다. 지금 호가의 모양을 그 종가에 맞춰 옮겨 닫는다고 본다
                    quotes[k] = quote(VENUE, k.split("|")[1], [(p * r, z) for p, z in q["bids"]], [(p * r, z) for p, z in q["asks"]], x, x); how = "1분봉 종가에 지금 호가의 벌어짐을 더함 (작업이 끊겨 호가가 없음)"
            eq, by = self.equity(quotes, fx)
            if how != "호가":
                self.b.s["used"] = keep                              # 봉으로 만든 호가가 이미 쓴 물량 기록을 지우지 않게 한다
            m["marked"] = x; self.point("07:30" if day0730 else "라운드 종료" if x >= m["end"] else "매시 정각", eq, now, fx, x, how)
            if x >= m["end"]:
                self.mark_equity(eq, by, now); m["closed"] = True

    # ------------------------------------------------------------ 주문 실행: 호가가 갱신될 때마다 보이는 잔량의 10% 안에서 나눠 체결
    def work(self, sym, side, qty, reason, reduce, band, seconds, lev=None, tiers=None, note=None):
        signal = self.mk.now(); end = signal + seconds * 1000; i = self.mk.instruments()[sym]; step = i["lot"] * i["ct"]; done = cash = 0.0; key = K(sym)
        first = None; wide = band; f = self.cfg["fees"][VENUE]["swap"] + self.cfg["extra_cost"]; tier_rows, tier_ms = tiers or (None, None)
        while qty - done >= max(step, i["min"] * i["ct"] if not done else step) * (1 - 1e-6):
            now = self.mk.now()
            if now > end and not reduce:
                break
            if reduce and (key not in self.b.s["pos"] or now - signal > 600_000):      # 10분 넘게 못 닫으면 다음 바퀴에서 다시
                break
            try:
                fx = self.rate(); q = self.mk.book(sym); now = self.mk.now(); fx = self.fx_of(now) if self.fixed else fx; top = q["asks" if side == "buy" else "bids"][0][0]; first = first or top
                want = qty - done
                if not reduce:                                   # 개시증거금과 비용이 평가금액 안에 들어가는 만큼만
                    out = q["bids" if side == "buy" else "asks"][0][0]; mk = {key: out}; eq = self.b.bal(VENUE, "USDT") + self.b.upnl(VENUE, mk)
                    have = abs(self.b.s["pos"].get(key, {}).get("qty", 0.0)) * out
                    want = min(want, .998 * (eq - have / lev) / (top * (1 / lev + f + abs(top / out - 1) + wide)))
                if want < step * (1 - 1e-6):
                    break
                row = self.b.swap(now, q, side, want, signal, reason, tiers=tier_rows, tiers_ms=tier_ms, lev=lev, reduce_only=reduce,
                                  limit=top * (1 + wide if side == "buy" else 1 - wide), step=step, note=dict(note or {}, usdtkrw=fx, contract=dict(quote_contract_coins=i["ct"], lot_contracts=i["lot"], contracts_rounded="내림"), **(dict(dry_run=True) if self.dry else {})))
                done += row["qty"]; cash += row["qty"] * row["price"]; self.flush(); self.after_fill({key: q}, now)
            except Reject as e:
                self.notes.append(f"{sym} {e}")
            except Gap as e:
                self.notes.append(str(e))
            if reduce and self.mk.now() - signal > 20_000:
                wide = min(.02, wide * 1.2)                      # 닫는 일이 늦어지면 더 불리한 단계까지 쓴다
            if qty - done >= step * (1 - 1e-6):
                self.sleep(.6)
                if reduce and key in self.b.s["pos"]:
                    self.check_liquidation(sym)
        if done:
            self.log("orders.jsonl", dict(time_kst=iso(signal), symbol=sym, side=side, reduce_only=reduce, asked=qty, filled=done, average=cash / done, first_best=first,
                                          impact_bp=round((cash / done / first - 1) * (1e4 if side == "buy" else -1e4), 2), seconds=round((self.mk.now() - signal) / 1000, 1),
                                          notional_usdt=round(cash), reason=reason, dry_run=self.dry))
        return done

    # ------------------------------------------------------------ 시작: 원화 500만원 -> USDT -> 바이낸스
    def start(self, now, end):
        self.m = dict(round=self.round["id"], started=now, end=end, status="running", goal_at=None, trade=None, hour=None, due=[], fx=None, marked=now, closed=False, peak=float(self.cfg["start_krw"]), mdd=0.0, live_peak=float(self.cfg["start_krw"]), live_mdd=0.0, equity=self.cfg["start_krw"],
                      base=[float(self.cfg["start_krw"]), 0.0], base_held=[float(self.cfg["start_krw"]), 0.0], mdd_confirmed=0.0, held=0, tail=[], wait=[], marks=0, end_fx=None, over=None,
                      by={}, equity_at=now, csv=0, scan=None, orders=0, strategy=self.p["name"])
        while self.fixed and not self.desk.get(now) and self.mk.now() <= now + MIN:      # 시작 시각의 고정 분봉을 기다린다. 아직 포지션이 없다
            self.desk.poke(self.mk.now(), [now // MIN * MIN]); self.sleep(.5)
        if self.fixed and (not self.desk.get(now) or self.desk.late(now)):
            self.fx = self.mk.fx(now)
        self.fx = self.m["fx"] = self.fx_of(now) if self.fixed else self.rate(); self.b.deposit(now, "upbit", "KRW", float(self.cfg["start_krw"]), f"{self.round['name']} 시작, 전액 현금 (1-1, 1-3)" + (", 예행이며 대회 아님" if self.dry else "")); self.flush(); self.point("시작", float(self.cfg["start_krw"]), self.mk.now() if self.fixed else now, self.fx, now)

    def bring_cash(self, now):
        """업비트 실제 매도호가로 USDT를 사고, 시간과 수수료를 들여 바이낸스로 옮긴다. 도착 전에는 쓰지 못한다."""
        krw = self.b.bal("upbit", "KRW"); c = self.cfg["funding_in"]
        if not c.get("allowed", True):                              # 전송 근거가 인정되지 않으면 보내지 않는다. 선물 증거금이 없으므로 현금으로 라운드를 마친다
            self.notes.append("전송이 제외되어 현금으로 있음"); return True
        if krw > 10_000:
            q = self.mk.usdt_book(); f = 1 + self.cfg["fees"]["upbit"]["spot"] + self.cfg["extra_cost"]; px = q["asks"][0][0]
            t = self.mk.now(); self.b.spot(t, q, "buy", krw / f / px * (1 - 1e-9), "KRW", now, "증거금용 USDT 매수", limit=px, step=1e-4, note=dict(usdtkrw=self.fx_of(t) if self.fixed else self.rate())); self.flush(); self.after_fill({}, t); return True
        usdt = self.b.bal("upbit", "USDT")
        if usdt > 10:
            self.b.transfer(now, "upbit", VENUE, "USDT", usdt - c["fee_usdt"], c["fee_usdt"], c["minutes"], network=c["network"]); self.flush(); return True
        return False

    # ------------------------------------------------------------ 보유 중 점검
    def check_liquidation(self, sym):
        k = K(sym); mark, ts = self.mark = self.mk.mark(sym)
        row = self.b.liquidate_if_needed(self.mk.now(), VENUE, {k: mark}, f"OKX 표시가격 {mark} ({iso(ts)})")
        if row:
            self.m["trade"] = None; self.flush(); self.after_fill({}, row["ms"]); self.publish("강제청산")
        return bool(row)

    def minute_check(self, now):
        """지난 점검 뒤에 닫힌 1분봉으로, 그 사이 표시가격이 청산가를 넘었는지와 가격이 손절선을 넘었는지 다시 본다. 실행이 끊겼던 동안도 여기서 잡힌다."""
        t = self.m["trade"]; sym = t["sym"]; k = K(sym); upto = now // MIN * MIN
        if upto <= t["checked"]:
            return False
        since = t["checked"]; s = t["side"]; liq = self.b.liquidation_price(k)
        rows = [r for r in self.mk.candles(sym, "1m", since=since, mark=True) if r[0] < upto]; last = [r for r in self.mk.candles(sym, "1m", since=since) if r[0] < upto]
        if not rows or rows[-1][0] < upto - MIN or not last or last[-1][0] < upto - MIN:
            if now - since > 5 * MIN:
                self.notes.append(f"{sym} 1분봉이 늦음")
            return False
        for r in rows:
            w = r[3] if s > 0 else r[2]
            if r[0] >= t["opened"] and s * (w - liq) <= 0:
                row = self.b.liquidate_if_needed(self.mk.now(), VENUE, {k: w}, f"{iso(r[0])} OKX 1분봉 표시가격 {w}")
                if row:
                    self.m["trade"] = None; self.flush(); self.after_fill({}, row["ms"]); self.publish("강제청산"); return True
        hit = any(r[0] >= t["opened"] and s * ((r[3] if s > 0 else r[2]) - t["line0"]) <= 0 for r in last)
        t["checked"], t["line0"] = upto, S.stop_line(t, self.p)
        if hit:
            t["hit"] = "추적 손절 (1분봉이 손절선을 넘음)"
        return False

    def funding(self, now):
        """펀딩 시각을 지나면 그때의 수량을 적어 두고, 거래소가 확정한 요율이 나오면 뺀다. 그 사이 닫았어도 낸다."""
        t = self.m["trade"]
        if t and now >= t["funding"]:
            p = self.b.s["pos"][K(t['sym'])]; self.m["due"].append(dict(sym=t["sym"], qty=p["qty"], since=t["funding"], until=now)); t["funding"] = self.mk.next_funding(t["sym"])[0]
            if t["funding"] <= now:
                t["funding"] = now + 5 * MIN
        for d in list(self.m["due"]):
            if now - d.get("tried", 0) < 20_000:
                continue
            d["tried"] = now; h = {x: r for x, r in self.mk.funding_history(d["sym"], d["since"]).items() if x <= d["until"]}
            if not h and now - d["since"] < 60 * MIN:
                continue
            for x, r in sorted(h.items()):
                c = self.mk.candles(d["sym"], "1m", since=x - 2 * MIN, mark=True); mark = next((y[1] for y in c if y[0] == x), c[0][4])
                self.b.funding(now, K(d['sym']), d["qty"], mark, r, x, SOURCE)
            self.m["due"].remove(d); self.flush()

    def exit(self, reason, frac=1.0):
        t = self.m["trade"]; sym = t["sym"]; p = self.b.s["pos"][K(sym)]; i = self.mk.instruments()[sym]; step = i["lot"] * i["ct"]
        if frac == 1.0:
            t["hit"] = t.get("hit") or reason                    # 닫다가 끊겨도 이어서 끝까지 닫는다
        qty = abs(p["qty"]) if frac == 1.0 else max(step, int(abs(p["qty"]) * frac / step) * step)
        self.work(sym, "sell" if t["side"] > 0 else "buy", qty, reason, True, self.p["exit_band"], 60)
        if K(sym) not in self.b.s["pos"]:
            self.m["trade"] = None
        self.flush(); self.publish(reason)

    def manage(self, now):
        t = self.m["trade"]; sym = t["sym"]; k = K(sym)
        if self.check_liquidation(sym) or self.minute_check(now):
            return
        q = self.mk.book(sym); now = self.mk.now(); s = t["side"]; px = q["bids" if s > 0 else "asks"][0][0]
        self.b.usable(q, now, 0, True)
        eq, by = self.equity({k: q}); self.mark_equity(eq, by, now); t["entry"] = self.b.s["pos"][k]["entry"]; t["px"] = px
        if eq >= self.cfg["goal_krw"] * 1.002:
            return self.exit(f"목표 {self.cfg['goal_krw'] // 10_000:,}만원")
        line = S.stop_line(t, self.p)
        if t.get("hit") or s * (px - line) <= 0:
            return self.exit(t.get("hit") or ("본전 손절" if t["took"] else "추적 손절"))
        if s * (px - t["best"]) > 0:
            t["best"] = px
        tl = S.take_line(t, self.p)
        if tl and s * (px - tl) >= 0:
            t["took"] = True; self.exit("이익 일부 확정", self.p["take_frac"])
            if self.m["trade"]:
                t["line0"] = S.stop_line(t, self.p)
            return
        hour = now // 3_600_000
        if hour != self.m["hour"] and self.p["reinvest_below"] and not t["took"]:
            self.m["hour"] = hour; tiers = self.mk.tiers(sym, px); eq = self.b.bal(VENUE, "USDT") + self.b.upnl(VENUE, {k: px}); have = abs(self.b.s["pos"][k]["qty"]) * px
            lev = min(t["lev"], self.cap(tiers[0], eq * t["lev"] / px))
            if have < self.p["reinvest_below"] * eq * lev:
                self.work(sym, "buy" if s > 0 else "sell", (eq * lev - have) / px, "이익 재투자", False, self.p["entry_band"], 45, lev, tiers); self.publish("이익 재투자")

    # ------------------------------------------------------------ 진입
    def cap(self, tiers, qty):
        lev = Book.tier(tiers, qty)[0]; c = self.cfg.get("common_leverage_cap")
        return min(lev, c) if c else lev

    def enter(self, sym, side, dv, reason, seconds=None):
        q = self.mk.book(sym); px = q["asks" if side > 0 else "bids"][0][0]; tiers = self.mk.tiers(sym, px); eq = self.b.bal(VENUE, "USDT"); stop = S.stop_width(dv, self.p)
        lev = S.leverage(stop, self.cap(tiers[0], 0), self.p)
        for _ in range(4):                                       # 크기가 커지면 한도가 내려가는 구간표를 맞춘다
            lev = S.leverage(stop, self.cap(tiers[0], eq * lev / px), self.p)
        if lev < 1:
            self.notes.append(f"{sym} 배율 {lev}, 열지 않음"); return False
        nf = self.mk.next_funding(sym)[0]; now = self.mk.now()
        self.m["pending"] = dict(sym=sym, side=side, stop=stop, lev=lev, funding=nf); self.flush()
        self.work(sym, "buy" if side > 0 else "sell", eq * lev / px, reason, False, self.p["entry_band"], seconds or self.p["entry_seconds"], lev, tiers, dict(strategy=self.p["name"], stop_frac=stop))
        return self.adopt()

    def adopt(self):
        """체결된 포지션에 손절선을 붙인다. 진입하는 도중에 작업이 끊겼어도 다음 작업이 여기서 이어받는다."""
        d = self.m.pop("pending", None)
        if not d or K(d['sym']) not in self.b.s["pos"]:
            self.flush(); return False
        e = self.b.s["pos"][K(d['sym'])]["entry"]; now = self.mk.now(); self.m["orders"] += 1
        t = self.m["trade"] = dict(sym=d["sym"], side=d["side"], stop=d["stop"], best=e, took=False, entry=e, lev=d["lev"], opened=now, checked=now // MIN * MIN + MIN, funding=d["funding"], px=e)
        t["line0"] = S.stop_line(t, self.p); self.flush(); self.publish(f"{d['sym']} 진입"); return True

    def deep(self, c):
        """지금 보이는 잔량의 10%만으로 포지션 전체를 한 번에 닫아도 평균 밀림이 max_impact 안인지. 양쪽 호가를 모두 본다."""
        q = self.mk.book(c[0]); eq = self.b.bal(VENUE, "USDT"); top = q["asks"][0][0]; rows = self.mk.tiers(c[0], top)[0]; lev = self.cap(rows, 0); bad = []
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
                self.m["hour"] = hour; self.notes.append("1시간봉이 5분 넘게 비어 이번 시간은 건너뜀")
            return
        cands, btc = S.rank(hours, self.p); self.m["hour"] = hour; best, thin = None, []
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
        self.m["scan"] = dict(time_kst=iso(self.mk.now()), coins=len(hours), btc_24h_pct=round((2.718281828459045 ** btc - 1) * 100, 2), pick=best and best[0], score=best and round(best[1], 2), too_thin=thin)
        self.log("scans.jsonl", dict(self.m["scan"], dry_run=self.dry))
        if best:
            try:
                self.enter(best[0], 1 if best[1] > 0 else -1, best[2], f"추세 점수 {best[1]:.2f}")
            except Gap:
                if not self.m.get("pending"):
                    self.m["hour"] = None                        # 열기 전에 끊겼으면 이번 시간에 다시 본다
                raise

    # ------------------------------------------------------------ 한 바퀴
    def tick(self):
        if self.fixed:
            self.rate()                                              # 새 분봉 요청과 정산을 먼저 돌린다. 기다리지 않는다
        now = self.mk.now(); m = self.m; last = m["end"] - self.cfg["close_before_end_s"] * 1000; self.b.settle(now); self.funding(now); self.due_points(now)
        if m.get("pending") and not m["trade"]:
            self.adopt()
        if m["trade"]:
            if now >= last:                                          # 종료 시각 뒤에 체결하지 않도록 조금 먼저 닫는다
                self.exit("라운드 종료")
            else:
                self.manage(now)
        elif now < last and not m["goal_at"] and not m["over"] and not (m["orders"] and m["equity"] >= self.cfg["goal_krw"]) and not self.b.s["transit"] and not self.bring_cash(now) and self.b.bal(VENUE, "USDT") > 0:
            self.look(now)
        if not m["trade"]:
            live = self.rate(); fx = (m["end_fx"] or live) if self.fixed else live; eq, by = self.equity({}, fx); self.mark_equity(eq, by, self.mk.now())      # 끝난 뒤에는 종료 시각의 환율로 본다
            if m["orders"] and eq >= self.cfg["goal_krw"] and not m["goal_at"] and fx.get("status") != "잠정":
                m["goal_at"] = self.mk.now()                      # 6-4. 순위는 종료 시점에 정하므로 새 거래 없이 끝까지 평가만 적는다
            if self.b.s["wiped"] or eq < 15_000:
                m["over"] = "eliminated"
            elif m["closed"] and not m["due"]:                       # 종료 시각의 평가를 남기고, 밀린 펀딩비까지 뺀 뒤 끝낸다
                m["over"] = "round_finished"
            if m["over"] and not any(self.mk.now() < p["since"] + HOUR for p in m["wait"]):      # 환율을 기다리는 평가가 남았으면 정산이나 보류를 적고 끝낸다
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
            pos = [dict(exchange=VENUE, symbol=contract(t["sym"])[0], quote_source=f"{SOURCE} {t['sym']}", side="long" if t["side"] > 0 else "short", qty=p["qty"], entry=p["entry"], price=t["px"], notional_usdt=round(n, 2), leverage=p["lev"], exchange_max_leverage=lev,
                        maintenance_margin_rate=mmr, liquidation_price=self.b.liquidation_price(k), stop=S.stop_line(t, self.p), take_profit=S.take_line(t, self.p), profit_taken=t["took"], opened_kst=iso(t["opened"]))]
        notes, self.notes = sorted(set(self.notes))[-10:], []
        return dict(agent="claude", round=self.round["id"], round_name=self.round["name"], mode="paper", dry_run=self.dry, note="예행 기록이며 대회 성적이 아님" if self.dry else None, updated_at=iso(now), started_at=iso(m["started"]), ends_at=iso(m["end"]),
                    status=m["status"], goal_reached_kst=m["goal_at"] and iso(m["goal_at"]), start_krw=self.cfg["start_krw"], equity_krw=m["equity"], return_pct=round((m["equity"] / self.cfg["start_krw"] - 1) * 100, 2), max_drawdown_pct=round(m["mdd"] * 100, 2), max_drawdown_excluding_held_pct=round(m["mdd_confirmed"] * 100, 2), held_marks=m["held"], max_drawdown_live_pct=round(m["live_mdd"] * 100, 2), marks_waiting_fx=len(m["wait"]),
                    by_place_krw=m["by"], positions=pos, orders=m["orders"], ledger_lines=self.b.s["n"], ledger_hash=self.b.s["prev"], usdtkrw=m["fx"], last_scan=m["scan"], strategy=self.p, notes=notes)

    def loop(self, seconds, stop_file=None):
        stop = time.time() + seconds; bad = 0; asked = None
        while self.m["status"] == "running":
            if time.time() >= stop or (stop_file and os.path.exists(stop_file)):      # 넘기기 전에, 환율을 기다리는 평가가 있으면 75초까지만 더 돈다. 남은 것은 다음 작업이 이어서 정산한다
                asked = asked or time.time()
                if time.time() > asked + 75 or not any(p["state"] == "잠정" for p in self.m["wait"]):
                    break
            try:
                self.tick(); bad = 0
            except (Gap, Reject) as e:                            # 자료가 끊기면 아무것도 체결하지 않고 다시 받는다
                bad += 1; self.notes.append(str(e)); self.flush()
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
                    bot.manage(bot.mk.now()); bot.funding(bot.mk.now())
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
    bot = Bot(cfg, mk, a.out, dry, a.git, pool=ThreadPoolExecutor(1))
    if bot.m is None:
        bot.start(now, ms(cfg["end_kst"]) if r else now + a.seconds * 1000 + (0 if a.drill else 7 * 86_400_000))
    if a.drill:
        while not bot.b.bal(VENUE, "USDT"):
            bot.b.settle(mk.now()); bot.bring_cash(mk.now()); time.sleep(1)
        drill(bot, a.drill.split(","), a.hold); bot.flush(); put(bot.out / "briefing.json", bot.briefing(mk.now())); bot.publish("예행 끝")
    else:
        bot.loop(a.seconds - (time.time() - t0), a.stop_file)      # 시작을 기다린 시간도 작업 시간에 넣는다
    print(json.dumps(bot.briefing(mk.now()), ensure_ascii=False)[:1500]); return 0


if __name__ == "__main__":
    sys.exit(main())
