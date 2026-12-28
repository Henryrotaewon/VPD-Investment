#!/usr/bin/env bash
# 장부 브랜치를 $RUNNER_TEMP/ledger 에 연다. 없으면 빈 브랜치로 만든다. 사용: open_ledger.sh 브랜치이름
set -euo pipefail
b="$1"
git config user.name 'github-actions[bot]'; git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
set +e; git ls-remote --exit-code --heads origin "$b" >/dev/null; rc=$?; set -e
if [ "$rc" = 0 ]; then git fetch -q --depth 1 origin "$b"; git worktree add -q -B "$b" "$RUNNER_TEMP/ledger" FETCH_HEAD
elif [ "$rc" = 2 ]; then git worktree add -q --orphan -b "$b" "$RUNNER_TEMP/ledger"
else echo "장부 브랜치를 확인하지 못함"; exit 1; fi
