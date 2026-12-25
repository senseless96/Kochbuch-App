"""Kochbuch – FastAPI-Server."""
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, timedelta

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import ha_sync, importer, planner
from .db import IMAGE_DIR, get_db, get_setting, init_db, set_setting
from .ingredients import (AISLES, CARBS, PROTEINS, display_name, display_unit, format_amount,
                          guess_aisle, normalize_name, plural, singular,
                          parse_lines, to_base)
from .net import public_stream

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
log = logging.getLogger("kochbuch")

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
SESSION_COOKIE = "kochbuch_session"
SESSION_DAYS = 180
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"

@asynccontextmanager
async def lifespan(_app):
    init_db()
    ha_sync.start_background()
    yield


app = FastAPI(title="Kochbuch", docs_url=None, redoc_url=None, lifespan=lifespan)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


# =========================================================================== Auth

def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${h.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
        return hmac.compare_digest(calc.hex(), h)
    except ValueError:
        return False


def current_user(request: Request) -> dict:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(401, "Nicht angemeldet")
    with get_db() as db:
        row = db.execute(
            "SELECT u.id, u.username, u.is_admin FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token = ? AND s.created_at > datetime('now', ?)",
            (token, f"-{SESSION_DAYS} days"),
        ).fetchone()
    if not row:
        raise HTTPException(401, "Nicht angemeldet")
    return dict(row)


def admin_user(user: dict = Depends(current_user)) -> dict:
    if not user["is_admin"]:
        raise HTTPException(403, "Nur für Admins")
    return user


def _start_session(response: Response, user_id: int) -> None:
    token = secrets.token_urlsafe(32)
    with get_db() as db:
        db.execute("INSERT INTO sessions(token, user_id) VALUES(?, ?)", (token, user_id))
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=COOKIE_SECURE)


MIN_PASSWORD = 8          # gilt nur für neue Passwörter, bestehende bleiben gültig
MAX_FAILS = 10
FAIL_WINDOW = 15 * 60
_fails: dict[str, list[float]] = {}


def _register_attempt(ip: str) -> None:
    """Zählt jeden Versuch vorab, damit auch parallele Anfragen begrenzt sind."""
    now = time.time()
    recent = [t for t in _fails.get(ip, []) if now - t < FAIL_WINDOW]
    if len(recent) >= MAX_FAILS:
        _fails[ip] = recent
        raise HTTPException(429, "Zu viele Fehlversuche. Bitte 15 Minuten warten.")
    _fails[ip] = recent + [now]


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=1, max_length=200)


class NewCredentials(Credentials):
    password: str = Field(min_length=MIN_PASSWORD, max_length=200)


@app.get("/api/status")
def status(request: Request):
    with get_db() as db:
        n_users = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    user = None
    try:
        user = current_user(request)
    except HTTPException:
        pass
    return {"needs_setup": n_users == 0, "user": user, "ai_enabled": importer.ai_enabled(),
            "ai_model": importer.CLAUDE_MODEL if importer.ai_enabled() else None}


@app.post("/api/setup")
def setup(body: NewCredentials, response: Response):
    with get_db() as db:
        if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
            raise HTTPException(400, "Einrichtung ist bereits erfolgt")
        cur = db.execute("INSERT INTO users(username, password_hash, is_admin) VALUES(?, ?, 1)",
                         (body.username.strip(), hash_password(body.password)))
        uid = cur.lastrowid
    _start_session(response, uid)
    return {"ok": True}


@app.post("/api/login")
def login(body: Credentials, request: Request, response: Response):
    ip = request.client.host if request.client else "?"
    _register_attempt(ip)
    with get_db() as db:
        row = db.execute("SELECT id, password_hash FROM users WHERE username = ?",
                         (body.username.strip(),)).fetchone()
    if not row or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(401, "Benutzername oder Passwort falsch")
    _fails.pop(ip, None)
    _start_session(response, row["id"])
    return {"ok": True}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with get_db() as db:
            db.execute("DELETE FROM sessions WHERE token = ?", (token,))
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


class PasswordChange(BaseModel):
    old_password: str
    new_password: str = Field(min_length=MIN_PASSWORD, max_length=200)


@app.post("/api/me/password")
def change_password(body: PasswordChange, request: Request, user=Depends(current_user)):
    with get_db() as db:
        row = db.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],)).fetchone()
        if not verify_password(body.old_password, row["password_hash"]):
            raise HTTPException(400, "Altes Passwort ist falsch")
        db.execute("UPDATE users SET password_hash = ? WHERE id = ?",
                   (hash_password(body.new_password), user["id"]))
        # alle anderen Geräte abmelden
        db.execute("DELETE FROM sessions WHERE user_id = ? AND token != ?",
                   (user["id"], request.cookies.get(SESSION_COOKIE)))
    return {"ok": True}


@app.get("/api/users")
def list_users(user=Depends(current_user)):
    with get_db() as db:
        rows = db.execute("SELECT id, username, is_admin FROM users ORDER BY id").fetchall()
    return [dict(r) for r in rows]


class NewUser(NewCredentials):
    is_admin: bool = False


@app.post("/api/users")
def create_user(body: NewUser, admin=Depends(admin_user)):
    with get_db() as db:
        try:
            db.execute("INSERT INTO users(username, password_hash, is_admin) VALUES(?, ?, ?)",
                       (body.username.strip(), hash_password(body.password), int(body.is_admin)))
        except Exception:
            raise HTTPException(400, "Benutzername existiert bereits")
    return {"ok": True}


@app.delete("/api/users/{uid}")
def delete_user(uid: int, admin=Depends(admin_user)):
    if uid == admin["id"]:
        raise HTTPException(400, "Du kannst dich nicht selbst löschen")
    with get_db() as db:
        db.execute("DELETE FROM users WHERE id = ?", (uid,))
    return {"ok": True}


# =========================================================================== Stammdaten

@app.get("/api/meta")
def meta(user=Depends(current_user)):
    return {"proteins": PROTEINS, "carbs": CARBS, "aisles": AISLES}


# =========================================================================== Rezepte

class IngredientIn(BaseModel):
    amount: float | None = None
    unit: str = ""
    name: str
    note: str = ""
    aisle: str = "Sonstiges"


class RecipeIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    source_url: str = ""
    image: str = ""          # bereits gespeicherte Bilddatei
    image_url: str = ""      # externes Bild, wird beim Speichern heruntergeladen
    servings: int = Field(2, ge=1, le=50)
    prep_minutes: int | None = None
    protein: str = "vegetarisch"
    carb: str = "sonstiges"
    cuisine: str = ""
    tags: list[str] = []
    steps: str = ""
    notes: str = ""
    exclude_from_plan: bool = False
    ingredients: list[IngredientIn] = []


def _download_image(url: str) -> str:
    try:
        with public_stream(url, {"User-Agent": importer.BROWSER_UA}) as r:
            r.raise_for_status()
            ctype = r.headers.get("content-type", "").split(";")[0]
            ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
                   "image/gif": ".gif"}.get(ctype)
            if not ext:
                return ""
            data = b""
            for chunk in r.iter_bytes():
                data += chunk
                if len(data) > 15 * 1024 * 1024:
                    return ""
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        log.warning("Bild-Download fehlgeschlagen: %s", e)
        return ""
    name = uuid.uuid4().hex + ext
    with open(os.path.join(IMAGE_DIR, name), "wb") as f:
        f.write(data)
    return name


def _safe_image_name(name: str) -> str:
    name = os.path.basename(name or "")
    return name if name and os.path.exists(os.path.join(IMAGE_DIR, name)) else ""


def _web_url(url: str) -> str:
    url = url.strip()
    return url if url.lower().startswith(("http://", "https://")) else ""


def _save_recipe(db, rid: int | None, body: RecipeIn, user_id: int) -> int:
    image = _safe_image_name(body.image)
    if not image and body.image_url.startswith(("http://", "https://")):
        image = _download_image(body.image_url)
    protein = body.protein if body.protein in PROTEINS else "vegetarisch"
    carb = body.carb if body.carb in CARBS else "sonstiges"
    vals = (body.title.strip(), body.description, _web_url(body.source_url), image, body.servings,
            body.prep_minutes, protein, carb, body.cuisine.strip(),
            ", ".join(t.strip() for t in body.tags if t.strip()), body.steps, body.notes,
            int(body.exclude_from_plan))
    if rid is None:
        cur = db.execute(
            "INSERT INTO recipes(title, description, source_url, image, servings, prep_minutes, "
            "protein, carb, cuisine, tags, steps, notes, exclude_from_plan, created_by) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", vals + (user_id,))
        rid = cur.lastrowid
    else:
        old = db.execute("SELECT image FROM recipes WHERE id = ?", (rid,)).fetchone()
        if not old:
            raise HTTPException(404, "Rezept nicht gefunden")
        db.execute(
            "UPDATE recipes SET title=?, description=?, source_url=?, image=?, servings=?, "
            "prep_minutes=?, protein=?, carb=?, cuisine=?, tags=?, steps=?, notes=?, "
            "exclude_from_plan=?, updated_at=datetime('now') WHERE id=?", vals + (rid,))
        if old["image"] and old["image"] != image:
            _remove_image(old["image"])
        db.execute("DELETE FROM ingredients WHERE recipe_id = ?", (rid,))
    for pos, ing in enumerate(body.ingredients):
        if not ing.name.strip():
            continue
        aisle = ing.aisle if ing.aisle in AISLES else guess_aisle(ing.name)
        db.execute(
            "INSERT INTO ingredients(recipe_id, position, amount, unit, name, note, aisle) "
            "VALUES(?,?,?,?,?,?,?)",
            (rid, pos, ing.amount, ing.unit.strip(), ing.name.strip(), ing.note.strip(), aisle))
    return rid


def _remove_image(name: str) -> None:
    path = os.path.join(IMAGE_DIR, os.path.basename(name))
    if os.path.exists(path):
        os.remove(path)


@app.get("/api/recipes")
def list_recipes(q: str = "", protein: str = "", sort: str = "title", user=Depends(current_user)):
    sql = """SELECT r.id, r.title, r.image, r.protein, r.carb, r.cuisine, r.tags, r.prep_minutes,
                    r.created_at, r.exclude_from_plan,
                    ROUND(AVG(rt.stars), 1) AS avg_rating, COUNT(rt.stars) AS n_ratings,
                    (SELECT stars FROM ratings WHERE recipe_id = r.id AND user_id = ?) AS my_rating
             FROM recipes r LEFT JOIN ratings rt ON rt.recipe_id = r.id WHERE 1=1"""
    args: list = [user["id"]]
    if q:
        sql += (" AND (r.title LIKE ? OR r.tags LIKE ? OR r.cuisine LIKE ? OR EXISTS "
                "(SELECT 1 FROM ingredients i WHERE i.recipe_id = r.id AND i.name LIKE ?))")
        args += [f"%{q}%"] * 4
    if protein:
        sql += " AND r.protein = ?"
        args.append(protein)
    sql += " GROUP BY r.id"
    order = {
        "title": "r.title COLLATE NOCASE",
        "rating": "avg_rating IS NULL, avg_rating DESC, r.title COLLATE NOCASE",
        "new": "r.created_at DESC",
        "quick": "r.prep_minutes IS NULL, r.prep_minutes, r.title COLLATE NOCASE",
        "unrated": "my_rating IS NOT NULL, r.created_at DESC",
    }.get(sort, "r.title COLLATE NOCASE")
    sql += f" ORDER BY {order}"
    with get_db() as db:
        rows = db.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/recipes/{rid}")
def get_recipe(rid: int, user=Depends(current_user)):
    with get_db() as db:
        r = db.execute("SELECT * FROM recipes WHERE id = ?", (rid,)).fetchone()
        if not r:
            raise HTTPException(404, "Rezept nicht gefunden")
        ings = db.execute("SELECT amount, unit, name, note, aisle FROM ingredients "
                          "WHERE recipe_id = ? ORDER BY position", (rid,)).fetchall()
        ratings = db.execute("SELECT u.id AS user_id, u.username, rt.stars FROM ratings rt "
                             "JOIN users u ON u.id = rt.user_id WHERE rt.recipe_id = ? "
                             "ORDER BY u.username", (rid,)).fetchall()
        last = db.execute("SELECT MAX(day) FROM plan_days WHERE recipe_id = ? AND day <= ?",
                          (rid, date.today().isoformat())).fetchone()[0]
    out = dict(r)
    out["tags"] = [t.strip() for t in r["tags"].split(",") if t.strip()]
    out["ingredients"] = []
    for i in ings:
        d = dict(i)
        # Formen für die Anzeige, wenn die Portionen im Browser umgerechnet werden
        d["name_one"], d["name_many"] = singular(i["name"]), plural(singular(i["name"]))
        d["unit_many"] = display_unit(i["unit"], 2)
        out["ingredients"].append(d)
    out["ratings"] = [dict(x) for x in ratings]
    out["my_rating"] = next((x["stars"] for x in ratings if x["user_id"] == user["id"]), None)
    stars = [x["stars"] for x in ratings]
    out["avg_rating"] = round(sum(stars) / len(stars), 1) if stars else None
    out["last_planned"] = last
    return out


@app.post("/api/recipes")
def create_recipe(body: RecipeIn, user=Depends(current_user)):
    with get_db() as db:
        rid = _save_recipe(db, None, body, user["id"])
    return {"id": rid}


@app.put("/api/recipes/{rid}")
def update_recipe(rid: int, body: RecipeIn, user=Depends(current_user)):
    with get_db() as db:
        _save_recipe(db, rid, body, user["id"])
    return {"id": rid}


@app.delete("/api/recipes/{rid}")
def delete_recipe(rid: int, user=Depends(current_user)):
    with get_db() as db:
        row = db.execute("SELECT image FROM recipes WHERE id = ?", (rid,)).fetchone()
        db.execute("DELETE FROM recipes WHERE id = ?", (rid,))
    if row and row["image"]:
        _remove_image(row["image"])
    return {"ok": True}


class RatingIn(BaseModel):
    stars: int = Field(ge=0, le=5)  # 0 = Bewertung entfernen


@app.post("/api/recipes/{rid}/rating")
def rate(rid: int, body: RatingIn, user=Depends(current_user)):
    with get_db() as db:
        if body.stars == 0:
            db.execute("DELETE FROM ratings WHERE user_id = ? AND recipe_id = ?", (user["id"], rid))
        else:
            db.execute("INSERT INTO ratings(user_id, recipe_id, stars) VALUES(?,?,?) "
                       "ON CONFLICT(user_id, recipe_id) DO UPDATE SET stars = excluded.stars",
                       (user["id"], rid, body.stars))
    return {"ok": True}


@app.post("/api/upload-image")
async def upload_image(file: UploadFile = File(...), user=Depends(current_user)):
    ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
           "image/gif": ".gif"}.get(file.content_type or "")
    if not ext:
        raise HTTPException(400, "Nur Bilder (JPG, PNG, WebP) sind erlaubt")
    data = await file.read()
    if len(data) > 15 * 1024 * 1024:
        raise HTTPException(400, "Bild ist zu groß (max. 15 MB)")
    name = uuid.uuid4().hex + ext
    with open(os.path.join(IMAGE_DIR, name), "wb") as f:
        f.write(data)
    return {"image": name}


@app.post("/api/recipes/{rid}/image")
async def set_recipe_image(rid: int, file: UploadFile = File(...), user=Depends(current_user)):
    res = await upload_image(file, user)
    with get_db() as db:
        old = db.execute("SELECT image FROM recipes WHERE id = ?", (rid,)).fetchone()
        if not old:
            _remove_image(res["image"])
            raise HTTPException(404, "Rezept nicht gefunden")
        db.execute("UPDATE recipes SET image = ?, updated_at = datetime('now') WHERE id = ?",
                   (res["image"], rid))
    if old["image"]:
        _remove_image(old["image"])
    return res


@app.delete("/api/recipes/{rid}/image")
def delete_recipe_image(rid: int, user=Depends(current_user)):
    with get_db() as db:
        old = db.execute("SELECT image FROM recipes WHERE id = ?", (rid,)).fetchone()
        db.execute("UPDATE recipes SET image = '' WHERE id = ?", (rid,))
    if old and old["image"]:
        _remove_image(old["image"])
    return {"ok": True}


@app.get("/images/{name}")
def get_image(name: str, user=Depends(current_user)):
    path = os.path.join(IMAGE_DIR, os.path.basename(name))
    if not os.path.exists(path):
        raise HTTPException(404)
    return FileResponse(path, headers={"Cache-Control": "private, max-age=31536000, immutable"})


# =========================================================================== Import

class ImportIn(BaseModel):
    url: str = ""
    text: str = ""
    use_ai: bool = True


@app.post("/api/import")
def import_recipe(body: ImportIn, user=Depends(current_user)):
    try:
        return importer.build_draft(body.url, body.text, body.use_ai)
    except importer.ImportError_ as e:
        raise HTTPException(422, str(e))


MAX_PHOTOS = 6


@app.post("/api/import-photos")
async def import_photos(files: list[UploadFile] = File(...), text: str = Form(""),
                        user=Depends(current_user)):
    """Rezept aus Fotos von Kochbuchseiten erkennen."""
    if not files:
        raise HTTPException(400, "Bitte mindestens ein Foto auswählen")
    if len(files) > MAX_PHOTOS:
        raise HTTPException(400, f"Höchstens {MAX_PHOTOS} Fotos auf einmal")
    images = []
    for f in files:
        mt = f.content_type or ""
        if mt not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
            raise HTTPException(400, "Nur Fotos (JPG, PNG, WebP) sind erlaubt")
        data = await f.read()
        if len(data) > 3_700_000:  # Grenze der Claude-API: 5 MB nach Base64-Kodierung
            raise HTTPException(400, "Ein Foto ist zu groß. Bitte über die App aufnehmen, dann wird es verkleinert.")
        images.append((mt, base64.b64encode(data).decode()))
    try:
        return await run_in_threadpool(importer.build_draft_from_photos, images, text)
    except importer.ImportError_ as e:
        raise HTTPException(422, str(e))


class TextIn(BaseModel):
    text: str


@app.post("/api/parse-ingredients")
def parse_ingredients(body: TextIn, user=Depends(current_user)):
    return parse_lines(body.text)


# =========================================================================== Wochenplan

def _week(start: date) -> list[date]:
    return [start + timedelta(days=i) for i in range(7)]


def _parse_day(s: str) -> date:
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise HTTPException(400, "Ungültiges Datum")


@app.get("/api/plan")
def get_plan(start: str = "", user=Depends(current_user)):
    ws = planner.week_start(_parse_day(start) if start else date.today())
    days = _week(ws)
    with get_db() as db:
        rules = planner.load_rules(db)
        rows = db.execute(
            """SELECT p.day, p.recipe_id, p.servings, p.locked, r.title, r.image, r.protein, r.carb,
                      r.prep_minutes, r.cuisine,
                      (SELECT ROUND(AVG(stars),1) FROM ratings WHERE recipe_id = r.id) AS avg_rating
               FROM plan_days p LEFT JOIN recipes r ON r.id = p.recipe_id
               WHERE p.day BETWEEN ? AND ?""",
            (days[0].isoformat(), days[-1].isoformat())).fetchall()
    by_day = {r["day"]: dict(r) for r in rows}
    out = []
    for d in days:
        entry = by_day.get(d.isoformat(), {"day": d.isoformat(), "recipe_id": None,
                                           "servings": rules["servings"], "locked": 0})
        out.append(entry)
    return {"start": ws.isoformat(), "days": out}


class GenerateIn(BaseModel):
    start: str
    days: list[str] | None = None   # nur diese Tage planen (Standard: ganze Woche)
    exclude: list[int] = []         # diese Rezepte nicht wählen (z. B. beim Neu-Würfeln)


@app.post("/api/plan/generate")
def generate_plan(body: GenerateIn, user=Depends(current_user)):
    ws = planner.week_start(_parse_day(body.start))
    all_days = _week(ws)
    with get_db() as db:
        rules = planner.load_rules(db)
        existing = {r["day"]: dict(r) for r in db.execute(
            "SELECT * FROM plan_days WHERE day BETWEEN ? AND ?",
            (all_days[0].isoformat(), all_days[-1].isoformat())).fetchall()}
        wanted = {_parse_day(d) for d in body.days} if body.days else set(all_days)
        fixed = {}
        for d in all_days:
            e = existing.get(d.isoformat())
            if e and e["recipe_id"] and (e["locked"] or d not in wanted):
                fixed[d] = e["recipe_id"]
        plan_days = [d for d in all_days if d in wanted or d in fixed]
        result = planner.generate(db, plan_days, fixed, exclude=set(body.exclude))
        for d, rid in result.items():
            if d in fixed:
                continue
            servings = existing.get(d.isoformat(), {}).get("servings") or rules["servings"]
            db.execute("INSERT INTO plan_days(day, recipe_id, servings, locked) VALUES(?,?,?,0) "
                       "ON CONFLICT(day) DO UPDATE SET recipe_id = excluded.recipe_id",
                       (d.isoformat(), rid, servings))
    return get_plan(ws.isoformat(), user)


class PlanDayIn(BaseModel):
    recipe_id: int | None = None
    servings: int | None = Field(None, ge=1, le=50)
    locked: bool | None = None


@app.put("/api/plan/{day}")
def set_plan_day(day: str, body: PlanDayIn, user=Depends(current_user)):
    d = _parse_day(day)
    with get_db() as db:
        rules = planner.load_rules(db)
        cur = db.execute("SELECT * FROM plan_days WHERE day = ?", (d.isoformat(),)).fetchone()
        cur = dict(cur) if cur else {"recipe_id": None, "servings": rules["servings"], "locked": 0}
        fields = body.model_dump(exclude_unset=True)
        cur.update({k: v for k, v in fields.items() if k != "servings" or v})
        if "recipe_id" in fields and fields["recipe_id"] is None:
            cur["locked"] = 0
        db.execute("INSERT INTO plan_days(day, recipe_id, servings, locked) VALUES(?,?,?,?) "
                   "ON CONFLICT(day) DO UPDATE SET recipe_id=excluded.recipe_id, "
                   "servings=excluded.servings, locked=excluded.locked",
                   (d.isoformat(), cur["recipe_id"], cur["servings"], int(cur["locked"])))
    return {"ok": True}


@app.post("/api/plan/{day}/reroll")
def reroll_day(day: str, user=Depends(current_user)):
    d = _parse_day(day)
    ws = planner.week_start(d)
    with get_db() as db:
        row = db.execute("SELECT recipe_id FROM plan_days WHERE day = ?", (d.isoformat(),)).fetchone()
    exclude = [row["recipe_id"]] if row and row["recipe_id"] else []
    return generate_plan(GenerateIn(start=ws.isoformat(), days=[d.isoformat()], exclude=exclude), user)


@app.get("/api/plan-rules")
def get_rules(user=Depends(current_user)):
    with get_db() as db:
        rules = planner.load_rules(db)
        rules["pantry"] = get_setting(db, "pantry", "Salz, Pfeffer, Wasser")
    return rules


@app.put("/api/plan-rules")
def put_rules(body: dict, user=Depends(current_user)):
    with get_db() as db:
        clean = {}
        for k, default in planner.DEFAULT_RULES.items():
            if k in body:
                v = body[k]
                clean[k] = bool(v) if isinstance(default, bool) else max(0, int(v))
        set_setting(db, "plan_rules", json.dumps(clean))
        if "pantry" in body:
            set_setting(db, "pantry", str(body["pantry"]))
    return get_rules(user)


# =========================================================================== Einkaufsliste

def _shopping_excluded(db) -> set[str]:
    try:
        return set(json.loads(get_setting(db, "shopping_exclude", "[]") or "[]"))
    except ValueError:
        return set()


def _sources(row) -> list[dict]:
    try:
        return json.loads(row["sources"] or "[]")
    except ValueError:
        return []


@app.get("/api/shopping")
def get_shopping(user=Depends(current_user)):
    with get_db() as db:
        rows = db.execute("SELECT * FROM shopping_items ORDER BY checked, aisle, name COLLATE NOCASE"
                          ).fetchall()
        excluded = _shopping_excluded(db)
    out = []
    for r in rows:
        d = dict(r)
        d.pop("sources", None)
        amount, parts = r["amount"], _sources(r)
        if parts and excluded:
            # Rezepte, die gerade ausgefiltert sind, zählen nicht mit
            used = [p for p in parts if p.get("d") not in excluded]
            if not used:
                continue
            if len(used) < len(parts):
                amounts = [p["a"] for p in used if p.get("a") is not None]
                amount = round(sum(amounts), 2) if amounts else None
                titles = []
                for p in used:
                    if p.get("t") and p["t"] not in titles:
                        titles.append(p["t"])
                d["detail"] = ", ".join(titles)
                d["partial"] = True
        d["amount"] = amount
        d["display_amount"] = format_amount(amount, r["unit"]) if (amount or r["unit"]) else ""
        d["display_name"] = display_name(r["name"], amount, r["unit"])
        out.append(d)
    order = {a: i for i, a in enumerate(AISLES)}
    out.sort(key=lambda x: (x["checked"], order.get(x["aisle"], 99), x["name"].lower()))
    return out


@app.get("/api/shopping/recipes")
def shopping_recipes(user=Depends(current_user)):
    """Rezepte, aus denen die aktuelle Liste stammt, mit Filterstatus."""
    with get_db() as db:
        rows = db.execute("SELECT sources FROM shopping_items WHERE manual = 0").fetchall()
        excluded = _shopping_excluded(db)
    found: dict[str, dict] = {}
    for r in rows:
        for p in _sources(r):
            if not p.get("d"):
                continue
            e = found.setdefault(p["d"], {"day": p["d"], "title": p.get("t", ""), "items": 0})
            e["items"] += 1
    out = sorted(found.values(), key=lambda e: e["day"])
    for e in out:
        e["excluded"] = e["day"] in excluded
    return out


class ExcludeIn(BaseModel):
    days: list[str]


@app.put("/api/shopping/exclude")
def shopping_exclude(body: ExcludeIn, user=Depends(current_user)):
    with get_db() as db:
        set_setting(db, "shopping_exclude", json.dumps(sorted(set(body.days))))
    return shopping_recipes(user)


class FromPlanIn(BaseModel):
    start: str
    days: list[str] | None = None


@app.post("/api/shopping/from-plan")
def shopping_from_plan(body: FromPlanIn, user=Depends(current_user)):
    ws = planner.week_start(_parse_day(body.start))
    days = [d.isoformat() for d in _week(ws)]
    if body.days:
        days = [d for d in days if d in set(body.days)]
    with get_db() as db:
        pantry = {normalize_name(p) for p in
                  (get_setting(db, "pantry", "Salz, Pfeffer, Wasser") or "").split(",") if p.strip()}
        rows = db.execute(
            f"""SELECT p.day, p.servings AS want, r.servings AS base, r.title, i.amount, i.unit, i.name, i.aisle
                FROM plan_days p JOIN recipes r ON r.id = p.recipe_id
                JOIN ingredients i ON i.recipe_id = r.id
                WHERE p.day IN ({",".join("?" * len(days))})""", days).fetchall()
        agg: dict[tuple, dict] = {}
        for r in rows:
            key_name = normalize_name(r["name"])
            if key_name in pantry:
                continue
            factor = (r["want"] or r["base"]) / (r["base"] or 1)
            amount, unit = to_base(r["amount"] * factor if r["amount"] is not None else None, r["unit"])
            key = (key_name, unit)
            e = agg.setdefault(key, {"name": r["name"], "amount": None, "unit": unit,
                                     "aisle": r["aisle"], "recipes": [], "parts": {}})
            if amount is not None:
                e["amount"] = (e["amount"] or 0) + amount
            if r["title"] not in e["recipes"]:
                e["recipes"].append(r["title"])
            part = e["parts"].setdefault(r["day"], {"d": r["day"], "t": r["title"], "a": None})
            if amount is not None:
                part["a"] = round((part["a"] or 0) + amount, 2)
        ha_sync.tombstone(db, "manual = 0")
        db.execute("DELETE FROM shopping_items WHERE manual = 0")
        for e in agg.values():
            db.execute("INSERT INTO shopping_items(name, amount, unit, aisle, detail, manual, sources) "
                       "VALUES(?,?,?,?,?,0,?)",
                       (e["name"], round(e["amount"], 2) if e["amount"] is not None else None,
                        e["unit"], e["aisle"], ", ".join(e["recipes"]),
                        json.dumps(list(e["parts"].values()), ensure_ascii=False)))
        set_setting(db, "shopping_exclude", "[]")
    ha_sync.trigger()
    return get_shopping(user)


class ShoppingIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


@app.post("/api/shopping")
def add_shopping(body: ShoppingIn, user=Depends(current_user)):
    parsed = parse_lines(body.name)
    p = parsed[0] if parsed else {"name": body.name, "amount": None, "unit": "", "aisle": "Sonstiges"}
    amount, unit = to_base(p["amount"], p["unit"])
    with get_db() as db:
        db.execute("INSERT INTO shopping_items(name, amount, unit, aisle, manual) VALUES(?,?,?,?,1)",
                   (p["name"], amount, unit, p["aisle"]))
    ha_sync.trigger()
    return get_shopping(user)


class CheckIn(BaseModel):
    checked: bool


@app.patch("/api/shopping/{iid}")
def check_shopping(iid: int, body: CheckIn, user=Depends(current_user)):
    with get_db() as db:
        db.execute("UPDATE shopping_items SET checked = ? WHERE id = ?", (int(body.checked), iid))
    ha_sync.trigger()
    return {"ok": True}


@app.delete("/api/shopping/{iid}")
def delete_shopping(iid: int, user=Depends(current_user)):
    with get_db() as db:
        ha_sync.tombstone(db, "id = ?", (iid,))
        db.execute("DELETE FROM shopping_items WHERE id = ?", (iid,))
    ha_sync.trigger()
    return {"ok": True}


@app.post("/api/shopping/clear")
def clear_shopping(only_checked: bool = True, user=Depends(current_user)):
    with get_db() as db:
        where = "checked = 1" if only_checked else "1 = 1"
        ha_sync.tombstone(db, where)
        db.execute(f"DELETE FROM shopping_items WHERE {where}")
    ha_sync.trigger()
    return get_shopping(user)


# =========================================================================== Home Assistant / Alexa

@app.get("/api/ha")
def ha_status(user=Depends(current_user)):
    with get_db() as db:
        return ha_sync.public_status(db)


class HAConfigIn(BaseModel):
    url: str = ""
    token: str | None = None      # leer lassen = bisherigen Token behalten
    entity: str = ""
    enabled: bool = False
    push_plan_items: bool = True


def _merged_config(body: HAConfigIn) -> dict:
    with get_db() as db:
        cfg = ha_sync.load_config(db)
    cfg.update(url=body.url.strip().rstrip("/"), entity=body.entity.strip(), enabled=body.enabled,
               push_plan_items=body.push_plan_items)
    if body.token:
        cfg["token"] = body.token.strip()
    return cfg


@app.post("/api/ha/entities")
def ha_entities(body: HAConfigIn, admin=Depends(admin_user)):
    """Verbindung testen und die To-do-Listen aus Home Assistant holen."""
    cfg = _merged_config(body)
    try:
        client = ha_sync.HAClient(cfg["url"], cfg["token"])
        try:
            return client.todo_entities()
        finally:
            client.close()
    except ha_sync.HAError as e:
        raise HTTPException(400, str(e))


@app.put("/api/ha")
def ha_save(body: HAConfigIn, admin=Depends(admin_user)):
    cfg = _merged_config(body)
    with get_db() as db:
        old = ha_sync.load_config(db)
        if old["entity"] != cfg["entity"]:
            # andere Liste gewählt: bisherige Zuordnungen gelten nicht mehr
            db.execute("UPDATE shopping_items SET ha_uid = NULL, synced_checked = NULL, synced_summary = NULL")
            db.execute("DELETE FROM ha_tombstones")
        ha_sync.save_config(db, cfg)
        set_setting(db, "ha_last_error", "")
    ha_sync.trigger()
    with get_db() as db:
        return ha_sync.public_status(db)


@app.post("/api/ha/sync")
def ha_sync_now(user=Depends(current_user)):
    try:
        stats = ha_sync.run_now()
    except ha_sync.HAError as e:
        raise HTTPException(400, str(e))
    with get_db() as db:
        return {"stats": stats, **ha_sync.public_status(db)}


# =========================================================================== Frontend

@app.get("/healthz")
def healthz():
    return {"ok": True}


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(os.path.join(STATIC_DIR, "manifest.webmanifest"),
                        media_type="application/manifest+json")


@app.get("/{path:path}")
def spa(path: str):
    if path.startswith("api/"):
        return JSONResponse({"detail": "Nicht gefunden"}, status_code=404)
    return FileResponse(os.path.join(STATIC_DIR, "index.html"),
                        headers={"Cache-Control": "no-cache"})
