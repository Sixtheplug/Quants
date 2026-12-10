"""Command line: python3 -m think_bet <command> ...   (or ./think <command>)"""
from __future__ import annotations
import argparse, json, os, sys
from . import chain, picker, grader, reporter, sources, markets, verify as vf
from .store import Store, DEFAULT_ROOT


def _store(a): return Store(a.root)


def cmd_snapshot(a):
    """--source is a comma list (espn,polymarket,ladbrokes,stake,oddsapi) or 'all'. Each source is isolated: a failing
    source is reported and skipped, the others still run. Exit 0 if at least one source delivered for every league,
    3 if some league got nothing from any source while events existed."""
    from . import multibook
    st = _store(a)
    try:
        names = multibook.parse_sources(a.source)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    if "oddsapi" in names and not os.environ.get("ODDS_API_KEY", "").strip():
        print("ERROR: ODDS_API_KEY is not set; the optional oddsapi source needs a key (use --source all to skip it "
              "automatically)", file=sys.stderr)
        return 3
    rc = 0
    for lg in a.league:
        try:
            metas = sources.upcoming_events(lg, a.days, a.within_hours)
        except sources.SourceError as e:
            print(f"[{lg}] FAILED to list ESPN events: {e}", file=sys.stderr)
            rc = 3
            continue
        res = multibook.snapshot_multi(st, lg, metas, names) if metas else {"refs": [], "status": {}}
        parts = []
        for n in names:
            s_ = res["status"].get(n)
            if s_ is None:
                parts.append(f"{n}=skipped(no events)")
            elif s_["ok"]:
                parts.append(f"{n}=ok({s_['events']}/{len(metas)} events)")
            else:
                parts.append(f"{n}=FAILED[{s_['error']}]")
                print(f"  ! [{lg}] {n} failed: {s_['error']}", file=sys.stderr)
        print(f"[{lg}] {len(metas)} upcoming events, saved {len(res['refs'])} snapshots | " + " ".join(parts))
        if metas and res["status"] and not any(v["ok"] for v in res["status"].values()):
            rc = 3
    return rc


def _pick_args(a, kind):
    manual = None
    if a.manual_odds is not None:
        need = [a.home, a.away, a.start, a.manual_opp_odds]
        if None in need:
            raise SystemExit("manual mode needs --home --away --start --manual-odds --manual-opp-odds")
        manual = {"event": {"event_id": str(a.event), "sport": sources.LEAGUES[a.league][3], "league": a.league,
                            "home": a.home, "away": a.away, "start_time": sources.norm_iso(a.start)},
                  "odds": a.manual_odds, "opp_odds": a.manual_opp_odds, "line": a.line}
    return dict(track=a.track, kind=kind, league=a.league, event_id=str(a.event), market=a.market, selection=a.selection,
                p_model=a.p_model, reasoning=a.reasoning or "", risks=a.risks or "", book=a.book, line=a.line,
                blend_w_model=a.blend, min_edge=a.min_edge, kelly_mult=a.kelly, cap_frac=a.cap, refresh=not a.no_refresh,
                manual=manual, as_of=a.as_of, strategy=a.strategy)


def cmd_pick(a, kind="pick"):
    st = _store(a)
    try:
        rec = picker.add(st, **_pick_args(a, kind))
    except picker.PickRefused as e:
        print(str(e))
        if a.record_pass:
            a2 = _pick_args(a, "pass")
            a2["reasoning"] = (a.reasoning or "auto-pass: edge below threshold") 
            rec = picker.add(st, **a2)
            print(f"recorded pass {rec['id']}")
        return 2
    except (ValueError, sources.SourceError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(f"{rec['kind'].upper()} {rec['id']}  seq={rec['seq']}  [{rec['label']}]")
    print(f"  {rec['event']['away']} @ {rec['event']['home']} ({rec['event']['start_time']})  {rec['market']} {rec['selection']}"
          f"{'' if rec['line'] is None else ' ' + format(rec['line'], '+g')} @ {rec['odds_american']:+g} ({rec['book']})")
    print(f"  market no-vig {rec['p_market_novig']:.4f}  model {rec['p_model']:.4f}  used {rec['p_used']:.4f}  edge {rec['edge']:+.4f}  "
          f"EV {rec['ev_per_unit']:+.4f}  stake {rec['stake_units']}u  hash {rec['hash'][:16]}...")
    return 0


def cmd_pass(a): return cmd_pick(a, "pass")


def cmd_grade(a):
    st = _store(a)
    src = grader.file_results_source(a.results_file) if a.results_file else grader.espn_results_source
    if a.results_file and a.track == "live":
        print("ERROR: --results-file is for dev/test tracks only; live grading uses ESPN results", file=sys.stderr)
        return 1
    s = grader.grade_all(st, a.track, src, fetch_provider_close=not a.no_fetch_close, limit=a.limit)
    print(f"graded {s['graded']}, pending {s['pending']}, errors {len(s['errors'])}")
    for g in s["grades"]:
        c = g["close"]
        print(f"  {g['pick_id']}: {g['result']:<5} profit {g['profit_units']:+.2f}u  "
              + (f"CLV {g['clv_ev']:+.2%} (close {c['source']}, {c['quality']}, {c['clv_method']})" if c else "CLV n/a (no close)"))
    for e in s["errors"]:
        print("  ! " + e, file=sys.stderr)
    return 0 if not s["errors"] else 3


def cmd_verify(a):
    ok, lines = vf.verify_all(_store(a))
    print("\n".join(lines) if lines else "(no logs yet - nothing to verify)")
    print("VERIFY: " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def cmd_anchor(a):
    rec = vf.anchor(_store(a), tuple(a.track))
    print(json.dumps({k: rec[k] for k in ("date", "created_at", "heads", "hash")}, indent=1))
    return 0


def cmd_report(a):
    st = _store(a)
    rows, totals = reporter.build(st, a.track)
    if a.json:
        print(json.dumps({"track": a.track, "totals": totals, "summary": reporter.summarize(rows)}, indent=1))
    else:
        print(reporter.render(a.track, totals, rows))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="think", description="Think paper-betting scoring infrastructure (PAPER ONLY)")
    p.add_argument("--root", default=None, help=f"data root (default {DEFAULT_ROOT}; env THINK_ROOT)")
    sp = p.add_subparsers(dest="cmd", required=True)

    s = sp.add_parser("snapshot-odds", help="fetch and store raw odds snapshots")
    s.add_argument("--league", nargs="+", default=list(sources.FOOTBALL_LEAGUES), choices=list(sources.LEAGUES))
    s.add_argument("--source", default="espn", help="comma list of espn,polymarket,ladbrokes,stake,oddsapi or 'all' (default espn)")
    s.add_argument("--days", type=int, default=1, help="calendar days ahead (default 1)")
    s.add_argument("--within-hours", type=float, default=None, help="only events starting within N hours")
    s.set_defaults(fn=cmd_snapshot)

    for name, fn, helptxt in (("pick", cmd_pick, "add a pick (refused unless edge clears the threshold)"),
                              ("pass", cmd_pass, "record an explicit pass (for abstention scoring)")):
        s = sp.add_parser(name, help=helptxt)
        s.add_argument("--track", default="live", choices=["live", "dev", "test"])
        s.add_argument("--league", required=True, choices=list(sources.LEAGUES))
        s.add_argument("--event", required=True, help="ESPN event id")
        s.add_argument("--market", required=True, choices=list(markets.MARKETS))
        s.add_argument("--selection", required=True, choices=["home", "draw", "away", "over", "under"])
        s.add_argument("--line", type=float, default=None, help="optional: assert the quoted line")
        s.add_argument("--p-model", type=float, required=True, help="our probability that the selection wins")
        s.add_argument("--reasoning", default="")
        s.add_argument("--risks", default="", help="what would make this wrong (required on live)")
        s.add_argument("--book", default=None)
        s.add_argument("--blend", type=float, default=None, help="weight on model vs market (default 0.5)")
        s.add_argument("--min-edge", type=float, default=None, help="default 0.02")
        s.add_argument("--kelly", type=float, default=None, help="Kelly multiplier, default 0.25")
        s.add_argument("--cap", type=float, default=None, help="max stake fraction of bankroll, default 0.02")
        s.add_argument("--no-refresh", action="store_true", help="use stored snapshots only (no network)")
        s.add_argument("--record-pass", action="store_true", help="if refused, log it as a pass record")
        s.add_argument("--strategy", default="v0")
        s.add_argument("--as-of", default=None, help="dev track only: simulated decision time")
        s.add_argument("--home"); s.add_argument("--away"); s.add_argument("--start")
        s.add_argument("--manual-odds", type=float, default=None, help="dev/test only: American odds of selection")
        s.add_argument("--manual-opp-odds", type=float, default=None)
        s.set_defaults(fn=fn)

    s = sp.add_parser("grade", help="grade finished events and compute CLV")
    s.add_argument("--track", default="live", choices=["live", "dev", "test"])
    s.add_argument("--results-file", default=None, help="dev/test only: JSON results instead of ESPN")
    s.add_argument("--no-fetch-close", action="store_true", help="do not fetch provider close over the network")
    s.add_argument("--limit", type=int, default=None)
    s.set_defaults(fn=cmd_grade)

    s = sp.add_parser("verify", help="verify all hash chains, snapshots and anchors")
    s.set_defaults(fn=cmd_verify)

    s = sp.add_parser("anchor", help="write today's chain heads to anchors.jsonl (publish them)")
    s.add_argument("--track", nargs="+", default=["live"])
    s.set_defaults(fn=cmd_anchor)

    s = sp.add_parser("report", help="running stats")
    s.add_argument("--track", default="live", choices=["live", "dev", "test"])
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_report)

    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except ValueError as e:  # e.g. track guard
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
