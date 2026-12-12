"""Abgleich der Einkaufsliste mit einer To-do-Liste in Home Assistant (z. B. der Alexa-Einkaufsliste).

Home Assistant stellt die Alexa-Listen über die Integration „Alexa Devices“ als To-do-Entität
bereit (z. B. todo.einkaufsliste). Das Kochbuch spricht nur mit Home Assistant (REST-API +
langlebiger Zugriffstoken) und nutzt die Dienste todo.get_items / add_item / update_item /
remove_item.

Abgleich in beide Richtungen, mit dem Stand des letzten Abgleichs als Vergleichsbasis:
  * neu im Kochbuch           -> bei Alexa hinzufügen
  * neu bei Alexa             -> im Kochbuch hinzufügen
  * abgehakt / zurückgeholt   -> auf der anderen Seite ebenso (wer sich geändert hat, gewinnt)
  * im Kochbuch gelöscht      -> bei Alexa löschen
  * bei Alexa gelöscht        -> im Kochbuch löschen
"""
import json
import logging
import re
import threading
import time
from datetime import datetime

import httpx

from .db import get_db, get_setting, set_setting
from .ingredients import display_name, format_amount, parse_lines, to_base

log = logging.getLogger("kochbuch.ha")

DETACHED = "-"  # Eintrag wurde bei Alexa entfernt, weil die Liste kein „erledigt“ kennt
PENDING = "?"   # an Alexa gesendet, Home Assistant kennt ihn aber noch nicht (Verzögerung)
PENDING_RETRY_SECONDS = 15 * 60
SYNC_INTERVAL = 30


class HAError(Exception):
    pass


# --------------------------------------------------------------------------- Einstellungen

def load_config(db) -> dict:
    try:
        cfg = json.loads(get_setting(db, "ha_config", "{}") or "{}")
    except ValueError:
        cfg = {}
    cfg.setdefault("url", "")
    cfg.setdefault("token", "")
    cfg.setdefault("entity", "")
    cfg.setdefault("enabled", False)
    cfg.setdefault("push_plan_items", True)
    return cfg


def save_config(db, cfg: dict) -> None:
    set_setting(db, "ha_config", json.dumps(cfg))


def public_status(db) -> dict:
    cfg = load_config(db)
    return {
        "url": cfg["url"], "entity": cfg["entity"], "enabled": cfg["enabled"],
        "push_plan_items": cfg["push_plan_items"], "has_token": bool(cfg["token"]),
        "last_sync": get_setting(db, "ha_last_sync", ""), "last_error": get_setting(db, "ha_last_error", ""),
    }


# --------------------------------------------------------------------------- Home-Assistant-API

class HAClient:
    def __init__(self, url: str, token: str):
        if not url or not token:
            raise HAError("Adresse und Token von Home Assistant fehlen.")
        self.http = httpx.Client(base_url=url.rstrip("/"), timeout=15,
                                 headers={"Authorization": f"Bearer {token}"})

    def close(self):
        self.http.close()

    def _req(self, method: str, path: str, **kw):
        try:
            r = self.http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise HAError(f"Home Assistant nicht erreichbar ({e.__class__.__name__}). Stimmt die Adresse?")
        if r.status_code == 401:
            raise HAError("Home Assistant lehnt den Token ab.")
        if r.status_code >= 400:
            raise HAError(f"Home Assistant meldet Fehler {r.status_code}: {r.text[:200]}")
        return r.json() if r.content else None

    def todo_entities(self) -> list[dict]:
        states = self._req("GET", "/api/states") or []
        return [{"entity_id": s["entity_id"], "name": s.get("attributes", {}).get("friendly_name") or s["entity_id"]}
                for s in states if s["entity_id"].startswith("todo.")]

    def service(self, name: str, data: dict, response: bool = False):
        path = f"/api/services/todo/{name}" + ("?return_response" if response else "")
        return self._req("POST", path, json=data)

    def get_items(self, entity: str) -> list[dict]:
        res = self.service("get_items", {"entity_id": entity, "status": ["needs_action", "completed"]}, True)
        res = res.get("service_response", res) if isinstance(res, dict) else {}
        return (res.get(entity) or {}).get("items", [])

    def add(self, entity: str, summary: str):
        self.service("add_item", {"entity_id": entity, "item": summary})

    def set_status(self, entity: str, uid: str, done: bool):
        self.service("update_item", {"entity_id": entity, "item": uid,
                                     "status": "completed" if done else "needs_action"})

    def remove(self, entity: str, uids: list[str]):
        self.service("remove_item", {"entity_id": entity, "item": uids})


# --------------------------------------------------------------------------- Abgleich

def summary_of(row) -> str:
    """So erscheint ein Eintrag bei Alexa: '3 Zwiebeln', '500 g Hackfleisch', 'Kaffee'."""
    amount = format_amount(row["amount"], row["unit"]) if (row["amount"] or row["unit"]) else ""
    return f"{amount} {display_name(row['name'], row['amount'], row['unit'])}".strip()


def _norm(s) -> str:
    return re.sub(r"[\s.,;:!-]+", "", (s or "").lower())


def _map(db, row_id: int, uid: str, summary: str) -> None:
    db.execute("UPDATE shopping_items SET ha_uid = ?, synced_checked = 0, synced_summary = ?, "
               "ha_pending_at = NULL WHERE id = ?", (uid, summary, row_id))


def _insert_from_remote(db, item: dict) -> None:
    summary = (item.get("summary") or "").strip()
    if not summary:
        return
    parsed = parse_lines(summary)
    p = parsed[0] if parsed else {"name": summary, "amount": None, "unit": "", "aisle": "Sonstiges"}
    amount, unit = to_base(p["amount"], p["unit"])
    name = p["name"][:1].upper() + p["name"][1:]  # Alexa schreibt oft alles klein
    done = int(item.get("status") == "completed")
    db.execute(
        "INSERT INTO shopping_items(name, amount, unit, aisle, detail, checked, manual, ha_uid, "
        "synced_checked, synced_summary) VALUES(?,?,?,?,?,?,1,?,?,?)",
        (name, amount, unit, p["aisle"], "von Alexa", done, item["uid"], done, summary))


def sync_once() -> dict:
    """Ein vollständiger Abgleich. Gibt eine kleine Statistik zurück."""
    with get_db() as db:
        cfg = load_config(db)
    if not (cfg["enabled"] and cfg["entity"]):
        return {"skipped": True}
    stats = {"added_local": 0, "added_remote": 0, "removed_local": 0, "removed_remote": 0, "status": 0}
    ha = HAClient(cfg["url"], cfg["token"])
    entity = cfg["entity"]
    try:
        # 1. Im Kochbuch gelöschte Einträge auch bei Alexa löschen
        with get_db() as db:
            tomb = [r["uid"] for r in db.execute("SELECT uid FROM ha_tombstones")]
        if tomb:
            remote_uids = {i["uid"] for i in ha.get_items(entity)}
            gone = [u for u in tomb if u in remote_uids]
            if gone:
                ha.remove(entity, gone)
                stats["removed_remote"] += len(gone)
            with get_db() as db:
                db.executemany("DELETE FROM ha_tombstones WHERE uid = ?", [(u,) for u in tomb])

        remote = {i["uid"]: i for i in ha.get_items(entity)}
        pending_status: list[tuple[str, bool, int]] = []
        with get_db() as db:
            local = db.execute("SELECT * FROM shopping_items").fetchall()
            known = set()
            for row in local:
                uid = row["ha_uid"]
                if not uid or uid in (DETACHED, PENDING):
                    continue
                known.add(uid)
                item = remote.get(uid)
                if item is None:  # bei Alexa gelöscht oder erledigt-und-entfernt
                    db.execute("DELETE FROM shopping_items WHERE id = ?", (row["id"],))
                    stats["removed_local"] += 1
                    continue
                remote_done = int(item.get("status") == "completed")
                if row["checked"] != row["synced_checked"]:          # im Kochbuch geändert
                    pending_status.append((uid, bool(row["checked"]), row["id"]))
                elif remote_done != row["synced_checked"]:           # bei Alexa geändert
                    db.execute("UPDATE shopping_items SET checked = ?, synced_checked = ? WHERE id = ?",
                               (remote_done, remote_done, row["id"]))
                    stats["status"] += 1
            # 2. Neu bei Alexa -> ins Kochbuch
            pending = {r["id"]: r["synced_summary"] for r in
                       db.execute("SELECT id, synced_summary FROM shopping_items WHERE ha_uid = ?", (PENDING,))}
            for uid, item in remote.items():
                if uid in known:
                    continue
                # ein früher gesendeter Eintrag, der jetzt verspätet auftaucht?
                pid = next((i for i, s in pending.items() if _norm(s) == _norm(item.get("summary"))), None)
                if pid is not None:
                    del pending[pid]
                    _map(db, pid, uid, item.get("summary") or "")
                    stats["added_remote"] += 1
                else:
                    _insert_from_remote(db, item)
                    stats["added_local"] += 1
            # sehr lange wartende Einträge erneut senden (Senden ist wohl fehlgeschlagen)
            db.execute("UPDATE shopping_items SET ha_uid = NULL, ha_pending_at = NULL "
                       "WHERE ha_uid = ? AND ha_pending_at < ?", (PENDING, time.time() - PENDING_RETRY_SECONDS))
            # 3. Neu im Kochbuch -> zu Alexa (Plan-Einträge nur, wenn gewünscht)
            where = "(ha_uid IS NULL)" + ("" if cfg["push_plan_items"] else " AND manual = 1")
            to_push = db.execute(f"SELECT * FROM shopping_items WHERE {where} AND checked = 0").fetchall()

        for uid, done, row_id in pending_status:
            try:
                ha.set_status(entity, uid, done)
                new_uid = uid
            except HAError:
                # Liste kennt kein „erledigt“: abgehakte Einträge stattdessen bei Alexa löschen
                if not done:
                    raise
                ha.remove(entity, [uid])
                new_uid = DETACHED
            with get_db() as db:
                db.execute("UPDATE shopping_items SET synced_checked = ?, ha_uid = ? WHERE id = ?",
                           (int(done), new_uid, row_id))
            stats["status"] += 1

        if to_push:
            for row in to_push:
                ha.add(entity, summary_of(row))
            # Die neuen IDs zuordnen: über den Text, notfalls über die Reihenfolge. Home Assistant
            # kennt neue Alexa-Einträge manchmal erst nach ein paar Sekunden: dann kurz warten und
            # nochmal nachsehen. Was dann noch fehlt, wird beim nächsten Abgleich zugeordnet.
            open_rows = [(row, summary_of(row)) for row in to_push]
            for attempt in range(4):
                if attempt:
                    time.sleep(2)
                after = ha.get_items(entity)
                with get_db() as db:
                    mapped = {r["ha_uid"] for r in db.execute(
                        "SELECT ha_uid FROM shopping_items WHERE ha_uid IS NOT NULL")}
                    fresh = [i for i in after if i["uid"] not in mapped and i["uid"] not in remote]
                    still = []
                    for row, s in open_rows:
                        match = next((i for i in fresh if _norm(i.get("summary")) == _norm(s)), None)
                        if match:
                            fresh.remove(match)
                            _map(db, row["id"], match["uid"], s)
                            stats["added_remote"] += 1
                        else:
                            still.append((row, s))
                    if still and len(still) == len(fresh):  # Alexa hat nur die Schreibweise geändert
                        for (row, s), item in zip(still, fresh):
                            _map(db, row["id"], item["uid"], s)
                            stats["added_remote"] += 1
                        still = []
                open_rows = still
                if not open_rows:
                    break
            if open_rows:
                with get_db() as db:
                    for row, s in open_rows:
                        db.execute("UPDATE shopping_items SET ha_uid = ?, synced_checked = 0, synced_summary = ?, "
                                   "ha_pending_at = ? WHERE id = ?", (PENDING, s, time.time(), row["id"]))
                log.info("%d Einträge noch nicht in Home Assistant sichtbar, werden später zugeordnet", len(open_rows))

        # Im Kochbuch wieder zurückgeholte Einträge, die bei Alexa schon gelöscht wurden, neu senden
        with get_db() as db:
            db.execute("UPDATE shopping_items SET ha_uid = NULL WHERE ha_uid = ? AND checked = 0 "
                       "AND synced_checked = 1", (DETACHED,))
            set_setting(db, "ha_last_sync", datetime.now().strftime("%d.%m.%Y %H:%M:%S"))
            set_setting(db, "ha_last_error", "")
        if any(stats.values()):
            log.info("Abgleich mit Home Assistant: %s", stats)
        return stats
    except HAError as e:
        with get_db() as db:
            set_setting(db, "ha_last_error", str(e))
        raise
    finally:
        ha.close()


def tombstone(db, where: str, args: tuple = ()) -> None:
    """Vor dem lokalen Löschen aufrufen: merkt sich die Alexa-IDs zum Löschen beim nächsten Abgleich."""
    db.execute(f"INSERT OR IGNORE INTO ha_tombstones(uid) SELECT ha_uid FROM shopping_items "
               f"WHERE ha_uid IS NOT NULL AND ha_uid NOT IN ('{DETACHED}', '{PENDING}') AND ({where})", args)


# --------------------------------------------------------------------------- Hintergrund-Thread

_wake = threading.Event()
_lock = threading.Lock()


def trigger() -> None:
    """Nach lokalen Änderungen: bald abgleichen (statt erst in 30 Sekunden)."""
    _wake.set()


def run_now() -> dict:
    with _lock:
        return sync_once()


def _loop():
    while True:
        _wake.wait(SYNC_INTERVAL)
        if _wake.is_set():
            time.sleep(1.5)  # mehrere schnelle Klicks zusammenfassen
            _wake.clear()
        try:
            with _lock:
                sync_once()
        except HAError as e:
            log.warning("Abgleich mit Home Assistant fehlgeschlagen: %s", e)
        except Exception:
            log.exception("Unerwarteter Fehler beim Abgleich mit Home Assistant")


def start_background() -> None:
    threading.Thread(target=_loop, name="ha-sync", daemon=True).start()
