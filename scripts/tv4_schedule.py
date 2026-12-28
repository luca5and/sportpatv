"""TV4 Plays sporttablå (samma fråga som tv4play.se/kanaler/tablå använder).

Används av TV-kontrollen för att se vilka matcher TV4 Play visar, t.ex. Liga
Portugal och Serie A. Skriver ut JSON-lista med start (UTC), liga och titel.

    python3 scripts/tv4_schedule.py 2026-12-28 8

Frågan i tv4_sportepg.graphql är hämtad ur tv4play.se:s egen kod. Om TV4
svarar CLIENT_IS_DEPRECATED: höj CLIENT_VERSION till versionen i sajtens
JavaScript ("name":"web","version":"…")."""
import datetime
import json
import pathlib
import sys
import urllib.request

URL = "https://nordic-gateway.tv4.a2d.tv/graphql"
CLIENT_VERSION = "5.5.0"
QUERY = (pathlib.Path(__file__).parent / "tv4_sportepg.graphql").read_text()


def fetch(start, end):
    body = {"operationName": "SportEpg", "query": QUERY, "variables": {"input": {
        "from": int(start.timestamp() * 1000), "to": int(end.timestamp() * 1000),
        "types": ["SPORT_EVENT", "EXTERNAL_SPORT_EVENT"]}}}
    req = urllib.request.Request(URL, json.dumps(body).encode(), {
        "Content-Type": "application/json", "client-name": "tv4-web",
        "client-version": CLIENT_VERSION})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    if data.get("errors"):
        raise SystemExit(f"TV4: {data['errors']}")
    return data["data"]["tableau"]


def schedule(first_day, days):
    start = datetime.datetime.fromisoformat(first_day).replace(tzinfo=datetime.timezone.utc)
    stop = start + datetime.timedelta(days=days)
    events = {}
    while start < stop:
        end = min(start + datetime.timedelta(days=4), stop)  # TV4 tillåter < 5 dagar per fråga
        for item in fetch(start, end):
            c = item.get("content") or {}
            when = (c.get("playableFrom") or {}).get("isoString")
            events[c.get("id")] = {"start": when, "league": c.get("league"), "title": c.get("title")}
        start = end
    return sorted(events.values(), key=lambda e: str(e["start"]))


if __name__ == "__main__":
    day = sys.argv[1] if len(sys.argv) > 1 else datetime.date.today().isoformat()
    print(json.dumps(schedule(day, int(sys.argv[2]) if len(sys.argv) > 2 else 7), ensure_ascii=False, indent=1))
