#!/usr/bin/env bash
# 본선 작업을 짧은 라운드 셋으로 줄여 실제 시세로 돌린다. 작업 하나를 3분 남짓으로 줄여, 라운드 도중과 쉬는 시간에 작업이 바뀌는 것까지 시험한다.
set -uo pipefail
export SETTINGS="$RUNNER_TEMP/rehearsal.json"
python3 - "$SETTINGS" <<'P'
import json, os, sys, time, datetime as D
c = json.load(open("claude_round2/settings.json")); K = D.timezone(D.timedelta(hours=9)); t = int(time.time()) + 150; t -= t % 60; iso = lambda x: D.datetime.fromtimestamp(x, K).isoformat()
for i, r in enumerate(c["rounds"]): a = t + i * 600; r["start_kst"], r["end_kst"] = iso(a), iso(a + 420)      # 7분 라운드, 3분 쉼
c["funding_in"]["minutes"] = 1; c["close_before_end_s"] = 45; c["strategy"].update(min_score=0.0, btc_filter=False)      # 예행에서는 언제나 진입하게 해 종료 정리까지 본다
if os.environ.get("CLARIFY"): c["clarify"].update(json.loads(os.environ["CLARIFY"]))
json.dump(c, open(sys.argv[1], "w"), ensure_ascii=False, indent=1); print([(r["start_kst"], r["end_kst"]) for r in c["rounds"]])
P
rm -rf "$RUNNER_TEMP"/ledger/round*
python3 claude_round2/rehearsal/fx_live.py > "$RUNNER_TEMP/fx.txt" 2>&1 & live=$!
for job in $(seq 1 20); do
  export GITHUB_OUTPUT="$RUNNER_TEMP/out$job"; : > "$GITHUB_OUTPUT"; echo "=== 작업 $job $(TZ=Asia/Seoul date +%T)"
  TOTAL=200 EDGE=60 EXTRA=--dry claude_round2/run_contest.sh | cut -c1-700; a=$(tail -1 "$GITHUB_OUTPUT"); echo "=== 작업 $job 끝 $(TZ=Asia/Seoul date +%T) $a"; [ "$a" = again=1 ] || break
done
python3 claude_round2/rehearsal/verify.py "$RUNNER_TEMP/ledger" "$SETTINGS"; a=$?; wait "$live"; b=$?; cat "$RUNNER_TEMP/fx.txt"; [ "$a$b" = 00 ]
