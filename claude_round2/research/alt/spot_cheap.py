"""새 수수료로 현물 추세 다시 시험: 편도 0.10% -> 0.05%(코인원, 디지털엑스 0% + 추가 0.05%). 가격은 업비트 5분봉을 그대로 쓴다. 두 거래소의 호가는 업비트보다 얇아 실제보다 좋게 본 쪽이다."""
import sys
from pathlib import Path
p = Path(__file__).with_name("spot.py"); s = p.read_text(encoding="utf-8"); a, b = s.index("@njit\ndef spot("), s.index("@njit(parallel=True)\ndef spots("); f = s[a:b]
assert f.count("1.001") == 1 and f.count(".999") == 3; f = f.replace("1.001", "1.0005").replace(".999", ".9995")
s = s[:a] + f + s[b:s.index('print("\\n[4]')] + '\nprint("\\n[밀림도 없다고 볼 때]")\nfor q in SIG: line(f"현물 {q} 밀림 0", sig=q, sm=0.)\n'
__file__ = str(p); exec(compile(s, "spot_cheap", "exec"))
