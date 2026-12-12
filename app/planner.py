"""Ausgewogener Wochenplan ohne KI: Regeln + gewichteter Zufall.

Harte Regeln (werden nur gebrochen, wenn die Rezeptsammlung es nicht anders hergibt):
  * kein Rezept zweimal in der Woche
  * nicht zweimal hintereinander dieselbe Proteinquelle
  * höchstens N-mal rotes Fleisch, mindestens N-mal Fisch, mindestens N-mal vegetarisch/vegan
  * dieselbe Beilage (Nudeln, Reis, ...) höchstens N-mal
Weiche Regeln (fließen in die Punktzahl ein):
  * gut bewertete Rezepte kommen öfter dran
  * Rezepte aus den letzten Wochen werden seltener gewählt
  * unter der Woche werden schnelle Gerichte bevorzugt
  * gleiche Küche an aufeinanderfolgenden Tagen wird vermieden
"""
import json
import random
from datetime import date, timedelta

DEFAULT_RULES = {
    "max_red_meat": 2,
    "min_fish": 1,
    "min_veggie": 2,
    "max_same_carb": 2,
    "quick_weekdays": True,
    "quick_minutes": 35,
    "repeat_weeks": 3,
    "servings": 2,
}

RED_MEAT = {"rind_schwein"}
VEGGIE = {"vegetarisch", "vegan"}


def load_rules(db) -> dict:
    from .db import get_setting

    rules = dict(DEFAULT_RULES)
    try:
        rules.update(json.loads(get_setting(db, "plan_rules", "{}") or "{}"))
    except ValueError:
        pass
    return rules


def _candidates(db) -> list[dict]:
    rows = db.execute(
        """SELECT r.id, r.title, r.protein, r.carb, r.cuisine, r.prep_minutes,
                  AVG(rt.stars) AS avg_rating, COUNT(rt.stars) AS n_ratings, MIN(rt.stars) AS min_rating
           FROM recipes r LEFT JOIN ratings rt ON rt.recipe_id = r.id
           WHERE r.exclude_from_plan = 0
           GROUP BY r.id"""
    ).fetchall()
    return [dict(r) for r in rows]


def _recent_uses(db, before: date, weeks: int) -> dict[int, date]:
    start = before - timedelta(weeks=weeks)
    rows = db.execute(
        "SELECT recipe_id, MAX(day) AS last FROM plan_days WHERE recipe_id IS NOT NULL "
        "AND day >= ? AND day < ? GROUP BY recipe_id",
        (start.isoformat(), before.isoformat()),
    ).fetchall()
    return {r["recipe_id"]: date.fromisoformat(r["last"]) for r in rows}


def _base_weight(rec: dict, day: date, recent: dict, rules: dict) -> float:
    if rec["n_ratings"]:
        # 1 Stern -> praktisch nie, 5 Sterne -> sehr oft
        w = {1: 0.05, 2: 0.3, 3: 1.0, 4: 2.2, 5: 3.5}[round(rec["avg_rating"])]
        if rec["min_rating"] == 1:  # einer mag es gar nicht
            w *= 0.3
    else:
        w = 1.3  # Neues ausprobieren
    if rec["id"] in recent:
        days_ago = (day - recent[rec["id"]]).days
        w *= min(1.0, max(0.05, days_ago / (7 * rules["repeat_weeks"])))
    if rules["quick_weekdays"] and day.weekday() < 5:
        mins = rec["prep_minutes"] or 30
        if mins > rules["quick_minutes"]:
            w *= 0.35
    elif day.weekday() >= 5 and (rec["prep_minutes"] or 0) > 45:
        w *= 1.3  # am Wochenende darf es aufwendiger sein
    return w


def _violations(plan: list[dict | None], rules: dict, final: bool) -> int:
    """Anzahl der Regelverstöße eines (Teil-)Plans."""
    recs = [r for r in plan if r]
    v = 0
    ids = [r["id"] for r in recs]
    v += (len(ids) - len(set(ids))) * 5
    proteins = [r["protein"] for r in recs]
    v += max(0, sum(p in RED_MEAT for p in proteins) - rules["max_red_meat"]) * 2
    carbs = [r["carb"] for r in recs if r["carb"] not in ("sonstiges", "lowcarb")]
    for c in set(carbs):
        v += max(0, carbs.count(c) - rules["max_same_carb"])
    for a, b in zip(plan, plan[1:]):
        if a and b and a["protein"] == b["protein"] and a["protein"] not in VEGGIE:
            v += 1
        if a and b and a["id"] == b["id"]:
            v += 5
    if final:
        v += max(0, rules["min_fish"] - proteins.count("fisch")) * 2
        v += max(0, rules["min_veggie"] - sum(p in VEGGIE for p in proteins)) * 2
    return v


def _score(plan, days, recent, rules) -> float:
    s = 0.0
    for rec, day in zip(plan, days):
        if rec:
            s += _base_weight(rec, day, recent, rules)
    for a, b in zip(plan, plan[1:]):
        if a and b and a["cuisine"] and a["cuisine"] == b["cuisine"]:
            s -= 0.5
    return s


def generate(db, days: list[date], fixed: dict[date, int], exclude: set[int] | None = None,
             attempts: int = 400) -> dict[date, int | None]:
    """Erzeugt einen Plan für `days`. `fixed` enthält festgesetzte Tage (Datum -> Rezept-ID)."""
    rules = load_rules(db)
    all_cands = _candidates(db)
    cands = [c for c in all_cands if c["id"] not in (exclude or set())] or all_cands
    if not cands:
        return {d: fixed.get(d) for d in days}
    by_id = {c["id"]: c for c in all_cands}
    recent = _recent_uses(db, min(days), rules["repeat_weeks"])
    fixed_recs = {d: by_id.get(rid) or _load_one(db, rid) for d, rid in fixed.items()}

    # Jeder Versuch zieht Rezepte gewichtet zufällig. Der erste Plan ohne Regelverstoß wird
    # genommen (so bleibt Abwechslung); sonst der mit den wenigsten Verstößen.
    best, best_key = None, None
    rng = random.Random()
    for _attempt in range(attempts):
        plan: list[dict | None] = [fixed_recs.get(d) for d in days]
        open_idx = [i for i, d in enumerate(days) if d not in fixed]
        rng.shuffle(open_idx)
        for i in open_idx:
            used = {r["id"] for r in plan if r}
            options, weights = [], []
            base_v = _violations(plan, rules, final=False)
            # Mindestanzahlen (Fisch, Veggie) rechtzeitig einplanen
            remaining = sum(1 for r in plan if r is None)
            prots = [r["protein"] for r in plan if r]
            need_fish = max(0, rules["min_fish"] - prots.count("fisch"))
            need_veg = max(0, rules["min_veggie"] - sum(p in VEGGIE for p in prots))
            must = set()
            if need_fish + need_veg >= remaining:
                if need_fish:
                    must.add("fisch")
                if need_veg:
                    must |= VEGGIE
            for c in cands:
                if c["id"] in used and len(cands) > len(days):
                    continue
                plan[i] = c
                extra = _violations(plan, rules, final=False) - base_v
                plan[i] = None
                w = _base_weight(c, days[i], recent, rules) * (0.02 ** extra)
                if must and c["protein"] not in must:
                    w *= 0.02
                options.append(c)
                weights.append(w)
            if options:
                plan[i] = rng.choices(options, weights=weights, k=1)[0]
        key = (_violations(plan, rules, final=True), -_score(plan, days, recent, rules))
        if best_key is None or key < best_key:
            best, best_key = list(plan), key
        if key[0] == 0:
            break
    return {d: (r["id"] if r else None) for d, r in zip(days, best)}


def _load_one(db, rid):
    row = db.execute(
        "SELECT r.id, r.title, r.protein, r.carb, r.cuisine, r.prep_minutes, "
        "AVG(rt.stars) AS avg_rating, COUNT(rt.stars) AS n_ratings, MIN(rt.stars) AS min_rating "
        "FROM recipes r LEFT JOIN ratings rt ON rt.recipe_id = r.id WHERE r.id = ? GROUP BY r.id",
        (rid,),
    ).fetchone()
    return dict(row) if row else None


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())
