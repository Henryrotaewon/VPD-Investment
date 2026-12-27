"""다른 거래소 공개 시세를 깃허브 작업에서 받을 수 있는지, 5분봉을 얼마나 거슬러 받을 수 있는지 점검."""
import json, urllib.request, time
def get(u):
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "paper-arena-research/1.0"}), timeout=20) as r:
            return r.status, r.read()[:300000]
    except Exception as e:
        return getattr(e, "code", type(e).__name__), b""
old = int((time.time() - 60 * 86400) * 1000)
tests = {
 "binance선물 fapi": "https://fapi.binance.com/fapi/v1/klines?symbol=BTCUSDT&interval=5m&limit=2",
 "bybit": f"https://api.bybit.com/v5/market/kline?category=linear&symbol=BTCUSDT&interval=5&start={old}&limit=2",
 "okx": "https://www.okx.com/api/v5/market/history-candles?instId=BTC-USDT-SWAP&bar=5m&limit=2",
 "gate": f"https://api.gateio.ws/api/v4/futures/usdt/candlesticks?contract=BTC_USDT&interval=5m&from={old // 1000}&to={old // 1000 + 600}",
 "mexc": "https://contract.mexc.com/api/v1/contract/kline/BTC_USDT?interval=Min5",
 "hyperliquid": "https://api.hyperliquid.xyz/info",
 "kucoin": "https://api-futures.kucoin.com/api/v1/kline/query?symbol=XBTUSDTM&granularity=5",
}
for k, u in tests.items():
    if k == "hyperliquid":
        try:
            req = urllib.request.Request(u, data=json.dumps({"type": "candleSnapshot", "req": {"coin": "BTC", "interval": "5m", "startTime": old, "endTime": old + 600000}}).encode(),
                                         headers={"Content-Type": "application/json", "User-Agent": "paper-arena-research/1.0"})
            with urllib.request.urlopen(req, timeout=20) as r: s, b = r.status, r.read()[:300]
        except Exception as e: s, b = getattr(e, "code", type(e).__name__), b""
    else:
        s, b = get(u)
    print(f"{k:16s} {s} {b[:160]!r}", flush=True)
