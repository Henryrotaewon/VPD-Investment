"""환율 1분봉을 업비트와 빗썸에서 실제로 받아 본다: 지금, 그리고 세 시간 전 시각."""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).parents[1]))
import market as M
mk = M.Live(); now = mk.now(); print("코인 0개"); print("지금", M.iso(now))
for lab, keep in (("업비트", M.UPBIT), ("빗썸만", "https://api.upbit.invalid/v1/")):
    M.UPBIT = keep
    for at in (now, now // 3_600_000 * 3_600_000 - 3 * 3_600_000): print(lab, M.iso(at), mk.fx(at))
