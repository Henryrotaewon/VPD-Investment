"""검산. engine.py를 불러 쓰지 않고, 거래 장부와 거래소 1분봉만으로 평가금액을 다시 계산해 briefing.json과 맞춰 본다.

어긋나면 고치지 않고 briefing.json의 audit과 data_gap에 그대로 적고 종료 코드 2를 돌려준다.
"""
import argparse, json, os, subprocess, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

START, FEE, SLIP, RATE_MIN = 5_000_000, 0.001, 0.0005, 0.0003 / 480
KST = timezone(timedelta(hours=9)); M = 60_000
TIERS = json.loads(Path(__file__).with_name("futures_rules.json").read_text(encoding="utf-8"))["symbols"]


def bracket(sym, usdt):
    return next((t for t in TIERS.get(sym, []) if usdt <= t[1]), [0, 0, 0.0, 1.0, 0.0])


def margin_issues(trades):
    """열거나 늘릴 때마다 배율이 구간표 한도 안인지, 개시증거금과 수수료가 그때 가진 돈 안인지 다시 계산."""
    w, q, e, bad = float(START), 0.0, 0.0, []
    for t in trades:
        s, x, p, fx = (1 if t["side"] == "long" else -1), t["qty"], t["price_usdt"], t["usdtkrw"]
        fee = x * p * fx * FEE
        if t["action"] == "close":
            w = 0.0 if t.get("liquidated") else max(0.0, w - fee + q * (p - e) * fx); q = e = 0.0; continue
        if t["action"] == "reduce":                 # 이익 일부 확정: 증거금이 줄어드는 쪽이라 한도 점검은 없다
            w += s * x * (p - e) * fx - fee; q -= s * x; continue
        total, lev = (abs(q) + x) * p, t.get("leverage_limit", 5.0)
        have = w + q * (p - e) * fx
        if lev > bracket(t["symbol"], total)[2]:
            bad.append(f"{t['n']}번 거래의 {lev:g}배가 선물 구간표 한도를 넘음")
        if total * fx / lev + fee > have * 1.001 + 5:       # 이자를 빼지 않은 값이라 0.1% 여유
            bad.append(f"{t['n']}번 거래의 개시증거금과 수수료가 가진 돈보다 {total * fx / lev + fee - have:,.0f}원 많음")
        e = (e * abs(q) + p * x) / (abs(q) + x); q += s * x; w -= fee
    return bad


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "paper-arena-audit/1.0"}), timeout=15) as r:
        return json.load(r)


def candles(sym, start, end):
    """[start, end) 1분봉: {시작시각: (시가, 고가, 저가, 종가)}"""
    out, t = {}, start // M * M
    while t < end:
        k = get(f"https://data-api.binance.vision/api/v3/klines?symbol={sym}&interval=1m&startTime={t}&endTime={end - 1}&limit=1000")
        if not k:
            break
        out.update({x[0]: tuple(map(float, x[1:5])) for x in k}); t = k[-1][0] + M
    return out


def ms(text):
    return int(datetime.fromisoformat(text).timestamp() * 1000)


def rows(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def restate(raw):
    """정정 줄이 가리키는 원래 거래의 수량을 고쳐, 처음부터 그 수량이었던 것처럼 만든 거래 목록."""
    out, bad = [], []
    for i, t in enumerate(raw, 1):
        if t["n"] != i:
            bad.append(f"거래 번호가 이어지지 않음 {i}")
        if t["action"] != "correction":
            out.append(dict(t)); continue
        o = next((x for x in out if x["n"] == t["corrects_n"]), None)
        if not o or o is not out[-1] or o["action"] != "open" or abs(o["qty"] * t["factor"] / t["qty"] - 1) > 1e-9:
            bad.append(f"{i}번 정정이 원래 거래와 맞지 않음"); continue
        o["qty"] *= t["factor"]; o["leverage_limit"] = t["leverage_limit"]
    return out, bad


def rebuild(trades):
    """거래 줄의 수량, 가격, 환율만으로 이자를 뺀 지갑과 남은 포지션을 다시 계산."""
    w, q, e, opened, stop, bad = float(START), 0.0, 0.0, None, None, []
    for t in trades:
        i = t["n"]
        s, x, p, fx = (1 if t["side"] == "long" else -1), t["qty"], t["price_usdt"], t["usdtkrw"]
        w -= x * p * fx * FEE
        if t["action"] == "close":
            if abs(x - abs(q)) > 1e-9 * x:
                bad.append(f"{i}번 청산 수량이 보유 수량과 다름")
            w = 0.0 if t.get("liquidated") else max(0.0, w + q * (p - e) * fx); q = e = 0.0; opened = None
        elif t["action"] == "reduce":
            if not q or s * q <= 0 or x > abs(q) * (1 + 1e-9):
                bad.append(f"{i}번 일부 확정 수량이 보유 수량과 맞지 않음")
            w += s * x * (p - e) * fx; q -= s * x
        else:
            e = (e * abs(q) + p * x) / (abs(q) + x); q += s * x
            if t["action"] == "open":
                opened, stop = t, t.get("stop_frac")
    return w, q, e, opened, stop, bad


def check_fill(t, bar):
    """체결가가 그 분에 실제로 있던 범위보다 유리하면 오류."""
    o, h, l, c = bar
    buying = (t["side"] == "long") == (t["action"] not in ("close", "reduce"))
    p = t["price_usdt"]
    better = p < l if buying else p > h
    far = p > h * 1.01 if buying else p < l * 0.99
    return dict(n=t["n"], time_kst=t["time_kst"], symbol=t["symbol"], action=t["action"], fill_usdt=p,
                candle=dict(open=o, high=h, low=l, close=c), ok=not (better or far))


def missed_exit(bars, q, entry, best, stop, opened, wallet, fx, liq_from, sym, after=None):
    """보유 중이라고 적힌 동안 손절선이나 청산선을 넘은 분이 있으면 그 시각을 돌려준다.

    after = (시각, 본전선, 확정 뒤 손절 폭): 이익을 일부 확정한 다음 분부터는 올라간 손절선으로 점검한다.
    """
    s = 1 if q > 0 else -1
    for t in sorted(bars):
        if t < opened:
            continue
        o, h, l, c = bars[t]; worst, top = (l, h) if s > 0 else (h, l)
        line = best * (1 - s * stop)
        if after and t >= after[0]:
            line = best * (1 - s * after[2]); line = max(line, after[1]) if s > 0 else min(line, after[1])
        eq = wallet + q * (worst - entry) * fx
        n = abs(q) * worst; b = bracket(sym, n)
        if s * (worst - line) <= 0 or t >= liq_from and eq <= max(0.0, n * b[3] - b[4]) * fx * 0.999:
            return t
        best = max(best, top) if s > 0 else min(best, top)
    return None


def audit(d, now, fetch=candles, ticker=get, previous=lambda name: None):
    b = json.loads((d / "briefing.json").read_text(encoding="utf-8"))
    runs = rows(d / "runs.jsonl")
    trades, issues = restate(rows(d / "trades.jsonl")); info = {}
    # 1) 지난 줄이 바뀌지 않았는지
    for name in ("trades.jsonl", "equity.csv", "runs.jsonl", "corrections.jsonl", "snapshot_20261228_0900.json"):
        old = previous(name)
        if old and not (d / name).read_bytes().startswith(old):
            issues.append(f"{name}의 지난 기록이 바뀜")
    # 2) 지갑과 평가금액
    w, q, e, opened, stop, bad = rebuild(trades); issues += bad
    last = runs[-1] if runs else None
    interest = last["interest_total_krw"] if last else 0.0
    w -= interest
    eq = w
    fx = b["usdtkrw"] if not last else last["usdtkrw"]
    src = [v for v in (b.get("fx_sources") or {}).values()]
    if src and abs(sum(src) / len(src) - fx) > 0.01:
        issues.append("환율이 두 거래소 평균과 다름")
    if q:
        sym = opened["symbol"]; t0 = ms(opened["time_kst"]); end = last["mark_ms"] if last else ms(b["prices_as_of"])
        bars = fetch(sym, t0, max(end, t0 + M))
        mark = last["mark_usdt"] if last else b["positions"][0]["mark_usdt"]
        if end % M == 0 and end - M in bars:          # 1분봉 종가로 평가한 경우 거래소 값과 직접 비교
            c = bars[end - M][3]
            if abs(c / mark - 1) > 1e-9:
                issues.append(f"평가 가격 {mark}이 거래소 종가 {c}와 다름")
            mark = c
        elif (end // M * M) in bars:
            o, h, l, c = bars[end // M * M]
            if not l * .995 <= mark <= h * 1.005:
                issues.append(f"평가 가격 {mark}이 그 분의 범위 {l}~{h}를 벗어남")
        else:
            issues.append("평가 시각의 1분봉이 없어 가격을 확인하지 못함")
        eq = w + q * (mark - e) * fx
        info["price_now_usdt"] = mark
        stop = stop or (last and last["stop_frac"])
        first = t0 // M * M + M
        live = {t: v for t, v in bars.items() if first <= t < end // M * M}
        cut = next((t for t in trades if t["action"] == "reduce" and t["n"] > opened["n"]), None)
        after = cut and (ms(cut["time_kst"]) // M * M + M, cut["stop_floor_usdt"], cut["stop_frac_after"])
        if stop:                                      # 청산선은 지금 수량이 된 뒤(마지막 거래 뒤)부터 점검
            hit = missed_exit(live, q, e, opened["price_usdt"], stop, first, w, fx, ms(trades[-1]["time_kst"]) // M * M + M,
                              sym, after)
            if hit:
                issues.append(f"{datetime.fromtimestamp(hit / 1000, KST):%m-%d %H:%M}에 손절선이나 청산선을 넘었는데 보유 중")
        # 이자: 보유한 분 수 x 포지션 금액으로 따로 계산
        if len(trades) == 1:
            mine = sum(abs(q) * v[0] * fx * RATE_MIN for v in live.values())
            if abs(mine - interest) > max(50, mine * .03):
                issues.append(f"이자 {interest:.0f}원이 다시 계산한 {mine:.0f}원과 다름")
        # 다른 거래소 가격과 비교 (참고)
        for name, host in (("upbit", "api.upbit.com"), ("bithumb", "api.bithumb.com")):
            try:
                k = float(ticker(f"https://{host}/v1/ticker?markets=KRW-{sym.removesuffix('USDT')}")[0]["trade_price"])
                info[f"{name}_diff_pct"] = round((k / fx / mark - 1) * 100, 2)
                if abs(k / fx / mark - 1) > .05:
                    issues.append(f"{name} 가격과 5% 넘게 차이")
            except Exception:
                info[f"{name}_diff_pct"] = None       # 상장되지 않았거나 조회 실패
    if len(trades) > 1:                               # 거래가 여럿이면 구간별 어림값으로 이자를 점검
        end, held, est = last["mark_ms"] or now if last else now, 0.0, 0.0
        for t, nxt in zip(trades, trades[1:] + [None]):
            held = 0.0 if t["action"] == "close" else held - t["qty"] if t["action"] == "reduce" else held + t["qty"]
            est += held * t["price_usdt"] * t["usdtkrw"] * RATE_MIN * ((ms(nxt["time_kst"]) if nxt else end) - ms(t["time_kst"])) / M
        if abs(est - interest) > max(100 * len(trades), est * .35):
            issues.append(f"이자 {interest:.0f}원이 어림값 {est:.0f}원과 크게 다름")
    issues += margin_issues(trades)
    diff = b["equity_krw"] - eq
    if abs(diff) > 2:
        issues.append(f"평가금액 {b['equity_krw']:,}원이 장부로 다시 계산한 {eq:,.0f}원과 다름")
    ret = (b["equity_krw"] / START - 1) * 100
    if abs(ret - b["cumulative_return_pct"]) > .006:
        issues.append("수익률이 평가금액과 맞지 않음")
    if bool(q) != bool(b["positions"]):
        issues.append("보유종목이 거래 장부와 다름")
    # 3) 체결가를 그 분의 거래소 봉과 비교
    done = {r["n"] for r in rows(d / "fills_check.jsonl")}
    new = []
    for t in trades:
        if t["n"] in done:
            continue
        m = ms(t["time_kst"]) // M * M
        if m + M > now:                 # 봉이 아직 닫히지 않음, 다음 실행에서 확인
            continue
        bar = fetch(t["symbol"], m, m + M).get(m)
        if bar is None:
            issues.append(f"{t['n']}번 거래 시각의 1분봉이 없음"); continue
        new.append(check_fill(t, bar))
    checks = rows(d / "fills_check.jsonl") + new
    issues += [f"{r['n']}번 체결가가 그 분의 거래소 가격 범위를 벗어남" for r in checks if not r["ok"]]
    if new:
        with open(d / "fills_check.jsonl", "a", encoding="utf-8") as h:
            h.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in new)
    return b, dict(ok=not issues, checked_at=datetime.fromtimestamp(now / 1000, KST).isoformat(timespec="seconds"),
                   rebuilt_equity_krw=round(eq), diff_krw=round(diff, 2), fills_checked=len(checks), fills_total=len(trades),
                   issues=issues, **info)


def write(d, b, a):
    b["audit"] = a
    if not a["ok"]:
        b["data_gap"] = "; ".join(filter(None, [b.get("data_gap"), "검산 불일치: " + " / ".join(a["issues"])]))
    tmp = d / "briefing.json.tmp"; tmp.write_text(json.dumps(b, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, d / "briefing.json")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--out", required=True); d = Path(ap.parse_args().out)

    def prev(name):
        r = subprocess.run(["git", "-C", str(d), "show", f"HEAD:./{name}"], capture_output=True)
        return r.stdout if r.returncode == 0 else None
    now = int(datetime.now(timezone.utc).timestamp() * 1000)
    try:
        b, a = audit(d, now, previous=prev)
    except Exception as x:              # 검산을 못 한 것도 숨기지 않는다
        b = json.loads((d / "briefing.json").read_text(encoding="utf-8"))
        a = dict(ok=False, checked_at=datetime.now(KST).isoformat(timespec="seconds"), issues=[f"검산을 끝내지 못함: {type(x).__name__} {x}"])
    write(d, b, a); print(json.dumps(a, ensure_ascii=False, indent=1))
    raise SystemExit(0 if a["ok"] else 2)
