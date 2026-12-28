#!/usr/bin/env python3
"""Cross-check: recompute cash/positions from ledger.jsonl and compare to state.json.
Anyone can run this to verify 즈니's reported numbers. Exit 1 on mismatch."""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
st = json.load(open(os.path.join(HERE, "state.json"), encoding="utf-8"))
cash = st["start_capital"]
spot = {}
lev_margin = 0.0
lev_leverage = 5.0
fees = 0.0
events = [json.loads(l) for l in open(os.path.join(HERE, "ledger.jsonl"), encoding="utf-8")]
voided = set()
for ev in events:
    if ev["type"] == "correction":
        voided.update(ev.get("void_ts", []))
for ev in events:
    if ev.get("ts") in voided:
        continue
    t = ev["type"]
    if t == "buy":
        cash -= ev["krw"]; fees += ev["fee"]
        spot[ev["market"]] = spot.get(ev["market"], 0) + ev["qty"]
    elif t == "sell":
        cash += ev["krw"]; fees += ev["fee"]
        spot[ev["market"]] = spot.get(ev["market"], 0) - ev["qty"]
    elif t == "lev_open":
        # margin + opening fee (margin*lev*0.05%) left cash
        fee = ev["margin"] * ev.get("leverage", 5) * 0.0005  # v4: 8x opens must audit correctly
        cash -= ev["margin"] + fee; fees += fee; lev_margin = ev["margin"]
        lev_leverage = ev.get("leverage", 5)
    elif t == "arb":
        cash += ev["profit"]; fees += ev["fee"]
    elif t == "transfer_fee":  # v10 rebalancing withdrawal/transfer fee
        cash -= ev["fee"]; fees += ev["fee"]
    elif t == "funding":
        lev_margin -= ev["krw"]; fees += ev["krw"]
    elif t == "lev_close":
        # agent deducts the closing fee (margin*lev*0.05%) from the payout;
        # older events did not record it, so reconstruct margin from value/pnl
        fee = ev.get("fee")
        if fee is None and ev.get("pnl_pct_margin") is not None and ev.get("value"):
            margin_at_close = ev["value"] / (1 + ev["pnl_pct_margin"])
            fee = margin_at_close * lev_leverage * 0.0005
        fee = fee or 0.0
        cash += ev.get("value", 0) - fee; fees += fee; lev_margin = 0.0
ok = True
def check(name, a, b, tol=1.0):
    global ok
    good = abs(a - b) <= tol
    ok = ok and good
    print(f"{'OK ' if good else 'FAIL'} {name}: ledger={a:,.2f} state={b:,.2f}")
check("cash", cash, st["cash"])
for p in st["positions"]:
    check(f"qty {p['market']}", spot.get(p["market"], 0), p["qty"], tol=1e-6)
if st["lev"]:
    check("lev margin", lev_margin, st["lev"]["margin"])
print("fees ledger sum:", f"{fees:,.2f}", "state fees_paid:", f"{st['fees_paid']:,.2f}")
print("AUDIT", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
