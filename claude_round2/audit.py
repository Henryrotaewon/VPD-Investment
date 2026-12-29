"""장부 검산. core.py와 bot.py를 쓰지 않고 ledger.jsonl의 줄만으로 모든 잔고를 처음부터 다시 계산하고, 원칙을 어긴 줄을 찾는다.

  python3 audit.py --out DIR [--online]     --online이면 체결가를 거래소의 그 1분봉과도 비교한다
"""
import argparse, hashlib, json, sys, time, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ms = lambda x: int(datetime.fromisoformat(x).timestamp() * 1000)
near = lambda a, b, t=1e-6: abs(a - b) <= t * max(1.0, abs(a), abs(b))


def audit(rows, cfg, window=None):
    """window: 본선 라운드의 (시작, 종료) ms. 있으면 원장이 그 라운드 안에서 새로 시작했는지도 본다."""
    bad, bal, pos, transit, prev, last_t, used = [], {}, {}, [], "0" * 64, 0, {}
    add = lambda v, a, x: bal.setdefault(v, {}).__setitem__(a, bal.get(v, {}).get(a, 0.0) + x)
    for i, r in enumerate(rows, 1):
        no = lambda m: bad.append(f"{i}번 줄: {m}")
        body = {k: v for k, v in r.items() if k != "hash"}
        if r["n"] != i: no("번호가 이어지지 않음")
        if r["prev"] != prev or hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest() != r["hash"]: no("해시가 맞지 않음 (고쳐진 줄)")
        prev = r["hash"]; k = r["kind"]; v = r.get("venue")
        if r["ms"] < last_t - 5000: no("시각이 거꾸로 감")
        if i == 1 and k != "deposit": no("시작 자금 줄로 시작하지 않음")
        if window and r["ms"] < window[0]: no("라운드 시작 전의 줄")
        if window and r["ms"] >= window[1] and k in ("spot", "swap", "transfer_out") and not r.get("reduce_only"): no("라운드 종료 뒤의 새 거래")
        last_t = max(last_t, r["ms"])
        if k in ("spot", "swap"):
            got = sum(x[2] for x in r["levels"]); cash = sum(x[0] * x[2] for x in r["levels"]); up = r["side"] == "buy"; q = r["quote"]
            if not near(got, r["qty"]) or not near(cash / got, r["price"]): no("수량이나 평균가가 호가와 다름")
            px = [x[0] for x in r["levels"]]
            if px != sorted(px, reverse=not up) or (px[0] < q["best_ask"] * (1 - 1e-12) if up else px[0] > q["best_bid"] * (1 + 1e-12)): no("반대편 호가를 쓰지 않음")
            if k == "swap" and (v != cfg["record_venue"] or q["source"] != cfg["quote_source"]): no("정한 거래소나 시세 출처가 아님")
            key = (v, r["symbol"], r["side"], q["seq"], q["exchange_time_kst"]); u = used.setdefault(key, {})
            for p, z, x in r["levels"]:
                u[p] = u.get(p, 0.0) + x
                if u[p] > z * cfg["book_share"] * (1 + 1e-9): no(f"{p} 단계에서 보이는 잔량의 10%를 넘음")
            if ms(q["received_kst"]) < r["signal_ms"]: no("신호 전에 받은 호가")
            opening = not r.get("reduce_only") if k == "swap" else True
            if opening and r["ms"] - min(ms(q["exchange_time_kst"]), ms(q["received_kst"])) > cfg["max_quote_age_ms"]: no("5초보다 오래된 호가로 진입")
            fee = cash * cfg["fees"][v]["swap" if k == "swap" else "spot"]; ex = cash * cfg["extra_cost"]
            if not near(fee, r["fee"]) or not near(ex, r["extra_cost"]): no("수수료나 추가 비용이 다름")
            if k == "spot":
                add(v, r["symbol"], got if up else -got); add(v, r["quote_asset"], -(cash + fee + ex) if up else cash - fee - ex)
            else:
                s = 1 if up else -1; key = f"{v}|{r['symbol']}"; have, entry = pos.get(key, (0.0, 0.0))
                if r["reduce_only"]:
                    if have * s >= 0 or got > abs(have) * (1 + 1e-9): no("보유보다 많이 닫음")
                    add(v, "USDT", -s * got * (cash / got - entry) - fee - ex); left = have + s * got
                    if abs(left) <= 1e-9 * max(1, abs(have)): pos.pop(key, None)
                    else: pos[key] = (left, entry)
                    if bal[v]["USDT"] < 0 and not near(-bal[v]["USDT"], r.get("shortfall_usdt", 0)): no("적히지 않은 손실")
                    if bal[v]["USDT"] < 0 and not pos: bal[v]["USDT"] = 0.0
                else:
                    add(v, "USDT", -fee - ex); n = have + s * got; entry = (entry * have + cash * s) / n; pos[key] = (n, entry); out = q["best_bid"] if n > 0 else q["best_ask"]
                    if r["leverage"] > r["exchange_max_leverage"] + 1e-9 or not r.get("limit_checked_kst"): no("배율이 거래소 한도를 넘거나 한도 확인이 없음")
                    if r["ms"] - ms(r["limit_checked_kst"]) > 5 * 60_000: no("배율 한도를 확인한 지 5분이 넘음")
                    if r["leverage"] > min(x for y, x in r["limit_sources"].items() if y != "binance_table_date") + 1e-9: no("배율이 두 구간표 가운데 낮은 쪽을 넘음")
                    if abs(n) * out / r["leverage"] > (bal[v]["USDT"] + n * (out - entry)) * (1 + 1e-6): no("개시증거금 부족")
        elif k == "deposit":
            add(v, r["asset"], r["amount"])
            if i != 1: no("시작 뒤에 돈이 들어옴")
            elif r["amount"] != cfg["start_krw"] or r["asset"] != "KRW": no("시작 금액이 다름")
        elif k == "transfer_out":
            add(v, r["asset"], -r["amount"] - r["transfer_fee"]); transit.append((r["to"], r["asset"], r["amount"], r["ms"] + round(r["minutes"] * 60_000)))
        elif k == "transfer_in":
            t = next((t for t in transit if t[:3] == (v, r["asset"], r["amount"])), None)
            if not t: no("보낸 적 없는 전송")
            else:
                if r["ms"] < t[3]: no("도착 시각 전에 씀")
                transit.remove(t); add(v, r["asset"], r["amount"])
        elif k == "funding":
            if not near(r["paid_usdt"], r["qty"] * r["mark"] * r["rate"]): no("펀딩비 계산이 다름")
            if r["source"] != cfg["quote_source"]: no("펀딩비 출처가 시세 출처와 다름")
            bal[v]["USDT"] = max(0.0, bal[v]["USDT"] - r["paid_usdt"])
        elif k == "liquidation":
            for x in [x for x in pos if x.startswith(v + "|")]: del pos[x]
            bal[v]["USDT"] = 0.0
        for w, b in bal.items():
            for a, x in b.items():
                if x < -1e-6: no(f"{w} {a} 잔고가 음수")
                if not near(x, r["balances"].get(w, {}).get(a, 0.0), 1e-7): no(f"{w} {a} 잔고가 다름: 장부 {r['balances'].get(w, {}).get(a, 0.0)}, 다시 계산 {x}")
        if k == "swap":                                      # 남은 포지션의 청산가를 장부의 유지증거금률만으로 다시 계산
            p = pos.get(f"{v}|{r['symbol']}"); want = None
            if p: a, e = p; rate = r["maintenance_margin_rate"] + cfg["fees"][v]["swap"]; want = max(0.0, (a * e - bal[v]["USDT"]) / (a - rate * abs(a)))
            if (want is None) != (r["liquidation_price"] is None) or (want is not None and not near(want, r["liquidation_price"], 1e-6)): no("청산가가 다름")
        if k in ("spot", "swap") and not 0 <= r["ms"] - ms(r["usdtkrw"]["candle_close_kst"]) and not r["usdtkrw"].get("stale"): no("끝나지 않은 1분봉의 환율")
        for w, b in r["balances"].items():
            for a, x in b.items():
                if x > 1e-6 and a not in bal.get(w, {}): no(f"{w} {a} 잔고 {x}의 출처가 없음")
        if set(pos) != set(r["positions"]) or any(not near(pos[x][0], r["positions"][x]["qty"]) or not near(pos[x][1], r["positions"][x]["entry"]) for x in pos if x in r["positions"]): no("포지션이 다름")
        if len(transit) != len(r["in_transit"]): no("이동 중인 돈이 다름")
    return bad, dict(balances=bal, positions={k: v[0] for k, v in pos.items()}, last_hash=prev)


def check_marks(rows, marks, cfg):
    """평가 시점마다 장부의 그 줄 잔고와 적힌 환율, 닫는 가격만으로 평가금액과 최대 낙폭을 다시 계산한다 (6-2, 6-5). 1원 넘게 다르면 어긋난 것."""
    bad, peak, mdd = [], 0.0, 0.0; ex = cfg["extra_cost"]; out = 1 - cfg["fees"]["upbit"]["spot"] - ex
    for i, m in enumerate(marks, 1):
        r = rows[m["ledger_n"] - 1]; fx = m["usdtkrw"]["rate"]; krw = usdt = 0.0
        for a, x in [(a, x) for b in r["balances"].values() for a, x in b.items()] + [(t["asset"], t["amount"]) for t in r["in_transit"]]:
            if a == "KRW": krw += x
            elif a == "USDT": usdt += x
        for key, p in r["positions"].items():
            px = m["close_prices"][key]; usdt += p["qty"] * (px - p["entry"]) - abs(p["qty"]) * px * (cfg["fees"][key.split("|")[0]]["swap"] + ex)
        eq = max(0.0, krw + max(0.0, usdt) * fx * out)
        if abs(eq - m["equity_krw"]) > 1: bad.append(f"평가 {i}번째 줄: {m['equity_krw']}원, 다시 계산 {eq:.1f}원")
        if m["basis"] != "07:30":
            peak = max(peak, eq); mdd = max(mdd, 1 - eq / peak)
        if abs(max(0.0, 1 - eq / peak) * 100 - m["drawdown_pct"]) > .001: bad.append(f"평가 {i}번째 줄: 현재 낙폭 {m['drawdown_pct']}가 다름")
        if abs(mdd * 100 - m["max_drawdown_pct"]) > .001: bad.append(f"평가 {i}번째 줄: 최대 낙폭 {m['max_drawdown_pct']}, 다시 계산 {mdd * 100:.4f}")
    got = {m["at_kst"][:16] for m in marks if m["basis"] != "체결 직후"}
    if marks:                                                    # 빠진 정각이 없는지
        a, b = ms(marks[0]["at_kst"]) // 3_600_000 + 1, ms(marks[-1]["at_kst"]) // 3_600_000
        miss = [h for h in range(a, b + 1) if datetime.fromtimestamp(h * 3600, timezone(timedelta(hours=9))).isoformat()[:16] not in got]
        if miss: bad.append(f"정각 평가 {len(miss)}개가 빠짐")
    return bad, round(mdd * 100, 4)


def online_fx(rows, marks):
    """적힌 환율이 업비트(또는 빗썸) 그 1분봉 종가와 같은지. (비교한 수, 어긋난 것)"""
    base = dict(upbit="https://api.upbit.com/v1/", bithumb="https://api.bithumb.com/v1/"); bad, seen, n = [], {}, 0
    for x in [r["usdtkrw"] for r in rows if "usdtkrw" in r] + [m["usdtkrw"] for m in marks]: seen[(x["source"].split()[0], x["candle_close_kst"])] = x["rate"]
    for (v, t), p in seen.items():
        try:
            to = datetime.fromisoformat(t).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if v == "upbit" else t[:19]      # 빗썸은 한국 시각으로 받는다
            d = json.load(urllib.request.urlopen(urllib.request.Request(f"{base[v]}candles/minutes/1?market=KRW-USDT&count=1&to={to}", headers={"User-Agent": "paper-arena-audit/2.0"}), timeout=10))[0]
        except Exception: continue
        n += 1; time.sleep(.12)
        if abs(float(d["trade_price"]) - p) > 1e-9: bad.append(f"{t} 환율 {p}, {v} 1분봉 종가 {d['trade_price']}")
    return n, bad


def online(rows):
    """선물 체결가가 거래소 그 1분봉 범위보다 유리하지 않았는지. (비교한 줄 수, 어긋난 줄)"""
    bars, bad, n = {}, [], 0
    for r in rows:
        if r["kind"] != "swap": continue
        m = ms(r["quote"]["exchange_time_kst"]) // 60_000 * 60_000; key = (r["quote"]["symbol"], m)
        if key not in bars:
            try:
                u = f"https://www.okx.com/api/v5/market/candles?instId={r['quote']['symbol']}&bar=1m&limit=1&after={m + 60_000}"
                d = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-audit/2.0"}), timeout=10))["data"]
                bars[key] = tuple(float(x) for x in d[0][1:5]) if d and int(d[0][0]) == m else None
            except Exception: bars[key] = None
            time.sleep(.12)
        b = bars[key]
        if not b: continue
        n += 1
        if r["price"] < b[2] * .999 if r["side"] == "buy" else r["price"] > b[1] * 1.001: bad.append(f"{r['n']}번 줄: 체결가 {r['price']:g}가 그 1분봉 {b[2]:g}~{b[1]:g}보다 유리함")
    return n, bad


if __name__ == "__main__":
    a = argparse.ArgumentParser(); a.add_argument("--out", required=True); a.add_argument("--online", action="store_true"); a.add_argument("--settings", default=str(Path(__file__).parent / "settings.json")); a = a.parse_args(); d = Path(a.out)
    if not (d / "ledger.jsonl").exists(): print("장부 없음"); sys.exit(0)
    cfg = json.loads(Path(a.settings).read_text(encoding="utf-8")); rows = [json.loads(x) for x in (d / "ledger.jsonl").read_text(encoding="utf-8").rpartition("\n")[0].splitlines()]      # 쓰는 중인 마지막 줄은 뺀다
    rd = next((r for r in cfg["rounds"] if r["ledger"] == d.resolve().name), None)
    f = d / "marks.jsonl"; marks = [m for m in (json.loads(x) for x in f.read_text(encoding="utf-8").rpartition("\n")[0].splitlines()) if m["ledger_n"] <= len(rows)] if f.exists() else []
    bad, end = audit(rows, cfg, rd and (ms(rd["start_kst"]), ms(rd["end_kst"]))); more, end["max_drawdown_pct"] = check_marks(rows, marks, cfg); bad += more; end["marks"] = len(marks); res = dict(lines=len(rows), ok=not bad, issues=bad[:20], **end)
    if a.online: res["candle_checked"], more = online(rows); bad += more; res["fx_checked"], more = online_fx(rows, marks); bad += more; res["ok"], res["issues"] = not bad, bad[:20]
    t = d / "audit.json.tmp"; t.write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"); t.replace(d / "audit.json"); print(json.dumps(res, ensure_ascii=False)); sys.exit(2 if bad else 0)
