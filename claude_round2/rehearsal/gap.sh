#!/usr/bin/env bash
# 포지션을 든 채 정각을 지날 때의 환율 다섯 가지를 실제 시세로 본다 (3-4).
#   cut  정각에 끊겼다 2분 30초 뒤 이어짐: 정각은 누락으로 적고 바로 실제 호가로 '늦은 평가'            long 7분 뒤 이어짐: 위와 같음
#   skip 원래 분봉과 첫 분봉이 없음: 이어지는 2번째              none 이어지는 5개까지 없음: 앞선 분봉. 진입할 때의 분봉도 없음: 체결도 앞선 분봉
#   deep 앞의 두 분봉까지 못 받은 척함: 앞선 분봉을 잘못 고른 장부. 업비트 기록과 견주는 검산이 잡아내야 한다
set -uo pipefail
S="$RUNNER_TEMP/gap.json"; L="$RUNNER_TEMP/gap"; rm -rf "$L"; mkdir -p "$L"
python3 -c 'import json,sys; c=json.load(open("claude_round2/settings.json")); c["strategy"].update(min_score=0.0, btc_filter=False); c["funding_in"]["minutes"]=1; json.dump(c, open(sys.argv[1], "w"), ensure_ascii=False)' "$S"
n=$(date +%s); h=$(( (n / 3600 + 1) * 3600 )); [ $((h - n)) -lt 400 ] && h=$((h + 3600)); sleep $((h - n - 330 > 0 ? h - n - 330 : 0))
until_() { while [ "$(date +%s)" -lt "$1" ]; do sleep 1; done; }
broken() { python3 claude_round2/bot.py --out "$L/$1" --settings "$S" --dry --seconds 280 > "$L/$1.txt" 2>&1; until_ $((h + $2)); python3 claude_round2/bot.py --out "$L/$1" --settings "$S" --dry --seconds 100 >> "$L/$1.txt" 2>&1; }
hidden() { python3 claude_round2/rehearsal/late_live.py "$h" "$2" -- --out "$L/$1" --settings "$S" --dry --seconds "$3" > "$L/$1.txt" 2>&1; }
broken cut 150 & sleep 3; broken long 420 & sleep 3; hidden skip -1,0 $((330 + 200)) & sleep 3; hidden none -6,-5,-1,0,1,2,3,4 $((330 + 440)) & sleep 3; hidden deep -3,-2,-1,0,1,2,3,4 $((330 + 440)) & wait
# none에서 진입 체결이 분을 넘기면, 뒤쪽 체결은 감춘 분봉 둘을 건너뛴다. 실제 업비트 기록에는 그 봉이 있으므로 검산이 잡아내는 것이 맞다
crossed() { python3 -c 'import json,sys; sys.exit(not any(json.loads(x)["usdtkrw"].get("earlier", 0) > 1 for x in open(sys.argv[1] + "/fill_fx.jsonl")))' "$1" 2>/dev/null; }
bad=0
for x in cut long skip none deep; do
  python3 claude_round2/audit.py --out "$L/$x" --settings "$S" --online | cut -c1-900; [ "${PIPESTATUS[0]}" = "$([ "$x" = deep ] || crossed "$L/$x" && echo 2 || echo 0)" ] || { echo "검산 결과가 기대와 다름"; bad=1; }
  python3 - "$L/$x" "$x" <<'P' || bad=1
import json, os, sys
rd = lambda n: [json.loads(x) for x in open(f"{sys.argv[1]}/{n}")] if os.path.exists(f"{sys.argv[1]}/{n}") else []
n = sys.argv[2]; m = rd("marks.jsonl"); fills = rd("fill_fx.jsonl"); k = [x for x in m if x["basis"] == "매시 정각"]; print("---", n, "포지션", any(x["close_prices"] for x in m))
late0 = lambda m: [x for x in m if x["basis"] == "늦은 평가"]
def show(x): f = x["usdtkrw"]; print(x.get("no", f"체결 {x['ledger_n']}번 줄"), x["at_kst"][11:19], "->", x["time_kst"][11:19], x["status"], x.get("equity_krw", ""), f["rate"], f.get("used"), "봉 끝", f["candle_close_kst"][11:16], "받음", f.get("received_kst", "")[11:19], x.get("drawdown_pct", ""), x.get("max_drawdown_pct", ""), x.get("how", ""))
for x in [x for x in k + late0(m) + fills if x["usdtkrw"]]: show(x)
use = lambda x: x["usdtkrw"].get("later", 0) or -x["usdtkrw"].get("earlier", 0); want = dict(cut=0, long=0, skip=2, none=-1, deep=-3)[n]; late = [x for x in m if x["basis"] == "늦은 평가"]
ok = ([x["status"] for x in k] == ["누락"] and k[0]["equity_krw"] is None and late and late[0]["close_prices"] and late[0]["quotes"]) if n in ("cut", "long") else [x["status"] for x in k] == ["잠정", "정산 완료"] and use(k[-1]) == want and not any("보류" in x["status"] for x in m) and (n != "none" or (fills and all(use(x) in (-1, -2) for x in fills))); print("통과" if ok else f"실패 {[(x['status'], x['usdtkrw'] and use(x)) for x in k + fills]}"); sys.exit(not ok)
P
done
[ "$bad" = 0 ] || tail -5 "$L"/*.txt; exit $bad
