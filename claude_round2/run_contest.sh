#!/usr/bin/env bash
# 2라운드 대회 작업: 한 작업이 약 5시간 20분 동안 봇을 돌리고 다음 작업으로 이어 준다. 장부는 claude-round2-arena 브랜치.
set -uo pipefail
L="$RUNNER_TEMP/ledger"; OUT="$L/claude"; begin=$(date +%s); TOTAL="${TOTAL:-19200}"
state() { python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["bot"]["status"])' "$OUT/state.json" 2>/dev/null || echo none; }
push() { for i in $(seq 1 10); do git -C "$L" add -A; git -C "$L" diff --cached --quiet || git -C "$L" commit -qm "라운드2 장부 $(TZ=Asia/Seoul date '+%F %H:%M KST')"; git -C "$L" push -q origin HEAD && return 0; sleep 20; done; echo "::error::장부를 올리지 못함"; return 1; }
ok=1
while :; do
  left=$((TOTAL - $(date +%s) + begin)); [ "$left" -lt 60 ] && break
  python3 claude_round2/bot.py --out "$OUT" --git "$L" --seconds $((left < 1800 ? left : 1800)) --wait "$left" || { ok=0; echo "::error::봇이 멈춤"; sleep 30; }
  s=$(state); [ "$s" = none ] && { echo "대회 시작 전"; echo "again=0" >> "$GITHUB_OUTPUT"; exit 0; }
  python3 claude_round2/audit.py --out "$OUT" --online | cut -c1-600 || true
  [ "$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["ok"])' "$OUT/audit.json")" = True ] || { ok=0; echo "::error::검산 불일치, audit.json 참고"; }
  push
  [ "$s" = running ] || { echo "대회 끝: $s"; echo "again=0" >> "$GITHUB_OUTPUT"; [ "$ok" = 1 ]; exit; }
  # main의 라운드2 코드가 바뀌었으면 새 코드로 넘긴다
  git fetch -q --depth 1 origin +main:refs/remotes/origin/main 2>/dev/null && ! git diff --quiet HEAD refs/remotes/origin/main -- claude_round2 && { echo "새 코드로 넘김"; break; }
done
echo "again=1" >> "$GITHUB_OUTPUT"; [ "$ok" = 1 ]
