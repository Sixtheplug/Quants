#!/usr/bin/env bash
# Daily integrity run for the PAPER-ONLY betting log: verify -> anchor -> print today's head hashes and record counts.
# The output of this script is what the daily routine sends to the owner. No network, no bets, no money.
# If verify FAILS we stop before anchoring (we never anchor a broken log) and exit 1.
set -u
cd "$(dirname "$0")" || exit 1
ROOT="${THINK_ROOT:-$(pwd)/data}"
export THINK_ROOT="$ROOT"

echo "== Think paper-betting integrity report =="
if ! ./think verify; then
  echo "ANCHOR: skipped (verify failed)"
  exit 1
fi
./think anchor > /dev/null || { echo "ANCHOR: failed"; exit 1; }

python3 - <<'PY'
import os, sys
sys.path.insert(0, os.getcwd())
from think_bet import chain
from think_bet.store import Store
st = Store(os.environ["THINK_ROOT"])
anchors = chain.read_records(st.anchors_path)
print(f"date (UTC): {anchors[-1]['date']}   anchored at: {anchors[-1]['created_at']}")
for name, path in (("picks", st.picks_path("live")), ("grades", st.grades_path("live")), ("anchors", st.anchors_path)):
    n, h = chain.head(path)
    print(f"{name:<8} records={n:<6} head={h}")
PY
