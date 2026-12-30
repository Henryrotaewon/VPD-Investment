#!/usr/bin/env bash
# 자동 개막 예행의 설정. 본선과 같은 작업(claude-round2.yml)과 같은 run_contest.sh를 쓰고, 시각과 장부 브랜치만 바꾼다. 성적이 아니며 본선 장부는 건드리지 않는다.
#   auto.sh 시작시각(유닉스 초)
# 1라운드는 그 시각부터 15분, 2라운드는 이틀 뒤라 1라운드가 끝나면 이어 주기도 끝난다. 작업 하나를 5분쯤으로 줄여, 개막 전과 라운드 도중에 작업이 바뀌는 것까지 본다.
# 라운드 중에 도는 작업마다, 봇이 켜지고 75초 뒤에 강제로 죽여(kill -9) 스스로 이어받는지도 본다. 작업 기록에 "봇이 멈춤"으로 남는다. 일부러 낸 고장은 planned 표시로 알려 작업을 실패로 끝내지 않는다(실패 알림이 가지 않게). 표시한 것 밖의 고장은 실패로 남는다.
set -euo pipefail
at="${1%:*}"; [[ "$1" =~ ^[0-9]{10}(:push)?$ ]] || { echo "시작 시각이 아님"; exit 1; }
python3 - "$at" "$RUNNER_TEMP/auto.json" "$([ "$1" = "$at" ] && echo 900 || echo 1800)" <<'P'
import json, sys, datetime as D
c = json.load(open("claude_round2/settings.json")); t = int(sys.argv[1]); K = D.timezone(D.timedelta(hours=9)); iso = lambda x: D.datetime.fromtimestamp(x, K).isoformat()
for i, r in enumerate(c["rounds"]): a = t + i * 172800; r["start_kst"], r["end_kst"] = iso(a), iso(a + int(sys.argv[3]))
c["funding_in"]["minutes"] = 1; c["close_before_end_s"] = 60; c["strategy"].update(min_score=0.0, btc_filter=False)      # 전송 1분, 언제나 진입하게
json.dump(c, open(sys.argv[2], "w"), ensure_ascii=False, indent=1); print([(r["start_kst"], r["end_kst"]) for r in c["rounds"]])
P
{ echo "SETTINGS=$RUNNER_TEMP/auto.json"; echo "LEDGER=claude-finals-rehearsal-$at"; echo "EXTRA=--dry"; echo "TOTAL=300"; echo "EDGE=60"; echo "AHEAD=7200"; } >> "$GITHUB_ENV"
if [ "$1" != "$at" ]; then
# '시각:push' 예행: 개막 뒤 처음으로 도는 작업에서, 봇이 켜지고 75초 뒤부터 원격이 모든 push를 받지 못하게 한다. 읽기는 된다. 이 작업은 HARD까지 버티다 장부를 산출물로 남기고, 다음 작업은 되찾아 맞춘 뒤에만 매매해야 한다
echo "HARD=900" >> "$GITHUB_ENV"
cat > "$RUNNER_TEMP/kill.sh" <<K
until [ \$(date +%s) -ge $at ] && pgrep -f 'python3 [c]laude_round2/bot.py' > /dev/null; do sleep 1; done
grep -q unsent-test "$RUNNER_TEMP/ledger/handoff.jsonl" && exit 0
echo '{"event": "예행: 이 작업부터 push를 막음 unsent-test"}' >> "$RUNNER_TEMP/ledger/handoff.jsonl"
for i in 1 2 3 4 5; do cd "$RUNNER_TEMP/ledger" && git add handoff.jsonl && git commit -qm "예행: push를 막기 시작" handoff.jsonl && git push -q origin HEAD && break; sleep 3; done
sleep 75; touch "$RUNNER_TEMP/planned"; git -C "$RUNNER_TEMP/ledger" remote set-url --push origin /nowhere
K
else
cat > "$RUNNER_TEMP/kill.sh" <<K
until [ \$(date +%s) -ge $at ] && pgrep -f 'python3 [c]laude_round2/bot.py' > /dev/null; do sleep 1; done
sleep 75; touch "$RUNNER_TEMP/planned"; pkill -9 -o -f 'python3 [c]laude_round2/bot.py' || rm "$RUNNER_TEMP/planned"
K
fi
nohup bash "$RUNNER_TEMP/kill.sh" > /dev/null 2>&1 &
