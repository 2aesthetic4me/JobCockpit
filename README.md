# JobCockpit – Community Edition

**Version 0.2.0-preview | Rekonstruktion aus dem Entwicklungsarchiv, Stand 30.11.2026**

Lokales Python-Bewerbungsmanagement mit CustomTkinter-Oberfläche, getrennten Profilen, SQLite, Stellenimport, Suchprofilen, Quellenverwaltung, Kalender und Statistik. Erweiterte Suchmodule unterstützen die Übernahme externer Recherche und eine separate Prüfliste. Die mitgelieferten Presets sind auf technische Berufe zugeschnitten, können aber in der GUI angepasst werden.

## Schnellstart unter Windows

1. Python 3.11 oder 3.12 von https://www.python.org/downloads/ installieren (Python Launcher bzw. PATH aktivieren).
2. ZIP vollständig in einen **eigenen, neuen lokalen Ordner** entpacken; nicht über eine vorhandene Installation kopieren.
3. `INSTALLIEREN.bat` ausführen. Internetzugang ist für die Python-Abhängigkeiten erforderlich. Das Skript richtet eine lokale `.venv` ein, testet den Anwendungskern und prüft den GUI-Import.
4. Optional `GUI_TESTEN.bat` für den Starttest mit Wegwerfprofil ausführen. Dann `STARTEN.bat` ausführen. Unter „Neues Profil anlegen“ einen eigenen Namen und ein eigenes Passwort (mindestens 10 Zeichen) wählen. **Altbestand importieren nicht aktivieren.** Die Anwendung legt eine neue leere SQLite-Datenbank automatisch an.
5. Unter Verwaltung → Kandidatenprofil eigene Fähigkeiten, Tools, Zielrollen und Regionen eintragen; Suchprofile erstellen oder anpassen. Unter Quellen & Crawl den Katalog importieren und nur benötigte Quellen bewusst freigeben. Die öffentlichen Board-Beispiele in `quellen/public_boards.json` sind zunächst deaktiviert.

Alternativ: `python -m venv .venv`, `.venv\Scripts\python.exe -m pip install -r requirements.txt`, dann `.venv\Scripts\python.exe app.py`. Keine Adminrechte erforderlich, sofern Python und Schreibrechte vorhanden sind.

## Was enthalten ist

- Originaler JobCockpit-Python-Anwendungskern mit GUI, lokalen Profilen, Bewerbungsstatus, Verlauf, Quellen, Import, Kalender und Statistik.
- 89 öffentliche Katalogeinträge (historische Konfiguration; nicht live geprüft), editierbare Suchprofile und regionale Filter.
- Originale regelbasierte Suche, CSV/JSON-Bridge, optionales LLM-Backend mit eigener Konfiguration.
- Discovery-Pipeline vom 22.11.2026: Kandidaten sammeln, mit eigener Profil-SQL abgleichen, separate Review-Queue pflegen und exportieren.
- Playwright-V5-Liveprüfung für unterstützte JOIN-/Personio-Stellen; ausschließlich auf expliziten CLI-Aufruf, kein Bewerbungsversand.
- Windows-Installations-/Startskripte, Abhängigkeiten, Tests und neutrale Beispieldaten.

## Zwei Betriebsarten: lokal und mit ChatGPT

Die GUI verwaltet lokale Profile; ChatGPT kann dieselbe logische Datenbank als geprüften Drive-Snapshot oder über CSV-Import bearbeiten. **[ChatGPT-/Drive-Einrichtung](docs/CHATGPT_UND_DRIVE.md)** und **[AGENTS.md](AGENTS.md)** sind die neutralen Anleitungen. `tools.cloud_sync` erzeugt/verifiziert leere DBs, prüft Hash/Schema/Integrität, sichert alte Stände und blockiert erkannte Konflikte. Drive-Transfer manuell bzw. per autorisiertem Connector; kein Live-Sync und keine atomare Cloud-Sperre. Exklusive Schreibfenster sind erforderlich.

Mit `tools.neutral_documents` lassen sich eigene Anschreiben, CVs und Nachweise über separate JSON-Eingaben zur PDF-Mappe erzeugen. Das ist eine neue neutrale CLI, kein Ersatz der individuellen Original-BlueFade-Vorlage oder vollständige GUI-Integration. Beispiel und Befehle in der verlinkten Anleitung.

## Eigene Daten und zusätzliche Funktionen

Deine Profildaten liegen unter `profiles/<Profilordner>/`: `jobcockpit.db`, `settings.json`, Dokumente, Tokens und Bewerbungsordner. Die App-Passwortsperre verschlüsselt die Dateien **nicht**. Sichere deinen eigenen Profilordner lokal; niemals auf GitHub veröffentlichen.

**Gmail/Google:** Nur mit eigenem Konto konfigurieren. Bei Bedarf `.venv\Scripts\python.exe -m pip install -r requirements-optional.txt` ausführen und die Einrichtungsdialoge verwenden. Für Google OAuth ist ein eigener OAuth-Client erforderlich. IMAP benötigt ggf. ein eigenes App-Passwort; Zugangsdaten nicht in den Quellcode schreiben. Automatische Mailversender aus älteren Patches sind bewusst nicht enthalten. Die vorhandenen Entwurfsfunktionen werden nur auf Nutzeraktion ausgeführt. Live-Integration ist in dieser Edition nicht getestet.

**KI:** Für die Verwaltung ist kein KI-Abo und kein API-Schlüssel erforderlich. Eigene unterstützte Provider können in den Einstellungen eingerichtet werden; Datenschutz und Kosten beachten. ChatGPT-Recherche kann über CSV/JSON importiert werden. Der manuelle Cloud-Snapshot-Workflow ist dokumentiert; kein Konto, keine Cloud-Automation und kein Hintergrunddienst sind vorkonfiguriert.

**Bewerbungsunterlagen:** Die personenbezogenen BlueFade-/CV-Vorlagen, Unterschriften und Zeugnisse aus dem ursprünglichen Projekt sind absichtlich nicht enthalten. Die alten GUI-Renderer-Adapter benötigen weiterhin eigene kompatible Vorlagenskripte. Der separate neutrale CLI-Renderer funktioniert mit eigenen JSON-Daten und PDF-Nachweisen. Die GUI kann ansonsten die lokalen Jobdaten/Bewerbungsordner verwalten. Eigene fertige PDFs lassen sich mit `tools/merge_pdfs.py` zu einer Mappe zusammenführen. Der automatische Portal-Upload ist in dieser Edition deaktiviert. Manuelle Bewerbungen über die Original-Stellenlinks sind möglich.

## Optionale Kommandozeilen-Werkzeuge

Alle Befehle im entpackten Projektordner ausführen, Windows: `.venv\Scripts\python.exe` statt `python`. Die Pfade in Anführungszeichen sind eigene Dateien; `MEIN_PROFIL` entsprechend ersetzen. Lege zuerst dein Profil in der GUI an.

Offline-Test ohne echte Stellenanfragen:

```powershell
python -m tools.discover_batch_pipeline --db "profiles/MEIN_PROFIL/jobcockpit.db" --queue "data/review_queue.db" --config examples/config.json --no-network --input-json examples/fixture_leads.json --output "data/testbericht.json"
python -m tools.export_review_queue --queue "data/review_queue.db" --output "data/review.json"
```

Die Eingabedatei enthält nur synthetische Beispiele. Die separate Queue ist **nicht** die Bewerbungsdatenbank. Vor einer tatsächlichen Suche `examples/config.json` lokal kopieren und Begriffe/Regionen anpassen, Quellen freigeben und erst dann ohne `--no-network` aufrufen. Ein Score ist keine Eignungsfreigabe. Vollständige offizielle Ausschreibung, Muss-Kriterien und Bewerbbarkeit immer unabhängig prüfen.

Für die unterstützte Browserprüfung zuerst optionale Anforderungen installieren und `python -m playwright install chromium` ausführen. `python -m tools.batch_verify_jobs --help` erläutert die Eingabe. HTTP-Fehler, fehlende Browser oder nicht unterstützte Portale gelten als ungeprüft.

Externe ChatGPT-Recherche: `python -m tools.jobcockpit_agent search --help`; standardmäßig Dry-run. Keine automatische Bewerbung. Für importierte Ergebnisse prüfe Duplikate und die tatsächliche Stelle vor dem Übernehmen.

Eigene PDF-Mappe erzeugen:

```powershell
python -m tools.merge_pdfs --output "meine_mappe.pdf" "Anschreiben.pdf" "Lebenslauf.pdf" "Zeugnisse.pdf"
```

## Tests und Grenzen

Siehe `TESTBERICHT.md`. Die Anwendung wurde aus dem vorhandenen Drive-Quellarchiv rekonstruiert, **nicht** aus einem aktuellen lokalen Windows-Checkout (Rechner offline). Keine garantierte Übereinstimmung mit der zuletzt lokal installierten Version. Das Python-Paket, die frische DB, Profilanlage, Anmeldung, Stellenanlage und Statuswechsel wurden offline geprüft. Der echte GUI-Start unter Windows und Live-Web/Gmail sind noch offen. Das Installationsskript prüft den GUI-Import auf dem Zielgerät. Nicht als produktionsfertige, vollständige Neuimplementierung oder als nachgewiesenen Stand aller historischen Patches behandeln.

## GitHub

Dieses ZIP ist als eigenständiger Quellcode-Stand zur privaten Weitergabe vorgesehen. `.gitignore` schützt gängige lokale Datenpfade vor versehentlichem Commit, ist aber keine Garantie. Ein privates Repository ist für den ersten Test sinnvoll. Vor einer öffentlichen Veröffentlichung: Code- und Lizenzrechte prüfen, Lizenz bewusst auswählen, Secrets/Personendaten nochmals prüfen und GUI-/Live-Tests abschließen. Es wurde keine Open-Source-Lizenz eigenmächtig vergeben. Keine echten Profilordner, SQL-Dateien, Tokens, private PDFs oder Einstellungen hochladen.

Detaillierte Upload-Schritte: [docs/GITHUB.md](docs/GITHUB.md).


## Originalnahes BlueFade-Design (optionale Python-Vorlagen)

Unter [design_examples/bluefade](design_examples/bluefade/README.md) befinden sich personenfreie Ableitungen der ursprünglichen Anschreiben- und Lebenslaufgeneratoren mit JSON-Beispielen. Sie sind separat ausführbar; die vorhandene neutrale Dokumentenerstellung bleibt unverändert.
