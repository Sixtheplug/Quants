"""Keyless multi-book odds from public, logged-out web endpoints (no API key, no account, no CAPTCHA tricks).

Working (tested from this box 2026-12-10, see README "Data sources"):
  espn        ESPN core odds JSON            -> DraftKings (open/current/close)             nba nfl (+ncaa/nhl/mlb/wnba)
  polymarket  gamma-api.polymarket.com       -> polymarket (CLOB best bid/ask, no vig)       nba nfl ncaab ncaaf
  ladbrokes   ss-aka-ori.ladbrokes.com       -> Ladbrokes (Entain/OpenBet SiteServer feed)   nba nfl
  stake       stake.com/_api/graphql         -> Stake (logged-out GraphQL the site itself calls)  nba nfl
  oddsapi     the-odds-api.com               -> many books incl. Pinnacle, ONLY if ODDS_API_KEY is set
Football (eng.1 esp.1 fra.1 uefa.champions): espn (DraftKings + bet365 relay), polymarket (3 binary markets -> 1X2),
ladbrokes (OpenBet types 442/971/472/25230), stake (soccer/<country>/<tournament>) - see README for the tested status.
Blocked from this box (not attempted further, nothing circumvented): FanDuel (CloudFront geo 403),
bet365 (Cloudflare managed challenge).  Ladbrokes' *websites* are Cloudflare-challenged; only the public
SiteServer JSON feed is used.

Every fetcher returns {espn_event_id: {"books": {book: {"open","close","current","current_decimal","meta"}}, "raw": ...}}.
`current` is in American odds (what the picker/grader already use); `current_decimal` is the same quote in the
source's own decimal odds. Spread/total store ONE main line per book (the line whose two prices are closest).
"""
from __future__ import annotations
import gzip, json, os, re, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from . import chain, oddsmath as om, sources
from .sources import SourceError, LEAGUES, norm_iso, parse_iso

BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0 Safari/537.36")
KEYLESS = ("espn", "polymarket", "ladbrokes", "stake")
ALL_SOURCES = KEYLESS + ("oddsapi",)      # oddsapi is skipped automatically when ODDS_API_KEY is missing


# ------------------------------------------------------------------ http
def http_json(url: str, body: dict | None = None, headers: dict | None = None, timeout: int = 25, retries: int = 1):
    """GET (or POST JSON when body is given). Understands gzip. Raises SourceError with the exact failure."""
    h = {"User-Agent": BROWSER_UA, "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9",
         "Accept-Encoding": "gzip"}
    h.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as e:
            txt = e.read()
            try:
                txt = gzip.decompress(txt) if e.headers.get("Content-Encoding") == "gzip" else txt
            except Exception:
                pass
            snippet = txt.decode("utf-8", "replace")[:160].replace("\n", " ")
            mitig = e.headers.get("cf-mitigated")
            msg = f"HTTP {e.code} from {urllib.parse.urlsplit(url).netloc}{urllib.parse.urlsplit(url).path}" \
                  + (f" (cf-mitigated: {mitig})" if mitig else "") + f": {snippet}"
            if e.code in (401, 403, 404, 406, 422):
                raise SourceError(msg)
            last = SourceError(msg)
        except Exception as e:
            last = SourceError(f"{type(e).__name__} fetching {urllib.parse.urlsplit(url).netloc}: {e}")
        time.sleep(1.5 * (attempt + 1))
    raise last


# ------------------------------------------------------------------ price helpers
def dec_to_american(d: float) -> float:
    """Decimal -> American, kept as a float rounded to 0.01 so no precision is thrown away."""
    d = float(d)
    if d <= 1.0:
        raise ValueError(f"invalid decimal odds {d}")
    a = (d - 1) * 100 if d >= 2 else -100 / (d - 1)
    return round(a, 2)


def prob_to_decimal(p: float) -> float:
    if not 0 < p < 1:
        raise ValueError(f"probability {p} outside (0,1)")
    return 1.0 / p


def _book_entry(dec: dict, meta: dict | None = None) -> dict:
    """dec = {'moneyline': {'home': d, 'away': d}, 'spread': {...decimal...}, 'total': {...decimal...}}"""
    cur = {}
    if "moneyline_3way" in dec:
        m = dec["moneyline_3way"]
        cur["moneyline_3way"] = {k: dec_to_american(m[k]) for k in ("home", "draw", "away")}
    if "moneyline" in dec:
        m = dec["moneyline"]
        cur["moneyline"] = {"home": dec_to_american(m["home"]), "away": dec_to_american(m["away"])}
    if "spread" in dec:
        s = dec["spread"]
        cur["spread"] = {"home_line": s["home_line"], "home_odds": dec_to_american(s["home_odds"]),
                         "away_line": s["away_line"], "away_odds": dec_to_american(s["away_odds"])}
    if "total" in dec:
        t = dec["total"]
        cur["total"] = {"line": t["line"], "over_odds": dec_to_american(t["over_odds"]),
                        "under_odds": dec_to_american(t["under_odds"])}
    return {"open": None, "close": None, "current": cur or None,
            "current_decimal": {k: {kk: (round(vv, 5) if isinstance(vv, float) and "line" not in kk else vv)
                                    for kk, vv in v.items()} for k, v in dec.items()},
            "meta": meta or {}}


def _main_pair(cands: list[tuple], half_lines_only: bool = False) -> tuple | None:
    """cands: (line, dec_a, dec_b). Main line = the one whose two prices are closest to each other.
    half_lines_only (football): keep x.5 lines only - no quarter lines (half-win/half-loss) and no whole lines."""
    cands = [c for c in cands if c[1] and c[2] and c[1] > 1 and c[2] > 1]
    if half_lines_only:
        cands = [c for c in cands if c[0] is not None and abs(abs(float(c[0])) % 1 - 0.5) < 1e-9]
    if not cands:
        return None
    return min(cands, key=lambda c: abs(1 / c[1] - 1 / c[2]))


# ------------------------------------------------------------------ team / event matching
def team_key(name: str) -> str:
    """Last word of a team name, lowercase alnum ('Portland Trail Blazers' / 'Trail Blazers' -> 'blazers')."""
    words = re.findall(r"[a-z0-9]+", name.lower().replace("&", " "))
    return words[-1] if words else ""


# Football club names differ per book ("Manchester United" / "Man Utd" / "Manchester United FC", "Atletico Madrid" /
# "Atlético de Madrid", "Olympique Lyon" / "Olympique Lyonnais"). Generic tokens carry no identity; a few aliases.
_GENERIC = {"fc", "afc", "cf", "ud", "sc", "ac", "as", "rc", "ogc", "ca", "cd", "sd", "rcd", "ssc", "us", "sv", "fk",
            "club", "de", "la", "le", "los", "the", "of", "and", "calcio", "1", "29", "04", "05", "1909", "1846"}
_ALIAS = {"man": "manchester", "utd": "united", "spurs": "tottenham", "wolves": "wolverhampton", "inter": "internazionale",
          "psg": "paris st germain", "saint": "st", "bilbao": "athletic", "athletico": "atletico",
          "olympique": "", "stade": ""}


def soccer_tokens(name: str) -> set:
    import unicodedata
    n = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower().replace("&", " ")
    toks = []
    for w in re.findall(r"[a-z0-9]+", n):
        for w2 in _ALIAS.get(w, w).split():
            if w2 not in _GENERIC:
                toks.append(w2)
    return set(toks)


def _tok_eq(x: str, y: str) -> bool:
    if x == y:
        return True
    n = 0
    for c1, c2 in zip(x, y):
        if c1 != c2:
            break
        n += 1
    return n >= 4 and n >= 0.65 * min(len(x), len(y))     # lyon/lyonnais, rennes/rennais, inter/internazionale


def team_sim(a: str, b: str) -> float:
    """0..1 similarity of two football club names: shared identity tokens / larger token set; if one name's tokens are a
    subset of the other's ('Brighton' / 'Brighton & Hove Albion') it scores 0.6 (exact = 1.0)."""
    ta, tb = soccer_tokens(a), soccer_tokens(b)
    if not ta or not tb:
        return 0.0
    hit_a = sum(any(_tok_eq(x, y) for y in tb) for x in ta)
    hit_b = sum(any(_tok_eq(x, y) for x in ta) for y in tb)
    hit = min(hit_a, hit_b)
    score = hit / max(len(ta), len(tb))
    if hit == len(ta) or hit == len(tb):         # one side fully contained in the other
        score = max(score, 0.6)
    return score


MIN_TEAM_SIM = 0.6


def _soccer(m: dict) -> bool:
    return m.get("sport") == "soccer"


def match_meta(metas: list[dict], team_a: str, team_b: str, start_iso: str | None, tol_h: float = 5.0) -> dict | None:
    ka, kb = team_key(team_a), team_key(team_b)
    best, best_score = None, 0.0
    for m in metas:
        if _soccer(m):
            s_fwd = min(team_sim(team_a, m["home"]), team_sim(team_b, m["away"]))
            s_rev = min(team_sim(team_a, m["away"]), team_sim(team_b, m["home"]))
            score = max(s_fwd, s_rev)
            if score < MIN_TEAM_SIM:
                continue
        else:
            mh, ma = team_key(m["home"]), team_key(m["away"])
            if {ka, kb} != {mh, ma}:
                continue
            score = 1.0
        if start_iso and abs((parse_iso(m["start_time"]) - parse_iso(start_iso)).total_seconds()) > tol_h * 3600:
            continue
        if score > best_score:
            best, best_score = m, score
    return best


def side_of(meta: dict, team_name: str) -> str | None:
    if _soccer(meta):
        sh, sa = team_sim(team_name, meta["home"]), team_sim(team_name, meta["away"])
        if max(sh, sa) < MIN_TEAM_SIM or sh == sa:
            return None
        return "home" if sh > sa else "away"
    k = team_key(team_name)
    if k == team_key(meta["home"]): return "home"
    if k == team_key(meta["away"]): return "away"
    return None


# ------------------------------------------------------------------ ESPN (DraftKings)
def fetch_espn(league: str, metas: list[dict]) -> dict:
    out, errs = {}, []
    for m in metas:
        try:
            raw = sources.espn_odds_raw(league, m["event_id"])
            books = sources.normalize_espn_odds(raw, sources.is_soccer(league))
            if books:
                out[m["event_id"]] = {"books": books, "raw": raw}
        except SourceError as e:
            errs.append(str(e))
    if errs and not out:
        raise SourceError(f"all {len(errs)} ESPN odds calls failed, first: {errs[0]}")
    return out


# ------------------------------------------------------------------ Polymarket
GAMMA = "https://gamma-api.polymarket.com"
POLY_SERIES = {"nba": "10345", "nfl": "12185", "ncaab": "10470", "ncaaf": "12756",   # from GET /sports
               "eng.1": "10188", "esp.1": "10193", "fra.1": "10195", "uefa.champions": "10204", "ger.1": "10194",
               "uefa.europa": "10209"}


def _jl(x):
    return json.loads(x) if isinstance(x, str) else x


def _poly_asks(m: dict) -> tuple[float, float] | None:
    """Executable (ask) prices of outcome 0 and outcome 1 of a binary market. ask1 = 1 - bestBid(outcome 0)."""
    if m.get("closed") or not m.get("acceptingOrders", True) or not m.get("active", True):
        return None
    bb, ba = m.get("bestBid"), m.get("bestAsk")
    if bb is None or ba is None:
        return None
    bb, ba = float(bb), float(ba)
    if not (0 < bb < ba < 1) or ba - bb > 0.10:      # one-sided or very wide book: not a usable quote
        return None
    return ba, 1.0 - bb


def normalize_polymarket_event(ev: dict, meta: dict) -> dict | None:
    """One gamma event (+ESPN meta for home/away) -> book entry, or None if no usable main markets."""
    dec, info = {}, {"slug": ev.get("slug"), "price_basis": "ask (executable); decimal = 1/ask",
                     "liquidity": ev.get("liquidity"), "volume24hr": ev.get("volume24hr")}
    spreads, totals = [], []
    for m in ev.get("markets", []):
        t = m.get("sportsMarketType")
        if t not in ("moneyline", "spreads", "totals"):
            continue
        asks = _poly_asks(m)
        if not asks:
            continue
        outs = _jl(m.get("outcomes") or "[]")
        if len(outs) != 2:
            continue
        if t == "moneyline":
            sides = [side_of(meta, o) for o in outs]
            if set(sides) != {"home", "away"}:
                continue
            d = {s: prob_to_decimal(a) for s, a in zip(sides, asks)}
            dec["moneyline"] = d
            info["moneyline_overround"] = round(sum(asks) - 1, 4)
            info["moneyline_market_id"] = m.get("id")
        elif t == "spreads":
            s0 = side_of(meta, outs[0]); s1 = side_of(meta, outs[1])
            line = m.get("line")
            if line is None or {s0, s1} != {"home", "away"}:
                continue
            # 'line' is the handicap of outcome 0 (e.g. 'Spread: Hornets (-2.5)' -> Hornets -2.5)
            ln = {s0: float(line), s1: -float(line)}
            spreads.append((ln["home"], prob_to_decimal(asks[0] if s0 == "home" else asks[1]),
                            prob_to_decimal(asks[0] if s0 == "away" else asks[1]), m))
        elif t == "totals":
            if [o.lower() for o in outs] != ["over", "under"] or m.get("line") is None:
                continue
            totals.append((float(m["line"]), prob_to_decimal(asks[0]), prob_to_decimal(asks[1]), m))
    best = _main_pair([(c[0], c[1], c[2]) for c in spreads])
    if best:
        dec["spread"] = {"home_line": best[0], "home_odds": best[1], "away_line": -best[0], "away_odds": best[2]}
    best = _main_pair([(c[0], c[1], c[2]) for c in totals])
    if best:
        dec["total"] = {"line": best[0], "over_odds": best[1], "under_odds": best[2]}
    return _book_entry(dec, info) if dec else None


def _poly_base_title(title: str) -> str:
    return re.split(r"\s+-\s+(?:More Markets|Total Corners|Exact Score|Halftime Result|Player Props|Both Teams)", title)[0].strip()


def normalize_polymarket_soccer(evs: list[dict], meta: dict) -> dict | None:
    """Football on Polymarket: the 1X2 is THREE binary Yes/No markets ('Will A win on <date>?', 'Will A vs. B end in a
    draw?', 'Will B win ...?'); spreads and goal totals live in the sibling '<match> - More Markets' event.
    Prices are executable asks of the 'Yes' outcome (decimal = 1/ask); sum of the three asks - 1 is the overround."""
    dec, info = {}, {"price_basis": "ask (executable); decimal = 1/ask", "slugs": [e.get("slug") for e in evs]}
    spreads, totals, tri = [], [], {}
    for ev in evs:
        info["liquidity"] = max(info.get("liquidity") or 0, float(ev.get("liquidity") or 0))
        for m in ev.get("markets", []):
            t = m.get("sportsMarketType")
            asks = _poly_asks(m)
            if not asks:
                continue
            outs = _jl(m.get("outcomes") or "[]")
            if t == "moneyline" and [o.lower() for o in outs] == ["yes", "no"]:
                q = m.get("question") or ""
                if "draw" in q.lower():
                    tri["draw"] = asks[0]
                else:
                    mm = re.match(r"Will (.+?) win on ", q)
                    sd = side_of(meta, mm.group(1)) if mm else None
                    if sd:
                        tri[sd] = asks[0]
            elif t == "spreads" and len(outs) == 2 and m.get("line") is not None:
                s0, s1 = side_of(meta, outs[0]), side_of(meta, outs[1])
                if {s0, s1} != {"home", "away"}:
                    continue
                ln = {s0: float(m["line"]), s1: -float(m["line"])}
                spreads.append((ln["home"], prob_to_decimal(asks[0] if s0 == "home" else asks[1]),
                                prob_to_decimal(asks[0] if s0 == "away" else asks[1])))
            elif t == "totals" and [o.lower() for o in outs] == ["over", "under"] and m.get("line") is not None:
                totals.append((float(m["line"]), prob_to_decimal(asks[0]), prob_to_decimal(asks[1])))
    if set(tri) == {"home", "draw", "away"}:
        dec["moneyline_3way"] = {k: prob_to_decimal(v) for k, v in tri.items()}
        info["moneyline_overround"] = round(sum(tri.values()) - 1, 4)
    best = _main_pair(spreads, half_lines_only=True)
    if best:
        dec["spread"] = {"home_line": best[0], "home_odds": best[1], "away_line": -best[0], "away_odds": best[2]}
    best = _main_pair(totals, half_lines_only=True)
    if best:
        dec["total"] = {"line": best[0], "over_odds": best[1], "under_odds": best[2]}
    return _book_entry(dec, info) if dec else None


def _fetch_polymarket_soccer(league: str, metas: list[dict], events: list[dict]) -> dict:
    groups: dict[str, list[dict]] = {}
    for ev in events:
        t = ev.get("title", "")
        if " vs. " not in t:
            continue
        groups.setdefault(_poly_base_title(t), []).append(ev)
    out = {}
    for base, evs in groups.items():
        a, b = [x.strip() for x in base.split(" vs. ", 1)]
        main = next((e for e in evs if any(m.get("sportsMarketType") == "moneyline" for m in e.get("markets", []))), None)
        if not main:
            continue
        start = (main.get("endDate") or "").replace(" ", "T") or None
        meta = match_meta(metas, a, b, start)
        if not meta or meta["event_id"] in out:
            continue
        entry = normalize_polymarket_soccer(evs, meta)
        if entry:
            keep = [{"slug": e.get("slug"), "title": e.get("title"),
                     "markets": [m for m in e.get("markets", []) if m.get("sportsMarketType") in ("moneyline", "spreads", "totals")]}
                    for e in evs]
            out[meta["event_id"]] = {"books": {"polymarket": entry}, "raw": {"events": keep}}
    return out


def fetch_polymarket(league: str, metas: list[dict]) -> dict:
    sid = POLY_SERIES.get(league)
    if not sid:
        raise SourceError(f"polymarket: no series id configured for league {league}")
    if not metas:
        return {}
    starts = [parse_iso(m["start_time"]) for m in metas]
    lo = (min(starts) - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    hi = (max(starts) + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    events, offset = [], 0
    while offset < 300:
        q = urllib.parse.urlencode({"series_id": sid, "closed": "false", "end_date_min": lo, "end_date_max": hi,
                                    "limit": 50, "offset": offset})
        page = http_json(f"{GAMMA}/events?{q}")
        events += page
        if len(page) < 50:
            break
        offset += 50
    if sources.is_soccer(league):
        return _fetch_polymarket_soccer(league, metas, events)
    out = {}
    for ev in events:
        m_ml = next((m for m in ev.get("markets", []) if m.get("sportsMarketType") == "moneyline"), None)
        if not m_ml or "vs." not in ev.get("title", ""):
            continue                      # props / first-TD-scorer events have no game moneyline
        a, b = [s.strip() for s in ev["title"].split("vs.", 1)]
        meta = match_meta(metas, a, b, (m_ml.get("gameStartTime") or ev.get("endDate") or "").replace(" ", "T") or None)
        if not meta or meta["event_id"] in out:
            continue
        entry = normalize_polymarket_event(ev, meta)
        if entry:
            keep = [m for m in ev["markets"] if m.get("sportsMarketType") in ("moneyline", "spreads", "totals")]
            out[meta["event_id"]] = {"books": {"polymarket": entry},
                                     "raw": {"slug": ev.get("slug"), "title": ev.get("title"), "markets": keep}}
    return out


# ------------------------------------------------------------------ Ladbrokes (OpenBet SiteServer, public JSON)
LAD = "https://ss-aka-ori.ladbrokes.com/openbet-ssviewer/Drilldown/2.31"
LAD_TYPE = {"nba": "136", "nfl": "4",
            # football: Class 97 English / 166 Spanish / 102 French / 165 UEFA Club Competitions -> type ids
            "eng.1": "442", "esp.1": "971", "fra.1": "472", "uefa.champions": "25230"}      # SiteServer type ids ("NBA", "NFL"), found via Category 6/1 -> Class 51/2


def _lad_price(outcome: dict) -> tuple[float | None, float | None]:
    """(decimal, handicap) from the outcome's live price (LP)."""
    for ch in outcome.get("children", []):
        p = ch.get("price")
        if not p or p.get("isActive") == "false":
            continue
        try:
            dec = 1 + float(p["priceNum"]) / float(p["priceDen"])
        except (KeyError, ValueError, ZeroDivisionError):
            try:
                dec = float(p["priceDec"])
            except (KeyError, ValueError):
                continue
        hv = p.get("handicapValueDec")
        try:
            hv = float(str(hv).strip(",")) if hv not in (None, "") else None
        except ValueError:
            hv = None
        return dec, hv
    return None, None


def normalize_ladbrokes_event(ev: dict, meta: dict) -> dict | None:
    dec = {}
    spreads, totals = [], []
    for ch in ev.get("children", []):
        m = ch.get("market")
        if not m or m.get("marketStatusCode") != "A" or m.get("isActive") == "false":
            continue
        tpl = m.get("templateMarketName")
        outs = [o["outcome"] for o in m.get("children", []) if "outcome" in o]
        if len(outs) != 2:
            continue
        if tpl == "Money Line":
            px = {side_of(meta, o["name"]): _lad_price(o)[0] for o in outs}
            if set(px) == {"home", "away"} and all(px.values()):
                dec["moneyline"] = px
        elif tpl == "Handicap 2-way":
            q = {side_of(meta, o["name"]): _lad_price(o) for o in outs}
            if set(q) == {"home", "away"} and all(v[0] and v[1] is not None for v in q.values()):
                spreads.append((q["home"][1], q["home"][0], q["away"][0], q["away"][1]))
        elif tpl == "Total Points":
            q = {o["name"].lower(): _lad_price(o) for o in outs}
            if set(q) == {"over", "under"} and all(v[0] and v[1] is not None for v in q.values()):
                totals.append((q["over"][1], q["over"][0], q["under"][0]))
    best = _main_pair([(c[0], c[1], c[2]) for c in spreads])
    if best:
        away_line = next(c[3] for c in spreads if c[0] == best[0] and c[1] == best[1])
        dec["spread"] = {"home_line": best[0], "home_odds": best[1], "away_line": away_line, "away_odds": best[2]}
    best = _main_pair(totals)
    if best:
        dec["total"] = {"line": best[0], "over_odds": best[1], "under_odds": best[2]}
    return _book_entry(dec, {"event_id": ev.get("id"), "name": ev.get("name"), "price_type": "LP (fractional->decimal)"}) if dec else None


def normalize_ladbrokes_soccer_event(ev: dict, meta: dict) -> dict | None:
    """Football: 'Match Betting' (3 outcomes H/D/A), 'Over/Under Total Goals' (one market per line), 'Handicap 2-way'."""
    dec, spreads, totals = {}, [], []
    for ch in ev.get("children", []):
        m = ch.get("market")
        if not m or m.get("marketStatusCode") != "A" or m.get("isActive") == "false":
            continue
        tpl = m.get("templateMarketName")
        outs = [o["outcome"] for o in m.get("children", []) if "outcome" in o]
        code = {o.get("outcomeMeaningMinorCode"): o for o in outs}
        if tpl == "Match Betting" and set(code) == {"H", "D", "A"}:
            px = {k: _lad_price(code[c])[0] for k, c in (("home", "H"), ("draw", "D"), ("away", "A"))}
            if all(px.values()):
                dec["moneyline_3way"] = px
        elif tpl == "Handicap 2-way" and set(code) == {"H", "A"}:
            h, a = _lad_price(code["H"]), _lad_price(code["A"])
            if h[0] and a[0] and h[1] is not None and a[1] is not None:
                spreads.append((h[1], h[0], a[0], a[1]))
        elif tpl == "Over/Under Total Goals" and set(code) == {"H", "L"}:
            o_, u_ = _lad_price(code["H"]), _lad_price(code["L"])
            if o_[0] and u_[0] and o_[1] is not None:
                totals.append((o_[1], o_[0], u_[0]))
    best = _main_pair([(c[0], c[1], c[2]) for c in spreads], half_lines_only=True)
    if best:
        away_line = next(c[3] for c in spreads if c[0] == best[0] and c[1] == best[1])
        dec["spread"] = {"home_line": best[0], "home_odds": best[1], "away_line": away_line, "away_odds": best[2]}
    best = _main_pair(totals, half_lines_only=True)
    if best:
        dec["total"] = {"line": best[0], "over_odds": best[1], "under_odds": best[2]}
    return _book_entry(dec, {"event_id": ev.get("id"), "name": ev.get("name"), "price_type": "LP (fractional->decimal)"}) if dec else None


def fetch_ladbrokes(league: str, metas: list[dict]) -> dict:
    tid = LAD_TYPE.get(league)
    if not tid:
        raise SourceError(f"ladbrokes: no SiteServer type id configured for league {league}")
    if not metas:
        return {}
    q = urllib.parse.urlencode({"simpleFilter": "event.eventStatusCode:equals:A", "translationLang": "en",
                                "responseFormat": "json"})
    q += "&" + urllib.parse.urlencode({"simpleFilter": "event.isStarted:isFalse"})
    d = http_json(f"{LAD}/EventToOutcomeForType/{tid}?{q}", timeout=40)
    errs = [c["error"] for c in d.get("SSResponse", {}).get("children", []) if "error" in c]
    if errs:
        raise SourceError(f"ladbrokes SiteServer error: {errs[0]}")
    out = {}
    for c in d.get("SSResponse", {}).get("children", []):
        ev = c.get("event")
        if not ev or " v " not in ev.get("name", ""):
            continue
        soccer = sources.is_soccer(league)
        if soccer and ev.get("eventSortCode") != "MTCH":
            continue                         # specials ('... Lucky Dip ...') are not matches
        a, b = [s.strip() for s in ev["name"].split(" v ", 1)]
        meta = match_meta(metas, a, b, ev.get("startTime"))
        if not meta or meta["event_id"] in out:
            continue
        entry = (normalize_ladbrokes_soccer_event if soccer else normalize_ladbrokes_event)(ev, meta)
        if entry:
            keep_names = ("Match Betting", "Handicap 2-way", "Over/Under Total Goals") if soccer else \
                ("Money Line", "Handicap 2-way", "Total Points")
            keep = [ch for ch in ev["children"] if ch.get("market", {}).get("templateMarketName") in keep_names]
            out[meta["event_id"]] = {"books": {"Ladbrokes": entry},
                                     "raw": {"id": ev.get("id"), "name": ev.get("name"), "startTime": ev.get("startTime"),
                                             "markets": keep}}
    return out


# ------------------------------------------------------------------ Stake (logged-out GraphQL used by the site)
STAKE_GQL = "https://stake.com/_api/graphql"
STAKE_TOURNAMENT = {"nba": ("basketball", "usa", "nba"), "nfl": ("american-football", "usa", "nfl"),
                    "eng.1": ("soccer", "england", "premier-league"), "esp.1": ("soccer", "spain", "la-liga"),
                    "fra.1": ("soccer", "france", "ligue-1"),
                    "uefa.champions": ("soccer", "international-clubs", "uefa-champions-league"),
                    "uefa.europa": ("soccer", "international-clubs", "uefa-europa-league")}
STAKE_QUERY = ("query($s:String!,$c:String!,$t:String!){ slugTournament(sport:$s, category:$c, tournament:$t){ id name "
               "fixtureList(type: upcoming, limit: 50){ id slug status data{ __typename ... on SportFixtureDataMatch{ "
               "startTime competitors{ name } } } groups{ name templates{ name markets{ name status specifiers "
               "outcomes{ name odds active } } } } } } }")
_HCP_RE = re.compile(r"\(([+-]?\d+(?:\.\d+)?)\)\s*$")


def normalize_stake_fixture(fx: dict, meta: dict) -> dict | None:
    main = next((g for g in fx.get("groups", []) if g["name"] == "main"), None)
    if not main:
        return None
    dec, spreads, totals = {}, [], []
    for tpl in main["templates"]:
        for m in tpl["markets"]:
            if m.get("status") != "active":
                continue
            outs = [o for o in m["outcomes"] if o.get("active") and o.get("odds")]
            if len(outs) != 2:
                continue
            if tpl["name"] == "Winner (Incl. Overtime)":
                px = {side_of(meta, o["name"]): float(o["odds"]) for o in outs}
                if set(px) == {"home", "away"}:
                    dec["moneyline"] = px
            elif tpl["name"] == "Handicap (Incl. Overtime)":
                q = {}
                for o in outs:
                    mm = _HCP_RE.search(o["name"])
                    s = side_of(meta, _HCP_RE.sub("", o["name"]).strip())
                    if mm and s:
                        q[s] = (float(mm.group(1)), float(o["odds"]))
                if set(q) == {"home", "away"}:
                    spreads.append((q["home"][0], q["home"][1], q["away"][1], q["away"][0]))
            elif tpl["name"] == "Total (Incl. Overtime)":
                q = {}
                for o in outs:
                    w = o["name"].split()
                    if len(w) == 2 and w[0].lower() in ("over", "under"):
                        q[w[0].lower()] = (float(w[1]), float(o["odds"]))
                if set(q) == {"over", "under"} and q["over"][0] == q["under"][0]:
                    totals.append((q["over"][0], q["over"][1], q["under"][1]))
    best = _main_pair([(c[0], c[1], c[2]) for c in spreads])
    if best:
        al = next(c[3] for c in spreads if c[0] == best[0] and c[1] == best[1])
        dec["spread"] = {"home_line": best[0], "home_odds": best[1], "away_line": al, "away_odds": best[2]}
    best = _main_pair(totals)
    if best:
        dec["total"] = {"line": best[0], "over_odds": best[1], "under_odds": best[2]}
    return _book_entry(dec, {"fixture": fx.get("slug")}) if dec else None


def normalize_stake_soccer_fixture(fx: dict, meta: dict) -> dict | None:
    """Football: '1x2' (home/draw/away), 'Asian Handicap' ('Team (-0.5)') and 'Asian Total' ('Over 2.5'); half lines only."""
    main = next((g for g in fx.get("groups", []) if g["name"] == "main"), None)
    if not main:
        return None
    dec, spreads, totals = {}, [], []
    for tpl in main["templates"]:
        for m in tpl["markets"]:
            if m.get("status") != "active":
                continue
            outs = [o for o in m["outcomes"] if o.get("active") and o.get("odds")]
            if tpl["name"] == "1x2" and len(outs) == 3:
                px = {}
                for o in outs:
                    k = "draw" if o["name"].strip().lower() == "draw" else side_of(meta, o["name"])
                    if k:
                        px[k] = float(o["odds"])
                if set(px) == {"home", "draw", "away"}:
                    dec["moneyline_3way"] = px
            elif tpl["name"] == "Asian Handicap" and len(outs) == 2:
                q = {}
                for o in outs:
                    mm = _HCP_RE.search(o["name"])
                    sd = side_of(meta, _HCP_RE.sub("", o["name"]).strip())
                    if mm and sd:
                        q[sd] = (float(mm.group(1)), float(o["odds"]))
                if set(q) == {"home", "away"}:
                    spreads.append((q["home"][0], q["home"][1], q["away"][1], q["away"][0]))
            elif tpl["name"] == "Asian Total" and len(outs) == 2:
                q = {}
                for o in outs:
                    w = o["name"].split()
                    if len(w) == 2 and w[0].lower() in ("over", "under"):
                        q[w[0].lower()] = (float(w[1]), float(o["odds"]))
                if set(q) == {"over", "under"} and q["over"][0] == q["under"][0]:
                    totals.append((q["over"][0], q["over"][1], q["under"][1]))
    best = _main_pair([(c[0], c[1], c[2]) for c in spreads], half_lines_only=True)
    if best:
        al = next(c[3] for c in spreads if c[0] == best[0] and c[1] == best[1])
        dec["spread"] = {"home_line": best[0], "home_odds": best[1], "away_line": al, "away_odds": best[2]}
    best = _main_pair(totals, half_lines_only=True)
    if best:
        dec["total"] = {"line": best[0], "over_odds": best[1], "under_odds": best[2]}
    return _book_entry(dec, {"fixture": fx.get("slug")}) if dec else None


def fetch_stake(league: str, metas: list[dict]) -> dict:
    tt = STAKE_TOURNAMENT.get(league)
    if not tt:
        raise SourceError(f"stake: no tournament slug configured for league {league}")
    if not metas:
        return {}
    d = http_json(STAKE_GQL, body={"query": STAKE_QUERY, "variables": {"s": tt[0], "c": tt[1], "t": tt[2]}},
                  headers={"Origin": "https://stake.com", "Referer": f"https://stake.com/sports/{tt[0]}/{tt[1]}/{tt[2]}",
                           "x-language": "en"}, timeout=40)
    if d.get("errors"):
        raise SourceError(f"stake GraphQL errors: {str(d['errors'])[:200]}")
    t = (d.get("data") or {}).get("slugTournament")
    if not t:
        raise SourceError("stake: tournament not found (slug changed?)")
    out = {}
    for fx in t["fixtureList"]:
        data = fx.get("data") or {}
        comp = [c["name"] for c in data.get("competitors", [])]
        if len(comp) != 2 or fx.get("status") != "active":
            continue
        start = norm_iso(parsedate_to_datetime(data["startTime"]).astimezone(timezone.utc).isoformat())
        meta = match_meta(metas, comp[0], comp[1], start)
        if not meta or meta["event_id"] in out:
            continue
        entry = (normalize_stake_soccer_fixture if sources.is_soccer(league) else normalize_stake_fixture)(fx, meta)
        if entry:
            out[meta["event_id"]] = {"books": {"Stake": entry},
                                     "raw": {"slug": fx.get("slug"), "main": [g for g in fx["groups"] if g["name"] == "main"]}}
    return out


# ------------------------------------------------------------------ The Odds API (optional, key needed)
def fetch_oddsapi(league: str, metas: list[dict]) -> dict:
    key = os.environ.get("ODDS_API_KEY", "").strip()
    if not key:
        raise SourceError("ODDS_API_KEY not set (optional source, skipped)")
    q = urllib.parse.urlencode({"apiKey": key, "regions": "us,eu", "markets": "h2h,spreads,totals",
                                "oddsFormat": "american", "dateFormat": "iso"})
    data = http_json(sources.ODDS_API.format(key=LEAGUES[league][2]) + "?" + q)
    out = {}
    for ev in data:
        meta = match_meta(metas, ev["home_team"], ev["away_team"], ev["commence_time"])
        if meta and meta["event_id"] not in out:
            books = sources.normalize_oddsapi_event(ev)
            out[meta["event_id"]] = {"books": books, "raw": ev}
    return out


FETCHERS = {"espn": fetch_espn, "polymarket": fetch_polymarket, "ladbrokes": fetch_ladbrokes,
            "stake": fetch_stake, "oddsapi": fetch_oddsapi}


def parse_sources(spec) -> list[str]:
    """'espn,polymarket' | 'all' | ['espn','stake'] -> validated list ('all' = every source incl. optional oddsapi)."""
    if isinstance(spec, str):
        spec = [s for s in re.split(r"[,\s]+", spec.strip()) if s]
    names = []
    for s in spec:
        s = s.lower()
        for n in (ALL_SOURCES if s == "all" else (s,)):
            if s == "all" and n == "oddsapi" and not os.environ.get("ODDS_API_KEY", "").strip():
                continue            # optional source: 'all' only includes it when a key exists
            if n not in FETCHERS:
                raise ValueError(f"unknown source {n!r}; choose from {', '.join(FETCHERS)} or 'all'")
            if n not in names:
                names.append(n)
    return names


def add_decimal_mirror(books: dict) -> dict:
    """Give every book a `current_decimal` (derived from American if the source did not supply native decimals)."""
    for b in books.values():
        cur = b.get("current")
        if cur and not b.get("current_decimal"):
            dec = {}
            for mname, q in cur.items():
                dec[mname] = {k: (round(om.american_to_decimal(v), 5) if k.endswith("odds") or k in ("home", "away", "draw") else v)
                              for k, v in q.items()}
            b["current_decimal"] = dec
    return books


# ------------------------------------------------------------------ orchestration
def snapshot_multi(store, league: str, metas: list[dict], names: list[str], note: str | None = None,
                   fetchers: dict | None = None) -> dict:
    """Fetch every requested source for `metas` (isolated: one failing source never affects the others) and write ONE
    merged snapshot per event. Returns {'refs': [...], 'status': {source: {...}}}."""
    fetchers = fetchers or FETCHERS
    status, results = {}, {}
    for n in names:
        t0 = time.time()
        try:
            results[n] = fetchers[n](league, metas)
            status[n] = {"ok": True, "events": len(results[n]), "secs": round(time.time() - t0, 1)}
        except Exception as e:           # deliberately broad: a source must never take the others down
            status[n] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:300], "secs": round(time.time() - t0, 1)}
    refs = []
    label = "espn_core_odds" if names == ["espn"] else "multi"
    for m in metas:
        books, raws, got = {}, {}, []
        for n, res in results.items():
            r = res.get(m["event_id"])
            if r:
                books.update(r["books"]); raws[n] = r["raw"]; got.append(n)
        if not books:
            continue
        snap = {"schema": 2, "fetched_at": chain.utcnow_iso(), "source": label, "league": league,
                "event_id": m["event_id"], "event": {k: m[k] for k in ("sport", "league", "home", "away", "start_time", "status")},
                "books": add_decimal_mirror(books), "sources_ok": got, "sources_status": status,
                "raw": raws["espn"] if names == ["espn"] else raws}
        if note:
            snap["note"] = note
        refs.append(store.save_snapshot(snap))
    return {"refs": refs, "status": status}
