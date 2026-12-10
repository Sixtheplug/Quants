"""Neutral helpers for reading normalised market quotes (used by both picker and grader)."""
from __future__ import annotations
from . import oddsmath as om

MARKETS = {"moneyline": ("home", "away"), "moneyline_3way": ("home", "draw", "away"),
           "spread": ("home", "away"), "total": ("over", "under")}
THREE_WAY = ("moneyline_3way",)   # football 1X2: result after 90 min + stoppage time; a draw is a LOSS for home/away backers
SOCCER_MARKETS = ("moneyline_3way", "spread", "total")   # football has no 2-way moneyline (draw is a result)


def is_quarter_line(line) -> bool:
    """Asian quarter lines (x.25 / x.75) settle as half-win/half-loss, which this tool does not model."""
    return line is not None and abs(float(line) * 2 - round(float(line) * 2)) > 1e-9


def other(selection: str) -> str:
    return {"home": "away", "away": "home", "over": "under", "under": "over"}[selection]


def selection_quote(markets: dict | None, market: str, selection: str) -> dict | None:
    """Return {'line','odds','opp_odds','opp_line'} for the selection, or None if unavailable."""
    if not markets or market not in markets or selection not in MARKETS.get(market, ()):
        return None
    m = markets[market]
    if market == "moneyline_3way":
        if not all(k in m for k in ("home", "draw", "away")):
            return None
        return {"line": None, "odds": m[selection], "opp_odds": None, "opp_line": None, "selection": selection,
                "all_odds": {"home": m["home"], "draw": m["draw"], "away": m["away"]}}
    if market == "moneyline":
        return {"line": None, "odds": m[selection], "opp_odds": m[other(selection)], "opp_line": None}
    if market == "spread":
        o = other(selection)
        return {"line": m[f"{selection}_line"], "odds": m[f"{selection}_odds"],
                "opp_odds": m[f"{o}_odds"], "opp_line": m[f"{o}_line"]}
    if market == "total":
        o = other(selection)
        return {"line": m["line"], "odds": m[f"{selection}_odds"], "opp_odds": m[f"{o}_odds"], "opp_line": m["line"]}
    return None


def novig_prob(q: dict, method: str = "multiplicative") -> float:
    if q.get("all_odds"):       # 3-way: de-vig home/draw/away together, return the selection's share
        keys = ["home", "draw", "away"]
        probs = om.devig_n_way([q["all_odds"][k] for k in keys], method)
        return dict(zip(keys, probs))[q["selection"]]
    return om.devig_two_way(q["odds"], q["opp_odds"], method)[0]


def outcome(market: str, selection: str, line, home_score: float, away_score: float):
    """Return 1 (win), 0 (loss) or None (push) for the selection."""
    if market == "moneyline_3way":
        res = "home" if home_score > away_score else ("away" if away_score > home_score else "draw")
        return int(res == selection)          # never a push: a draw simply loses home/away and wins "draw"
    if market == "moneyline":
        if home_score == away_score:
            return None
        return int((home_score > away_score) == (selection == "home"))
    if market == "spread":
        mine, theirs = (home_score, away_score) if selection == "home" else (away_score, home_score)
        diff = mine + line - theirs
        return None if diff == 0 else int(diff > 0)
    if market == "total":
        tot = home_score + away_score
        if tot == line:
            return None
        return int((tot > line) == (selection == "over"))
    raise ValueError(market)


# ---------------------------------------------------------------- book sharpness
# Lower rank = sharper (lower margin, closer to the efficient price). Used for (a) the default book of a
# pick and (b) the no-vig CLOSE benchmark in the grader. Order chosen 2026-12-10, see README:
#   Pinnacle > polymarket (exchange, no vig, deep NBA/NFL books) > DraftKings (ESPN feed, ~4.5% margin)
#   > other US books > Ladbrokes (~5-8% margin) > Stake (~6-8% margin) > anything unknown.
BOOK_RANK = {"pinnacle": 0, "circa": 1, "circa sports": 1, "polymarket": 5, "draftkings": 10, "draft kings": 10,
             "fanduel": 11, "betmgm": 12, "caesars": 13, "espn bet": 14, "bet365": 15, "ladbrokes": 20, "stake": 30}
UNKNOWN_RANK = 40


def book_rank(name: str) -> int:
    return BOOK_RANK.get(str(name).strip().lower(), UNKNOWN_RANK)


def books_by_sharpness(books: dict, market: str | None = None, which: str = "current") -> list[str]:
    """Book names (that quote `market` in `which`, if given) sorted sharpest first; ties keep alphabetical order."""
    out = []
    for name, b in books.items():
        mk_ = (b or {}).get(which)
        if market is not None and not (mk_ and market in mk_):
            continue
        if market is None and not mk_:
            continue
        out.append(name)
    return sorted(out, key=lambda n: (book_rank(n), n))


def sharpest_book(books: dict, market: str | None = None, which: str = "current") -> str | None:
    s = books_by_sharpness(books, market, which)
    return s[0] if s else None
