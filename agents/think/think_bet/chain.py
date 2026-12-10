"""Append-only, hash-chained JSONL log.

Every record is a JSON object with: seq, prev_hash, hash, plus payload fields.
hash = SHA-256 over the canonical JSON of the record *without* its 'hash' field
(so it covers prev_hash, seq and every payload byte). Editing, deleting, inserting
or reordering any record breaks verification. Truncating the tail is caught by
comparing against published anchors (see anchor.py / `think anchor`).
"""
from __future__ import annotations
import fcntl, hashlib, json, os
from datetime import datetime, timezone

GENESIS = "0" * 64


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def compute_hash(record: dict) -> str:
    body = {k: v for k, v in record.items() if k != "hash"}
    return hashlib.sha256(canonical(body)).hexdigest()


def read_records(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise ValueError(f"{path}:{i}: unparseable line ({e})")
    return out


def head(path: str) -> tuple[int, str]:
    recs = read_records(path)
    if not recs:
        return 0, GENESIS
    return recs[-1]["seq"], recs[-1]["hash"]


def append(path: str, payload: dict) -> dict:
    """Append a record (locked, fsynced). Returns the full record written."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a+", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.seek(0)
            last = None
            for line in f:
                if line.strip():
                    last = line
            if last:
                prev = json.loads(last)
                seq, prev_hash = prev["seq"] + 1, prev["hash"]
            else:
                seq, prev_hash = 1, GENESIS
            rec = dict(payload)
            for reserved in ("seq", "prev_hash", "hash"):
                if reserved in rec:
                    raise ValueError(f"payload may not set '{reserved}'")
            rec["seq"] = seq
            rec["prev_hash"] = prev_hash
            rec["hash"] = compute_hash(rec)
            f.seek(0, os.SEEK_END)
            f.write(json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
    return rec


def verify(path: str) -> tuple[bool, list[str], int]:
    """Verify a chain. Returns (ok, problems, n_records)."""
    problems: list[str] = []
    try:
        recs = read_records(path)
    except ValueError as e:
        return False, [str(e)], 0
    prev_hash, prev_ts = GENESIS, None
    for i, r in enumerate(recs, 1):
        if r.get("seq") != i:
            problems.append(f"record #{i}: seq is {r.get('seq')} (expected {i}) - record removed/inserted/reordered")
        if r.get("prev_hash") != prev_hash:
            problems.append(f"record #{i}: prev_hash does not match previous record's hash")
        if compute_hash(r) != r.get("hash"):
            problems.append(f"record #{i} (id={r.get('id')}): content does not match its hash - record was edited")
        ts = r.get("created_at")
        if prev_ts and ts and ts < prev_ts:
            problems.append(f"record #{i}: created_at goes backwards in time")
        prev_hash = r.get("hash", "")
        prev_ts = ts or prev_ts
    return (not problems), problems, len(recs)
