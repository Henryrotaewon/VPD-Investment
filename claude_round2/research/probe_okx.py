"""깃허브 작업에서 OKX 공개 선물 자료가 실시간으로 오는지 확인. 공개 시세만 읽고 아무것도 저장하지 않는다."""
import json, time, urllib.request, urllib.error
B = "https://www.okx.com/api/v5/"

def get(p, host=B):
    a = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(host + p, headers={"User-Agent": "paper-arena/2.0"}), timeout=15) as r:
            d = json.load(r); return r.status, d, a, time.time()
    except urllib.error.HTTPError as e:
        return e.code, e.read()[:200], a, time.time()
    except Exception as e:
        return type(e).__name__, str(e)[:200], a, time.time()

for p in ("public/time", "public/instruments?instType=SWAP&instId=BTC-USDT-SWAP", "public/funding-rate?instId=BTC-USDT-SWAP",
          "public/funding-rate-history?instId=BTC-USDT-SWAP&limit=2", "public/mark-price?instType=SWAP&instId=BTC-USDT-SWAP",
          "public/position-tiers?instType=SWAP&tdMode=cross&instFamily=BTC-USDT", "market/ticker?instId=BTC-USDT-SWAP",
          "market/history-mark-price-candles?instId=BTC-USDT-SWAP&bar=1m&limit=2", "market/mark-price-candles?instId=BTC-USDT-SWAP&bar=1m&limit=2",
          "market/candles?instId=BTC-USDT-SWAP&bar=1m&limit=2", "public/price-limit?instId=BTC-USDT-SWAP",
          "public/delivery-exercise-history?instType=FUTURES&uly=BTC-USDT", "system/status"):
    s, d, a, b = get(p); print(p, "->", s, f"{(b-a)*1000:.0f}ms", json.dumps(d if not isinstance(d, bytes) else d.decode(errors="replace"))[:700], flush=True)

S, d, a, b = get("market/tickers?instType=SWAP")
t = [x for x in d["data"] if x["instId"].endswith("-USDT-SWAP")]; t.sort(key=lambda x: -float(x["volCcy24h"]) * float(x["last"]))
inst = {x["instId"]: x for x in get("public/instruments?instType=SWAP")[1]["data"]}
print("USDT 무기한", len(t)); fx = None
print("종목 | 400단계 매수/매도 잔량 USDT | 스프레드 bp | 호가 나이 ms(서버 시각 기준) | 잔량 10%씩만 써서 17,000 USDT 살 때 최우선가 대비 bp")
for x in t[:40]:
    n = x["instId"]; s0, st, a0, b0 = get("public/time"); off = int(st["data"][0]["ts"]) - (a0 + b0) / 2 * 1000
    s, d, a, b = get(f"market/books?instId={n}&sz=400")
    if s != 200 or not d.get("data"): print(n, s, d); continue
    k = d["data"][0]; cv = float(inst[n]["ctVal"]) * float(inst[n]["ctMult"])
    dep = {z: sum(float(l[0]) * float(l[1]) * cv for l in k[z]) for z in ("bids", "asks")}
    left, cost, qty = 17000.0, 0.0, 0.0
    for l in k["asks"]:
        u = min(left, float(l[0]) * float(l[1]) * cv * .1); cost += u; qty += u / float(l[0]); left -= u
        if left <= 0: break
    p0 = float(k["asks"][0][0]); bp = (cost / qty / p0 - 1) * 1e4
    print(f"{n:24s} {dep['bids']:>12,.0f} {dep['asks']:>12,.0f} {(p0/float(k['bids'][0][0])-1)*1e4:5.1f} age {b*1000+off-int(k['ts']):6.0f} {bp:6.1f}{'' if left<=0 else ' 물량부족 '+str(round(left))} lever {inst[n]['lever']} seq {k.get('seqId')} vol24h {float(x['volCcy24h'])*float(x['last'])/1e6:,.0f}M rule {inst[n].get('ruleType')}", flush=True)
    time.sleep(.1)
print("BTC 호가 1초 간격 60번"); ages, seqs, errs = [], [], 0
for i in range(60):
    s, d, a, b = get("market/books?instId=BTC-USDT-SWAP&sz=50")
    if s == 200 and d.get("data"): ages.append(b * 1000 + off - int(d["data"][0]["ts"])); seqs.append(d["data"][0].get("seqId"))
    else: errs += 1; print(s, d)
    time.sleep(1)
print("나이 ms 중간/최대", sorted(ages)[len(ages) // 2], max(ages), "| 서로 다른 갱신번호", len(set(seqs)), "| 오류", errs)
for h, p in (("https://api.upbit.com/v1/", "orderbook?markets=KRW-USDT"), ("https://api.bithumb.com/v1/", "orderbook?markets=KRW-USDT")):
    s, d, a, b = get(p, h); print(h, s, json.dumps(d if not isinstance(d, bytes) else d.decode(errors="replace"), ensure_ascii=False)[:500])
