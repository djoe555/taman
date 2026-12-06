"""Taman — édition quotidienne du journal audio.

Étapes :
  1. collecte : flux RSS des médias (titres, source, lien), météo (Open-Meteo),
     horaires de prière (AlAdhan), change (open.er-api.com), prix saisis à la main
     dans data/prix.json (carburant, prévision, or) ;
  2. rédaction : pour chaque langue, Claude (API Anthropic) choisit les titres,
     écrit des résumés courts dans ses propres mots et le texte radio de l'édition ;
     sans clé ANTHROPIC_API_KEY, un texte modèle est utilisé ;
  3. voix : un MP3 continu par langue avec ElevenLabs (ELEVENLABS_API_KEY) ou,
     à défaut, avec les voix neuronales Microsoft (edge-tts) ;
  4. publication : data/edition.json pour le site, data/episodes.json,
     podcast/<langue>.xml (flux podcast) et build/audio/<langue>.mp3.

Les MP3 sont publiés comme fichiers d'une release GitHub « edition-AAAA-MM-JJ »
par le workflow, pour ne pas alourdir l'historique git.

Usage : python scripts/edition.py [--no-audio]
"""
from __future__ import annotations

import argparse
import asyncio
import email.utils
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.sax.saxutils import escape

import requests

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config" / "taman.json").read_text(encoding="utf-8"))
DATA = ROOT / "data"
BUILD = ROOT / "build" / "audio"
PODCAST = ROOT / "podcast"
UA = {"User-Agent": "TamanBot/1.0 (+https://djoe555.github.io/taman/)"}
MA_TZ = timezone(timedelta(hours=1))  # heure légale du Maroc (UTC+1)
LANG_NAMES = {"ary": "darija marocaine (écrite en lettres arabes)", "fr": "français",
              "ar": "arabe standard moderne", "en": "anglais", "es": "espagnol"}


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def get_json(url, **params):
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=20)
            r.raise_for_status()
            return r.json()
        except Exception as exc:
            log(f"  échec {url} ({exc})")
            time.sleep(1 + attempt)
    return None


# ---------------------------------------------------------------- collecte

def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    return re.sub(r"[^a-z0-9 ]", "", "".join(c for c in s if not unicodedata.combining(c)))


def clean_html(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = re.sub(r"&nbsp;|&#160;", " ", s)
    s = re.sub(r"&#8217;|&rsquo;", "’", s)
    s = re.sub(r"&amp;", "&", s)
    return re.sub(r"\s+", " ", s).strip()


def collect_news(now: datetime) -> list[dict]:
    import feedparser

    items, seen = [], set()
    for f in CFG["feeds"]:
        try:
            r = requests.get(f["url"], headers=UA, timeout=20)
            r.raise_for_status()
            parsed = feedparser.parse(r.content)
        except Exception as exc:
            log(f"  flux indisponible {f['src']} {f['url']} ({exc})")
            continue
        n = 0
        for e in parsed.entries[:40]:
            title = clean_html(e.get("title", ""))
            src = f["src"]
            if f.get("google") and " - " in title:  # « Titre - Source »
                title, src = title.rsplit(" - ", 1)
            when = e.get("published_parsed") or e.get("updated_parsed")
            ts = datetime(*when[:6], tzinfo=timezone.utc) if when else now
            if now - ts > timedelta(hours=36) or not title or not e.get("link"):
                continue
            key = norm(title)[:80]
            if key in seen:
                continue
            seen.add(key)
            desc = "" if f.get("google") else clean_html(e.get("summary", ""))[:400]
            items.append({"title": title, "src": src, "url": e["link"], "cat": f["cat"],
                          "time": ts.isoformat(), "desc": desc})
            n += 1
        log(f"  flux {f['src']} ({f['cat']}) : {n} articles")
    items.sort(key=lambda x: x["time"], reverse=True)
    out, counts = [], {"maroc": 0, "eco": 0, "sport": 0}
    for it in items:
        cap = {"maroc": 18, "eco": 8, "sport": 8}[it["cat"]]
        if counts[it["cat"]] < cap:
            counts[it["cat"]] += 1
            out.append(it)
    for i, it in enumerate(out):
        it["id"] = i
    return out


def collect_weather() -> list[dict]:
    out = []
    for c in CFG["cities"]:
        d = get_json("https://api.open-meteo.com/v1/forecast", latitude=c["lat"], longitude=c["lon"],
                     daily="weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                     timezone="Africa/Casablanca", forecast_days=3)
        if not d or "daily" not in d:
            continue
        day = d["daily"]
        out.append({"city": c["name"], "ar": c["ar"],
                    "days": [{"date": day["time"][i], "code": day["weather_code"][i],
                              "tmax": round(day["temperature_2m_max"][i]), "tmin": round(day["temperature_2m_min"][i]),
                              "rain": day["precipitation_probability_max"][i]} for i in range(len(day["time"]))]})
    log(f"  météo : {len(out)} villes")
    return out


def collect_prayer(today: str) -> dict:
    d0 = datetime.fromisoformat(today).strftime("%d-%m-%Y")
    out = {}
    for c in CFG["cities"]:
        d = get_json(f"https://api.aladhan.com/v1/timingsByCity/{d0}", city=c["name"].replace("è", "e").replace("â", "a"),
                     country="Morocco", method=CFG["prayer_method"])
        try:
            t = d["data"]["timings"]
            out[c["name"]] = {k: t[k][:5] for k in ("Fajr", "Sunrise", "Dhuhr", "Asr", "Maghrib", "Isha")}
        except Exception:
            continue
    log(f"  prières : {len(out)} villes")
    return out


def collect_fx(prev: list | None) -> list | None:
    d = get_json("https://open.er-api.com/v6/latest/MAD")
    if not d or d.get("result") != "success":
        return None
    old = {c: v for c, v, *_ in (prev or [])}
    out = []
    for c in ("EUR", "USD", "GBP", "SAR"):
        r = d["rates"].get(c)
        if r:
            v = round(1 / r, 2)
            out.append([c, v, round(v - old.get(c, v), 2)])
    log(f"  change : {out}")
    return out


# ---------------------------------------------------------------- textes

MONTHS = {
    "fr": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split(),
    "ar": "يناير فبراير مارس أبريل ماي يونيو يوليوز غشت شتنبر أكتوبر نونبر دجنبر".split(),
    "en": "January February March April May June July August September October November December".split(),
    "es": "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split(),
}


def fmt_date(iso: str, lang: str, year=True) -> str:
    d = datetime.fromisoformat(iso)
    m = MONTHS["ar" if lang in ("ar", "ary") else lang][d.month - 1]
    if lang == "es":
        return f"{d.day} de {m}" + (f" de {d.year}" if year else "")
    return f"{d.day} {m}" + (f" {d.year}" if year else "")


WMO_FR = [((0,), "ciel dégagé"), ((1, 2), "quelques nuages"), ((3,), "couvert"), ((45, 48), "brouillard"),
          (tuple(range(51, 58)), "bruine"), (tuple(range(61, 68)), "pluie"), (tuple(range(71, 78)), "neige"),
          ((80, 81, 82), "averses"), ((95, 96, 99), "orages")]


def wmo_fr(code: int) -> str:
    return next((lab for codes, lab in WMO_FR if code in codes), "variable")


def facts_for(edition: dict) -> dict:
    p = edition["prices"]
    return {
        "date_iso": edition["date"],
        "carburant": {"gasoil_dh_litre": p["fuel"]["gasoil"]["p"], "essence_dh_litre": p["fuel"]["essence"]["p"],
                      "variation_derniere_revision": {"gasoil": p["fuel"]["gasoil"]["d"], "essence": p["fuel"]["essence"]["d"]},
                      "prevision": p["fc"], "chiffres_exemple": p.get("sample", False)},
        "or_gramme_dh": p["gold"],
        "change_dh": {c: v for c, v, *_ in p["fx"]},
        "meteo_aujourdhui": [{"ville": w["city"], "max": w["days"][0]["tmax"], "min": w["days"][0]["tmin"],
                              "ciel": wmo_fr(w["days"][0]["code"]), "pluie_pct": w["days"][0]["rain"]} for w in edition["weather"]],
        "priere_casablanca": edition["prayer"].get("Casablanca"),
    }


SYSTEM = (
    "Tu es le rédacteur en chef de Taman, un journal audio marocain d'information sérieux et chaleureux. "
    "Tu écris uniquement à partir des faits fournis : n'invente aucun fait, chiffre, nom, citation ni résultat. "
    "Tu reformules toujours dans tes propres mots, sans recopier les phrases des médias (jamais plus de 8 mots d'affilée), "
    "et tu cites la source (\"selon Hespress\", etc.). Ton neutre et factuel, sans opinion politique. "
    "Tu réponds uniquement avec un objet JSON valide, sans texte autour."
)


def prompt_for(lang: str, edition: dict) -> str:
    items = [{"id": it["id"], "rubrique": it["cat"], "titre": it["title"], "source": it["src"],
              "extrait": it["desc"][:300]} for it in edition["raw_news"]]
    speech = {
        "ary": "Écris en vraie darija marocaine parlée (pas en arabe standard), en lettres arabes. Écris tous les nombres en toutes lettres en darija (ex. أربعطاش درهم و خمسين سنتيم).",
        "ar": "Écris en arabe standard moderne clair, ton de journal radio marocain. Écris les nombres en toutes lettres.",
        "fr": "Écris en français, ton de flash d'information radio, phrases courtes et naturelles.",
        "en": "Write in English, radio news style, short natural sentences.",
        "es": "Escribe en español, estilo boletín de radio, frases cortas y naturales.",
    }[lang]
    return f"""Langue cible : {LANG_NAMES[lang]}. {speech}
Date de l'édition : {fmt_date(edition['date'], lang)}.

ARTICLES DU JOUR (titres et extraits publiés par les médias) :
{json.dumps(items, ensure_ascii=False)}

DONNÉES DU JOUR :
{json.dumps(facts_for(edition), ensure_ascii=False)}

Produis ce JSON :
{{
  "news": [{{"id": <id d'un article ci-dessus>, "title": "<titre court réécrit dans la langue cible>", "summary": "<1 à 2 phrases dans tes mots, dans la langue cible>"}}],
  "script": "<texte complet lu à l'antenne>"
}}

Règles pour "news" : choisis les 10 articles les plus importants pour le Maroc (rubriques maroc et eco), plus 4 de sport s'il y en a ; pas de doublons ; ne garde que des faits présents dans le titre ou l'extrait.

Règles pour "script" (environ 380 à 450 mots, 3 minutes de lecture) :
- ouverture : « Taman » et la date ;
- l'essentiel de l'actualité (4 à 5 sujets, en citant les sources), puis l'économie et les prix (carburant et prévision, change ; si chiffres_exemple est vrai, dis que les prix du carburant sont indicatifs), puis le sport, puis la météo de quelques grandes villes et l'heure du maghreb à Casablanca ;
- transitions naturelles d'animateur radio, aucune liste à puces, aucun titre, aucun symbole, aucun lien, pas d'abréviations ;
- conclusion courte : « à demain sur Taman »."""


def claude_write(lang: str, edition: dict) -> dict | None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    try:
        import anthropic

        client = anthropic.Anthropic()
        msg = client.messages.create(model=os.environ.get("CLAUDE_MODEL", CFG["claude_model"]), max_tokens=6000,
                                     system=SYSTEM, messages=[{"role": "user", "content": prompt_for(lang, edition)}])
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        data = json.loads(text[text.find("{"): text.rfind("}") + 1])
        by_id = {it["id"]: it for it in edition["raw_news"]}
        news = []
        for n in data.get("news", []):
            it = by_id.get(n.get("id"))
            if it and n.get("title"):
                news.append({"title": n["title"].strip(), "summary": (n.get("summary") or "").strip(), "src": it["src"],
                             "url": it["url"], "cat": it["cat"], "time": it["time"]})
        script = (data.get("script") or "").strip()
        if len(script) < 300:
            raise ValueError("texte radio trop court")
        log(f"  [{lang}] Claude : {len(news)} articles, {len(script)} caractères")
        return {"news": news, "script": script, "writer": "claude"}
    except Exception as exc:
        log(f"  [{lang}] Claude indisponible ({exc}) : texte modèle utilisé")
        return None


def dh(v: float, lang: str) -> str:
    i, c = f"{v:.2f}".split(".")
    c = int(c)
    unit = {"ary": "درهم", "ar": "درهم", "es": "dírhams"}.get(lang, "dirhams")
    if not c:
        return f"{i} {unit}"
    return {"ary": f"{i} درهم و {c} سنتيم", "ar": f"{i} درهم و{c} سنتيما", "es": f"{i} dírhams con {c}"}.get(lang, f"{i} dirhams {c}")


def template_write(lang: str, edition: dict) -> dict:
    """Édition sans IA : prix, météo, prière ; titres seulement en français (lus tels quels)."""
    p, day = edition["prices"], fmt_date(edition["date"], lang)
    g, e = p["fuel"]["gasoil"]["p"], p["fuel"]["essence"]["p"]
    eur = next((v for c, v, *_ in p["fx"] if c == "EUR"), None)
    w = {x["city"]: x["days"][0] for x in edition["weather"]}
    cas, mar = w.get("Casablanca"), w.get("Marrakech")
    magh = (edition["prayer"].get("Casablanca") or {}).get("Maghrib")
    news = [{"title": it["title"], "summary": "", "src": it["src"], "url": it["url"], "cat": it["cat"], "time": it["time"]}
            for it in edition["raw_news"][:14]]
    parts = []
    if lang == "fr":
        parts.append(f"Bonjour et bienvenue sur Taman. Nous sommes le {day}.")
        parts += [f"Selon {it['src']} : {it['title']}." for it in news if it["cat"] != "sport"][:5]
        parts.append(f"Carburant : le gasoil est à {dh(g, lang)} le litre, l'essence à {dh(e, lang)}.")
        if eur: parts.append(f"Un euro vaut {dh(eur, lang)}.")
        if cas: parts.append(f"Météo : {cas['tmax']} degrés à Casablanca" + (f", {mar['tmax']} à Marrakech." if mar else "."))
        if magh: parts.append(f"Le maghreb est à {magh} à Casablanca.")
        parts.append("Bonne journée, et à demain sur Taman.")
    elif lang == "ary":
        parts.append(f"صباح الخير و مرحبا بيكم فثمن. اليوم {day}.")
        parts.append(f"المازوط ب {dh(g, lang)} للتر، و ليصانص ب {dh(e, lang)}.")
        if eur: parts.append(f"الأورو ب {dh(eur, lang)}.")
        if cas: parts.append(f"الطقس: {cas['tmax']} درجة فالدار البيضاء" + (f"، و {mar['tmax']} فمراكش." if mar else "."))
        if magh: parts.append(f"المغرب فالدار البيضاء مع {magh}.")
        parts.append("نهاركم مبروك، و نتلاقاو غدا مع ثمن.")
    elif lang == "ar":
        parts.append(f"صباح الخير ومرحبا بكم في ثمن. اليوم {day}.")
        parts.append(f"سعر لتر الغازوال {dh(g, lang)}، والبنزين {dh(e, lang)}.")
        if eur: parts.append(f"الأورو يساوي {dh(eur, lang)}.")
        if cas: parts.append(f"الطقس: {cas['tmax']} درجة في الدار البيضاء" + (f"، و{mar['tmax']} في مراكش." if mar else "."))
        if magh: parts.append(f"أذان المغرب في الدار البيضاء على الساعة {magh}.")
        parts.append("يوما سعيدا، وإلى الغد مع ثمن.")
    elif lang == "en":
        parts.append(f"Good morning and welcome to Taman. It is {day}.")
        parts.append(f"Fuel: diesel costs {dh(g, lang)} a litre, petrol {dh(e, lang)}.")
        if eur: parts.append(f"One euro is worth {dh(eur, lang)}.")
        if cas: parts.append(f"Weather: {cas['tmax']} degrees in Casablanca" + (f", {mar['tmax']} in Marrakech." if mar else "."))
        if magh: parts.append(f"Maghrib prayer in Casablanca is at {magh}.")
        parts.append("Have a good day, see you tomorrow on Taman.")
    else:
        parts.append(f"Buenos días y bienvenidos a Taman. Hoy es {day}.")
        parts.append(f"Carburante: el gasóleo está a {dh(g, lang)} el litro, la gasolina a {dh(e, lang)}.")
        if eur: parts.append(f"Un euro vale {dh(eur, lang)}.")
        if cas: parts.append(f"El tiempo: {cas['tmax']} grados en Casablanca" + (f", {mar['tmax']} en Marrakech." if mar else "."))
        if magh: parts.append(f"El magrib en Casablanca es a las {magh}.")
        parts.append("Que tengas un buen día, hasta mañana en Taman.")
    return {"news": news if lang == "fr" else [], "script": "\n\n".join(parts), "writer": "template"}


# ---------------------------------------------------------------- voix

def chunks(text: str, limit=1800) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    out, cur = [], ""
    for p in paras:
        while len(p) > limit:  # paragraphe très long : coupe à la fin d'une phrase
            cut = max(p.rfind(". ", 0, limit), p.rfind("، ", 0, limit), p.rfind("? ", 0, limit))
            cut = cut + 1 if cut > 200 else limit
            out.append(p[:cut].strip())
            p = p[cut:].strip()
        if cur and len(cur) + len(p) + 2 > limit:
            out.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        out.append(cur)
    return out


def eleven_tts(parts: list[str], voice: str, folder: Path) -> list[Path] | None:
    key = os.environ.get("ELEVENLABS_API_KEY")
    if not key or not voice:
        return None
    files = []
    for i, text in enumerate(parts):
        body = {"text": text, "model_id": os.environ.get("ELEVEN_MODEL", CFG["eleven_model"]),
                "voice_settings": {"stability": 0.5, "similarity_boost": 0.8, "style": 0.15, "use_speaker_boost": True},
                "previous_text": parts[i - 1][-600:] if i else None,
                "next_text": parts[i + 1][:600] if i + 1 < len(parts) else None}
        for attempt in range(3):
            try:
                r = requests.post(f"https://api.elevenlabs.io/v1/text-to-speech/{voice}",
                                  params={"output_format": "mp3_44100_128"},
                                  headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"},
                                  json=body, timeout=180)
                if r.status_code == 200 and len(r.content) > 2000:
                    f = folder / f"part{i:02d}.mp3"
                    f.write_bytes(r.content)
                    files.append(f)
                    break
                raise RuntimeError(f"HTTP {r.status_code} {r.text[:200]}")
            except Exception as exc:
                log(f"  ElevenLabs essai {attempt + 1} : {exc}")
                if attempt == 2:
                    return None
                time.sleep(3 * (attempt + 1))
    return files


async def edge_tts_parts(parts: list[str], voice: str, folder: Path) -> list[Path] | None:
    try:
        import edge_tts
    except ImportError:
        return None
    files = []
    for i, text in enumerate(parts):
        f = folder / f"part{i:02d}.mp3"
        for attempt in range(3):
            try:
                await edge_tts.Communicate(text, voice).save(str(f))
                if f.stat().st_size > 2000:
                    break
                raise RuntimeError("audio vide")
            except Exception as exc:
                log(f"  edge-tts essai {attempt + 1} : {exc}")
                if attempt == 2:
                    return None
                await asyncio.sleep(2 * (attempt + 1))
        files.append(f)
    return files


def assemble(files: list[Path], out: Path) -> float:
    """Assemble les morceaux en un seul MP3 continu, volume normalisé pour la voiture."""
    lst = out.parent / f"{out.stem}.txt"
    lst.write_text("".join(f"file '{f.resolve()}'\n" for f in files), encoding="utf-8")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ac", "1", "-ar", "44100", "-b:a", "96k", str(out)], check=True)
    lst.unlink()
    secs = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                          capture_output=True, text=True, check=True).stdout.strip()
    return round(float(secs), 1)


def make_audio(lang: str, script: str) -> dict | None:
    v = CFG["voices"][lang]
    text = script[: int(os.environ.get("MAX_TTS_CHARS", CFG["max_tts_chars"]))]
    parts = chunks(text)
    tmp = BUILD / f".{lang}"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    engine, files = "elevenlabs", eleven_tts(parts, v["eleven"], tmp)
    if not files:
        engine, files = "edge", asyncio.run(edge_tts_parts(parts, v["edge"], tmp))
    if not files:
        log(f"  [{lang}] aucune voix disponible")
        return None
    out = BUILD / f"{lang}.mp3"
    secs = assemble(files, out)
    shutil.rmtree(tmp, ignore_errors=True)
    log(f"  [{lang}] audio {engine} : {secs} s, {out.stat().st_size // 1024} Ko")
    return {"file": f"audio/{lang}.mp3", "secs": secs, "bytes": out.stat().st_size, "engine": engine,
            "voice": v["eleven_name"] if engine == "elevenlabs" else v["edge_name"]}


# ---------------------------------------------------------------- podcast

def rfc2822(iso: str) -> str:
    d = datetime.fromisoformat(iso)
    return email.utils.format_datetime(d if d.tzinfo else d.replace(tzinfo=MA_TZ))


def write_feeds(episodes: list[dict]) -> None:
    PODCAST.mkdir(exist_ok=True)
    site, pc = CFG["site_url"], CFG["podcast"]
    email_addr = os.environ.get("PODCAST_EMAIL", "")
    for lang in CFG["langs"]:
        eps = [e for e in episodes if e["lang"] == lang][:30]
        lang_attr = {"ary": "ar-ma", "ar": "ar", "fr": "fr", "en": "en", "es": "es"}[lang]
        items = "".join(f"""
  <item>
   <title>{escape(e['title'])}</title>
   <description>{escape(e['desc'])}</description>
   <pubDate>{rfc2822(e['pub'])}</pubDate>
   <guid isPermaLink="false">taman-{e['date']}-{lang}</guid>
   <enclosure url="{escape(e['url'])}" length="{e['bytes']}" type="audio/mpeg"/>
   <itunes:duration>{int(e['secs'])}</itunes:duration>
   <itunes:explicit>false</itunes:explicit>
  </item>""" for e in eps)
        owner = f"<itunes:owner><itunes:name>{escape(pc['author'])}</itunes:name><itunes:email>{escape(email_addr)}</itunes:email></itunes:owner>" if email_addr else ""
        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:atom="http://www.w3.org/2005/Atom">
 <channel>
  <title>{escape(pc['titles'][lang])}</title>
  <link>{site}</link>
  <atom:link href="{site}podcast/{lang}.xml" rel="self" type="application/rss+xml"/>
  <language>{lang_attr}</language>
  <description>{escape(pc['descriptions'][lang])}</description>
  <itunes:author>{escape(pc['author'])}</itunes:author>
  <itunes:summary>{escape(pc['descriptions'][lang])}</itunes:summary>
  <itunes:image href="{site}podcast/cover.jpg"/>
  <itunes:category text="{pc['category']}"/>
  <itunes:explicit>false</itunes:explicit>
  <itunes:type>episodic</itunes:type>
  {owner}{items}
 </channel>
</rss>
"""
        (PODCAST / f"{lang}.xml").write_text(xml, encoding="utf-8")


EP_TITLE = {"ary": "نشرة {d}", "fr": "Édition du {d}", "ar": "نشرة {d}", "en": "Edition of {d}", "es": "Edición del {d}"}


# ---------------------------------------------------------------- main

def main(no_audio: bool) -> None:
    now = datetime.now(timezone.utc)
    today = now.astimezone(MA_TZ).date().isoformat()
    prix = json.loads((DATA / "prix.json").read_text(encoding="utf-8"))
    prev = {}
    if (DATA / "edition.json").exists():
        prev = json.loads((DATA / "edition.json").read_text(encoding="utf-8"))

    log("Collecte…")
    raw = collect_news(now)
    weather = collect_weather() or prev.get("weather", [])
    prayer = collect_prayer(today) or prev.get("prayer", {})
    fx = collect_fx((prev.get("prices") or {}).get("fx")) or prix["fx"]
    prices = {**prix, "fx": fx}
    edition = {"date": today, "generated_at": now.isoformat(timespec="seconds"), "prices": prices,
               "weather": weather, "prayer": prayer, "raw_news": raw, "news": {}, "scripts": {}, "audio": {}}

    BUILD.mkdir(parents=True, exist_ok=True)
    for f in BUILD.glob("*.mp3"):
        f.unlink()
    log("Rédaction et voix…")
    for lang in CFG["langs"]:
        w = claude_write(lang, edition) or template_write(lang, edition)
        edition["news"][lang] = w["news"]
        edition["scripts"][lang] = w["script"]
        edition.setdefault("writer", {})[lang] = w["writer"]
        if not no_audio:
            a = make_audio(lang, w["script"])
            if a:
                edition["audio"][lang] = a

    # épisodes : URL permanentes vers les fichiers de la release du jour
    episodes = []
    if (DATA / "episodes.json").exists():
        episodes = [e for e in json.loads((DATA / "episodes.json").read_text(encoding="utf-8")) if e["date"] != today]
    for lang, a in edition["audio"].items():
        heads = [n["title"] for n in edition["news"].get(lang, [])[:3]]
        episodes.append({"date": today, "lang": lang, "pub": now.isoformat(timespec="seconds"),
                         "title": EP_TITLE[lang].format(d=fmt_date(today, lang)),
                         "desc": " · ".join(heads) or CFG["podcast"]["descriptions"][lang],
                         "url": f"https://github.com/{CFG['repo']}/releases/download/edition-{today}/{lang}.mp3",
                         "bytes": a["bytes"], "secs": a["secs"]})
    episodes.sort(key=lambda e: e["date"], reverse=True)
    episodes = episodes[: 30 * len(CFG["langs"])]
    (DATA / "episodes.json").write_text(json.dumps(episodes, ensure_ascii=False, indent=1), encoding="utf-8")
    write_feeds(episodes)

    edition.pop("raw_news")
    (DATA / "edition.json").write_text(json.dumps(edition, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"Édition {today} prête : {sum(len(v) for v in edition['news'].values())} articles, audio {list(edition['audio'])}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-audio", action="store_true")
    main(ap.parse_args().no_audio)
