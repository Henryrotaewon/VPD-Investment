"""선물 대조. 바이낸스 공개 자료실(data.binance.vision)의 전날 USDT 무기한 1분봉으로 장부를 다시 계산한다.

실시간 장부는 현물 가격을 대신 쓰므로, UTC 하루가 끝나 자료가 올라오면 다음을 확인해 futures_check.jsonl에 덧붙인다.
- 체결을 그 분의 선물 거래량가중평균가로, 평가를 선물 가격으로, 펀딩을 프리미엄 지수로 다시 계산한 평가금액
- 선물 가격이 손절선에, 시장평균가(mark price)가 청산가에 닿았는지
장부는 고치지 않는다.
"""
import argparse, csv, hashlib, io, json, urllib.error, urllib.request, zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
import audit as A

BASE = "https://data.binance.vision/data/futures/um/"
M, DAY, KST = 60_000, 86_400_000, timezone(timedelta(hours=9))
INTEREST, CLAMP = 0.0001, 0.0005         # 8시간 기준 금리 0.01%, 조정폭 0.05%


def fetch(path):
    """zip을 받아 체크섬을 확인하고 표로 돌려준다. 아직 없으면 None."""
    def get(u):
        with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-check/1.0"}), timeout=30) as r:
            return r.read()
    try:
        raw = get(BASE + path); want = get(BASE + path + ".CHECKSUM").split()[0].decode()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    if hashlib.sha256(raw).hexdigest() != want:
        raise ValueError(f"체크섬이 다름 {path}")
    z = zipfile.ZipFile(io.BytesIO(raw)); text = z.read(z.namelist()[0]).decode()
    return [r for r in csv.reader(io.StringIO(text)) if r and r[0].lstrip("-").isdigit()]


def day_rows(kind, sym, day, get=fetch):
    r = get(f"daily/{kind}/{sym}/1m/{sym}-1m-{day}.zip")
    return r and {int(x[0]): [float(v) for v in x[1:8]] for x in r}


def funding_rate(premium, end, hours):
    """프리미엄 지수 1분봉으로 추정한 펀딩비. 뒤로 갈수록 가중치가 커지는 평균."""
    xs = [premium[t][3] for t in range(end - hours * 3_600_000, end, M) if t in premium]
    if len(xs) < hours * 55:
        return None
    p = sum((i + 1) * x for i, x in enumerate(xs)) / (len(xs) * (len(xs) + 1) / 2)
    return (p + max(-CLAMP, min(CLAMP, INTEREST - p))) * hours / 8


def vwap(k):                              # k = 시가 고가 저가 종가 거래량 종료시각 거래대금
    return k[6] / k[4] if k[4] else k[3]


def replay(trades, runs, bars, marks, premium, hours, until):
    """선물 가격으로 처음부터 다시 계산. (평가금액, 펀딩 합계, 문제, 체결 비교)"""
    w, q, e, fund, issues, fills = float(A.START), 0.0, 0.0, 0.0, [], []
    fx_at = lambda t: next((r["usdtkrw"] for r in reversed(runs) if A.ms(r["time_kst"]) <= t), trades[0]["usdtkrw"])
    todo = [t for t in trades if A.ms(t["time_kst"]) < until]
    t = A.ms(todo[0]["time_kst"]) // M * M if todo else until
    best = stop = lev = sym = floor = None
    while t < until:
        k, mk = bars.get(t), marks.get(t)
        if k is None or mk is None:
            issues.append(f"{A.datetime.fromtimestamp(t / 1000, KST):%m-%d %H:%M} 선물 자료 없음"); t += M; continue
        now = [x for x in todo if t <= A.ms(x["time_kst"]) < t + M]
        if q and not any(x["action"] == "close" for x in now):
            s = 1 if q > 0 else -1; worst, top = (k[2], k[1]) if s > 0 else (k[1], k[2]); fx = fx_at(t)
            line = stop and best * (1 - s * stop)
            if stop and floor:
                line = max(line, floor) if s > 0 else min(line, floor)
            if stop and s * (worst - line) <= 0:
                issues.append(f"{datetime.fromtimestamp(t / 1000, KST):%m-%d %H:%M}에 선물 가격은 손절선에 닿았는데 장부는 보유 중"); stop = None
            mw = mk[2] if s > 0 else mk[1]; n = abs(q) * mw; b = A.bracket(sym, n)
            if (w + q * (mw - e) * fx) <= (n * b[3] - b[4]) * fx:
                issues.append(f"{datetime.fromtimestamp(t / 1000, KST):%m-%d %H:%M}에 청산가에 닿음"); w = q = 0.0
            best = max(best, top) if s > 0 else min(best, top)
        if q and t % (hours * 3_600_000) == 0:
            f = funding_rate(premium, t, hours)
            if f is None:
                issues.append(f"{datetime.fromtimestamp(t / 1000, KST):%m-%d %H:%M} 펀딩비를 계산하지 못함")
            else:
                c = q * mk[0] * fx_at(t) * f; w -= c; fund += c
        for x in now:
            s, n, fx = (1 if x["side"] == "long" else -1), x["qty"], x["usdtkrw"]
            closing = x["action"] in ("close", "reduce"); d = -s if closing else s
            p = vwap(k) * (1 + d * A.SLIP); w -= n * p * fx * A.FEE
            fills.append(dict(n=x["n"], ledger_usdt=x["price_usdt"], futures_vwap_usdt=round(vwap(k), 10), futures_low=k[2], futures_high=k[1]))
            if x["action"] == "reduce":
                w += s * n * (p - e) * fx; q -= s * n
                floor, stop = x.get("stop_floor_usdt"), x.get("stop_frac_after") or stop
            elif closing:
                w += q * (p - e) * fx; q = 0.0
            else:
                e = (e * abs(q) + p * n) / (abs(q) + n); q += s * n
                if x["action"] == "open":
                    floor = None; best, stop, sym = p, x.get("stop_frac") or next((r["stop_frac"] for r in runs if r.get("stop_frac")), None), x["symbol"]
        t += M
    last = max((x for x in bars if x < until), default=None)
    eq = w + (q * (bars[last][3] - e) * fx_at(until) if q and last else 0.0)
    return eq, fund, issues, fills


def check(d, now, get=fetch):
    """끝난 UTC 날짜 중 아직 대조하지 않은 가장 이른 날 하나를 처리한다. 자료가 없으면 None."""
    raw = A.rows(d / "trades.jsonl"); runs = A.rows(d / "runs.jsonl"); done = A.rows(d / "futures_check.jsonl")
    if not raw:
        return None
    trades, _ = A.restate(raw); t0 = A.ms(trades[0]["time_kst"]) // DAY * DAY
    end = done[-1]["through_ms"] + DAY if done else t0 + DAY
    if end > now:
        return None
    first = trades[0]["symbol"]; syms = {t["symbol"] for t in trades if A.ms(t["time_kst"]) < end}
    if len(syms) > 1:
        return check_many(d, trades, runs, end, now, get)
    bars, marks, prem = {}, {}, {}
    for t in range(t0 - DAY, end, DAY):     # 펀딩 계산에 앞날 자료가 필요
        day = f"{datetime.fromtimestamp(t / 1000, timezone.utc):%Y-%m-%d}"
        for kind, box in (("klines", bars), ("markPriceKlines", marks), ("premiumIndexKlines", prem)):
            r = day_rows(kind, first, day, get)
            if r is None:
                return None
            box.update(r)
    return finish(d, trades, runs, bars, marks, prem, interval(first, end, get), end, now)


def interval(sym, end, get):
    """지난달 실제 펀딩 기록에서 정산 간격(시간)을 읽는다."""
    m = datetime.fromtimestamp(end / 1000 - 86400, timezone.utc).replace(day=1) - timedelta(days=1)
    r = get(f"monthly/fundingRate/{sym}/{sym}-fundingRate-{m:%Y-%m}.zip")
    if not r:
        raise ValueError(f"{sym} 지난달 펀딩 기록이 없음")
    return int(float(r[-1][1]))


def check_many(d, trades, runs, end, now, get):
    """종목이 여럿이면 거래 구간별로 나눠 계산해 손익을 더한다."""
    total, fund, issues, fills, group, groups = 0.0, 0.0, [], [], [], []
    for t in trades:
        if A.ms(t["time_kst"]) >= end:
            break
        group.append(t)
        if t["action"] == "close":
            groups.append(group); group = []
    groups += [group] if group else []
    for g in groups:
        sym = g[0]["symbol"]; a = A.ms(g[0]["time_kst"]) // DAY * DAY; bars, marks, prem = {}, {}, {}
        z = min(end, (A.ms(g[-1]["time_kst"]) // DAY + 1) * DAY) if g[-1]["action"] == "close" else end
        for t in range(a - DAY, z, DAY):
            day = f"{datetime.fromtimestamp(t / 1000, timezone.utc):%Y-%m-%d}"
            for kind, box in (("klines", bars), ("markPriceKlines", marks), ("premiumIndexKlines", prem)):
                r = day_rows(kind, sym, day, get)
                if r is None:
                    return None
                box.update(r)
        stop_at = A.ms(g[-1]["time_kst"]) // M * M + M if g[-1]["action"] == "close" else z
        eq, f, i, k = replay(g, runs, bars, marks, prem, interval(sym, end, get), stop_at)
        total += eq - A.START; fund += f; issues += i; fills += k
    return result(runs, A.START + total, fund, issues, fills, None, end, now)


def finish(d, trades, runs, bars, marks, prem, hours, end, now):
    eq, fund, issues, fills = replay(trades, runs, bars, marks, prem, hours, end)
    return result(runs, eq, fund, issues, fills, hours, end, now)


def result(runs, eq, fund, issues, fills, hours, end, now):
    near = min(runs, key=lambda r: abs(A.ms(r["time_kst"]) - end))
    return dict(checked_at=datetime.fromtimestamp(now / 1000, KST).isoformat(timespec="seconds"), through_ms=end,
                through_kst=datetime.fromtimestamp(end / 1000, KST).isoformat(timespec="minutes"), source="data.binance.vision USDT 무기한 1분봉",
                futures_equity_krw=round(eq), futures_return_pct=round((eq / A.START - 1) * 100, 2),
                ledger_equity_krw=round(near["equity_krw"]), ledger_time_kst=near["time_kst"], funding_interval_h=hours,
                funding_paid_krw=round(fund), ledger_interest_krw=round(near["interest_total_krw"]), fills=fills, ok=not issues, issues=issues[:10])


def evidence(sym, now, get=fetch):
    """자료원 점검: 이 종목의 선물이 실제로 거래되는지, 펀딩 추정식이 지난달 실제 펀딩비와 맞는지."""
    day = f"{datetime.fromtimestamp(now / 1000 - 2 * 86400, timezone.utc):%Y-%m-%d}"
    k = day_rows("klines", sym, day, get)
    m = datetime.fromtimestamp(now / 1000, timezone.utc).replace(day=1) - timedelta(days=1)
    f = get(f"monthly/fundingRate/{sym}/{sym}-fundingRate-{m:%Y-%m}.zip"); hours = int(float(f[-1][1])); prem = {}
    for back in (1, 0):
        prem.update(day_rows("premiumIndexKlines", sym, f"{m - timedelta(days=back):%Y-%m-%d}", get) or {})
    cmp = []
    for x in f[-(24 // hours):]:
        t = round(int(x[0]) / M) * M; g = funding_rate(prem, t, hours)
        cmp.append(dict(time_utc=f"{datetime.fromtimestamp(t / 1000, timezone.utc):%Y-%m-%d %H:%M}", actual=float(x[2]), estimated=g and round(g, 8)))
    return dict(checked_at=datetime.fromtimestamp(now / 1000, KST).isoformat(timespec="seconds"), symbol=sym, contract="USDT 무기한", klines_day_utc=day,
                minutes=len(k or {}), last_close_usdt=k and k[max(k)][3], quote_volume_usdt=k and round(sum(v[6] for v in k.values())),
                funding_month=f"{m:%Y-%m}", funding_interval_h=hours, funding_mean=sum(float(x[2]) for x in f) / len(f), funding_max=max(float(x[2]) for x in f),
                funding_estimate_check=cmp)


def compare(o, fetch=A.candles):
    """사람이 바이낸스 화면에서 본 선물 값과, 그 분에 장부가 쓴 현물 1분봉, 펀딩 가정을 비교."""
    t = A.ms(o["time_kst"]) // M * M; k = fetch(o["symbol"], t, t + M).get(t)
    if not k:
        raise ValueError("그 분의 현물 1분봉이 없음")
    f = o["futures_last_usdt"]
    return dict(kind="observation", id=o["id"], symbol=o["symbol"], time_kst=o["time_kst"], source=o["source"], futures_last_usdt=f,
                spot_candle=dict(open=k[0], high=k[1], low=k[2], close=k[3]), futures_vs_spot_close_pct=round((f / k[3] - 1) * 100, 3),
                funding_8h_actual=o["funding_rate"] * 8 / o["funding_interval_h"], funding_8h_assumed=round(A.RATE_MIN * 480, 8),
                leverage_selected=o["leverage_selected"], note=o["note"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--out", required=True); d = Path(ap.parse_args().out)
    now = int(datetime.now(timezone.utc).timestamp() * 1000)
    try:
        syms = sorted({t["symbol"] for t in A.rows(d / "trades.jsonl")}); seen = {x["symbol"] for x in A.rows(d / "futures_sources.jsonl")}
        for sym in syms:
            if sym not in seen:
                x = evidence(sym, now); print("선물 자료원 점검:", json.dumps(x, ensure_ascii=False))
                with open(d / "futures_sources.jsonl", "a", encoding="utf-8") as h:
                    h.write(json.dumps(x, ensure_ascii=False) + "\n")
        ids = {x.get("id") for x in A.rows(d / "futures_sources.jsonl")}
        for o in json.loads(Path(__file__).with_name("observations.json").read_text(encoding="utf-8")):
            if o["id"] not in ids:
                x = compare(o); print("화면 대조:", json.dumps(x, ensure_ascii=False))
                with open(d / "futures_sources.jsonl", "a", encoding="utf-8") as h:
                    h.write(json.dumps(x, ensure_ascii=False) + "\n")
        r = check(d, now)
    except Exception as x:
        print("선물 대조 실패:", type(x).__name__, x); raise SystemExit(0)
    if r:
        with open(d / "futures_check.jsonl", "a", encoding="utf-8") as h:
            h.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("선물 대조:", json.dumps(r, ensure_ascii=False) if r else "새로 끝난 날의 자료가 아직 없음")
