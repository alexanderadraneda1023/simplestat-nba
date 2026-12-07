"""Proxies live NBA scoreboard and boxscore data with a short cache."""
import json, re, time, urllib.request, urllib.error

BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
TTL = 10
_cache = {}

# Normalize ESPN abbreviations to standard 3-letter NBA tricodes used in index.html
TRI_MAP = {
    "GS": "GSW",
    "NY": "NYK",
    "NO": "NOP",
    "SA": "SAS",
    "UTAH": "UTA",
    "WSH": "WAS",
}


def _norm_tri(abbr):
    a = (abbr or "").upper()
    return TRI_MAP.get(a, a)


def _fetch(url):
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < TTL:
        return hit[1]
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.loads(r.read())
    _cache[url] = (time.time(), data)
    return data


def _resp(code, body):
    return {"statusCode": code, "headers": {"Content-Type": "application/json"}, "body": json.dumps(body)}


def _state_code(state_str):
    return {"pre": 1, "in": 2, "post": 3}.get(state_str, 1)


def _team_line(comp):
    t = comp.get("team", {})
    recs = comp.get("records") or []
    rec = next((r.get("summary") for r in recs if r.get("type") == "total"), recs[0].get("summary", "0-0") if recs else "0-0")
    score_raw = comp.get("score")
    score = int(score_raw) if str(score_raw).isdigit() else 0
    return {
        "tri": _norm_tri(t.get("abbreviation")),
        "name": t.get("shortDisplayName", t.get("name", "")),
        "city": t.get("location", ""),
        "score": score,
        "record": rec,
    }


def _scoreboard_payload():
    data = _fetch(f"{BASE}/scoreboard")
    events = data.get("events", [])
    day_date = (data.get("day") or {}).get("date", "")
    games = []
    for ev in events:
        comp = (ev.get("competitions") or [{}])[0]
        competitors = comp.get("competitors") or []
        away_c = next((c for c in competitors if c.get("homeAway") == "away"), {})
        home_c = next((c for c in competitors if c.get("homeAway") == "home"), {})
        st = (comp.get("status") or {}).get("type") or {}
        games.append({
            "id": str(ev.get("id", "")),
            "status": st.get("shortDetail") or st.get("detail") or "Scheduled",
            "state": _state_code(st.get("state")),
            "period": (comp.get("status") or {}).get("period", 0),
            "clock": (comp.get("status") or {}).get("displayClock", ""),
            "away": _team_line(away_c),
            "home": _team_line(home_c),
        })
    return {"date": day_date, "games": games}


def _int_stat(val):
    try:
        return int(float(val))
    except (ValueError, TypeError):
        return 0


def _parse_made_att(val):
    parts = str(val or "0-0").split("-")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        return int(parts[0]), int(parts[1])
    return 0, 0


def _parse_team_box(team_entry, score):
    t = team_entry.get("team", {})
    tri = _norm_tri(t.get("abbreviation"))
    name = t.get("shortDisplayName", t.get("name", ""))
    stat_blocks = team_entry.get("statistics") or []
    players = []
    totals = {"pts": 0, "reb": 0, "ast": 0, "stl": 0, "blk": 0, "tov": 0, "fgm": 0, "fga": 0, "tpm": 0, "tpa": 0}

    if stat_blocks:
        block = stat_blocks[0]
        labels = [n.upper() for n in block.get("names", [])]
        idx = {label: i for i, label in enumerate(labels)}

        for row in block.get("athletes", []):
            if row.get("didNotPlay"):
                continue
            stats = row.get("stats") or []
            if not stats:
                continue

            def get_s(key, default="0"):
                i = idx.get(key)
                return stats[i] if i is not None and i < len(stats) else default

            pts = _int_stat(get_s("PTS"))
            reb = _int_stat(get_s("REB"))
            ast = _int_stat(get_s("AST"))
            stl = _int_stat(get_s("STL"))
            blk = _int_stat(get_s("BLK"))
            tov = _int_stat(get_s("TO"))
            fg_str = get_s("FG", "0-0")
            tp_str = get_s("3PT", "0-0")
            fgm, fga = _parse_made_att(fg_str)
            tpm, tpa = _parse_made_att(tp_str)

            totals["pts"] += pts
            totals["reb"] += reb
            totals["ast"] += ast
            totals["stl"] += stl
            totals["blk"] += blk
            totals["tov"] += tov
            totals["fgm"] += fgm
            totals["fga"] += fga
            totals["tpm"] += tpm
            totals["tpa"] += tpa

            players.append({
                "name": (row.get("athlete") or {}).get("displayName", "Player"),
                "min": get_s("MIN", "0"),
                "pts": pts,
                "reb": reb,
                "ast": ast,
                "stl": stl,
                "blk": blk,
                "fg": fg_str,
                "tp": tp_str,
            })

    players.sort(key=lambda x: -x["pts"])
    totals["fg"] = f'{totals["fgm"]}-{totals["fga"]}'
    totals["tp"] = f'{totals["tpm"]}-{totals["tpa"]}'
    return {"tri": tri, "name": name, "score": score, "players": players, "totals": totals}


def _boxscore_payload(gid):
    data = _fetch(f"{BASE}/summary?event={gid}")
    comp = ((data.get("header") or {}).get("competitions") or [{}])[0]
    competitors = comp.get("competitors") or []
    st = (comp.get("status") or {}).get("type") or {}

    scores_by_tri = {}
    away_tri, home_tri = "", ""
    for c in competitors:
        tri = _norm_tri((c.get("team") or {}).get("abbreviation"))
        sc = int(c.get("score")) if str(c.get("score")).isdigit() else 0
        scores_by_tri[tri] = sc
        if c.get("homeAway") == "away":
            away_tri = tri
        elif c.get("homeAway") == "home":
            home_tri = tri

    box_players = (data.get("boxscore") or {}).get("players") or []
    parsed_by_tri = {}
    for entry in box_players:
        tri = _norm_tri((entry.get("team") or {}).get("abbreviation"))
        parsed_by_tri[tri] = _parse_team_box(entry, scores_by_tri.get(tri, 0))

    away_box = parsed_by_tri.get(away_tri, {"tri": away_tri, "name": "", "score": scores_by_tri.get(away_tri, 0), "players": [], "totals": {}})
    home_box = parsed_by_tri.get(home_tri, {"tri": home_tri, "name": "", "score": scores_by_tri.get(home_tri, 0), "players": [], "totals": {}})

    return {
        "id": gid,
        "status": st.get("shortDetail") or st.get("detail") or "Scheduled",
        "state": _state_code(st.get("state")),
        "away": away_box,
        "home": home_box,
    }

def _num(val):
    try:
        return int(str(val).split("-")[0])
    except Exception:
        return 0

def _pct(make_att):
    try:
        m, a = [int(x) for x in str(make_att).split("-")]
        return f"{round((m / a) * 100)}%" if a else None
    except Exception:
        return None

def build_final_summary(away, home):
    a_pts, h_pts = _num(away.get("score")), _num(home.get("score"))
    win, lose = (home, away) if h_pts >= a_pts else (away, home)
    margin = abs(h_pts - a_pts)

    w_players = sorted(win.get("players") or [], key=lambda p: _num(p.get("pts")), reverse=True)
    l_players = sorted(lose.get("players") or [], key=lambda p: _num(p.get("pts")), reverse=True)

    s1 = f"{win['tri']} defeated {lose['tri']} {max(a_pts, h_pts)}-{min(a_pts, h_pts)} in a {margin}-point game."

    parts = []
    if w_players:
        w1 = w_players[0]
        fg1 = f" ({_pct(w1.get('fg'))} FG)" if _pct(w1.get("fg")) else ""
        parts.append(f"{w1['name']} led {win['tri']} with {w1['pts']} PTS, {w1['reb']} REB, and {w1['ast']} AST{fg1}.")
    if len(w_players) > 1 and _num(w_players[1].get("pts")) >= 10:
        w2 = w_players[1]
        parts.append(f"{w2['name']} added {w2['pts']} PTS and {w2['reb']} REB to back up the effort.")

    if l_players:
        l1 = l_players[0]
        tp1 = f" with {l1['tp']} from deep" if _num(l1.get("tp")) >= 3 else ""
        parts.append(f"For {lose['tri']}, {l1['name']} finished with {l1['pts']} PTS, {l1['reb']} REB, and {l1['ast']} AST{tp1}.")

    w_reb = sum(_num(p.get("reb")) for p in w_players)
    l_reb = sum(_num(p.get("reb")) for p in l_players)
    if w_reb or l_reb:
        leader_reb = win["tri"] if w_reb >= l_reb else lose["tri"]
        parts.append(f"{leader_reb} held the edge on the glass ({max(w_reb, l_reb)}-{min(w_reb, l_reb)} recorded rebounds).")

    pace = "a tight finish down the stretch." if margin <= 5 else ("a steady separation." if margin <= 14 else "a wide scoring margin.")
    parts.append(f"Overall, it shaped up as {pace}")
    return " ".join([s1] + parts)
    
def handler(event, _ctx):
    route = event.get("rawPath", "")
    try:
        if route.endswith("/scoreboard"):
            return _resp(200, _scoreboard_payload())

        team_match = re.search(r"/team/([A-Za-z]{2,4})/?$", route)
        if team_match:
            tri = _norm_tri(team_match.group(1))
            sb_data = _scoreboard_payload()
            game = next(
                (g for g in sb_data["games"] if g["away"]["tri"] == tri or g["home"]["tri"] == tri),
                None,
            )
            if not game:
                return _resp(200, {"date": sb_data["date"], "team": tri, "playingToday": False, "game": None, "teamStats": None, "opponentStats": None})

            box = None
            if game["state"] != 1:
                try:
                    box = _boxscore_payload(game["id"])
                except urllib.error.HTTPError:
                    box = None

            is_away = game["away"]["tri"] == tri
            team_stats = (box["away"] if is_away else box["home"]) if box else None
            opp_stats = (box["home"] if is_away else box["away"]) if box else None
            return _resp(200, {
                "date": sb_data["date"],
                "team": tri,
                "playingToday": True,
                "game": game,
                "teamStats": team_stats,
                "opponentStats": opp_stats,
            })

        gid = (event.get("pathParameters") or {}).get("gameId", "")
        if not gid:
            box_match = re.search(r"/boxscore/(\d{7,12})/?$", route)
            if box_match:
                gid = box_match.group(1)
        if not re.fullmatch(r"\d{7,12}", gid):
            return _resp(400, {"error": "Invalid game id"})
        payload = _boxscore_payload(gid)
        payload["summary"] = build_final_summary(payload["away"], payload["home"]) if payload.get("state") == 3 else ""
        return _resp(200, payload)
    except urllib.error.HTTPError as e:
        return _resp(404 if e.code in (403, 404) else 502, {"error": "Data not available yet for this game"})
    except Exception:
        return _resp(502, {"error": "Upstream data source failed"})