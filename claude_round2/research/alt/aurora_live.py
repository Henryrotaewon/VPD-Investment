"""오로라의 읽기 전용 실측 두 가지와 전송 확인을 새 코드로 돌린다."""
import json, os, subprocess, sys
from pathlib import Path
R = Path(__file__).resolve().parents[2]; sys.path.insert(0, str(R)); e = dict(os.environ, PYTHONPATH=str(R))
for n in ("audit_live_contracts.py", "audit_live_tiers.py"): print("===", n, flush=True); subprocess.run([sys.executable, str(R / "common_test/aurora_audit" / n)], env=e, check=True)
import market as M
mk = M.Live(); c = json.loads((R / "settings.json").read_text(encoding="utf-8"))["funding_in"]; print("=== 전송 확인", json.dumps(mk.route_open("upbit", "binance", "USDT", c["network"], 3700.0), ensure_ascii=False)); print("적은 금액", mk.route_open("upbit", "binance", "USDT", c["network"], 5.0)["why"], "다른 네트워크", mk.route_open("upbit", "binance", "USDT", "ERC20", 3700.0)["why"])
