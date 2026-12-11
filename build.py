#!/usr/bin/env python3
"""Genera el sitio estático de GECAL en dist/ (es, en, fr, pt).

    python build.py                      # producción: sin eventos en borrador
    INCLUDE_DRAFTS=1 python build.py     # incluye eventos con "draft": true
    SITE_URL=https://... python build.py # URL absoluta (canonical, hreflang, sitemap)
    BUILD_NOW=2026-10-27T12:00:00+00:00  # fija "ahora" para probar próximas/pasadas

Los enlaces entre páginas y a los assets son relativos: el sitio funciona igual en
gecal26.github.io, en gecal26.github.io/<repo>/ o en un dominio propio.
"""
import hashlib
import json
import os
import re
import shutil
import unicodedata
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode
from xml.sax.saxutils import escape as xml_escape
import zoneinfo
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markupsafe import Markup

try:  # preferir el paquete tzdata (versión fijada en requirements.txt) a la base del sistema, que puede estar desactualizada
    import tzdata  # noqa: F401
    zoneinfo.reset_tzpath(to=[])
except ImportError:
    pass

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
LANGS = ["es", "pt", "fr", "en"]  # orden del selector de idioma: español, portugués, francés, inglés
LANG_NATIVE = {"es": "Español", "en": "English", "fr": "Français", "pt": "Português"}
PAGES = {"home": "", "community": "community", "activities": "activities", "news": "news", "join": "join", "about": "about"}  # clave -> carpeta bajo /<lang>/
SITE_URL = os.environ.get("SITE_URL", "https://gecal26.github.io").rstrip("/")
DRAFTS = os.environ.get("INCLUDE_DRAFTS") == "1"
NOW = datetime.fromisoformat(os.environ["BUILD_NOW"]) if "BUILD_NOW" in os.environ else datetime.now(timezone.utc)

# Zona IANA de cada país. Brasil: hora de Brasilia (São Paulo); México: Ciudad de México; Chile: continental.
COUNTRY_TZ = {
    "AR": "America/Argentina/Buenos_Aires", "BO": "America/La_Paz", "BR": "America/Sao_Paulo", "CL": "America/Santiago",
    "CO": "America/Bogota", "CR": "America/Costa_Rica", "EC": "America/Guayaquil", "FR": "Europe/Paris",
    "MX": "America/Mexico_City", "PY": "America/Asuncion", "PE": "America/Lima",
}
COUNTRY_ORDER = sorted(COUNTRY_TZ)
COLORS = ["cyan", "blue", "teal", "green", "lime", "orange"]  # decorativos; el nombre del país siempre va escrito
NEWS_TYPES = ["congress", "grant", "course", "seminar", "call", "other"]  # tipos válidos en data/news.json
# Cada tipo tiene su color y su portada dibujada, para reconocerlo de un vistazo. El color es decorativo:
# el tipo siempre va escrito al lado.
NEWS_COLORS = {"congress": "blue", "grant": "green", "course": "cyan", "seminar": "teal", "call": "orange", "other": "lime"}
PART_FORMATS = ["talk", "poster", "training", "attendance", "organization"]  # aportes en data/participations.json
RES_TYPES = ["course", "data", "guide", "tool", "network"]  # tipos válidos en data/resources.json
NEWS_DAYS = 120   # sin 'until' ni 'deadline', una novedad pasa al archivo a los 120 días
SOON_DAYS = 15    # a esta altura la fecha límite se marca como "cierra pronto"
RSS_ITEMS = 20
RSS_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]                                        # RFC 822: siempre en inglés,
RSS_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]   # sin depender del locale


def strip_accents(s):
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def sort_key(s):
    return strip_accents(s).lower()


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", sort_key(s)).strip("-")


def flag(code):
    return "".join(chr(0x1F1E6 + ord(c) - 65) for c in code)


def utc_label(offset):
    minutes = int(offset.total_seconds() // 60)
    sign = "+" if minutes >= 0 else "−"  # U+2212, como exige el sistema (UTC−5)
    h, m = divmod(abs(minutes), 60)
    return f"UTC{sign}{h}" + (f":{m:02d}" if m else "")


def flat(d, prefix=""):
    for k, v in d.items():
        yield from flat(v, f"{prefix}{k}.") if isinstance(v, dict) else [f"{prefix}{k}"]


# ---------- Datos ----------
I18N = {l: json.loads((ROOT / "i18n" / f"{l}.json").read_text("utf-8")) for l in LANGS}
base_keys = set(flat(I18N["es"]))
for l in LANGS[1:]:
    keys = set(flat(I18N[l]))
    if keys != base_keys:
        raise SystemExit(f"i18n/{l}.json no coincide con es.json. Faltan: {sorted(base_keys - keys)}. Sobran: {sorted(keys - base_keys)}")

site = json.loads((ROOT / "data/site.json").read_text("utf-8"))
members_raw = json.loads((ROOT / "data/members.json").read_text("utf-8"))
net = json.loads((ROOT / "data/network.json").read_text("utf-8"))
events_raw = json.loads((ROOT / "data/events.json").read_text("utf-8"))["events"]
news_raw = json.loads((ROOT / "data/news.json").read_text("utf-8"))["news"]
parts_raw = json.loads((ROOT / "data/participations.json").read_text("utf-8"))["participations"]
res_raw = json.loads((ROOT / "data/resources.json").read_text("utf-8"))["resources"]
map_data = json.loads((ROOT / "data/map.json").read_text("utf-8"))
published = Counter(m["country"] for m in members_raw)
zone_codes = [c for c in site.get("zone_countries") or sorted(net["countries"]) if c in COUNTRY_TZ]

vistos = set()
for it in news_raw:  # errores de carga en data/news.json: mejor que falle el build que publicar una novedad muda
    faltan = [k for k in ("id", "type", "title", "published") if not it.get(k)]
    if faltan:
        raise SystemExit(f"data/news.json: a la novedad {it.get('id') or it} le faltan: {', '.join(faltan)}")
    if it["type"] not in NEWS_TYPES:
        raise SystemExit(f"data/news.json: {it['id']}: 'type' es {it['type']!r}; tiene que ser uno de {', '.join(NEWS_TYPES)}")
    if it["id"] in vistos:
        raise SystemExit(f"data/news.json: el id {it['id']!r} está repetido")
    vistos.add(it["id"])
    for campo in ("published", "deadline", "until"):
        try:
            date.fromisoformat(it[campo]) if it.get(campo) else None
        except ValueError:
            raise SystemExit(f"data/news.json: {it['id']}: '{campo}' = {it[campo]!r} no es una fecha AAAA-MM-DD")
    if it.get("link") and not it["link"].startswith(("https://", "http://")):
        raise SystemExit(f"data/news.json: {it['id']}: 'link' tiene que empezar con https://, no {it['link']!r}")

vistos = set()
for p in parts_raw:  # un nombre mal cargado acá es el nombre de una persona: que falle el build
    faltan = [k for k in ("id", "event", "date") if not p.get(k)]
    if faltan:
        raise SystemExit(f"data/participations.json: a {p.get('id') or p} le faltan: {', '.join(faltan)}")
    if p["id"] in vistos:
        raise SystemExit(f"data/participations.json: el id {p['id']!r} está repetido")
    vistos.add(p["id"])
    try:
        date.fromisoformat(p["date"])
    except ValueError:
        raise SystemExit(f"data/participations.json: {p['id']}: 'date' = {p['date']!r} no es una fecha AAAA-MM-DD")
    for c in p.get("contributions") or []:
        if not c.get("people"):
            raise SystemExit(f"data/participations.json: {p['id']}: hay un aporte sin 'people'")
        if c.get("format") and c["format"] not in PART_FORMATS:
            raise SystemExit(f"data/participations.json: {p['id']}: 'format' es {c['format']!r}; tiene que ser uno de {', '.join(PART_FORMATS)}")

vistos = set()
for r in res_raw:
    faltan = [k for k in ("id", "type", "title", "link") if not r.get(k)]
    if faltan:
        raise SystemExit(f"data/resources.json: a {r.get('id') or r} le faltan: {', '.join(faltan)}")
    if r["type"] not in RES_TYPES:
        raise SystemExit(f"data/resources.json: {r['id']}: 'type' es {r['type']!r}; tiene que ser uno de {', '.join(RES_TYPES)}")
    if r["id"] in vistos:
        raise SystemExit(f"data/resources.json: el id {r['id']!r} está repetido")
    vistos.add(r["id"])
    if not r["link"].startswith(("https://", "http://")):
        raise SystemExit(f"data/resources.json: {r['id']}: 'link' tiene que empezar con https://, no {r['link']!r}")

# Calendario público de GECAL: suscribirse desde Google o desde cualquier otra aplicación (webcal://).
calendar = {
    "google": f"https://calendar.google.com/calendar/render?cid={quote(site['calendar_id'])}" if site.get("calendar_id") else "",
    "webcal": re.sub(r"^https?://", "webcal://", site["calendar_ics_url"]) if site.get("calendar_ics_url") else "",
}

# Lista de difusión. En un grupo de Google se puede suscribir cualquiera escribiendo a <grupo>+subscribe@…,
# sin necesidad de tener cuenta de Google; con otro proveedor, se escribe a la dirección tal cual.
grupo = site.get("news_group_email") or ""
news_group = {
    "url": site.get("news_group_url") or "",
    "email": grupo,
    "subscribe": grupo.replace("@", "+subscribe@") if grupo.endswith("@googlegroups.com") else grupo,
}


def make_t(lang):
    def lookup(key):
        v = I18N[lang]
        for part in key.split("."):
            v = v[part]
        return v

    def t(key, **kw):
        s = lookup(key)
        return Markup(s.format_map(kw) if kw else s)

    def t_list(key):
        return [Markup(s) for s in lookup(key)]

    return t, t_list, lookup


def fmt_date(d, lang, short=False):
    lk = make_t(lang)[2]
    return lk("date.fmt_short" if short else "date.fmt").format(
        weekday=lk("date.weekdays")[d.weekday()], day=d.day, month=lk("date.months")[d.month - 1], year=d.year)


YOUTUBE_HOSTS = {"www.youtube.com", "youtube.com", "m.youtube.com", "youtu.be"}


def check_youtube(url, where):
    if url and not (url.startswith("https://") and url.split("/")[2] in YOUTUBE_HOSTS):
        raise SystemExit(f"data/events.json: {where}: 'recording' debe ser un enlace https de YouTube, no {url!r}")
    return url or ""


def texto(valor, lang):
    """Campos que pueden venir como texto o como {es,en,fr,pt}; sin traducción, se muestra el español."""
    return valor if isinstance(valor, str) else (valor.get(lang) or valor["es"])


def add_to_calendar_url(title, start, minutes, presenter, link):
    """Enlace para que cada persona guarde esa reunión en su propio calendario."""
    fin = start + timedelta(minutes=minutes)
    detalle = " · ".join(x for x in (presenter, link) if x)
    return "https://calendar.google.com/calendar/render?" + urlencode({
        "action": "TEMPLATE", "text": f"GECAL · {title}",
        "dates": f"{start.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}/{fin.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}",
        "details": detalle, "location": link or "",
    })


def news_views(lang):
    t, _, lookup = make_t(lang)
    hoy = NOW.date()
    vigentes, archivo = [], []
    for it in news_raw:
        if it.get("draft") and not DRAFTS:
            continue
        pub = date.fromisoformat(it["published"])
        limite = date.fromisoformat(it["deadline"]) if it.get("deadline") else None
        hasta = date.fromisoformat(it["until"]) if it.get("until") else (limite or pub + timedelta(days=NEWS_DAYS))
        dias = (limite - hoy).days if limite else None
        if dias is None:
            dias_text, estado = "", ""
        elif dias < 0:
            dias_text, estado = lookup("news.closed"), "closed"
        elif dias == 0:
            dias_text, estado = lookup("news.last_day"), "soon"
        else:
            dias_text = lookup("news.days_one" if dias == 1 else "news.days_other").format(n=dias)
            estado = "soon" if dias <= SOON_DAYS else "open"
        lugar = texto(it["place"], lang) if it.get("place") else (lookup("news.virtual") if it.get("virtual") else "")
        view = {
            "id": it["id"], "type": it["type"], "type_label": lookup(f"news.types.{it['type']}"),
            "color": NEWS_COLORS[it["type"]], "image": it.get("image") or "",
            "shift": sum(ord(c) for c in it["id"]) % 9,  # desfase del dibujo: dos tarjetas del mismo tipo no se ven calcadas
            "title": texto(it["title"], lang), "summary": texto(it["summary"], lang) if it.get("summary") else "",
            "org": it.get("org") or "", "place": lugar, "when": texto(it["when"], lang) if it.get("when") else "",
            "link": it.get("link") or "", "published": pub, "published_text": fmt_date(pub, lang, short=True),
            "deadline": limite, "deadline_text": t("news.deadline", date=fmt_date(limite, lang, short=True)) if limite else "",
            "days_text": dias_text, "state": estado,
        }
        view["search"] = sort_key(" ".join([view["title"], view["org"], view["place"], view["when"], view["summary"], view["type_label"]]))
        (archivo if hasta < hoy else vigentes).append(view)
    # Lo que cierra antes, primero: es lo que la gente viene a buscar. Sin fecha límite, al final, por fecha de carga.
    vigentes.sort(key=lambda x: (x["published"], x["id"]), reverse=True)
    vigentes.sort(key=lambda x: x["deadline"] or date.max)
    archivo.sort(key=lambda x: (x["published"], x["id"]), reverse=True)
    return vigentes, archivo


def participation_views(lang):
    """Dónde estuvo la red: eventos de terceros, los más recientes primero."""
    lookup = make_t(lang)[2]
    salida = []
    for p in parts_raw:
        if p.get("draft") and not DRAFTS:
            continue
        dia = date.fromisoformat(p["date"])
        salida.append({
            "id": p["id"], "event": texto(p["event"], lang), "org": p.get("org") or "",
            "place": texto(p["place"], lang) if p.get("place") else (lookup("news.virtual") if p.get("virtual") else ""),
            "when": texto(p["when"], lang) if p.get("when") else fmt_date(dia, lang, short=True),
            "note": texto(p["note"], lang) if p.get("note") else "", "link": p.get("link") or "", "date": dia,
            "contributions": [{
                "people": c["people"],
                "format": lookup(f"activities.participations.formats.{c['format']}") if c.get("format") else "",
                "title": texto(c["title"], lang) if c.get("title") else "",
            } for c in p.get("contributions") or []],
        })
    salida.sort(key=lambda x: (x["date"], x["id"]), reverse=True)
    return salida


def resource_views(lang):
    """Lo que no tiene fecha de cierre: cursos abiertos, datos, redes."""
    lookup = make_t(lang)[2]
    return [{
        "id": r["id"], "type": r["type"], "type_label": lookup(f"news.resources.types.{r['type']}"),
        "title": texto(r["title"], lang), "org": r.get("org") or "",
        "summary": texto(r["summary"], lang) if r.get("summary") else "",
        "note": texto(r["note"], lang) if r.get("note") else "", "link": r["link"],
    } for r in res_raw if not (r.get("draft") and not DRAFTS)]


def rss(lang, items, lookup):
    """Feed de novedades, para quien prefiere seguirlas sin correo."""
    pagina = f"{SITE_URL}/{lang}/{PAGES['news']}/"
    partes = ['<?xml version="1.0" encoding="UTF-8"?>',
              '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">', "<channel>",
              f"<title>GECAL · {xml_escape(lookup('nav.news'))}</title>",
              f"<link>{pagina}</link>",
              f"<description>{xml_escape(lookup('meta.news.desc'))}</description>",
              f"<language>{lang}</language>",
              f'<atom:link href="{SITE_URL}/{lang}/feed.xml" rel="self" type="application/rss+xml"/>']
    for it in items[:RSS_ITEMS]:
        d = it["published"]
        cuando = f"{RSS_DAYS[d.weekday()]}, {d.day:02d} {RSS_MONTHS[d.month - 1]} {d.year} 00:00:00 +0000"
        detalle = " · ".join(x for x in (it["type_label"], it["org"], it["place"], it["when"], it["deadline_text"]) if x)
        partes += ["<item>", f"<title>{xml_escape(it['title'])}</title>",
                   f"<link>{xml_escape(it['link'] or pagina)}</link>",
                   f'<guid isPermaLink="false">{xml_escape(SITE_URL)}/novedad/{xml_escape(it["id"])}</guid>',
                   f"<pubDate>{cuando}</pubDate>",
                   f"<description>{xml_escape((it['summary'] + ' — ' if it['summary'] else '') + detalle)}</description>", "</item>"]
    return "\n".join(partes + ["</channel>", "</rss>", ""])


def chip_fecha(d, lang):
    """Día y mes abreviado para el bloque de fecha de cada reunión (18 / FEB)."""
    lk = make_t(lang)[2]
    return {"day_num": d.day, "month_short": lk("date.months")[d.month - 1][:3].upper(), "year": d.year}


def event_views(lang):
    t = make_t(lang)[0]
    cname = I18N[lang]["countries"]
    upcoming, past_dated, past_undated = [], [], []
    for ev in events_raw:
        if ev.get("draft") and not DRAFTS:
            continue
        title = ev["title"]
        view = {
            "type": ev["type"], "link": ev.get("link") or "", "presenter": ev.get("presenter") or "",
            "recording": check_youtube(ev.get("recording"), ev["id"]),
            "title": title if isinstance(title, str) else title.get(lang) or title["es"],
            "date_text": "", "host_time": "", "host_text": "", "zones": [], "start": None, "add_url": "",
        }
        if not ev.get("start"):  # reunión ya realizada: basta la fecha ("date"), sin inventar hora
            if ev.get("date"):
                d = date.fromisoformat(ev["date"])
                view.update(start=datetime(d.year, d.month, d.day, tzinfo=timezone.utc),
                            date_text=fmt_date(d, lang, short=True), **chip_fecha(d, lang))
                past_dated.append(view)
            else:
                past_undated.append(view)
            continue
        start = datetime.fromisoformat(ev["start"])
        host = start.astimezone(ZoneInfo(COUNTRY_TZ[ev["tz_ref"]]))
        boxes = {}
        for c in zone_codes:
            loc = start.astimezone(ZoneInfo(COUNTRY_TZ[c]))
            b = boxes.setdefault(loc.utcoffset(), {"time": loc.strftime("%H:%M"), "day_shift": (loc.date() - host.date()).days, "codes": []})
            b["codes"].append(c)
        view["zones"] = [{
            "time": boxes[off]["time"], "day_shift": boxes[off]["day_shift"], "utc": utc_label(off),
            "flags": "".join(flag(c) for c in sorted(boxes[off]["codes"])),
            "names": ", ".join(sorted((cname[c] for c in boxes[off]["codes"]), key=sort_key)),
        } for off in sorted(boxes)]
        view.update(start=start, date_text=fmt_date(host, lang), host_time=host.strftime("%H:%M"),
                    host_text=t("activities.host_time", country=cname[ev["tz_ref"]], utc=utc_label(host.utcoffset())),
                    add_url=add_to_calendar_url(view["title"], start, ev.get("duration_min", 90), view["presenter"], view["link"]),
                    # Firma horaria: si dos reuniones coinciden en todos los husos, la grilla se muestra una sola vez.
                    zones_key=tuple((z["utc"], z["time"], z["day_shift"]) for z in view["zones"]),
                    **chip_fecha(host, lang))
        end = start + timedelta(minutes=ev.get("duration_min", 90))
        if end < NOW:
            view["date_text"] = fmt_date(host, lang, short=True)  # ya pasó: alcanza la fecha
            past_dated.append(view)
        else:
            upcoming.append(view)
    upcoming.sort(key=lambda e: e["start"])
    past_dated.sort(key=lambda e: e["start"], reverse=True)
    for e in upcoming[1:]:  # la grilla completa va en la primera; las demás solo si cambian de hora
        e["same_hour"] = e["zones_key"] == upcoming[0]["zones_key"]
    return upcoming, past_dated + past_undated


# ---------- Render ----------
env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True, undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
if DIST.exists():
    shutil.rmtree(DIST)
shutil.copytree(ROOT / "static", DIST / "static")
(DIST / ".nojekyll").write_text("")
# GitHub Pages cachea 10 min y no deja fijar cabeceras: sin versión en la URL, un navegador puede mezclar HTML nuevo con CSS viejo.
ASSET_V = {str(f.relative_to(DIST)): hashlib.sha1(f.read_bytes()).hexdigest()[:8] for f in (DIST / "static").rglob("*") if f.suffix in (".css", ".js", ".svg")}

for lang in LANGS:
    t, t_list, lookup = make_t(lang)
    cname, aname = I18N[lang]["countries"], I18N[lang]["areas"]
    upcoming, past = event_views(lang)
    news_current, news_past = news_views(lang)
    participations = participation_views(lang)
    resources = resource_views(lang)
    news_types = [{"slug": x, "name": lookup(f"news.types.{x}")} for x in NEWS_TYPES
                  if any(n["type"] == x for n in news_current + news_past)]

    members = []
    for m in members_raw:
        m = dict(m)
        m["initials"] = (m["name"].split()[0][0] + m["name"].split()[-1][0]).upper()
        m["color"] = COLORS[sum(map(ord, m["id"])) % 6]
        m["tool_slugs"] = [slug(x) for x in m["tools"]]
        m["search"] = sort_key(" ".join([m["name"], m["institution"], m["role"], m["city"], m["other_affiliation"], cname[m["country"]],
                                         *m["tools"], *(aname[a] for a in m["areas"])]))
        members.append(m)
    members.sort(key=lambda m: sort_key(m["name"]))

    def plural(key, n):
        return t(key + ("_one" if n == 1 else "_other"), n=n)

    country_list = sorted(
        ({"code": c, "name": cname[c], "n": n, "color": COLORS[COUNTRY_ORDER.index(c) % 6], "n_text": plural("map.n", n),
          "published": published[c], "profiles_text": plural("map.profiles", published[c]) if published[c] else "",
          "label": f"{cname[c]} · {plural('map.n', n)}"} for c, n in net["countries"].items()),
        key=lambda c: sort_key(c["name"]))
    filter_countries = sorted(({"code": c, "name": cname[c]} for c in {m["country"] for m in members}), key=lambda c: sort_key(c["name"]))
    filter_areas = sorted(({"slug": a, "name": aname[a]} for a in {a for m in members for a in m["areas"]}), key=lambda a: sort_key(a["name"]))
    tools = {slug(x): x for m in members for x in m["tools"]}
    filter_tools = sorted(({"slug": s, "name": n} for s, n in tools.items()), key=lambda x: sort_key(x["name"]))
    top_tools = [{"name": n, "n": c, "pct": round(100 * c / net["members"])}
                 for n, c in sorted(net["tools"].items(), key=lambda kv: (-kv[1], sort_key(kv[0])))[:10]]

    names = sorted((cname[c] for c in net["countries"]), key=sort_key)
    countries_text = f"{', '.join(names[:-1])} {I18N[lang]['about']['conj']} {names[-1]}"

    for page, folder in PAGES.items():
        outdir = DIST / lang / folder

        def rel(path, outdir=outdir):
            return os.path.relpath(DIST / path, outdir)

        def asset(path, rel=rel):
            return f"{rel(path)}?v={ASSET_V[path]}"

        def link(page_key, l=None, lang=lang, outdir=outdir):
            r = os.path.relpath(DIST / (l or lang) / PAGES[page_key], outdir)
            return "./" if r == "." else r + "/"

        def abs_url(l, page=page):
            return f"{SITE_URL}/{l}/" + (PAGES[page] + "/" if PAGES[page] else "")

        key = page
        html = env.get_template(f"{page}.html").render(
            lang=lang, langs=LANGS, lang_names=LANG_NATIVE, page=page, t=t, t_list=t_list, rel=rel, asset=asset, link=link, abs_url=abs_url,
            site_url=SITE_URL, site=site, net=net, map_data=map_data, countries=cname, areas=aname,
            title=t(f"meta.{key}.title"), description=t(f"meta.{key}.desc"),
            members=members, countries_text=countries_text, country_list=country_list, filter_countries=filter_countries, filter_areas=filter_areas,
            filter_tools=filter_tools, top_tools=top_tools, upcoming=upcoming, past=past,
            next_event=upcoming[0] if upcoming else None, calendar=calendar, news_group=news_group,
            news_current=news_current, news_past=news_past, news_types=news_types, latest_news=news_current[:3],
            participations=participations, resources=resources,
            as_of_text=fmt_date(datetime.fromisoformat(net["as_of"]).date(), lang, short=True),
        )
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / "index.html").write_text(html, encoding="utf-8")

    (DIST / lang / "feed.xml").write_text(rss(lang, news_current + news_past, lookup), encoding="utf-8")

# ---------- Raíz: redirección por idioma, 404, sitemap, robots ----------
links = " · ".join(f'<a href="{l}/" hreflang="{l}" lang="{l}">{LANG_NATIVE[l]}</a>' for l in LANGS)
(DIST / "index.html").write_text(f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>GECAL</title>
<link rel="canonical" href="{SITE_URL}/es/">
<noscript><meta http-equiv="refresh" content="0;url=es/"></noscript>
<script>
(function(){{var ok={{es:1,en:1,fr:1,pt:1}},s=null;try{{s=localStorage.getItem("gecal-lang")}}catch(e){{}}
var l=s||(navigator.language||"es").slice(0,2).toLowerCase();location.replace((ok[l]?l:"es")+"/"+location.hash)}})();
</script></head>
<body style="font-family:system-ui,sans-serif;padding:2rem"><p>{links}</p></body></html>
""", encoding="utf-8")
(DIST / "404.html").write_text(f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>404 · GECAL</title></head>
<body style="font-family:system-ui,sans-serif;padding:2rem"><h1>404</h1><p><a href="{SITE_URL}/">GECAL</a></p></body></html>
""", encoding="utf-8")

urls = []
for page, folder in PAGES.items():
    for l in LANGS:
        alt = "".join(f'<xhtml:link rel="alternate" hreflang="{x}" href="{SITE_URL}/{x}/{folder + "/" if folder else ""}"/>' for x in LANGS)
        urls.append(f'<url><loc>{SITE_URL}/{l}/{folder + "/" if folder else ""}</loc>{alt}</url>')
(DIST / "sitemap.xml").write_text(
    '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">\n'
    + "\n".join(urls) + "\n</urlset>\n", encoding="utf-8")
(DIST / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITE_URL}/sitemap.xml\n", encoding="utf-8")

print(f"OK: {len(LANGS) * len(PAGES)} páginas en dist/ · {len(members_raw)} perfiles publicados · eventos próximos: {len(upcoming)}"
      f" · novedades: {len(news_current)} vigentes y {len(news_past)} en archivo"
      f" · participaciones: {len(participations)} · recursos: {len(resources)} · SITE_URL={SITE_URL}")
