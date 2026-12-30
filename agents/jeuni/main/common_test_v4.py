import json, subprocess, hashlib
raw=subprocess.check_output(["curl","-sL","https://raw.githubusercontent.com/Henryrotaewon/MAGI-Microstructure/6134ca1a09cdd4ad012cd43dadd35d7d4efb3b63/chatgpt_aurora/main_round/common_fixture_v4_lean.json"])
d=json.loads(raw); out={"sha256":hashlib.sha256(raw).hexdigest(),"cases":[]}
for c in d["delta_cases"]:
    if c["op"]=="fee_table":
        out["cases"].append({"id":c["id"],"rows":{r["venue"]:float(c["notional"])*float(r["official_rate"])+float(c["notional"])*float(c["extra_rate"]) for r in c["rows"]}})
    elif c["op"]=="transfer":
        qty=float(c["qty"]); fee=float(c["unavailable_usdt_fee"])/float(c["asset_usdt_price"])
        locked=qty-fee; sell_gross=locked*float(c["sell_price_krw"])
        out["cases"].append({"id":c["id"],"fee_asset":fee,"locked":locked,"sell_gross":sell_gross,
                             "expected_final_cash_krw":float(c["expected_final_cash_krw"])})
    elif c["op"]=="margin":
        notional=float(c["mark"])*float(c["qty"])
        out["cases"].append({"id":c["id"],"notional":notional,"fallback":notional*float(c["fallback_rate"]),
                             "official":notional*float(c["official_mmr"])})
    elif c["op"]=="fx_selection":
        scenes=[]
        for sc in c["scenarios"]:
            last=[s for s in sc["steps"] if s.get("expected_krw")][-1]
            scenes.append({"name":sc["name"],"selection":last["expected_selection"],
                           "offset":last["expected_offset"],"krw":float(last["expected_krw"])})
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
        out["cases"].append({"id":c["id"],"mdd_pct":res,"order":c["rank_case"]["expected_order"]})
print(json.dumps(out,indent=2,ensure_ascii=False))
open("common_test_v4_result.json","w").write(json.dumps(out,indent=2,ensure_ascii=False))
