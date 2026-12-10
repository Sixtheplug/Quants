"""Chain verification + daily anchors (chain heads for publication)."""
from __future__ import annotations
import os
from . import chain
from .store import Store, TRACKS
from .sources import parse_iso


def verify_all(store: Store, tracks=TRACKS) -> tuple[bool, list[str]]:
    import os
    lines, ok_all = [], True
    for t in tracks:
        pp, gp = store.picks_path(t), store.grades_path(t)
        if not (os.path.exists(pp) or os.path.exists(gp)):
            continue
        ok, probs, n = chain.verify(pp)
        lines.append(f"[{t}] picks.jsonl: {n} records, chain {'OK' if ok else 'BROKEN'}")
        lines += [f"    ! {p}" for p in probs]
        ok_all &= ok
        picks = {}
        try:
            picks = {r["id"]: r for r in chain.read_records(pp)}
        except ValueError:
            pass
        for r in picks.values():
            if r.get("track") != t:
                ok_all = False; lines.append(f"    ! {r['id']}: track field {r.get('track')} != log {t}")
            if t == "live":
                if r["created_at"] >= r["event"]["start_time"][:19] + "Z":
                    ok_all = False; lines.append(f"    ! {r['id']}: created_at is not before event start (not a locked forward pick)")
                if r.get("source", "").startswith("manual") or not r.get("snapshot_refs"):
                    ok_all = False; lines.append(f"    ! {r['id']}: live pick without recorded snapshot refs")
        ok, probs, n = chain.verify(gp)
        lines.append(f"[{t}] grades.jsonl: {n} records, chain {'OK' if ok else 'BROKEN'}")
        lines += [f"    ! {p}" for p in probs]
        ok_all &= ok
        try:
            grades = chain.read_records(gp)
        except ValueError:
            grades = []
        for g in grades:  # cross-chain check: grade must reference the exact pick content
            p = picks.get(g["pick_id"])
            if p is None:
                ok_all = False; lines.append(f"    ! grade {g['id']}: pick {g['pick_id']} not found")
            elif p["hash"] != g["pick_hash"]:
                ok_all = False; lines.append(f"    ! grade {g['id']}: pick hash differs from the pick recorded at grading time")
            elif g["created_at"] < p["created_at"]:
                ok_all = False; lines.append(f"    ! grade {g['id']}: graded before the pick existed")
    import os as _os
    if _os.path.exists(store.index_path):
        ok, probs = store.verify_snapshots()
        lines.append(f"[snapshots] index + files: {'OK' if ok else 'BROKEN'}")
        lines += [f"    ! {p}" for p in probs]
        ok_all &= ok
    if _os.path.exists(store.anchors_path):
        ok, probs, n = chain.verify(store.anchors_path)
        lines.append(f"[anchors] {n} anchors, chain {'OK' if ok else 'BROKEN'}")
        lines += [f"    ! {p}" for p in probs]
        ok_all &= ok
        for a in chain.read_records(store.anchors_path):
            for name, (seq, h) in a["heads"].items():
                path = _path_for(store, name)
                recs = chain.read_records(path)
                if len(recs) < seq or (seq > 0 and recs[seq - 1]["hash"] != h):
                    ok_all = False
                    lines.append(f"    ! anchor {a['date']} {name}: head #{seq} {h[:12]}... not found in chain "
                                 f"(log truncated or rewritten after it was anchored)")
    return ok_all, lines


def _path_for(store: Store, name: str) -> str:
    kind, _, track = name.partition(":")
    return {"picks": store.picks_path, "grades": store.grades_path}[kind](track) if track else store.index_path


def anchor(store: Store, tracks=("live",)) -> dict:
    """Write today's chain heads to anchors.jsonl (also returns them). Publish this file/line externally."""
    heads = {}
    for t in tracks:
        heads[f"picks:{t}"] = list(chain.head(store.picks_path(t)))
        heads[f"grades:{t}"] = list(chain.head(store.grades_path(t)))
    heads["snapshots"] = list(chain.head(store.index_path))
    now = chain.utcnow_iso()
    last = chain.read_records(store.anchors_path)[-1:] if os.path.exists(store.anchors_path) else []
    if last and last[0]["date"] == now[:10] and last[0]["heads"] == heads:
        return last[0]          # idempotent: same UTC day and nothing changed since the last anchor -> no duplicate record
    return chain.append(store.anchors_path, {"created_at": now, "date": now[:10], "kind": "anchor", "heads": heads})
