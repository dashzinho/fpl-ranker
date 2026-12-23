#!/usr/bin/env python
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "scipy"]
# ///
"""FPL Rankings - one command.

    python fpl.py            first run: sets everything up and builds the rankings page.
                             later runs: update mode (only fetches/recomputes what changed).
    python fpl.py --open     also open the page in your browser
    python fpl.py --force    re-fetch and rebuild even if nothing changed
    python fpl.py --offline  rebuild from cached data only (no network)
    python fpl.py --serve --open   serve the page locally; its "Update" button re-runs this flow (see start.bat)
    python fpl.py --import-snapshot FILE   import a logged-in team snapshot downloaded by the "Sync FPL team" bookmarklet
    python fpl.py --backtest          score the model on already-played gameweeks (see backtest.py)
    python fpl.py --team ID           set your FPL team (the number in the URL on the Points page), then build
    python fpl.py ask ...             one question, answered in the terminal: status, team, players, fixtures, compare (ask --help)

Layout (created on first run):
    prefs.json     preferences (look-ahead, weights, budget, model knobs)
    prefs.local.json   private overrides, git-ignored (put "fpl_team_id" here)
    app/           code + HTML template
    data/          cached API data (bootstrap, fixtures, one file per player) + state.json
    output/        fpl_rankings.html (all data embedded, opens offline) and board.json (the same data, for scripts)

Update logic (keeps it cheap): bootstrap + fixtures are ~2 MB; per-player histories are only re-fetched for
players whose minutes/points changed; if the data fingerprint is unchanged nothing is rebuilt; if the last
check was < min_refresh_minutes ago no network call is made at all.
"""
import argparse, contextlib, hashlib, json, os, subprocess, sys, time, webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
APP, DATA, OUT = (os.path.join(ROOT, d) for d in ("app", "data", "output"))
STATE = os.path.join(DATA, "state.json")
HTML = os.path.join(OUT, "fpl_rankings.html")
BOARD = os.path.join(OUT, "board.json")
DEPS = {"numpy": "numpy", "scipy": "scipy"}
DEFAULT_PREFS = {
    "default_horizon": 5, "horizon_max": 8, "weights": {"outlook": 60, "perf": 25, "value": 15},
    "budget": 100.0, "fpl_team_id": None, "min_refresh_minutes": 30, "news": True, "news_ttl_minutes": 15,
    "prior_strength": 20.0, "prior_scale": 0.20, "half_life_gw": 24, "perf_min_minutes": 270, "xg_weight": 1.0,
    "auto_pick": True,
}


def log(m): print(m, flush=True)


def sig_code():
    h = hashlib.md5()
    for base, _, files in os.walk(APP):
        for f in sorted(files):
            if f.endswith((".py", ".html")):
                h.update(open(os.path.join(base, f), "rb").read())
    return h.hexdigest()[:12]


def load_prefs():
    prefs = dict(DEFAULT_PREFS)
    for n in ("prefs.json", "prefs.local.json"):
        p = os.path.join(ROOT, n)
        if os.path.exists(p):
            prefs.update({k: v for k, v in json.load(open(p, encoding="utf-8")).items() if v is not None})
    return prefs


def sig_prefs():
    h = hashlib.md5()
    for n in ("prefs.json", "prefs.local.json", os.path.join("data", "my_team_login.json"), os.path.join("data", "ai_insights.json"), os.path.join("data", "auto_pick.json")):
        p = os.path.join(ROOT, n)
        if os.path.exists(p):
            h.update(open(p, "rb").read())
    return h.hexdigest()[:12]


def load_state():
    try: return json.load(open(STATE, encoding="utf-8"))
    except Exception: return {}


def save_state(s):
    json.dump(s, open(STATE, "w", encoding="utf-8"), indent=2)


def setup():
    log("First run: setting up the FPL rankings folder...")
    for d in (APP, DATA, os.path.join(DATA, "players"), OUT): os.makedirs(d, exist_ok=True)
    missing = []
    for mod, pkg in DEPS.items():
        try: __import__(mod)
        except ImportError: missing.append(pkg)
    if missing:
        log(f"  installing: {', '.join(missing)}")
        if subprocess.run([sys.executable, "-m", "pip", "install", "-q", *missing, "--disable-pip-version-check"]).returncode:
            sys.exit("pip install failed; run: pip install " + " ".join(missing))
    pp = os.path.join(ROOT, "prefs.json")
    if not os.path.exists(pp):
        json.dump(DEFAULT_PREFS, open(pp, "w", encoding="utf-8"), indent=2)
        log("  wrote default prefs.json")
    log("  setup complete")


def main():
    try:
        command()
    except RuntimeError as e:                        # the FPL API did not answer
        sys.exit(f"{e}. FPL closes it for a while around each deadline: try again later, or check your connection.")


def command():
    if sys.argv[1:2] == ["ask"]:
        sys.path.insert(0, APP)
        import ask
        sys.stdout.reconfigure(encoding="utf-8")     # player names, also when the output is piped on Windows
        return ask.main(sys.argv[2:], BOARD, refresh_board, utc_now())
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--open", action="store_true"); ap.add_argument("--force", action="store_true")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--now", action="store_true", help="skip the 'checked recently' shortcut (still skips the rebuild if nothing changed)")
    ap.add_argument("--serve", action="store_true", help="serve the page locally with an Update button (use start.bat)")
    ap.add_argument("--port", type=int, default=8801)
    ap.add_argument("--import-snapshot", metavar="FILE", help="import my_team_raw.json saved by the Sync FPL team bookmarklet")
    ap.add_argument("--backtest", action="store_true", help="evaluate the model on past gameweeks and print a report")
    ap.add_argument("--team", type=int, metavar="ID", help="set your FPL team id (saved in prefs.local.json)")
    a = ap.parse_args()
    if a.team:
        sys.path.insert(0, APP)
        import autopick
        autopick.merge_local(ROOT, {"fpl_team_id": a.team})
    if (a.offline or a.backtest or a.import_snapshot) and not os.path.exists(os.path.join(DATA, "bootstrap.json")):
        sys.exit("No data yet. Run this once first: python fpl.py")
    if a.import_snapshot:
        return import_snapshot(a.import_snapshot)
    if a.backtest:
        sys.path.insert(0, APP)
        import backtest
        return backtest.main(ROOT, load_prefs())
    if a.serve:
        import copy
        b = copy.copy(a); b.open = False; b.serve = False
        try:
            _run(b)                               # make sure a page exists / is current
        except RuntimeError as e:
            if not os.path.exists(HTML): raise
            log(f"{e}. Showing the last build.")
        sys.path.insert(0, APP)
        import server
        server.serve(ROOT, HTML, [sys.executable, os.path.abspath(__file__), "--now"], a.port, a.open)
        return
    _run(a)


def import_snapshot(path):
    sys.path.insert(0, APP)
    import fpl_data as fd
    body = json.load(open(path, encoding="utf-8"))
    prefs = load_prefs()
    if prefs.get("fpl_team_id") and int(body["team_id"]) != int(prefs["fpl_team_id"]):
        sys.exit(f"Snapshot is for team {body['team_id']} but prefs say {prefs['fpl_team_id']}.")
    boot, _ = fd.load_core()
    nxt = next((e["id"] for e in boot["events"] if e["is_next"]), 1)
    sn = fd.write_snapshot(int(body["team_id"]), body["my_team"], nxt)
    log(f"Imported snapshot for GW{nxt} ({len(sn['picks'])} players). Now run: python fpl.py --force")


def utc_now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def my_team(prefs, boot, offline):
    """Your squad, from the API or else the last one saved; None without a team id."""
    import fpl_data as fd
    tid = prefs.get("fpl_team_id")
    if not tid:
        return None
    my = None
    if not offline:
        cur = next((e["id"] for e in boot["events"] if e["is_current"]), 1)
        my = fd.fetch_my_team(tid, cur, boot)
        if "error" not in my:
            fd.cache_my_team(tid, my)
            return my
    stale = fd.cached_my_team(tid)                   # offline, or the API failed: fall back to the last good squad
    if stale:
        log(f"  using your squad from {stale['stale']} (could not fetch a fresh one)")
    elif my:
        log(f"  team {tid} could not be read, check the number: {my['error']}")
    return stale or my


def refresh_board():
    """Fetch and project again for `ask`. The page and the weekly weight-set backtest (about a minute) wait for the next
    normal run."""
    with contextlib.redirect_stdout(sys.stderr):     # the answer is the only thing `ask` prints
        if not load_state().get("setup_done"):
            setup()
        import backtest as bt, fpl_data as fd, fpl_news as fn, fpl_report as fr
        prefs = load_prefs()
        boot, fixtures = fd.fetch_core(log)
        fd.sync_players(boot, log=log)
        data = fr.build_data(boot, fixtures, fd.load_histories(boot), prefs, my_team(prefs, boot, False), fn.cached())
        bt.save_forecast(data, utc_now())
        fr.write_board(data, BOARD)


def _run(a):
    state = load_state()
    first = not state.get("setup_done") or not os.path.exists(os.path.join(ROOT, "prefs.json"))
    if first: setup()
    sys.path.insert(0, APP)
    import fpl_data as fd, fpl_report as fr, fpl_news as fn, backtest as bt, autopick

    prefs = load_prefs()
    s_code, s_prefs = sig_code(), sig_prefs()
    now = time.time()
    unchanged_code = state.get("code") == s_code and state.get("prefs") == s_prefs and os.path.exists(HTML)

    def done(msg):
        log(msg); log(f"Page: {HTML}")
        if a.open: webbrowser.open("file:///" + HTML.replace("\\", "/"))

    # 1) very recent check -> no network at all
    recent = now - state.get("checked_ts", 0) < prefs["min_refresh_minutes"] * 60
    if unchanged_code and recent and not a.force and not a.now and not first:
        return done(f"Up to date (checked {state.get('checked_at')}, GW{state.get('gw_next')} next). No network used.")

    # 2) fetch the two core files (or reuse cache when offline)
    if a.offline:
        boot, fixtures = fd.load_core()
    else:
        log("Update mode: checking the FPL API..." if not first else "Fetching FPL data...")
        boot, fixtures = fd.fetch_core()
    news = {"items": []}
    if prefs.get("news", True):
        try:
            news = fn.cached() if a.offline else fn.fetch_news(boot, ttl_min=prefs.get("news_ttl_minutes", 15), force=False, log=log)
        except Exception as e:                       # noqa: BLE001
            log(f"  news skipped: {e}")
    sig = fd.data_signature(boot, fixtures) + fn.news_sig(news)
    if unchanged_code and state.get("data_sig") == sig and not a.force and not first:
        state.update({"checked_ts": now, "checked_at": time.strftime("%Y-%m-%d %H:%M")}); save_state(state)
        return done("Up to date: no new results, prices or injury news since the last build.")

    # 3) fetch only changed player histories, then rebuild
    t0 = time.time()
    if not a.offline:
        fd.sync_players(boot, log=log)
    hist = fd.load_histories(boot)
    my = my_team(prefs, boot, a.offline)
    try:
        fd.update_fdr_history(fixtures, next((e["id"] for e in boot["events"] if e["is_next"]), 1))
    except Exception as e:                           # noqa: BLE001
        log(f"  FDR history skipped: {e}")
    # the weight-set backtest comes first (cached per finished gameweek, independent of the chosen set); auto-pick may
    # then change the weights, which the accuracy backtest below depends on
    try:
        tms = bt.sets_get(boot, fixtures, hist, prefs, log=log)
    except Exception as e:                           # noqa: BLE001
        log(f"  weight-set backtest skipped: {e}"); tms = None
    try:
        autopick.apply(ROOT, prefs, tms, log)
    except Exception as e:                           # noqa: BLE001
        log(f"  auto-pick skipped: {e}")
    try:
        btr = bt.get(boot, fixtures, hist, prefs)       # cached; recomputed only when a gameweek finishes
    except Exception as e:                           # noqa: BLE001
        log(f"  backtest skipped: {e}"); btr = None
    s_prefs = sig_prefs()                            # prefs.local.json may just have changed: do not rebuild again next run
    data = fr.build_data(boot, fixtures, hist, prefs, my, news, btr, bt.sets_for_page(tms, prefs))
    bt.save_forecast(data, utc_now())
    fr.write_board(data, BOARD)
    size = fr.write_html(data, HTML)
    nxt = data["meta"]["gw_next"]
    state.update({"setup_done": True, "code": s_code, "prefs": s_prefs, "data_sig": sig, "gw_next": nxt,
                  "checked_ts": now, "checked_at": time.strftime("%Y-%m-%d %H:%M"), "built_at": time.strftime("%Y-%m-%d %H:%M"),
                  "players": len(hist), "seconds": round(time.time() - t0, 1)})
    save_state(state)
    done(f"Built {HTML} ({size/1e3:.0f} KB, {len(hist)} players, GW{nxt} next) in {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
