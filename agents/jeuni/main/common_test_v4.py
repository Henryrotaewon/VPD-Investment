import json, subprocess, hashlib
raw=subprocess.check_output(["curl","-sL","https://raw.githubusercontent.com/Henryrotaewon/MAGI-Microstructure/6134ca1a09cdd4ad012cd43dadd35d7d4efb3b63/chatgpt_aurora/main_round/common_fixture_v4_lean.json"])
d=json.loads(raw); out={"sha256":hashlib.sha256(raw).hexdigest(),"cases":[]}
for c in d["delta_cases"]:
    if c["op"]=="fee_table":
        out["cases"].append({"id":c["id"],"rows":{r["venue"]:float(c["notional"])*float(r["official_rate"])+float(c["notional"])*float(c["extra_rate"]) for r in c["rows"]}})
    elif c["op"]=="transfer":
        qty=float(c["qty"]); fee=float(c["unavailable_usdt_fee"])/float(c["asset_usdt_price"])
        locked=qty-fee; sell_gross=locked*float(c["sell_price_krw"])
        buy_cost=qty*float(c["buy_price_krw"]); buy_fee=buy_cost*0.001
        source_cash=5000000-buy_cost-buy_fee
        sell_cost=sell_gross*0.0009
        final=source_cash+sell_gross-sell_cost
        out["cases"].append({"id":c["id"],"fee_asset":fee,"locked":locked,"sell_gross":sell_gross,
                             "computed_final_cash_krw":final,
                             "expected_final_cash_krw":float(c["expected_final_cash_krw"])})
    elif c["op"]=="margin":
        notional=float(c["mark"])*float(c["qty"])
        out["cases"].append({"id":c["id"],"notional":notional,"fallback":notional*float(c["fallback_rate"]),
                             "official":notional*float(c["official_mmr"])})
    elif c["op"]=="fx_selection":
        scenes=[]; amt=float(c["settlement_amount_usdt"])
        for sc in c["scenarios"]:
            avail={}
            for st in sc["steps"]:
                for o,r in zip(st["offsets"],st["rates"]):
                    if sc["mode"]=="execution" and o>=0 and st["receive_s"]>60: continue
                    avail[o]=float(r)
            if sc["mode"]=="execution":
                sel,off,rate=("original",0,avail[0]) if 0 in avail else ("prior_upbit",max(k for k in avail if k<0),avail[max(k for k in avail if k<0)])
            else:
                if 0 in avail: sel,off,rate="original",0,avail[0]
                elif any(1<=k<=5 for k in avail):
                    off=min(k for k in avail if 1<=k<=5); sel,rate="successor",avail[off]
                else:
                    off=max(k for k in avail if k<0); sel,rate="prior_upbit",avail[off]
            last=[s for s in sc["steps"] if s.get("expected_krw")][-1]
            scenes.append({"name":sc["name"],"computed_selection":sel,"computed_offset":off,
                           "computed_krw":amt*rate,"expected_selection":last["expected_selection"],
                           "expected_offset":last["expected_offset"],"expected_krw":float(last["expected_krw"])})
        out["cases"].append({"id":c["id"],"scenes":scenes})
    elif c["op"]=="mdd":
        def mdd(n):
            peak=n[0]; w=0
            for x in n: peak=max(peak,x); w=max(w,(peak-x)/peak*100)
            return w
        comps=c["rank_case"]["competitors"]
        res={}
        for comp in comps:
            navs=[5000000.0]
            if comp["hourly_overrides"]: navs.append(float(list(comp["hourly_overrides"].values())[0]))
            navs += [float(comp["daily_nav"]), float(comp["end_nav"])]
            res[comp["name"]]=mdd(navs)
        order=sorted(res, key=lambda n:(res[n], n))
        # rank: smaller MDD first within 1%p return diff; here returns A +0.8% B 0% diff<1 so MDD decides
        pend=[float(o["nav_krw"]) for o in c["pending_case"]["observations"]]
        out["cases"].append({"id":c["id"],"mdd_pct":res,"computed_order":order,
                             "expected_order":c["rank_case"]["expected_order"],
                             "pending_computed_mdd_pct":mdd(pend),
                             "pending_expected_mdd_pct":float(c["pending_case"]["expected_mdd_pct"])})
print(json.dumps(out,indent=2,ensure_ascii=False))
open("common_test_v4_result.json","w").write(json.dumps(out,indent=2,ensure_ascii=False))
