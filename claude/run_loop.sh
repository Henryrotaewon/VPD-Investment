#!/usr/bin/env bash
# 깃허브 예약(cron)은 몇 시간씩 늦거나 빠지므로, 한 작업이 10분마다 돌며 다음 작업으로 이어 준다.
# 쓰는 곳은 claude-arena 브랜치 하나. 대결이 끝나면 이어 주지 않고 멈춘다.
set -uo pipefail
LEDGER="$RUNNER_TEMP/ledger"
LOOP_SECONDS="${LOOP_SECONDS:-19200}"      # 5시간 20분 (작업 한도 6시간보다 짧게)
INTERVAL="${INTERVAL:-600}"
ENGINE="${ENGINE:-python3 claude/engine.py}"
AUDIT="${AUDIT:-python3 claude/audit.py}"
FUTURES="${FUTURES:-python3 claude/futures_check.py}"
begin=$(date +%s); last_ok=1

status() { python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["status"])' "$LEDGER/claude/briefing.json" 2>/dev/null || echo none; }

while true; do
  # 원격 장부에서 시작한다. 올리지 못한 실행은 남기지 않는다
  if git fetch -q origin +claude-arena:refs/remotes/origin/claude-arena 2>/dev/null; then git -C "$LEDGER" reset -q --hard refs/remotes/origin/claude-arena; git -C "$LEDGER" clean -fdq; fi
  if $ENGINE --out "$LEDGER/claude" > "$RUNNER_TEMP/engine.log" 2>&1; then
    tail -n 3 "$RUNNER_TEMP/engine.log"
    if $AUDIT --out "$LEDGER/claude"; then last_ok=1; else last_ok=0; echo "::error::검산 불일치, briefing.json의 audit 참고"; fi
    $FUTURES --out "$LEDGER/claude" || true      # 전날 선물 자료와 대조, 결과는 다음 실행의 briefing.json에 실림
    git -C "$LEDGER" add claude
    if ! git -C "$LEDGER" diff --cached --quiet; then
      git -C "$LEDGER" commit -qm "Claude paper arena $(TZ=Asia/Seoul date '+%F %H:%M KST')"
      ok=0; for i in 1 2 3; do git -C "$LEDGER" push -q origin claude-arena && ok=1 && break; sleep 5; done
      [ "$ok" = 1 ] || echo "::error::장부를 올리지 못함"
    fi
  else
    last_ok=0; echo "::error::엔진 실행 실패"; tail -n 20 "$RUNNER_TEMP/engine.log"
  fi
  s=$(status); echo "$(TZ=Asia/Seoul date '+%F %T') status=$s audit=$last_ok"
  case "$s" in running|none) ;; *) echo "done=1" >> "$GITHUB_OUTPUT"; break;; esac
  now=$(date +%s)
  [ $((now - begin + INTERVAL)) -ge "$LOOP_SECONDS" ] && break
  # main의 우리 코드가 바뀌었으면 새 코드로 넘긴다
  if git fetch -q --depth 1 origin +main:refs/remotes/origin/main 2>/dev/null && ! git diff --quiet HEAD refs/remotes/origin/main -- claude .github/workflows/claude-arena.yml; then
    echo "새 코드로 넘김"; break
  fi
  sleep $((INTERVAL - now % INTERVAL))
done
[ "$last_ok" = 1 ]
