#!/usr/bin/env bash
# 자체 시험을 묶음별로 나란히 돌린다. 하나라도 실패하면 실패.
cd "$(dirname "$0")"; export PYTHONDONTWRITEBYTECODE=1; d=$(mktemp -d); ids=()
all=$(python3 - <<'P'
import sys, unittest
def names(s):
    for x in s:
        if isinstance(x, unittest.TestSuite): yield from names(x)
        else: yield x.id()
for n in sorted(set(names(unittest.defaultTestLoader.discover(".")))): print(n)
P
) || exit 1
for i in 0 1 2 3; do mapfile -t t < <(echo "$all" | awk "NR % 4 == $i"); python3 -m unittest "${t[@]}" > "$d/$i" 2>&1 & ids+=($!); done
bad=0; for p in "${ids[@]}"; do wait "$p" || bad=1; done
n=$(cat "$d"/* | sed -n 's/^Ran \([0-9]*\) tests.*/\1/p' | paste -sd+); n=$((${n:-0})); [ "$n" = "$(echo "$all" | wc -l)" ] || bad=1
echo "자체 시험 $n개, $([ $bad = 0 ] && echo 모두 통과 || echo 실패 있음)"; [ $bad = 0 ] || cat "$d"/*; exit $bad
