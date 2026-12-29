#!/usr/bin/env bash
# 전송 시간을 줄이지 않고, 돈이 도착하기 전에는 거래가 없고 도착한 뒤에 첫 진입이 있는지 실제 시세로 본다. 언제나 진입하게 문턱만 낮춘다.
set -uo pipefail
S="$RUNNER_TEMP/arrive.json"; D="$RUNNER_TEMP/ledger/arrive"; rm -rf "$D"
python3 -c 'import json,sys; c=json.load(open("claude_round2/settings.json")); c["strategy"].update(min_score=0.0, btc_filter=False); json.dump(c, open(sys.argv[1], "w"), ensure_ascii=False)' "$S"
python3 claude_round2/bot.py --out "$D" --settings "$S" --dry --seconds "${1:-1200}"
python3 claude_round2/audit.py --out "$D" --settings "$S" --online || exit 1
python3 - "$D" <<'P'
import json, sys
r = [json.loads(x) for x in open(sys.argv[1] + "/ledger.jsonl")]; f = lambda k: next((x for x in r if x["kind"] == k), None); a, o, i, s = r[0], f("transfer_out"), f("transfer_in"), f("swap")
for x in (a, o, i, s): print(x and (x["time_kst"], x["kind"]))
ok = o["minutes"] == 15 and i["ms"] - o["ms"] >= 900_000 and s and s["ms"] >= i["ms"]; print("시작부터 도착까지", round((i["ms"] - a["ms"]) / 60_000, 2), "분, 첫 진입까지", round((s["ms"] - a["ms"]) / 60_000, 2), "분", "맞음" if ok else "틀림"); sys.exit(not ok)
P
