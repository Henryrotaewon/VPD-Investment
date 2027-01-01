"""고래와 자금 쏠림 자료 받기 (무료, 열쇠 없음). python3 whale_stats.py 조각 전체조각 OUT COIN...
OKX 통계(6시간봉 1년): 미결제약정, 체결 주도 매수/매도, 전체 계정 롱숏, 상위 계정 수 롱숏, 상위 계정 포지션 롱숏. 게이트 통계(1시간봉 180일): 같은 것과 강제청산 금액. 게이트 펀딩비 1년. 조각 0은 코인메트릭스의 거래소 유입·유출(BTC, ETH)과 디파이라마의 거래소 스테이블 보유도 받음."""
import json, sys, time, urllib.request
import numpy as np
sh, n, out, coins = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4:]; D = 86400; now = int(time.time()); T0 = now - 372 * D; last = {}
def get(u, gap):
    h = u.split("/")[2]
    for k in range(6):
        w = last.get(h, 0) + gap - time.time()
        if w > 0: time.sleep(w)
        last[h] = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/2.0", "Accept": "application/json"}), timeout=60) as r: d = json.load(r)
            if not (isinstance(d, dict) and d.get("code") not in (None, "0")): return d
            e = d
        except urllib.error.HTTPError as x:
            e = f"HTTP {x.code}"
            if x.code in (400, 403, 404, 451): break
        except Exception as x: e = repr(x)
        time.sleep(2 + 3 * k)
    print("못 받음", u[:140], str(e)[:120], flush=True); return None
R = "https://www.okx.com/api/v5/rubik/stat/"; M = dict(oi="contracts/open-interest-history?", tk="taker-volume-contract?unit=2&", ac="contracts/long-short-account-ratio-contract?", tn="contracts/long-short-account-ratio-contract-top-trader?", tp="contracts/long-short-position-ratio-contract-top-trader?")
G = "https://api.gateio.ws/api/v4/futures/usdt/"; GK = ("time", "open_interest_usd", "open_interest", "lsr_taker", "lsr_account", "top_lsr_size", "top_lsr_account", "long_liq_usd_new", "short_liq_usd_new", "long_liq_usd", "short_liq_usd", "mark_price", "long_taker_size", "short_taker_size", "long_users", "short_users"); S = {}
for c in coins[sh::n]:
    t = time.time(); got = []
    for k, u in M.items():
        rows, end = {}, now * 1000
        while end > T0 * 1000:
            d = get(R + u + f"instId={c}-USDT-SWAP&period=6Hutc&limit=100&end={end}", .45)
            if not d or not d["data"]: break
            rows.update({int(r[0]): [float(x) for x in r[1:]] for r in d["data"]}); e2 = int(d["data"][-1][0])
            if e2 >= end: break
            end = e2
        if rows: S[f"{c}|{k}"] = np.array([[a] + rows[a] for a in sorted(rows)])
        got.append(len(rows))
    rows, a = {}, now - 179 * D
    while a < now:
        d = get(G + f"contract_stats?contract={c}_USDT&interval=1h&limit=2000&from={a}", .25)
        if not d: break
        rows.update({int(r["time"]): [float(r.get(x) or 0) for x in GK[1:]] for r in d}); b = int(d[-1]["time"])
        if b <= a or len(d) < 3: break
        a = b + 3600
    if rows: S[f"{c}|g"] = np.array([[a] + rows[a] for a in sorted(rows)])
    fr = {}; b = now
    for _ in range(12):
        d = get(G + f"funding_rate?contract={c}_USDT&limit=1000&from={T0}&to={b}", .25)
        if not d: break
        fr.update({int(r["t"]): float(r["r"]) for r in d}); b2 = min(int(r["t"]) for r in d) - 1
        if b2 <= T0 or b2 >= b or len(d) < 2: break
        b = b2
    if fr: S[f"{c}|f"] = np.array(sorted(fr.items()), float)
    print(c, got, "게이트", len(rows), "펀딩", len(fr), time.strftime("%F", time.gmtime(min(fr))) if fr else "", f"{time.time() - t:.0f}s", flush=True)
if sh == 0:
    for a in ("btc", "eth"):
        d = get(f"https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets={a}&metrics=FlowInExUSD,FlowOutExUSD&frequency=1d&page_size=1000&start_time={time.strftime('%F', time.gmtime(T0))}", 1)
        if d: S[a + "|cm"] = np.array([[int(time.mktime(time.strptime(r["time"][:10], "%Y-%m-%d"))), float(r.get("FlowInExUSD") or "nan"), float(r.get("FlowOutExUSD") or "nan")] for r in d["data"]])
    for p in ("okx", "bybit", "gate", "bitget", "bitfinex", "htx", "kucoin", "crypto-com"):
        d = get("https://api.llama.fi/protocol/" + p, 1)
        if d and d.get("tokens"): S[p + "|ll"] = np.array([[x["date"], sum(v for q, v in x["tokens"].items() if q in ("USDT", "USDC"))] for x in d["tokens"] if x["date"] > T0]); print(p, S[p + "|ll"].shape)
print("자료", {k: v.shape for k, v in list(S.items())[:12]}); np.savez_compressed(out, keys=json.dumps(GK), **S)
