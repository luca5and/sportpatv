"""Slår ihop matcher, svenska spelare och TV-rättigheter till sidans data.

Läser data/*.json och data/generated/*.json, skriver docs/data/swedes-on-tv.json.
"""
import datetime as dt
import json
import re
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = ROOT / "docs" / "data" / "swedes-on-tv.json"

# Ord som skiljer sig mellan källorna men inte säger något om vilket lag det är.
NOISE = {
    "fc", "afc", "cf", "sc", "ac", "as", "ss", "ssc", "sv", "fk", "if", "bk", "sk",
    "club", "de", "calcio", "football", "futbol", "fútbol", "1", "cd", "ud", "rc", "ca",
    "the", "and", "hove", "albion",
}


def normalize(name):
    """'FC Bayern München' -> 'bayern munchen', 'Arsenal F.C.' -> 'arsenal'."""
    if not name:
        return ""
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = s.replace(".", "")  # 'f.c.' -> 'fc'
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(t for t in s.split() if t not in NOISE)


def load(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def team_keys(team, aliases):
    keys = {normalize(team.get("name")), normalize(team.get("shortName"))}
    keys.update(normalize(a) for a in aliases.get(team.get("name"), []))
    keys.discard("")
    return keys


def build_club_index(players, manual):
    """normaliserat klubbnamn -> lista av spelare."""
    removed = set(manual.get("remove", []))
    index = {}
    for p in players:
        if p["name"] in removed:
            continue
        for n in {normalize(c) for c in p["club_names"]}:
            if n:
                index.setdefault(n, []).append(p)
    return index


def person_key(name):
    s = unicodedata.normalize("NFKD", (name or "").replace("-", " "))
    return " ".join("".join(c for c in s if not unicodedata.combining(c)).lower().split())


def profile_url(name, team, people, players_by_id, aliases):
    """Wikipedia-länk när namnet bara kan vara en person: ett unikt namn, eller
    flera med samma namn där exakt en spelar i det här laget enligt Wikidata."""
    candidates = people.get(person_key(name), [])
    if len(candidates) > 1:
        keys = team_keys(team, aliases)
        candidates = [c for c in candidates
                      if keys & {normalize(n) for n in players_by_id.get(c["id"], {}).get("club_names", [])}]
    return candidates[0]["url"] if len(candidates) == 1 else None


def swedes_in(team, index, manual, aliases, squads=None):
    """Finns lagets aktuella trupp (football-data.org) används den: spelare med
    svensk nationalitet, plus svenskar enligt Wikidata som faktiskt står i
    truppen (fångar dubbla medborgarskap). Annars Wikidata-matchning på namn."""
    label = team.get("shortName") or team.get("name")
    removed = set(manual.get("remove", []))
    found = {}
    squad = (squads or {}).get(str(team.get("id")), {}).get("players") or []
    wikidata = {p["name"] for key in team_keys(team, aliases) for p in index.get(key, [])}
    if squad:
        wikidata_keys = {person_key(n) for n in wikidata}
        for p in squad:
            if p.get("nationality") == "Sweden" or person_key(p["name"]) in wikidata_keys:
                found[p["name"]] = {"name": p["name"], "team": label}
    else:
        for name in wikidata:
            found[name] = {"name": name, "team": label}
    for extra in manual.get("add", []):
        if extra.get("team") in (team.get("name"), team.get("shortName")):
            found[extra["name"]] = {"name": extra["name"], "team": label}
    return sorted((v for k, v in found.items() if k not in removed), key=lambda s: s["name"])


def tv_status(match_id, competition_code, rights, confirmations, round_count=0, start=None):
    """Status per match:
    confirmed = matchen är kontrollerad, eller hela turneringen sänds hos en tjänst
    likely    = slutsats från omgången (Premier League: omgångens Prime-match är en annan)
    none      = turneringen visar utvalda matcher och omgångens urval är känt utan den här
    unknown   = vi vet inte. Vi gissar aldrig.

    round_count = antal bekräftade matcher i samma omgång hos omgångsundantaget
    (split) eller hos tjänsten med utvalda matcher (selected).

    En bekräftelse med single_source (bara en källa) blir likely. En delad liga
    med default och exceptions_known_until (NHL: Disney+ har publicerat sina
    exklusiva matcher t.o.m. ett datum) blir likely för default fram till dess."""
    conf = confirmations.get(match_id)
    if conf:
        if not conf.get("service"):
            return {"status": "none", "service": None, "channel": None, "source": conf.get("source"),
                    "note": "Sänds inte i Sverige"}
        status = "likely" if conf.get("single_source") else "confirmed"
        note = "Troligt – en källa, ej dubbelkontrollerat" if status == "likely" else None
        return {"status": status, "service": conf.get("service"), "channel": conf.get("channel"),
                "source": conf.get("source"), "note": note}
    r = rights.get(competition_code) or {}
    services = r.get("services") or []
    coverage = r.get("coverage")
    if coverage == "all" and len(services) == 1:
        return {"status": "confirmed", "service": services[0], "channel": None,
                "source": r.get("source"), "note": "Alla matcher i turneringen sänds här"}
    known_until = r.get("exceptions_known_until")
    if coverage == "split" and r.get("default") and known_until and start and start[:10] <= known_until:
        return {"status": "likely", "service": r["default"], "channel": None, "source": r.get("source"),
                "note": None}
    if coverage == "split" and r.get("default") and round_count >= 1:
        return {"status": "likely", "service": r["default"], "channel": None, "source": r.get("source"),
                "note": None}
    if coverage == "selected" and r.get("per_round") and round_count >= r["per_round"]:
        return {"status": "none", "service": None, "channel": None, "source": None,
                "note": f'Inte bland omgångens {r["per_round"]} matcher på {services[0]}'}
    label = None
    if coverage == "selected" and services and r.get("per_round"):
        note = f'{services[0]} visar {r["per_round"]} utvalda matcher per omgång'
    elif len(services) > 1:
        # Delad liga utan känd fördelning: visa tjänsterna på märket, fortfarande grått
        label, note = " eller ".join(services), "Kolla närmare matchen"
    else:
        note = ("Troligen " + " eller ".join(services)) if services else None
    return {"status": "unknown", "service": None, "channel": None, "source": None, "note": note, "label": label}


def round_counts(matches, rights, confirmations):
    """{(turnering, omgång): antal bekräftade omgångsmatcher} för delade ligor
    (räknar undantagstjänsten) och ligor med utvalda matcher (räknar tjänsten).

    Turnering och omgång tas från matchdatan, eller från bekräftelsen själv
    (fälten competition och matchday). Det senare behövs när den bekräftade
    matchen redan är spelad och inte längre finns i matchdatan, men resten av
    omgången återstår."""
    where = {m["id"]: (m["competition"]["code"], m.get("matchday")) for m in matches}
    counts = {}
    for match_id, conf in confirmations.items():
        if conf.get("single_source"):
            continue  # en enda källa räcker inte för slutsatser om resten av omgången
        code, matchday = where.get(match_id, (conf.get("competition"), conf.get("matchday")))
        if not code or not matchday:
            continue
        r = rights.get(code) or {}
        if r.get("coverage") == "split":
            counted = conf.get("service") == r.get("per_round_exception")
        elif r.get("coverage") == "selected":
            counted = conf.get("service") in (r.get("services") or [])
        else:
            counted = False
        if counted:
            counts[(code, matchday)] = counts.get((code, matchday), 0) + 1
    return counts


NHL_FINISHED = {"OFF", "FINAL"}
NHL_TYPES = {1: "NHL försäsong", 2: "NHL", 3: "NHL slutspel"}


def score_text(score):
    """{"home": 2, "away": 1, "period": "OT"} -> "2–1 efter förlängning"."""
    if not score:
        return None
    extra = {"OT": " efter förlängning", "SO": " efter straffar"}.get(score.get("period"), "")
    return f'{score["home"]}–{score["away"]}{extra}'


def nhl_events(nhl, rights, confirmations, people, removed=(), results=None):
    """Ishockey: NHL-matcher där minst ett lag har en svensk i truppen.

    Färdiga matcher med resultat läggs i results (om listan skickas med)."""
    events = []
    rosters = nhl.get("rosters") or {  # äldre format: bara namn på svenskfödda
        team: [{"name": n, "country": "SWE"} for n in names] for team, names in nhl.get("swedes", {}).items()}
    for g in nhl.get("games", []):
        finished = g.get("state") in NHL_FINISHED
        if finished and (results is None or not g.get("score")):
            continue
        swedes = []
        for side in ("home", "away"):
            t = g[side]
            for p in rosters.get(t["abbrev"], []):
                name = p["name"]
                base = name.split(" #")[0]
                candidates = people.get(person_key(base), [])
                # Född utomlands räknas bara om en svensk ishockeyspelare i Wikidata
                # har samma namn och födelsedag (Nylander ja, finländske Aho nej).
                swedish_abroad = any("ishockey" in c.get("sports", []) and c.get("born") and c["born"] == p.get("born")
                                     for c in candidates)
                if base in removed or (p.get("country") != "SWE" and not swedish_abroad):
                    continue
                url = candidates[0]["url"] if len(candidates) == 1 else None
                swede = {"name": name, "team": t.get("short") or t["name"], "url": url}
                if finished and p.get("id") is not None:
                    box = (nhl.get("boxscores") or {}).get(g["id"])
                    if box is not None:  # None = statistiken saknas; {} i box = spelade inte
                        swede["stats"] = box.get(str(p["id"]), {"kind": "dnp"})
                swedes.append(swede)
        if not swedes:
            continue
        eid = "nhl-" + g["id"]
        if finished:
            results.append({"id": eid, "sport": "Ishockey", "competition": NHL_TYPES.get(g.get("type"), "NHL"),
                            "start": g["start"], "title": f'{g["home"]["name"]} – {g["away"]["name"]}',
                            "score": score_text(g["score"]), "swedes": swedes})
            continue
        events.append({
            "id": eid,
            "sport": "Ishockey",
            "competition": NHL_TYPES.get(g.get("type"), "NHL"),
            "start": g["start"],
            "title": f'{g["home"]["name"]} – {g["away"]["name"]}',
            "swedes": swedes,
            "tv": tv_status(eid, "NHL", rights, confirmations, start=g["start"]),
        })
    return events


def build(now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    matches = (load(DATA / "generated" / "matches.json", {}) or {}).get("matches", [])
    swedes_data = load(DATA / "generated" / "swedes.json", {}) or {}
    players = swedes_data.get("players", [])
    people = {}
    for name, entries in swedes_data.get("people", {}).items():  # nyckla om med dagens normalisering
        merged = people.setdefault(person_key(name), [])
        merged.extend(e for e in entries if e not in merged)
    players_by_id = {p["id"]: p for p in players if "id" in p}
    rights = load(DATA / "broadcasters.json", {}).get("competitions", {})
    confirmations = load(DATA / "confirmations.json", {}).get("matches", {})
    manual = load(DATA / "players_manual.json", {})
    aliases = {k: v for k, v in manual.get("club_aliases", {}).items() if not k.startswith("_")}
    manual_events = load(DATA / "manual_events.json", {}).get("events", [])
    squads = (load(DATA / "generated" / "squads.json", {}) or {}).get("teams", {})

    index = build_club_index(players, manual)
    counts = round_counts(matches, rights, confirmations)
    events, results = [], []
    for m in matches:
        finished = m.get("status") == "FINISHED" and m.get("score")
        if m.get("status") in ("FINISHED", "CANCELLED", "POSTPONED", "AWARDED") and not finished:
            continue
        swedes = []
        for team in (m["home"], m["away"]):
            for swede in swedes_in(team, index, manual, aliases, squads):
                swede["url"] = profile_url(swede["name"], team, people, players_by_id, aliases)
                swedes.append(swede)
        if not swedes:
            continue
        title = f'{m["home"].get("shortName") or m["home"]["name"]} – {m["away"].get("shortName") or m["away"]["name"]}'
        competition = rights.get(m["competition"]["code"], {}).get("name") or m["competition"]["name"]
        if finished:
            results.append({"id": m["id"], "sport": "Fotboll", "competition": competition, "start": m["start"],
                            "title": title, "score": score_text(m["score"]), "swedes": swedes})
            continue
        events.append({
            "id": m["id"],
            "sport": "Fotboll",
            "competition": competition,
            "start": m["start"],
            "title": title,
            "swedes": swedes,
            "tv": tv_status(m["id"], m["competition"]["code"], rights, confirmations,
                            counts.get((m["competition"]["code"], m.get("matchday")), 0)),
        })

    events += nhl_events(load(DATA / "generated" / "nhl.json", {}) or {}, rights, confirmations, people,
                         set(manual.get("remove", [])), results)

    for e in manual_events:
        e = dict(e)
        conf = confirmations.get(e["id"])
        if conf:
            e["tv"] = tv_status(e["id"], None, {}, confirmations)
        e.setdefault("tv", {"status": "unknown", "service": None, "channel": None, "source": None, "note": None})
        events.append(e)

    cutoff = now - dt.timedelta(hours=3)  # visa pågående matcher en stund till
    events = [e for e in events if dt.datetime.fromisoformat(e["start"].replace("Z", "+00:00")) >= cutoff]
    events.sort(key=lambda e: (e["start"], e["title"]))
    results.sort(key=lambda e: (e["start"], e["title"]))
    return {"generated": now.isoformat(timespec="minutes"), "events": events, "results": results}


def main():
    result = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n")
    print(f'{len(result["events"])} händelser med svenskar')


if __name__ == "__main__":
    main()
