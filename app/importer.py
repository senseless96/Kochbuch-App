"""Rezept-Import: Rezept-Webseiten und eingefügter Text.

Ablauf: Rohtext (+ Bild) besorgen -> optional mit Claude strukturieren -> Entwurf
zurückgeben, den der Nutzer im Editor prüft und speichert.
"""
import html
import json
import logging
import os
import re
from urllib.parse import urlparse

import anthropic
import httpx

from .ingredients import AISLES, CARBS, PROTEINS, guess_aisle, parse_lines
from .net import public_stream

log = logging.getLogger("kochbuch.import")

CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


class ImportError_(Exception):
    """Fehler mit einer Meldung, die man dem Nutzer zeigen kann."""


def ai_enabled() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


# --------------------------------------------------------------------------- HTML-Hilfen

def _strip_tags(fragment: str) -> str:
    fragment = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    fragment = re.sub(r"<[^>]+>", "", fragment)
    return html.unescape(fragment).strip()


def _meta(page: str, prop: str) -> str:
    m = re.search(
        rf'<meta[^>]+(?:property|name)=["\']{re.escape(prop)}["\'][^>]+content=["\']([^"\']*)["\']',
        page,
    ) or re.search(
        rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']{re.escape(prop)}["\']',
        page,
    )
    return html.unescape(m.group(1)) if m else ""


# --------------------------------------------------------------------------- Webseiten

def fetch_website(url: str) -> dict:
    """Normale Rezeptseiten (Chefkoch, Blogs, ...) über schema.org-Daten lesen."""
    try:
        with public_stream(url, {"User-Agent": BROWSER_UA, "Accept-Language": "de-DE,de;q=0.9"}) as r:
            r.raise_for_status()
            r.read()
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise ImportError_(f"Die Seite konnte nicht geladen werden ({e}).")
    page = r.text
    data: dict = {"source_url": str(r.url), "image_url": _meta(page, "og:image")}
    try:
        from recipe_scrapers import scrape_html

        s = scrape_html(page, org_url=str(r.url), supported_only=False)

        def safe(fn, default=None):
            try:
                return fn()
            except Exception:
                return default

        data["title"] = safe(s.title, "") or ""
        data["ingredients_lines"] = safe(s.ingredients, []) or []
        data["instructions"] = safe(s.instructions, "") or ""
        data["image_url"] = safe(s.image, "") or data["image_url"]
        data["total_time"] = safe(s.total_time)
        data["yields"] = safe(s.yields, "") or ""
        data["description"] = safe(s.description, "") or ""
    except Exception as e:  # Seite ohne Rezept-Markup
        log.info("recipe-scrapers konnte nichts lesen: %s", e)
    if data.get("ingredients_lines"):
        data["text"] = (
            f"{data.get('title', '')}\n{data.get('description', '')}\n"
            f"Portionen: {data.get('yields', '')}\nZeit: {data.get('total_time') or ''} Minuten\n\n"
            "Zutaten:\n" + "\n".join(data["ingredients_lines"]) +
            "\n\nZubereitung:\n" + data.get("instructions", "")
        )
    else:
        # Kein strukturiertes Rezept: sichtbaren Text an die KI geben
        body = re.sub(r"<(script|style|nav|header|footer)[^>]*>.*?</\1>", " ", page, flags=re.S | re.I)
        body = _strip_tags(body)
        body = re.sub(r"\n\s*\n+", "\n", body)
        data["text"] = (_meta(page, "og:title") + "\n" + body)[:30000]
    return data


# --------------------------------------------------------------------------- Claude

RECIPE_SCHEMA = {
    "type": "object",
    "properties": {
        "is_recipe": {"type": "boolean"},
        "title": {"type": "string"},
        "description": {"type": "string"},
        "servings": {"type": "integer"},
        "prep_minutes": {"type": "integer"},
        "protein": {"type": "string", "enum": list(PROTEINS)},
        "carb": {"type": "string", "enum": list(CARBS)},
        "cuisine": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "ingredients": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "amount": {"anyOf": [{"type": "number"}, {"type": "null"}]},
                    "unit": {"type": "string"},
                    "name": {"type": "string"},
                    "note": {"type": "string"},
                    "aisle": {"type": "string", "enum": AISLES},
                },
                "required": ["amount", "unit", "name", "note", "aisle"],
                "additionalProperties": False,
            },
        },
        "steps": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["is_recipe", "title", "description", "servings", "prep_minutes", "protein",
                 "carb", "cuisine", "tags", "ingredients", "steps"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """Du wandelst Rezepttexte (eingefügte Texte, Social-Media-Beschreibungen mit Emojis, Hashtags \
und Werbung oder Webseiten) in ein sauberes deutsches Rezept für ein privates Kochbuch um.

- Antworte immer auf Deutsch. Übersetze englische Rezepte und rechne US-Maße in metrische \
Einheiten um (cups -> ml oder g, oz -> g, lbs -> g, °F -> °C).
- Zutatennamen: kurz, im Singular, ohne Mengen oder Zubereitungshinweise ("Zwiebel", nicht \
"2 rote Zwiebeln, gewürfelt"). Hinweise wie "gewürfelt" oder "rot" gehören in note.
- unit: g, kg, ml, l, EL, TL, Prise, Stück, Bund, Dose, Packung, Zehe, Scheibe oder leer. \
amount null, wenn keine Menge angegeben ist ("Salz nach Geschmack").
- aisle: der Bereich im Supermarkt, in dem man die Zutat findet.
- steps: einzelne, klare Arbeitsschritte ohne Nummerierung, ohne Emojis und Hashtags.
- servings: Portionen laut Text, sonst eine plausible Schätzung. prep_minutes: Gesamtzeit, \
sonst geschätzt.
- protein: Hauptproteinquelle des Gerichts (rind_schwein, gefluegel, fisch, vegetarisch, vegan). \
carb: Hauptsättigungsbeilage.
- cuisine: Küche in einem Wort (z. B. Italienisch, Asiatisch, Deutsch, Mexikanisch, Orientalisch).
- tags: 0-5 kurze Schlagworte (z. B. "Schnell", "Ofengericht", "Meal Prep", "Scharf").
- description: ein Satz, der das Gericht beschreibt.
- is_recipe: false, wenn der Text gar kein Rezept enthält; dann die übrigen Felder leer lassen.
Erfinde keine Zutaten, die nicht im Text vorkommen."""


PHOTO_HINT = """Die Bilder sind Handyfotos von Seiten aus einem gedruckten Kochbuch oder einer \
Zeitschrift, in der Reihenfolge der Aufnahme. Ein Rezept kann sich über mehrere Seiten \
verteilen (z. B. Zutaten links, Zubereitung rechts): führe alles zu einem Rezept zusammen. \
Sind mehrere Rezepte zu sehen, nimm das, von dem am meisten zu sehen ist. Lies Mengen und \
Einheiten genau ab. Ist etwas unleserlich oder abgeschnitten, rate nicht, sondern lass es weg."""


def structure_with_claude(text: str, images: list[tuple[str, str]] | None = None) -> dict:
    """images: Liste von (MIME-Typ, Base64-Daten)."""
    content: list[dict] = [
        {"type": "image", "source": {"type": "base64", "media_type": mt, "data": b64}}
        for mt, b64 in (images or [])
    ]
    if images:
        content.append({"type": "text", "text": PHOTO_HINT + (
            f"\n\nZusätzliche Hinweise:\n<rezepttext>\n{text}\n</rezepttext>" if text.strip() else "")})
    else:
        content.append({"type": "text", "text": f"<rezepttext>\n{text}\n</rezepttext>"})
    client = anthropic.Anthropic()
    kwargs = dict(
        model=CLAUDE_MODEL,
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": RECIPE_SCHEMA}},
        messages=[{"role": "user", "content": content}],
    )
    try:
        if CLAUDE_MODEL.startswith("claude-haiku"):
            response = client.messages.create(**kwargs)
        else:
            # Server-seitiger Fallback, falls ein Sicherheitsfilter die Anfrage ablehnt
            response = client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs
            )
    except anthropic.AuthenticationError:
        raise ImportError_("Der Claude-API-Key ist ungültig. Prüfe ANTHROPIC_API_KEY.")
    except anthropic.RateLimitError:
        raise ImportError_("Claude-API: zu viele Anfragen. Bitte gleich nochmal versuchen.")
    except anthropic.APIStatusError as e:
        raise ImportError_(f"Claude-API-Fehler ({e.status_code}): {e.message}")
    except anthropic.APIConnectionError:
        raise ImportError_("Claude-API nicht erreichbar. Hat der Server Internet?")

    if response.stop_reason == "refusal":
        raise ImportError_("Claude hat die Verarbeitung dieses Textes abgelehnt.")
    if response.stop_reason == "max_tokens":
        raise ImportError_("Das Rezept war zu lang für die automatische Erkennung.")
    text_out = next((b.text for b in response.content if b.type == "text"), "")
    data = json.loads(text_out)
    usage = response.usage
    log.info("Claude-Import: %s Eingabe-, %s Ausgabe-Tokens", usage.input_tokens, usage.output_tokens)
    data["_usage"] = {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens}
    return data


# --------------------------------------------------------------------------- Ohne KI

def structure_without_ai(text: str, scraped: dict | None = None) -> dict:
    scraped = scraped or {}
    if scraped.get("ingredients_lines"):
        ingredients = parse_lines("\n".join(scraped["ingredients_lines"]))
        steps = [s.strip() for s in (scraped.get("instructions") or "").split("\n") if s.strip()]
        title = scraped.get("title", "")
        servings = int(re.search(r"\d+", scraped.get("yields") or "2").group()) if re.search(
            r"\d+", scraped.get("yields") or "") else 2
        return {
            "is_recipe": True, "title": title, "description": scraped.get("description", "")[:300],
            "servings": servings, "prep_minutes": scraped.get("total_time") or 0,
            "protein": "vegetarisch", "carb": "sonstiges", "cuisine": "", "tags": [],
            "ingredients": ingredients, "steps": steps,
        }
    # Freitext: versuchen, Abschnitte "Zutaten" / "Zubereitung" zu finden
    lines = [l.strip() for l in text.splitlines()]
    lines = [l for l in lines if l and not re.fullmatch(r"(#\S+\s*)+", l)]
    title = lines[0][:120] if lines else ""
    ing_lines, step_lines, mode = [], [], None
    for l in lines[1:]:
        low = l.lower().strip(":*# ")
        if re.match(r"^(zutaten|ingredients|du brauchst|für \d)", low):
            mode = "ing"
            continue
        if re.match(r"^(zubereitung|anleitung|so geht|instructions|method|schritte)", low):
            mode = "steps"
            continue
        if mode == "ing":
            ing_lines.append(l)
        elif mode == "steps":
            step_lines.append(re.sub(r"^\d+[.)]\s*", "", l))
    return {
        "is_recipe": True, "title": title, "description": "", "servings": 2, "prep_minutes": 0,
        "protein": "vegetarisch", "carb": "sonstiges", "cuisine": "", "tags": [],
        "ingredients": parse_lines("\n".join(ing_lines)),
        "steps": step_lines or ([text] if not ing_lines else []),
    }


# --------------------------------------------------------------------------- Einstieg

def build_draft_from_photos(images: list[tuple[str, str]], text: str = "") -> dict:
    """Rezept aus Fotos von Kochbuchseiten (nur mit KI möglich)."""
    if not ai_enabled():
        raise ImportError_("Für das Erkennen von Fotos wird der KI-Import benötigt (ANTHROPIC_API_KEY).")
    data = structure_with_claude(text, images)
    if not data.get("is_recipe"):
        raise ImportError_("Auf den Fotos wurde kein Rezept erkannt. Sind die Seiten scharf und ganz zu sehen?")
    for ing in data.get("ingredients", []):
        if ing.get("aisle") not in AISLES:
            ing["aisle"] = guess_aisle(ing.get("name", ""))
    data["steps_text"] = "\n\n".join(data.pop("steps", []))
    data["source_url"] = ""
    data["image_url"] = ""
    data["raw_text"] = f"({len(images)} Foto{'s' if len(images) != 1 else ''} aus dem Kochbuch)" + (
        "\n" + text if text else "")
    data["used_ai"] = True
    return data


def build_draft(url: str = "", text: str = "", use_ai: bool = True) -> dict:
    scraped: dict = {}
    source_url, image_url = "", ""
    url = (url or "").strip()
    if url:
        if not urlparse(url).scheme:
            url = "https://" + url
        got = fetch_website(url)
        scraped = got
        source_url, image_url = got.get("source_url", url), got.get("image_url", "")
        # zusätzlich eingefügter Text (z. B. aus einem Kommentar) wird angehängt
        text = (got["text"] + ("\n\n" + text if text else "")).strip()
    if not text.strip():
        raise ImportError_("Bitte einen Link oder einen Rezepttext angeben.")

    used_ai = use_ai and ai_enabled()
    if used_ai:
        data = structure_with_claude(text)
        if not data.get("is_recipe"):
            raise ImportError_(
                "In dem Text wurde kein Rezept gefunden. Steht es vielleicht nur im Video? "
                "Dann bitte von Hand eintragen."
            )
    else:
        data = structure_without_ai(text, scraped)

    for ing in data.get("ingredients", []):
        if not ing.get("aisle") or ing["aisle"] not in AISLES:
            ing["aisle"] = guess_aisle(ing.get("name", ""))
    data["steps_text"] = "\n\n".join(data.pop("steps", []))
    data["source_url"] = source_url
    data["image_url"] = image_url
    data["raw_text"] = text
    data["used_ai"] = used_ai
    return data
