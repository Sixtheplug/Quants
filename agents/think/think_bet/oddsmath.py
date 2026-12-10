"""Pure odds / probability / scoring math. No I/O."""
from __future__ import annotations
import math

EPS = 1e-9


def american_to_decimal(a: float) -> float:
    a = float(a)
    if a == 0 or -100 < a < 100:
        raise ValueError(f"invalid American odds: {a}")
    return 1 + a / 100.0 if a > 0 else 1 + 100.0 / abs(a)


def decimal_to_american(d: float) -> int:
    d = float(d)
    if d <= 1:
        raise ValueError(f"invalid decimal odds: {d}")
    return int(round((d - 1) * 100)) if d >= 2 else int(round(-100 / (d - 1)))


def implied_prob(american: float) -> float:
    """Raw implied probability (includes the vig)."""
    return 1.0 / american_to_decimal(american)


def prob_to_american(p: float) -> float:
    """Fair American price for probability p (may be fractional, e.g. -105.0)."""
    if not 0 < p < 1:
        raise ValueError("p must be in (0,1)")
    return -100 * p / (1 - p) if p >= 0.5 else 100 * (1 - p) / p


def devig_two_way(a1: float, a2: float, method: str = "multiplicative") -> tuple[float, float]:
    """No-vig probabilities for a two-way market from two American prices.

    multiplicative: proportional normalisation (default).
    power: solve k so that p1^k + p2^k = 1 (shifts more vig onto the longshot).
    """
    q1, q2 = implied_prob(a1), implied_prob(a2)
    if method == "multiplicative":
        s = q1 + q2
        return q1 / s, q2 / s
    if method == "power":
        lo, hi = 0.5, 5.0
        for _ in range(200):
            k = (lo + hi) / 2
            if q1 ** k + q2 ** k > 1:
                lo = k
            else:
                hi = k
        k = (lo + hi) / 2
        return q1 ** k, q2 ** k
    raise ValueError(f"unknown devig method {method}")


def devig_n_way(odds: list[float], method: str = "multiplicative") -> list[float]:
    """No-vig probabilities for an n-way market (e.g. football home/draw/away) from American prices."""
    q = [implied_prob(a) for a in odds]
    if method == "multiplicative":
        s = sum(q)
        return [x / s for x in q]
    if method == "power":
        lo, hi = 0.5, 5.0
        for _ in range(200):
            k = (lo + hi) / 2
            if sum(x ** k for x in q) > 1:
                lo = k
            else:
                hi = k
        k = (lo + hi) / 2
        return [x ** k for x in q]
    raise ValueError(f"unknown devig method {method}")


def edge(p_used: float, p_market_novig: float) -> float:
    return p_used - p_market_novig


def blend(p_model: float, p_market: float, w_model: float) -> float:
    if not 0 <= w_model <= 1:
        raise ValueError("blend weight must be in [0,1]")
    return w_model * p_model + (1 - w_model) * p_market


def ev_per_unit(p: float, dec: float) -> float:
    return p * dec - 1


def kelly_fraction(p: float, dec: float) -> float:
    """Full-Kelly fraction of bankroll (0 if no edge)."""
    b = dec - 1
    if b <= 0:
        return 0.0
    return max(0.0, (p * dec - 1) / b)


def stake_units(p: float, dec: float, kelly_mult: float = 0.25, cap_frac: float = 0.02,
                bankroll: float = 100.0) -> float:
    f = min(kelly_mult * kelly_fraction(p, dec), cap_frac)
    return round(f * bankroll, 2)


# ---------------------------------------------------------------- CLV
def clv_ev(dec_offered: float, p_close_novig: float) -> float:
    """Primary CLV: expected value per unit staked at the *fair closing* probability.
    = p_close * dec_offered - 1.  Positive => we got a better price than the close."""
    return p_close_novig * dec_offered - 1


def clv_prob_pts(dec_offered: float, p_close_novig: float) -> float:
    """CLV in probability points: no-vig close prob minus our break-even prob (1/dec)."""
    return p_close_novig - 1 / dec_offered


def selection_line_value(market: str, selection: str, line: float | None) -> float | None:
    """Map a line to 'higher is better for the bettor' scale."""
    if line is None:
        return None
    if market == "spread":
        return line            # selection's own handicap, e.g. +4.5 better than +3.5
    if market == "total":
        return -line if selection == "over" else line
    return None


def line_adjusted_close_prob(market: str, selection: str, pick_line, close_line, p_close: float,
                             slope_per_point: float) -> tuple[float, bool]:
    """Re-express the closing probability at *our* line when the line moved.
    Returns (prob, adjusted?). Approximation: linear slope in probability per point."""
    if market == "moneyline" or pick_line is None or close_line is None or pick_line == close_line:
        return p_close, False
    v_pick = selection_line_value(market, selection, pick_line)
    v_close = selection_line_value(market, selection, close_line)
    p = p_close + slope_per_point * (v_pick - v_close)
    return min(0.99, max(0.01, p)), True


# ---------------------------------------------------------------- scoring
def log_loss(p: float, y: int) -> float:
    p = min(1 - EPS, max(EPS, p))
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def brier(p: float, y: int) -> float:
    return (p - y) ** 2
