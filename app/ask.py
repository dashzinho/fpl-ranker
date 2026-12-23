"""Answers from the last build: `python fpl.py ask status | team | players | fixtures | compare`.

They read output/board.json, the same data the page shows. When its deadline has passed, or it is a day old (an hour old on
the last day before the deadline, when injury news moves), it is rebuilt first. A short text by default, --json for scripts.
"""
import argparse, datetime, json, os, sys, unicodedata

POS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
MIN_MINUTES = 270                                    # below this a rate per 90 says little
SORTS = {"xpts": lambda p: p["xpts"], "xgi90": lambda p: p["xgi90"], "underperformance": lambda p: p["xgi90"] - p["ga90"]}


def _time(iso):
    return datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _local(iso):
    return _time(iso).astimezone().strftime("%a %d %b %H:%M")


def _old(board, now):
    """The deadline this board was made for has passed, or its prices and injuries are too old to answer from."""
    m, day = board["meta"], datetime.timedelta(days=1)
    left = _time(m["deadline"]) - _time(now) if m["deadline"] else day
    return left <= datetime.timedelta(0) or _time(now) - _time(m["built_at"]) > (day if left >= day else datetime.timedelta(hours=1))


def _plain(s):
    s = unicodedata.normalize("NFKD", s.lower()).translate(str.maketrans("øłđı", "oldi"))
    return "".join(c for c in s if not unicodedata.combining(c))


def _find(board, name):
    """The player meant by a name: his FPL name first, else every word in his full name; the most owned if several."""
    want = _plain(name)
    hits = [p for p in board["players"] if _plain(p["n"]) == want] or \
           [p for p in board["players"] if all(w in _plain(p["full"] + " " + p["n"]) for w in want.split())]
    if not hits:
        sys.exit(f"No player called {name}.")
    return max(hits, key=lambda p: p["own"])


def _xp(p, gws):
    return sum(f[3] for f in p["fx"] if f[0] in gws)


def _weeks(board, n):
    return board["meta"]["gws"][:n or board["meta"]["horizon"]]


def _span(gws):
    return f"GW{gws[0]}" + (f"-{gws[-1]}" if len(gws) > 1 else "")


def _ease(board, team, gws):
    """Average difficulty of a team's matches, 1 (easiest) to 5, as on the page's ticker; None without a match."""
    d = [f[8] for f in board["grid"].get(str(team), []) if f[0] in gws]
    return round(sum(d) / len(d), 1) if d else None


def _card(board, p, gws):
    short = {t["id"]: t["short"] for t in board["teams"]}
    return {"id": p["id"], "name": p["n"], "team": short[p["t"]], "pos": POS[p["p"]], "price": p["pr"], "owned_pct": p["own"], "xpts": round(_xp(p, gws), 1),
            "xgi90": p["xgi90"], "ga90": p["ga90"], "minutes": p["mins"], "form": p["form"], "points": p["pts"], "difficulty": _ease(board, p["t"], gws),
            "status": p["st"], "chance": p["chance"], "news": p["news"]}


def _line(c):
    return (f"{c['name']} ({c['team']} {c['pos']}, £{c['price']}m, {c['owned_pct']}% owned): {c['xpts']} xPts, xG+xA {c['xgi90']:.2f} and real G+A {c['ga90']:.2f} per 90, "
            f"fixture difficulty {c['difficulty'] or '-'}" + (f". {c['news']}" if c["news"] else ""))


def best_xi(squad, gw, current=()):
    """The page's bestXI: best legal eleven for one gameweek (the current eleven wins ties), then captain and bench order."""
    by = {pt: sorted((p for p in squad if p["p"] == pt), key=lambda p: (-_xp(p, [gw]), -p["pr"])) for pt in POS}
    best = None
    for d in range(3, 6):
        for m in range(2, 6):
            f = 10 - d - m
            if not 1 <= f <= 3 or len(by[2]) < d or len(by[3]) < m or len(by[4]) < f or not by[1]:
                continue
            xi = by[1][:1] + by[2][:d] + by[3][:m] + by[4][:f]
            rank = (round(sum(_xp(p, [gw]) for p in xi), 6), sum(p["id"] in current for p in xi))
            if best is None or rank > best[0]:
                best = (rank, xi, f"{d}-{m}-{f}")
    if best is None:
        sys.exit("The squad has no legal eleven.")
    _, xi, formation = best
    bench = sorted((p for p in squad if p not in xi), key=lambda p: (p["p"] != 1, -_xp(p, [gw])))
    return xi, bench, formation


def _squad(board):
    m = board["mine"]
    if not m:
        sys.exit("No FPL team set. Add yours with: python fpl.py --team ID (the number in the URL on the Points page).")
    if m.get("error"):
        sys.exit(f"Your team could not be read: {m['error']}")
    P = {p["id"]: p for p in board["players"]}
    return [(k, P[k["id"]]) for k in m["picks"] if k["id"] in P]


def _flagged(squad):
    return [{"name": p["n"], "status": p["st"], "chance": p["chance"], "news": p["news"], "starter": k["pos"] <= 11} for k, p in squad
            if p["st"] != "a" or (p["chance"] is not None and p["chance"] < 100)]


def _flag_text(flagged):
    return "Flagged: " + "; ".join(f"{f['name']} ({f['news'] or f['status']})" for f in flagged) + "."


def status(board, a, now):
    m, mine = board["meta"], board["mine"] or {}
    if not m["deadline"]:
        return {}, "The season is over."
    hours = int((_time(m["deadline"]) - _time(now)).total_seconds() // 3600)
    made = (mine.get("pending") or {}).get("made")   # only a login snapshot knows; FPL hides them until the deadline
    flagged = _flagged(_squad(board)) if mine.get("picks") else []
    text = f"GW{m['gw_next']} deadline {_local(m['deadline'])}, " + ("already passed." if hours < 0 else f"in {hours // 24} days {hours % 24} hours.")
    if mine.get("picks"):
        text += f" {mine['free_transfers']} free transfers" + (f", {made} transfers made (synced {mine['captured']})" if made is not None else "") + ". "
        text += _flag_text(flagged) if flagged else "Nobody in the squad is flagged."
    elif mine:
        text += f" Your team could not be read: {mine['error']}"
    return {"hours_left": hours, "free_transfers": mine.get("free_transfers"), "transfers_made": made, "synced": mine.get("captured"), "flagged": flagged}, text


def team(board, a, now):
    squad, gws = _squad(board), board["meta"]["gws"][:1]
    m = board["mine"]
    now_xi = {k["id"] for k, _ in squad if k["pos"] <= 11}
    xi, bench, formation = best_xi([p for _, p in squad], gws[0], now_xi)
    cap, vice = sorted(xi, key=lambda p: -_xp(p, gws))[:2]
    sell = {k["id"]: k["sell"] for k, _ in squad}
    card = lambda p: {**_card(board, p, gws), "sell": sell[p["id"]]}                       # noqa: E731
    start, drop = [p["n"] for p in xi if p["id"] not in now_xi], [p["n"] for _, p in squad if p["id"] in now_xi and p not in xi]
    flagged = _flagged(squad)
    xpts = round(sum(_xp(p, gws) for p in xi) + _xp(cap, gws), 1)
    text = (f"Best eleven for GW{gws[0]} ({formation}, {xpts} xPts with the captain): " + ", ".join(p["n"] for p in xi)
            + f".\nCaptain {cap['n']} ({_xp(cap, gws):.1f}), vice {vice['n']} ({_xp(vice, gws):.1f}). Bench: " + ", ".join(p["n"] for p in bench) + ".\n"
            + (f"Change from your lineup: start {', '.join(start)} for {', '.join(drop)}. " if start else "Your eleven is already the best one. ")
            + f"{m['free_transfers']} free transfers, £{m['bank']}m in the bank."
            + (" " + _flag_text(flagged) if flagged else ""))
    return {"formation": formation, "xpts": xpts, "captain": card(cap), "vice": card(vice), "xi": [card(p) for p in xi], "bench": [card(p) for p in bench],
            "start": start, "drop": drop, "flagged": flagged, "bank": m["bank"], "free_transfers": m["free_transfers"], "free_transfers_exact": m["free_transfers_exact"],
            "squad_source": m["source"]}, text


def players(board, a, now):
    gws = _weeks(board, a.weeks)
    pos = a.pos.upper().split(",") if a.pos else POS.values()
    if not set(pos) <= set(POS.values()):
        sys.exit(f"--pos takes {', '.join(POS.values())}, separated by commas.")
    mine = {k["id"] for k, _ in _squad(board)} if a.mine else None
    least = a.min_minutes if a.min_minutes is not None else 0 if a.mine else MIN_MINUTES
    cards = [_card(board, p, gws) for p in board["players"]
             if POS[p["p"]] in pos and (a.max_price is None or p["pr"] <= a.max_price) and p["mins"] >= least
             and (not a.fit or p["st"] == "a") and (mine is None or p["id"] in mine)]
    cards.sort(key=SORTS[a.sort], reverse=True)
    cards = cards[:a.limit or (15 if a.mine else 10)]
    return {"gws": gws, "sort": a.sort, "players": cards}, f"By {a.sort}, {_span(gws)}:\n" + ("\n".join(map(_line, cards)) or "nobody fits.")


def fixtures(board, a, now):
    gws = _weeks(board, a.weeks)
    short = {t["id"]: t["short"] for t in board["teams"]}
    want = _plain(a.team or "")
    teams = [{"team": t["short"], "name": t["name"], "difficulty": _ease(board, t["id"], gws),
              "matches": [{"gw": f[0], "opponent": short[f[1]], "home": bool(f[2]), "difficulty": f[8]} for f in board["grid"].get(str(t["id"]), []) if f[0] in gws]}
             for t in board["teams"] if _plain(t["short"]) == want or want in _plain(t["name"])]
    if not teams:
        sys.exit(f"No team called {a.team}. FPL's names: {', '.join(t['name'] for t in board['teams'])}.")
    teams.sort(key=lambda t: t["difficulty"] or 9)
    lines = [f"{t['name']} {t['difficulty'] or '-'}: " + (", ".join(f"{x['opponent']} ({'H' if x['home'] else 'A'})" for x in t["matches"]) or "no match") for t in teams]
    return {"gws": gws, "teams": teams}, f"Average difficulty {_span(gws)}, 1 is easiest:\n" + "\n".join(lines)


def compare(board, a, now):
    gws = _weeks(board, a.weeks)
    found = [_find(board, n) for n in a.names]
    cards = [{**_card(board, p, gws), "xpts_by_gw": {g: round(_xp(p, [g]), 1) for g in gws}} for p in found]
    return {"gws": gws, "players": cards}, f"{_span(gws)}:\n" + "\n".join(map(_line, cards))


def main(argv, path, refresh, now):
    ap = argparse.ArgumentParser(prog="fpl.py ask", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true")
    weeks = argparse.ArgumentParser(add_help=False)
    weeks.add_argument("--weeks", type=int, help="look-ahead in gameweeks (default: the page's)")
    sub = ap.add_subparsers(dest="what", required=True)
    sub.add_parser("status", parents=[common], help="next deadline, free transfers and flagged players in your squad").set_defaults(fn=status)
    sub.add_parser("team", parents=[common], help="best eleven, captain and bench from your 15 for the next gameweek").set_defaults(fn=team)
    p = sub.add_parser("players", parents=[common, weeks], help="players filtered and ranked")
    p.add_argument("--pos", help="GKP, DEF, MID, FWD; several with commas")
    p.add_argument("--max-price", type=float)
    p.add_argument("--min-minutes", type=int, help=f"default {MIN_MINUTES}, or 0 with --mine")
    p.add_argument("--fit", action="store_true", help="only players without an injury flag")
    p.add_argument("--mine", action="store_true", help="only your squad")
    p.add_argument("--sort", choices=SORTS, default="xpts", help="underperformance = xG+xA minus real goals and assists, per 90")
    p.add_argument("--limit", type=int, help="how many (default 10, or your whole squad with --mine)")
    p.set_defaults(fn=players)
    p = sub.add_parser("fixtures", parents=[common, weeks], help="teams from the easiest run of matches to the hardest, or one team's")
    p.add_argument("team", nargs="?")
    p.set_defaults(fn=fixtures)
    p = sub.add_parser("compare", parents=[common, weeks], help="players side by side")
    p.add_argument("names", nargs="+", metavar="player")
    p.set_defaults(fn=compare)
    a = ap.parse_args(argv)

    board = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else None
    if board is None or _old(board, now):
        try:
            refresh()
        except Exception as e:                       # noqa: BLE001
            if board is None:
                raise
            print(f"update failed: {e}", file=sys.stderr)
        board = json.load(open(path, encoding="utf-8"))
    stale, m = _old(board, now), board["meta"]
    if not m["gws"] and a.fn is not status:
        sys.exit("No gameweek left this season.")
    answer, text = a.fn(board, a, now)
    if a.json:
        print(json.dumps({"schema": m["schema"], "gw": m["gw_next"], "deadline": m["deadline"], "built_at": m["built_at"], "stale": stale, **answer}))
    else:
        print(text + (f"\nThis data is old, from {_local(m['built_at'])}, and could not be updated." if stale else ""))
