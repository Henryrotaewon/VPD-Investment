"""초단타 예비 방안을 실제 OKX 시세로 예행한다. 대회 장부가 아니라 임시 폴더에 적는다. 빨리 걸리도록 기다리는 시간은 0, 거래대금 기준은 낮춤. 본 전략은 꺼 둠. 2027-01-01."""
import json, os, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
R2 = Path(__file__).parents[2]; sys.path.insert(0, str(R2))
import audit, bot as B, rounds as R, strategy as S
from market import Live
cfg = json.loads((R2 / "settings.json").read_text(encoding="utf-8")); cfg = dict(cfg, strategy=dict(cfg["strategy"], min_score=99.0, ease_after_h=0, free_after_h=0, quick=True, quick_after_h=0, quick_volume=float(os.environ.get("QV", ".25")), quick_hold_min=5), funding_in=dict(cfg["funding_in"], minutes=.2))
d = tempfile.mkdtemp(); mk = Live(); now = mk.now(); b = B.Bot(cfg, mk, d, True, None, sleep=time.sleep, pool=ThreadPoolExecutor(1)); b.start(now, now + 7 * 86_400_000)
scan, ticks, marks = [], [], []; q0, t0, m0 = b.quick, b.tick, mk.mark
def quick(at):
    s = time.time(); slot = b.m.get("slot"); q0(at)
    if b.m.get("slot") != slot: scan.append(round(time.time() - s, 1)); print(B.iso(at)[11:19], "훑는 데", scan[-1], "초", "-> " + b.m["trade"]["sym"] if b.m["trade"] else "", flush=True)
def mark(sym): marks.append(time.time()); return m0(sym)
b.quick, mk.mark = quick, mark
b.loop(float(os.environ.get("SEC", "1800")))
if b.m["trade"]: b.exit("예행 끝")
rows = [json.loads(x) for x in Path(d, "ledger.jsonl").read_text(encoding="utf-8").splitlines()]; z = [json.loads(x) for x in Path(d, "marks.jsonl").read_text(encoding="utf-8").splitlines()]
for r in rows:
    if r["kind"] == "swap": print(r["time_kst"][11:19], r["symbol"], r["side"], round(r["qty"] * r["price"], 1), "USDT", r["price"], r["reason"], "호가 나이(초)", round((r["ms"] - B.ms(r["quote"]["received_kst"])) / 1000, 2))
gap = [y - x for x, y in zip(marks, marks[1:]) if y - x < 60]; print("청산 점검", len(marks), "번, 간격 중간값", round(sorted(gap)[len(gap) // 2], 2) if gap else None, "최대", round(max(gap), 2) if gap else None)
print("정각 평가", [(x["basis"], x["at_kst"][11:19], x.get("written_kst", "")[11:19]) for x in z if "체결" not in x["basis"]]); print("검산", audit.audit(rows, cfg)[0]); print("평가금액", b.m["equity"], "남은 포지션", b.b.s["pos"], "메모", b.notes[-5:])
