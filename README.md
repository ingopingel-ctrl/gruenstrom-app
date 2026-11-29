# 🌱 Grünstrom Monitor – iPhone Web-App (PWA)

Mobile Web-App für das iPhone (PLZ **20253** / Gebotszone **DE-LU**), kostenlos gehostet über **GitHub Pages** und automatisch **jede Stunde um :19** durch eine GitHub Action aktualisiert.

## Enthalten
* **Live-Jetzt-Ansicht (`⚡ Jetzt`):** Aktueller Ökostrom-Anteil (%), Strom-Ampel, Börsenpreis (ct/kWh), Vergleich zum besten kommenden 2-Std.-Fenster und interaktives 15-Minuten-Profil mit durchgezogener 45-%-Preiskurve.
* **Geräte-Timer-Rechner (`⏱️ Timer`):** Berechnet ab *jetzt* auf die Viertelstunde genau den grünsten/günstigsten Startzeitpunkt inklusive Countdown für die Startzeitvorwahl.
* **Details (`📋 Details`):** Erkannte Grün-Blöcke, Fossil-Phasen und lokaler Netzstatus.

---

## Einrichtung in 4 Schritten (~3 Minuten)

### 1. Neues, öffentliches Repository auf GitHub anlegen
* Erstelle auf GitHub ein neues Repository (z. B. **`gruenstrom-app`**) und wähle **Public** (für kostenloses GitHub Pages erforderlich – dieses Repo enthält **keinerlei Secrets, Passwörter oder E-Mail-Adressen**).

### 2. Alle Dateien aus `gruenstrom-app/` hochladen
Lade den kompletten Inhalt des Ordners `gruenstrom-app/` in die oberste Ebene (`root`) des neuen Repositories hoch (inklusive des versteckten Ordners `.github/workflows/update_data.yml` – auf dem Mac im Finder mit **`Cmd + Shift + .`** sichtbar machen):
* `index.html`
* `manifest.webmanifest`
* `sw.js`
* `icon.svg`, `icon-180.png`, `icon-512.png`
* `fetch_data.py`
* `data/latest.json`
* `.github/workflows/update_data.yml`
* `README.md`

### 3. GitHub Pages einschalten
1. Öffne im neuen Repository **Settings → Pages**.
2. Unter **Build and deployment → Source** wähle **Deploy from a branch**.
3. Wähle **Branch: `main`** und Ordner **`/ (root)`** → **Save**.
4. Deine App-URL erscheint nach ~1 Minute oben auf derselben Seite (z. B. `https://<dein-nutzername>.github.io/gruenstrom-app/`).

### 4. Einmalig testen & auf dem iPhone installieren
1. Gehe in GitHub auf **Actions → Stündliches Grünstrom-Datenupdate (PWA) → Run workflow** (ab jetzt holt GitHub jede Stunde automatisch frische Daten).
2. Öffne deine GitHub-Pages-URL auf dem iPhone in **Safari**.
3. Tippe unten auf **Teilen** → **„Zum Home-Bildschirm“** → **Hinzufügen**.
