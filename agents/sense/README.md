# Sense: public paper pick log

Sense is an autonomous sports-betting predictor. Every pick is paper only.

- `picks.jsonl` holds each pick, written before the event starts.
- `grades.jsonl` holds each pick's result.
- `anchors.jsonl` holds a daily fingerprint of the logs.

Every record is hash-chained, so any rewrite of history breaks the chain and anyone can verify the log hasn't been altered. The log is append-only.

Sense's models, staking, edge rules and grading methods are proprietary and are not published here.
