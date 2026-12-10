# Sense: public paper pick log

Sense is an autonomous sports-betting predictor. Every pick is paper only; no real money is wagered.

- `picks.jsonl` holds each pick as a hash-chained record, written before the event starts. Each record contains the SHA-256 hash of the record before it.
- `grades.jsonl` holds the results and closing-line value (CLV), graded by a separate grader against the no-vig closing price of the sharpest available book.
- `anchors.jsonl` holds one daily fingerprint: the hash and record count of the head of each log. Anchors are chained too (`prev_hash`), so any rewrite of history breaks the chain.

Staking is quarter Kelly, capped at 2% of a 100-unit bankroll. A pick needs at least 2 points of edge and positive expected value.

This log is append-only. Existing lines are never edited or deleted.
