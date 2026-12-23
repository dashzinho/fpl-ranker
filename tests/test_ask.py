"""The `fpl.py ask` commands, on an invented board."""
import contextlib, io, json, os, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))
import ask   # noqa: E402

NOW = "2026-12-25T10:00:00Z"


def player(pid, pos, xp, team=1, **kw):
    return {"id": pid, "n": f"P{pid}", "full": f"First{pid} Last{pid}", "t": team, "p": pos, "pr": 5.0, "own": 10.0, "mins": 900, "st": "a", "chance": None,
            "news": "", "xgi90": 0.3, "ga90": 0.3, "form": 3.0, "pts": 40, "fx": [[17, 2, 1, xp], [18, 2, 0, 1.0]], **kw}


def board(built_at="2026-12-25T09:00:00Z", **kw):
    squad = [player(1, 1, 3), player(2, 1, 4)] + [player(i, 2, i / 10) for i in range(3, 8)] + [player(i, 3, i / 2) for i in range(8, 13)] \
        + [player(i, 4, 2) for i in range(13, 16)]
    out = [player(20, 3, 7, n="Ødegård", full="Martin Ødegård", pr=8.0, xgi90=0.9, ga90=0.2, own=20.0), player(21, 4, 6, n="Silva", own=1.0, mins=100, xgi90=2.0),
           player(22, 3, 5, n="Silva", own=9.0, st="i", chance=0, news="Knee injury - Unknown return date")]
    picks = [{"id": p["id"], "pos": i + 1, "cap": i == 0, "vc": i == 1, "mult": 1, "sell": 4.9} for i, p in enumerate(squad)]
    return {"meta": {"schema": 1, "gw_next": 17, "gws": [17, 18], "deadline": "2026-12-26T11:00:00Z", "built_at": built_at, "horizon": 5},
            "teams": [{"id": 1, "short": "ARS", "name": "Arsenal"}, {"id": 2, "short": "LEE", "name": "Leeds"}, {"id": 3, "short": "BUR", "name": "Burnley"}],
            "grid": {"1": [[17, 2, 1, 2.0, 0.8, 0.4, 1, 2, 1], [18, 2, 0, 1.8, 0.9, 0.4, 2, 2, 2]], "2": [[17, 1, 0, 0.8, 2.0, 0.1, 5, 5, 5]], "3": []},
            "players": squad + out,
            "mine": {"name": "Test", "picks": picks, "bank": 1.5, "free_transfers": 2, "free_transfers_exact": False, "source": "public", "pending": None}, **kw}


class Ask(unittest.TestCase):
    def run_ask(self, *argv, data=None, refresh=None, now=NOW):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "board.json")
            json.dump(data or board(), open(path, "w", encoding="utf-8"))
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                ask.main(list(argv), path, (lambda: refresh(path)) if refresh else self.fail, now)
        return json.loads(out.getvalue()) if "--json" in argv else out.getvalue()

    def test_the_best_eleven_is_legal_and_has_the_best_captain(self):
        r = self.run_ask("team", "--json")
        self.assertEqual([p["id"] for p in r["xi"]], [2, 7, 6, 5, 12, 11, 10, 9, 8, 13, 14])       # 3-5-2
        self.assertEqual((r["formation"], r["captain"]["id"], r["vice"]["id"], r["xpts"]), ("3-5-2", 12, 11, 40.8))
        self.assertEqual((r["bank"], r["free_transfers"], [p["sell"] for p in r["bench"]]), (1.5, 2, [4.9] * 4))

    def test_mine_lists_the_whole_squad(self):
        data = board()
        data["players"][14]["mins"] = 0              # a reserve who has not played
        self.assertEqual(len(self.run_ask("players", "--mine", "--json", data=data)["players"]), 15)
        self.assertEqual(len(self.run_ask("players", "--mine", "--min-minutes", "90", "--json", data=data)["players"]), 14)

    def test_an_unknown_team_gets_the_names_to_choose_from(self):
        with self.assertRaisesRegex(SystemExit, "Arsenal, Leeds, Burnley"):
            self.run_ask("fixtures", "Tottenham")

    def test_status_says_when_the_team_could_not_be_read(self):
        self.assertIn("could not be read: HTTP 404", self.run_ask("status", data=board(mine={"error": "HTTP 404"})))

    def test_players_filter_and_sort(self):
        ids = lambda *a: [p["id"] for p in self.run_ask("players", *a, "--json")["players"]]      # noqa: E731
        self.assertEqual(ids("--limit", "2"), [20, 12])                                            # xPts over the look-ahead
        self.assertEqual(ids("--pos", "mid", "--max-price", "7", "--fit", "--limit", "1"), [12])
        self.assertEqual(ids("--sort", "xgi90", "--limit", "1"), [20])                             # 100 minutes are too few for a rate
        self.assertEqual(ids("--sort", "underperformance", "--limit", "1"), [20])
        self.assertEqual(ids("--pos", "GKP,FWD", "--mine", "--weeks", "1"), [2, 1, 13, 14, 15])

    def test_fixtures_rank_teams_by_ease_with_blanks_last(self):
        r = self.run_ask("fixtures", "--json")["teams"]
        self.assertEqual([(t["team"], t["difficulty"]) for t in r], [("ARS", 1.5), ("LEE", 5.0), ("BUR", None)])
        self.assertEqual(self.run_ask("fixtures", "leeds", "--json")["teams"][0]["matches"], [{"gw": 17, "opponent": "ARS", "home": False, "difficulty": 5}])

    def test_compare_finds_players_without_accents_and_prefers_the_most_owned(self):
        r = self.run_ask("compare", "odegard", "silva", "--json")["players"]
        self.assertEqual([p["id"] for p in r], [20, 22])
        with self.assertRaises(SystemExit):
            self.run_ask("compare", "nobody", "silva")

    def test_status_names_flagged_players_and_does_not_claim_transfers(self):
        d = board()
        d["players"][3].update(st="i", chance=0, news="Knock")
        r = self.run_ask("status", "--json", data=d)
        self.assertEqual((r["gw"], r["hours_left"], [p["name"] for p in r["flagged"]], r["transfers_made"]), (17, 25, ["P4"], None))
        self.assertIn("P4", self.run_ask("status", data=d))
        self.assertNotIn("transfers made", self.run_ask("status", data=d))

    def test_without_a_team_it_says_how_to_add_one(self):
        with self.assertRaises(SystemExit) as e:
            self.run_ask("team", data=board(mine=None))
        self.assertIn("--team", str(e.exception))
        self.assertEqual(self.run_ask("status", "--json", data=board(mine=None))["flagged"], [])

    def test_old_data_is_refreshed_first(self):
        def rebuild(path):
            json.dump(board(built_at="2026-12-26T11:30:00Z", squads={}), open(path, "w", encoding="utf-8"))
        for built, now in (("2026-12-26T10:50:00Z", "2026-12-26T11:05:00Z"),       # the deadline has passed
                           ("2026-12-24T09:00:00Z", NOW),                          # more than a day old
                           ("2026-12-26T07:00:00Z", "2026-12-26T08:30:00Z")):      # more than an hour old on the last day
            r = self.run_ask("status", "--json", data=board(built_at=built), refresh=rebuild, now=now)
            self.assertEqual(r["built_at"], "2026-12-26T11:30:00Z")

    def test_when_the_refresh_fails_it_answers_and_says_the_data_is_old(self):
        def broken(path):
            raise RuntimeError("no network")
        r = self.run_ask("players", "--json", data=board(built_at="2026-12-23T09:00:00Z"), refresh=broken)
        self.assertTrue(r["stale"])
        self.assertIn("could not be updated", self.run_ask("players", data=board(built_at="2026-12-23T09:00:00Z"), refresh=broken))


if __name__ == "__main__":
    unittest.main()
