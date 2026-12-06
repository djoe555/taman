"""Génère le bulletin audio quotidien de Taman.

Lit data/prix.json, rédige le bulletin dans 5 langues (darija, français, arabe,
anglais, espagnol), puis produit un MP3 par phrase avec les voix neuronales
de Microsoft (via edge-tts) et un manifeste lu par le site :

    audio/manifest.json
    audio/<langue>/01.mp3, 02.mp3, ...

Usage :
    python scripts/bulletin.py            # génère texte + audio
    python scripts/bulletin.py --dry-run  # texte et manifeste seulement (pas de réseau)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "prix.json"
OUT = ROOT / "audio"

# Voix neuronales : les deux voix arabes sont marocaines (ar-MA).
VOICES = {
    "ary": ("ar-MA-JamalNeural", "Jamal (Maroc)", "+0%"),
    "fr": ("fr-FR-HenriNeural", "Henri", "+0%"),
    "ar": ("ar-MA-MounaNeural", "Mouna (Maroc)", "+0%"),
    "en": ("en-GB-RyanNeural", "Ryan", "+0%"),
    "es": ("es-ES-AlvaroNeural", "Álvaro", "+0%"),
}

MONTHS = {
    "fr": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
           "septembre", "octobre", "novembre", "décembre"],
    # Noms de mois utilisés au Maroc.
    "ar": ["يناير", "فبراير", "مارس", "أبريل", "ماي", "يونيو", "يوليوز", "غشت",
           "شتنبر", "أكتوبر", "نونبر", "دجنبر"],
    "en": ["January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"],
    "es": ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
           "septiembre", "octubre", "noviembre", "diciembre"],
}


def fmt_date(iso: str, lang: str, year: bool = True) -> str:
    d = date.fromisoformat(iso)
    m = MONTHS["ar" if lang in ("ar", "ary") else lang][d.month - 1]
    if lang == "en":
        return f"{d.day} {m} {d.year}" if year else f"{d.day} {m}"
    if lang == "es":
        return f"{d.day} de {m} de {d.year}" if year else f"{d.day} de {m}"
    return f"{d.day} {m} {d.year}" if year else f"{d.day} {m}"


def split_price(v: float) -> tuple[int, int]:
    whole, cents = f"{v:.2f}".split(".")
    return int(whole), int(cents)


def dh(v: float, lang: str) -> str:
    i, c = split_price(v)
    if lang == "ary":
        return f"{i} درهم" if c == 0 else f"{i} درهم و {c} سنتيم"
    if lang == "ar":
        return f"{i} درهم" if c == 0 else f"{i} درهم و{c} سنتيما"
    if lang == "es":
        return f"{i} dírhams" if c == 0 else f"{i} dírhams con {c}"
    return f"{i} dirhams" if c == 0 else f"{i} dirhams {c}"


def cents(v: float, lang: str) -> str:
    n = round(abs(v) * 100)
    return {"ary": f"{n} سنتيم", "ar": f"{n} سنتيما", "es": f"{n} céntimos"}.get(lang, f"{n} centimes")


def trend(v: float, lang: str) -> str:
    """Verbe de la prévision selon le signe (baisse, hausse ou stabilité)."""
    if abs(v) < 0.005:
        return {"fr": "rester stable", "ary": "غادي يبقى بحالو", "ar": "أن يستقر",
                "en": "stay flat", "es": "mantenerse estable"}[lang]
    down = v < 0
    return {
        "fr": "baisser d'environ " if down else "augmenter d'environ ",
        "ary": "غادي ينقص بشي " if down else "غادي يزيد بشي ",
        "ar": "أن ينخفض بحوالي " if down else "أن يرتفع بحوالي ",
        "en": "fall by about " if down else "rise by about ",
        "es": "bajar unos " if down else "subir unos ",
    }[lang] + cents(v, lang)


def lines(d: dict, lang: str) -> list[str]:
    g, e = d["fuel"]["gasoil"]["p"], d["fuel"]["essence"]["p"]
    fc = d["fc"]["gasoil"]
    gold18 = d["gold"]["18"]
    eur = next(x[1] for x in d["fx"] if x[0] == "EUR")
    usd = next(x[1] for x in d["fx"] if x[0] == "USD")
    day, fday = fmt_date(d["date"], lang), fmt_date(d["fc"]["date"], lang, year=False)
    pr = fc["pr"] if fc["d"] < 0 else 100 - fc["pr"]
    t = trend(fc["d"], lang)
    if lang == "fr":
        return [
            f"Bonjour, voici les prix du {day}.",
            f"Carburant : le gasoil est à {dh(g, lang)} le litre, l'essence à {dh(e, lang)}.",
            f"Notre prévision pour le {fday} : le gasoil devrait {t}, avec une probabilité de {pr} pour cent.",
            f"Or : le gramme de 18 carats vaut environ {gold18} dirhams.",
            f"Change : un euro vaut {dh(eur, lang)}, un dollar {dh(usd, lang)}.",
            "Bonne journée, et à demain sur Taman.",
        ]
    if lang == "ary":
        return [
            f"صباح الخير، هادي هي الأسعار ديال {day}.",
            f"المحروقات: المازوط ب {dh(g, lang)} للتر، و ليصانص ب {dh(e, lang)}.",
            f"التوقعات ديالنا ل {fday}: المازوط {t}، و الاحتمال {pr} فالمية.",
            f"الذهب: الغرام ديال 18 قيراط داير بشي {gold18} درهم.",
            f"الصرف: الأورو ب {dh(eur, lang)}، و الدولار ب {dh(usd, lang)}.",
            "نهاركم مبروك، و نتلاقاو غدا مع ثمن.",
        ]
    if lang == "ar":
        return [
            f"صباح الخير، إليكم أسعار يوم {day}.",
            f"المحروقات: سعر لتر الغازوال {dh(g, lang)}، والبنزين {dh(e, lang)}.",
            f"توقعاتنا ليوم {fday}: يرتقب بالنسبة للغازوال {t}، باحتمال {pr} في المئة.",
            f"الذهب: يبلغ سعر غرام عيار 18 حوالي {gold18} درهم.",
            f"الصرف: الأورو يساوي {dh(eur, lang)}، والدولار {dh(usd, lang)}.",
            "يوما سعيدا، وإلى الغد مع ثمن.",
        ]
    if lang == "en":
        return [
            f"Good morning, here are the prices for {day}.",
            f"Fuel: diesel costs {dh(g, lang)} a litre, and petrol {dh(e, lang)}.",
            f"Our forecast for {fday}: diesel should {t}, with a {pr} percent probability.",
            f"Gold: one gram of 18 carat is worth about {gold18} dirhams.",
            f"Exchange: one euro is worth {dh(eur, lang)}, one dollar {dh(usd, lang)}.",
            "Have a good day, see you tomorrow on Taman.",
        ]
    if lang == "es":
        return [
            f"Buenos días, estos son los precios del {day}.",
            f"Carburante: el gasóleo está a {dh(g, lang)} el litro, y la gasolina a {dh(e, lang)}.",
            f"Nuestra previsión para el {fday}: el gasóleo debería {t}, con una probabilidad del {pr} por ciento.",
            f"Oro: el gramo de 18 quilates vale unos {gold18} dírhams.",
            f"Cambio: un euro vale {dh(eur, lang)}, un dólar {dh(usd, lang)}.",
            "Que tengas un buen día, hasta mañana en Taman.",
        ]
    raise ValueError(lang)


async def synth(text: str, voice: str, rate: str, path: Path) -> None:
    import edge_tts  # importé ici pour que --dry-run fonctionne sans la dépendance

    tmp = path.with_suffix(".part")
    for attempt in range(3):
        try:
            await edge_tts.Communicate(text, voice, rate=rate).save(str(tmp))
            if tmp.stat().st_size < 1000:
                raise RuntimeError(f"fichier audio vide pour {voice}")
            tmp.replace(path)
            return
        except Exception as exc:  # réseau instable : on réessaie
            if attempt == 2:
                raise
            print(f"  nouvel essai ({exc})", file=sys.stderr)
            await asyncio.sleep(2 * (attempt + 1))


async def main(dry_run: bool) -> None:
    d = json.loads(DATA.read_text(encoding="utf-8"))
    manifest = {"date": d["date"], "sample": d.get("sample", False), "langs": {}}
    for lang, (voice, label, rate) in VOICES.items():
        texts = lines(d, lang)
        folder = OUT / lang
        files = [f"audio/{lang}/{i:02d}.mp3" for i in range(1, len(texts) + 1)]
        if not dry_run:
            tmp_dir = OUT / f".{lang}.new"
            shutil.rmtree(tmp_dir, ignore_errors=True)
            tmp_dir.mkdir(parents=True)
            for i, text in enumerate(texts, 1):
                print(f"[{lang}] {i}/{len(texts)} {voice}")
                await synth(text, voice, rate, tmp_dir / f"{i:02d}.mp3")
            # Remplacement en bloc : jamais de bulletin à moitié mis à jour.
            shutil.rmtree(folder, ignore_errors=True)
            tmp_dir.rename(folder)
        manifest["langs"][lang] = {"voice": label, "lines": texts, "files": [] if dry_run else files}
    OUT.mkdir(exist_ok=True)
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print("manifest écrit :", OUT / "manifest.json")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="texte et manifeste seulement, sans audio")
    asyncio.run(main(ap.parse_args().dry_run))
