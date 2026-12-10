"""Free data sources. All network access for odds and results lives here.

Working without any key (tested):
  * ESPN public scoreboard / summary JSON (site.api.espn.com)      -> schedule, status, final scores
  * ESPN core odds JSON (sports.core.api.espn.com .../odds)         -> DraftKings moneyline/spread/total
    with open / current / close values (close is the provider's own closing line)
Football (soccer) is first-class: league keys are the ESPN soccer slugs (eng.1, esp.1, fra.1, uefa.champions, ...).
ESPN's soccer odds feed carries DraftKings (3-way moneyline incl. draw, Asian-style spread, goal total, with
open/current/close) and bet365 (pre-match 3-way + goal line, current only).
Needs a key (free tier available, key not provided here):
  * The Odds API v4 (env ODDS_API_KEY)                               -> many books; 500 credits/month free
"""
from __future__ import annotations
import json, os, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
from . import chain

UA = "Mozilla/5.0 (compatible; ThinkBet/0.1; paper-research)"

LEAGUES = {  # key -> (espn sport path, espn league path, odds-api sport key, our sport name)
    "nba": ("basketball", "nba", "basketball_nba", "basketball"),
    "nfl": ("football", "nfl", "americanfootball_nfl", "football"),
    "ncaab": ("basketball", "mens-college-basketball", "basketball_ncaab", "basketball"),
    "ncaaf": ("football", "college-football", "americanfootball_ncaaf", "football"),
    "nhl": ("hockey", "nhl", "icehockey_nhl", "hockey"),
    "mlb": ("baseball", "mlb", "baseball_mlb", "baseball"),
    "wnba": ("basketball", "wnba", "basketball_wnba", "basketball"),
    # football: key = ESPN soccer league slug; our sport name is "soccer"
    "eng.1": ("soccer", "eng.1", "soccer_epl", "soccer"),
    "esp.1": ("soccer", "esp.1", "soccer_spain_la_liga", "soccer"),
    "fra.1": ("soccer", "fra.1", "soccer_france_ligue_one", "soccer"),
    "uefa.champions": ("soccer", "uefa.champions", "soccer_uefa_champs_league", "soccer"),
    "ger.1": ("soccer", "ger.1", "soccer_germany_bundesliga", "soccer"),
    "ita.1": ("soccer", "ita.1", "soccer_italy_serie_a", "soccer"),
    "uefa.europa": ("soccer", "uefa.europa", "soccer_uefa_europa_league", "soccer"),
}
FOOTBALL_LEAGUES = ("eng.1", "esp.1", "fra.1", "uefa.champions")      # tested end to end (see README)


def is_soccer(league: str) -> bool:
    return LEAGUES[league][3] == "soccer"


class SourceError(Exception):
    pass


def http_get_json(url: str, timeout: int = 20, retries: int = 2, headers: dict | None = None):
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", **(headers or {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8")), dict(r.headers)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            if e.code in (401, 403, 404, 422):
                raise SourceError(f"HTTP {e.code} from {url.split('?')[0]}: {body}")
            last = SourceError(f"HTTP {e.code} from {url.split('?')[0]}: {body}")
        except Exception as e:  # network/timeouts
            last = SourceError(f"{type(e).__name__} fetching {url.split('?')[0]}: {e}")
        time.sleep(1.5 * (attempt + 1))
    raise last


def norm_iso(s: str) -> str:
    """'2026-12-11T00:00Z' / '...+00:00' -> '2026-12-11T00:00:00Z'."""
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(norm_iso(s).replace("Z", "+00:00"))


def _num(x):
    if x is None:
        return None
    try:
        return float(str(x).replace("o", "").replace("u", "").replace("+", ""))
    except ValueError:
        return None


# ------------------------------------------------------------------ ESPN
ESPN_SITE = "https://site.api.espn.com/apis/site/v2/sports/{sport}/{league}"
ESPN_CORE = "https://sports.core.api.espn.com/v2/sports/{sport}/leagues/{league}/events/{eid}/competitions/{eid}/odds"

_STATUS = {"STATUS_SCHEDULED": "scheduled", "STATUS_FINAL": "final", "STATUS_FULL_TIME": "final",
           "STATUS_END_PERIOD": "live", "STATUS_IN_PROGRESS": "live", "STATUS_HALFTIME": "live",
           "STATUS_POSTPONED": "void", "STATUS_CANCELED": "void", "STATUS_CANCELLED": "void",
           "STATUS_FORFEIT": "void", "STATUS_ABANDONED": "void", "STATUS_FINAL_AET": "final", "STATUS_FINAL_PEN": "final",
           "STATUS_END_OF_REGULATION": "live", "STATUS_END_OF_EXTRATIME": "live", "STATUS_SHOOTOUT": "live",
           "STATUS_FIRST_HALF": "live", "STATUS_SECOND_HALF": "live", "STATUS_EXTRA_TIME": "live",
           "STATUS_OVERTIME": "live", "STATUS_PENDING": "scheduled", "STATUS_SUSPENDED": "void", "STATUS_DELAYED": "scheduled"}


def _espn_status(t: dict) -> str:
    name = t.get("name", "")
    if name in _STATUS:
        return _STATUS[name]
    if t.get("state") == "in":
        return "live"
    if t.get("state") == "post" and t.get("completed"):
        return "final"
    return "scheduled" if t.get("state") == "pre" else "unknown"


def _meta_from_competition(league: str, eid: str, start: str, comp: dict) -> dict:
    home = next(c for c in comp["competitors"] if c["homeAway"] == "home")
    away = next(c for c in comp["competitors"] if c["homeAway"] == "away")
    st = comp["status"]["type"]

    def sc(c):
        try:
            return float(c["score"]) if c.get("score") not in (None, "") else None
        except (ValueError, TypeError):
            return None
    return {"event_id": str(eid), "league": league, "sport": LEAGUES[league][3],
            "home": home["team"]["displayName"], "away": away["team"]["displayName"],
            "home_abbr": home["team"].get("abbreviation"), "away_abbr": away["team"].get("abbreviation"),
            "start_time": norm_iso(start), "status": _espn_status(st), "status_raw": st.get("name"),
            "home_score": sc(home), "away_score": sc(away)}


def espn_scoreboard(league: str, date: str | None = None) -> list[dict]:
    """date = YYYYMMDD (ESPN uses US/Eastern calendar days). Returns normalized event metas."""
    sp, lg, _, _ = LEAGUES[league]
    url = ESPN_SITE.format(sport=sp, league=lg) + "/scoreboard" + (f"?dates={date}" if date else "")
    d, _ = http_get_json(url)
    return [_meta_from_competition(league, e["id"], e["date"], e["competitions"][0]) for e in d.get("events", [])]


def regulation_score_from_summary(d: dict, home: str, away: str):
    """Football bets settle on 90 minutes + stoppage time. For matches that went to extra time / penalties ESPN's score
    includes extra-time goals, so rebuild the regulation score from the feed's own running-score text: the
    'end-regular-time' event ('Second Half ends, Atletico Madrid 1, Real Madrid 0.') or, failing that, the last goal of
    periods 1-2 ('Goal! Liverpool 0, Paris Saint Germain 1. ...'). Names are matched accent-insensitively.
    Returns (home_goals, away_goals) or None."""
    import re, unicodedata

    def fold(x):
        x = unicodedata.normalize("NFKD", x or "").encode("ascii", "ignore").decode().lower()
        return re.sub(r"[^a-z0-9]+", " ", x).strip()

    def parse(txt):
        t = re.sub(r"[^a-z0-9]+", " ", fold(txt))
        mh = re.search(re.escape(fold(home)) + r" (\d+)", t)
        ma = re.search(re.escape(fold(away)) + r" (\d+)", t)
        return (int(mh.group(1)), int(ma.group(1))) if mh and ma else None

    kes = d.get("keyEvents") or []
    for k in kes:
        if k.get("type", {}).get("type") == "end-regular-time":
            r = parse(k.get("text"))
            if r:
                return r
    goals = [k for k in kes if k.get("scoringPlay") and (k.get("period") or {}).get("number", 1) <= 2 and not k.get("shootout")]
    if goals:
        return parse(goals[-1].get("text"))
    if any(k.get("type", {}).get("type") == "end-regular-time" for k in kes):
        return 0, 0       # regulation ended and no goal was scored in periods 1-2
    return None


def espn_event_result(league: str, event_id: str) -> dict:
    """Event meta incl. status and final score (independent results source). For football the score is the
    regulation (90 min + stoppage) score even when ESPN's headline score includes extra time."""
    sp, lg, _, _ = LEAGUES[league]
    d, _ = http_get_json(ESPN_SITE.format(sport=sp, league=lg) + f"/summary?event={event_id}")
    comp = d["header"]["competitions"][0]
    meta = _meta_from_competition(league, event_id, comp["date"], comp)
    if is_soccer(league) and meta["status"] == "final":
        meta["score_basis"] = "90min"
        if meta["status_raw"] in ("STATUS_FINAL_AET", "STATUS_FINAL_PEN"):
            reg = regulation_score_from_summary(d, meta["home"], meta["away"])
            if reg is None:
                raise SourceError(f"{league} event {event_id}: went beyond 90 min and the regulation score could not be "
                                  f"derived from the ESPN feed; leaving ungraded rather than guessing")
            meta["home_score_incl_et"], meta["away_score_incl_et"] = meta["home_score"], meta["away_score"]
            meta["home_score"], meta["away_score"] = float(reg[0]), float(reg[1])
            meta["score_basis"] = "90min (derived from goal events; ET/pens excluded)"
    return meta


def _american(x):
    """ESPN ships prices as strings like '-115' / '+165' / 'EVEN' or numbers."""
    if x is None:
        return None
    s = str(x).strip().upper()
    if s in ("EVEN", "PK", "PICK"):
        return 100.0
    return _num(s)


def _espn_markets(item: dict, which: str, soccer: bool = False) -> dict | None:
    """Normalise one ESPN odds item for 'open' | 'current' | 'close'. None if not present.
    soccer=True: the moneyline is the 3-way market (home/draw/away), stored as `moneyline_3way`; the draw price is
    item[which]['draw'] (or, for 'current', the top-level drawOdds.moneyLine)."""
    ho, ao = item.get("homeTeamOdds", {}), item.get("awayTeamOdds", {})
    out: dict = {}
    h, a = ho.get(which), ao.get(which)
    if h and a:
        ml_h, ml_a = _american(h.get("moneyLine", {}).get("american")), _american(a.get("moneyLine", {}).get("american"))
        if soccer:
            dr = item.get(which) if isinstance(item.get(which), dict) else {}
            ml_d = _american((dr.get("draw") or {}).get("american"))
            if ml_d is None and which == "current":
                ml_d = _american((item.get("drawOdds") or {}).get("moneyLine"))
            if None not in (ml_h, ml_a, ml_d):
                out["moneyline_3way"] = {"home": ml_h, "draw": ml_d, "away": ml_a}
        elif ml_h is not None and ml_a is not None:
            out["moneyline"] = {"home": ml_h, "away": ml_a}
        sp = (_num(h.get("pointSpread", {}).get("american")), _american(h.get("spread", {}).get("american")),
              _num(a.get("pointSpread", {}).get("american")), _american(a.get("spread", {}).get("american")))
        if None not in sp:
            out["spread"] = {"home_line": sp[0], "home_odds": sp[1], "away_line": sp[2], "away_odds": sp[3]}
    elif which == "current":  # fall back to top-level fields
        if soccer:
            dm = (item.get("drawOdds") or {}).get("moneyLine")
            if None not in (ho.get("moneyLine"), ao.get("moneyLine"), dm):
                out["moneyline_3way"] = {"home": float(ho["moneyLine"]), "draw": float(dm), "away": float(ao["moneyLine"])}
        elif ho.get("moneyLine") is not None and ao.get("moneyLine") is not None:
            out["moneyline"] = {"home": float(ho["moneyLine"]), "away": float(ao["moneyLine"])}
        if item.get("spread") is not None and ho.get("spreadOdds") is not None and ao.get("spreadOdds") is not None:
            mag = abs(float(item["spread"]))
            hl = -mag if ho.get("favorite") else mag
            out["spread"] = {"home_line": hl, "home_odds": float(ho["spreadOdds"]), "away_line": -hl,
                             "away_odds": float(ao["spreadOdds"])}
    tot = item.get(which) if which in ("open", "current", "close") else None
    if isinstance(tot, dict) and tot.get("over") and tot.get("under") and tot.get("total"):
        out["total"] = {"line": _num(tot["total"].get("american")), "over_odds": _american(tot["over"].get("american")),
                        "under_odds": _american(tot["under"].get("american"))}
    elif which == "current" and item.get("overUnder") is not None and item.get("overOdds") is not None:
        out["total"] = {"line": float(item["overUnder"]), "over_odds": float(item["overOdds"]),
                        "under_odds": float(item["underOdds"])}
    return out or None


def _fraction_to_american(frac) -> float | None:
    """'6/5' -> +120.0 ; '1/4' -> -400.0 ; plain decimal strings ('2.2') are not fractions and return None."""
    try:
        n, d = str(frac).split("/")
        dec = 1 + float(n) / float(d)
    except (ValueError, ZeroDivisionError):
        return None
    if dec <= 1:
        return None
    return round((dec - 1) * 100 if dec >= 2 else -100 / (dec - 1), 2)


def _espn_bet365_prematch(item: dict) -> dict | None:
    """ESPN also relays bet365 for football: bettingOdds.teamOdds.preMatch* (fractional). 3-way + the goal line."""
    t = ((item.get("bettingOdds") or {}).get("teamOdds")) or {}
    g = lambda k: (t.get(k) or {}).get("value")
    h, d, a = (_fraction_to_american(g(k)) for k in ("preMatchFullTimeResultHome", "preMatchFullTimeResultDraw",
                                                   "preMatchFullTimeResultAway"))
    out = {}
    if None not in (h, d, a):
        out["moneyline_3way"] = {"home": h, "draw": d, "away": a}
    line, ov, un = _num(g("preMatchOverUnderHandicap")), _fraction_to_american(g("preMatchGoalLineOver")), \
        _fraction_to_american(g("preMatchGoalLineUnder"))
    if None not in (line, ov, un) and not _is_quarter(line):
        out["total"] = {"line": line, "over_odds": ov, "under_odds": un}
    return out or None


def _is_quarter(line) -> bool:
    return abs(float(line) * 2 - round(float(line) * 2)) > 1e-9


def normalize_espn_odds(payload: dict, soccer: bool = False) -> dict:
    books = {}
    for item in payload.get("items", []):
        name = item.get("provider", {}).get("name", "unknown")
        if "live" in name.lower():        # in-play feeds ('DraftKings - Live Odds') are never pre-match prices
            continue
        if soccer and name.replace(" ", "").lower() == "bet365":
            cur = _espn_bet365_prematch(item)
            if cur:
                books["bet365"] = {"open": None, "close": None, "current": cur}
            continue
        books[name] = {w: _espn_markets(item, w, soccer) for w in ("open", "current", "close")}
        if soccer:   # Asian quarter lines settle as half-win/half-loss, which this tool does not model: drop them
            for w, mk_ in books[name].items():
                if not mk_:
                    continue
                if "spread" in mk_ and _is_quarter(mk_["spread"]["home_line"]):
                    del mk_["spread"]
                if "total" in mk_ and _is_quarter(mk_["total"]["line"]):
                    del mk_["total"]
                if not mk_:
                    books[name][w] = None
    return books


def espn_odds_raw(league: str, event_id: str) -> dict:
    sp, lg, _, _ = LEAGUES[league]
    d, _ = http_get_json(ESPN_CORE.format(sport=sp, league=lg, eid=event_id))
    return d


def snapshot_espn_event(store, meta: dict, note: str | None = None) -> dict | None:
    """Fetch odds for one event and save a snapshot. Returns snapshot ref or None if no odds posted."""
    raw = espn_odds_raw(meta["league"], meta["event_id"])
    books = normalize_espn_odds(raw, is_soccer(meta["league"]))
    if not books:
        return None
    snap = {"schema": 1, "fetched_at": chain.utcnow_iso(), "source": "espn_core_odds", "league": meta["league"],
            "event_id": meta["event_id"], "event": {k: meta[k] for k in
            ("sport", "league", "home", "away", "start_time", "status")}, "books": books, "raw": raw}
    if note:
        snap["note"] = note
    return store.save_snapshot(snap)


def upcoming_events(league: str, days: int = 1, within_hours: float | None = None) -> list[dict]:
    """Scheduled events starting from now over `days` ESPN calendar days (ET-based date list incl. today)."""
    now = datetime.now(timezone.utc)
    seen, out = set(), []
    for k in range(-1, days + 1):  # -1 covers late-night US games still on yesterday's ET date
        d = (now + timedelta(days=k)).strftime("%Y%m%d")
        try:
            metas = espn_scoreboard(league, d)
        except SourceError:
            continue
        for m in metas:
            if m["event_id"] in seen:
                continue
            seen.add(m["event_id"])
            st = parse_iso(m["start_time"])
            if m["status"] != "scheduled" or st <= now:
                continue
            if within_hours is not None and (st - now).total_seconds() > within_hours * 3600:
                continue
            out.append(m)
    out.sort(key=lambda m: m["start_time"])
    return out


# ------------------------------------------------------------------ The Odds API (needs ODDS_API_KEY)
ODDS_API = "https://api.the-odds-api.com/v4/sports/{key}/odds"


def normalize_oddsapi_event(ev: dict) -> dict:
    """Normalise one The Odds API v4 event (oddsFormat=american) into our books structure."""
    books = {}
    for bk in ev.get("bookmakers", []):
        cur: dict = {}
        for m in bk.get("markets", []):
            oc = m.get("outcomes", [])
            if m["key"] == "h2h":
                h = next((o for o in oc if o["name"] == ev["home_team"]), None)
                a = next((o for o in oc if o["name"] == ev["away_team"]), None)
                if h and a:
                    cur["moneyline"] = {"home": float(h["price"]), "away": float(a["price"])}
            elif m["key"] == "spreads":
                h = next((o for o in oc if o["name"] == ev["home_team"]), None)
                a = next((o for o in oc if o["name"] == ev["away_team"]), None)
                if h and a:
                    cur["spread"] = {"home_line": float(h["point"]), "home_odds": float(h["price"]),
                                     "away_line": float(a["point"]), "away_odds": float(a["price"])}
            elif m["key"] == "totals":
                o_ = next((o for o in oc if o["name"] == "Over"), None)
                u_ = next((o for o in oc if o["name"] == "Under"), None)
                if o_ and u_:
                    cur["total"] = {"line": float(o_["point"]), "over_odds": float(o_["price"]),
                                    "under_odds": float(u_["price"])}
        if cur:
            books[bk["title"]] = {"open": None, "close": None, "current": cur, "book_last_update": bk.get("last_update")}
    return books


def snapshot_oddsapi(store, league: str, within_hours: float | None = None) -> list[dict]:
    """Snapshot all upcoming events for a league from The Odds API. Needs ODDS_API_KEY."""
    key = os.environ.get("ODDS_API_KEY", "").strip()
    if not key:
        raise SourceError("ODDS_API_KEY is not set. The Odds API needs a (free-tier) key: https://the-odds-api.com . "
                          "Without it use the keyless ESPN/DraftKings source (--source espn).")
    q = urllib.parse.urlencode({"apiKey": key, "regions": "us", "markets": "h2h,spreads,totals",
                                "oddsFormat": "american", "dateFormat": "iso"})
    data, hdr = http_get_json(ODDS_API.format(key=LEAGUES[league][2]) + "?" + q)
    espn = {}
    try:
        for k in range(0, 3):
            for m in espn_scoreboard(league, (datetime.now(timezone.utc) + timedelta(days=k)).strftime("%Y%m%d")):
                espn[m["event_id"]] = m
    except SourceError:
        pass
    refs = []
    now = datetime.now(timezone.utc)
    for ev in data:
        start = norm_iso(ev["commence_time"])
        if within_hours is not None and (parse_iso(start) - now).total_seconds() > within_hours * 3600:
            continue
        eid = None  # map to the ESPN event id so picks/results share one identity
        for m in espn.values():
            if m["home"].lower() == ev["home_team"].lower() and m["away"].lower() == ev["away_team"].lower() \
                    and abs((parse_iso(m["start_time"]) - parse_iso(start)).total_seconds()) < 4 * 3600:
                eid = m["event_id"]; break
        if eid is None:
            continue  # cannot be graded without a results id
        snap = {"schema": 1, "fetched_at": chain.utcnow_iso(), "source": "the_odds_api", "league": league,
                "event_id": eid, "event": {"sport": LEAGUES[league][3], "league": league, "home": ev["home_team"],
                "away": ev["away_team"], "start_time": start, "status": "scheduled"},
                "books": normalize_oddsapi_event(ev), "raw": ev,
                "api_quota": {k: hdr.get(k) for k in ("x-requests-remaining", "x-requests-used")}}
        refs.append(store.save_snapshot(snap))
    return refs
