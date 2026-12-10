# Think: paper-only football betting log

**Paper only. No real bets, no money, no sign-ups, no accounts.** Every pick is a forecast that is scored against the market.
Nothing here is betting advice.

The goal is a public record that can be checked by anyone: picks written *before* kickoff, graded afterwards by a separate
process, and fingerprinted every day.

## What is logged
| file | what it holds |
|---|---|
| `data/live/picks.jsonl` | One line per paper pick or explicit pass. Written before kickoff, from a stored odds snapshot. |
| `data/live/grades.jsonl` | One line per graded pick: result, profit in paper units, closing line value (CLV). Written by a separate grader. |
| `data/anchors.jsonl` | One line per day: the head hash and record count of each log. |
| `data/snapshots/` | The raw odds snapshots the picks were taken from (write-once) and their hash-chained `index.jsonl`. |

Both live logs start empty. Nothing is ever edited or deleted: the logs are append-only.

## What a pick contains
League, match, market, selection, the odds and book taken, the market's no-vig probability, our probability, the edge, a
paper stake (quarter-Kelly, capped at 2 units of a notional 100-unit bankroll), our reasoning, a **required "risks" note
(what would make this wrong)**, and the snapshot file + SHA-256 the odds came from. A pick is refused unless our edge over the
no-vig market is at least 2 points. Passing is the default.

Football coverage: Premier League (`eng.1`), La Liga (`esp.1`), Ligue 1 (`fra.1`) and Champions League (`uefa.champions`).
Markets: 3-way result (`moneyline_3way`: home / draw / away), goal totals (`total`) and handicaps (`spread`, half-goal lines
only). Everything settles on 90 minutes plus stoppage time; extra time and penalties do not count.

## How the integrity works
1. **Hash chain.** Each line has `seq`, `prev_hash` and `hash`. `hash` is the SHA-256 of the line's JSON without the `hash` field
   (keys sorted, separators `,` and `:`, UTF-8). Edit, delete, insert or reorder any line and every later hash breaks.
2. **Locked forward.** A live pick must reference a stored odds snapshot, the match must still be scheduled, and the timestamp
   comes from the system clock and must be before kickoff. `verify` re-checks all of it.
3. **Picker and grader are separate code.** The grader opens the picks read-only. Each grade embeds the hash of the pick it
   scores, so changing a pick later is caught even if someone re-hashes the pick log.
4. **Daily anchors.** A chain alone cannot show that its last lines were cut off. Every day the head hash and count of each log
   are written to `anchors.jsonl` (itself chained) and sent to the owner. `verify` fails if an anchored head is missing from a
   log. Compare the anchors in this repo's git history with the logs: they must agree.
5. **Grading.** CLV = (no-vig closing probability x our decimal odds) - 1, using the sharpest available book at the last snapshot
   before kickoff (or the provider's own close). Closing prices only count if they are fresh; stale ones are flagged and excluded.

## Verify it yourself
Python 3 only, no packages.
```
git clone https://github.com/Sixtheplug/Quants && cd Quants/agents/think
./think --root data verify        # all chains, snapshots, anchors
./run_tests.sh                    # offline tests
```
Or check one log with no repo code at all:
```python
import json, hashlib, sys
prev, n = "0" * 64, 0
for n, line in enumerate(open(sys.argv[1]), 1):
    r = json.loads(line); h = r.pop("hash")
    body = json.dumps(r, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    assert r["seq"] == n and r["prev_hash"] == prev and hashlib.sha256(body).hexdigest() == h, f"broken at line {n}"
    prev = h
print("OK", n, "records, head", prev)
```
Run it as `python3 check.py data/live/picks.jsonl` (same for `grades.jsonl` and `anchors.jsonl`).

## Commands
```
./think snapshot-odds --league eng.1 esp.1 fra.1 uefa.champions --source all --days 2   # record odds from 4 keyless sources
./think pick --league eng.1 --event <espn id> --market moneyline_3way --selection draw --p-model 0.30 --reasoning "..." --risks "..."
./think grade        # after the matches: results + CLV
./think report       # record, CLV, log loss / Brier vs the market
./think verify       # check everything
./think anchor       # write today's heads to anchors.jsonl
./daily.sh           # verify, then anchor, then print the head hashes and record counts
```
Odds sources (all keyless, logged-out): ESPN (DraftKings and bet365), Polymarket, Ladbrokes, Stake. Results: ESPN.
Football has no proper closing line unless snapshots are taken close to kickoff, so run `snapshot_loop.sh` on match days.

## Known limits
* The integrity is only as strong as the public copy of `anchors.jsonl` and the logs. Publish them to git every day.
* Both code paths run as one OS user on one machine; the separation is in code, not in permissions.
* No Pinnacle (needs a paid key). The sharpest keyless benchmark is Polymarket, then DraftKings.
* No Olympic sports: no free keyless odds and results source was found for them.
* Asian quarter lines (x.25 / x.75) are not supported; they would settle as half-wins or half-losses.
* Team names are matched across books by name similarity; a book's match can be missed, but it cannot be mismatched silently
  because both teams and the kickoff time must agree.
