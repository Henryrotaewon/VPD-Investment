"""예행 결과 확인: 세 라운드가 제시간에 시작하고 끝났는지, 넘어온 것이 없는지."""
import json, subprocess, sys
from datetime import datetime
from pathlib import Path
L, S = Path(sys.argv[1]), sys.argv[2]; c = json.load(open(S)); ms = lambda x: int(datetime.fromisoformat(x).timestamp() * 1000); ok = True
def need(x, m):
    global ok; ok &= bool(x); print(("통과 " if x else "실패 ") + m)
for i, r in enumerate(c["rounds"], 1):
    d = L / r["ledger"]; rows = [json.loads(x) for x in (d / "ledger.jsonl").read_text().splitlines()]; st = json.loads((d / "state.json").read_text()); a, z = ms(r["start_kst"]), ms(r["end_kst"]); f = rows[0]
    print(f"--- {r['name']}: {len(rows)}줄, 평가 {st['bot']['equity']:,}원, 낙폭 {st['bot']['mdd'] * 100:.2f}%, 진입 {st['bot']['orders']}번")
    need(0 <= f["ms"] - a < 10_000, f"시작 {(f['ms'] - a) / 1000:.1f}초 뒤 첫 줄")
    need(f["kind"] == "deposit" and f["amount"] == 5e6 and f["balances"] == {"upbit": {"KRW": 5e6}} and not f["positions"] and not f["in_transit"] and f["prev"] == "0" * 64, "현금 500만원, 빈 포지션, 새 해시로 시작")
    e = [x for x in rows if x.get("reason") == "라운드 종료"]; need(st["bot"]["status"] == "round_finished" and not st["book"]["pos"], "종료 상태, 남은 포지션 없음")
    need(st["bot"]["orders"] > 0, "실제 호가로 거래함"); 
    if e: need(max(x["ms"] for x in e) < z, f"종료 {(z - max(x["ms"] for x in e)) / 1000:.1f}초 전에 정리 끝")
    mk = [json.loads(x) for x in (d / "marks.jsonl").read_text().splitlines()]; need(mk[-1]["basis"] == "라운드 종료" and ms(mk[-1]["at_kst"]) == z and mk[-1]["equity_krw"] == st["bot"]["equity"], f"종료 시각 평가 {mk[-1]["equity_krw"]:,}원, 평가 시점 {len(mk)}개")
    n = {}; [n.__setitem__(x.get("status"), n.get(x.get("status"), 0) + 1) for x in mk]; w = [(ms(x["usdtkrw"]["received_kst"]) - ms(x["at_kst"])) / 1000 for x in mk if x.get("status") == "정산 완료"]; print("평가 줄", n, "정산까지 최대", max(w, default=0), "초")
    need(all(x.get("dry_run") for x in rows if x["kind"] == "swap"), "거래 줄마다 예행 표시")
    q = subprocess.run([sys.executable, "claude_round2/audit.py", "--out", str(d), "--settings", S, "--online"], capture_output=True, text=True); need(q.returncode == 0, "검산 " + q.stdout[:300])
sys.exit(0 if ok else 1)
