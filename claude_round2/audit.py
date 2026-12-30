"""장부 검산. core.py와 bot.py를 쓰지 않고 ledger.jsonl의 줄만으로 모든 잔고를 처음부터 다시 계산하고, 원칙을 어긴 줄을 찾는다.

  python3 audit.py --out DIR [--online]     --online이면 체결가를 거래소의 그 1분봉과도 비교한다
"""
import argparse, hashlib, json, re, sys, time, urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ms = lambda x: int(datetime.fromisoformat(x).timestamp() * 1000)
near = lambda a, b, t=1e-6: abs(a - b) <= t * max(1.0, abs(a), abs(b))


def audit(rows, cfg, window=None):
    """window: 본선 라운드의 (시작, 종료) ms. 있으면 원장이 그 라운드 안에서 새로 시작했는지도 본다."""
    bad, bal, pos, transit, prev, last_t, used, paid, src = [], {}, {}, [], "0" * 64, 0, {}, set(), {}; liq = cfg.get("liquidation", {}).get("fee")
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
        if window and r["ms"] >= window[1] and k in ("spot", "swap", "transfer_out"): no("라운드 종료 뒤의 새 거래")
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
            if ms(q["received_kst"]) <= r["signal_ms"]: no("신호 뒤에 받은 호가가 아님")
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
                    if key in src and src[key] != q["symbol"]: no("진입할 때와 다른 상품의 호가로 닫음")
                else:
                    add(v, "USDT", -fee - ex); n = have + s * got; entry = (entry * have + cash * s) / n; pos[key] = (n, entry); out = q["best_bid"] if n > 0 else q["best_ask"]
                    if r["leverage"] > r["exchange_max_leverage"] + 1e-9 or not r.get("limit_checked_kst"): no("배율이 거래소 한도를 넘거나 한도 확인이 없음")
                    if r["ms"] - ms(r["limit_checked_kst"]) > 5 * 60_000: no("배율 한도를 확인한 지 5분이 넘음")
                    if r["leverage"] > r["own_max_leverage"] + 1e-9 or r["own_max_leverage"] > min(r["exchange_max_leverage"], *(x for y, x in r["limit_sources"].items() if y != "binance_table_date")) + 1e-9: no("배율이 자체 제한을 넘음")
                    if src.setdefault(key, q["symbol"]) != q["symbol"]: no("한 포지션에 다른 상품의 호가를 씀")
                    if abs(n) * out / r["leverage"] > (bal[v]["USDT"] + n * (out - entry)) * (1 + 1e-6): no("개시증거금 부족")
        elif k == "deposit":
            add(v, r["asset"], r["amount"])
            if i != 1: no("시작 뒤에 돈이 들어옴")
            elif r["amount"] != cfg["start_krw"] or r["asset"] != "KRW": no("시작 금액이 다름")
        elif k == "transfer_out":
            add(v, r["asset"], -r["amount"] - r["transfer_fee"]); transit.append((r["to"], r["asset"], r["amount"], r["ms"] + round(r["minutes"] * 60_000))); x = r.get("proof") or {}; note = x.get("note") or {}
            if note.get("deposit_open") is not True or not ms(note["checked_kst"]) <= r["ms"] <= ms(note["valid_until_kst"]) or r["amount"] < max(note["min_withdraw"], note["min_deposit"]): no("입출금 가능 여부나 최소 수량의 확인 기록 없이 보냄")
        elif k == "transfer_in":
            t = next((t for t in transit if t[:3] == (v, r["asset"], r["amount"])), None)
            if not t: no("보낸 적 없는 전송")
            else:
                if r["ms"] < t[3]: no("도착 시각 전에 씀")
                transit.remove(t); add(v, r["asset"], r["amount"])
        elif k == "funding":
            if not near(r["paid_usdt"], r["qty"] * r["mark"] * r["rate"]): no("펀딩비 계산이 다름")
            if r["source"] != cfg["quote_source"]: no("펀딩비 출처가 시세 출처와 다름")
            if (r["symbol"], r["funding_time_kst"]) in paid: no("같은 정산을 두 번 뺌")
            paid.add((r["symbol"], r["funding_time_kst"])); x = bal[v]["USDT"] - r["paid_usdt"]; bal[v]["USDT"] = max(0.0, x)
            if not near(max(0.0, -x), r.get("unpaid_usdt", 0.0)): no("못 낸 펀딩비가 적히지 않음")
        elif k == "liquidation":                            # 단계마다: 표시가격으로 넘긴 수량의 손익 - 청산 수수료 - 정산비, 모자라면 보호기금 (OKX)
            got = fee = clear = 0.0; key = f"{v}|{r['symbol']}"
            if r["equity_usdt"] > r["maintenance_usdt"]: no("청산 조건이 아닌데 청산함")
            up = bal[v]["USDT"] + sum(a * (r["marks"].get(x, e) - e) for x, (a, e) in pos.items() if x.startswith(v + "|"))
            if not near(up, r["equity_usdt"]): no("청산 때의 증거금이 다름")
            for x, n in r["closed"].items():
                a, e = pos[x]; m = r["marks"][x]; got += n * (m - e); fee += abs(n) * m * liq; clear += abs(n) * m * (r["clearance_rate"] if x == key else 0)
                if a * n <= 0 or abs(n) > abs(a) * (1 + 1e-9): no("보유보다 많이 청산함")
                if abs(a - n) <= 1e-9 * max(1, abs(a)): del pos[x]; src.pop(x, None)
                else: pos[x] = (a - n, e)
            if not near(got, r["realized_usdt"]) or not near(fee, r["liquidation_fee"]) or (len(r["closed"]) == 1 and not near(clear, r["clearance_fee"])): no("청산 손익이나 비용이 다름")
            x = bal[v]["USDT"] + r["realized_usdt"] - r["liquidation_fee"] - r["clearance_fee"]
            if not near(max(0.0, -x), r["security_fund_usdt"]): no("보호기금이 메운 금액이 다름")
            if (r["stage"] == "부분청산") != (r["tier"] > 2 and key in pos) or (key in pos and r["tier_after"] > r["tier"] - 2): no("청산 단계가 다름")
            bal[v]["USDT"] = max(0.0, x)
        for w, b in bal.items():
            for a, x in b.items():
                if x < -1e-6: no(f"{w} {a} 잔고가 음수")
                if not near(x, r["balances"].get(w, {}).get(a, 0.0), 1e-7): no(f"{w} {a} 잔고가 다름: 장부 {r['balances'].get(w, {}).get(a, 0.0)}, 다시 계산 {x}")
        if k == "swap" and f"{v}|{r['symbol']}" not in pos: src.pop(f"{v}|{r['symbol']}", None)
        if k == "swap":                                      # 남은 포지션의 청산가를 장부의 유지증거금률만으로 다시 계산
            p = pos.get(f"{v}|{r['symbol']}"); want = None
            if p: a, e = p; rate = r["maintenance_margin_rate"] + (liq or cfg["fees"][v]["swap"]); want = max(0.0, (a * e - bal[v]["USDT"]) / (a - rate * abs(a)))
            if (want is None) != (r["liquidation_price"] is None) or (want is not None and not near(want, r["liquidation_price"], 1e-6)): no("청산가가 다름")
        if k in ("spot", "swap") and r["usdtkrw"]["rate"] is None: no("환율을 한 번도 받지 못하고 거래함")
        elif k in ("spot", "swap") and not 0 <= r["ms"] - ms(r["usdtkrw"]["candle_close_kst"]) and not r["usdtkrw"].get("stale"): no("끝나지 않은 1분봉의 환율")
        for w, b in r["balances"].items():
            for a, x in b.items():
                if x > 1e-6 and a not in bal.get(w, {}): no(f"{w} {a} 잔고 {x}의 출처가 없음")
        if set(pos) != set(r["positions"]) or any(not near(pos[x][0], r["positions"][x]["qty"]) or not near(pos[x][1], r["positions"][x]["entry"]) for x in pos if x in r["positions"]): no("포지션이 다름")
        if len(transit) != len(r["in_transit"]): no("이동 중인 돈이 다름")
    return bad, dict(balances=bal, positions={k: v[0] for k, v in pos.items()}, last_hash=prev)


def limit(at, c):
    """평가에 원래 분봉이나 이어지는 분봉을 받을 수 있는 마지막 시각: 다섯 번째 분봉이 끝난 뒤 60초 (3-4)."""
    n = c.get("fx_eval_next_candles", 0); return at // 60_000 * 60_000 + n * 60_000 + 60_000 if n else at + 60_000


def fixed_fx(x, at, c, wrote=None, fill=False):
    """3-4: 기준시각 at(ms)에 쓴 분봉이 정해진 순서와 증빙에 맞는지. 어긋난 까닭 또는 None. wrote는 정산 줄을 쓴 시각이고, 없으면 바로 확정한 줄이라 60초 안에 받은 원래 분봉만 된다.

    체결: 원래(60초) -> 앞선 것.  평가: 원래 -> 60초 뒤 이어지는 5개 중 가장 빠른 것 -> 기한 뒤 앞선 것."""
    M = 60_000; close = at // M * M; raw = x.get("raw") or {}; t = raw.get("candle_date_time_utc"); utc = lambda s: ms(s[:19] + "+00:00")
    if x.get("basis_kst") is None or ms(x["basis_kst"]) != at or ms(x["fixed_close_kst"]) != close: return "기준시각이나 고정 분봉이 다름"
    if not t or float(raw["trade_price"]) != x["rate"] or utc(t) != ms(x["candle_start_kst"]) or ms(x["candle_close_kst"]) != ms(x["candle_start_kst"]) + M: return "원본 증빙과 다름"
    k = x.get("later", 0) or -x.get("earlier", 0); got = ms(x["received_kst"]); end = at + M if fill or wrote is None else limit(at, c); seen = sorted(utc(s) for s in x.get("candles_seen_utc") or [])
    if got < ms(x["candle_close_kst"]): return "분봉이 끝나기 전에 받음"
    if ms(x["candle_close_kst"]) != close + k * M: return "고정 분봉이 아닌 봉을 씀"
    if not x["source"].startswith("upbit ") and (k < 0 or len(x.get("upbit_outage") or []) < c.get("_outage", 3)): return "업비트 장애 증빙 없이 다른 거래소를 씀"
    if k > (0 if fill else c.get("fx_eval_next_candles", 0)): return "쓸 수 없는 뒤 분봉을 씀"
    if k >= 0 and got > end: return "받을 기한을 넘긴 환율로 확정함"
    if k and wrote is None: return "바로 확정한 줄에 다른 분봉을 씀"
    if k > 0:
        if wrote <= at + M: return "60초가 지나기 전에 뒤 분봉으로 확정함"
        if seen[:1] != [utc(t)]: return "더 빠른 분봉이 있는데 뒤 분봉을 씀"
    if k < 0:
        if wrote <= end: return "기한이 지나기 전에 앞선 분봉으로 확정함"
        if [s for s in seen if s < close - M] != [utc(t)]: return "더 가까운 앞선 분봉이 있는데 건너뜀"
        past = [s for s in seen if s >= close - M]
        if not past and utc(x.get("record_reached_utc", "1970-01-01T00:00:00")) <= close + 5 * M and got < close + 10 * M: return "업비트 기록이 원래 분봉의 자리를 지나기 전에 앞선 분봉을 씀"
        if got <= end and (not fill or past[:1] == [close - M]): return "기한 안에 받은 분봉이 있는데 앞선 분봉을 씀"
    return None


def check_marks(rows, marks, cfg, fills=()):
    """평가 시점마다 장부의 그 줄 잔고와 적힌 환율, 닫는 가격만으로 평가금액과 최대 낙폭을 다시 계산한다 (6-2, 6-5). 1원 넘게 다르면 어긋난 것.

    고정 분봉 기준에서는 잠정 -> 정산 완료의 순서와 분봉을 고른 순서, 증빙도 본다. fills는 fill_fx.jsonl의 줄: 잠정으로 적은 체결 환산의 정산.
    (어긋난 것, 최대 낙폭 %)"""
    c = dict(cfg.get("clarify", {}), _outage=cfg.get("own_limits", {}).get("fx_outage_failures", 3)); fixed = c.get("fx_fixed_60s"); bad, mdd, pts, by, head = [], 0.0, [], {}, [0, 0.0, 0.0]; ex = cfg["extra_cost"]; out = 1 - cfg["fees"]["upbit"]["spot"] - ex
    lost, gone = [], set()
    for i, m in enumerate(marks, 1):
        if m.get("status") == "누락":                              # 실제 호가가 없던 시점: 금액을 지어내지 않았는지, 그 뒤에 실제 호가로 다시 쟀는지
            if m["equity_krw"] is not None or m.get("no") != i: bad.append(f"평가 {i}번째 줄: 누락인데 금액이 있거나 번호가 다름")
            if abs(m["max_drawdown_pct"] - mdd * 100) > .001: bad.append(f"평가 {i}번째 줄: 최대 낙폭 {m['max_drawdown_pct']}가 다름")
            lost.append(i); gone.add(m["ledger_n"] if m["basis"] == "체결 직후" else 0); continue
        if m["close_prices"] and "1분봉" in m["how"]: bad.append(f"평가 {i}번째 줄: 지나간 봉으로 만든 가격")
        if lost and "settles" not in m: lost = []
        r = rows[m["ledger_n"] - 1]; fx = m["usdtkrw"]["rate"] or 0.0; krw = usdt = 0.0
        for a, x in [(a, x) for b in r["balances"].values() for a, x in b.items()] + [(t["asset"], t["amount"]) for t in r["in_transit"]]:
            if a == "KRW": krw += x
            elif a == "USDT": usdt += x
        for key, p in r["positions"].items():
            px = m["close_prices"][key]; usdt += p["qty"] * (px - p["entry"]) - abs(p["qty"]) * px * (cfg["fees"][key.split("|")[0]]["swap"] + ex)
        eq = max(0.0, krw + max(0.0, usdt) * fx * out)
        if abs(eq - m["equity_krw"]) > 1: bad.append(f"평가 {i}번째 줄: {m['equity_krw']}원, 다시 계산 {eq:.1f}원")
        no = lambda t: bad.append(f"평가 {i}번째 줄: {t}"); st = m.get("status", "확정"); at = ms(m["at_kst"])
        if fixed and m["basis"] in ("매시 정각", "07:30", "라운드 종료"):      # 정한 시각의 평가: 들고 있던 포지션마다 그 시각부터 5초 안에 받은 실제 호가
            for key in m["close_prices"]:
                q = m["quotes"].get(key)
                if not q or not at <= ms(q["received_kst"]) <= at + 5_000: no("정한 시각부터 5초 안에 받은 호가가 아닌데 그 시각의 평가로 적음")
        if "settles" not in m:
            p = dict(first=m, state=st, vals=[eq], count=m["basis"] != "늦은 평가 (종료 뒤)" and (m["basis"] != "07:30" or bool(c.get("mdd_include_0730")))); pts.append(p); by[i] = p
            if fixed and m.get("no") != i: no("번호가 다름")
            if fixed and st not in ("확정", "잠정"): no(f"처음부터 '{st}'일 수 없음")
        else:
            p = by.get(m["settles"])
            if not p: no("없는 줄을 정산함"); continue
            if any(m[k] != p["first"][k] for k in ("basis", "at_kst", "ledger_n", "close_prices", "how")): no("정산하는 줄과 시점이나 가격이 다름")
            if (p["state"], st) != ("잠정", "정산 완료"): no(f"'{p['state']}' 다음에 '{st}'이 옴")
            p["state"] = st; p["vals"].append(eq)
        if fixed:
            x = m["usdtkrw"]
            if st == "잠정":
                if x["rate"] is None and usdt: no("환율 없이 USDT를 평가함")
                if x["rate"] is not None and ms(x["candle_close_kst"]) > at: no("잠정 값에 기준시각 뒤의 분봉을 씀")
            else:
                why = fixed_fx(x, at, c, ms(m["time_kst"]) if st == "정산 완료" else None)
                if why: no(why)
        k, peak, mdd = head; own = None                            # 잠정 금액도 모두 센다 (6-3). head: 앞에서부터 모두 정해진 시점 수와 거기까지의 고점, 낙폭
        for j in range(k, len(pts)):
            q = pts[j]
            for x in q["vals"] if q["count"] else (): peak = max(peak, x); mdd = max(mdd, 1 - x / peak)
            if q is p: own = peak
            if j == head[0] and q["state"] != "잠정": head = [j + 1, peak, mdd]
        own = max(peak, eq) if own is None else own
        if abs(max(0.0, 1 - eq / own) * 100 - m["drawdown_pct"]) > .001: bad.append(f"평가 {i}번째 줄: 현재 낙폭 {m['drawdown_pct']}가 다름")
        if abs(mdd * 100 - m["max_drawdown_pct"]) > .001: bad.append(f"평가 {i}번째 줄: 최대 낙폭 {m['max_drawdown_pct']}, 다시 계산 {mdd * 100:.4f}")
    if fixed and marks:
        last = max([ms(m["usdtkrw"]["received_kst"]) for m in [*marks, *fills] if m["usdtkrw"] and "received_kst" in m["usdtkrw"] and m["usdtkrw"]["source"].startswith("upbit ")], default=0)      # 업비트의 답을 마지막으로 받은 시각. 그 뒤로는 끊겨 있을 수 있다
        for p in pts:
            if p["state"] == "잠정" and last > limit(ms(p["first"]["at_kst"]), c) + 90_000: bad.append(f"평가 {p['first']['no']}번째 줄: 잠정인데 정산이 없음")
        after = {p["first"]["ledger_n"]: p for p in pts if p["first"]["basis"] == "체결 직후"}; settled = {}
        for f in fills:
            r = rows[f["ledger_n"] - 1]
            if f["ledger_n"] in settled or r["kind"] not in ("spot", "swap") or r["usdtkrw"]["status"] != "잠정" or ms(f["at_kst"]) != r["ms"]: bad.append(f"{f['ledger_n']}번 줄 환율: 정산할 것이 없거나 두 번 정산함"); continue
            settled[f["ledger_n"]] = f; why = fixed_fx(f["usdtkrw"], r["ms"], c, ms(f["time_kst"]), True)
            if why: bad.append(f"{r['n']}번 줄 환율 정산: {why}")
        for r in rows:                                           # 체결 줄의 환율: 60초 안에 받은 원래 분봉이거나, 잠정이면 fill_fx.jsonl에서 정산된다
            if r["kind"] not in ("spot", "swap"): continue
            x = r["usdtkrw"]; p = after.get(r["n"])
            if not p:
                if r is not rows[-1] and r["n"] not in gone: bad.append(f"{r['n']}번 줄: 체결 직후 평가가 없음")
            elif ms(p["first"]["at_kst"]) != r["ms"]: bad.append(f"{r['n']}번 줄: 체결 시각과 평가 기준시각이 다름")
            if x["status"] == "확정":
                why = fixed_fx(x, r["ms"], c)
                if why: bad.append(f"{r['n']}번 줄 환율: {why}")
            elif x["status"] != "잠정" or ms(x["candle_close_kst"]) > r["ms"]: bad.append(f"{r['n']}번 줄 환율: 체결에 뒤 분봉을 쓰거나 표시가 다름")
            elif r["n"] not in settled and last > r["ms"] + 150_000: bad.append(f"{r['n']}번 줄 환율: 잠정인데 정산이 없음")
    got = {m["at_kst"][:16] for m in marks if m["basis"] != "체결 직후"}
    if marks:                                                    # 빠진 정각이 없는지
        a, b = ms(marks[0]["at_kst"]) // 3_600_000 + 1, ms(next((m for m in marks if m["basis"] == "라운드 종료"), marks[-1])["at_kst"]) // 3_600_000
        miss = [h for h in range(a, b + 1) if datetime.fromtimestamp(h * 3600, timezone(timedelta(hours=9))).isoformat()[:16] not in got]
        if miss: bad.append(f"정각 평가 {len(miss)}개가 빠짐")
        if lost and lost[-1] < len(marks): bad.append(f"평가 {lost[0]}번째 줄: 누락 뒤에 실제 호가로 다시 잰 평가가 없음")
    return bad, round(mdd * 100, 4)


def online_fx(rows, marks, fills=()):
    """적힌 환율이 업비트(또는 빗썸) 그 1분봉 종가와 같은지, 앞선 분봉은 원래 분봉보다 먼저 끝난 가장 최근 것이 맞는지. (비교한 수, 어긋난 것)"""
    base = dict(upbit="https://api.upbit.com/v1/", bithumb="https://api.bithumb.com/v1/"); bad, seen, n = [], {}, 0
    for x in [r["usdtkrw"] for r in rows if "usdtkrw" in r] + [m["usdtkrw"] for m in [*marks, *fills] if m["usdtkrw"]]:
        if x["rate"] is None: continue
        end = ms(x["fixed_close_kst"]) - 60_000 if x.get("earlier") else ms(x["candle_close_kst"])      # 앞선 분봉은 원래 분봉이 시작한 시각 앞의 마지막 봉을 물어 견준다
        seen[(x["source"].split()[0], end, x["candle_close_kst"])] = x["rate"]
    for (v, end, t), p in seen.items():
        try:
            to = datetime.fromtimestamp(end / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if v == "upbit" else datetime.fromtimestamp(end / 1000, timezone(timedelta(hours=9))).strftime("%Y-%m-%dT%H:%M:%S")      # 빗썸은 한국 시각으로 받는다
            d = json.load(urllib.request.urlopen(urllib.request.Request(f"{base[v]}candles/minutes/1?market=KRW-USDT&count=1&to={to}", headers={"User-Agent": "paper-arena-audit/2.0"}), timeout=10))[0]
        except Exception: continue
        n += 1; time.sleep(.12); s = ms(d["candle_date_time_utc"][:19] + "+00:00") + 60_000
        if s != ms(t): bad.append(f"{t} 분봉을 썼는데 {v} 기록에는 {datetime.fromtimestamp(s / 1000, timezone(timedelta(hours=9))).isoformat()[:16]}에 끝난 분봉이 그 자리에 있음")
        elif abs(float(d["trade_price"]) - p) > 1e-9: bad.append(f"{t} 환율 {p}, {v} 1분봉 종가 {d['trade_price']}")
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
    f = d / "fill_fx.jsonl"; fills = [m for m in (json.loads(x) for x in f.read_text(encoding="utf-8").rpartition("\n")[0].splitlines()) if m["ledger_n"] <= len(rows)] if f.exists() else []
    bad, end = audit(rows, cfg, rd and (ms(rd["start_kst"]), ms(rd["end_kst"]))); more, end["max_drawdown_pct"] = check_marks(rows, marks, cfg, fills); bad += more; end["marks"] = len(marks); end["fx_used"] = dict(Counter(re.sub(r" \(.*", "", m["usdtkrw"].get("used", "")) for m in [*marks, *fills] if m.get("status") not in ("잠정", "누락"))); res = dict(lines=len(rows), ok=not bad, issues=bad[:20], **end)
    if a.online: res["candle_checked"], more = online(rows); bad += more; res["fx_checked"], more = online_fx(rows, marks, fills); bad += more; res["ok"], res["issues"] = not bad, bad[:20]
    t = d / "audit.json.tmp"; t.write_text(json.dumps(res, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"); t.replace(d / "audit.json"); print(json.dumps(res, ensure_ascii=False)); sys.exit(2 if bad else 0)
