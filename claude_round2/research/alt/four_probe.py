"""네 국내 거래소의 공개 시세를 깃허브 작업에서 읽을 수 있는지, 모양과 새로움이 어떤지 본다. 거래하지 않는다."""
import json, time, urllib.request
from collections import Counter
def get(u, t=10):
    a = time.time(); r = urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0", "Accept": "application/json"}), timeout=t); d = json.load(r); return d, time.time() - a, dict(r.headers)
C, X = "https://api.coinone.co.kr/public/v2/", ("https://api.digitalx.miraeasset.com/v2/", "https://api.korbit.co.kr/v2/")
def show(u, f=lambda d: json.dumps(d, ensure_ascii=False)[:700]):
    try: d, s, h = get(u); print(f"OK {s:.2f}s {u}\n   ", f(d)); return d
    except Exception as e: print("실패", u, repr(e)[:200], getattr(e, "read", lambda: b"")()[:200]); return None
m = show(C + "markets/KRW", lambda d: f"{len(d['markets'])}개 " + json.dumps(d["markets"][0]))
t = show(C + "ticker_new/KRW?additional_data=false", lambda d: f"{len(d['tickers'])}개 " + json.dumps(d["tickers"][0]))
c = show(C + "currencies", lambda d: f"{len(d['currencies'])}개 " + json.dumps(d["currencies"][:2]))
o = show(C + "orderbook/KRW/XRP?size=16")
for b in X:
    p = show(b + "currencyPairs", lambda d: f"{len(d['data'])}개 {Counter(x['status'] for x in d['data'])} " + json.dumps(d["data"][0])); show(b + "tickers", lambda d: f"{len(d['data'])}개 " + json.dumps(d["data"][0])); show(b + "currencies", lambda d: f"{len(d['data'])}개 " + json.dumps(d["data"][:2])); show(b + "orderbook?symbol=xrp_krw")
if c: print("코인원 상태", Counter((x["deposit_status"], x["withdraw_status"]) for x in c["currencies"]), "수수료 0인 코인", sum(float(x["withdrawal_fee"] or 0) == 0 for x in c["currencies"]))
print("새로움: 5초 동안 티커와 호가가 몇 번 바뀌나")
for name, u in (("코인원 티커", C + "ticker_new/KRW"), ("코인원 호가 XRP", C + "orderbook/KRW/XRP"), ("디지털엑스 티커", X[0] + "tickers"), ("디지털엑스 호가", X[0] + "orderbook?symbol=xrp_krw")):
    s = []; lag = []
    try:
        for _ in range(12):
            d, w, h = get(u); s.append(json.dumps(d.get("tickers") or d.get("bids") or d.get("data"))); ts = d.get("timestamp") or d.get("server_time") or (d["data"].get("timestamp") if isinstance(d.get("data"), dict) else None); lag.append(ts and round(time.time() * 1000 - float(ts))); time.sleep(.4)
        print(name, "바뀜", sum(a != b for a, b in zip(s, s[1:])), "지연(ms)", lag, "걸린 시간", round(w, 2), {k: v for k, v in h.items() if k.lower() in ("cache-control", "age", "cf-cache-status", "x-cache")})
    except Exception as e: print(name, "실패", repr(e)[:150])
