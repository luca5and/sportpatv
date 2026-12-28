"""Viaplays egen sporttablå (content.viaplay.se), per dag.

    python3 scripts/viaplay_schedule.py nhl 2026-12-29 5
    python3 scripts/viaplay_schedule.py pl-gap 2026-12-29 6

nhl: alla NHL-sändningar på Viaplay, som JSON.
pl-gap: för varje Premier League-omgång i perioden (enligt
data/generated/matches.json) de matcher som INTE finns i Viaplays tablå.
Viaplay visar alla PL-matcher i Sverige utom Prime Videos 38. Saknas exakt en
match i en omgång som tablån täcker helt pekar luckan på omgångens Prime-match;
den räknas som bekräftad först när även en TV-guide anger Prime Video för den."""
import datetime
import json
import pathlib
import re
import sys
import unicodedata
import urllib.request

BASE = "https://content.viaplay.se/pcdash-se/sport"
PATHS = {"nhl": "ishockey/nhl", "pl": "fotboll/premier-league"}
ROOT = pathlib.Path(__file__).resolve().parent.parent


def _walk(o, out):
    if isinstance(o, dict):
        c = o.get("content") or {}
        ep = o.get("epg") or {}
        title = c.get("title") or ""
        if ep.get("start") and " - " in title:
            title = re.sub(r"\s*\((ENG|SE)\)", "", title)
            title = re.sub(r"^.*?: ", "", title)  # "PL-studion: ", "Viaplay NHL-måndag: "
            out.add((ep["start"][:16], title))
        for v in o.values():
            _walk(v, out)
    elif isinstance(o, list):
        for v in o:
            _walk(v, out)


def schedule(league, first_day, days):
    out = set()
    day = datetime.date.fromisoformat(first_day)
    for i in range(days):
        d = day + datetime.timedelta(days=i)
        url = f"{BASE}/{PATHS[league]}/schedule?date={d.isoformat()}"
        with urllib.request.urlopen(url, timeout=30) as r:
            _walk(json.load(r), out)
    return [{"start": s, "title": t} for s, t in sorted(out)]


def norm(s):
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = s.replace("new york", "ny").replace(".", "")
    s = re.sub(r"\b(fc|afc|cf)\b", "", s)
    return " ".join(s.split())


ALIASES = {"man united": "manchester united", "man city": "manchester city", "nottingham forest": "nottingham",
           "spurs": "tottenham", "wolves": "wolverhampton"}


def same_team(viaplay_name, full_name):
    v = norm(viaplay_name)
    v = ALIASES.get(v, v)
    f = norm(full_name)
    return f.startswith(v) or v.split()[0] == f.split()[0] and v.split()[-1] in f


def pl_gaps(first_day, days):
    listed = schedule("pl", first_day, days)
    start = datetime.date.fromisoformat(first_day)
    stop = start + datetime.timedelta(days=days)
    matches = json.load(open(ROOT / "data/generated/matches.json"))["matches"]
    rounds = {}
    for m in matches:
        if m["competition"]["code"] == "PL":
            rounds.setdefault(m["matchday"], []).append(m)
    result = []
    for md, ms in sorted(rounds.items()):
        days_in = {m["start"][:10] for m in ms}
        if not any(start.isoformat() <= d < stop.isoformat() for d in days_in):
            continue
        covered = all(start.isoformat() <= d < stop.isoformat() for d in days_in)
        missing = []
        for m in ms:
            on = any(same_team(t.split(" - ")[0], m["home"]["name"]) and same_team(t.split(" - ")[1], m["away"]["name"])
                     for t in (x["title"] for x in listed))
            if not on:
                missing.append({"id": m["id"], "start": m["start"], "title": f'{m["home"]["name"]} – {m["away"]["name"]}'})
        result.append({"matchday": md, "matches": len(ms), "whole_round_in_period": covered, "not_on_viaplay": missing})
    return result


if __name__ == "__main__":
    what, day, n = sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 5
    data = pl_gaps(day, n) if what == "pl-gap" else schedule(what, day, n)
    print(json.dumps(data, ensure_ascii=False, indent=1))
