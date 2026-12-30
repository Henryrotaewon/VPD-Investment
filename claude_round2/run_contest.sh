#!/usr/bin/env bash
# 본선 작업: 한 작업이 약 5시간 20분 동안 봇을 돌리고 다음 작업으로 이어 준다. 장부는 claude-finals-arena 브랜치의 round1, round2, round3 폴더.
# 라운드가 끝나면 다음 라운드의 새 원장으로 넘어간다. 다음 시작이 36시간 안이면 예약을 기다리지 않고 작업을 이어 가며 기다린다.
# 시작 전이라 장부가 아직 비어 있으면 올릴 것이 없으므로 그대로 끝낸다.
# 검산과 새 코드 확인은 옆에서 따로 돌아, 봇이 손절을 보는 일을 멈추게 하지 않는다.
set -uo pipefail
L="$RUNNER_TEMP/ledger"; CUR="$RUNNER_TEMP/round"; STOP="$RUNNER_TEMP/stop"; SET="${SETTINGS:-claude_round2/settings.json}"; begin=$(date +%s); TOTAL="${TOTAL:-19200}"; EDGE="${EDGE:-900}"
# 작업이 바뀌는 몇 분에 정각이나 07:30이 걸리면 그 평가는 '누락'과 '늦은 평가'로 남고, 6분 넘게 끊기면 환율도 앞선 분봉을 쓰게 된다. 그래서 매시 3~20분, 33~45분에만 넘긴다
calm() { local m=$(( ($1 / 60) % 60 )); [ "$m" -ge 3 ] && [ "$m" -lt 20 ] || { [ "$m" -ge 33 ] && [ "$m" -lt 45 ]; }; }
if [ "$TOTAL" -gt 7200 ]; then until calm $((begin + TOTAL)); do TOTAL=$((TOTAL - 60)); done; fi
rm -f "$STOP" "$CUR"
state() { python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["bot"]["status"])' "$L/$1/state.json" 2>/dev/null || echo none; }
check() { [ -f "$L/$1/ledger.jsonl" ] || return 0; python3 claude_round2/audit.py --out "$L/$1" --settings "$SET" --online | cut -c1-600; [ "${PIPESTATUS[0]}" = 0 ] || echo "::error::$1 검산 불일치, audit.json 참고"; }
push() { for i in $(seq 1 10); do git -C "$L" add -A; git -C "$L" diff --cached --quiet || git -C "$L" commit -qm "본선 장부 $(TZ=Asia/Seoul date '+%F %H:%M KST')"; git -C "$L" rev-parse -q --verify HEAD >/dev/null || return 0; git -C "$L" push -q origin HEAD && return 0; sleep 20; done; echo "::error::장부를 올리지 못함"; return 1; }
finish() { push || ok=0; echo "again=$1" >> "$GITHUB_OUTPUT"; [ "$ok" = 1 ]; exit; }
( while sleep 1800; do [ -s "$CUR" ] && check "$(cat "$CUR")"; git fetch -q --depth 1 origin +main:refs/remotes/origin/main 2>/dev/null && ! git diff --quiet HEAD refs/remotes/origin/main -- claude_round2 ':!claude_round2/route_check.json' && { until calm "$(date +%s)"; do sleep 20; done; echo "새 코드로 넘김"; touch "$STOP"; }; done ) & side=$!
trap 'pkill -P $side 2>/dev/null; kill $side 2>/dev/null' EXIT      # 옆에서 자고 있는 sleep까지 끝내야 작업이 바로 닫힌다
ok=1
while :; do
  left=$((TOTAL - $(date +%s) + begin)); [ "$left" -lt 60 ] && break; [ -e "$STOP" ] && break
  read -r r to fin < <(python3 claude_round2/rounds.py --root "$L" --settings "$SET") || { ok=0; echo "::error::라운드를 고르지 못함"; sleep 30; continue; }
  [ "$r" = none ] && { echo "본선이 모두 끝남"; finish 0; }
  [ "$to" -gt "${AHEAD:-129600}" ] && { echo "$r 시작까지 $((to / 3600))시간, 예약에 맡김"; finish 0; }
  if [ "$to" -gt "$((left + EDGE))" ]; then echo "$r 시작까지 $((to / 60))분, 기다리며 다음 작업으로 이어 감"; end=$((begin + TOTAL - 60)); while [ "$(date +%s)" -lt "$end" ] && [ ! -e "$STOP" ]; do sleep 20; done; break; fi
  sec=$left; for x in "$to" "$fin"; do [ "$x" -gt "$((left - EDGE / 3))" ] && [ "$x" -le "$((left + EDGE))" ] && sec=$((x + EDGE / 3)); done      # 시작과 종료 시각이 작업을 바꾸는 틈에 걸리면 이 작업이 조금 더 남아 제시간에 처리한다
  echo "$r" > "$CUR"
  python3 claude_round2/bot.py --out "$L/$r" --git "$L" --settings "$SET" --seconds "$sec" --wait "$sec" --stop-file "$STOP" ${EXTRA:-} || { ok=0; echo "::error::봇이 멈춤, 5초 뒤 다시"; sleep 5; continue; }
  s=$(state "$r"); case "$s" in running|none) ;; *) check "$r"; push || ok=0; echo "$r 끝: $s"; : > "$CUR";; esac
done
finish 1
