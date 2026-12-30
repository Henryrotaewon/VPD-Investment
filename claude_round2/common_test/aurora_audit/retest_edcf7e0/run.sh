#!/usr/bin/env bash
# 오로라의 edcf7e0 재검증 시험 셋의 사본을 지금 코드로 돌린다. 원본: MAGI-Microstructure b118efe, chatgpt_aurora/main_round/audit_claude_edcf7e0_20261230
# 앞의 둘은 원본 그대로, 환율 시험은 [Claude]로 표시한 한 줄만 바꿈. 결과는 results/
set -uo pipefail
cd "$(dirname "$0")"; here=$PWD; root=$(cd ../../.. && pwd); t=$(mktemp -d); trap 'rm -rf "$t"' EXIT; export PYTHONDONTWRITEBYTECODE=1
mkdir "$t/target"; cp "$root"/*.py "$root"/*.json "$root"/*.sh "$t/target/"; cp "$root/../.github/workflows/claude-round2.yml" "$t/target/workflow.yml"; cd "$t"
python3 "$here/audit_remote_handoff_edcf.py" > "$here/results/remote_handoff.jsonl" 2>&1
PYTHONPATH="$t/target:$here/.." python3 "$here/audit_assessment_boundary_edcf.py" > "$here/results/assessment_boundary.jsonl" 2>&1
PYTHONPATH="$t/target" python3 "$here/audit_residual_fx_tier_edcf.py" > "$here/results/residual_fx_tier.jsonl" 2>&1
