"""고래·자금 쏠림 자료를 무료 공개 주소에서 얼마나 과거까지 받을 수 있는지 확인. 열쇠 없이, 막히면 그대로 적고 넘어간다."""
import json, time, urllib.request
def get(u):
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0", "Accept": "application/json"}), timeout=25) as r: return json.load(r)
    except urllib.error.HTTPError as e: return f"HTTP {e.code} " + e.read()[:150].decode("utf-8", "replace")
    except Exception as e: return repr(e)[:150]
now = int(time.time()); D = 86400; day = lambda s: time.strftime("%Y-%m-%d %H:%M", time.gmtime(s))
G = "https://api.gateio.ws/api/v4/futures/usdt/"
d = get(G + "contract_stats?contract=WLD_USDT&interval=1h&limit=3"); print("게이트 지금", json.dumps(d)[:900])
for iv in ("5m", "1h"):
    for back in (5, 30, 100, 200, 364):
        t = time.time(); d = get(G + f"contract_stats?contract=WLD_USDT&interval={iv}&limit=2000&from={now - back * D}"); print("게이트", iv, back, "일 전부터:", (len(d), day(d[0]["time"]), day(d[-1]["time"])) if isinstance(d, list) and d else d, f"{time.time() - t:.1f}s")
B = "https://www.okx.com/api/v5/rubik/stat/"
for nm, u, k in (("미결제약정", "contracts/open-interest-history?instId=WLD-USDT-SWAP", "period"), ("체결 주도", "taker-volume-contract?instId=WLD-USDT-SWAP&unit=2", "period"), ("전체 계정 롱숏", "contracts/long-short-account-ratio-contract?instId=WLD-USDT-SWAP", "period"), ("상위 계정 수", "contracts/long-short-account-ratio-contract-top-trader?instId=WLD-USDT-SWAP", "period"), ("상위 포지션", "contracts/long-short-position-ratio-contract-top-trader?instId=WLD-USDT-SWAP", "period")):
    for p, back in (("5m", 4), ("5m", 30), ("1H", 50), ("1H", 200), ("4H", 220), ("6Hutc", 350), ("1Dutc", 360)):
        d = get(B + u + f"&{k}={p}&limit=100&end={(now - back * D) * 1000}"); x = d.get("data") if isinstance(d, dict) else None
        print("OKX", nm, p, back, "일 전:", (len(x), day(int(x[-1][0]) / 1000), day(int(x[0][0]) / 1000), x[0]) if x else (d if not isinstance(d, dict) else (d.get("code"), d.get("msg")))); time.sleep(.45)
d = get("https://www.okx.com/api/v5/public/liquidation-orders?instType=SWAP&instFamily=WLD-USDT&state=filled&limit=100"); x = d["data"][0]["details"] if isinstance(d, dict) and d.get("data") else d
print("OKX 청산", len(x), x[:2] if isinstance(x, list) else x, day(int(x[-1]["ts"]) / 1000) if isinstance(x, list) and x else "")
C = "https://community-api.coinmetrics.io/v4/"
for a in ("btc", "eth"): print("코인메트릭스", a, json.dumps(get(C + f"timeseries/asset-metrics?assets={a}&metrics=FlowInExUSD,FlowOutExUSD&frequency=1d&page_size=400&start_time={day(now - 370 * D)[:10]}"))[:300], json.dumps(get(C + f"timeseries/asset-metrics?assets={a}&metrics=FlowInExUSD,FlowOutExUSD&frequency=1d&page_size=3&paging_from=end"))[:700])
d = get(C + "catalog-v2/asset-metrics?metrics=FlowInExUSD&page_size=1000"); print("들어온 금액이 공개된 코인", [x["asset"] for x in d["data"]] if isinstance(d, dict) and "data" in d else d)
d = get("https://api.llama.fi/protocol/okx"); print("디파이라마 OKX 보유", type(d), (list(d)[:12], len(d.get("tvl", [])), d.get("tvl", [])[-3:]) if isinstance(d, dict) else d)
