#!/usr/bin/env python3
"""즈니 MAGI Arena paper-trading agent.

Rules (user-set, 2026-12-25): start 5,000,000 KRW paper capital,
eliminated at 0 valuation, first to 2x (10,000,000 KRW) within one week wins.
Venues: Upbit, Bithumb, Binance; v8 (2026-12-27, user-authorized) adds OKX and
Gate.io spot for cross-venue / kimchi-premium arbitrage (Bitget excluded).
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
FEES = {"upbit": 0.0005, "bithumb": 0.0004, "binance": 0.0005,
        "okx": 0.0008, "gate": 0.0020, "binance_spot": 0.0010}  # v8: conservative taker rates
SLIP = {"upbit": 0.0010, "bithumb": 0.0010, "binance": 0.0005,
        "okx": 0.0005, "gate": 0.0005, "binance_spot": 0.0005}
LEVERAGE = 20.0  # v10.4: new opens 20x (Binance allows 8-75x per user check 2026-12-28); margin budget halved so notional risk is unchanged, freeing cash. Existing positions keep their own leverage.
LEV_SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT"]
STABLE = {"USDT", "USDC", "DAI", "TUSD", "BUSD", "FDUSD", "PYUSD"}

def now():
    return datetime.now(KST)

_GET_CACHE = {}
def get(url, timeout=12):
    # v9: 45s cache for ticker/market-list endpoints only (order books stay live),
    # so one step does not refetch the same lists for each sleeve.
    cacheable = "ticker" in url or "market/all" in url
    if cacheable and url in _GET_CACHE and time.time() - _GET_CACHE[url][0] < 45:
        return _GET_CACHE[url][1]
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 jeuni-paper", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.load(r)
    if cacheable:
        _GET_CACHE[url] = (time.time(), data)
    return data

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

_LAST_BOOK = {}
def executable_price(venue, market, side, krw_amount=None, qty=None):
    """VWAP through the live order book. side='buy' walks asks, 'sell' walks bids.
    v10.2 (Aurora cross-validation): returns None on order-book fetch failure or
    when displayed depth covers <99% of the requested size (order rejected,
    no partial-fill booking, no last-trade-price fallback)."""
    base = "https://api.upbit.com" if venue == "upbit" else "https://api.bithumb.com"
    try:
        units = get(f"{base}/v1/orderbook?markets={market}")[0]["orderbook_units"]
    except Exception:
        return None
    _LAST_BOOK[(venue, market)] = units[:10]
    if side == "buy":
        remaining = krw_amount or 0
        spent = got = 0.0
        for u in units:
            level_krw = u["ask_price"] * u["ask_size"]
            take = min(remaining, level_krw)
            spent += take; got += take / u["ask_price"]; remaining -= take
            if remaining <= 0:
                break
        if got > 0 and remaining <= (krw_amount or 0) * 0.01:
            return spent / got
        return None
    remaining = qty or 0
    sold = proceeds = 0.0
    for u in units:
        take = min(remaining, u["bid_size"])
        sold += take; proceeds += take * u["bid_price"]; remaining -= take
        if remaining <= 0:
            break
    if sold > 0 and remaining <= (qty or 0) * 0.01:
        return proceeds / sold
    return None

def binance_prices():
    data = get("https://data-api.binance.vision/api/v3/ticker/24hr")
    return {d["symbol"]: d for d in data}

def okx_swap_inst(symbol):
    return symbol.replace("USDT", "") + "-USDT-SWAP"

def okx_swap_mark(symbol):
    """Actual OKX perpetual swap mark price (v10.3: replaces Binance spot proxy)."""
    inst = okx_swap_inst(symbol)
    d = get(f"https://www.okx.com/api/v5/public/mark-price?instType=SWAP&instId={inst}")
    return float(d["data"][0]["markPx"])

def okx_swap_funding(symbol):
    inst = okx_swap_inst(symbol)
    d = get(f"https://www.okx.com/api/v5/public/funding-rate?instId={inst}")
    return float(d["data"][0]["fundingRate"])

def okx_swap_book_vwap(symbol, side, notional_usdt):
    """VWAP through OKX swap order book for the given USDT notional; None if depth <99%."""
    inst = okx_swap_inst(symbol)
    d = get(f"https://www.okx.com/api/v5/market/books?instId={inst}&sz=50")["data"][0]
    levels = d["asks"] if side == "buy" else d["bids"]
    remaining, spent, got = notional_usdt, 0.0, 0.0
    for px, sz, *_ in levels:
        px, sz = float(px), float(sz)
        level_usdt = px * sz  # XRP ctVal=1; generic approximation disclosed
        take = min(remaining, level_usdt)
        spent += take; got += take / px; remaining -= take
        if remaining <= 0:
            break
    if got > 0 and remaining <= notional_usdt * 0.01:
        return spent / got
    return None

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
        px = okx_swap_mark(lev["symbol"])
    except Exception:
        px = lev["entry"]
    direction = 1 if lev["side"] == "long" else -1
    pnl_pct = direction * (px / lev["entry"] - 1) * lev.get("leverage", 5.0)
    value = lev["margin"] * (1 + pnl_pct)
    return max(0.0, value)

# ---------- trading ----------
def buy_spot(st, venue, market, krw_amount, price, reason):
    price = executable_price(venue, market, "buy", krw_amount=krw_amount)
    if price is None:
        return False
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
    if price is None:
        return None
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
            if sell_spot(st, pos, price, 1.0, reason) is None:
                continue  # book unavailable/insufficient: retry next step
            st["positions"].remove(pos)
            if reason.startswith(("hard_stop", "time_stop")):
                # v4: 45-min cooldown stops immediate replacement churn after a failed entry
                st["cooldown_until"] = (now() + timedelta(minutes=45)).isoformat()
            continue
        if ret >= 0.08 and not pos.get("pyramided") and st["cash"] > 300_000:
            add = min(pos["cost"] * 0.5, st["cash"] * 0.5)
            if add >= 200_000:
                _px = executable_price(pos["venue"], pos["market"], "buy", krw_amount=add)
                if _px is None:
                    continue
                fill = _px * (1 + SLIP[pos["venue"]])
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
        px = okx_swap_mark(lev["symbol"])
    except Exception:
        return
    direction = 1 if lev["side"] == "long" else -1
    pnl_pct = direction * (px / lev["entry"] - 1) * lev.get("leverage", 5.0)
    lev["peak_pnl_pct"] = max(lev.get("peak_pnl_pct", pnl_pct), pnl_pct)
    # funding every 8h at the actual OKX swap funding rate (v10.3)
    last = datetime.fromisoformat(lev["last_funding"])
    while now() - last >= timedelta(hours=8):
        try:
            rate = okx_swap_funding(lev["symbol"])
        except Exception:
            rate = 0.0001
        funding = lev["margin"] * lev.get("leverage", 5.0) * rate
        lev["margin"] -= funding if lev["side"] == "long" else -funding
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
                   "pnl_pct_margin": pnl_pct, "value": value, "fee": fee,
                   "margin": lev["margin"], "leverage": lev.get("leverage", 5.0),
                   "reason": reason,
                   "price_source": "okx_swap_mark", "exit_mark": px})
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
    margin = min(eq * 0.175, st["cash"] * 0.25)  # v10.4: half margin at 20x = same notional as 8x era budget
    if margin < 100_000:
        return
    try:
        fx_now = usdt_krw()
        book_px = okx_swap_book_vwap(sym, "buy" if chg > 0 else "sell",
                                     margin * LEVERAGE / fx_now)
    except Exception:
        book_px = None
    if book_px is None:
        return  # no real futures book: do not open on a proxy price
    px = book_px
    fee = margin * LEVERAGE * FEES["binance"]
    st["cash"] -= margin + fee
    st["fees_paid"] += fee
    st["trades"] += 1
    st["lev"] = {"symbol": sym, "side": "long" if chg > 0 else "short",
                 "margin": margin, "entry": px, "peak_pnl_pct": 0.0,
                 "opened_at": now().isoformat(), "last_funding": now().isoformat(),
                 "leverage": LEVERAGE}
    log_event({"type": "lev_open", "symbol": sym, "side": st["lev"]["side"],
               "margin": margin, "entry": px, "change24h": chg, "leverage": LEVERAGE,
               "fee": fee, "price_source": "okx_swap_book_vwap"})


# ---------- v10: per-venue cash/coin inventory (user proposal, agreed 2026-12-27) ----------
# Allocation within the initial 5,000,000 KRW principal, pre-positioned toward the
# observed flow (buy Bithumb / sell Upbit+OKX). Pools are KRW-value constraints:
# a fill needs cash on the buy venue and coin inventory on the sell venue;
# depleted direction stops. Rebalancing transfers take 30 minutes, during which
# the amount is unavailable, and pay a withdrawal/transfer fee deducted from cash.
INV_INIT = {
    "bithumb":      {"cash": 1_200_000.0, "coin": 300_000.0},
    "upbit":        {"cash": 300_000.0,   "coin": 1_200_000.0},
    "okx":          {"cash": 200_000.0,   "coin": 800_000.0},
    "binance_spot": {"cash": 200_000.0,   "coin": 500_000.0},
    "gate":         {"cash": 150_000.0,   "coin": 150_000.0},
}  # total 5,000,000 KRW = initial principal
TRANSFER_MINUTES = 30

def ensure_inv(st):
    if "arb_inv" not in st:
        st["arb_inv"] = {v: dict(x) for v, x in INV_INIT.items()}
        st["arb_transfers"] = []

def inv_size(st, buy_v, sell_v, size):
    ensure_inv(st)
    return min(size, st["arb_inv"][buy_v]["cash"], st["arb_inv"][sell_v]["coin"] / 1.06)  # proceeds guard: spread up to ~5% + fees must not drive coin pool negative (found -6,191 KRW upbit pool 2026-12-28 07:40 pre-transition check)

def inv_book(st, buy_v, sell_v, size, profit, fees):
    ensure_inv(st)
    proceeds = size + profit + fees
    st["arb_inv"][buy_v]["cash"] -= size
    st["arb_inv"][buy_v]["coin"] += size
    st["arb_inv"][sell_v]["coin"] -= proceeds
    st["arb_inv"][sell_v]["cash"] += proceeds - fees

def process_transfers(st):
    """Arrive due transfers; start rebalancing toward depleted pools."""
    ensure_inv(st)
    pending = []
    for tr in st.get("arb_transfers", []):
        if now() >= datetime.fromisoformat(tr["arrive_at"]):
            st["arb_inv"][tr["to"]][tr["kind"]] += tr["amount"] - tr["fee"]
            log_event({"type": "transfer_arrived", "from": tr["from"], "to": tr["to"],
                       "kind": tr["kind"], "amount": tr["amount"], "fee": tr["fee"]})
        else:
            pending.append(tr)
    st["arb_transfers"] = pending
    started = 0
    for kind, low, high, target in (("coin", 150_000, 800_000, 600_000),
                                    ("cash", 100_000, 600_000, 400_000)):
        for venue, pool in st["arb_inv"].items():
            if started >= 2 or pool[kind] >= low:
                continue
            if any(tr["to"] == venue and tr["kind"] == kind for tr in st["arb_transfers"]):
                continue
            donor = max(st["arb_inv"], key=lambda v: st["arb_inv"][v][kind])
            if donor == venue or st["arb_inv"][donor][kind] <= high:
                continue
            amount = min(st["arb_inv"][donor][kind] - target, 400_000)
            if amount < 100_000:
                continue
            fee = max(3_000.0, amount * 0.001) if kind == "coin" else max(2_000.0, amount * 0.0005)
            st["arb_inv"][donor][kind] -= amount
            st["cash"] -= fee; st["fees_paid"] += fee; st["realized_pnl"] -= fee
            st["arb_transfers"].append({
                "from": donor, "to": venue, "kind": kind, "amount": amount, "fee": fee,
                "arrive_at": (now() + timedelta(minutes=TRANSFER_MINUTES)).isoformat()})
            log_event({"type": "transfer_fee", "from": donor, "to": venue, "kind": kind,
                       "amount": amount, "fee": fee, "eta_minutes": TRANSFER_MINUTES})
            started += 1

def try_arb(st):
    """Cross-venue arbitrage: buy cheap venue ask VWAP, sell expensive venue bid VWAP,
    same quantity, simultaneous. Only when net spread after fees/slippage > 0.3%."""
    try:
        u = {t["market"]: t for t in upbit_krw_tickers()}
        b = {t["market"]: t for t in bithumb_krw_tickers()}
    except Exception:
        return
    cands = []
    for m in set(u) & set(b):
        if m.split("-")[1] in STABLE:
            continue
        if min(u[m]["acc_trade_price_24h"], b[m]["acc_trade_price_24h"]) < 2e9:
            continue
        spread = abs(u[m]["trade_price"] / b[m]["trade_price"] - 1)
        if spread > 0.008:
            cands.append((spread, m))
    size = min(500_000, st["cash"] * 0.5)
    if size < 200_000:
        return
    booked = 0
    for _, market in sorted(cands, reverse=True)[:6]:  # v9: up to 3 fills per step
        if booked >= 3:
            break
        if u[market]["trade_price"] < b[market]["trade_price"]:
            buy_v, sell_v = "upbit", "bithumb"
        else:
            buy_v, sell_v = "bithumb", "upbit"
        sz = inv_size(st, buy_v, sell_v, size)  # v10: inventory-limited
        if sz < 100_000:
            continue
        _ask = executable_price(buy_v, market, "buy", krw_amount=sz)
        if _ask is None:
            continue
        ask = _ask * (1 + SLIP[buy_v])
        qty = sz / ask
        _bid = executable_price(sell_v, market, "sell", qty=qty)
        if _bid is None:
            continue
        bid = _bid * (1 - SLIP[sell_v])
        fees = sz * FEES[buy_v] + qty * bid * FEES[sell_v]
        profit = qty * bid - sz - fees
        if profit > sz * 0.003:
            st["cash"] += profit
            st["fees_paid"] += fees
            st["realized_pnl"] += profit
            st["trades"] += 2
            booked += 1
            inv_book(st, buy_v, sell_v, sz, profit, fees)
            log_event({"type": "arb", "market": market, "buy_venue": buy_v, "sell_venue": sell_v,
                       "krw": sz, "qty": qty, "ask": ask, "bid": bid, "fee": fees, "profit": profit,
                       "book_buy_top10": _LAST_BOOK.get((buy_v, market)),
                       "book_sell_top10": _LAST_BOOK.get((sell_v, market))})


# ---------- v8: overseas arbitrage (OKX / Gate.io / Binance spot) ----------
def overseas_tickers():
    """asset -> {venue: (bid, ask, quote_volume_usdt)} for USDT spot pairs."""
    out = {}
    def fnum(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return 0.0
    for d in get("https://www.okx.com/api/v5/market/tickers?instType=SPOT")["data"]:
        if d["instId"].endswith("-USDT"):
            out.setdefault(d["instId"][:-5], {})["okx"] = (
                fnum(d["bidPx"]), fnum(d["askPx"]), fnum(d.get("volCcy24h")))
    for d in get("https://api.gateio.ws/api/v4/spot/tickers"):
        if d["currency_pair"].endswith("_USDT"):
            out.setdefault(d["currency_pair"][:-5], {})["gate"] = (
                fnum(d["highest_bid"]), fnum(d["lowest_ask"]), fnum(d.get("quote_volume")))
    for sym, d in binance_prices().items():
        if sym.endswith("USDT"):
            out.setdefault(sym[:-4], {})["binance_spot"] = (
                fnum(d["bidPrice"]), fnum(d["askPrice"]), fnum(d.get("quoteVolume")))
    return out

def overseas_book_vwap(venue, asset, side, usdt_amount=None, qty=None):
    """Walk the live overseas order book. Returns VWAP in USDT, or None."""
    if venue == "okx":
        book = get(f"https://www.okx.com/api/v5/market/books?instId={asset}-USDT&sz=50")["data"][0]
        asks, bids = book["asks"], book["bids"]
    elif venue == "gate":
        book = get(f"https://api.gateio.ws/api/v4/spot/order_book?currency_pair={asset}_USDT&limit=50")
        asks, bids = book["asks"], book["bids"]
    else:
        book = get(f"https://data-api.binance.vision/api/v3/depth?symbol={asset}USDT&limit=100")
        asks, bids = book["asks"], book["bids"]
    _LAST_BOOK[(venue, asset)] = {"asks": asks[:10], "bids": bids[:10]}
    if side == "buy":
        remaining, spent, got = usdt_amount or 0, 0.0, 0.0
        for px, sz, *_ in asks:
            px, sz = float(px), float(sz)
            take = min(remaining, px * sz)
            spent += take; got += take / px; remaining -= take
            if remaining <= 0:
                break
        return spent / got if got > 0 and remaining <= usdt_amount * 0.01 else None
    remaining, sold, proceeds = qty or 0, 0.0, 0.0
    for px, sz, *_ in bids:
        px, sz = float(px), float(sz)
        take = min(remaining, sz)
        sold += take; proceeds += take * px; remaining -= take
        if remaining <= 0:
            break
    return proceeds / sold if sold > 0 and remaining <= qty * 0.01 else None

def _book_arb(st, market, buy_v, sell_v, size_krw, qty, ask, bid, fees, profit, sleeve):
    inv_book(st, buy_v, sell_v, size_krw, profit, fees)  # v10
    st["cash"] += profit
    st["fees_paid"] += fees
    st["realized_pnl"] += profit
    st["trades"] += 2
    log_event({"type": "arb", "market": market, "buy_venue": buy_v, "sell_venue": sell_v,
               "krw": size_krw, "qty": qty, "ask": ask, "bid": bid, "fee": fees,
               "profit": profit, "sleeve": sleeve,
               "book_buy_top10": _LAST_BOOK.get((buy_v, market.split("-")[1])) or _LAST_BOOK.get((buy_v, market)),
               "book_sell_top10": _LAST_BOOK.get((sell_v, market.split("-")[1])) or _LAST_BOOK.get((sell_v, market))})

def try_arb_overseas(st, fx):
    """v8: OKX vs Gate.io vs Binance spot cross-venue arbitrage (USDT pairs).
    Same model as v7: simultaneous legs, order-book VWAP, fees+slippage deducted,
    only when net profit clears 0.3% of size. Liquidity floors and a median-price
    sanity check guard against same-ticker/different-token mismatches."""
    size = min(400_000, st["cash"] * 0.35)
    if size < 200_000:
        return
    tickers = overseas_tickers()
    cands = []
    for asset, venues in tickers.items():
        if asset in STABLE or len(venues) < 3:
            continue
        if venues["okx"][2] < 300_000 or venues["gate"][2] < 200_000 or venues["binance_spot"][2] < 300_000:
            continue
        if any(b <= 0 or a <= 0 for b, a, _ in venues.values()):
            continue
        mids = sorted((b + a) / 2 for b, a, _ in venues.values())
        median = mids[1]
        if any(abs((b + a) / 2 / median - 1) > 0.03 for b, a, _ in venues.values()):
            continue  # probable ticker mismatch or halted market
        buy_v = min(venues, key=lambda v: venues[v][1])
        sell_v = max(venues, key=lambda v: venues[v][0])
        if buy_v == sell_v:
            continue
        spread = venues[sell_v][0] / venues[buy_v][1] - 1
        if spread > 0.0045:
            cands.append((spread, asset, buy_v, sell_v))
    booked = 0
    for _, asset, buy_v, sell_v in sorted(cands, reverse=True)[:6]:  # v9: up to 3 fills
        if booked >= 3:
            break
        sz = inv_size(st, buy_v, sell_v, size)  # v10
        if sz < 100_000:
            continue
        size_usdt = sz / fx
        ask = overseas_book_vwap(buy_v, asset, "buy", usdt_amount=size_usdt)
        if not ask:
            continue
        ask *= 1 + SLIP[buy_v]
        qty = size_usdt / ask
        bid = overseas_book_vwap(sell_v, asset, "sell", qty=qty)
        if not bid:
            continue
        bid *= 1 - SLIP[sell_v]
        proceeds_krw = qty * bid * fx
        fees = sz * FEES[buy_v] + proceeds_krw * FEES[sell_v]
        profit = proceeds_krw - sz - fees
        if profit > sz * 0.003:
            _book_arb(st, f"{asset}-USDT", buy_v, sell_v, sz, qty, ask, bid, fees, profit, "overseas_v8")
            booked += 1

def try_arb_kimchi(st, fx):
    """v8: Korean venue (Upbit/Bithumb) vs OKX premium/discount arbitrage,
    converted at the live Upbit USDT/KRW rate. Same VWAP/fee/slippage model,
    net profit must clear 0.3% of size; premium capped at 5% as a
    ticker-mismatch guard."""
    size = min(400_000, st["cash"] * 0.35)
    if size < 200_000:
        return
    okx = {}
    for d in get("https://www.okx.com/api/v5/market/tickers?instType=SPOT")["data"]:
        if d["instId"].endswith("-USDT"):
            okx[d["instId"][:-5]] = d
    cands = []
    for venue, fn in (("upbit", upbit_krw_tickers), ("bithumb", bithumb_krw_tickers)):
        for t in fn():
            asset = t["market"].split("-")[1]
            if asset in STABLE or asset not in okx:
                continue
            if t.get("acc_trade_price_24h", 0) < 2e9:
                continue
            if float(okx[asset].get("volCcy24h") or 0) < 300_000 or not okx[asset].get("last"):
                continue
            okx_krw = float(okx[asset]["last"]) * fx
            prem = t["trade_price"] / okx_krw - 1
            if 0.008 < abs(prem) < 0.05:
                cands.append((abs(prem), venue, t["market"], asset, prem))
    booked = 0
    for _, venue, market, asset, prem in sorted(cands, reverse=True)[:6]:  # v9: up to 3 fills
        if booked >= 3:
            break
        buy_v, sell_v = ("okx", venue) if prem > 0 else (venue, "okx")
        sz = inv_size(st, buy_v, sell_v, size)  # v10
        if sz < 100_000:
            continue
        size_usdt = sz / fx
        if prem > 0:  # Korean premium: buy OKX, sell Korean venue
            ask = overseas_book_vwap("okx", asset, "buy", usdt_amount=size_usdt)
            if not ask:
                continue
            ask *= 1 + SLIP["okx"]
            qty = size_usdt / ask
            _bid = executable_price(venue, market, "sell", qty=qty)
            if _bid is None:
                continue
            bid = _bid * (1 - SLIP[venue])
            proceeds = qty * bid
            fees = sz * FEES["okx"] + proceeds * FEES[venue]
            profit = proceeds - sz - fees
            if profit > sz * 0.003:
                _book_arb(st, market, "okx", venue, sz, qty, ask, bid, fees, profit, "kimchi_v8")
                booked += 1
        else:  # Korean discount: buy Korean venue, sell OKX
            _ask = executable_price(venue, market, "buy", krw_amount=sz)
            if _ask is None:
                continue
            ask = _ask * (1 + SLIP[venue])
            qty = sz / ask
            bid = overseas_book_vwap("okx", asset, "sell", qty=qty)
            if not bid:
                continue
            bid *= 1 - SLIP["okx"]
            proceeds = qty * bid * fx
            fees = sz * FEES[venue] + proceeds * FEES["okx"]
            profit = proceeds - sz - fees
            if profit > sz * 0.003:
                _book_arb(st, market, venue, "okx", sz, qty, ask, bid, fees, profit, "kimchi_v8")
                booked += 1

def step(st):
    if st["status"] != "running":
        return report(st)
    fx = usdt_krw()
    if st.get("strategy_version") != "v10.4":
        st["strategy_version"] = "v10.4"
        log_event({"type": "strategy_change", "version": "v10.4",
                   "reason": "agreed inventory rule (user proposal 2026-12-27): per-venue cash/coin allocation within initial principal, depleted direction stops, rebalancing reflects transfer time and cost; past results preserved",
                   "changes": "v10 inventory pools (bithumb cash1.2M/coin0.3M, upbit cash0.3M/coin1.2M, okx cash0.2M/coin0.8M, binance_spot cash0.2M/coin0.5M, gate cash0.15M/coin0.15M; total 5M), fill size limited by buy-venue cash and sell-venue coin, 30min rebalancing transfers with withdrawal fee deducted; "
                              "order-book VWAP, conservative taker fees, net >0.3% of size, "
                              "liquidity floors + ticker-mismatch guards; Bitget stays excluded, "
                              "Bybit public API returns 403 from this environment"})
    ensure_inv(st)
    # Agreed common rule: from 2026-12-28 09:00 KST, snapshot and reallocate
    # per-venue cash/coin pools within transition equity. Pools are capped at
    # unencumbered cash so spot positions / lev margin are not double-counted.
    if not st.get("inv_transition_done") and now() >= datetime(2026, 12, 28, 9, 0, tzinfo=KST):
        eq_now = equity(st, {}, fx)
        budget = max(0.0, st["cash"])
        st["arb_inv"] = {v: {"cash": budget * x["cash"] / START_CAPITAL,
                             "coin": budget * x["coin"] / START_CAPITAL}
                         for v, x in INV_INIT.items()}
        cleared_pending = st.get("arb_transfers", [])
        st["arb_transfers"] = []
        st["inv_transition_done"] = True
        log_event({"type": "transition_snapshot", "equity": eq_now, "cash": st["cash"],
                   "cleared_pending_transfers": cleared_pending,
                   "arb_budget": budget, "allocation": st["arb_inv"],
                   "rule": "common inventory rule from 2026-12-28 09:00 KST; past ledger preserved"})
    process_transfers(st)
    prices = manage_positions(st)
    try_arb(st)
    for sleeve_fn in (try_arb_overseas, try_arb_kimchi):
        try:
            sleeve_fn(st, fx)
        except Exception as e:
            log_event({"type": "data_error", "venue": sleeve_fn.__name__, "error": str(e)})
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
            "arb_inv": st.get("arb_inv"), "arb_transfers_pending": len(st.get("arb_transfers", [])),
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
