"""Offline test suite. Run:  python3 -m unittest discover -s tests -v   (from /workspace/think/betting)"""
import json, os, shutil, sys, tempfile, unittest, hashlib, warnings
warnings.simplefilter("ignore", ResourceWarning)
from datetime import datetime, timezone, timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from think_bet import chain, oddsmath as om, markets as mk, picker, grader, sources, verify as vf, reporter, cli
from think_bet.store import Store


def iso(dt): return dt.strftime("%Y-%m-%dT%H:%M:%S.000000Z")
def iso_s(dt): return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
NOW = datetime.now(timezone.utc)


def fresh_store():
    d = tempfile.mkdtemp(prefix="think_test_")
    return Store(d), d


def synth_snapshot(st, eid, start, fetched, ml=(110, -130), spread=None, total=None, close=None, league="nba"):
    books = {"TESTBOOK": {"open": None, "close": close, "current": {"moneyline": {"home": ml[0], "away": ml[1]}}}}
    if spread:
        books["TESTBOOK"]["current"]["spread"] = spread
    if total:
        books["TESTBOOK"]["current"]["total"] = total
    snap = {"schema": 1, "fetched_at": fetched, "source": "TEST-synthetic", "league": league, "event_id": eid,
            "event": {"sport": "basketball", "league": league, "home": "Home FC", "away": "Away FC",
                      "start_time": start, "status": "scheduled"}, "books": books}
    return st.save_snapshot(snap)


class OddsMath(unittest.TestCase):
    def test_conversions(self):
        self.assertAlmostEqual(om.american_to_decimal(110), 2.10)
        self.assertAlmostEqual(om.american_to_decimal(-105), 1 + 100 / 105)
        self.assertEqual(om.decimal_to_american(2.10), 110)
        self.assertEqual(om.decimal_to_american(1.5), -200)

    def test_devig_sums_to_one(self):
        for m in ("multiplicative", "power"):
            a, b = om.devig_two_way(-110, -110, m)
            self.assertAlmostEqual(a + b, 1.0, places=6); self.assertAlmostEqual(a, 0.5, places=6)
            a, b = om.devig_two_way(-197, 165, m)
            self.assertAlmostEqual(a + b, 1.0, places=6); self.assertGreater(a, 0.6)

    def test_clv_plus110_vs_fair_close_minus105_is_positive(self):
        p_close = 105 / 205                      # no-vig close of -105 => fair prob 51.2%
        dec = om.american_to_decimal(110)
        self.assertAlmostEqual(om.clv_ev(dec, p_close), p_close * 2.10 - 1, places=9)
        self.assertAlmostEqual(om.clv_ev(dec, p_close), 0.07561, places=4)     # +7.56% EV vs the close
        self.assertAlmostEqual(om.clv_prob_pts(dec, p_close), p_close - 1 / 2.10, places=9)
        self.assertGreater(om.clv_prob_pts(dec, p_close), 0)

    def test_clv_negative_when_price_worse_than_close(self):
        self.assertLess(om.clv_ev(om.american_to_decimal(-120), 105 / 205), 0)

    def test_clv_zero_at_the_close(self):
        p = 0.55
        self.assertAlmostEqual(om.clv_ev(1 / p, p), 0.0)

    def test_kelly_and_cap(self):
        self.assertAlmostEqual(om.kelly_fraction(0.55, 1 + 100 / 110), 0.055, places=3)
        self.assertEqual(om.stake_units(0.55, 1 + 100 / 110), 1.38)   # quarter Kelly 1.375% of 100u
        self.assertEqual(om.stake_units(0.90, 2.0), 2.0)              # capped at 2% of 100
        self.assertEqual(om.stake_units(0.45, 2.0), 0.0)              # no edge -> no stake

    def test_line_adjustment_direction(self):
        p, adj = om.line_adjusted_close_prob("spread", "home", 6.5, 5.5, 0.5, 0.03)
        self.assertTrue(adj); self.assertAlmostEqual(p, 0.53)          # better number than the close => higher prob
        p, _ = om.line_adjusted_close_prob("total", "over", 220.5, 222.5, 0.5, 0.02)
        self.assertAlmostEqual(p, 0.54)
        p, _ = om.line_adjusted_close_prob("total", "under", 220.5, 222.5, 0.5, 0.02)
        self.assertAlmostEqual(p, 0.46)
        self.assertEqual(om.line_adjusted_close_prob("moneyline", "home", None, None, 0.4, 0.03), (0.4, False))

    def test_scores(self):
        self.assertAlmostEqual(om.log_loss(0.5, 1), 0.693147, places=5)
        self.assertAlmostEqual(om.brier(0.7, 1), 0.09)

    def test_outcomes(self):
        self.assertEqual(mk.outcome("moneyline", "home", None, 100, 90), 1)
        self.assertEqual(mk.outcome("moneyline", "away", None, 100, 90), 0)
        self.assertEqual(mk.outcome("spread", "home", 4.5, 100, 105), 0)   # 104.5 < 105
        self.assertEqual(mk.outcome("spread", "home", 5.5, 100, 105), 1)
        self.assertIsNone(mk.outcome("spread", "away", -5.0, 100, 105))    # push
        self.assertEqual(mk.outcome("total", "over", 200.5, 100, 101), 1)
        self.assertIsNone(mk.outcome("total", "under", 201, 100, 101))


class ChainIntegrity(unittest.TestCase):
    def setUp(self):
        self.st, self.d = fresh_store()
        self.path = os.path.join(self.d, "log.jsonl")
        for i in range(5):
            chain.append(self.path, {"id": f"r{i}", "created_at": chain.utcnow_iso(), "stake": 1.0 + i, "note": "x"})

    def tearDown(self): shutil.rmtree(self.d, ignore_errors=True)

    def _lines(self): return open(self.path).read().splitlines()
    def _write(self, lines): open(self.path, "w").write("\n".join(lines) + "\n")

    def test_clean_chain_verifies(self):
        ok, probs, n = chain.verify(self.path)
        self.assertTrue(ok, probs); self.assertEqual(n, 5)

    def test_editing_any_field_of_any_record_breaks_verify(self):
        original = self._lines()
        for i in range(len(original)):
            for field, newval in (("stake", 99.0), ("id", "forged"), ("note", "y"), ("created_at", "2000-01-01T00:00:00Z")):
                lines = list(original)
                r = json.loads(lines[i]); r[field] = newval
                lines[i] = json.dumps(r, sort_keys=True, separators=(",", ":"))
                self._write(lines)
                self.assertFalse(chain.verify(self.path)[0], f"edit of record {i} field {field} went undetected")
        self._write(original)
        self.assertTrue(chain.verify(self.path)[0])

    def test_deleting_inserting_reordering_breaks_verify(self):
        original = self._lines()
        for mutate in (lambda l: l[:2] + l[3:], lambda l: l[:2] + [l[1]] + l[2:], lambda l: [l[1], l[0]] + l[2:]):
            self._write(mutate(list(original)))
            self.assertFalse(chain.verify(self.path)[0])

    def test_rehash_attack_and_truncation_caught_by_published_anchor(self):
        st = Store(self.d)
        os.makedirs(os.path.join(self.d, "live"))
        pp = st.picks_path("live")
        for i in range(3):
            chain.append(pp, {"id": f"P{i}", "kind": "pick", "track": "live", "created_at": f"2026-01-0{i+1}T00:00:00Z",
                              "event": {"event_id": "1", "start_time": "2030-01-01T00:00:00Z"}, "snapshot_refs": [1], "source": "x"})
        vf.anchor(st, ("live",))
        self.assertTrue(vf.verify_all(st)[0])
        lines = open(pp).read().splitlines()
        open(pp, "w").write("\n".join(lines[:2]) + "\n")           # delete last pick
        self.assertTrue(chain.verify(pp)[0])                       # chain alone cannot see tail truncation...
        self.assertFalse(vf.verify_all(st)[0])                     # ...the anchor can
        recs = [json.loads(l) for l in lines]                      # full re-hash attack
        recs[0]["id"] = "FORGED"
        prev = chain.GENESIS
        for r in recs:
            r["prev_hash"] = prev; r["hash"] = chain.compute_hash(r); prev = r["hash"]
        open(pp, "w").write("\n".join(json.dumps(r, sort_keys=True, separators=(",", ":")) for r in recs) + "\n")
        self.assertTrue(chain.verify(pp)[0])
        ok, out = vf.verify_all(st)
        self.assertFalse(ok); self.assertTrue(any("anchor" in l for l in out))


class PickerRules(unittest.TestCase):
    def setUp(self):
        self.st, self.d = fresh_store()
        self.start = iso_s(NOW + timedelta(hours=3))
        synth_snapshot(self.st, "E1", self.start, chain.utcnow_iso(), ml=(110, -130),
                       spread={"home_line": 3.5, "home_odds": -110, "away_line": -3.5, "away_odds": -110},
                       total={"line": 220.5, "over_odds": -110, "under_odds": -110})

    def tearDown(self): shutil.rmtree(self.d, ignore_errors=True)

    def add(self, track="test", **kw):
        base = dict(track=track, league="nba", event_id="E1", market="spread", selection="home", p_model=0.60,
                    reasoning="synthetic test reasoning", risks="synthetic risk", book="TESTBOOK", refresh=False,
                    blend_w_model=1.0)
        base.update(kw)
        return picker.add(self.st, **base)

    def test_pass_is_default_when_no_edge(self):
        with self.assertRaises(picker.PickRefused):
            self.add(p_model=0.50)
        self.assertEqual(chain.read_records(self.st.picks_path("test")), [])

    def test_pick_with_edge_logs_all_fields_and_stake(self):
        r = self.add()
        for k in ("id", "created_at", "event", "market", "selection", "book", "odds_american", "odds_decimal",
                  "p_market_novig", "p_model", "edge", "stake_units", "reasoning", "snapshot_refs", "prev_hash", "hash"):
            self.assertIn(k, r)
        self.assertAlmostEqual(r["p_market_novig"], 0.5); self.assertAlmostEqual(r["edge"], 0.10)
        self.assertEqual(r["stake_units"], 2.0)                      # capped at 2% of 100u
        self.assertTrue(r["id"].startswith("TEST-")); self.assertIn("TEST", r["label"])
        self.assertEqual(r["prev_hash"], chain.GENESIS)

    def test_blend_shrinks_toward_market(self):
        r = self.add(blend_w_model=0.5)
        self.assertAlmostEqual(r["p_used"], 0.55); self.assertAlmostEqual(r["edge"], 0.05)

    def test_blend_cannot_exceed_range(self):
        with self.assertRaises(ValueError): self.add(blend_w_model=1.5)

    def test_second_pick_chains_to_first(self):
        a = self.add(); b = self.add(market="total", selection="over")
        self.assertEqual(b["prev_hash"], a["hash"])

    def test_one_position_per_event_market(self):
        self.add()
        with self.assertRaises(ValueError): self.add(selection="away", p_model=0.7)

    def test_manual_odds_forbidden_on_live(self):
        with self.assertRaises(ValueError):
            picker.add(self.st, track="live", league="nba", event_id="E9", market="moneyline", selection="home",
                       p_model=0.6, reasoning="manual live attempt", risks="n/a n/a",
                       manual={"event": {"event_id": "E9", "sport": "basketball", "league": "nba", "home": "a", "away": "b",
                                         "start_time": self.start}, "odds": 100, "opp_odds": -120})

    def test_test_track_refused_under_real_root(self):
        with self.assertRaises(ValueError): Store("/workspace/think/betting/data").check_track("test")

    def test_live_requires_future_start_and_risks(self):
        synth_snapshot(self.st, "OLD", iso_s(NOW - timedelta(hours=1)), chain.utcnow_iso())
        with self.assertRaises(ValueError):
            self.add(track="live", event_id="OLD", market="moneyline", selection="home")
        with self.assertRaises(ValueError):
            self.add(track="live", risks="")


class GraderBehaviour(unittest.TestCase):
    def setUp(self):
        self.st, self.d = fresh_store()
        self.start_dt = NOW - timedelta(hours=2)
        self.start = iso_s(self.start_dt)
        self.pick_snap = iso(self.start_dt - timedelta(hours=3))
        self.res = os.path.join(self.d, "results.json")

    def tearDown(self): shutil.rmtree(self.d, ignore_errors=True)

    def make_pick(self, **kw):
        synth_snapshot(self.st, "G1", self.start, self.pick_snap, ml=(110, -130))
        base = dict(track="test", league="nba", event_id="G1", market="moneyline", selection="home", p_model=0.55,
                    reasoning="synthetic grader test", risks="n/a n/a", book="TESTBOOK", refresh=False, blend_w_model=1.0,
                    now_dt=self.start_dt - timedelta(hours=3) + timedelta(minutes=1))
        base.update(kw)
        return picker.add(self.st, **base)

    def results(self, h, a, status="final"):
        json.dump({"G1": {"status": status, "home_score": h, "away_score": a}}, open(self.res, "w"))
        return grader.file_results_source(self.res)

    def test_positive_clv_end_to_end_and_picks_untouched(self):
        pick = self.make_pick()      # +110 home; the pick-time snapshot has home +110 / away -130
        synth_snapshot(self.st, "G1", self.start, iso(self.start_dt - timedelta(minutes=5)), ml=(-105, -105))
        before = hashlib.sha256(open(self.st.picks_path("test"), "rb").read()).hexdigest()
        s = grader.grade_all(self.st, "test", self.results(110, 100), fetch_provider_close=False)
        after = hashlib.sha256(open(self.st.picks_path("test"), "rb").read()).hexdigest()
        self.assertEqual(before, after, "grader must never modify the picks log")
        self.assertEqual(s["graded"], 1)
        g = chain.read_records(self.st.grades_path("test"))[0]
        self.assertEqual(g["result"], "win"); self.assertEqual(g["pick_hash"], pick["hash"])
        self.assertAlmostEqual(g["clv_ev"], 0.5 * 2.10 - 1, places=5)          # +5.0% vs a fair 50% close
        self.assertEqual(g["close"]["clv_method"], "exact"); self.assertEqual(g["close"]["quality"], "ok")
        self.assertAlmostEqual(g["profit_units"], pick["stake_units"] * 1.10, places=4)
        self.assertEqual(grader.grade_all(self.st, "test", self.results(110, 100), False)["graded"], 0)  # idempotent
        self.assertTrue(vf.verify_all(self.st)[0])

    def test_close_is_last_snapshot_before_start_not_after(self):
        self.make_pick()
        synth_snapshot(self.st, "G1", self.start, iso(self.start_dt - timedelta(minutes=2)), ml=(-105, -105))
        synth_snapshot(self.st, "G1", self.start, iso(self.start_dt + timedelta(minutes=30)), ml=(-300, 250))
        grader.grade_all(self.st, "test", self.results(100, 90), fetch_provider_close=False)
        g = chain.read_records(self.st.grades_path("test"))[0]
        self.assertAlmostEqual(g["close"]["p_novig_close"], 0.5, places=3)

    def test_stale_close_is_flagged_and_excluded_from_headline(self):
        self.make_pick()             # only the 3h-old snapshot exists => stale close
        grader.grade_all(self.st, "test", self.results(90, 100), fetch_provider_close=False)
        g = chain.read_records(self.st.grades_path("test"))[0]
        self.assertEqual(g["close"]["quality"], "stale"); self.assertEqual(g["result"], "loss")
        rows, _ = reporter.build(self.st, "test")
        s = reporter.summarize(rows)
        self.assertEqual(s["clv_n"], 0); self.assertEqual(s["clv_excluded_stale_or_missing"], 1)

    def test_pending_then_void(self):
        self.make_pick()
        self.assertEqual(grader.grade_all(self.st, "test", self.results(0, 0, "live"), False)["pending"], 1)
        self.assertEqual(grader.grade_all(self.st, "test", self.results(0, 0, "void"), False)["graded"], 1)
        g = chain.read_records(self.st.grades_path("test"))[0]
        self.assertEqual((g["result"], g["profit_units"]), ("void", 0.0))

    def test_spread_line_move_adjusts_clv(self):
        sp = {"home_line": 3.5, "home_odds": -110, "away_line": -3.5, "away_odds": -110}
        synth_snapshot(self.st, "G1", self.start, self.pick_snap, spread=sp)
        picker.add(self.st, track="test", league="nba", event_id="G1", market="spread", selection="home", p_model=0.6,
                   reasoning="synthetic line move test", risks="n/a n/a", book="TESTBOOK", refresh=False, blend_w_model=1.0,
                   now_dt=self.start_dt - timedelta(hours=2, minutes=59))
        close = {"home_line": 2.5, "home_odds": -110, "away_line": -2.5, "away_odds": -110}  # line moved against home
        synth_snapshot(self.st, "G1", self.start, iso(self.start_dt - timedelta(minutes=3)), spread=close)
        grader.grade_all(self.st, "test", self.results(100, 98), False)
        g = chain.read_records(self.st.grades_path("test"))[0]
        self.assertEqual(g["close"]["clv_method"], "line_adjusted")
        self.assertAlmostEqual(g["clv_ev"], (0.5 + 0.033) * (1 + 100 / 110) - 1, places=4)  # +1pt of line ~ +3.3pp prob

    def test_tampering_with_pick_after_grading_is_detected_via_grade(self):
        self.make_pick()
        synth_snapshot(self.st, "G1", self.start, iso(self.start_dt - timedelta(minutes=5)), ml=(-105, -105))
        grader.grade_all(self.st, "test", self.results(110, 100), False)
        pp = self.st.picks_path("test")
        r = json.loads(open(pp).read()); r["stake_units"] = 50.0
        r["hash"] = chain.compute_hash(r)           # attacker even fixes the pick's own hash
        open(pp, "w").write(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n")
        self.assertTrue(chain.verify(pp)[0])
        ok, lines = vf.verify_all(self.st)
        self.assertFalse(ok); self.assertTrue(any("pick hash differs" in l for l in lines))


class Sources(unittest.TestCase):
    def test_missing_odds_api_key_fails_gracefully(self):
        st, d = fresh_store()
        old = os.environ.pop("ODDS_API_KEY", None)
        try:
            with self.assertRaises(sources.SourceError) as cm:
                sources.snapshot_oddsapi(st, "nba")
            self.assertIn("ODDS_API_KEY", str(cm.exception))
            self.assertEqual(cli.main(["--root", d, "snapshot-odds", "--source", "oddsapi", "--league", "nba"]), 3)
        finally:
            if old is not None: os.environ["ODDS_API_KEY"] = old
            shutil.rmtree(d, ignore_errors=True)

    def test_normalise_espn_odds(self):
        def side(ml, sp, spo, fav):
            f = lambda a: {"american": a}
            blk = {"pointSpread": f(sp), "spread": f(spo), "moneyLine": f(ml)}
            return {"favorite": fav, "open": blk, "current": blk}
        item = {"provider": {"name": "DraftKings"}, "overUnder": 208.5, "overOdds": -105.0, "underOdds": -115.0,
                "awayTeamOdds": side("-197", "-4.5", "-115", True), "homeTeamOdds": side("+165", "+4.5", "-105", False),
                "current": {"over": {"american": "-105"}, "under": {"american": "-115"}, "total": {"american": "208.5"}},
                "open": {"over": {"american": "-110"}, "under": {"american": "-110"}, "total": {"american": "206.5"}}}
        b = sources.normalize_espn_odds({"items": [item]})["DraftKings"]
        self.assertEqual(b["current"]["moneyline"], {"home": 165.0, "away": -197.0})
        self.assertEqual(b["current"]["spread"]["home_line"], 4.5)
        self.assertEqual(b["current"]["total"], {"line": 208.5, "over_odds": -105.0, "under_odds": -115.0})
        self.assertEqual(b["open"]["total"]["line"], 206.5); self.assertIsNone(b["close"])

    def test_normalise_odds_api_sample(self):
        ev = {"home_team": "Boston Celtics", "away_team": "Miami Heat", "bookmakers": [{"title": "Pinnacle", "markets": [
            {"key": "h2h", "outcomes": [{"name": "Boston Celtics", "price": -200}, {"name": "Miami Heat", "price": 170}]},
            {"key": "spreads", "outcomes": [{"name": "Boston Celtics", "price": -110, "point": -5.5},
                                            {"name": "Miami Heat", "price": -110, "point": 5.5}]},
            {"key": "totals", "outcomes": [{"name": "Over", "price": -108, "point": 215.5},
                                           {"name": "Under", "price": -112, "point": 215.5}]}]}]}
        b = sources.normalize_oddsapi_event(ev)["Pinnacle"]["current"]
        self.assertEqual(b["moneyline"], {"home": -200.0, "away": 170.0})
        self.assertEqual(b["spread"]["home_line"], -5.5); self.assertEqual(b["total"]["line"], 215.5)


FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
def fixture(name):
    with open(os.path.join(FIX, name)) as f:
        return json.load(f)


class MultiBook(unittest.TestCase):
    """Saved real responses (2026-12-10, NBA Knicks @ Hornets) -> normalised books. No network."""
    def setUp(self):
        from think_bet import multibook
        self.mb = multibook
        self.meta = fixture("espn_meta.json")

    def test_parse_sources(self):
        old = os.environ.pop("ODDS_API_KEY", None)
        try:
            self.assertEqual(self.mb.parse_sources("espn,stake"), ["espn", "stake"])
            self.assertEqual(self.mb.parse_sources("all"), ["espn", "polymarket", "ladbrokes", "stake"])  # oddsapi needs a key
            os.environ["ODDS_API_KEY"] = "x"
            self.assertEqual(self.mb.parse_sources("all")[-1], "oddsapi")
            self.assertEqual(self.mb.parse_sources(["espn", "espn"]), ["espn"])
            with self.assertRaises(ValueError):
                self.mb.parse_sources("espn,bet365")
        finally:
            os.environ.pop("ODDS_API_KEY", None)
            if old is not None: os.environ["ODDS_API_KEY"] = old

    def test_decimal_to_american_keeps_precision(self):
        self.assertEqual(self.mb.dec_to_american(2.5), 150.0)
        self.assertEqual(self.mb.dec_to_american(2.0), 100.0)
        self.assertAlmostEqual(self.mb.dec_to_american(1.51), -196.08, places=2)
        self.assertAlmostEqual(om.american_to_decimal(self.mb.dec_to_american(1.2739)), 1.2739, places=3)
        with self.assertRaises(ValueError): self.mb.dec_to_american(1.0)

    def test_team_matching_uses_names_not_order(self):
        metas = [self.meta]
        self.assertIs(self.mb.match_meta(metas, "Knicks", "Hornets", "2026-12-11T00:00:00Z"), self.meta)
        self.assertIs(self.mb.match_meta(metas, "Charlotte Hornets", "New York Knicks", "2026-12-11T00:30:00Z"), self.meta)
        self.assertIsNone(self.mb.match_meta(metas, "Knicks", "Hornets", "2026-12-14T00:00:00Z"))   # other day
        self.assertIsNone(self.mb.match_meta(metas, "Knicks", "Celtics", "2026-12-11T00:00:00Z"))
        self.assertEqual(self.mb.side_of(self.meta, "Hornets"), "home")
        self.assertEqual(self.mb.side_of(self.meta, "New York Knicks"), "away")
        self.assertEqual(self.mb.team_key("Portland Trail Blazers"), self.mb.team_key("Trail Blazers"))

    def test_polymarket_prices_are_asks_converted_to_decimal(self):
        ev = fixture("polymarket_event.json")
        b = self.mb.normalize_polymarket_event(ev, self.meta)
        ml = next(m for m in ev["markets"] if m["sportsMarketType"] == "moneyline")
        outs = json.loads(ml["outcomes"])
        ask0, ask1 = float(ml["bestAsk"]), 1 - float(ml["bestBid"])
        by_side = {self.mb.side_of(self.meta, outs[0]): 1 / ask0, self.mb.side_of(self.meta, outs[1]): 1 / ask1}
        self.assertAlmostEqual(b["current_decimal"]["moneyline"]["home"], by_side["home"], places=4)
        self.assertAlmostEqual(b["current_decimal"]["moneyline"]["away"], by_side["away"], places=4)
        self.assertAlmostEqual(om.american_to_decimal(b["current"]["moneyline"]["home"]), by_side["home"], places=2)
        sp = b["current"]["spread"]
        self.assertEqual((sp["home_line"], sp["away_line"]), (4.5, -4.5))
        self.assertEqual(b["current"]["total"]["line"], 208.5)
        self.assertLess(b["meta"]["moneyline_overround"], 0.05)
        # no vig to speak of: de-vigged home prob close to the raw ask
        q = mk.selection_quote(b["current"], "moneyline", "home")
        self.assertAlmostEqual(mk.novig_prob(q), by_side["home"] ** -1 / (ask0 + ask1), places=2)

    def test_polymarket_rejects_one_sided_or_closed_books(self):
        base = {"bestBid": 0.40, "bestAsk": 0.42, "acceptingOrders": True, "active": True, "closed": False}
        a0, a1 = self.mb._poly_asks(base)
        self.assertAlmostEqual(a0, 0.42); self.assertAlmostEqual(a1, 0.60)       # ask(other) = 1 - bid
        self.assertIsNone(self.mb._poly_asks(dict(base, bestBid=None)))
        self.assertIsNone(self.mb._poly_asks(dict(base, bestAsk=1.0)))
        self.assertIsNone(self.mb._poly_asks(dict(base, bestBid=0.10)))          # 32-cent wide: not a quote
        self.assertIsNone(self.mb._poly_asks(dict(base, closed=True)))
        self.assertIsNone(self.mb._poly_asks(dict(base, acceptingOrders=False)))

    def test_ladbrokes_fractional_prices_and_main_line(self):
        b = self.mb.normalize_ladbrokes_event(fixture("ladbrokes_event.json"), self.meta)
        self.assertEqual(b["current"]["moneyline"], {"home": 160.0, "away": -200.0})     # 8/5 and 1/2
        sp = b["current"]["spread"]
        self.assertEqual((sp["home_line"], sp["away_line"]), (4.5, -4.5))
        self.assertEqual(b["current_decimal"]["spread"]["home_odds"], 1.90909)
        self.assertEqual(b["current"]["total"]["line"], 208.5)

    def test_stake_names_and_lines(self):
        b = self.mb.normalize_stake_fixture(fixture("stake_fixture.json"), self.meta)
        self.assertEqual(b["current_decimal"]["moneyline"], {"home": 2.5, "away": 1.51})
        self.assertEqual(b["current"]["moneyline"], {"home": 150.0, "away": -196.08})
        sp = b["current"]["spread"]
        self.assertEqual((sp["home_line"], sp["away_line"]), (4.5, -4.5))
        self.assertEqual(b["current"]["total"]["line"], 207.5)
        # a suspended market must be ignored
        fx = fixture("stake_fixture.json")
        for t in fx["groups"][0]["templates"]:
            if t["name"].startswith("Winner"): t["markets"][0]["status"] = "suspended"
        self.assertNotIn("moneyline", self.mb.normalize_stake_fixture(fx, self.meta)["current"])

    def test_decimal_mirror_for_american_only_books(self):
        b = {"DraftKings": {"current": {"moneyline": {"home": 165.0, "away": -197.0},
                                        "total": {"line": 208.5, "over_odds": -105.0, "under_odds": -115.0}}}}
        d = self.mb.add_decimal_mirror(b)["DraftKings"]["current_decimal"]
        self.assertAlmostEqual(d["moneyline"]["home"], 2.65); self.assertEqual(d["total"]["line"], 208.5)
        self.assertAlmostEqual(d["total"]["over_odds"], 1 + 100 / 105, places=4)

    def test_sharpness_order(self):
        books = {n: {"current": {"moneyline": {"home": 100, "away": -120}}} for n in ("Stake", "Ladbrokes", "DraftKings", "polymarket", "Mystery")}
        self.assertEqual(mk.books_by_sharpness(books, "moneyline"), ["polymarket", "DraftKings", "Ladbrokes", "Stake", "Mystery"])
        books["Pinnacle"] = {"current": {"moneyline": {"home": 100, "away": -120}}}
        self.assertEqual(mk.sharpest_book(books, "moneyline"), "Pinnacle")
        self.assertEqual(mk.sharpest_book(books, "spread"), None)               # nobody quotes a spread

    def test_one_failing_source_never_stops_the_others(self):
        st, d = fresh_store()
        try:
            meta = dict(self.meta, start_time=iso_s(NOW + timedelta(hours=1)))
            good = {"polymarket": lambda lg, ms: {"401937107": {"books": {"polymarket": self.mb.normalize_polymarket_event(
                        fixture("polymarket_event.json"), self.meta)}, "raw": {"x": 1}}},
                    "stake": lambda lg, ms: {"401937107": {"books": {"Stake": self.mb.normalize_stake_fixture(
                        fixture("stake_fixture.json"), self.meta)}, "raw": {"x": 2}}}}
            def boom(lg, ms): raise sources.SourceError("HTTP 403 from www.bet365.com: Just a moment...")
            def crash(lg, ms): raise KeyError("schema changed")
            res = self.mb.snapshot_multi(st, "nba", [meta], ["ladbrokes", "polymarket", "espn", "stake"],
                                         fetchers=dict(good, ladbrokes=boom, espn=crash))
            self.assertEqual(len(res["refs"]), 1)
            self.assertFalse(res["status"]["ladbrokes"]["ok"]); self.assertIn("403", res["status"]["ladbrokes"]["error"])
            self.assertFalse(res["status"]["espn"]["ok"]); self.assertIn("KeyError", res["status"]["espn"]["error"])
            snap = st.list_snapshots("nba", "401937107")[0]
            self.assertEqual(sorted(snap["books"]), ["Stake", "polymarket"])
            self.assertEqual(sorted(snap["sources_ok"]), ["polymarket", "stake"])
            self.assertEqual(snap["source"], "multi")
            self.assertIn("current_decimal", snap["books"]["Stake"])
            self.assertTrue(st.verify_snapshots()[0])
            # nothing at all -> no snapshot, no exception
            res2 = self.mb.snapshot_multi(st, "nba", [meta], ["ladbrokes"], fetchers={"ladbrokes": boom})
            self.assertEqual(res2["refs"], [])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_cli_source_validation(self):
        st, d = fresh_store()
        try:
            self.assertEqual(cli.main(["--root", d, "snapshot-odds", "--source", "espn,bet365"]), 2)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_default_book_is_sharpest_and_pick_uses_merged_snapshot(self):
        st, d = fresh_store()
        try:
            start = iso_s(NOW + timedelta(hours=5))
            books = {"Stake": {"open": None, "close": None, "current": {"moneyline": {"home": 150.0, "away": -190.0}}},
                     "polymarket": {"open": None, "close": None, "current": {"moneyline": {"home": 140.0, "away": -150.0}}}}
            st.save_snapshot({"schema": 2, "fetched_at": chain.utcnow_iso(), "source": "multi", "league": "nba", "event_id": "M1",
                              "event": {"sport": "basketball", "league": "nba", "home": "H", "away": "A", "start_time": start,
                                        "status": "scheduled"}, "books": books})
            rec = picker.add(st, track="dev", league="nba", event_id="M1", market="moneyline", selection="home", p_model=0.60,
                             reasoning="synthetic multi-book default", risks="n/a n/a", refresh=False, blend_w_model=1.0)
            self.assertEqual(rec["book"], "polymarket")
            rec2 = picker.build_record(st, track="dev", league="nba", event_id="M1", market="moneyline", selection="away",
                                       p_model=0.70, reasoning="synthetic explicit book", risks="n/a n/a", refresh=False,
                                       blend_w_model=1.0, book="Stake")
            self.assertEqual(rec2["book"], "Stake")
        finally:
            shutil.rmtree(d, ignore_errors=True)


class SharpClose(unittest.TestCase):
    """The no-vig close benchmark is taken from the sharpest book quoting the market, not the book we bet at."""
    def setUp(self):
        self.st, self.d = fresh_store()
        self.start_dt = NOW - timedelta(hours=2)
        self.start = iso_s(self.start_dt)
        self.res = os.path.join(self.d, "r.json")

    def tearDown(self): shutil.rmtree(self.d, ignore_errors=True)

    def snap(self, fetched, books):
        full = {n: {"open": None, "close": None, "current": cur} for n, cur in books.items()}
        return self.st.save_snapshot({"schema": 2, "fetched_at": fetched, "source": "multi", "league": "nba", "event_id": "S1",
                                      "event": {"sport": "basketball", "league": "nba", "home": "H", "away": "A",
                                                "start_time": self.start, "status": "scheduled"}, "books": full})

    def pick_and_grade(self, close_books, close_minutes_before=4):
        pick_t = self.start_dt - timedelta(hours=3)
        self.snap(iso(pick_t), {"Stake": {"moneyline": {"home": 150.0, "away": -200.0}}})
        picker.add(self.st, track="test", league="nba", event_id="S1", market="moneyline", selection="home", p_model=0.50,
                   reasoning="synthetic sharp close test", risks="n/a n/a", book="Stake", refresh=False, blend_w_model=1.0,
                   now_dt=pick_t + timedelta(minutes=1))
        self.snap(iso(self.start_dt - timedelta(minutes=close_minutes_before)), close_books)
        json.dump({"S1": {"status": "final", "home_score": 100, "away_score": 90}}, open(self.res, "w"))
        grader.grade_all(self.st, "test", grader.file_results_source(self.res), fetch_provider_close=False)
        return chain.read_records(self.st.grades_path("test"))[0]

    def test_sharp_book_close_is_the_benchmark(self):
        g = self.pick_and_grade({"Stake": {"moneyline": {"home": 125.0, "away": -165.0}},        # soft, fat margin
                                 "Ladbrokes": {"moneyline": {"home": 130.0, "away": -170.0}},
                                 "polymarket": {"moneyline": {"home": 100.0, "away": -100.0}}})     # sharp: exactly 50%
        self.assertEqual(g["clv_benchmark"], "sharp:polymarket")
        self.assertEqual(g["sharp_close"]["book"], "polymarket")
        self.assertAlmostEqual(g["sharp_close"]["p_close_at_pick_line"], 0.5, places=6)
        self.assertAlmostEqual(g["clv_ev"], 0.5 * 2.5 - 1, places=5)                                # +25.0% at +150 vs fair 50%
        self.assertNotAlmostEqual(g["clv_ev"], g["pick_book_close_clv_ev"], places=3)               # differs from Stake-only close
        self.assertEqual(g["close"]["quality"], "ok")
        self.assertAlmostEqual(g["scores"]["market_at_close"]["brier"], 0.25, places=6)   # y=1 vs p=0.5

    def test_falls_back_to_pick_book_when_no_sharper_quote(self):
        g = self.pick_and_grade({"Stake": {"moneyline": {"home": 125.0, "away": -165.0}}})
        self.assertEqual(g["clv_benchmark"], "pick_book")
        self.assertNotIn("sharp_close", g)

    def test_sharp_must_quote_the_same_market(self):
        g = self.pick_and_grade({"Stake": {"moneyline": {"home": 125.0, "away": -165.0}},
                                 "polymarket": {"spread": {"home_line": 3.5, "home_odds": -110.0, "away_line": -3.5, "away_odds": -110.0}}})
        self.assertEqual(g["clv_benchmark"], "pick_book")

    def test_stale_snapshot_is_not_used_as_sharp_close(self):
        g = self.pick_and_grade({"Stake": {"moneyline": {"home": 125.0, "away": -165.0}},
                                 "polymarket": {"moneyline": {"home": 100.0, "away": -100.0}}}, close_minutes_before=40)
        self.assertEqual(g["close"]["quality"], "stale")
        self.assertEqual(g["clv_benchmark"], "pick_book")


if __name__ == "__main__":
    unittest.main()
