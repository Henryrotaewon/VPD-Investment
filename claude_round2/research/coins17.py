"""고래 시험에 쓸 코인 목록: 지금 기준(거래대금 20위 안, 50배 이상, 두 거래소 공통)에 든 시간이 있는 코인과 그 시간, 펀딩비 자료의 처음 날짜."""
from pathlib import Path
exec(compile((Path(__file__).parent / "fastlib.py").read_text(encoding="utf-8"), "fastlib", "exec"))
import json, glob, sys, time
h = BASE.sum(0); o = np.argsort(-h); print("COINS", " ".join(f"{G['names'][j].split('-')[0]}:{h[j]}" for j in o if h[j] > 0)); print("코인 수", (h > 0).sum(), "시간", NH)
for f in sorted(glob.glob(sys.argv[1] + "/**/*.npz", recursive=True))[:3]:
    d = np.load(f, allow_pickle=True); k = [x for x in d.files if x.endswith("|f")][:3]; print(f, d["T0"], [(x, d[x].shape, time.strftime("%F", time.gmtime(d[x][0, 0] / 1000))) for x in k if len(d[x])])
