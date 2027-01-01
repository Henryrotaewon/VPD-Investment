"""9차 보충: 문턱별로 현금에서 첫 진입까지 걸리는 시간. 봇이 현금이고 지난 10번의 정각에 1.5를 넘은 코인이 없었던 시작점에서 잰다."""
from pathlib import Path
import numpy as np
exec(compile((Path(__file__).parent / "contest9.py").read_text(encoding="utf-8").split('RUNS = [')[0], "contest9", "exec"))
for lab, M in (("모든 시작점", ALL), ("지난 10번 신호가 없던 시작점", quiet)):
    for t in (1.5, 1.25, 1., .5, 1e-9):
        ok = hit >= t; nx = np.full(NH + 1, NH); 
        for h in range(NH - 1, -1, -1): nx[h] = h if ok[h] else nx[h + 1]
        w = (nx[starts - 1] - (starts - 1))[M]; print(f"{lab} | 문턱 {t:.2g} | 첫 진입까지 중간값 {np.median(w):.0f}시간, 평균 {w.mean():.1f}, 90% {np.quantile(w, .9):.0f}시간 | 그 정각에 바로 {np.mean(w == 0):.0%}")
L = np.where(OK, S, 0); j = abs(L).argmax(1); s = L[np.arange(NH), j]
for t in (1.5, 1.): print("문턱", t, "통과한 정각의 숏 비율", f"{np.mean(s[abs(s) >= t] < 0):.0%}")
