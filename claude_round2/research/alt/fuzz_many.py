"""무작위 시험을 네 갈래로 15분씩."""
import subprocess, sys
from pathlib import Path
F = Path(__file__).resolve().parents[2] / "rehearsal/fuzz.py"; P = [subprocess.Popen([sys.executable, str(F), str(k), "900"], stdout=subprocess.PIPE, text=True) for k in range(101, 105)]
out = [p.communicate()[0] for p in P]; print("\n".join(out)); sys.exit(0)
