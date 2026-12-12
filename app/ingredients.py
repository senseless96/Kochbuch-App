"""Zutaten: Zeilen parsen, Einheiten vereinheitlichen, Supermarkt-Bereiche raten."""
import re

AISLES = [
    "Obst & Gemüse",
    "Fleisch & Fisch",
    "Kühlregal & Milchprodukte",
    "Brot & Backwaren",
    "Nudeln, Reis & Getreide",
    "Konserven & Gläser",
    "Gewürze & Öle",
    "Backzutaten",
    "Tiefkühl",
    "Getränke",
    "Sonstiges",
]

PROTEINS = {
    "rind_schwein": "Rind / Schwein / Lamm",
    "gefluegel": "Geflügel",
    "fisch": "Fisch & Meeresfrüchte",
    "vegetarisch": "Vegetarisch",
    "vegan": "Vegan",
}

CARBS = {
    "pasta": "Nudeln",
    "reis": "Reis",
    "kartoffel": "Kartoffeln",
    "brot": "Brot / Teig",
    "getreide": "Getreide / Hülsenfrüchte",
    "lowcarb": "Low Carb",
    "sonstiges": "Sonstiges",
}

# Einheit -> (Basiseinheit, Faktor)
UNIT_ALIASES = {
    "g": ("g", 1), "gr": ("g", 1), "gramm": ("g", 1),
    "kg": ("g", 1000), "kilo": ("g", 1000), "kilogramm": ("g", 1000),
    "mg": ("g", 0.001),
    "ml": ("ml", 1), "milliliter": ("ml", 1),
    "cl": ("ml", 10), "dl": ("ml", 100),
    "l": ("ml", 1000), "liter": ("ml", 1000),
    "el": ("EL", 1), "esslöffel": ("EL", 1), "essl.": ("EL", 1), "tbsp": ("EL", 1),
    "tl": ("TL", 1), "teelöffel": ("TL", 1), "teel.": ("TL", 1), "tsp": ("TL", 1),
    "prise": ("Prise", 1), "prisen": ("Prise", 1),
    "stück": ("Stück", 1), "stk": ("Stück", 1), "stk.": ("Stück", 1), "st.": ("Stück", 1),
    "bund": ("Bund", 1),
    "dose": ("Dose", 1), "dosen": ("Dose", 1),
    "packung": ("Packung", 1), "packungen": ("Packung", 1), "pck": ("Packung", 1),
    "pck.": ("Packung", 1), "päckchen": ("Packung", 1), "pkg": ("Packung", 1),
    "zehe": ("Zehe", 1), "zehen": ("Zehe", 1),
    "scheibe": ("Scheibe", 1), "scheiben": ("Scheibe", 1),
    "becher": ("Becher", 1),
    "tasse": ("Tasse", 1), "tassen": ("Tasse", 1), "cup": ("Tasse", 1), "cups": ("Tasse", 1),
    "glas": ("Glas", 1), "gläser": ("Glas", 1),
    "handvoll": ("Handvoll", 1),
    "zweig": ("Zweig", 1), "zweige": ("Zweig", 1),
    "msp": ("Msp", 1), "msp.": ("Msp", 1),
}

UNICODE_FRACTIONS = {"½": 0.5, "¼": 0.25, "¾": 0.75, "⅓": 1 / 3, "⅔": 2 / 3, "⅛": 0.125}

AISLE_KEYWORDS = [
    ("Tiefkühl", ["tiefkühl", "tk-", "tk ", "gefroren"]),
    ("Fleisch & Fisch", [
        "hähnchen", "huhn", "hühner", "pute", "puten", "rind", "schwein", "hack", "speck",
        "schinken", "lachs", "thunfisch", "garnele", "shrimp", "fisch", "wurst", "chorizo",
        "lamm", "bacon", "filet", "steak", "kabeljau", "salami",
    ]),
    ("Kühlregal & Milchprodukte", [
        "milch", "sahne", "butter", "käse", "joghurt", "quark", "schmand", "crème", "creme",
        "ei", "eier", "mozzarella", "parmesan", "feta", "frischkäse", "ricotta", "tofu",
        "mascarpone", "skyr", "burrata", "halloumi", "gnocchi",
    ]),
    ("Obst & Gemüse", [
        "zwiebel", "knoblauch", "tomate", "paprika", "zucchini", "karotte", "möhre", "salat",
        "gurke", "spinat", "brokkoli", "blumenkohl", "kartoffel", "süßkartoffel", "lauch",
        "porree", "pilz", "champignon", "zitrone", "limette", "apfel", "banane", "avocado",
        "ingwer", "petersilie", "basilikum", "koriander", "schnittlauch", "dill", "minze",
        "frühlingszwiebel", "lauchzwiebel", "aubergine", "kürbis", "sellerie", "chili",
        "rucola", "beeren", "mango", "rosmarin", "thymian", "kohl", "fenchel", "spargel",
        "erbsen", "mais", "rote bete", "radieschen", "orange", "schalotte", "pak choi",
    ]),
    ("Nudeln, Reis & Getreide", [
        "nudel", "pasta", "spaghetti", "penne", "fusilli", "tagliatelle", "lasagne", "reis",
        "couscous", "bulgur", "quinoa", "linsen", "haferflocken", "risotto", "orzo",
        "ramen", "udon", "glasnudel",
    ]),
    ("Brot & Backwaren", ["brot", "brötchen", "toast", "wrap", "tortilla", "baguette", "naan", "pita"]),
    ("Konserven & Gläser", [
        "passata", "dose", "gehackte tomaten", "tomatenmark", "kokosmilch", "bohnen",
        "gemüsebrühe", "hühnerbrühe", "rinderbrühe", "pizzatomaten", "stückige tomaten",
        "kichererbsen", "brühe", "fond", "pesto", "oliven", "kapern", "senf", "ketchup",
        "mayonnaise", "sojasauce", "sojasoße", "honig", "essig", "sriracha", "currypaste",
    ]),
    ("Gewürze & Öle", [
        "salz", "pfeffer", "öl", "olivenöl", "rapsöl", "sonnenblumenöl", "sesamöl", "kokosöl", "paprikapulver", "curry", "kreuzkümmel", "zimt", "oregano",
        "muskat", "gewürz", "kurkuma", "chiliflocken", "lorbeer", "sesam",
    ]),
    ("Backzutaten", ["mehl", "zucker", "backpulver", "hefe", "vanille", "stärke", "kakao", "schokolade", "natron"]),
    ("Getränke", ["wein", "bier", "saft", "wasser"]),
]


def guess_aisle(name: str) -> str:
    """Längster passender Begriff gewinnt ('Kokosmilch' -> Konserven, nicht Milch)."""
    n = name.lower()
    best, best_len = "Sonstiges", 0
    for aisle, words in AISLE_KEYWORDS:
        for w in words:
            if len(w) <= 2:  # sehr kurze Begriffe nur als ganzes Wort ("Ei", nicht "Reis")
                hit = re.search(rf"\b{re.escape(w)}\b", n) is not None
            else:
                hit = w in n
            if hit and len(w) > best_len:
                best, best_len = aisle, len(w)
    return best


def _parse_number(tok: str) -> float | None:
    tok = tok.strip().replace(",", ".")
    if not tok:
        return None
    if tok in UNICODE_FRACTIONS:
        return UNICODE_FRACTIONS[tok]
    m = re.fullmatch(r"(\d+)?\s*([½¼¾⅓⅔⅛])", tok)
    if m:
        return float(m.group(1) or 0) + UNICODE_FRACTIONS[m.group(2)]
    m = re.fullmatch(r"(\d+)\s+(\d+)/(\d+)", tok)
    if m:
        return int(m.group(1)) + int(m.group(2)) / int(m.group(3))
    m = re.fullmatch(r"(\d+)/(\d+)", tok)
    if m and int(m.group(2)):
        return int(m.group(1)) / int(m.group(2))
    try:
        return float(tok)
    except ValueError:
        return None


_AMOUNT_RE = re.compile(
    r"^\s*(?:ca\.?\s*)?"
    r"((?:\d+\s+\d+/\d+)|(?:\d+/\d+)|(?:\d*\s*[½¼¾⅓⅔⅛])|(?:\d+(?:[.,]\d+)?))"
    r"(?:\s*[-–]\s*(?:\d+(?:[.,]\d+)?))?"
    r"\s*(.*)$"
)


def parse_line(line: str) -> dict | None:
    """'200 g Mehl (Type 405)' -> {amount: 200, unit: 'g', name: 'Mehl', note: 'Type 405'}"""
    line = re.sub(r"^[\s\-•*·▪️✅✔️🔸🔹]+", "", line).strip()
    if not line:
        return None
    amount = None
    rest = line
    m = _AMOUNT_RE.match(line)
    if m:
        amount = _parse_number(m.group(1))
        rest = m.group(2)
    unit = ""
    # Einheit direkt an der Zahl ("200g") oder als nächstes Wort
    m = re.match(r"^([A-Za-zÄÖÜäöüß]+\.?)\s*(.*)$", rest)
    if m and m.group(1).lower() in UNIT_ALIASES and (amount is not None or m.group(1).lower() in ("prise", "etwas")):
        unit = m.group(1)
        rest = m.group(2)
    note = ""
    m = re.search(r"\(([^)]*)\)\s*$", rest)
    if m:
        note = m.group(1).strip()
        rest = rest[: m.start()].strip()
    if "," in rest:
        name, _, extra = rest.partition(",")
        rest = name.strip()
        note = (extra.strip() + (", " + note if note else "")).strip(", ")
    name = rest.strip()
    if not name:
        return None
    unit = normalize_unit_label(unit)
    aisle = guess_aisle(name)
    if unit in ("Dose", "Glas") and aisle in ("Obst & Gemüse", "Sonstiges"):
        aisle = "Konserven & Gläser"
    return {"amount": amount, "unit": unit, "name": name, "note": note, "aisle": aisle}


def parse_lines(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        p = parse_line(line)
        if p:
            out.append(p)
    return out


def normalize_unit_label(unit: str) -> str:
    """Schöne Schreibweise einer Einheit ohne Umrechnung."""
    u = unit.strip().lower()
    if not u:
        return ""
    if u in UNIT_ALIASES:
        base, factor = UNIT_ALIASES[u]
        if factor == 1:
            return base
        return {"kg": "kg", "kilo": "kg", "kilogramm": "kg", "l": "l", "liter": "l",
                "mg": "mg", "cl": "cl", "dl": "dl"}.get(u, unit.strip())
    return unit.strip()


def to_base(amount: float | None, unit: str) -> tuple[float | None, str]:
    u = unit.strip().lower()
    if u in UNIT_ALIASES:
        base, factor = UNIT_ALIASES[u]
        return (amount * factor if amount is not None else None), base
    return amount, unit.strip()


# Singular -> Plural für zählbare Zutaten (nur für Anzeige und Zusammenfassen)
PLURALS = {
    "zwiebel": "zwiebeln", "frühlingszwiebel": "frühlingszwiebeln",
    "lauchzwiebel": "lauchzwiebeln", "schalotte": "schalotten", "tomate": "tomaten",
    "karotte": "karotten", "möhre": "möhren", "kartoffel": "kartoffeln",
    "süßkartoffel": "süßkartoffeln", "zitrone": "zitronen", "limette": "limetten",
    "orange": "orangen", "knoblauchzehe": "knoblauchzehen", "zehe": "zehen", "ei": "eier",
    "eigelb": "eigelb", "eiweiß": "eiweiß", "paprika": "paprika", "paprikaschote": "paprikaschoten",
    "champignon": "champignons", "pilz": "pilze", "gurke": "gurken", "zucchini": "zucchini",
    "aubergine": "auberginen", "avocado": "avocados", "banane": "bananen", "apfel": "äpfel",
    "birne": "birnen", "chilischote": "chilischoten", "chili": "chilis", "peperoni": "peperoni",
    "tortilla": "tortillas", "wrap": "wraps", "brötchen": "brötchen", "baguette": "baguettes",
    "lachsfilet": "lachsfilets", "hähnchenbrustfilet": "hähnchenbrustfilets", "schnitzel": "schnitzel",
    "würstchen": "würstchen", "bratwurst": "bratwürste", "fischstäbchen": "fischstäbchen",
    "lasagneplatte": "lasagneplatten", "nudel": "nudeln", "salat": "salate", "kopfsalat": "kopfsalate",
    "mango": "mangos", "ananas": "ananas", "lorbeerblatt": "lorbeerblätter", "nelke": "nelken",
    "olive": "oliven", "dattel": "datteln", "pfannkuchen": "pfannkuchen", "garnele": "garnelen",
    "dose": "dosen", "packung": "packungen", "scheibe": "scheiben", "prise": "prisen",
    "tasse": "tassen", "glas": "gläser", "zweig": "zweige", "becher": "becher", "bund": "bund",
    "stück": "stück", "handvoll": "handvoll", "msp": "msp", "stange": "stangen", "knolle": "knollen",
}
SINGULARS = {v: k for k, v in PLURALS.items() if v != k}
SINGULARS["knoblauchzehen"] = "knoblauchzehe"


def _match_case(word: str, like: str) -> str:
    return word[:1].upper() + word[1:] if like[:1].isupper() else word


def _last_word_form(name: str, table: dict) -> str:
    """Ändert das letzte Wort ('rote Zwiebel' -> 'rote Zwiebeln'), Groß/klein bleibt."""
    low = name.strip().lower()
    if low in table:
        return _match_case(table[low], name.strip())
    head, _, last = name.strip().rpartition(" ")
    if last.lower() in table:
        return (head + " " if head else "") + _match_case(table[last.lower()], last)
    return name.strip()


def singular(name: str) -> str:
    return _last_word_form(name, SINGULARS)


def plural(name: str) -> str:
    return _last_word_form(name, PLURALS)


def display_name(name: str, amount: float | None, unit: str) -> str:
    """Name passend zur Menge: '1 Zwiebel', '3 Zwiebeln', aber '500 g Zwiebeln' bleibt wie eingegeben."""
    if unit.strip().lower() not in ("", "stück"):
        return name
    if amount is not None and amount > 1.05:
        return plural(singular(name))
    if amount is not None and amount <= 1.05:
        return singular(name)
    return name


def display_unit(unit: str, amount: float | None) -> str:
    """'2 Dose' -> '2 Dosen'"""
    if amount is not None and amount > 1.05 and unit.lower() in PLURALS:
        return _match_case(PLURALS[unit.lower()], unit)
    return unit


def normalize_name(name: str) -> str:
    """Schlüssel zum Zusammenfassen gleicher Zutaten ('Zwiebeln' == 'Zwiebel')."""
    n = re.sub(r"\s+", " ", name.lower().strip())
    n = singular(n)
    return {"knoblauch": "knoblauchzehe", "paprikaschote": "paprika"}.get(n, n)


def format_amount(amount: float | None, unit: str) -> str:
    if amount is None:
        return unit
    if unit == "g" and amount >= 1000:
        amount, unit = amount / 1000, "kg"
    elif unit == "ml" and amount >= 1000:
        amount, unit = amount / 1000, "l"
    if abs(amount - round(amount)) < 0.05:
        s = str(int(round(amount)))
    else:
        s = f"{amount:.2f}".rstrip("0").rstrip(".").replace(".", ",")
    return f"{s} {display_unit(unit, amount)}".strip()
