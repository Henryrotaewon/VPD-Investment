"""바이낸스 앱 화면의 PUMPUSDT 가격(2026-12-28 12:55:40, 12:55:52 KST)과 같은 1분의 OKX PUMP 선물 가격 비교. 한 번의 표본일 뿐이다."""
import json, urllib.request
T = 1798430100000      # 12:55:00 KST
d = json.load(urllib.request.urlopen(urllib.request.Request(f"https://www.okx.com/api/v5/market/history-candles?instId=PUMP-USDT-SWAP&bar=1m&limit=1&after={T + 60000}", headers={"User-Agent": "paper-arena/2.0"}), timeout=15))["data"][0]
print("코인 0개"); print(d); o, h, l, c = map(float, d[1:5]); assert int(d[0]) == T
for t, p in (("12:55:40", .003249), ("12:55:52", .003251)): print(t, "바이낸스", p, "OKX 1분봉", l, "~", h, "종가", c, f"종가와 차이 {(p / c - 1) * 100:+.3f}%, 범위 {(p / h - 1) * 100:+.3f}% ~ {(p / l - 1) * 100:+.3f}%")
