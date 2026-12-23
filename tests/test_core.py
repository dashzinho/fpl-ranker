"""Run: python -m unittest discover -s tests   (from the project folder)"""
import http.server, json, os, sys, tempfile, threading, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "app")]
import backtest as bt, fpl, fpl_data as fd, fpl_extra as fx, fpl_model as fm, fpl_news as fn, server   # noqa: E402


class BanProbs(unittest.TestCase):
    seq = [(11 + i, None, 1.0) for i in range(6)]

    def test_four_yellows_is_risky(self):
        ban, risk = fm.ban_probs(4, 0.25, 90, self.seq)
        self.assertGreater(risk, 0.3)
        self.assertEqual(ban[0], 0.0)                  # cannot be banned for the very next match without a card first
        self.assertGreater(max(ban), 0.1)

    def test_clean_record_no_risk(self):
        ban, risk = fm.ban_probs(0, 0.25, 90, self.seq)
        self.assertEqual(risk, 0.0); self.assertEqual(sum(ban), 0.0)

    def test_after_cutoff_gameweek_no_ban(self):
        late = [(30 + i, None, 1.0) for i in range(4)]    # 5-yellow rule ends at GW19; 10-yellow rule not in range for y=4
        ban, risk = fm.ban_probs(4, 0.25, 90, late)
        self.assertEqual(risk, 0.0)

    def test_probabilities_stay_valid(self):
        for y in range(0, 12):
            ban, risk = fm.ban_probs(y, 0.4, 90, self.seq)
            self.assertTrue(all(0 <= b <= 1 for b in ban)); self.assertTrue(0 <= risk <= 1)

    def test_unavailable_player_cannot_get_cards(self):
        ban, risk = fm.ban_probs(4, 0.4, 90, [(11 + i, None, 0.0) for i in range(5)])
        self.assertEqual(risk, 0.0)


class ReturnDates(unittest.TestCase):
    """One player, one match a week from 20 December (GW11 to GW14), projected with the given FPL news."""
    def xp(self, status, chance, news, added="2026-12-14T09:00:00.000000Z"):
        teams = [{"id": i, "strength_overall_home": 3, "strength_overall_away": 3} for i in (1, 2)]
        sc = {k: {p: 1 for p in ("GKP", "DEF", "MID", "FWD")} for k in ("goals_scored", "clean_sheets", "goals_conceded", "defensive_contribution")}
        player = {"id": 5, "element_type": 3, "team": 1, "status": status, "chance_of_playing_next_round": chance, "news": news, "news_added": added, "minutes": 900,
                  "web_name": "A", "first_name": "A", "second_name": "B", "now_cost": 50, "selected_by_percent": "1", "form": "1", "total_points": 40,
                  "bonus": 0, "goals_scored": 3, "assists": 2, "ep_next": "1"}
        boot = {"teams": teams, "elements": [player], "game_config": {"scoring": {**sc, "short_play": 1, "long_play": 2, "assists": 3, "saves": 1, "bonus": 1}},
                "events": [{"id": i, "is_current": i == 10, "is_next": i == 11, "deadline_time": "2026-08-15T10:00:00Z"} for i in range(1, 15)]}
        fixtures = [{"id": i, "event": 11 + i, "finished": False, "team_h": 1, "team_a": 2, "kickoff_time": k}
                    for i, k in enumerate(("2026-12-20T15:00:00Z", "2026-12-27T15:00:00Z", "2027-01-03T15:00:00Z", "2027-01-10T15:00:00Z"))]
        row = {"minutes": 90, "expected_goals": "0.2", "goals_scored": 0, "expected_assists": "0.1", "assists": 0, "bonus": 0, "saves": 0, "yellow_cards": 0, "total_points": 4}
        model = {"lam": lambda t, o, home: 1.3, "mu": 1.3}
        players, _, _ = fm.project(boot, fixtures, {5: [row] * 10}, model, {}, horizon_gws=4)
        return [f[3] for f in players[0]["fx"]]

    def test_no_points_before_the_published_return_and_a_careful_first_match(self):
        fit = self.xp("a", None, "")[0]
        out = self.xp("i", 0, "Knee injury - Expected back 03 Jan")
        self.assertEqual(out[:2], [0, 0])
        self.assertAlmostEqual(out[2], 0.65 * fit, delta=0.1)
        self.assertEqual(out[3], fit)

    def test_a_suspended_player_is_back_in_full(self):
        fit = self.xp("a", None, "")[0]
        self.assertEqual(self.xp("s", 0, "Suspended until 27 Dec"), [0, fit, fit, fit])

    def test_a_summer_date_is_the_summer_after_the_news(self):
        for status, news in (("i", "ACL injury - Expected back 01 Jul"), ("s", "Suspended until 16 Aug")):
            for added in ("2026-10-05T09:00:00.000000Z", "2027-01-04T09:00:00.000000Z"):
                self.assertEqual(self.xp(status, 0, news, added), [0, 0, 0, 0])

    def test_a_date_that_has_passed_stays_in_the_past(self):
        fit = self.xp("a", None, "")[0]
        self.assertEqual(self.xp("i", 0, "Knee injury - Expected back 12 Dec", "2026-11-20T09:00:00.000000Z")[1:], [fit, fit, fit])

    def test_a_player_who_left_projects_nothing_whatever_the_date(self):
        self.assertEqual(self.xp("u", 0, "Joined another club on loan - Expected back 27 Dec"), [0, 0, 0, 0])

    def test_without_a_date_the_chance_grows_with_the_weeks(self):
        out = self.xp("i", 0, "Knee injury - Unknown return date")
        self.assertEqual(out[:2], [0, 0]); self.assertGreater(out[2], 0)


class FreeTransfers(unittest.TestCase):
    def hist(self, rows):
        return [{"event": g, "event_transfers": n, "event_transfers_cost": c} for g, n, c in rows]

    def test_unused_transfers_bank(self):
        self.assertEqual(fd._free_transfers(self.hist([(2, 0, 0), (3, 0, 0), (4, 0, 0)]), 5), 4)

    def test_cap_of_five(self):
        self.assertEqual(fd._free_transfers(self.hist([(g, 0, 0) for g in range(2, 12)]), 12), 5)

    def test_wildcard_and_free_hit_weeks_leave_the_count_unchanged(self):
        rows = self.hist([(2, 0, 0), (3, 0, 0), (4, 1, 0)])
        self.assertEqual(fd._free_transfers(rows, 5), 3)
        self.assertEqual(fd._free_transfers(rows, 5, {3}), 2)      # no transfer used in GW3, but none added either

    def test_sell_price_rule(self):
        self.assertEqual(fd._sell_price(61, 60), 60)               # rise of 0.1: no profit yet
        self.assertEqual(fd._sell_price(63, 60), 61)               # rise of 0.3: sell at buy + 0.1
        self.assertEqual(fd._sell_price(57, 60), 57)               # falls are fully lost


class MyTeam(unittest.TestCase):
    """The squad behind every recommendation, rebuilt from invented public API answers."""
    boot = {"elements": [{"id": i, "now_cost": c, "cost_change_start": up} for i, c, up in ((1, 57, 12), (2, 60, 3), (3, 80, 0), (4, 50, 0))],
            "chips": [{"name": n, "start_event": a, "stop_event": b} for n in ("wildcard", "freehit") for a, b in ((2, 19), (20, 38))]}

    def team(self, squads, transfers=(), chips=(), snapshot=None, gw=5):
        api = {"/entry/7/": {"name": "Test"}, "/entry/7/transfers/": list(transfers),
               "/entry/7/history/": {"chips": [{"name": n, "event": g} for n, g in chips],
                                     "current": [{"event": g, "points": 50, "event_transfers": 0, "event_transfers_cost": 0} for g in range(1, gw + 1)]}}
        for g, ids in squads.items():
            api[f"/entry/7/event/{g}/picks/"] = {"picks": [{"element": i} for i in ids], "entry_history": {"bank": g, "value": 1000}}
        old = fd.get, fd.load_snapshot
        fd.get, fd.load_snapshot = api.__getitem__, lambda tid: snapshot
        try:
            return fd.fetch_my_team(7, gw, self.boot)
        finally:
            fd.get, fd.load_snapshot = old

    @staticmethod
    def snap(for_gw, *players):
        return {"for_gw": for_gw, "chips": [], "transfers": {"made": 0, "limit": 2, "bank": 9.9, "value": 100.0},
                "picks": [{"element": i, "purchase_price": b, "selling_price": s} for i, b, s in players]}

    def sells(self, t):
        return {p["element"]: p["selling_price"] for p in t["picks"]}

    def test_a_player_held_since_the_start_sells_from_his_starting_price(self):
        self.assertEqual(self.sells(self.team({5: [1, 2]})), {1: 5.1, 2: 5.8})                # 4.5 -> 5.7 and 5.7 -> 6.0

    def test_an_old_snapshot_gives_purchase_prices_but_not_the_squad(self):
        t = self.team({5: [1, 3]}, snapshot=self.snap(4, (1, 5.3, 5.5), (2, 5.7, 5.8)))
        self.assertEqual((self.sells(t), t["source"], t["bank"]), ({1: 5.5, 3: 8.0}, "public", 0.5))

    def test_this_weeks_snapshot_is_used_as_it_is(self):
        t = self.team({5: [1]}, snapshot=self.snap(6, (2, 5.7, 5.8)))
        self.assertEqual((self.sells(t), t["source"], t["bank"], t["free_transfers"]), ({2: 5.8}, "login snapshot", 9.9, 2))

    def test_after_a_free_hit_the_squad_is_the_one_before_it(self):
        fh = [{"element_in": 2, "element_in_cost": 60, "event": 5, "time": "2"}]                # bought for the Free Hit week only
        t = self.team({4: [1, 2], 5: [3, 4]}, transfers=fh, chips=[("freehit", 5)])
        self.assertEqual((self.sells(t), t["bank"], t["free_transfers"]), ({1: 5.1, 2: 5.8}, 0.4, 4))

    def test_chips_left_follow_the_season_half(self):
        used = [("wildcard", 3)]
        t = self.team({5: [1]}, chips=used)
        self.assertEqual((t["chips_left"], t["chip_window_ends_gw"]), (["freehit"], 19))
        self.assertEqual(self.team({19: [1]}, chips=used, gw=19)["chips_left"], ["wildcard", "freehit"])   # a new set from GW20


class NewSeason(unittest.TestCase):
    """FPL reuses player and fixture ids every season, so last season's cache must not be read as this season's."""
    def fetch(self, cached, fetched, cut=False):
        boot = lambda y: {"events": [{"deadline_time": f"{y}-08-15T10:00:00Z"}]}           # noqa: E731
        old = fd.DATA, fd.PLAYERS, fd.get
        with tempfile.TemporaryDirectory() as d:
            fd.DATA, fd.PLAYERS = os.path.join(d, "data"), os.path.join(d, "data", "players")
            fd.get = lambda path: boot(fetched) if "bootstrap" in path else []
            os.makedirs(fd.PLAYERS)
            open(os.path.join(fd.PLAYERS, "1.json"), "w").close()
            if cached:
                fd.save_core(boot(cached), [])
            if cut:
                with open(os.path.join(fd.DATA, "bootstrap.json"), "r+") as f:
                    f.truncate(20)
            try:
                fd.fetch_core(lambda *_: None)
                return sorted(os.listdir(d)), os.listdir(fd.PLAYERS), fd.load_core()[0]["events"][0]["deadline_time"][:4]
            finally:
                fd.DATA, fd.PLAYERS, fd.get = old

    def test_last_seasons_data_is_put_aside(self):
        self.assertEqual(self.fetch(2026, 2027), (["data", "data-2026"], [], "2027"))

    def test_the_same_season_and_a_first_run_keep_the_folder(self):
        self.assertEqual(self.fetch(2026, 2026), (["data"], ["1.json"], "2026"))
        self.assertEqual(self.fetch(None, 2026), (["data"], ["1.json"], "2026"))

    def test_a_cut_off_file_is_replaced_by_the_next_update(self):
        self.assertEqual(self.fetch(2026, 2026, cut=True), (["data"], ["1.json"], "2026"))

    def test_a_crash_while_saving_keeps_the_last_good_file(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(fd, "DATA", d):
            fd.save_core({"teams": [1]}, [])
            with self.assertRaises(TypeError):
                fd.save_core({"teams": [2], "events": object()}, [])
            self.assertEqual(fd.load_core(), ({"teams": [1]}, []))


class Snapshot(unittest.TestCase):
    def test_conversion(self):
        raw = {"picks": [{"element": i, "position": i, "selling_price": 50, "purchase_price": 49, "multiplier": 1,
                          "is_captain": i == 1, "is_vice_captain": i == 2} for i in range(1, 16)],
               "chips": [{"name": "freehit", "status_for_entry": "available", "played_by_entry": [], "stop_event": 19},
                         {"name": "wildcard", "status_for_entry": "played", "played_by_entry": [3], "stop_event": 19}],
               "transfers": {"cost": 4, "limit": 2, "made": 1, "bank": 7, "value": 1037, "status": "cost"}}
        sn = fd.snapshot_from_raw(1, raw, 11)
        self.assertEqual(sn["transfers"]["bank"], 0.7); self.assertEqual(sn["picks"][0]["selling_price"], 5.0)
        self.assertEqual(sn["chip_window_ends_gw"], 19)
        self.assertEqual([c["name"] for c in sn["chips"] if c["status"] == "available"], ["freehit"])


class AIValidation(unittest.TestCase):
    boot = {"elements": [{"id": i, "web_name": f"P{i}"} for i in range(1, 30)], "events": [{"id": 11, "is_next": True}]}

    def load(self, payload):
        with tempfile.TemporaryDirectory() as d:
            old = fx.INSIGHTS_FILE
            fx.INSIGHTS_FILE = os.path.join(d, "x.json")
            json.dump({"for_gw": 11, **payload}, open(fx.INSIGHTS_FILE, "w"))
            try:
                return fx.load_insights(self.boot, {"n1", "n2"})
            finally:
                fx.INSIGHTS_FILE = old

    def test_valid_adjustment_kept_and_clamped(self):
        r = self.load({"adjustments": [{"player_id": 3, "multiplier": 99, "until_gw": 12, "reason": "x" * 900, "evidence": ["n1"]}]})
        a = r["adjustments"][0]
        self.assertEqual(a["mult"], 1.2); self.assertLessEqual(len(a["reason"]), 400)

    def test_rejects_unknown_player_missing_evidence_and_made_up_refs(self):
        r = self.load({"adjustments": [{"player_id": 999, "multiplier": 0.5, "evidence": ["n1"]},
                                       {"player_id": 3, "multiplier": 0.5, "evidence": []},
                                       {"player_id": 4, "multiplier": 0.5, "evidence": ["n77"]},
                                       {"player_id": 5, "multiplier": "abc", "evidence": ["n1"]}]})
        self.assertEqual(r["adjustments"], []); self.assertEqual(len(r["dropped"]), 4)

    def test_fpl_status_evidence_allowed_and_floor(self):
        r = self.load({"adjustments": [{"player_id": 3, "multiplier": 0.0, "evidence": ["fpl_status"]}]})
        self.assertEqual(r["adjustments"][0]["mult"], 0.2)

    def test_hostile_text_is_stripped_of_control_chars_and_bad_transfers_dropped(self):
        r = self.load({"summary": "ok\x00\x1b[31m", "transfers": [{"out": 1, "in": 1}, {"out": 1, "in": 500}, {"out": 1, "in": 2}],
                       "captain": {"player_id": 2, "alternatives": [3, 4, 5, 6, 400]}, "chips": {"recommendation": "rm -rf", "gw": "x"}})
        self.assertNotIn("\x00", r["summary"]); self.assertNotIn("\x1b", r["summary"])
        self.assertEqual(len(r["transfers"]), 1); self.assertEqual(r["chips"]["rec"], "none"); self.assertIsNone(r["chips"]["gw"])
        self.assertLessEqual(len(r["captain"]["alts"]), 3)

    def test_advice_for_another_gameweek_is_ignored(self):
        adj = [{"player_id": 3, "multiplier": 0.5, "until_gw": 10, "evidence": ["fpl_status"]}]
        self.assertIsNone(self.load({"for_gw": 10, "adjustments": adj}))
        self.assertIsNone(self.load({"for_gw": None, "adjustments": adj}))

    def test_garbage_file_returns_none(self):
        with tempfile.TemporaryDirectory() as d:
            old = fx.INSIGHTS_FILE; fx.INSIGHTS_FILE = os.path.join(d, "x.json"); open(fx.INSIGHTS_FILE, "w").write("not json")
            try: self.assertIsNone(fx.load_insights(self.boot, set()))
            finally: fx.INSIGHTS_FILE = old


class NewsFilter(unittest.TestCase):
    def test_excludes_other_sports_and_womens_football(self):
        for t in ["Women's Super League: Arsenal beat Chelsea", "Lionesses squad named", "Grand Slam of Darts draw", "Chelsea Women sign striker",
                  "https://www.bbc.co.uk/sport/football/womens/123", "Formula 1 qualifying report"]:
            self.assertTrue(fn.EXCLUDE.search(t), t)

    def test_keeps_mens_premier_league(self):
        for t in ["Haaland ruled out with knock", "Arsenal injury news: Saka doubt", "Salah returns to training", "Premier League team news"]:
            self.assertFalse(fn.EXCLUDE.search(t), t)


class Weights(unittest.TestCase):
    def test_save_merges_and_validates(self):
        with tempfile.TemporaryDirectory() as d:
            json.dump({"fpl_team_id": 7}, open(os.path.join(d, "prefs.local.json"), "w"))
            w = fx.save_weights(d, {"wo": 80, "wp": "0", "wv": 20})
            self.assertEqual(w, {"outlook": 80, "perf": 0, "value": 20})
            saved = json.load(open(os.path.join(d, "prefs.local.json")))
            self.assertEqual(saved["fpl_team_id"], 7); self.assertEqual(saved["weights"]["value"], 20)

    def test_rejects_bad_weights_and_leaves_file_alone(self):
        with tempfile.TemporaryDirectory() as d:
            for bad in ({"wo": 0, "wp": 0, "wv": 0}, {"wo": 101, "wp": 0, "wv": 0}, {"wo": -1, "wp": 5, "wv": 5},
                        {"wo": "x", "wp": 1, "wv": 1}, {"wo": 1, "wp": 1}, None, {"wo": 1.5e9, "wp": 1, "wv": 1}):
                with self.assertRaises(ValueError): fx.save_weights(d, bad)
            self.assertFalse(os.path.exists(os.path.join(d, "prefs.local.json")))


class BacktestMaths(unittest.TestCase):
    def test_percentile_matches_the_page(self):
        out = bt._pct([10, 20, 30, 40], [True, True, True, True])
        self.assertEqual(list(out), [0.0, 100 / 3, 200 / 3, 100.0])

    def test_ineligible_players_score_zero_and_ties_share_rank(self):
        out = bt._pct([5, 5, 9, 1], [True, True, True, False])
        self.assertEqual(out[3], 0.0); self.assertEqual(out[0], out[1]); self.assertGreater(out[2], out[0])

    def test_mix_grid_is_complete(self):
        self.assertTrue(all(a + b + c == 100 for a, b, c in bt.MIX)); self.assertEqual(len(bt.MIX), 231)

    def test_both_matches_of_a_double_gameweek_count(self):
        rows = [{"round": 7, "total_points": 9}, {"round": 7, "total_points": 2}, {"round": 8, "total_points": 1}]
        self.assertEqual(bt._points_by_gw({5: rows}), {5: {7: 11, 8: 1}})

    def test_cut_stats_use_only_given_rows(self):
        p = {}
        bt._cut_stats(p, [{"minutes": 90, "total_points": 6, "bonus": 1, "expected_goal_involvements": "0.5"},
                          {"minutes": 90, "total_points": 2, "bonus": 0, "expected_goal_involvements": "0.5"}])
        self.assertEqual((p["mins"], p["pts"], round(p["p90"], 2), round(p["xgi90"], 2), round(p["bn90"], 2)), (180, 8, 4.0, 0.5, 0.5))


class Forecasts(unittest.TestCase):
    """What the app really said before each deadline, kept so that availability can be scored later."""
    def data(self, xp, deadline="2026-12-26T11:00:00Z"):
        players = [{"id": 1, "fx": [[17, 3, 1, xp], [18, 4, 0, 9]], "ep": 5.0, "st": "a", "chance": None, "news": ""},
                   {"id": 2, "fx": [[17, 3, 1, 1.0], [17, 5, 0, 1.0]], "ep": 4.0, "st": "d", "chance": 75, "news": "Knock - 75% chance of playing"},
                   {"id": 3, "fx": [[18, 3, 1, 2.0]], "ep": 0.0, "st": "a", "chance": None, "news": ""}]                 # no match in GW17
        return {"meta": {"gw_next": 17, "deadline": deadline}, "players": players, "ai": {"adjustments": [{"id": 2, "mult": 0.5, "until": 17}]}}

    def setUp(self):
        self.old = bt.FORECASTS
        self.tmp = tempfile.TemporaryDirectory()
        bt.FORECASTS = os.path.join(self.tmp.name, "forecasts")

    def tearDown(self):
        bt.FORECASTS = self.old
        self.tmp.cleanup()

    def test_the_last_build_before_the_deadline_wins_and_later_ones_are_refused(self):
        bt.save_forecast(self.data(3.0), "2026-12-25T10:00:00Z")
        bt.save_forecast(self.data(6.0), "2026-12-26T10:59:00Z")
        bt.save_forecast(self.data(9.0), "2026-12-26T11:00:00Z")
        rows = json.load(open(os.path.join(bt.FORECASTS, "gw17.json"), encoding="utf-8"))["rows"]
        self.assertEqual(rows, [[1, 6.0, 5.0, "a", None, "", 1], [2, 2.0, 4.0, "d", 75, "Knock - 75% chance of playing", 0.5]])

    def test_scores_all_players_and_the_flagged_ones_apart(self):
        bt.save_forecast(self.data(6.0), "2026-12-26T10:00:00Z")
        hist = {1: [{"round": 17, "total_points": 4}], 2: [{"round": 17, "total_points": 0}]}
        self.assertIsNone(bt.score_forecasts(hist, 16))                                       # GW17 not finished yet
        r = bt.score_forecasts(hist, 17)
        self.assertEqual(r["gws"], [17])
        self.assertEqual(r["all"], {"n": 2, "xp": 2.0, "xp_ai": 1.5, "ep": 2.5})             # mean absolute errors
        self.assertEqual(r["flagged"], {"n": 1, "xp": 2.0, "xp_ai": 1.0, "ep": 4.0})


class WeightSets(unittest.TestCase):
    def test_the_shipped_default_is_the_same_everywhere(self):
        import autopick as ap
        sys.path.insert(0, ROOT)
        import fpl
        self.assertEqual(ap.TEAM_DEFAULT, fm.TEAM_DEFAULT)
        self.assertEqual({k: fpl.DEFAULT_PREFS[k] for k in bt.TM_KEYS}, fm.TEAM_DEFAULT)
        shipped = json.load(open(os.path.join(ROOT, "prefs.json"), encoding="utf-8"))
        self.assertEqual({k: shipped.get(k, v) for k, v in fm.TEAM_DEFAULT.items()}, fm.TEAM_DEFAULT)
        self.assertEqual(bt.PRESETS[0][1][:4], tuple(fm.TEAM_DEFAULT.values()))

    def test_team_sets_contain_the_default_and_presets(self):
        self.assertIn(tuple(fm.TEAM_DEFAULT[k] for k in bt.TM_KEYS), bt.TM_SETS)
        self.assertEqual(len(set(bt.TM_SETS)), len(bt.TM_SETS))
        for nm, x, _ in bt.PRESETS:
            self.assertIn(tuple(x[:4]), bt.TM_SETS, nm)
            self.assertIn(tuple(x[4:]), bt.MIX, nm)
        self.assertEqual(len(bt.TM_SETS), 144)
        self.assertEqual(bt._find({}, (0.65, 12, 5, 0.10, 60, 25, 15)), (bt.TM_SETS.index((0.65, 12, 5, 0.10)), bt.MIX.index((60, 25, 15))))
        self.assertIsNone(bt._find({}, (0.5, 12, 5, 0.10, 60, 25, 15)))

    def test_overlap_aware_noise_is_never_below_the_plain_one(self):
        import numpy as np
        rng = np.random.default_rng(1)
        base = rng.normal(size=(50, 12))
        smooth = base[:, :-2] + base[:, 1:-1] + base[:, 2:]                                  # overlapping windows
        plain = smooth.std(axis=1, ddof=1) / np.sqrt(smooth.shape[1])
        self.assertTrue((bt._se_hac(smooth) >= plain - 1e-12).all())
        self.assertGreater(float(np.mean(bt._se_hac(smooth) / plain)), 1.0)                  # positive autocorrelation widens it

    def test_walk_forward_only_uses_earlier_gameweeks(self):
        import numpy as np
        nS, nM, last = len(bt.TM_SETS), len(bt.MIX), 10
        gws = list(range(1, last + 1)); pgws = list(range(4, last + 1))
        rng = np.random.default_rng(0)
        T = {k: rng.normal(size=(nS, len(gws))) for k in ("gd", "xgd", "ll")}
        P = rng.normal(size=(nS, nM, len(pgws)))
        wf = bt._walkforward(T, P, gws, pgws)
        self.assertEqual(wf["gws"], [6, 7, 8, 9, 10])
        # plant a set that is great ONLY in the last gameweek: it must not be picked for any earlier test week
        T2 = {k: v.copy() for k, v in T.items()}; P2 = P.copy()
        for k in T2:
            T2[k][3, -1] = 99.0
        P2[3, :, -1] = 99.0
        wf2 = bt._walkforward(T2, P2, gws, pgws)
        self.assertEqual(wf2["team"]["picks"][:-1], wf["team"]["picks"][:-1])

    def test_official_fdr_as_of_uses_the_value_seen_then(self):
        import fpl_data as fd
        f = {"id": 7, "team_h_difficulty": 4, "team_a_difficulty": 2}
        self.assertEqual(fd.fdr_as_of({}, f, 3), (4, 2))                                      # no history: today's value
        h = {"7": [[1, 3, 3], [8, 4, 2]]}
        self.assertEqual(fd.fdr_as_of(h, f, 5), (3, 3))
        self.assertEqual(fd.fdr_as_of(h, f, 9), (4, 2))

    def test_last_good_squad_is_reused_and_marked_stale(self):
        import fpl_data as fd
        old = fd.MY_CACHE
        with tempfile.TemporaryDirectory() as d:
            fd.MY_CACHE = os.path.join(d, "c.json")
            try:
                self.assertIsNone(fd.cached_my_team(1))
                fd.cache_my_team(1, {"picks": [1], "bank": 0.5})
                got = fd.cached_my_team(1)
                self.assertEqual((got["bank"], bool(got["stale"])), (0.5, True))
                self.assertIsNone(fd.cached_my_team(2))                                       # another team id: no leak
                fd.cache_my_team(1, {"error": "boom"})
                self.assertIsNone(fd.cached_my_team(1))                                       # never serve an error as a squad
            finally:
                fd.MY_CACHE = old

    def test_save_model_set_validates_merges_and_stops_auto_pick(self):
        with tempfile.TemporaryDirectory() as d:
            json.dump({"fpl_team_id": 7}, open(os.path.join(d, "prefs.local.json"), "w"))
            fx.save_model_set(d, {"xg_weight": 1, "half_life_gw": 4, "prior_strength": 10, "prior_scale": 0.2, "wo": 50, "wp": 30, "wv": 20})
            cur = json.load(open(os.path.join(d, "prefs.local.json")))
            self.assertEqual((cur["fpl_team_id"], cur["half_life_gw"], cur["prior_scale"], cur["weights"]["perf"], cur["auto_pick"]), (7, 4, 0.2, 30, False))
            ok = {"xg_weight": 1, "half_life_gw": 4, "prior_strength": 1, "prior_scale": .1}
            for bad in (dict(ok, xg_weight=2), {"xg_weight": .5}, dict(ok, xg_weight="x"), dict(ok, wo=50, wp=30, wv=30)):
                with self.assertRaises(ValueError):
                    fx.save_model_set(d, bad)

    def test_xg_weight_changes_the_fit_target(self):
        boot = {"teams": [{"id": i, "strength_overall_home": 3, "strength_overall_away": 3} for i in (1, 2)]}
        fixt = [{"id": 1, "finished": True, "event": 1, "team_h": 1, "team_a": 2, "team_h_score": 0, "team_a_score": 0}]
        xg = {(1, 1): 3.0, (1, 2): 0.0}
        hi = fm.fit_teams(boot, fixt, xg, 1, {"xg_weight": 1.0, "prior_strength": 0.1})
        lo = fm.fit_teams(boot, fixt, xg, 1, {"xg_weight": 0.0, "prior_strength": 0.1})
        self.assertGreater(hi["lam"](1, 2, True), lo["lam"](1, 2, True))


class AutoPick(unittest.TestCase):
    META = {"finished": 10, "best_team": [0.65, 24, 20, 0.2]}

    def test_picks_once_per_gameweek_changes_only_the_team_model_and_can_revert(self):
        import autopick as ap
        old = ap.FILE
        with tempfile.TemporaryDirectory() as d:
            ap.FILE = os.path.join(d, "auto_pick.json")
            json.dump({"fpl_team_id": 1, "weights": {"outlook": 70, "perf": 20, "value": 10}}, open(os.path.join(d, "prefs.local.json"), "w"))
            try:
                prefs = {"auto_pick": True, "weights": {"outlook": 70, "perf": 20, "value": 10}}
                self.assertTrue(ap.apply(d, prefs, self.META, lambda *_: None))              # first run: picks
                self.assertEqual(prefs["half_life_gw"], 24)
                self.assertEqual(prefs["weights"], {"outlook": 70, "perf": 20, "value": 10})  # Score weights are never touched
                saved = json.load(open(os.path.join(d, "prefs.local.json")))
                self.assertEqual((saved["half_life_gw"], saved["weights"]["outlook"]), (24, 70))
                self.assertFalse(ap.apply(d, prefs, self.META, lambda *_: None))             # same gameweek: nothing
                p2 = {"auto_pick": True}
                m2 = dict(self.META, finished=11, best_team=[0.0, 4, 1, 0.05])
                self.assertTrue(ap.apply(d, p2, m2, lambda *_: None))                        # new gameweek: picks again
                p3 = dict(p2, auto_pick=False)
                m3 = dict(m2, finished=12, best_team=[0.65, 12, 5, 0.10])
                self.assertFalse(ap.apply(d, p3, m3, lambda *_: None))                       # off: leaves your choice alone
                ap.pick_now(d)
                self.assertTrue(ap.apply(d, p3, m3, lambda *_: None))                        # manual button works even when off
                self.assertFalse(ap.apply(d, p3, m3, lambda *_: None))                       # and only once
                st = ap.status(p3)
                self.assertEqual(len(st["history"]), 3)
                self.assertTrue(st["can_revert"])
                back = ap.revert(d)                                                          # undo the latest change
                self.assertEqual(back["half_life_gw"], 4)
                cur = json.load(open(os.path.join(d, "prefs.local.json")))
                self.assertEqual((cur["half_life_gw"], cur["auto_pick"]), (4, False))
                self.assertTrue(ap.enabled({}))
                self.assertFalse(ap.enabled({"auto_pick": False}))
            finally:
                ap.FILE = old

    def test_revert_never_overwrites_a_later_manual_change_or_repeats(self):
        import autopick as ap
        old = ap.FILE
        with tempfile.TemporaryDirectory() as d:
            ap.FILE = os.path.join(d, "auto_pick.json")
            json.dump({"fpl_team_id": 1}, open(os.path.join(d, "prefs.local.json"), "w"))
            try:
                prefs = {"auto_pick": True}
                self.assertTrue(ap.apply(d, prefs, self.META, lambda *_: None))
                self.assertTrue(ap.status(prefs)["can_revert"])
                fx.save_model_set(d, {"xg_weight": 0.65, "half_life_gw": 7, "prior_strength": 5, "prior_scale": 0.1})   # a manual change
                with self.assertRaises(ValueError):                                      # must not undo the pick over it
                    ap.revert(d)
                self.assertEqual(json.load(open(os.path.join(d, "prefs.local.json")))["half_life_gw"], 7)
                self.assertFalse(ap.status(json.load(open(os.path.join(d, "prefs.local.json"))))["can_revert"])
            finally:
                ap.FILE = old
        with tempfile.TemporaryDirectory() as d:
            ap.FILE = os.path.join(d, "auto_pick.json")
            json.dump({"fpl_team_id": 1}, open(os.path.join(d, "prefs.local.json"), "w"))
            try:
                ap.apply(d, {"auto_pick": True}, self.META, lambda *_: None)
                ap.revert(d)
                with self.assertRaises(ValueError):                                      # already reverted: nothing more to undo
                    ap.revert(d)
            finally:
                ap.FILE = old

    def test_revert_with_nothing_to_revert_raises(self):
        import autopick as ap
        old = ap.FILE
        with tempfile.TemporaryDirectory() as d:
            ap.FILE = os.path.join(d, "auto_pick.json")
            try:
                with self.assertRaises(ValueError):
                    ap.revert(d)
            finally:
                ap.FILE = old

    def test_sliders_save_stops_auto_pick(self):
        with tempfile.TemporaryDirectory() as d:
            fx.save_weights(d, {"wo": 50, "wp": 25, "wv": 25})
            self.assertEqual(json.load(open(os.path.join(d, "prefs.local.json")))["auto_pick"], False)


class Port(unittest.TestCase):
    def test_a_port_in_use_is_left_to_the_program_that_has_it(self):
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), None) as other, mock.patch.object(server, "serves", return_value=False):
            srv, port = server.bind(None, other.server_port, ROOT)
            srv.server_close()
            self.assertNotEqual(port, other.server_port)

    def test_a_second_start_opens_the_page_already_served(self):
        opened = []
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as copy, mock.patch("builtins.print"), \
                mock.patch.object(server.webbrowser, "open", opened.append), mock.patch.object(server.Server, "serve_forever", autospec=True) as run:
            start = lambda folder: server.serve(folder, os.path.join(folder, "page.html"), [], 8861, True)      # noqa: E731
            start(d)
            first = run.call_args[0][0]
            threading.Thread(target=http.server.ThreadingHTTPServer.serve_forever, args=(first, 0.01), daemon=True).start()
            start(d)
            self.assertEqual((run.call_count, opened[1]), (1, opened[0]))
            start(copy)                              # another folder has its own page
            self.assertEqual(run.call_count, 2)
            run.call_args[0][0].server_close(); first.shutdown(); first.server_close()


class FplDoesNotAnswer(unittest.TestCase):
    def run_main(self, *argv, page):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sys, "argv", ["fpl.py", *argv]), mock.patch.object(fpl, "DATA", d), \
                mock.patch.object(fpl, "HTML", os.path.join(d, "page.html")), mock.patch.object(fpl, "_run", side_effect=RuntimeError("no answer")), \
                mock.patch.object(fpl, "log"), mock.patch.object(server, "serve") as serve:
            if page:
                open(fpl.HTML, "w").close()
            try:
                fpl.main()
            except SystemExit as e:
                return str(e)
            return serve.called

    def test_the_last_page_is_still_served(self):
        self.assertIs(self.run_main("--serve", page=True), True)

    def test_without_a_page_it_says_why(self):
        self.assertIn("no answer", self.run_main("--serve", page=False))
        self.assertIn("no answer", self.run_main(page=True))

    def test_commands_that_need_data_say_so_before_the_first_run(self):
        for flag in (["--offline"], ["--backtest"], ["--import-snapshot", "x.json"]):
            self.assertIn("No data yet", self.run_main(*flag, page=False))


class WrongTeam(unittest.TestCase):
    def test_a_team_that_cannot_be_read_is_reported(self):
        with mock.patch.object(fd, "fetch_my_team", return_value={"error": "HTTP 404"}), mock.patch.object(fd, "cached_my_team", return_value=None), \
                mock.patch.object(fpl, "log") as log:
            fpl.my_team({"fpl_team_id": 9}, {"events": []}, False)
        self.assertIn("team 9 could not be read", log.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
