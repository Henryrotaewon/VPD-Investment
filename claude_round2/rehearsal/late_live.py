"""실제 시세로 돌리되, 정각 둘레의 KRW-USDT 1분봉 몇 개를 못 받은 척한다. 평가의 5분 예외(3-4)를 실제 시계와 실제 호가로 본다.

  python3 late_live.py 정각(초) 가릴분 -- bot.py의 인자들        가릴분은 정각에서 센 봉 시작 분. -1이 원래 분봉
"""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1]))
import bot
from market import Live

hour, k, _, *args = sys.argv[1:]; hide = {time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(int(hour) + 60 * int(x))) for x in k.split(",")}


class Hidden(Live):
    def krw_candles(self, name, close, late):
        rows, t = super().krw_candles(name, close, late); return [r for r in rows if r["candle_date_time_utc"][:19] not in hide], t


bot.Live = Hidden; sys.argv = ["bot.py", *args]; sys.exit(bot.main())
