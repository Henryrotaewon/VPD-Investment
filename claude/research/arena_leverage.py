"""남은 106시간, 4,839,769원 -> 1,000만원: 배율을 바꾸면 목표와 탈락 비율이 어떻게 되는지 (연구용, 실제 봇은 5배 그대로).
청산은 유지증거금률 1.5% 단순 가정 (구간표보다 조금 유리할 수 있음)."""
import sys
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent))
import arena_active as X        # 같은 자료와 contest()를 씀 (불러올 때 배율 5배 표가 먼저 찍힘)

P = X.PS["trend", 2.0]
print("== 배율별 (BTC같은방향 문턱2.0 손절1.5)", flush=True)
for lev in (5, 7, 10, 15, 20):
    for tn, kw in (("v4", dict(take=1.0, trail=.5)), ("확정없음", {})):
        X.row(f"{lev}배 {tn}", P, lev=lev, **kw)
        X.row(f"{lev}배 {tn} 손절상한 {60 / lev:.0f}%", P, lev=lev, hi=min(.18, .6 / lev), **kw)
