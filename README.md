# 🍳 Kochbuch

Privates Kochbuch für den Unraid-Server:

- **Rezepte** per Hand eintragen, als Text einfügen, von Rezept-Webseiten (Chefkoch, Blogs …) übernehmen oder **Kochbuchseiten fotografieren** (KI liest das Rezept ab)
- **Bewertungen** mit 1–5 Sternen, jede Person für sich
- **Wochenplan** (1 Gericht pro Tag), automatisch und ausgewogen, mit Neu-Würfeln und Festsetzen einzelner Tage
- **Einkaufsliste** aus dem Wochenplan: Mengen auf die Portionen umgerechnet, gleiche Zutaten zusammengefasst und nach Supermarkt-Bereichen sortiert. Mehrere Personen können gleichzeitig abhaken.
- **Alexa:** Abgleich mit der Alexa-Einkaufsliste über Home Assistant („Alexa, setz Milch auf die Einkaufsliste“)
- Läuft im Browser und lässt sich auf dem Handy wie eine App auf den Startbildschirm legen

Alles läuft in einem einzigen Docker-Container. Die Daten (SQLite-Datenbank und Bilder) liegen in `/mnt/user/appdata/kochbuch`.

---

## Installation auf Unraid

Das Docker-Image wird bei jeder Änderung im Repository automatisch von GitHub Actions gebaut
und unter `ghcr.io/senseless96/kochbuch-app:latest` veröffentlicht. Auf dem Server muss nichts gebaut werden.

### 1. Image freigeben (einmalig)

Nach dem ersten erfolgreichen Build auf GitHub unter **Packages → kochbuch-app → Package settings**
die Sichtbarkeit auf **Public** stellen. Im Image steckt nur Programmcode, keine Rezepte und kein API-Key.

*Alternativ privat lassen:* Dann sich auf dem Server einmalig anmelden, mit einem GitHub-Token
(Classic, nur Recht `read:packages`):

```bash
docker login ghcr.io -u senseless96
```

### 2. Container anlegen

**Weg A: Unraid-Vorlage (empfohlen)**

Vorlage in das Unraid-Vorlagenverzeichnis laden (Terminal `>_` oben rechts):

```bash
wget -O /boot/config/plugins/dockerMan/templates-user/my-kochbuch.xml \
  https://raw.githubusercontent.com/senseless96/Kochbuch-App/main/unraid-template.xml
```

(Ist das Repository privat, die Datei `unraid-template.xml` stattdessen von GitHub herunterladen und
per Dateimanager dorthin kopieren.)

Dann **Docker → Add Container** → bei *Template* „kochbuch“ wählen. Port und Pfad prüfen,
optional den API-Key eintragen und auf **Apply** klicken.

**Bestehender Container (vorher selbst gebaut):** Im Docker-Tab beim Container **Edit** öffnen, bei
*Repository* `ghcr.io/senseless96/kochbuch-app:latest` eintragen und **Apply** klicken.
Die Daten in `/mnt/user/appdata/kochbuch` bleiben erhalten.

**Weg B: Docker Compose** (Plugin *Docker Compose Manager*)

`docker-compose.yml` anpassen (Port, API-Key) und `docker compose up -d` ausführen.

### 3. Einrichten

Öffne `http://<unraid-ip>:8085`. Beim ersten Aufruf legst du dein Admin-Konto an.
Weitere Personen fügst du unter **Mehr → Benutzer** hinzu.

Auf dem Handy: Seite öffnen und **Zum Startbildschirm hinzufügen** wählen.
Auf Android erscheint das Kochbuch danach auch im **Teilen**-Menü. So lassen sich Rezeptseiten direkt über „Teilen → Kochbuch“ importieren.

### Updates

Jede Änderung auf dem Branch `main` erzeugt nach ein paar Minuten ein neues Image (Tab **Actions** auf GitHub).

- **Von Hand:** Unraid zeigt im Docker-Tab „update ready“ an, dann auf **apply update** klicken.
  (Gegebenenfalls vorher unten auf **Check for Updates** klicken.)
- **Automatisch:** Plugin **CA Auto Update Applications** (Community Apps) installieren, unter
  *Settings → Auto Update Applications → Docker* den Container „kochbuch“ aktivieren und einen nächtlichen Zeitpunkt wählen.
- **Compose:** `docker compose pull && docker compose up -d`

Die Daten bleiben bei Updates erhalten. Zurück zu einer älteren Version: im Repository bei *Repository* statt
`latest` den Commit-Hash als Tag eintragen, z. B. `ghcr.io/senseless96/kochbuch-app:<commit>`.

### Backup

Es genügt, den Ordner `/mnt/user/appdata/kochbuch` zu sichern, zum Beispiel mit dem Plugin *Appdata Backup*.

---

## KI-Import (optional)

Ohne KI erkennt die App Zutaten mit einfachen Regeln. Das klappt bei sauber formatierten Texten und bei Rezept-Webseiten gut.
Bei chaotischen Texten (Emojis, englische Cups, Fließtext) lohnt sich die KI.
Sie liefert saubere Zutaten mit Mengen, Arbeitsschritte, Kategorien, eine Übersetzung ins Deutsche und die Umrechnung von US-Einheiten.

**Einrichten:**

1. Unter <https://platform.claude.com> ein Konto anlegen, Guthaben aufladen (5 $ reichen lange) und einen API-Key erstellen.
2. Den Key im Container als `ANTHROPIC_API_KEY` eintragen und den Container neu starten.

**Fotos aus Kochbüchern:** Unter *Rezept hinzufügen → Aus einem Kochbuch fotografieren* eine oder mehrere Seiten fotografieren (bis zu 6). Die Fotos werden auf dem Handy verkleinert und an die KI geschickt. Ein Foto kostet zusätzlich etwa 2.000 Eingabe-Tokens (mit Haiku weniger als 0,1 Cent, mit Opus etwa 1 Cent).

**Kosten:** Die KI wird *nur beim Import* benutzt. Wochenplan und Einkaufsliste verbrauchen **keine** Tokens.

| | pro Rezept (ca.) | 5 Rezepte / Woche | 100 Rezepte (Erstbefüllung) |
|---|---|---|---|
| Tokens | ~2.000–3.000 Eingabe, ~1.000–2.000 Ausgabe | ~20.000 | ~400.000 |
| `claude-opus-5-5` (Standard, am genauesten) | ~3–5 Cent | ~20 Cent | ~4 $ |
| `claude-haiku-5-5` (sehr günstig) | ~0,1 Cent | < 1 Cent | ~10 Cent |

Das Modell stellst du über die Variable `CLAUDE_MODEL` ein. Die tatsächlich verbrauchten Tokens jedes Imports stehen im Container-Log.

---

## Alexa-Einkaufsliste (über Home Assistant)

Das Kochbuch gleicht seine Einkaufsliste in beide Richtungen mit der Alexa-Einkaufsliste ab:
- Was ihr per Sprache hinzufügt („Alexa, setz Milch auf die Einkaufsliste“), erscheint im Kochbuch.
- Was ihr im Kochbuch hinzufügt (auch die Zutaten aus dem Wochenplan), erscheint bei Alexa.
- Abhaken und Löschen wirken auf beiden Seiten.

Der Abgleich läuft alle 30 Sekunden, nach jeder Änderung im Kochbuch und beim Öffnen der Einkaufsliste.

**Voraussetzungen**

- Home Assistant **2026.7 oder neuer** mit der offiziellen Integration **Alexa Devices**. Sie stellt die Alexa-Listen als To-do-Listen bereit.
  Prüfen: In Home Assistant unter *Einstellungen → Geräte & Dienste → Entitäten* nach `todo.` suchen. Dort muss die Alexa-Einkaufsliste auftauchen.
- Das Kochbuch muss Home Assistant im Netzwerk erreichen, z. B. `http://192.168.1.10:8123`. Vom Internet aus muss nichts erreichbar sein.

**Einrichten**

1. In Home Assistant: Profil (unten links) → *Sicherheit* → *Langlebige Zugriffstoken* → *Token erstellen*, z. B. mit dem Namen „Kochbuch“. Den Token kopieren.
2. Im Kochbuch: *Mehr* → *Alexa-Einkaufsliste*. Adresse und Token eintragen, dann **Verbindung testen & Listen laden**.
3. Die Alexa-Einkaufsliste auswählen, **Abgleich aktiv** ankreuzen und speichern.

Beim ersten Abgleich werden beide Listen zusammengeführt. Nichts wird gelöscht.

**Hinweise**

- Mit „Zutaten aus dem Wochenplan auch an Alexa senden“ legst du fest, ob nur eure eigenen Einträge oder auch die Zutaten aus dem Plan bei Alexa landen.
- Erzeugt ihr die Liste neu aus dem Wochenplan, werden die alten Plan-Zutaten auch bei Alexa ersetzt. Eigene Einträge und Einträge von Alexa bleiben.
- Falls die Alexa-Liste kein „erledigt“ kennt, wird ein im Kochbuch abgehakter Eintrag bei Alexa gelöscht.
- Sollte die Alexa-Integration in Home Assistant einmal nicht funktionieren, läuft das Kochbuch normal weiter. Unter *Mehr* steht dann die Fehlermeldung.

## So funktioniert der Wochenplan

Die Regeln lassen sich im Wochenplan über ⚖️ anpassen:

- höchstens **2×** rotes Fleisch, mindestens **1×** Fisch und mindestens **2×** vegetarisch oder vegan pro Woche
- dieselbe Beilage (Nudeln, Reis, Kartoffeln …) höchstens **2×** pro Woche
- nicht zweimal hintereinander dieselbe Proteinquelle oder dieselbe Küche
- **gut bewertete** Rezepte kommen öfter dran. Rezepte, die jemand mit 1 Stern bewertet hat, praktisch nie. Unbewertete Rezepte werden zum Ausprobieren eingestreut.
- was in den letzten **3 Wochen** dran war, wird seltener gewählt
- unter der Woche werden **schnelle Gerichte** (≤ 35 min) bevorzugt
- Zutaten, die immer im Vorrat sind (Salz, Pfeffer …), landen nicht auf der Einkaufsliste

Pro Tag kannst du:
- 🎲 einen Tag neu würfeln
- 🔒 einen Tag festsetzen, damit er beim Neuplanen erhalten bleibt
- ☰ selbst ein Rezept auswählen
- 👥 die Portionen anpassen

Damit der Plan wirklich ausgewogen ist, sollten bei jedem Rezept **Protein** und **Beilage** stimmen.
Beim KI-Import werden beide automatisch gesetzt.

---

## Sicherheit

Die App ist für das Heimnetz gedacht. Du kannst sie auch von unterwegs erreichbar machen.
Nutze dafür einen VPN-Zugang wie WireGuard oder Tailscale, oder einen Reverse Proxy mit HTTPS (z. B. Nginx Proxy Manager).
Beim Reverse Proxy zusätzlich `COOKIE_SECURE=true` setzen.

## Technik

- Python 3.13, FastAPI, SQLite, Oberfläche in reinem HTML/CSS/JS (kein Build-Schritt)
- Daten: `/data/kochbuch.db`, Bilder unter `/data/images/`
- Umgebungsvariablen: `ANTHROPIC_API_KEY`, `CLAUDE_MODEL`, `TZ`, `COOKIE_SECURE`, `LOG_LEVEL`

Lokal starten ohne Docker:

```bash
pip install -r requirements.txt
DATA_DIR=./data uvicorn app.main:app --reload --port 8080
```

## Android-App

Im Ordner `android/` liegt eine kleine Android-App, die das Kochbuch ohne Browserleiste öffnet.
Sie wird bei jeder Änderung in `android/` von GitHub Actions gebaut und als **Release** veröffentlicht
(`Kochbuch.apk` unter *Releases*).

- Beim ersten Start die Server-Adresse eingeben, z. B. `http://192.168.178.20:8085`.
- Kamera und Galerie funktionieren beim Foto-Import und beim Rezeptbild.
- Rezeptlinks lassen sich über **Teilen → Kochbuch** importieren.
- Nach unten ziehen lädt die Seite neu.
- Die App meldet sich, wenn auf GitHub eine neue Version liegt.

Der Signaturschlüssel liegt nicht im Repository, sondern als GitHub-Secret
(*Settings → Secrets and variables → Actions*): `ANDROID_KEYSTORE` (Keystore als Base64) und
`ANDROID_KEYSTORE_PASSWORD`. Nur mit demselben Schlüssel lassen sich neue Versionen über die alte installieren.
Den Keystore zusätzlich sicher aufbewahren (z. B. im Passwortmanager).
