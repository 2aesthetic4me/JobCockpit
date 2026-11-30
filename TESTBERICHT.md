# Testbericht – JobCockpit Community Edition 0.2.0-preview (30.11.2026)

## Herkunft und Korrekturen
- Basis: Community Edition 0.1.0-preview, rekonstruiert aus dem Drive-Entwicklungsarchiv vom 02.11. (Suchkern 30.10.) und ausgewählten Patches V4/V5 und Discovery vom 22.11. Keine unverifizierte Behauptung, dass alle Änderungen des lokalen Windows-Clients enthalten sind.
- Im 0.1.0-ZIP fehlten sechs Originalmodule unter `jobcockpit/profiles/`, obwohl die vorherige Arbeitskopie getestet war. Module aus dem Suchkern wiederhergestellt. `.gitignore` nun `/profiles/` statt `profiles/`, um die Quellcode-Unterstruktur nicht versehentlich auszuschließen. Kein privater Profilbestand importiert.
- Neu: `tools.cloud_sync` (Hash-/Schema-/Integritätsprüfung, Erstbindung, Pull mit Backup, Upload-Kandidat, Readback), `AGENTS.md`, generische ChatGPT-/Drive-Anleitung, `tools.neutral_documents` mit JSON-Beispielen, echte GUI-Smoke-CLI, GUI_TESTEN.bat, CI-Matrix Windows/Linux, GitHub-Anleitung.
- Cloud-Sync ist **manuell orchestriert**. Kein API-Upload im CLI, keine serverseitige atomare Schreibsperre. Exklusives Schreibfenster notwendig. Der Hash-Abgleich verhindert erkannte, nicht alle denkbaren Race Conditions. Kein Merge bei Konflikt. Dokumentgenerator eigenständige CLI, keine vollständige Einbindung in bisherige GUI-Renderer.

## Prüfungen in der Arbeitskopie und der ausgelieferten ZIP
- Python 3.13 (Linux-Container). `python -m tools.community_check`: PASS. Leeres Profil, Login, Datenbank- und Fremdschlüsselintegrität, Presenter, manuelle Stelle, Statushistorie, 89 Quellenkatalogeinträge.
- `python -m pytest -q -rs`: **104 bestanden, 18 übersprungen, 0 fehlgeschlagen**. Sieben zusätzliche Tests für Cloud-Checkout/Sicherung, Uploadvorbereitung/Readback, Konflikte, falsches Profil, falsche Schema-Version/Sidecar, neutrale PDF-Mappe und Seitenüberlauf. 18 historische Fixture-abhängige Tests bleiben übersprungen; nicht als bestanden gewertet.
- `python -m compileall -q jobcockpit tools app.py`: PASS.
- Neutrale Demo-PDF (Anschreiben und Lebenslauf) mit synthetischen Daten gerendert und beide Seiten visuell geprüft. Seitenzahl und Zusammenführung mit synthetischem Nachweis im Test geprüft. Keine privaten Vorlagen verändert.
- Release enthält keine persönliche Datenbank, privaten Profilordner, Bewerbungs-PDFs, Fotos, Unterschriften, Tokens, private Drive-Links oder tatsächliche Zugangsdaten. Statische Musterprüfung auf bekannte Personendaten, Pfade, Secret-Formate; keine umfassende professionelle Sicherheitsprüfung. Nur Quellcode, neutrale Beispiele, Quellenkatalog und Anleitungen.
- Neu gepackte ZIP erneut entpackt, SHA-256-Manifest, Quellmodule und Tests geprüft; Git-Staging umfasst alle Release-Dateien. Keine Tests an Nutzerdaten durchgeführt.

## Noch offen
- CustomTkinter war im Container nicht installiert; Nachinstallation nicht möglich. GUI-Smoke-Skript und CI-Matrix vorhanden, aber echter Windows-/Linux-GUI-Start hier nicht nachgewiesen. Python 3.11/3.12 und GUI sind Zielplattformen, nicht hier getestete Laufzeitkombinationen. Die ursprüngliche Windows-Installation war nicht verfügbar.
- Live-Test eigener Google OAuth/Gmail-, Kalender-, Drive- und externer KI-Verbindungen sowie ATS/Playwright fehlt. Keine live geprüften Quellenverfügbarkeiten versprochen. Manueller Drive-Transfer mit exklusivem Schreibfenster statt ungesichertem Zwei-Wege-Live-Sync.
- Keine öffentliche Veröffentlichung, keine Rechte-/Lizenzfreigabe. GitHub-Repository muss angelegt und Tests dort ausgeführt werden. Keine persönliche Datenbank in GitHub. Kein autonomer Mail- oder Portalversand.
