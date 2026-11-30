"""Bewerbungsprofile mit Passwort-App-Sperre (tasks/PHASE3.md, Abschnitt 1).

Ein Bewerbungsprofil besitzt einen eigenen Ordner ``profiles/<name>/`` mit
eigener SQLite-Datenbank, Einstellungen, Dokumenten und Tokens. Ein kleines
Register (``profiles/registry.db``) haelt Profilname und Passwort-Hash,
niemals das Passwort selbst.

Wichtiger Sicherheitshinweis (muss dem Nutzer sichtbar sein): Es handelt
sich nur um eine **App-Sperre**. Die Datenbank- und Dokumentdateien sind
nicht verschluesselt; wer Dateizugriff auf ``profiles/`` hat, umgeht die
Sperre.

Das Paket ist GUI-frei und ohne Netzwerk nutzbar; die CustomTkinter-
Anmeldefenster in ``jobcockpit.ui.app`` rufen ausschliesslich die hier
definierten Dienste auf.
"""
