"""환율 1분봉을 업비트와 빗썸에서 실제로 받아 본다: 지금, 그리고 세 시간 전 시각. 빗썸은 to 형식도 확인한다."""
import json, sys, time, urllib.parse, urllib.request; from pathlib import Path; sys.path.insert(0, str(Path(__file__).parents[1]))
import market as M
mk = M.Live(); now = mk.now(); print("코인 0개"); print("지금", M.iso(now)); at = now // 3_600_000 * 3_600_000 - 3 * 3_600_000; g = time.gmtime(at / 1000); k = time.gmtime(at / 1000 + 9 * 3600)
for f in (time.strftime("%Y-%m-%dT%H:%M:%SZ", g), time.strftime("%Y-%m-%d %H:%M:%S", g), time.strftime("%Y-%m-%d %H:%M:%S", k), time.strftime("%Y-%m-%dT%H:%M:%S", k), time.strftime("%Y-%m-%dT%H:%M:%S+09:00", k)):
    try: d = mk.raw(f"{M.BITHUMB}candles/minutes/1?market=KRW-USDT&count=2&to={urllib.parse.quote(f)}"); print(f, "->", [(x["candle_date_time_utc"], x["candle_date_time_kst"], x["trade_price"]) for x in d] if isinstance(d, list) else d)
    except Exception as e: print(f, "->", e)
