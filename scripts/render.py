"""Skriver de statiska sidorna som Google kan läsa direkt.

Läser docs/data/swedes-on-tv.json (från build.py) och skriver:
- docs/index.html: startsidan med dagens matcher redan i HTML:en
- docs/spelare/<namn>/: en sida per svensk spelare
- docs/lag/<namn>/: en sida per lag med svenskar
- docs/liga/<namn>/: en sida per liga – vem som visar den i Sverige och veckans matcher
- docs/helgen/: "Svenskar på TV i helgen" – fredag till söndag, uppdateras varje natt
- docs/spelare/<namn>/kalender.ics och docs/lag/<namn>/kalender.ics: kalender att
  prenumerera på (iCal) med spelarens/lagets matcher, kanal och resultat
- docs/match/<lag-lag-dag-mån>/: en sida per match med svenskar – kanal, tid, svenskarna
  och efter matchen resultatet. Ligger kvar MATCH_KEEP_DAYS dagar, blir sedan en
  omdirigering till hemmalagets sida (noindex) och tas bort helt efter MATCH_STUB_DAYS.
- docs/sitemap.xml och docs/robots.txt
Sidorna finns kvar även när spelaren inte har någon match, så att adresser som
Google redan känner till inte försvinner. lastmod i sitemap ändras bara när
sidans innehåll ändras.
"""
import datetime as dt
import hashlib
import html
import json
import re
import shutil
import unicodedata
import urllib.parse
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
DATA_FILE = DOCS / "data" / "swedes-on-tv.json"
REGISTRY_FILE = ROOT / "data" / "generated" / "pages.json"
CHANGED_FILE = ROOT / "data" / "generated" / "changed-urls.txt"
TEMPLATE = ROOT / "templates" / "index.html"
SITE = json.loads((ROOT / "data" / "site.json").read_text())
TEAM_NAMES = json.loads((ROOT / "data" / "team_names.json").read_text())["names"]
RIGHTS = json.loads((ROOT / "data" / "broadcasters.json").read_text()).get("competitions", {})

TZ = ZoneInfo("Europe/Stockholm")
NIGHT_END = 6       # matcher före 06:00 hör till kvällen innan
MATCH_KEEP_DAYS = 30   # matchsidan finns kvar så här länge efter matchen
MATCH_STUB_DAYS = 180  # därefter en omdirigering till laget, sedan bort
WEEKDAYS = ["mån", "tis", "ons", "tors", "fre", "lör", "sön"]
MONTHS = ["jan", "feb", "mars", "apr", "maj", "juni", "juli", "aug", "sep", "okt", "nov", "dec"]
TV_TEXT = {"none": "Sänds inte i Sverige", "unknown": "Ej bekräftat"}

esc = html.escape


def local(iso):
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(TZ)


def event_day(iso):
    return (local(iso) - dt.timedelta(hours=NIGHT_END)).date()


def fmt_day(d):
    return f"{WEEKDAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}"


def fmt_when(iso):
    t = local(iso)
    night = " (natt)" if t.hour < NIGHT_END else ""
    return f"{fmt_day(event_day(iso))} kl {t:%H:%M}{night}"


def slugify(text):
    s = unicodedata.normalize("NFKD", text.replace("ø", "o").replace("æ", "ae").replace("ß", "ss"))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def tv_text(tv):
    if tv["status"] in ("confirmed", "likely"):
        label = f'{tv["service"]} · {tv["channel"]}' if tv.get("channel") else tv["service"]
        return label + ("" if tv["status"] == "confirmed" else " (bör sändas)")
    if tv.get("label"):
        return f'{tv["label"]} (ej bekräftat)'
    return TV_TEXT.get(tv["status"], "Ej bekräftat")


def teams_of(event):
    return event["title"].split(" – ", 1)


def wiki_name(name, url):
    """Wikipedias stavning när den bara skiljer sig i å/ä/ö och accenter.

    NHL:s data saknar svenska tecken (Adam Edstrom), men folk söker på Adam Edström."""
    if not url or "/wiki/" not in url:
        return name
    title = urllib.parse.unquote(url.rsplit("/wiki/", 1)[1]).replace("_", " ")
    title = re.sub(r"\s*\([^)]*\)$", "", title).strip()
    return title if title and slugify(title) == slugify(name) else name


def rights_sentence(competition):
    """En mening om vem som visar turneringen i Sverige, från data/broadcasters.json."""
    r = next((v for v in RIGHTS.values() if isinstance(v, dict) and v.get("name") == competition), None)
    if not r or not r.get("services"):
        return f"Vi har inte hittat någon svensk kanal som visar {competition}."
    services = r["services"]
    if r.get("coverage") == "all":
        return f"{competition} visas på {' och '.join(services)} i Sverige."
    if r.get("coverage") == "split" and r.get("per_round_exception"):
        return (f"{competition} visas på {r['default']} i Sverige, utom en match per omgång "
                f"som bara går på {r['per_round_exception']}.")
    if r.get("coverage") == "split":
        other = [x for x in services if x != r.get("default")]
        return (f"{competition} visas på {r.get('default') or services[0]} i Sverige, "
                f"men vissa matcher går bara på {' och '.join(other)}.")
    if r.get("coverage") == "selected" and r.get("per_round"):
        return f"{services[0]} visar {r['per_round']} utvalda matcher per omgång i {competition}."
    return f"{competition} visas delvis på {' och '.join(services)} i Sverige."


def league_slug(competition):
    return slugify(competition)


def league_links(competitions, prefix):
    known = {v.get("name") for v in RIGHTS.values() if isinstance(v, dict)}
    return [f'<a href="{prefix}liga/{league_slug(c)}/">{esc(c)} på TV</a>' for c in competitions if c in known]


def where_to_watch(subject, competitions, extra=""):
    """Text som alltid finns på sidan, även när det inte är någon match i veckan."""
    sentences = [rights_sentence(c) for c in competitions]
    if not sentences:
        return ""
    return (f'<section class="watch"><h2>Var kan man se {esc(subject)} på TV?</h2>'
            f'<p>{esc(extra)}{esc(" ".join(sentences))} '
            f'Tiderna här är svensk tid och kanalen kontrolleras mot flera källor. '
            f'Står det "Ej bekräftat" vet vi inte säkert än.</p></section>')


# --- adresser -------------------------------------------------------------

def assign_pages(events, registry, today):
    """Ger varje spelare och lag en stabil adress och sparar dem i registret."""
    players, teams = registry.setdefault("players", {}), registry.setdefault("teams", {})

    def claim(table, key, base, extra):
        for slug, entry in table.items():
            if entry["key"] == key:
                return slug
        slug = base
        if slug in table:
            slug = f"{base}-{slugify(extra)}"
        n = 2
        while slug in table:
            slug, n = f"{base}-{n}", n + 1
        table[slug] = {"key": key}
        return slug

    for e in events:
        e["teams"] = []
        for name in teams_of(e):
            slug = claim(teams, f'{e["sport"]}|{name}', slugify(name), e["sport"])
            teams[slug].update({"name": name, "sport": e["sport"], "last_seen": today})
            add_competition(teams[slug], e["competition"])
            e["teams"].append({"name": name, "page": f"lag/{slug}/"})
        for s in e["swedes"]:
            s["name"] = wiki_name(s["name"], s.get("url"))
            key = s.get("url") or f'{s["name"]}|{s["team"]}'
            slug = claim(players, key, slugify(s["name"]), s["team"])
            players[slug].update({"name": s["name"], "team": s["team"], "sport": e["sport"],
                                  "wiki": s.get("url"), "last_seen": today})
            add_competition(players[slug], e["competition"])
            full = next((t for t in e["teams"] if s["team"] and s["team"] in t["name"]), None)
            if full:  # NHL ger bara "Predators"; spara "Nashville Predators" och lagsidan
                players[slug].update({"team_full": full["name"], "team_page": full["page"]})
            s["page"] = f"spelare/{slug}/"


def record_results(results, registry):
    """Sparar senaste resultatet per spelare och lag, så att det finns kvar när matchen
    försvunnit ur datan. Skapar inga nya sidor."""
    players, teams = registry.get("players", {}), registry.get("teams", {})
    by_player = {e["key"]: e for e in players.values()}
    by_team = {e["key"]: e for e in teams.values()}
    for r in sorted(results, key=lambda r: r["start"]):
        if not r.get("score"):
            continue
        last = {"title": r["title"], "score": r["score"], "start": r["start"], "competition": r["competition"]}
        entries = [(by_team.get(f'{r["sport"]}|{name}'), None) for name in teams_of(r)]
        entries += [(by_player.get(s.get("url") or f'{s["name"]}|{s["team"]}'), stat_line(s.get("stats")))
                    for s in r["swedes"]]
        for entry, line in entries:
            if entry is not None and entry.get("last", {}).get("start", "") <= r["start"]:
                entry["last"] = dict(last, line=line) if line else last


def last_match_text(entry):
    last = entry.get("last")
    if not last:
        return ""
    line = f' {esc(last["line"])}.' if last.get("line") else ""
    return (f'Senaste matchen: <b>{esc(last["title"])} {esc(last["score"])}</b>, '
            f'{esc(fmt_day(event_day(last["start"])))} ({esc(last["competition"])}).{line}')


def add_competition(entry, competition):
    comps = entry.setdefault("competitions", [])
    if competition not in comps:
        comps.append(competition)


# --- HTML -----------------------------------------------------------------

def stat_line(st):
    """Faktarad för en svensk efter en NHL-match, t.ex. "1 mål, 2 assist · 18:42 istid · 3 skott · +1"."""
    if not st:
        return ""
    if st.get("kind") == "dnp":
        return "Spelade inte"
    if st.get("kind") == "goalie":
        parts = []
        if st.get("saves") is not None and st.get("shotsAgainst") is not None:
            pct = f' ({st["savePctg"] * 100:.1f} %)'.replace(".", ",") if st.get("savePctg") is not None else ""
            parts.append(f'{st["saves"]} räddningar av {st["shotsAgainst"]} skott{pct}')
        if st.get("goalsAgainst") is not None:
            parts.append(f'{st["goalsAgainst"]} insläppta')
        if st.get("toi"):
            parts.append(f'{st["toi"]} speltid')
        return "Målvakt: " + " · ".join(parts)
    g, a = st.get("goals") or 0, st.get("assists") or 0
    if g or a:
        pts = [f"{g} mål" if g else "", f"{a} assist" if a else ""]
        head = ", ".join(x for x in pts if x) + (f" ({g + a} poäng)" if g and a else "")
    else:
        head = "0 poäng"
    parts = [head]
    if st.get("toi"):
        parts.append(f'{st["toi"]} istid')
    if st.get("shots") is not None:
        parts.append(f'{st["shots"]} skott')
    pm = st.get("plusMinus")
    if pm is not None:
        parts.append(f"{pm:+d}".replace("-", "−") if pm else "±0")
    return " · ".join(parts)


def stats_section(swedes, prefix):
    rows = [(s, stat_line(s.get("stats"))) for s in swedes]
    rows = [(s, line) for s, line in rows if line]
    if not rows:
        return ""
    def name(s):
        return f'<a href="{prefix}{esc(s["page"])}">{esc(s["name"])}</a>' if s.get("page") else esc(s["name"])
    items = "".join(f'<li><b>{name(s)}</b> <small>{esc(s["team"])}</small><br>{esc(line)}</li>' for s, line in rows)
    return (f'<section class="watch stats"><h2>Svenskarna i matchen</h2><ul class="statlist">{items}</ul>'
            f'<p class="src">Statistik från NHL.com.</p></section>')


def match_slug(e):
    d = event_day(e["start"])
    return f'{slugify(e["title"])}-{d.day}-{slugify(MONTHS[d.month - 1])}'


def assign_matches(events, results, registry, today):
    """Ger varje match med svenskar en stabil adress (match/<slug>/) och sparar det
    sidan behöver, så att den kan visas även när matchen lämnat datan."""
    matches = registry.setdefault("matches", {})
    by_id = {m["id"]: slug for slug, m in matches.items()}
    team_by_key = {t["key"]: slug for slug, t in registry.get("teams", {}).items()}
    player_by_key = {p["key"]: slug for slug, p in registry.get("players", {}).items()}
    for r in results:  # resultat har inte gått genom assign_pages: slå upp befintliga sidor
        if not r.get("teams"):
            r["teams"] = [{"name": n, "page": f"lag/{team_by_key[f'{r["sport"]}|{n}']}/"}
                          for n in teams_of(r) if f'{r["sport"]}|{n}' in team_by_key]
        for sw in r["swedes"]:
            key = player_by_key.get(sw.get("url") or f'{sw["name"]}|{sw["team"]}')
            if key and not sw.get("page"):
                sw["page"] = f"spelare/{key}/"
    for e in events + results:
        slug = by_id.get(e["id"])
        if slug is None:
            slug = base = match_slug(e)
            n = 2
            while slug in matches:
                slug, n = f"{base}-{n}", n + 1
            matches[slug] = {"id": e["id"]}
            by_id[e["id"]] = slug
        m = matches[slug]
        m.update({"title": e["title"], "start": e["start"], "sport": e["sport"],
                  "competition": e["competition"], "last_seen": today,
                  "swedes": [{k: v for k, v in s.items() if k in ("name", "team", "page", "stats")}
                             for s in e["swedes"]]})
        if e.get("teams"):
            m["teams"] = e["teams"]
        if e.get("tv"):
            m["tv"] = e["tv"]
        if e.get("score"):
            m["score"] = e["score"]
        e["page"] = f"match/{slug}/"


def expire_matches(registry, today):
    """Gamla matchsidor: efter MATCH_KEEP_DAYS en omdirigering, efter MATCH_STUB_DAYS bort."""
    matches = registry.get("matches", {})
    today_d = dt.date.fromisoformat(today)
    for slug, m in list(matches.items()):
        age = (today_d - event_day(m["start"])).days
        if age > MATCH_STUB_DAYS:
            shutil.rmtree(DOCS / "match" / slug, ignore_errors=True)
            del matches[slug]
        elif age > MATCH_KEEP_DAYS:
            m["expired"] = True


def render_match(slug, m, updated):
    prefix = "../../"
    target = (m.get("teams") or [{}])[0].get("page") or ""
    if m.get("expired"):
        write(DOCS / "match" / slug / "index.html",
              f'<!doctype html><html lang="sv"><head><meta charset="utf-8"><meta name="robots" content="noindex">'
              f'<meta http-equiv="refresh" content="0; url={prefix}{esc(target)}">'
              f'<link rel="canonical" href="{esc(SITE["base_url"])}/{esc(target)}"><title>{esc(m["title"])}</title></head>'
              f'<body><a href="{prefix}{esc(target)}">{esc(m["title"])}</a></body></html>\n')
        return
    when = fmt_when(m["start"])
    day = fmt_day(event_day(m["start"]))
    names = [s["name"] for s in m["swedes"]]
    swedes_html = ", ".join(f'<a href="{prefix}{esc(s["page"])}">{esc(s["name"])}</a>' if s.get("page") else esc(s["name"])
                            for s in m["swedes"])
    tv = m.get("tv") or {"status": "unknown"}
    if m.get("score"):
        scorers = [f'{s["name"]} {s["stats"]["goals"]}+{s["stats"]["assists"]}' for s in m["swedes"]
                   if (s.get("stats") or {}).get("kind") == "skater" and s["stats"].get("points")]
        lede = (f'Slutresultat: <b>{esc(m["title"])} {esc(m["score"])}</b>, {esc(day)} i {esc(m["competition"])}. '
                f'Svenskar i matchen: {swedes_html}.')
        title = f'{m["title"]} {m["score"]} – resultat och svenskarna, {day} | {SITE["name"]}'
        description = (f'{m["title"]} slutade {m["score"]} ({day}, {m["competition"]}). '
                       + (f'Svenska poäng: {", ".join(scorers)}.' if scorers else f'Svenskar: {", ".join(names)}.'))
        h1 = f'{m["title"]} {m["score"]}'
    else:
        lede = (f'{esc(m["title"])} spelas <b>{esc(when)}</b> i {esc(m["competition"])}. '
                f'TV i Sverige: <b>{esc(tv_text(tv))}</b>. Svenskar i matchen: {swedes_html}.')
        title = f'{m["title"]} på TV – kanal och tid, {day} | {SITE["name"]}'
        description = (f'{m["title"]} {when}: {tv_text(tv)}. Svenskar i matchen: {", ".join(names)}. '
                       f'Kanal och tid i svensk tid.')
        h1 = f'{m["title"]} på TV'
    event = {"title": m["title"], "start": m["start"], "sport": m["sport"], "competition": m["competition"],
             "swedes": m["swedes"], "tv": tv}
    links = [f'<a href="{prefix}{esc(t["page"])}">{esc(t["name"])} på TV</a>' for t in m.get("teams", [])]
    links += league_links([m["competition"]], prefix)
    write(DOCS / "match" / slug / "index.html", page_html(
        title=title, description=description, path=f"match/{slug}/", h1=h1, lede=lede,
        events=[] if m.get("score") else [event], links=" · ".join(links), updated=updated,
        list_html="" if m.get("score") else None,
        watch=(stats_section(m["swedes"], prefix) if m.get("score") else "")
        + where_to_watch(m["title"], [m["competition"]])))


def event_html(e, prefix="", show_day=False):
    tv = e["tv"]
    cls = tv["status"] if tv["status"] in ("confirmed", "likely", "none") else "unknown"
    label = tv.get("label") or TV_TEXT.get(tv["status"]) or (f'{tv["service"]} · {tv["channel"]}' if tv.get("channel") else tv["service"])
    note = tv.get("note") if tv["status"] != "confirmed" and tv.get("note") != "Sänds inte i Sverige" else None
    swedes = "".join(
        f'<span class="swede"><a href="{esc(prefix + s["page"])}">{esc(s["name"])}</a> <small>{esc(s["team"])}</small></span>'
        for s in e["swedes"])
    t = local(e["start"])
    night = '<small class="night">natt</small>' if t.hour < NIGHT_END else ""
    # På spelar- och lagsidor syns flera dagar i samma lista, så dagen visas ovanför tiden.
    day = f'<small class="day">{esc(fmt_day(event_day(e["start"])))}</small>' if show_day else ""
    title = f'<a href="{esc(prefix + e["page"])}">{esc(e["title"])}</a>' if e.get("page") else esc(e["title"])
    return (
        f'<li class="event"><div class="time">{day}<time datetime="{esc(e["start"])}">{t:%H:%M}</time>{night}</div>'
        f'<div class="body"><div class="meta">{esc(e["sport"])} · {esc(e["competition"])}</div>'
        f'<div class="title">{title}</div><div class="swedes">{swedes}</div>'
        f'<div class="tv"><span class="badge {cls}">{esc(label)}</span>{esc(note) if note else ""}</div></div></li>'
    )


DATEMOD = "__DATEMOD__"            # ersätts med sidans ändringsdatum (ÅÅÅÅ-MM-DD) i fill_dates
DATEMOD_TEXT = "__DATEMOD_TEXT__"  # ... och med t.ex. "fre 13 nov"
UPDATED_TOP = f'<p class="updated">Uppdaterad <time datetime="{DATEMOD}">{DATEMOD_TEXT}</time></p>'


def webpage_ld(name, url):
    return {"@context": "https://schema.org", "@type": "WebPage", "name": name, "url": url,
            "inLanguage": "sv-SE", "dateModified": DATEMOD}


def breadcrumb_ld(h1, url):
    """Strukturerad data: påTV › sidan. Matcherna märks inte som Event, eftersom
    Googles Event-format kräver arena/adress som en TV-guide inte har."""
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": 1, "name": SITE["name"], "item": SITE["base_url"] + "/"},
        {"@type": "ListItem", "position": 2, "name": h1, "item": url}]}


def json_ld(data):
    return json.dumps(data, ensure_ascii=False).replace("</", "<\\/")


def page_html(*, title, description, path, h1, lede, events, links, updated, watch="", list_html=None):
    prefix = "../" * path.count("/")  # "spelare/x/" -> "../../", "helgen/" -> "../"
    items = "".join(event_html(e, prefix, show_day=True) for e in events) or '<li class="empty-row">Inga matcher de närmaste sju dagarna.</li>'
    body = list_html if list_html is not None else f'<ol class="list">{items}</ol>'
    url = f'{SITE["base_url"]}/{path}'
    ld = [breadcrumb_ld(h1, url), webpage_ld(h1, url)]
    return f"""<!doctype html>
<html lang="sv">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(title)}</title>
  <meta name="description" content="{esc(description)}">
  <link rel="canonical" href="{esc(url)}">
  <meta property="og:type" content="website">
  <meta property="og:locale" content="sv_SE">
  <meta property="og:site_name" content="{esc(SITE["name"])}">
  <meta property="og:title" content="{esc(h1)}">
  <meta property="og:description" content="{esc(description)}">
  <meta property="og:url" content="{esc(url)}">
  <meta property="og:image" content="{esc(SITE["base_url"])}/og.png">
  <link rel="icon" href="{prefix}favicon.ico" sizes="32x32">
  <link rel="icon" href="{prefix}icon.svg" type="image/svg+xml">
  <link rel="icon" href="{prefix}icon-192.png" type="image/png" sizes="192x192">
  <link rel="apple-touch-icon" href="{prefix}apple-touch-icon.png">
  <link rel="stylesheet" href="{prefix}{asset("style.css")}">
  <script type="application/ld+json">{json_ld(ld)}</script>
</head>
<body>
  <header class="top">
    <div class="wrap">
      <a class="logo" href="{prefix}" aria-label="Svenskar på TV – startsidan"><span class="brand"><span class="flag">🇸🇪 Svenskar</span>på<span class="tvword">TV</span></span><small>i fotboll och NHL</small></a>
      <nav class="tabs" aria-label="Länkar">
        <a class="coffee" href="{esc(SITE["coffee_url"])}" rel="noopener" target="_blank" aria-label="Bjud på kaffe">☕<span class="txt"> Bjud på kaffe</span></a>
      </nav>
    </div>
  </header>
  <main class="wrap">
    <nav class="crumbs"><a href="{prefix}">Alla svenskar på TV</a></nav>
    <h1 class="intro">{esc(h1)}</h1>
    <p class="lede">{lede}</p>
    {UPDATED_TOP}
    {body}
    {watch}
    <p class="links">{links}</p>
  </main>
  <footer class="wrap foot">
    <p><a href="{prefix}helgen/">Svenskar på TV i helgen</a> · <a href="{prefix}">Alla matcher idag</a></p>
    <p>Ingen reklam, inga cookies. Tider i svensk tid. {esc(updated)}</p>
    <p><a class="coffee" href="{esc(SITE["coffee_url"])}" rel="noopener" target="_blank">☕ Bjud på kaffe</a></p>
  </footer>
  <script src="{prefix}{asset("usage.js")}" defer></script>
  <script defer src="/_vercel/insights/script.js"></script>
</body>
</html>
"""


def asset(name):
    """Adress med versionsnummer, så att mobiler inte blandar ny HTML med gammal CSS/JS ur cachen."""
    return f"{name}?v={hashlib.sha1((DOCS / name).read_bytes()).hexdigest()[:8]}"


PAGE_HASHES = {}   # adress -> hash av innehållet utan "Uppdaterad ..."-raden


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if path.name == "index.html":
        url_path = path.parent.relative_to(DOCS).as_posix()
        stable = re.sub(r"Uppdaterad [^<]*", "", text)
        PAGE_HASHES["" if url_path == "." else url_path + "/"] = hashlib.sha1(stable.encode()).hexdigest()


DURATION_MIN = {"Fotboll": 120, "Ishockey": 180}  # samma som i app.js


def ics_text(value):
    return (str(value).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\n", "\\n"))


def ics_fold(line):
    """iCal: rader högst 75 byte, fortsättningsrader börjar med ett blanksteg."""
    out, cur = [], b""
    for ch in line:
        b = ch.encode()
        if len(cur) + len(b) > (75 if not out else 74):
            out.append(cur.decode())
            cur = b""
        cur += b
    out.append(cur.decode())
    return "\r\n ".join(out)


def ics_time(dt_obj):
    """Svensk lokal tid; används med TZID=Europe/Stockholm så att kalendern inte visar GMT."""
    return dt_obj.astimezone(TZ).strftime("%Y%m%dT%H%M%S")


VTIMEZONE = ["BEGIN:VTIMEZONE", "TZID:Europe/Stockholm",
             "BEGIN:DAYLIGHT", "TZOFFSETFROM:+0100", "TZOFFSETTO:+0200", "TZNAME:CEST",
             "DTSTART:19700329T020000", "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU", "END:DAYLIGHT",
             "BEGIN:STANDARD", "TZOFFSETFROM:+0200", "TZOFFSETTO:+0100", "TZNAME:CET",
             "DTSTART:19701025T030000", "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU", "END:STANDARD",
             "END:VTIMEZONE"]


def calendar_ics(title, matches, known, today):
    """En prenumerationskalender med matcher (kommande och de senaste 30 dagarna)."""
    base = SITE["base_url"]
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//patv.se//Svenskar på TV//SV", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", f"X-WR-CALNAME:{ics_text(title)}", "X-WR-TIMEZONE:Europe/Stockholm",
             "REFRESH-INTERVAL;VALUE=DURATION:PT6H", "X-PUBLISHED-TTL:PT6H"] + VTIMEZONE
    for slug, m in sorted(matches, key=lambda x: x[1]["start"]):
        start = dt.datetime.fromisoformat(m["start"].replace("Z", "+00:00"))
        end = start + dt.timedelta(minutes=DURATION_MIN.get(m["sport"], 150))
        stamp = known.get(f"match/{slug}/", {}).get("date", today)
        tv = tv_text(m.get("tv") or {"status": "unknown"})
        if m.get("score"):
            summary = f'{m["title"]} {m["score"]}'
            info = f'Slutresultat {m["score"]}.'
        else:
            t = m.get("tv") or {}
            short = (t.get("service") if t.get("status") in ("confirmed", "likely")
                     else f'{t["label"]}?' if t.get("label")
                     else "sänds inte i Sverige" if t.get("status") == "none" else "kanal ej klar")
            summary = f'{m["title"]} ({short})'
            info = f'TV i Sverige: {tv}.'
        names = ", ".join(sw["name"] for sw in m["swedes"])
        url = f"{base}/match/{slug}/"
        description = f'{m["competition"]}. {info} Svenskar: {names}. {url}'
        lines += ["BEGIN:VEVENT", f'UID:{m["id"]}@patv.se', f"DTSTAMP:{stamp.replace('-', '')}T000000Z",
                  f"DTSTART;TZID=Europe/Stockholm:{ics_time(start)}", f"DTEND;TZID=Europe/Stockholm:{ics_time(end)}", f"SUMMARY:{ics_text(summary)}",
                  f"DESCRIPTION:{ics_text(description)}", f"URL:{url}", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "".join(ics_fold(line) + "\r\n" for line in lines)


def calendar_html(page_path, name):
    """Knappar för att prenumerera på sidans kalender."""
    host = SITE["base_url"].split("://", 1)[1]
    webcal = f"webcal://{host}/{page_path}kalender.ics"
    google = "https://calendar.google.com/calendar/r?cid=" + urllib.parse.quote(webcal, safe="")
    return (f'<section class="watch calendar"><h2>{esc(name)} i din kalender</h2>'
            f'<p>Prenumerera så hamnar matcherna med tid och kanal i mobilens kalender och uppdateras automatiskt.</p>'
            f'<p class="cal-buttons"><a class="chip" href="{esc(webcal)}">📅 Lägg till i kalendern</a> '
            f'<a class="chip" href="{esc(google)}" rel="noopener" target="_blank">Google Kalender</a> '
            f'<a class="chip" href="kalender.ics" download>Ladda ner (.ics)</a></p></section>')


def render_player(slug, entry, events, updated):
    name, team = entry["name"], entry.get("team_full") or entry["team"]
    mine = [e for e in events if any(s.get("page") == f"spelare/{slug}/" for s in e["swedes"])]
    if mine:
        e = mine[0]
        lede = (f"{esc(name)} ({esc(team)}) spelar nästa gång <b>{esc(fmt_when(e['start']))}</b>: "
                f"{esc(e['title'])} i {esc(e['competition'])}. TV i Sverige: <b>{esc(tv_text(e['tv']))}</b>.")
        description = f"{name} spelar {fmt_when(e['start'])}: {e['title']}. TV i Sverige: {tv_text(e['tv'])}."
    else:
        lede = f"{esc(name)} ({esc(team)}) har ingen match på TV de närmaste sju dagarna."
        description = f"Var du ser {name} ({team}) på TV i Sverige. Inga matcher de närmaste sju dagarna."
    if entry.get("last"):
        lede += " " + last_match_text(entry)
        if not mine:
            description += f' Senaste matchen: {entry["last"]["title"]} {entry["last"]["score"]}.'
    team_slug = entry.get("team_page") or next((t["page"] for e in mine for t in e["teams"] if team in t["name"]), None)
    links = []
    if entry.get("wiki"):
        links.append(f'<a href="{esc(entry["wiki"])}" rel="noopener" target="_blank">Om {esc(name)} på Wikipedia</a>')
    if team_slug:
        links.append(f'<a href="../../{esc(team_slug)}">{esc(team)} på TV</a>')
    links += league_links(entry.get("competitions", []), "../../")
    write(DOCS / "spelare" / slug / "index.html", page_html(
        title=f"{name} på TV – nästa match och kanal | {SITE['name']}",
        description=description, path=f"spelare/{slug}/", h1=f"{name} på TV",
        lede=lede, events=mine, links=" · ".join(links), updated=updated,
        watch=calendar_html(f"spelare/{slug}/", name)
        + where_to_watch(name, entry.get("competitions", []), f"{name} spelar i {team}. ")))


def render_team(slug, entry, events, updated):
    short = entry["name"]
    name = TEAM_NAMES.get(short, short)  # "AZ" -> "AZ Alkmaar" i titel och rubrik
    if name != short and short not in name:
        name = f"{name} ({short})"  # "Paris Saint-Germain (PSG)" så att båda sökningarna träffar
    mine = [e for e in events if any(t["page"] == f"lag/{slug}/" for t in e["teams"])]
    swedes = sorted({s["name"] for e in mine for s in e["swedes"] if s["team"] in short or short in s["team"]})
    if mine:
        e = mine[0]
        lede = (f"Nästa match med svenskar: <b>{esc(e['title'])}</b>, {esc(fmt_when(e['start']))}. "
                f"TV i Sverige: <b>{esc(tv_text(e['tv']))}</b>.")
        description = f"{name} på TV: {e['title']} {fmt_when(e['start'])}, {tv_text(e['tv'])}."
    else:
        lede = f"{esc(name)} har ingen match med svenskar på TV de närmaste sju dagarna."
        description = f"Var du ser {name} på TV i Sverige."
    if swedes:
        lede += " Svenskar i laget: " + esc(", ".join(swedes)) + "."
    if entry.get("last"):
        lede += " " + last_match_text(entry)
    write(DOCS / "lag" / slug / "index.html", page_html(
        title=f"{name} på TV – matcher och kanal | {SITE['name']}",
        description=description, path=f"lag/{slug}/", h1=f"{name} på TV",
        lede=lede, events=mine, links=" · ".join(league_links(entry.get("competitions", []), "../../")),
        updated=updated,
        watch=calendar_html(f"lag/{slug}/", name) + where_to_watch(name, entry.get("competitions", []))))


def render_league(r, events, registry, updated):
    name, slug = r["name"], league_slug(r["name"])
    mine = [e for e in events if e["competition"] == name]
    rights = rights_sentence(name)
    count = f"{len(mine)} matcher med svenskar de närmaste sju dagarna." if mine else \
        "Inga matcher med svenskar de närmaste sju dagarna."
    lede = f"{esc(rights)} {esc(count)}"
    players = sorted(((e["name"], s) for s, e in registry["players"].items() if name in e.get("competitions", [])),
                     key=lambda x: x[0])
    teams = sorted(((e["name"], s) for s, e in registry["teams"].items() if name in e.get("competitions", [])),
                   key=lambda x: x[0])
    parts = [f'<section class="watch"><h2>Vem visar {esc(name)} i Sverige?</h2>'
             f'<p>{esc(r.get("about") or rights)}'
             + (f' <a href="{esc(r["source"])}" rel="noopener" target="_blank">Källa</a>.' if r.get("source") else "")
             + "</p></section>"]
    if players:
        parts.append(f'<section class="watch"><h2>Svenskar i {esc(name)}</h2><p class="players">'
                     + ", ".join(f'<a href="../../spelare/{s}/">{esc(n)}</a>' for n, s in players) + "</p></section>")
    if teams:
        parts.append(f'<section class="watch"><h2>Lagen</h2><p class="players">'
                     + ", ".join(f'<a href="../../lag/{s}/">{esc(n)}</a>' for n, s in teams) + "</p></section>")
    description = f"{rights} Tider och kanal för veckans matcher med svenskar i {name}."
    write(DOCS / "liga" / slug / "index.html", page_html(
        title=f"{name} på TV i Sverige – kanal, tider och svenskarna | {SITE['name']}",
        description=description, path=f"liga/{slug}/", h1=f"{name} på TV",
        lede=lede, events=mine, links="", updated=updated, watch="\n    ".join(parts)))


def leagues():
    return [r for r in RIGHTS.values() if isinstance(r, dict) and r.get("name")]


def weekend_days(today):
    """Fredag–söndag för den här helgen (om den pågår) annars nästa."""
    friday = today + dt.timedelta(days=(4 - today.weekday()) % 7) if today.weekday() < 4 \
        else today - dt.timedelta(days=today.weekday() - 4)
    return [friday + dt.timedelta(days=i) for i in range(3)]


def fmt_range(days):
    a, b = days[0], days[-1]
    if a.month == b.month:
        return f"{a.day}–{b.day} {MONTHS[b.month - 1]}"
    return f"{a.day} {MONTHS[a.month - 1]}–{b.day} {MONTHS[b.month - 1]}"


def render_weekend(events, today, updated):
    days = weekend_days(today)
    mine = [e for e in events if event_day(e["start"]) in days]
    span = fmt_range(days)
    prefix = "../"
    groups = []
    for d in days:
        todays = [e for e in mine if event_day(e["start"]) == d]
        items = "".join(event_html(e, prefix) for e in todays) or \
            '<li class="empty-row">Inga matcher med svenskar den här dagen.</li>'
        groups.append(f'<h2 class="day-h">{esc(fmt_day(d)).capitalize()}</h2><ol class="list">{items}</ol>')
    names = list(dict.fromkeys(s["name"] for e in mine for s in e["swedes"]))
    comps = list(dict.fromkeys(e["competition"] for e in mine))
    if mine:
        lede = (f"Fredag till söndag {esc(span)}: <b>{len(mine)} matcher</b> med "
                f"{len(names)} svenskar i {esc(', '.join(comps))}. Kanal och tid för varje match, i svensk tid.")
        description = (f"Sport på TV i helgen {span}: {len(mine)} matcher med svenskar"
                       + (f", bl.a. {', '.join(names[:3])}" if names else "") + ". Kanal och tid för varje match.")
    else:
        lede = f"Fredag till söndag {esc(span)}: inga matcher med svenskar i fotboll eller NHL just nu."
        description = f"Sport på TV i helgen {span}: matcher med svenskar i fotboll och NHL, kanal och tid."
    leagues_html = " · ".join(league_links(comps, prefix))
    write(DOCS / "helgen" / "index.html", page_html(
        title=f"Sport på TV i helgen {span} – svenskarna i fotboll och NHL | {SITE['name']}",
        description=description, path="helgen/", h1="Svenskar på TV i helgen",
        lede=lede, events=mine, links=leagues_html, updated=updated, list_html="\n    ".join(groups)))


def quick_links(events, limit=16):
    """Synliga länkar på startsidan: alla ligor och svenskar som spelar i veckan.

    Spelarna väljs växelvis från ligorna, så att NHL (3–4 matcher i veckan) inte
    tränger undan fotbollen."""
    from collections import Counter
    comps = Counter(e["competition"] for e in events)
    league_html = "".join(
        f'<a class="chip" href="liga/{league_slug(r["name"])}/">{esc(r["name"])}'
        + (f'<span class="count">{comps[r["name"]]}</span>' if comps[r["name"]] else "") + "</a>"
        for r in sorted(leagues(), key=lambda r: (-comps[r["name"]], r["name"])))
    per_league, pages = {}, {}
    for e in events:
        for s in e["swedes"]:
            per_league.setdefault(e["competition"], Counter())[s["name"]] += 1
            pages[s["name"]] = s["page"]
    queues = [[n for n, _ in sorted(c.items(), key=lambda x: (-x[1], x[0]))]
              for _, c in sorted(per_league.items(), key=lambda x: (-sum(x[1].values()), x[0]))]
    picked = []
    while len(picked) < limit and any(queues):
        for q in queues:
            while q and q[0] in picked:
                q.pop(0)
            if q and len(picked) < limit:
                picked.append(q.pop(0))
    player_html = "".join(f'<a class="chip" href="{esc(pages[n])}">{esc(n)}</a>' for n in picked)
    parts = [f'<h2 class="day-h">Ligor och kanaler</h2><nav class="quick" aria-label="Ligor">{league_html}</nav>']
    if player_html:
        parts.append(f'<h2 class="day-h">Svenskar som spelar i veckan</h2>'
                     f'<nav class="quick" aria-label="Spelare">{player_html}</nav>')
    return "\n    ".join(parts)


def render_index(events, registry, updated):
    days = sorted({event_day(e["start"]) for e in events})
    first = [e for e in events if days and event_day(e["start"]) == days[0]]
    names = sorted({(s["name"], s["page"]) for e in events for s in e["swedes"]})
    links = ", ".join(f'<a href="{esc(p)}">{esc(n)}</a>' for n, p in names) or "inga just nu"
    seen = list(dict.fromkeys(s["name"] for e in events[:40] for s in e["swedes"]))[:3]
    description = ("Var du ser svenskarna i fotboll och NHL på TV idag"
                   + (f" – {', '.join(seen)} och fler" if seen else "") + ". Kanal och tid för varje match.")
    page = TEMPLATE.read_text()
    for key, value in {
        "{{DESCRIPTION}}": esc(description),
        "{{BASE_URL}}": esc(SITE["base_url"]),
        "{{COFFEE_URL}}": esc(SITE["coffee_url"]),
        "{{STYLE_CSS}}": asset("style.css"),
        "{{APP_JS}}": asset("app.js"),
        "{{USAGE_JS}}": asset("usage.js"),
        "{{UPDATED_TOP}}": UPDATED_TOP,
        "{{PAGE_JSONLD}}": json_ld(webpage_ld("Svenskar på TV idag", SITE["base_url"] + "/")),
        "{{SITE_JSONLD}}": json_ld({"@context": "https://schema.org", "@type": "WebSite",
                                    "name": SITE["name"], "alternateName": ["PåTV", "patv", "på TV", "patv.se", "Svenskar på TV"],
                                    "url": SITE["base_url"] + "/", "inLanguage": "sv-SE"}),
        "{{LIST}}": "".join(event_html(e) for e in first),
        "{{PLAYER_LINKS}}": links,
        "{{QUICK_LINKS}}": quick_links(events),
        "{{LEAGUE_LINKS}}": ", ".join(f'<a href="liga/{league_slug(r["name"])}/">{esc(r["name"])}</a>'
                                      for r in leagues()),
        "{{UPDATED}}": esc(updated),
    }.items():
        page = page.replace(key, value)
    write(DOCS / "index.html", page)


def fill_dates(paths, known, today):
    """Sätter in sidans ändringsdatum (samma som lastmod i sitemap) synligt och i dateModified.
    Görs efter jämförelsen, så att datumet i sig aldrig räknas som en ändring."""
    for path in paths:
        f = DOCS / path / "index.html"
        if not f.exists():
            continue
        date = known.get(path, {}).get("date", today)
        text = f.read_text()
        if DATEMOD in text:
            label = fmt_day(dt.date.fromisoformat(date))
            f.write_text(text.replace(DATEMOD_TEXT, label).replace(DATEMOD, date))


def render_calendars(registry, today):
    known = registry.get("lastmod", {})
    active = [(slug, m) for slug, m in registry.get("matches", {}).items() if not m.get("expired")]
    by_page = {}
    for slug, m in active:
        for p in {sw.get("page") for sw in m["swedes"]} | {t.get("page") for t in m.get("teams", [])}:
            if p:
                by_page.setdefault(p, []).append((slug, m))
    for kind, table in (("spelare", registry.get("players", {})), ("lag", registry.get("teams", {}))):
        for slug, entry in table.items():
            page = f"{kind}/{slug}/"
            name = TEAM_NAMES.get(entry["name"], entry["name"]) if kind == "lag" else entry["name"]
            text = calendar_ics(f"{name} på TV – påTV", by_page.get(page, []), known, today)
            path = DOCS / kind / slug / "kalender.ics"
            if not path.exists() or path.read_text() != text:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)


def render_sitemap(registry, today):
    base = SITE["base_url"]
    paths = ["", "helgen/"] + [f"liga/{league_slug(r['name'])}/" for r in leagues()] \
        + [f"spelare/{s}/" for s in sorted(registry["players"])] \
        + [f"lag/{s}/" for s in sorted(registry["teams"])] \
        + [f"match/{s}/" for s, m in sorted(registry.get("matches", {}).items()) if not m.get("expired")]
    known = registry.setdefault("lastmod", {})
    for gone in [p for p in known if p.startswith("match/") and p not in paths]:
        del known[gone]
    changed = []
    for path in paths:
        h = PAGE_HASHES.get(path)
        if h and known.get(path, {}).get("hash") != h:
            known[path] = {"hash": h, "date": today}
            changed.append(f"{base}/{path}")
    # Läses av scripts/indexnow.py, som berättar för Bing m.fl. vilka sidor som ändrats.
    CHANGED_FILE.parent.mkdir(parents=True, exist_ok=True)
    CHANGED_FILE.write_text("".join(u + "\n" for u in changed))
    body = "".join(f"  <url><loc>{esc(base + '/' + p)}</loc><lastmod>{known.get(p, {}).get('date', today)}</lastmod></url>\n"
                   for p in paths)
    urls = paths
    fill_dates(paths, known, today)
    write(DOCS / "sitemap.xml",
          f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{body}</urlset>\n')
    write(DOCS / "robots.txt", f"User-agent: *\nAllow: /\nSitemap: {base}/sitemap.xml\n")
    return len(urls)


def main(now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.astimezone(TZ).date().isoformat()
    data = json.loads(DATA_FILE.read_text())
    events = data.get("events", [])
    try:
        registry = json.loads(REGISTRY_FILE.read_text())
    except (FileNotFoundError, ValueError):
        registry = {}

    assign_pages(events, registry, today)
    record_results(data.get("results", []), registry)
    assign_matches(events, data.get("results", []), registry, today)
    expire_matches(registry, today)
    stamp = now.astimezone(TZ)
    updated = f"Uppdaterad {fmt_day(stamp.date())} {stamp:%H:%M}."

    for slug, entry in registry["players"].items():
        render_player(slug, entry, events, updated)
    for slug, entry in registry["teams"].items():
        render_team(slug, entry, events, updated)
    for r in leagues():
        render_league(r, events, registry, updated)
    for slug, m in registry.get("matches", {}).items():
        render_match(slug, m, updated)
    render_weekend(events, now.astimezone(TZ).date(), updated)
    render_index(events, registry, updated)
    count = render_sitemap(registry, today)
    render_calendars(registry, today)

    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n")  # nu med sidadresser
    REGISTRY_FILE.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY_FILE.write_text(json.dumps(registry, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    print(f'{len(registry["players"])} spelarsidor, {len(registry["teams"])} lagsidor, '
          f'{len(leagues())} ligasidor, {len(registry.get("matches", {}))} matchsidor, {count} adresser i sitemap')


if __name__ == "__main__":
    main()
