"""펀딩비 1년 받기. OKX의 공개 과거자료 목록(market-data-history, 열쇠 없음)에서 월별 파일을 받고, 안 되면 게이트 180일. python3 whale_fund.py OUT COIN..."""
import csv, io, json, sys, time, urllib.request, zipfile
import numpy as np
out, coins = sys.argv[1], sys.argv[2:]; D = 86400; now = int(time.time()); S = {}; said = 0
def raw(u):
    for k in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0"}), timeout=60) as r: return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (400, 404): return b'{"err":"%d %s"}' % (e.code, e.read()[:150])
        except Exception as e: pass
        time.sleep(1 + k)
    return b"{}"
for c in coins:
    rows = {}; links = {}
    for a in range(1766016000 - 8 * D, now, 88 * D):
        d = json.loads(raw(f"https://www.okx.com/api/v5/public/market-data-history?module=3&instType=SWAP&instFamilyList={c}-USDT&dateAggrType=monthly&begin={a * 1000}&end={min(a + 88 * D, now) * 1000}")); time.sleep(.45)
        if said < 2: print("목록", json.dumps(d)[:600]); said += 1
        for x in (d.get("data") or []):
            for y in x.get("details", []):
                for z in y.get("groupDetails", []): links[z["url"]] = 1
    for u in links:
        try:
            z = zipfile.ZipFile(io.BytesIO(raw(u))); r = list(csv.DictReader(io.StringIO(z.read(z.namelist()[0]).decode("utf-8", "replace"))))
            if said < 3: print("파일", r[:2]); said += 1
            for x in r:
                t = next(v for k, v in x.items() if "funding_time" in k or "fundingTime" in k); v = next((x[k] for k in ("real_funding_rate", "realized_rate", "realizedRate", "funding_rate") if x.get(k)), None); n = next((v for k, v in x.items() if "instrument" in k), c)
                if v and n.startswith(c + "-USDT"): rows[int(t) // 1000] = float(v)
        except Exception as e: print("파일 실패", c, u[:120], repr(e)[:120])
    if not rows:
        d = json.loads(raw(f"https://api.gateio.ws/api/v4/futures/usdt/funding_rate?contract={c}_USDT&limit=1000&from={now - 178 * D}&to={now}")); rows = {int(x["t"]): float(x["r"]) for x in d} if isinstance(d, list) else {}
        if not rows: d = json.loads(raw(f"https://api.gateio.ws/api/v4/futures/usdt/funding_rate?contract={c}_USDT&limit=1000")); rows = {int(x["t"]): float(x["r"]) for x in d} if isinstance(d, list) else print("게이트", d) or {}
    if rows: S[f"{c}|f"] = np.array(sorted(rows.items()), float)
    print(c, "파일", len(links), "정산", len(rows), time.strftime("%F", time.gmtime(min(rows))) if rows else "", flush=True)
np.savez_compressed(out, keys=json.dumps([]), **S)
