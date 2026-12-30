#!/usr/bin/env bash
# 포지션을 든 채 정각을 지날 때의 환율 네 가지를 실제 시세로 본다 (3-4의 평가 5분 예외, 6-5의 보류).
#   cut  정각에 끊겼다 2분 30초 뒤 이어짐: 원래 분봉으로 정산        long 7분 뒤 이어짐: 보류와 참고 줄
#   skip 원래 분봉과 첫 분봉이 없음: 이어지는 2번째로 정산            none 이어지는 5개까지 없음: 보류
set -uo pipefail
S="$RUNNER_TEMP/gap.json"; L="$RUNNER_TEMP/gap"; rm -rf "$L"; mkdir -p "$L"
python3 -c 'import json,sys; c=json.load(open("claude_round2/settings.json")); c["strategy"].update(min_score=0.0, btc_filter=False); c["funding_in"]["minutes"]=1; json.dump(c, open(sys.argv[1], "w"), ensure_ascii=False)' "$S"
n=$(date +%s); h=$(( (n / 3600 + 1) * 3600 )); [ $((h - n)) -lt 400 ] && h=$((h + 3600)); sleep $((h - n - 330 > 0 ? h - n - 330 : 0))
until_() { while [ "$(date +%s)" -lt "$1" ]; do sleep 1; done; }
broken() { python3 claude_round2/bot.py --out "$L/$1" --settings "$S" --dry --seconds 280 > "$L/$1.txt" 2>&1; until_ $((h + $2)); python3 claude_round2/bot.py --out "$L/$1" --settings "$S" --dry --seconds 100 >> "$L/$1.txt" 2>&1; }
hidden() { python3 claude_round2/rehearsal/late_live.py "$h" "$2" -- --out "$L/$1" --settings "$S" --dry --seconds "$3" > "$L/$1.txt" 2>&1; }
broken cut 150 & sleep 3; broken long 420 & sleep 3; hidden skip -1,0 $((330 + 200)) & sleep 3; hidden none -1,0,1,2,3,4 $((330 + 420)) & wait
bad=0
for x in cut long skip none; do
  python3 claude_round2/audit.py --out "$L/$x" --settings "$S" --online | cut -c1-700 || bad=1; [ "${PIPESTATUS[0]}" = 0 ] || bad=1
  python3 - "$L/$x" "$x" <<'P' || bad=1
import json, sys
m = [json.loads(x) for x in open(sys.argv[1] + "/marks.jsonl")]; k = [x for x in m if x["basis"] == "매시 정각"]
print("---", sys.argv[2], "포지션", bool(k and k[0]["close_prices"]))
for x in k: f = x["usdtkrw"]; print(x["no"], x["time_kst"][11:19], x["status"], x["equity_krw"], f["rate"], f.get("used"), f["candle_start_kst"][11:16] if "candle_start_kst" in f else "", "~", f["candle_close_kst"][11:16], "받음", f.get("received_kst", "")[11:19], "낙폭", x["drawdown_pct"], "순위용", x["max_drawdown_pct"], "보류 뺀 값", x["max_drawdown_excluding_held_pct"], x["how"])
want = dict(cut=[("잠정", 0), ("정산 완료", 0)], long=[("잠정 보류", 0), ("보류 참고", 0)], skip=[("잠정", 0), ("정산 완료", 2)], none=[("잠정", 0), ("잠정 보류", 0)])[sys.argv[2]]
got = [(x["status"], x["usdtkrw"].get("later", 0)) for x in k]; ok = got == want and all(x["max_drawdown_pct"] >= x["drawdown_pct"] - 1e-9 for x in k if x["status"] != "잠정" and x["status"] != "보류 참고"); print("통과" if ok else f"실패 {got}"); sys.exit(not ok)
P
done
[ "$bad" = 0 ] || tail -5 "$L"/*.txt; exit $bad
