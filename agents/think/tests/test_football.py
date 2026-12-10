"""Football (soccer) tests: 3-way moneyline, goal totals, Asian-style spreads, regulation-time grading, name matching and the
four keyless odds sources (saved real responses from 2026-12-10, no network)."""
import json, os, shutil, sys, tempfile, unittest, warnings
warnings.simplefilter("ignore", ResourceWarning)
from datetime import datetime, timezone, timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from think_bet import chain, oddsmath as om, markets as mk, picker, grader, sources, verify as vf, cli, multibook as mb
from think_bet.store import Store

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
NOW = datetime.now(timezone.utc)
def fixture(n):
    with open(os.path.join(FIX, n)) as f: return json.load(f)
def iso(dt): return dt.strftime("%Y-%m-%dT%H:%M:%S.000000Z")
def iso_s(dt): return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
def fresh():
    d = tempfile.mkdtemp(prefix="think_fb_"); return Store(d), d

LEAGUES = ("eng.1", "esp.1", "fra.1", "uefa.champions")
ML3 = lambda h, d, a: {"moneyline_3way": {"home": h, "draw": d, "away": a}}


def fb_snapshot(st, eid, start, fetched, league="eng.1", cur=None, close=None, home="Fulham", away="Brentford"):
    cur = cur or dict(ML3(150, 250, 190), total={"line": 2.5, "over_odds": -110, "under_odds": -110},
                      spread={"home_line": -0.5, "home_odds": 110, "away_line": 0.5, "away_odds": -130})
    snap = {"schema": 2, "fetched_at": fetched, "source": "TEST-synthetic", "league": league, "event_id": eid,
            "event": {"sport": "soccer", "league": league, "home": home, "away": away, "start_time": start, "status": "scheduled"},
            "books": {"TESTBOOK": {"open": None, "close": close, "current": cur}}}
    return st.save_snapshot(snap)


class FootballMath(unittest.TestCase):
    def test_three_way_devig_sums_to_one_and_shrinks_overround(self):
        for m in ("multiplicative", "power"):
            p = om.devig_n_way([150, 250, 190], m)
            self.assertAlmostEqual(sum(p), 1.0, places=9)
        raw = sum(om.implied_prob(a) for a in (150, 250, 190)); self.assertGreater(raw, 1.0)

    def test_quote_and_novig_for_each_selection(self):
        cur = ML3(150, 250, 190)
        ps = {}
        for sel in ("home", "draw", "away"):
            q = mk.selection_quote(cur, "moneyline_3way", sel)
            self.assertEqual(q["all_odds"], {"home": 150, "draw": 250, "away": 190}); self.assertIsNone(q["opp_odds"])
            ps[sel] = mk.novig_prob(q)
        self.assertAlmostEqual(sum(ps.values()), 1.0, places=9)
        self.assertGreater(ps["home"], ps["away"]); self.assertGreater(ps["away"], ps["draw"])
        self.assertIsNone(mk.selection_quote({"moneyline_3way": {"home": 1, "away": 2}}, "moneyline_3way", "draw"))
        self.assertIsNone(mk.selection_quote(cur, "moneyline", "home"))           # no 2-way moneyline in football

    def test_outcomes_draw_is_a_loss_not_a_push(self):
        o = lambda sel, h, a: mk.outcome("moneyline_3way", sel, None, h, a)
        self.assertEqual((o("home", 2, 1), o("draw", 2, 1), o("away", 2, 1)), (1, 0, 0))
        self.assertEqual((o("home", 1, 1), o("draw", 1, 1), o("away", 1, 1)), (0, 1, 0))
        self.assertEqual((o("home", 0, 3), o("draw", 0, 3), o("away", 0, 3)), (0, 0, 1))
        self.assertEqual(mk.outcome("total", "over", 2.5, 2, 1), 1)                 # 3 goals
        self.assertEqual(mk.outcome("total", "under", 2.5, 1, 1), 1)
        self.assertIsNone(mk.outcome("total", "over", 3.0, 2, 1))                   # whole line pushes
        self.assertEqual(mk.outcome("spread", "home", -0.5, 1, 0), 1)
        self.assertEqual(mk.outcome("spread", "away", 0.5, 1, 1), 1)                # +0.5 away covers a draw
        self.assertEqual(mk.outcome("spread", "home", -0.5, 1, 1), 0)

    def test_quarter_lines_detected(self):
        self.assertTrue(mk.is_quarter_line(2.75)); self.assertTrue(mk.is_quarter_line(-0.25))
        self.assertFalse(mk.is_quarter_line(2.5)); self.assertFalse(mk.is_quarter_line(2.0)); self.assertFalse(mk.is_quarter_line(None))


class FootballLeagues(unittest.TestCase):
    def test_required_leagues_are_wired_with_espn_slugs(self):
        for lg in LEAGUES:
            self.assertTrue(sources.is_soccer(lg)); self.assertEqual(sources.LEAGUES[lg][1], lg)
            self.assertIn(lg, mb.POLY_SERIES); self.assertIn(lg, mb.LAD_TYPE); self.assertIn(lg, mb.STAKE_TOURNAMENT)
        self.assertEqual(set(LEAGUES), set(sources.FOOTBALL_LEAGUES))

    def test_default_data_root_is_thinks_and_live_logs_start_empty(self):
        from think_bet.store import DEFAULT_ROOT
        if "THINK_ROOT" not in os.environ:
            self.assertEqual(DEFAULT_ROOT, "/workspace/think/betting/data")
        self.assertNotIn("/workspace/betting/", DEFAULT_ROOT + "/")

    def test_cli_accepts_football_markets_and_draw(self):
        st, d = fresh()
        try:
            with self.assertRaises(SystemExit) as cm:      # argparse rejects a bad choice with exit 2, not a traceback
                cli.main(["--root", d, "pick", "--league", "eng.1", "--event", "1", "--market", "moneyline_3way",
                          "--selection", "nobody", "--p-model", "0.3"])
            self.assertEqual(cm.exception.code, 2)
            rc = cli.main(["--root", d, "pick", "--track", "test", "--league", "eng.1", "--event", "nope",
                           "--market", "moneyline_3way", "--selection", "draw", "--p-model", "0.3",
                           "--reasoning", "synthetic cli test", "--no-refresh"])
            self.assertEqual(rc, 1)                       # parsed fine, then 'no snapshot' error
        finally:
            shutil.rmtree(d, ignore_errors=True)


class FootballTeamMatching(unittest.TestCase):
    def test_club_names_differ_per_book(self):
        sim = mb.team_sim
        for a, b in [("Fulham FC", "Fulham"), ("Brighton", "Brighton & Hove Albion"), ("Man Utd", "Manchester United"),
                     ("Olympique Lyon", "Olympique Lyonnais"), ("Atletico Madrid", "Atlético Madrid"),
                     ("Stade Rennais", "Rennes"), ("PSG", "Paris Saint-Germain"), ("Wolves", "Wolverhampton Wanderers"),
                     ("Athletic Bilbao", "Athletic Club"), ("AFC Bournemouth", "Bournemouth"), ("RC Celta de Vigo", "Celta Vigo")]:
            self.assertGreaterEqual(sim(a, b), mb.MIN_TEAM_SIM, (a, b))
        for a, b in [("Manchester City", "Manchester United"), ("Real Madrid", "Real Betis"), ("Real Madrid", "Atletico Madrid"),
                     ("Chelsea", "Fulham")]:
            self.assertLess(sim(a, b), mb.MIN_TEAM_SIM, (a, b))
        self.assertGreater(sim("Paris Saint-Germain", "Paris Saint-Germain"), sim("Paris FC", "Paris Saint-Germain"))

    def test_match_by_names_both_orders_and_time(self):
        meta = fixture("espn_soccer_meta.json")
        self.assertIs(mb.match_meta([meta], "Fulham FC", "Brentford", "2026-12-12T15:01:00Z"), meta)
        self.assertIs(mb.match_meta([meta], "Brentford FC", "Fulham FC", "2026-12-12T15:00:00Z"), meta)
        self.assertIsNone(mb.match_meta([meta], "Fulham FC", "Brentford", "2026-12-19T15:00:00Z"))      # other week
        self.assertIsNone(mb.match_meta([meta], "Fulham FC", "Chelsea", "2026-12-12T15:00:00Z"))
        self.assertEqual(mb.side_of(meta, "Brentford FC"), "away"); self.assertEqual(mb.side_of(meta, "Fulham FC"), "home")
        self.assertIsNone(mb.side_of(meta, "Chelsea"))


class FootballEspn(unittest.TestCase):
    """ESPN's soccer odds feed: DraftKings 3-way + spread + total with open/current/close, and the bet365 relay."""
    def setUp(self):
        self.fx = fixture("espn_soccer_odds.json")

    def test_prematch_event_draftkings_and_bet365(self):
        b = sources.normalize_espn_odds(self.fx["eng.1:401879206"], soccer=True)
        self.assertEqual(set(b), {"DraftKings", "bet365"})              # 'DraftKings - Live Odds' is dropped
        cur = b["DraftKings"]["current"]
        self.assertEqual(cur["moneyline_3way"], {"home": 200.0, "draw": 255.0, "away": 130.0})
        self.assertEqual(cur["total"], {"line": 2.5, "over_odds": -135.0, "under_odds": 105.0})
        self.assertEqual((cur["spread"]["home_line"], cur["spread"]["home_odds"], cur["spread"]["away_odds"]), (0.5, -165.0, 120.0))
        self.assertIsNotNone(b["DraftKings"]["open"]); self.assertIsNone(b["DraftKings"]["close"])
        b365 = b["bet365"]["current"]["moneyline_3way"]
        self.assertEqual(b365, {"home": 220.0, "draw": 240.0, "away": 125.0})     # 11/5, 12/5, 5/4
        self.assertNotIn("moneyline", cur)

    def test_finished_event_has_provider_close_incl_draw(self):
        b = sources.normalize_espn_odds(self.fx["uefa.champions:401915367"], soccer=True)
        c = b["DraftKings"]["close"]
        self.assertEqual(c["moneyline_3way"], {"home": 130.0, "draw": 295.0, "away": 180.0})
        self.assertEqual(c["total"]["line"], 2.5)

    def test_quarter_lines_are_dropped(self):
        payload = json.loads(json.dumps(self.fx["eng.1:401879206"]))
        it = payload["items"][0]
        it["current"]["total"]["american"] = "2.75"
        b = sources.normalize_espn_odds(payload, soccer=True)
        self.assertNotIn("total", b["DraftKings"]["current"])

    def test_fraction_conversion(self):
        self.assertEqual(sources._fraction_to_american("6/5"), 120.0)
        self.assertEqual(sources._fraction_to_american("1/4"), -400.0)
        self.assertIsNone(sources._fraction_to_american("evens")); self.assertIsNone(sources._fraction_to_american("0/1"))

    def test_non_soccer_path_unchanged(self):
        b = sources.normalize_espn_odds(self.fx["eng.1:401879206"], soccer=False)
        self.assertIn("moneyline", b["DraftKings"]["current"]); self.assertNotIn("moneyline_3way", b["DraftKings"]["current"])


class FootballOtherBooks(unittest.TestCase):
    def test_polymarket_three_binary_markets_become_1x2(self):
        meta = fixture("espn_soccer_meta.json")
        evs = fixture("polymarket_soccer_events.json")
        b = mb.normalize_polymarket_soccer([e for e in evs if e["markets"]], meta)
        self.assertEqual(set(b["current_decimal"]["moneyline_3way"]), {"home", "draw", "away"})
        ml = [m for m in evs[0]["markets"] if m["sportsMarketType"] == "moneyline"]
        asks = {}
        for m in ml:
            k = "draw" if "draw" in m["question"] else ("home" if m["question"].startswith("Will Fulham") else "away")
            asks[k] = float(m["bestAsk"])
        for k, a in asks.items():
            self.assertAlmostEqual(b["current_decimal"]["moneyline_3way"][k], 1 / a, places=3)     # decimal = 1/ask
        self.assertAlmostEqual(b["meta"]["moneyline_overround"], sum(asks.values()) - 1, places=4)
        self.assertEqual(b["current"]["total"]["line"] % 1, 0.5); self.assertEqual(abs(b["current"]["spread"]["home_line"]) % 1, 0.5)

    def test_ladbrokes_match_betting_totals_handicap(self):
        meta = fixture("espn_soccer_meta.json")
        b = mb.normalize_ladbrokes_soccer_event(fixture("ladbrokes_soccer_event.json"), meta)
        d = b["current_decimal"]["moneyline_3way"]
        self.assertAlmostEqual(d["home"], 3.0, places=3); self.assertAlmostEqual(d["draw"], 3.5, places=3)
        self.assertAlmostEqual(d["away"], 2.2, places=3)                                   # 2/1, 5/2, 6/5
        self.assertEqual(b["current"]["total"]["line"], 2.5)
        sp = b["current"]["spread"]; self.assertEqual((sp["home_line"], sp["away_line"]), (0.5, -0.5))

    def test_stake_1x2_and_half_line_main_markets(self):
        meta = {"event_id": "1", "league": "eng.1", "sport": "soccer", "home": "Manchester City", "away": "Chelsea",
                "start_time": "2026-12-12T17:30:00Z", "status": "scheduled"}
        b = mb.normalize_stake_soccer_fixture(fixture("stake_soccer_fixture.json"), meta)
        d = b["current_decimal"]["moneyline_3way"]
        self.assertEqual((d["home"], d["draw"], d["away"]), (1.51, 4.5, 5.0))
        self.assertEqual(abs(b["current"]["spread"]["home_line"]) % 1, 0.5)               # -0.5 chosen, not -0.75 / -1
        self.assertEqual(b["current"]["total"]["line"] % 1, 0.5)

    def test_main_pair_half_lines_only(self):
        c = [(2.75, 1.9, 1.95), (3.0, 1.95, 1.95), (3.5, 2.3, 1.6), (2.5, 1.5, 2.5)]
        self.assertEqual(mb._main_pair(c, half_lines_only=True)[0], 3.5)
        self.assertEqual(mb._main_pair(c)[0], 3.0)


class FootballResults(unittest.TestCase):
    """Regulation score (90 min + stoppage) when ESPN's headline score includes extra time."""
    def test_regulation_score_from_real_summaries(self):
        S = fixture("espn_soccer_summaries.json")
        a = S["733606"]; self.assertEqual(sources.regulation_score_from_summary(a, a["home"], a["away"]), (1, 0))   # accent-insensitive
        b = S["733605"]; self.assertEqual(sources.regulation_score_from_summary(b, b["home"], b["away"]), (0, 1))   # hyphenated names

    def test_extra_time_goals_do_not_count(self):
        ke = lambda txt, per, typ="goal", sp=True: {"type": {"type": typ}, "period": {"number": per}, "scoringPlay": sp, "text": txt}
        d = {"keyEvents": [ke("Goal! Home 1, Away 0. x", 1), ke("Goal! Home 1, Away 1. y", 3), ke("Goal! Home 2, Away 1. z", 4)]}
        self.assertEqual(sources.regulation_score_from_summary(d, "Home", "Away"), (1, 0))
        d0 = {"keyEvents": [ke("Goal! Home 1, Away 0. x", 3)]}              # only ET goals, no regulation marker: unknown
        self.assertIsNone(sources.regulation_score_from_summary(d0, "Home", "Away"))
        d0["keyEvents"].append(ke("", 2, "end-regular-time", False))
        self.assertEqual(sources.regulation_score_from_summary(d0, "Home", "Away"), (0, 0))

    def test_status_mapping(self):
        for n, want in (("STATUS_FULL_TIME", "final"), ("STATUS_FINAL_AET", "final"), ("STATUS_FINAL_PEN", "final"),
                        ("STATUS_POSTPONED", "void"), ("STATUS_ABANDONED", "void"), ("STATUS_SCHEDULED", "scheduled"),
                        ("STATUS_FIRST_HALF", "live")):
            self.assertEqual(sources._espn_status({"name": n}), want)


class FootballPickAndGrade(unittest.TestCase):
    def setUp(self):
        self.st, self.d = fresh()
        self.start_dt = NOW + timedelta(hours=3)
        self.start = iso_s(self.start_dt)

    def tearDown(self): shutil.rmtree(self.d, ignore_errors=True)

    def pick(self, track="test", **kw):
        base = dict(track=track, league="eng.1", event_id="F1", market="moneyline_3way", selection="draw", p_model=0.40,
                    reasoning="synthetic football test", risks="synthetic risk", book="TESTBOOK", refresh=False, blend_w_model=1.0)
        base.update(kw)
        return picker.add(self.st, **base)

    def test_3way_pick_records_all_prices_and_devigs_three_ways(self):
        fb_snapshot(self.st, "F1", self.start, chain.utcnow_iso())
        r = self.pick()
        self.assertEqual(r["odds_all_american"], {"home": 150, "draw": 250, "away": 190}); self.assertIsNone(r["opp_odds_american"])
        p = om.devig_n_way([150, 250, 190])[1]
        self.assertAlmostEqual(r["p_market_novig"], p, places=5); self.assertGreater(r["edge"], 0.1)
        self.assertEqual(r["event"]["sport"], "soccer")

    def test_pass_default_and_market_rules(self):
        fb_snapshot(self.st, "F1", self.start, chain.utcnow_iso())
        with self.assertRaises(picker.PickRefused): self.pick(p_model=0.25)
        with self.assertRaises(ValueError): self.pick(market="moneyline", selection="home")        # no 2-way ML in football
        synth = dict(ML3(150, 250, 190), total={"line": 2.75, "over_odds": -110, "under_odds": -110})
        fb_snapshot(self.st, "F2", self.start, chain.utcnow_iso(), cur=synth)
        with self.assertRaises(ValueError) as cm: self.pick(event_id="F2", market="total", selection="over", p_model=0.7)
        self.assertIn("quarter", str(cm.exception))
        with self.assertRaises(ValueError):                                                          # 3-way is football only
            picker.build_record(self.st, track="test", league="nba", event_id="F1", market="moneyline_3way", selection="draw",
                                p_model=0.4, reasoning="synthetic wrong sport", risks="n/a n/a", refresh=False)
        with self.assertRaises(ValueError):                                                          # manual odds are 2-way only
            picker.build_record(self.st, track="dev", league="eng.1", event_id="F1", market="moneyline_3way", selection="draw",
                                p_model=0.4, reasoning="synthetic manual 3way", risks="n/a n/a", refresh=False,
                                manual={"event": {}, "odds": 250, "opp_odds": -120})

    def test_live_3way_pick_is_locked_forward_and_verifies(self):
        fb_snapshot(self.st, "F1", self.start, chain.utcnow_iso())
        r = self.pick(track="live")
        self.assertTrue(r["snapshot_refs"]); self.assertTrue(r["id"].startswith("LIVE-"))
        ok, lines = vf.verify_all(self.st); self.assertTrue(ok, lines)
        with self.assertRaises(ValueError): self.pick(track="live", event_id="F1", market="total", selection="over", risks="")  # risks forced

    def grade(self, h, a, pick_kw=None, close_cur=None, status="final", minutes_before=5):
        """Snapshots are created 'in the past' so that the match counts as finished and the pick as pre-kickoff."""
        start_dt = NOW - timedelta(hours=2); start = iso_s(start_dt)
        fb_snapshot(self.st, "G1", start, iso(start_dt - timedelta(hours=3)))
        self.pick(event_id="G1", now_dt=start_dt - timedelta(hours=2, minutes=59), **(pick_kw or {}))
        fb_snapshot(self.st, "G1", start, iso(start_dt - timedelta(minutes=minutes_before)), cur=close_cur or ML3(150, 250, 190))
        res = os.path.join(self.d, "r.json")
        json.dump({"G1": {"status": status, "home_score": h, "away_score": a}}, open(res, "w"))
        s = grader.grade_all(self.st, "test", grader.file_results_source(res), fetch_provider_close=False)
        self.assertEqual(s["graded"], 1, s)
        return chain.read_records(self.st.grades_path("test"))[0]

    def test_draw_pick_wins_on_a_draw_and_clv_uses_three_way_close(self):
        g = self.grade(1, 1, close_cur=ML3(150, 200, 220))      # draw shortened 250 -> 200: we beat the close
        self.assertEqual(g["result"], "win"); self.assertEqual(g["y"], 1)
        pc = om.devig_n_way([150, 200, 220])[1]
        self.assertAlmostEqual(g["close"]["p_novig_close"], pc, places=5)
        self.assertAlmostEqual(g["clv_ev"], pc * 3.5 - 1, places=5); self.assertGreater(g["clv_ev"], 0)
        self.assertEqual(g["close"]["odds_all_american"], {"home": 150, "draw": 200, "away": 220})
        self.assertTrue(vf.verify_all(self.st)[0])

    def test_home_pick_loses_on_a_draw_and_never_pushes(self):
        g = self.grade(0, 0, pick_kw=dict(selection="home", p_model=0.6))
        self.assertEqual((g["result"], g["y"]), ("loss", 0))

    def test_postponed_is_void(self):
        g = self.grade(0, 0, status="void"); self.assertEqual(g["result"], "void")

    def test_football_line_slope_is_per_goal(self):
        self.assertEqual(grader.line_slope("eng.1", "total"), grader.SOCCER_SLOPE["total"])
        self.assertEqual(grader.line_slope("nba", "spread"), grader.LINE_SLOPE[("nba", "spread")])


if __name__ == "__main__":
    unittest.main()
