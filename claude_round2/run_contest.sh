#!/usr/bin/env bash
# 본선 1라운드 대회 작업: 한 작업이 약 5시간 20분 동안 봇을 돌리고 다음 작업으로 이어 준다. 장부는 claude-round2-arena 브랜치.
# 검산과 새 코드 확인은 옆에서 따로 돌아, 봇이 손절을 보는 일을 멈추게 하지 않는다.
set -uo pipefail
L="$RUNNER_TEMP/ledger"; OUT="$L/claude"; STOP="$RUNNER_TEMP/stop"; begin=$(date +%s); TOTAL="${TOTAL:-19200}"; rm -f "$STOP"
state() { python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["bot"]["status"])' "$OUT/state.json" 2>/dev/null || echo none; }
check() { [ -f "$OUT/ledger.jsonl" ] || return 0; python3 claude_round2/audit.py --out "$OUT" --online | cut -c1-600; [ "${PIPESTATUS[0]}" = 0 ] || echo "::error::검산 불일치, audit.json 참고"; }
push() { for i in $(seq 1 10); do git -C "$L" add -A; git -C "$L" diff --cached --quiet || git -C "$L" commit -qm "본선 1라운드 장부 $(TZ=Asia/Seoul date '+%F %H:%M KST')"; git -C "$L" push -q origin HEAD && return 0; sleep 20; done; echo "::error::장부를 올리지 못함"; return 1; }
( while sleep 1800; do check; git fetch -q --depth 1 origin +main:refs/remotes/origin/main 2>/dev/null && ! git diff --quiet HEAD refs/remotes/origin/main -- claude_round2 && { echo "새 코드로 넘김"; touch "$STOP"; }; done ) & side=$!
trap 'kill $side 2>/dev/null' EXIT
ok=1
while :; do
  left=$((TOTAL - $(date +%s) + begin)); [ "$left" -lt 60 ] && break; [ -e "$STOP" ] && break
  python3 claude_round2/bot.py --out "$OUT" --git "$L" --seconds "$left" --wait "$left" --stop-file "$STOP" ${EXTRA:-} || { ok=0; echo "::error::봇이 멈춤, 30초 뒤 다시"; sleep 30; continue; }
  s=$(state); [ "$s" = none ] && { echo "대회 시작 전"; echo "again=0" >> "$GITHUB_OUTPUT"; exit 0; }
  [ "$s" = running ] || { check; push || ok=0; echo "대회 끝: $s"; echo "again=0" >> "$GITHUB_OUTPUT"; [ "$ok" = 1 ]; exit; }
done
push || ok=0
echo "again=1" >> "$GITHUB_OUTPUT"; [ "$ok" = 1 ]
