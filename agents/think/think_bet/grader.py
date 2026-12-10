"""The GRADER. Independent of the picker.

* Reads picks.jsonl READ-ONLY (never edits or appends to it).
* Gets final results from a results source (ESPN summary JSON; football = 90 min + stoppage time, extra time / penalties excluded, or a JSON file for tests/dev).
* Gets closing lines from the odds snapshot archive (last snapshot at/before start time) and,
  when that is stale, from the provider's own recorded close (ESPN/DraftKings 'close').
* Writes grades to its own hash-chained grades.jsonl. Each grade embeds the pick's hash, so a
  later edit of a pick is detectable from the grade as well as from the pick chain.
Imports nothing from picker.py by design.
"""
from __future__ import annotations
import json
from datetime import datetime, timezone
from . import chain, markets as mk, oddsmath as om, sources
from .store import Store

FRESH_CLOSE_MIN = 15.0   # a snapshot within this many minutes of start counts as "the close"
# approx. probability change per point of line (linear approximation near the middle; documented in README)
LINE_SLOPE = {("nba", "spread"): 0.033, ("nba", "total"): 0.022, ("nfl", "spread"): 0.029, ("nfl", "total"): 0.030,
              ("ncaab", "spread"): 0.030, ("ncaab", "total"): 0.022, ("ncaaf", "spread"): 0.027,
              ("ncaaf", "total"): 0.028, ("wnba", "spread"): 0.033, ("wnba", "total"): 0.022}
# football: probability moved per GOAL of line (P(exact margin/total) near the middle is ~0.20-0.25); rough, tagged line_adjusted
SOCCER_SLOPE = {"spread": 0.24, "total": 0.21}
DEFAULT_SLOPE = 0.03


def line_slope(league: str, market: str) -> float:
    if league in sources.LEAGUES and sources.is_soccer(league) and market in SOCCER_SLOPE:
        return SOCCER_SLOPE[market]
    return LINE_SLOPE.get((league, market), DEFAULT_SLOPE)


def file_results_source(path: str):
    """results.json: {"<event_id>": {"status":"final","home_score":110,"away_score":104}}  (dev/test only)"""
    with open(path) as f:
        data = json.load(f)
    def get(league, event_id):
        r = data.get(str(event_id))
        if r is None:
            return {"status": "scheduled"}
        return r
    return get


def espn_results_source(league, event_id):
    return sources.espn_event_result(league, event_id)


def _quote_from(snap_or_close_markets, market, selection):
    return mk.selection_quote(snap_or_close_markets, market, selection)


def find_close(store: Store, pick: dict, fetch_provider_close: bool, now_dt):
    """Return (close_dict | None, crosscheck | None). See module docstring for the rule."""
    ev = pick["event"]
    start = ev["start_time"]
    snaps = store.list_snapshots(ev["league"], ev["event_id"])
    book, market, sel = pick["book"], pick["market"], pick["selection"]

    pre = []
    for s in snaps:
        if s["fetched_at"][:19] + "Z" <= start and book in s["books"]:
            q = _quote_from(s["books"][book].get("current"), market, sel)
            if q:
                pre.append((s, q))
    snap_close = None
    if pre:
        s, q = pre[-1]
        stale = (sources.parse_iso(start) - sources.parse_iso(s["fetched_at"][:19] + "Z")).total_seconds() / 60
        snap_close = {"source": "snapshot_last_before_start", "snapshot_path": s["_path"], "snapshot_sha256": s["_sha256"],
                      "fetched_at": s["fetched_at"], "staleness_min": round(stale, 2), "quote": q}

    def provider():
        cands = [s for s in snaps if book in s["books"] and s["books"][book].get("close")]
        if not cands and fetch_provider_close and sources.LEAGUES.get(ev["league"]):
            try:
                meta = {"event_id": ev["event_id"], "league": ev["league"], "sport": ev["sport"], "home": ev["home"],
                        "away": ev["away"], "start_time": start, "status": "final"}
                sources.snapshot_espn_event(store, meta, note="post-event fetch for provider close (grader)")
                snaps2 = store.list_snapshots(ev["league"], ev["event_id"])
                cands = [s for s in snaps2 if book in s["books"] and s["books"][book].get("close")]
            except sources.SourceError:
                cands = []
        for s in reversed(cands):
            q = _quote_from(s["books"][book]["close"], market, sel)
            if q:
                return {"source": "espn_provider_close", "snapshot_path": s["_path"], "snapshot_sha256": s["_sha256"],
                        "fetched_at": s["fetched_at"], "staleness_min": 0.0, "quote": q}
        return None

    if snap_close and snap_close["staleness_min"] <= FRESH_CLOSE_MIN:
        close, other = snap_close, None
        if fetch_provider_close:
            other = provider()
    else:
        prov = provider()
        if prov:
            close, other = prov, snap_close
        elif snap_close:
            close, other = dict(snap_close, quality="stale"), None
        else:
            return None, None
    close.setdefault("quality", "ok")
    return close, other


def find_sharp_close(store: Store, pick: dict):
    """Benchmark close from the SHARPEST book that quotes the pick's market in the last pre-start snapshot (must be
    within FRESH_CLOSE_MIN of start). Order: markets.BOOK_RANK (Pinnacle > polymarket > DraftKings > ... > Stake).
    Returns None if no fresh snapshot, so callers fall back to the pick book's own close."""
    ev = pick["event"]
    start = ev["start_time"]
    pre = [s for s in store.list_snapshots(ev["league"], ev["event_id"]) if s["fetched_at"][:19] + "Z" <= start]
    if not pre:
        return None
    s = pre[-1]
    stale = (sources.parse_iso(start) - sources.parse_iso(s["fetched_at"][:19] + "Z")).total_seconds() / 60
    if stale > FRESH_CLOSE_MIN:
        return None
    for b in mk.books_by_sharpness(s["books"], pick["market"]):
        q = _quote_from(s["books"][b].get("current"), pick["market"], pick["selection"])
        if q:
            return {"book": b, "rank": mk.book_rank(b), "quote": q, "snapshot_path": s["_path"],
                    "snapshot_sha256": s["_sha256"], "fetched_at": s["fetched_at"], "staleness_min": round(stale, 2),
                    "books_available": mk.books_by_sharpness(s["books"], pick["market"])}
    return None


def grade_pick(store: Store, pick: dict, results_get, fetch_provider_close=True, now_dt=None) -> dict | None:
    """Return a grade payload, or None if the event is not finished yet."""
    ev = pick["event"]
    now_dt = now_dt or datetime.now(timezone.utc)
    res = results_get(ev["league"], ev["event_id"])
    status = res.get("status")
    if status not in ("final", "void"):
        return None
    pg = pick["p_model"]
    y = None
    if status == "final":
        y = mk.outcome(pick["market"], pick["selection"], pick["line"], res["home_score"], res["away_score"])
        result = "push" if y is None else ("win" if y == 1 else "loss")
    else:
        result = "void"
    stake = pick["stake_units"]
    dec = pick["odds_decimal"]
    profit = {"win": stake * (dec - 1), "loss": -stake}.get(result, 0.0)

    close, other = (None, None)
    if result != "void":
        close, other = find_close(store, pick, fetch_provider_close, now_dt)
    g = {"kind": "grade", "id": "GRADE-" + pick["id"], "pick_id": pick["id"], "pick_seq": pick["seq"],
         "pick_hash": pick["hash"], "pick_kind": pick["kind"], "track": pick["track"],
         "created_at": chain.utcnow_iso(), "result": result, "profit_units": round(profit, 6),
         "result_source": res.get("source", "espn_summary" if "status_raw" in res else "file"),
         "final": {"home_score": res.get("home_score"), "away_score": res.get("away_score"), "status": status},
         "event": {k: ev[k] for k in ("event_id", "league", "sport")}, "market": pick["market"],
         "selection": pick["selection"], "close": None, "clv_ev": None, "clv_prob_pts": None}
    if close:
        q = close["quote"]
        p_close_raw = mk.novig_prob(q, pick["devig_method"])
        slope = line_slope(ev["league"], pick["market"])
        p_at_pick_line, adjusted = om.line_adjusted_close_prob(pick["market"], pick["selection"], pick["line"],
                                                              q["line"], p_close_raw, slope)
        g["close"] = {"source": close["source"], "quality": close["quality"], "fetched_at": close["fetched_at"],
                      "staleness_min": close["staleness_min"], "snapshot_path": close["snapshot_path"],
                      "snapshot_sha256": close["snapshot_sha256"], "line": q["line"], "odds_american": q["odds"],
                      "opp_odds_american": q["opp_odds"], "odds_all_american": q.get("all_odds"), "p_novig_close": round(p_close_raw, 6),
                      "p_close_at_pick_line": round(p_at_pick_line, 6), "line_moved": adjusted,
                      "line_slope_used": slope if adjusted else None,
                      "clv_method": "line_adjusted" if adjusted else "exact"}
        g["clv_ev"] = round(om.clv_ev(pick["odds_decimal"], p_at_pick_line), 6)
        g["clv_prob_pts"] = round(om.clv_prob_pts(pick["odds_decimal"], p_at_pick_line), 6)
        if other:
            qo = other["quote"]
            g["close_crosscheck"] = {"source": other["source"], "staleness_min": other["staleness_min"],
                                     "line": qo["line"], "p_novig": round(mk.novig_prob(qo, pick["devig_method"]), 6)}
        g["clv_benchmark"] = "pick_book"
        sharp = find_sharp_close(store, pick)
        if sharp and sharp["book"] != pick["book"]:
            qs = sharp["quote"]
            p_sh_raw = mk.novig_prob(qs, pick["devig_method"])
            p_sh, sh_adj = om.line_adjusted_close_prob(pick["market"], pick["selection"], pick["line"], qs["line"],
                                                       p_sh_raw, slope)
            g["sharp_close"] = {k: sharp[k] for k in ("book", "rank", "fetched_at", "staleness_min", "snapshot_path",
                                                      "snapshot_sha256", "books_available")}
            g["sharp_close"].update({"line": qs["line"], "odds_american": qs["odds"], "opp_odds_american": qs["opp_odds"],
                                     "odds_all_american": qs.get("all_odds"), "p_novig_close": round(p_sh_raw, 6), "p_close_at_pick_line": round(p_sh, 6),
                                     "line_moved": sh_adj})
            g["pick_book_close_clv_ev"] = g["clv_ev"]          # kept for comparison; headline uses the sharp close
            g["clv_ev"] = round(om.clv_ev(pick["odds_decimal"], p_sh), 6)
            g["clv_prob_pts"] = round(om.clv_prob_pts(pick["odds_decimal"], p_sh), 6)
            g["clv_benchmark"] = f"sharp:{sharp['book']}"
            g["close"]["clv_method"] = "line_adjusted" if sh_adj else "exact"   # describes the CLV actually reported
            g["close"]["line_moved"] = sh_adj
            g["close"]["line_slope_used"] = slope if sh_adj else None
            p_at_pick_line = p_sh
        pmc = p_at_pick_line
    else:
        pmc = None
    if y is not None:
        g["y"] = y
        def sc(p):
            return None if p is None else {"log_loss": round(om.log_loss(p, y), 6), "brier": round(om.brier(p, y), 6)}
        g["scores"] = {"model": sc(pg), "used": sc(pick["p_used"]), "market_at_pick": sc(pick["p_market_novig"]),
                       "market_at_close": sc(pmc)}
    return g


def grade_all(store: Store, track: str, results_get, fetch_provider_close=True, now_dt=None, limit=None) -> dict:
    store.check_track(track)
    picks = chain.read_records(store.picks_path(track))   # READ ONLY
    done = {g["pick_id"] for g in chain.read_records(store.grades_path(track))}
    summary = {"graded": 0, "pending": 0, "errors": [], "grades": []}
    now_dt = now_dt or datetime.now(timezone.utc)
    for p in picks:
        if p["id"] in done:
            continue
        if sources.parse_iso(p["event"]["start_time"]) > now_dt:
            summary["pending"] += 1
            continue
        if limit and summary["graded"] >= limit:
            break
        try:
            g = grade_pick(store, p, results_get, fetch_provider_close, now_dt)
        except sources.SourceError as e:
            summary["errors"].append(f"{p['id']}: {e}")
            continue
        if g is None:
            summary["pending"] += 1
            continue
        rec = chain.append(store.grades_path(track), g)
        summary["graded"] += 1
        summary["grades"].append(rec)
    return summary
