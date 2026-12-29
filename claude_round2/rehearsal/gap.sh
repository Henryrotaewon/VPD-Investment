#!/usr/bin/env bash
# 포지션을 든 채 정각을 끼고 작업이 끊겼다 이어질 때: 보류 줄, 늦은 참고값, 두 가지 낙폭, 검산을 실제 시세로 본다.
set -uo pipefail
S="$RUNNER_TEMP/gap.json"; D="$RUNNER_TEMP/ledger/gap"; rm -rf "$D"
python3 -c 'import json,sys; c=json.load(open("claude_round2/settings.json")); c["strategy"].update(min_score=0.0, btc_filter=False); c["funding_in"]["minutes"]=1; json.dump(c, open(sys.argv[1], "w"), ensure_ascii=False)' "$S"
n=$(date +%s); h=$(( (n / 3600 + 1) * 3600 )); [ $((h - n)) -lt 400 ] && h=$((h + 3600)); sleep $((h - n - 330 > 0 ? h - n - 330 : 0))
python3 claude_round2/bot.py --out "$D" --settings "$S" --dry --seconds 280; echo "끊음 $(TZ=Asia/Seoul date +%T)"; while [ "$(date +%s)" -lt $((h + 150)) ]; do sleep 5; done; echo "이음 $(TZ=Asia/Seoul date +%T)"
python3 claude_round2/bot.py --out "$D" --settings "$S" --dry --seconds 120
python3 claude_round2/audit.py --out "$D" --settings "$S" --online; a=$?
python3 - "$D" <<'P'
import json, sys
m = [json.loads(x) for x in open(sys.argv[1] + "/marks.jsonl")]
for x in m[-6:]: print(x["no"], x["basis"], x["at_kst"][11:19], x["time_kst"][11:19], x["status"], x["how"], x["equity_krw"], x["usdtkrw"]["rate"], "낙폭", x["drawdown_pct"], "순위용", x["max_drawdown_pct"], "보류 뺀 값", x["max_drawdown_excluding_held_pct"])
h = [x["status"] for x in m if x["basis"] == "매시 정각"]; k = [x for x in m if x["basis"] == "매시 정각"]; print(h)
sys.exit(h != ["잠정 보류", "보류 참고"] or any(x["max_drawdown_pct"] < k[0]["drawdown_pct"] for x in k))      # 보류 줄의 낙폭이 순위용 값에 들어갔는지
P
b=$?; [ "$a$b" = 00 ]
