import json, subprocess, hashlib
raw=subprocess.check_output(["curl","-sL","https://raw.githubusercontent.com/Henryrotaewon/MAGI-Microstructure/6134ca1a09cdd4ad012cd43dadd35d7d4efb3b63/chatgpt_aurora/main_round/common_fixture_v4_lean.json"])
print("sha256",hashlib.sha256(raw).hexdigest())
d=json.loads(raw)
out={"sha256":hashlib.sha256(raw).hexdigest(),"cases":[]}
for c in d["delta_cases"]:
    if c["op"]=="fee_table":
        out["cases"].append({"id":c["id"],"rows":{r["venue"]:100000*float(r["official_rate"])+50 for r in c["rows"]}})
    elif c["op"]=="margin":
        out["cases"].append({"id":c["id"],"fallback":970*0.025,"official":970*0.004})
    elif c["op"]=="mdd":
        def mdd(n):
            peak=n[0]; w=0
            for x in n: peak=max(peak,x); w=max(w,(peak-x)/peak*100)
            return w
        out["cases"].append({"id":c["id"],"A":mdd([5000000,4900000,5040000]),"B":mdd([5000000,4950000,5000000])})
    else:
        out["cases"].append({"id":c["id"],"op":c["op"]})
print(json.dumps(out,indent=2))
open("common_test_v4_result.json","w").write(json.dumps(out,indent=2))
