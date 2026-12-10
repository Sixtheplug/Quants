#!/usr/bin/env bash
# OPTIONAL closing-line recorder (not started automatically). Football games starting within 2h, every 10 min, all four keyless
# sources. No model usage, no bets. One failing source is logged and skipped; the loop never exits on a failure.
cd "$(dirname "$0")" || exit 1
mkdir -p data
while true; do
  echo "[$(date -Is)] snapshot-odds" >> data/snapshot_loop.log
  timeout 300 ./think snapshot-odds --league eng.1 esp.1 fra.1 uefa.champions --source all --within-hours 2 >> data/snapshot_loop.log 2>&1
  echo "[$(date -Is)] exit=$?" >> data/snapshot_loop.log
  sleep 600
done
