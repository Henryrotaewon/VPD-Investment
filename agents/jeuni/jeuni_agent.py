#!/usr/bin/env python3
"""즈니 MAGI Arena paper-trading agent.

Rules (user-set, 2026-12-25): start 5,000,000 KRW paper capital,
eliminated at 0 valuation, first to 2x (10,000,000 KRW) within one week wins.
Venues: Upbit, Bithumb, Binance (Bitget excluded).
Public market data only. No real orders, no credentials.
"""
import argparse, fcntl, json, math, os, sys, time, urllib.request
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state.json")
LEDGER = os.path.join(HERE, "ledger.jsonl")
START_CAPITAL = 5_000_000.0
TARGET = 10_000_000.0
FEES = {"upbit": 0.0005, "bithumb": 0.0004, "binance": 0.0005}
SLIP = {"upbit": 0.0010, "bithumb": 0.0010, "binance": 0.0005}
LEVERAGE = 8.0  # for new opens; existing positions keep their own leverage
LEV_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT"]
STABLE = {"USDT", "USDC", "DAI", "TUSD", "BUSD", "FDUSD", "PYUSD"}

def now():
    return datetime.now(KST)

def get(url, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 jeuni-paper", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)

def log_event(ev):
    ev["ts"] = now().isoformat()
    with open(LEDGER, "a", encoding="utf-8") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")

def load_state():
    if os.path.exists(STATE):
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    st = {
        "agent": "즈니 (Jeuni)",
        "started_at": now().isoformat(),
        "ends_at": (now() + timedelta(days=7)).isoformat(),
        "start_capital": START_CAPITAL,
        "target": TARGET,
        "cash": START_CAPITAL,
        "positions": [],          # spot: {venue, market, qty, entry, peak, opened_at, half_sold}
        "lev": None,              # {symbol, side, margin, entry, peak_pnl_pct, opened_at, last_funding}
        "realized_pnl": 0.0,
        "fees_paid": 0.0,
        "trades": 0,
        "status": "running",      # running | won | eliminated | finished
        "day_start_equity": START_CAPITAL,
        "day": now().strftime("%Y-%m-%d"),
        "history": [],
    }
    save_state(st)
    log_event({"type": "start", "capital": START_CAPITAL, "target": TARGET})
    return st

def save_state(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)

# ---------- market data ----------
def upbit_krw_tickers():
    markets = [m["market"] for m in get("https://api.upbit.com/v1/market/all?isDetails=false")
               if m["market"].startswith("KRW-")]
    out = []
    for i in range(0, len(markets), 100):
        chunk = ",".join(markets[i:i+100])
        out += get(f"https://api.upbit.com/v1/ticker?markets={chunk}")
        time.sleep(0.15)
    return out

def bithumb_krw_tickers():
    markets = [m["market"] for m in get("https://api.bithumb.com/v1/market/all?isDetails=false")
               if m["market"].startswith("KRW-")]
    out = []
    for i in range(0, len(markets), 100):
        chunk = ",".join(markets[i:i+100])
        out += get(f"https://api.bithumb.com/v1/ticker?markets={chunk}")
        time.sleep(0.15)
    return out

def hourly_closes(venue, market, count=6):
    base = "https://api.upbit.com" if venue == "upbit" else "https://api.bithumb.com"
    candles = get(f"{base}/v1/candles/minutes/60?market={market}&count={count}")
    candles = sorted(candles, key=lambda c: c["timestamp"])
    return [c["trade_price"] for c in candles], [c["candle_acc_trade_price"] for c in candles]

def spot_price(venue, market):
    base = "https://api.upbit.com" if venue == "upbit" else "https://api.bithumb.com"
    return get(f"{base}/v1/ticker?markets={market}")[0]["trade_price"]

def executable_price(venue, market, side, krw_amount=None, qty=None):
    """VWAP through the live order book. side='buy' walks asks, 'sell' walks bids.
    Falls back to last trade price if the book is unavailable."""
    base = "https://api.upbit.com" if venue == "upbit" else "https://api.bithumb.com"
    try:
        units = get(f"{base}/v1/orderbook?markets={market}")[0]["orderbook_units"]
    except Exception:
        return spot_price(venue, market)
    if side == "buy":
        remaining = krw_amount or 0
        spent = got = 0.0
        for u in units:
            level_krw = u["ask_price"] * u["ask_size"]
            take = min(remaining, level_krw)
            spent += take; got += take / u["ask_price"]; remaining -= take
            if remaining <= 0:
                break
        if got > 0:
            return spent / got
    else:
        remaining = qty or 0
        sold = proceeds = 0.0
        for u in units:
            take = min(remaining, u["bid_size"])
            sold += take; proceeds += take * u["bid_price"]; remaining -= take
            if remaining <= 0:
                break
        if sold > 0:
            return proceeds / sold
    return spot_price(venue, market)

def binance_prices():
    data = get("https://data-api.binance.vision/api/v3/ticker/24hr")
    return {d["symbol"]: d for d in data}

def usdt_krw():
    try:
        return float(spot_price("upbit", "KRW-USDT"))
    except Exception:
        return 1450.0

# ---------- valuation ----------
def equity(st, prices=None, fx=None):
    total = st["cash"]
    for p in st["positions"]:
        price = (prices or {}).get((p["venue"], p["market"]))
        if price is None:
            try:
                price = spot_price(p["venue"], p["market"])
            except Exception:
                price = p["entry"]
        total += p["qty"] * price * (1 - FEES[p["venue"]] - SLIP[p["venue"]])
    if st["lev"]:
        lev = st["lev"]
        total += lev_margin_value(st, fx)
    return total

def lev_margin_value(st, fx=None):
    lev = st["lev"]
    if not lev:
        return 0.0
    try:
        px = float(binance_prices()[lev["symbol"]]["lastPrice"])
    except Exception:
        px = lev["entry"]
    direction = 1 if lev["side"] == "long" else -1
    pnl_pct = direction * (px / lev["entry"] - 1) * lev.get("leverage", 5.0)
    value = lev["margin"] * (1 + pnl_pct)
    return max(0.0, value)

# ---------- trading ----------
def buy_spot(st, venue, market, krw_amount, price, reason):
    price = executable_price(venue, market, "buy", krw_amount=krw_amount)
    fill = price * (1 + SLIP[venue])
    fee = krw_amount * FEES[venue]
    qty = (krw_amount - fee) / fill
    st["cash"] -= krw_amount
    st["fees_paid"] += fee
    st["trades"] += 1
    st["positions"].append({"venue": venue, "market": market, "qty": qty,
                            "entry": fill, "peak": fill, "opened_at": now().isoformat(),
                            "half_sold": False, "cost": krw_amount})
    log_event({"type": "buy", "venue": venue, "market": market, "krw": krw_amount,
               "price": fill, "qty": qty, "fee": fee, "reason": reason})

def sell_spot(st, pos, price, fraction, reason):
    venue = pos["venue"]
    price = executable_price(venue, pos["market"], "sell", qty=pos["qty"] * fraction)
    fill = price * (1 - SLIP[venue])
    qty = pos["qty"] * fraction
    gross = qty * fill
    fee = gross * FEES[venue]
    proceeds = gross - fee
    cost_part = pos["cost"] * fraction
    st["cash"] += proceeds
    st["realized_pnl"] += proceeds - cost_part
    st["fees_paid"] += fee
    st["trades"] += 1
    pos["qty"] -= qty
    pos["cost"] -= cost_part
    log_event({"type": "sell", "venue": venue, "market": pos["market"], "krw": proceeds,
               "price": fill, "qty": qty, "fee": fee, "pnl": proceeds - cost_part,
               "fraction": fraction, "reason": reason})
    return proceeds

def scan_candidates():
    """Return ranked momentum candidates across Upbit+Bithumb KRW universes."""
    cands = []
    for venue, fn in (("upbit", upbit_krw_tickers), ("bithumb", bithumb_krw_tickers)):
        try:
            tickers = fn()
        except Exception as e:
            log_event({"type": "data_error", "venue": venue, "error": str(e)})
            continue
        liquid = [t for t in tickers
                  if t["market"].split("-")[1] not in STABLE
                  and t.get("acc_trade_price_24h", 0) >= 2_000_000_000
                  and t["trade_price"] > 0]
        liquid.sort(key=lambda t: t.get("signed_change_rate", 0), reverse=True)
        for t in liquid[:18]:
            try:
                closes, vols = hourly_closes(venue, t["market"], 6)
                time.sleep(0.12)
            except Exception:
                continue
            if len(closes) < 5:
                continue
            r1 = closes[-1] / closes[-2] - 1
            r4 = closes[-1] / closes[-5] - 1
            vol_surge = vols[-1] / (sum(vols[:-1]) / max(1, len(vols) - 1) + 1e-9)
            score = r1 * 2.0 + min(r4, 0.12) * 0.5 + min(vol_surge, 5) * 0.01  # v4: cap extension in ranking
            cands.append({"venue": venue, "market": t["market"], "price": t["trade_price"],
                          "r1": r1, "r4": r4, "vol_surge": vol_surge, "score": score,
                          "change24h": t.get("signed_change_rate", 0)})
    # dedupe same asset: keep best score venue
    best = {}
    for c in cands:
        asset = c["market"].split("-")[1]
        if asset not in best or c["score"] > best[asset]["score"]:
            best[asset] = c
    return sorted(best.values(), key=lambda c: c["score"], reverse=True)

def manage_positions(st):
    prices = {}
    for pos in list(st["positions"]):
        try:
            price = spot_price(pos["venue"], pos["market"])
        except Exception:
            continue
        prices[(pos["venue"], pos["market"])] = price
        pos["peak"] = max(pos["peak"], price)
        ret = price / pos["entry"] - 1
        draw = price / pos["peak"] - 1
        age_h = (now() - datetime.fromisoformat(pos["opened_at"])).total_seconds() / 3600
        reason = None
        if ret <= -0.05:
            reason = "hard_stop_-5%"
        elif age_h >= 12 and ret < 0.01:
            reason = "time_stop_12h_no_follow_through"  # v6: reduce churn
        elif draw <= -0.06 and ret > 0.03:
            reason = "trailing_-6%_from_peak"
        elif age_h >= 36:
            reason = "max_hold_36h"
        if reason:
            sell_spot(st, pos, price, 1.0, reason)
            st["positions"].remove(pos)
            if reason.startswith(("hard_stop", "time_stop")):
                # v4: 45-min cooldown stops immediate replacement churn after a failed entry
                st["cooldown_until"] = (now() + timedelta(minutes=45)).isoformat()
            continue
        if ret >= 0.08 and not pos.get("pyramided") and st["cash"] > 300_000:
            add = min(pos["cost"] * 0.5, st["cash"] * 0.5)
            if add >= 200_000:
                fill = executable_price(pos["venue"], pos["market"], "buy", krw_amount=add) * (1 + SLIP[pos["venue"]])
                fee = add * FEES[pos["venue"]]
                qty = (add - fee) / fill
                pos["entry"] = (pos["entry"] * pos["qty"] + fill * qty) / (pos["qty"] + qty)
                pos["qty"] += qty; pos["cost"] += add
                st["cash"] -= add; st["fees_paid"] += fee; st["trades"] += 1
                pos["pyramided"] = True
                log_event({"type": "buy", "venue": pos["venue"], "market": pos["market"], "krw": add,
                           "price": fill, "qty": qty, "fee": fee, "reason": "pyramid_+8%"})
        if ret >= 0.20 and not pos["half_sold"]:
            sell_spot(st, pos, price, 0.5, "take_profit_half_+20%")
            pos["half_sold"] = True
    return prices

def manage_lev(st, fx):
    lev = st["lev"]
    if not lev:
        return
    try:
        data = binance_prices()
        px = float(data[lev["symbol"]]["lastPrice"])
    except Exception:
        return
    direction = 1 if lev["side"] == "long" else -1
    pnl_pct = direction * (px / lev["entry"] - 1) * lev.get("leverage", 5.0)
    lev["peak_pnl_pct"] = max(lev.get("peak_pnl_pct", pnl_pct), pnl_pct)
    # funding every 8h: 0.01% of notional charged to long (conservative)
    last = datetime.fromisoformat(lev["last_funding"])
    while now() - last >= timedelta(hours=8):
        funding = lev["margin"] * lev.get("leverage", 5.0) * 0.0001
        lev["margin"] -= funding if lev["side"] == "long" else -funding * 0.5
        st["fees_paid"] += funding
        last += timedelta(hours=8)
        log_event({"type": "funding", "symbol": lev["symbol"], "krw": funding})
    lev["last_funding"] = last.isoformat()
    reason = None
    if pnl_pct <= -0.85:
        reason = "liquidation"
    elif pnl_pct <= -0.25:
        reason = "lev_stop_-30%_margin"
    elif lev["peak_pnl_pct"] >= 0.50 and pnl_pct <= lev["peak_pnl_pct"] - 0.25:
        reason = "lev_trailing"
    elif pnl_pct >= 1.50:
        reason = "lev_take_profit_+150%_margin"
    if reason:
        value = max(0.0, lev["margin"] * (1 + pnl_pct)) if reason != "liquidation" else 0.0
        fee = lev["margin"] * lev.get("leverage", 5.0) * FEES["binance"] if value > 0 else 0.0
        st["cash"] += max(0.0, value - fee)
        st["realized_pnl"] += max(0.0, value - fee) - lev["margin"]
        st["fees_paid"] += fee
        st["trades"] += 1
        log_event({"type": "lev_close", "symbol": lev["symbol"], "side": lev["side"],
                   "pnl_pct_margin": pnl_pct, "value": value, "reason": reason})
        st["lev"] = None

def maybe_open_lev(st, eq):
    if st["lev"] or eq <= 0:
        return
    try:
        data = binance_prices()
    except Exception:
        return
    best = None
    for sym in LEV_SYMBOLS:
        d = data.get(sym)
        if not d:
            continue
        chg = float(d["priceChangePercent"]) / 100
        if best is None or abs(chg) > abs(best[1]):
            best = (sym, chg, float(d["lastPrice"]))
    if not best or abs(best[1]) < 0.03:
        return  # need a real trend day
    sym, chg, px = best
    margin = min(eq * 0.35, st["cash"] * 0.50)
    if margin < 100_000:
        return
    fee = margin * LEVERAGE * FEES["binance"]
    st["cash"] -= margin + fee
    st["fees_paid"] += fee
    st["trades"] += 1
    st["lev"] = {"symbol": sym, "side": "long" if chg > 0 else "short",
                 "margin": margin, "entry": px, "peak_pnl_pct": 0.0,
                 "opened_at": now().isoformat(), "last_funding": now().isoformat(),
                 "leverage": LEVERAGE}
    log_event({"type": "lev_open", "symbol": sym, "side": st["lev"]["side"],
               "margin": margin, "entry": px, "change24h": chg, "leverage": LEVERAGE})

def try_arb(st):
    """Cross-venue arbitrage: buy cheap venue ask VWAP, sell expensive venue bid VWAP,
    same quantity, simultaneous. Only when net spread after fees/slippage > 0.3%."""
    try:
        u = {t["market"]: t for t in upbit_krw_tickers()}
        b = {t["market"]: t for t in bithumb_krw_tickers()}
    except Exception:
        return
    best = None
    for m in set(u) & set(b):
        if m.split("-")[1] in STABLE:
            continue
        if min(u[m]["acc_trade_price_24h"], b[m]["acc_trade_price_24h"]) < 2e9:
            continue
        spread = abs(u[m]["trade_price"] / b[m]["trade_price"] - 1)
        if spread > 0.008 and (best is None or spread > best[0]):
            best = (spread, m)
    if not best:
        return
    _, market = best
    size = min(500_000, st["cash"] * 0.5)
    if size < 200_000:
        return
    if u[market]["trade_price"] < b[market]["trade_price"]:
        buy_v, sell_v = "upbit", "bithumb"
    else:
        buy_v, sell_v = "bithumb", "upbit"
    ask = executable_price(buy_v, market, "buy", krw_amount=size) * (1 + SLIP[buy_v])
    qty = size / ask
    bid = executable_price(sell_v, market, "sell", qty=qty) * (1 - SLIP[sell_v])
    fees = size * FEES[buy_v] + qty * bid * FEES[sell_v]
    profit = qty * bid - size - fees
    if profit > size * 0.003:
        st["cash"] += profit
        st["fees_paid"] += fees
        st["realized_pnl"] += profit
        st["trades"] += 2
        log_event({"type": "arb", "market": market, "buy_venue": buy_v, "sell_venue": sell_v,
                   "krw": size, "qty": qty, "ask": ask, "bid": bid, "fee": fees, "profit": profit})


def step(st):
    if st["status"] != "running":
        return report(st)
    fx = usdt_krw()
    prices = manage_positions(st)
    try_arb(st)
    manage_lev(st, fx)
    eq = equity(st, prices, fx)
    # day rollover / daily brake
    today = now().strftime("%Y-%m-%d")
    if st["day"] != today:
        st["day"] = today
        st["day_start_equity"] = eq
    daily_ret = eq / st["day_start_equity"] - 1 if st["day_start_equity"] else 0
    # win / elimination / time checks
    if eq >= TARGET:
        for pos in list(st["positions"]):
            sell_spot(st, pos, spot_price(pos["venue"], pos["market"]), 1.0, "target_2x_reached")
            st["positions"].remove(pos)
        if st["lev"]:
            manage_lev(st, fx)
            if st["lev"]:
                lev = st["lev"]; value = lev_margin_value(st, fx)
                st["cash"] += value; st["lev"] = None
                log_event({"type": "lev_close", "symbol": lev["symbol"], "value": value, "reason": "target_2x_reached"})
        st["status"] = "won"
        log_event({"type": "won", "equity": equity(st, {}, fx)})
    elif eq <= 10_000:
        st["status"] = "eliminated"
        log_event({"type": "eliminated", "equity": eq})
    elif now() >= datetime.fromisoformat(st["ends_at"]):
        st["status"] = "finished"
        log_event({"type": "finished", "equity": eq})
    else:
        # entries
        held = {p["market"].split("-")[1] for p in st["positions"]}
        spot_budget = eq * 0.35
        spot_value = sum(p["qty"] * prices.get((p["venue"], p["market"]), p["entry"]) for p in st["positions"])
        cooldown = st.get("cooldown_until")
        in_cooldown = bool(cooldown) and now() < datetime.fromisoformat(cooldown)
        if daily_ret > -0.10 and not in_cooldown and len(st["positions"]) < 2 and spot_value < spot_budget:
            for c in scan_candidates():
                asset = c["market"].split("-")[1]
                if asset in held or len(st["positions"]) >= 2:
                    continue
                if (c["r1"] < -0.02 or c["r1"] > 0.02 or c["r4"] < 0.03 or c["r4"] > 0.15
                        or c["vol_surge"] < 1.2 or c.get("change24h", 0) > 0.30):  # v5 pullback entry
                    continue  # require live momentum, not just 24h change
                slots = 2 - len(st["positions"])
                amount = min((spot_budget - spot_value) * (0.55 if len(st["positions"]) == 0 else 1.0 / slots), st["cash"] * 0.55)
                if amount < 200_000:
                    break
                buy_spot(st, c["venue"], c["market"], amount, c["price"],
                         f"pullback r1={c['r1']:.3f} r4={c['r4']:.3f} volx={c['vol_surge']:.1f}")
                held.add(asset)
                spot_value += amount
        if daily_ret > -0.15:
            maybe_open_lev(st, eq)
    eq = equity(st, prices, fx)
    st["history"].append({"ts": now().isoformat(), "equity": eq})
    st["history"] = st["history"][-3000:]
    save_state(st)
    return report(st, eq)

def report(st, eq=None):
    if eq is None:
        eq = equity(st)
    holdings = []
    for p in st["positions"]:
        try:
            price = spot_price(p["venue"], p["market"])
        except Exception:
            price = p["entry"]
        value = p["qty"] * price
        holdings.append({"venue": p["venue"], "market": p["market"], "value": value,
                         "weight_pct": value / eq * 100 if eq else 0,
                         "return_pct": (price / p["entry"] - 1) * 100})
    lev = None
    if st["lev"]:
        value = lev_margin_value(st)
        lev = {"symbol": st["lev"]["symbol"], "side": st["lev"]["side"],
               "leverage": st["lev"].get("leverage", 5.0), "margin_value": value,
               "weight_pct": value / eq * 100 if eq else 0}
    return {"agent": st["agent"], "status": st["status"], "ts": now().isoformat(),
            "started_at": st["started_at"], "ends_at": st["ends_at"],
            "equity": eq, "cash": st["cash"],
            "cum_return_pct": (eq / st["start_capital"] - 1) * 100,
            "holdings": holdings, "lev": lev, "trades": st["trades"],
            "realized_pnl": st["realized_pnl"], "fees_paid": st["fees_paid"]}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--interval", type=int, default=300)
    args = ap.parse_args()
    st = load_state()
    if args.report:
        print(json.dumps(report(st), ensure_ascii=False, indent=1))
        return
    lock = open(os.path.join(HERE, ".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another runner holds the lock; exiting", file=sys.stderr)
        return
    while True:
        try:
            st = load_state()
            rep = step(st)
            print(json.dumps(rep, ensure_ascii=False), flush=True)
            if st["status"] != "running":
                break
        except Exception as e:
            log_event({"type": "error", "error": str(e)})
            print(f"error: {e}", file=sys.stderr, flush=True)
        if args.once:
            break
        time.sleep(args.interval)

if __name__ == "__main__":
    main()
