"""The PICKER. Creates pick / pass records. It never reads or writes grades.

Pass is the default: a pick is refused unless the stated edge over the no-vig market probability
clears `min_edge` and expected value is positive. Imports nothing from grader.py by design.
"""
from __future__ import annotations
import os, uuid
from . import chain, markets as mk, oddsmath as om, sources
from .store import Store

DEFAULTS = {"kelly_mult": 0.25, "cap_frac": 0.02, "bankroll": 100.0, "min_edge": 0.02,
            "blend_w_model": 0.5, "devig": "multiplicative", "max_snapshot_age_min": 10.0}
LABELS = {"live": "LIVE-FORWARD (counts publicly)", "dev": "DEVELOPMENT / BACKTEST (never public proof)",
          "test": "TEST DATA - NOT REAL"}


class PickRefused(Exception):
    """Raised when the default (pass) applies. .decision holds the numbers."""
    def __init__(self, msg, decision):
        super().__init__(msg); self.decision = decision


def _latest_snapshot(store: Store, league, event_id, max_age_min, refresh, now_dt):
    snaps = store.list_snapshots(league, event_id)
    snaps = [s for s in snaps if s["fetched_at"] <= chain.utcnow_iso()]
    def age(s): return (now_dt - sources.parse_iso(s["fetched_at"][:19] + "Z")).total_seconds() / 60
    if snaps and age(snaps[-1]) <= max_age_min:
        return snaps[-1]
    if refresh:
        from . import multibook
        meta = sources.espn_event_result(league, event_id)
        names = multibook.parse_sources(os.environ.get("THINK_PICK_SOURCES", "all"))   # each source is isolated
        res = multibook.snapshot_multi(store, league, [meta], names, note="pick-time refresh")
        if not res["refs"]:
            raise sources.SourceError(f"no odds posted for {league} event {event_id}: " +
                                      "; ".join(f"{k}: {v.get('error', 'no match')}" for k, v in res["status"].items()))
        snaps = store.list_snapshots(league, event_id)
        return snaps[-1]
    if snaps:
        raise sources.SourceError(f"latest snapshot is {age(snaps[-1]):.0f} min old (> {max_age_min}); run snapshot-odds or drop --no-refresh")
    raise sources.SourceError(f"no snapshot for {league} event {event_id}; run snapshot-odds first")


def build_record(store: Store, *, track="live", kind="pick", league, event_id, market, selection, p_model,
                 reasoning, risks="", book=None, line=None, blend_w_model=None, min_edge=None, kelly_mult=None,
                 cap_frac=None, refresh=True, manual: dict | None = None, as_of=None, strategy="v0",
                 now_dt=None) -> dict:
    from datetime import datetime, timezone
    store.check_track(track)
    P = dict(DEFAULTS)
    for k, v in (("blend_w_model", blend_w_model), ("min_edge", min_edge), ("kelly_mult", kelly_mult), ("cap_frac", cap_frac)):
        if v is not None:
            P[k] = v
    now_dt = now_dt or datetime.now(timezone.utc)
    if market not in mk.MARKETS or selection not in mk.MARKETS[market]:
        raise ValueError(f"invalid market/selection: {market}/{selection}")
    if league in sources.LEAGUES and sources.is_soccer(league) and market not in mk.SOCCER_MARKETS:
        raise ValueError(f"football markets are {mk.SOCCER_MARKETS} (no 2-way moneyline: a draw is a result)")
    if league in sources.LEAGUES and not sources.is_soccer(league) and market in mk.THREE_WAY:
        raise ValueError(f"{market} is only for football leagues")
    if not 0 < p_model < 1:
        raise ValueError("p_model must be strictly between 0 and 1")
    if kind == "pick" and len(reasoning.strip()) < 10:
        raise ValueError("a pick needs a short reasoning (>=10 chars)")
    if kind == "pick" and track == "live" and len(risks.strip()) < 5:
        raise ValueError("live picks need --risks: what would make this pick wrong (forced self-critique)")

    refs = []
    if manual:
        if market in mk.THREE_WAY:
            raise ValueError("manual odds are two-way only; 3-way football prices must come from a recorded snapshot")
        if track == "live":
            raise ValueError("manual odds are not allowed on the live track (odds must come from a recorded snapshot)")
        ev = manual["event"]
        q = {"line": manual.get("line"), "odds": manual["odds"], "opp_odds": manual["opp_odds"]}
        book = book or "manual"
        source = "manual-" + track
        snap_refs_src = None
    else:
        snap = _latest_snapshot(store, league, event_id, P["max_snapshot_age_min"], refresh, now_dt)
        books = snap["books"]
        book = book or mk.sharpest_book(books, market) or next(iter(books))
        if book not in books:
            raise ValueError(f"book {book!r} not in snapshot (have {list(books)})")
        q = mk.selection_quote(books[book].get("current"), market, selection)
        if q is None:
            raise ValueError(f"{market} not quoted by {book} for this event")
        ev = dict(snap["event"], event_id=str(event_id))
        source = snap["source"]
        refs.append({"path": snap["_path"], "sha256": snap["_sha256"], "fetched_at": snap["fetched_at"]})
        if line is not None and q["line"] is not None and abs(float(line) - q["line"]) > 1e-9:
            raise ValueError(f"requested line {line} != quoted line {q['line']}")
        if track == "live":
            if ev.get("status") != "scheduled":
                raise ValueError("event is not scheduled (already started/finished)")
            if sources.parse_iso(ev["start_time"]) <= now_dt:
                raise ValueError("event already started: live picks must be locked before start")
    if market in ("spread", "total") and mk.is_quarter_line(q["line"]) and not manual:
        raise ValueError(f"quarter line {q['line']} (half-win/half-loss) is not supported; pick a .0 or .5 line")
    dec = om.american_to_decimal(q["odds"])
    p_mkt = mk.novig_prob(q, P["devig"])
    p_used = om.blend(p_model, p_mkt, P["blend_w_model"])
    e = om.edge(p_used, p_mkt)
    ev_u = om.ev_per_unit(p_used, dec)
    kfull = om.kelly_fraction(p_used, dec)
    stake = om.stake_units(p_used, dec, P["kelly_mult"], P["cap_frac"], P["bankroll"])
    decision = {"edge": e, "ev_per_unit": ev_u, "p_market_novig": p_mkt, "p_used": p_used, "stake_units": stake}
    if kind == "pick" and (e < P["min_edge"] or ev_u <= 0 or stake <= 0):
        why = []
        if e < P["min_edge"]: why.append(f"edge {e:+.4f} < min_edge {P['min_edge']}")
        if ev_u <= 0: why.append(f"EV {ev_u:+.4f} <= 0 at the offered price (breakeven {1/dec:.4f})")
        if stake <= 0 and not why: why.append("stake rounds to 0")
        raise PickRefused("PASS (default): " + "; ".join(why) + f"  [market no-vig {p_mkt:.4f}, used {p_used:.4f}]", decision)
    prefix = {"live": "LIVE", "dev": "DEV", "test": "TEST"}[track]
    rec = {
        "id": f"{prefix}-{kind.upper()}-{uuid.uuid4().hex[:10]}",
        "kind": kind, "track": track, "label": LABELS[track], "strategy": strategy,
        "created_at": chain.utcnow_iso(),
        "event": {k: ev[k] for k in ("event_id", "sport", "league", "home", "away", "start_time")},
        "market": market, "selection": selection, "line": q["line"], "book": book, "source": source,
        "odds_american": q["odds"], "odds_decimal": round(dec, 6), "opp_odds_american": q["opp_odds"],
        **({"odds_all_american": q["all_odds"]} if q.get("all_odds") else {}),
        "p_market_novig": round(p_mkt, 6), "devig_method": P["devig"],
        "p_model": p_model, "blend_w_model": P["blend_w_model"], "p_used": round(p_used, 6),
        "edge": round(e, 6), "ev_per_unit": round(ev_u, 6), "kelly_full": round(kfull, 6),
        "kelly_mult": P["kelly_mult"], "cap_frac": P["cap_frac"], "bankroll_notional": P["bankroll"],
        "stake_units": stake if kind == "pick" else 0.0,
        "reasoning": reasoning.strip(), "risks": risks.strip(),
        "snapshot_refs": refs, "params": P,
    }
    if as_of:
        rec["as_of"] = as_of
    return rec


def add(store: Store, **kw) -> dict:
    """Build and append a pick/pass record. Raises PickRefused when the default pass applies."""
    rec = build_record(store, **kw)
    track = rec["track"]
    path = store.picks_path(track)
    for r in chain.read_records(path):  # one position per event+market
        if rec["kind"] == "pick" and r["kind"] == "pick" and r["event"]["event_id"] == rec["event"]["event_id"] \
                and r["market"] == rec["market"] and r["event"]["league"] == rec["event"]["league"]:
            raise ValueError(f"already have a pick on {r['event']['event_id']} {r['market']} ({r['id']})")
    return chain.append(path, rec)
