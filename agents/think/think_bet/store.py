"""File layout, snapshot store and anchors (shared by picker and grader).

root/
  live/picks.jsonl  live/grades.jsonl     <- the only record that counts publicly
  dev/picks.jsonl   dev/grades.jsonl      <- backtests / development (never public proof)
  test/...                                <- TEST data; refused under the default live root
  snapshots/<league>/<event_id>/<UTC ts>.json   raw+normalised odds snapshots
  snapshots/index.jsonl                   <- hash-chained index (path + sha256 of every snapshot)
  anchors.jsonl                           <- hash-chained daily chain heads (publish these)
"""
from __future__ import annotations
import glob, hashlib, json, os
from . import chain

DEFAULT_ROOT = os.environ.get("THINK_ROOT", "/workspace/think/betting/data")
TRACKS = ("live", "dev", "test")


def ts_compact(iso: str) -> str:
    return iso.replace("-", "").replace(":", "").replace(".", "").replace("Z", "Z")


class Store:
    def __init__(self, root: str | None = None):
        self.root = os.path.abspath(root or DEFAULT_ROOT)
        self.is_default_root = self.root == os.path.abspath("/workspace/think/betting/data")

    def check_track(self, track: str):
        if track not in TRACKS:
            raise ValueError(f"track must be one of {TRACKS}")
        if track == "test" and self.is_default_root:
            raise ValueError("refusing to write TEST data under the real data root; use --root <other dir>")
        if track in ("live",) and os.path.basename(self.root).startswith("demo"):
            raise ValueError("refusing live track under a demo root")

    def picks_path(self, track): return os.path.join(self.root, track, "picks.jsonl")
    def grades_path(self, track): return os.path.join(self.root, track, "grades.jsonl")
    @property
    def index_path(self): return os.path.join(self.root, "snapshots", "index.jsonl")
    @property
    def anchors_path(self): return os.path.join(self.root, "anchors.jsonl")

    # ------------------------------------------------------------ snapshots
    def save_snapshot(self, snap: dict) -> dict:
        """Write a snapshot file (never overwritten) and add it to the chained index."""
        fetched = snap["fetched_at"]
        d = os.path.join(self.root, "snapshots", snap["league"], str(snap["event_id"]))
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{ts_compact(fetched)}_{snap['source'].replace(' ', '_')}.json")
        data = json.dumps(snap, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        if os.path.exists(path):
            raise FileExistsError(path)
        with open(path, "xb") as f:
            f.write(data)
            f.flush(); os.fsync(f.fileno())
        sha = hashlib.sha256(data).hexdigest()
        rel = os.path.relpath(path, self.root)
        chain.append(self.index_path, {"created_at": chain.utcnow_iso(), "kind": "snapshot", "path": rel,
                                       "sha256": sha, "league": snap["league"], "event_id": str(snap["event_id"]),
                                       "fetched_at": fetched, "source": snap["source"]})
        return {"path": rel, "sha256": sha, "fetched_at": fetched, "source": snap["source"]}

    def list_snapshots(self, league: str, event_id: str) -> list[dict]:
        """All snapshots for an event as parsed dicts (with '_path'), sorted by fetched_at."""
        out = []
        for p in glob.glob(os.path.join(self.root, "snapshots", league, str(event_id), "*.json")):
            with open(p, "rb") as f:
                raw = f.read()
            s = json.loads(raw)
            s["_path"] = os.path.relpath(p, self.root)
            s["_sha256"] = hashlib.sha256(raw).hexdigest()
            out.append(s)
        out.sort(key=lambda s: s["fetched_at"])
        return out

    def verify_snapshots(self) -> tuple[bool, list[str]]:
        ok, probs, _ = chain.verify(self.index_path)
        probs = list(probs)
        for r in chain.read_records(self.index_path):
            p = os.path.join(self.root, r["path"])
            if not os.path.exists(p):
                probs.append(f"snapshot missing: {r['path']}"); continue
            with open(p, "rb") as f:
                if hashlib.sha256(f.read()).hexdigest() != r["sha256"]:
                    probs.append(f"snapshot modified: {r['path']}")
        return (not probs), probs
