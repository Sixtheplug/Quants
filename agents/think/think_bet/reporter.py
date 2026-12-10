"""Running statistics from picks + grades (read-only)."""
from __future__ import annotations
import math
from collections import defaultdict
from . import chain
from .store import Store


def _mean(xs): return sum(xs) / len(xs) if xs else None
def _se(xs):
    n = len(xs)
    if n < 2: return None
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1) / n)


def summarize(rows: list[dict]) -> dict:
    """rows: joined {pick, grade}. Headline stats exclude stale/missing closes and voids."""
    picks = [r for r in rows if r["pick"]["kind"] == "pick"]
    passes = [r for r in rows if r["pick"]["kind"] == "pass"]
    settled = [r for r in picks if r["grade"]["result"] in ("win", "loss", "push")]
    clv_rows = [r for r in picks if r["grade"]["clv_ev"] is not None and r["grade"]["close"]["quality"] == "ok"]
    clv = [r["grade"]["clv_ev"] for r in clv_rows]
    clvp = [r["grade"]["clv_prob_pts"] for r in clv_rows]
    staked = sum(r["pick"]["stake_units"] for r in settled if r["grade"]["result"] != "push")
    profit = sum(r["grade"]["profit_units"] for r in settled)
    scored = [r for r in picks if r["grade"].get("scores") and r["grade"]["scores"]["market_at_close"]]
    def avg(key, which):
        v = [r["grade"]["scores"][which][key] for r in scored if r["grade"]["scores"].get(which)]
        return _mean(v)
    pass_clv = [r["grade"]["clv_ev"] for r in passes if r["grade"]["clv_ev"] is not None and r["grade"]["close"]["quality"] == "ok"]
    out = {
        "picks_graded": len(picks), "passes_graded": len(passes), "settled": len(settled),
        "wins": sum(r["grade"]["result"] == "win" for r in settled), "losses": sum(r["grade"]["result"] == "loss" for r in settled),
        "pushes": sum(r["grade"]["result"] == "push" for r in settled),
        "units_staked": round(staked, 2), "profit_units": round(profit, 2), "roi": (profit / staked) if staked else None,
        "clv_n": len(clv), "clv_mean": _mean(clv), "clv_se": _se(clv),
        "clv_t": (_mean(clv) / _se(clv)) if _se(clv) else None,
        "clv_prob_pts_mean": _mean(clvp),
        "pct_beat_close": (sum(c > 0 for c in clv) / len(clv)) if clv else None,
        "clv_excluded_stale_or_missing": len([r for r in picks if r["grade"]["clv_ev"] is None or r["grade"]["close"]["quality"] != "ok"]),
        "clv_line_adjusted_n": len([r for r in clv_rows if r["grade"]["close"]["line_moved"]]),
        "scored_n": len(scored),
        "log_loss_model": avg("log_loss", "model"), "log_loss_used": avg("log_loss", "used"),
        "log_loss_market_pick": avg("log_loss", "market_at_pick"), "log_loss_market_close": avg("log_loss", "market_at_close"),
        "brier_model": avg("brier", "model"), "brier_used": avg("brier", "used"),
        "brier_market_pick": avg("brier", "market_at_pick"), "brier_market_close": avg("brier", "market_at_close"),
        "pass_clv_mean": _mean(pass_clv), "pass_n": len(pass_clv),
    }
    return out


def build(store: Store, track: str):
    picks = {r["id"]: r for r in chain.read_records(store.picks_path(track))}
    grades = chain.read_records(store.grades_path(track))
    rows = [{"pick": picks[g["pick_id"]], "grade": g} for g in grades if g["pick_id"] in picks and g["result"] != "void"]
    n_open = len([p for p in picks.values() if p["kind"] == "pick"]) - len([r for r in rows if r["pick"]["kind"] == "pick"])
    return rows, {"picks_total": len([p for p in picks.values() if p["kind"] == "pick"]),
                  "passes_total": len([p for p in picks.values() if p["kind"] == "pass"]), "picks_open_or_void": n_open}


def _f(x, fmt="{:+.2%}", none="n/a"):
    return none if x is None else fmt.format(x)


def render(track: str, totals: dict, rows: list[dict]) -> str:
    from .picker import LABELS
    s = summarize(rows)
    L = [f"=== Think report: track={track}  [{LABELS[track]}] ===",
         f"picks logged: {totals['picks_total']} (graded {s['picks_graded']}, open/void {totals['picks_open_or_void']}); "
         f"passes logged: {totals['passes_total']}"]
    if track != "live":
        L.append("!! NOT a public record: this track is development/test data.")
    L += [f"record W-L-P: {s['wins']}-{s['losses']}-{s['pushes']}   staked {s['units_staked']}u   profit {s['profit_units']:+}u   ROI {_f(s['roi'])}",
          f"CLV (EV at fair close): mean {_f(s['clv_mean'])}  se {_f(s['clv_se'])}  t={_f(s['clv_t'], '{:.2f}')}  n={s['clv_n']}  "
          f"| prob pts {_f(s['clv_prob_pts_mean'], '{:+.2%}')}  | beat close {_f(s['pct_beat_close'], '{:.1%}')}",
          f"   (excluded from CLV: {s['clv_excluded_stale_or_missing']} stale/missing close; {s['clv_line_adjusted_n']} line-adjusted)",
          f"log loss  model {_f(s['log_loss_model'], '{:.4f}')} | used {_f(s['log_loss_used'], '{:.4f}')} | market@pick {_f(s['log_loss_market_pick'], '{:.4f}')} | market@close {_f(s['log_loss_market_close'], '{:.4f}')}",
          f"Brier     model {_f(s['brier_model'], '{:.4f}')} | used {_f(s['brier_used'], '{:.4f}')} | market@pick {_f(s['brier_market_pick'], '{:.4f}')} | market@close {_f(s['brier_market_close'], '{:.4f}')}   (lower is better; n={s['scored_n']})",
          f"passed sides: mean CLV {_f(s['pass_clv_mean'])} (n={s['pass_n']})  <- should be <= ~0 if passing well"]
    if s["clv_n"] < 100:
        L.append(f"NOTE: n={s['clv_n']} < 100 graded CLV picks: statistically weak. Judge by t-stat, not by P&L.")
    for title, keyf in (("by sport", lambda r: r["pick"]["event"]["sport"]), ("by league", lambda r: r["pick"]["event"]["league"]),
                        ("by market", lambda r: r["pick"]["market"]),
                        ("by sport/market", lambda r: f"{r['pick']['event']['sport']}/{r['pick']['market']}")):
        groups = defaultdict(list)
        for r in rows:
            groups[keyf(r)].append(r)
        L.append(f"-- {title}")
        L.append(f"  {'group':<22}{'n':>4}{'CLV mean':>10}{'beat%':>8}{'ROI':>9}{'units':>9}{'LL mdl':>8}{'LL mkt':>8}{'Brier m':>9}{'Brier k':>9}")
        for k in sorted(groups):
            g = summarize(groups[k])
            L.append(f"  {k:<22}{g['picks_graded']:>4}{_f(g['clv_mean']):>10}{_f(g['pct_beat_close'], '{:.0%}'):>8}"
                     f"{_f(g['roi'], '{:+.1%}'):>9}{g['profit_units']:>+9.2f}{_f(g['log_loss_model'], '{:.3f}'):>8}"
                     f"{_f(g['log_loss_market_close'], '{:.3f}'):>8}{_f(g['brier_model'], '{:.3f}'):>9}{_f(g['brier_market_close'], '{:.3f}'):>9}")
    return "\n".join(L)
