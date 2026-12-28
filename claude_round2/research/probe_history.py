"""OKX 과거 봉을 얼마나, 한 번에 몇 개씩 받을 수 있는지와 종목 분류 확인."""
import json, time, urllib.request, collections
B = "https://www.okx.com/api/v5/"
def get(p):
    try:
        with urllib.request.urlopen(urllib.request.Request(B + p, headers={"User-Agent": "paper-arena/2.0"}), timeout=15) as r: return json.load(r)
    except Exception as e: return {"code": repr(e), "data": []}
ins = [x for x in get("public/instruments?instType=SWAP")["data"] if x["settleCcy"] == "USDT"]
print("분류", collections.Counter(x["instCategory"] for x in ins))
for c in sorted({x["instCategory"] for x in ins}): print(c, [x["instId"].split("-")[0] for x in ins if x["instCategory"] == c][:25])
print(json.dumps(ins[0]))
now = int(time.time() * 1000)
for bar in ("5m", "15m", "1H"):
    for lim in (100, 300):
        d = get(f"market/history-candles?instId=BTC-USDT-SWAP&bar={bar}&limit={lim}"); print(bar, lim, d["code"], len(d["data"]))
    for days in (150, 365, 700):
        d = get(f"market/history-candles?instId=ETH-USDT-SWAP&bar={bar}&limit=5&after={now - days*86400000}"); print(bar, days, "일 전", d["code"], d["data"][:1])
for days in (30, 80, 100, 200):
    d = get(f"public/funding-rate-history?instId=ETH-USDT-SWAP&limit=3&after={now - days*86400000}"); print("펀딩", days, d["code"], d["data"][:1])
a = time.time(); n = bad = 0
while time.time() - a < 20:
    d = get(f"market/history-candles?instId=ETH-USDT-SWAP&bar=5m&limit=300&after={now - n*3600000*24}"); n += 1; bad += d["code"] != "0"; time.sleep(.02)
print("20초 동안", n, "번, 실패", bad)
