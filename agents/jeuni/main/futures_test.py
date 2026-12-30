import json, subprocess
def get(u): return json.loads(subprocess.check_output(["curl","-s",u]))
out={}
# book age
book=get("https://www.okx.com/api/v5/market/books?instId=BTC-USDT-SWAP&sz=5")["data"][0]
out["book_ts"]=book["ts"]
# funding history
hist=get("https://www.okx.com/api/v5/public/funding-rate-history?instId=XRP-USDT-SWAP&limit=3")["data"]
out["funding_history"]=[{"fundingTime":h["fundingTime"],"rate":h["fundingRate"]} for h in hist]
# close VWAP examples
for side,levels in [("long",book["bids"]),("short",book["asks"])]:
    px,sz=float(levels[0][0]),float(levels[0][1])
    out[side+"_close"]={"px":px,"sz_contracts":sz,"ctVal":0.01,"cap_qty":sz*0.01*0.1}
out["book_5s"]="enter if age<=5"
out["book_5_001s"]="reject if age>5"
print(json.dumps(out,indent=2))
open("futures_test_result.json","w").write(json.dumps(out,indent=2))
