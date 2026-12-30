#!/usr/bin/env bash
# 자동 개막 예행의 설정. 본선과 같은 작업(claude-round2.yml)과 같은 run_contest.sh를 쓰고, 시각과 장부 브랜치만 바꾼다. 성적이 아니며 본선 장부는 건드리지 않는다.
#   auto.sh 시작시각(유닉스 초)
# 1라운드는 그 시각부터 15분, 2라운드는 이틀 뒤라 1라운드가 끝나면 이어 주기도 끝난다. 작업 하나를 5분쯤으로 줄여, 개막 전과 라운드 도중에 작업이 바뀌는 것까지 본다.
# 개막 2분 30초 뒤와 7분 뒤에는 봇을 강제로 죽여(kill -9) 스스로 이어받는지도 본다.
set -euo pipefail
at="$1"; [[ "$at" =~ ^[0-9]{10}$ ]] || { echo "시작 시각이 아님"; exit 1; }
python3 - "$at" "$RUNNER_TEMP/auto.json" <<'P'
import json, sys, datetime as D
c = json.load(open("claude_round2/settings.json")); t = int(sys.argv[1]); K = D.timezone(D.timedelta(hours=9)); iso = lambda x: D.datetime.fromtimestamp(x, K).isoformat()
for i, r in enumerate(c["rounds"]): a = t + i * 172800; r["start_kst"], r["end_kst"] = iso(a), iso(a + 900)
c["funding_in"]["minutes"] = 1; c["close_before_end_s"] = 60; c["strategy"].update(min_score=0.0, btc_filter=False)      # 전송 1분, 언제나 진입하게
json.dump(c, open(sys.argv[2], "w"), ensure_ascii=False, indent=1); print([(r["start_kst"], r["end_kst"]) for r in c["rounds"]])
P
{ echo "SETTINGS=$RUNNER_TEMP/auto.json"; echo "LEDGER=claude-finals-rehearsal-$at"; echo "EXTRA=--dry"; echo "TOTAL=300"; echo "EDGE=60"; echo "AHEAD=7200"; } >> "$GITHUB_ENV"
cat > "$RUNNER_TEMP/kill.sh" <<K
for t in $((at + 150)) $((at + 420)); do
  [ \$(date +%s) -gt \$t ] && continue
  while [ \$(date +%s) -lt \$t ]; do sleep 1; done
  p=\$(pgrep -f 'python3 [c]laude_round2/bot.py' | head -1); [ -n "\$p" ] && kill -9 \$p && echo "봇을 강제로 죽임 \$(TZ=Asia/Seoul date +%T)" >> "$RUNNER_TEMP/kill.txt"
done
K
nohup bash "$RUNNER_TEMP/kill.sh" > /dev/null 2>&1 &
