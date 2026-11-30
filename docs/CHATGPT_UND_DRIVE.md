# ChatGPT und lokales JobCockpit gemeinsam betreiben

## Voraussetzungen
Python 3.11/3.12 lokal; optional ChatGPT mit Datei-/Python-Werkzeug und eigener Google-Drive-Verbindung, Gmail und Kalender. Verfügbarkeit und Schreibberechtigungen hängen vom Konto ab. Kein eigener API-Schlüssel für den manuellen ChatGPT-Workflow nötig. Das ZIP enthält keine ChatGPT- oder Google-Kontozugangsdaten. Die GUI läuft lokal; in ChatGPT wird die Datenbank programmgesteuert bearbeitet, nicht die GUI im Chat angezeigt.

## Einmalige Einrichtung
1. Windows: ZIP entpacken, INSTALLIEREN.bat, STARTEN.bat. Eigenes Profil anlegen. Anwendung vollständig beenden. Im Profilordner die neu erstellte `jobcockpit.db` finden. Alternativ ohne GUI: `python -m tools.cloud_sync init --db private/jobcockpit.db`.
2. In einem **privaten** Drive-Ordner genau diese DB hochladen. ID/Link notieren. Datei wieder herunterladen als `sync/remote.db` (keinen öffentlich zugänglichen Link erzeugen). Nicht eine DB in einem aktiv synchronisierten Ordner öffnen.
3. Lokalen Ausgangsstand mit dem Cloud-Stand verbinden. Beispiel (aus dem Projektordner; `MEIN_PROFIL` und `DATEI_ID` ersetzen):

```powershell
python -m tools.cloud_sync bind --local profiles/MEIN_PROFIL/jobcockpit.db --remote sync/remote.db --state sync/profile.sync.json --remote-id DATEI_ID
```

4. Ein privates ChatGPT-Projekt anlegen; ZIP (oder separat extrahierte AGENTS.md und diese Anleitung), eigenes Profil, Suchkriterien, Drive-Dateilink und persönliche Vorlagen nur bei Bedarf hinterlegen. AGENTS.md in die Projektanweisungen übernehmen. Verbinde die eigenen Apps, wenn verfügbar. Projektdateien sind keine automatisch aktualisierte Datenbank. Nie eine historische Upload-Kopie als aktuellen Stand behandeln.
5. Agentenauftrag: „Lies AGENTS.md. Verwende ausschließlich meine private DB mit der angegebenen Drive-ID. Prüfe die offizielle Stellenanzeige und meine Muss-Kriterien, führe die Dublettenprüfung durch. Erstelle geprüfte CSV oder arbeite auf einer frischen DB-Kopie, validiere und aktualisiere nur bei exklusivem Schreibfenster dieselbe Drive-Datei. Keine Bewerbung versenden.“

## Synchronisation – Cloud als Austauschstand, exklusiv ein Schreiber
**Wichtig:** Dieses Werkzeug implementiert lokale Konfliktprüfungen, keine serverseitige Transaktion oder verteilte Sperre. Vor jedem Arbeitsblock alle anderen lokalen und Cloud-Schreiber beenden. Zeitgleiche Suchen nur als CSV ohne DB-Schreibzugriff. Kein automatischer Drive-Desktop-Dateiabgleich im laufenden SQLite-Betrieb. Cloud-API-Livezugriff ist nicht Bestandteil des Sync-CLI; Drive-Download/Upload geschieht manuell oder durch einen autorisierten Agenten. Ohne zuverlässige Exklusivität keine Veröffentlichung.

### Cloud → lokal
Bei geschlossener GUI die aktuelle Cloud-DB erneut nach `sync/remote.db` herunterladen. Vorhandene lokale Datei nur ersetzen, wenn seit letztem bestätigten Abgleich unverändert; die alte Datei wird gesichert:

```powershell
python -m tools.cloud_sync pull --local profiles/MEIN_PROFIL/jobcockpit.db --remote sync/remote.db --state sync/profile.sync.json --remote-id DATEI_ID
```

Bei lokal noch nicht vorhandener DB ist auch ein erster Checkout möglich; GUI-Profilordner/Anmeldung müssen separat angelegt sein, wenn GUI genutzt wird. Bereits vorhandene abweichende lokale DB wird niemals blind überschrieben.

### Lokal → Cloud
GUI beenden. Aktuelle Cloud-Datei erneut herunterladen. `prepare` erzeugt einen neuen Upload-Kandidaten, nur wenn Cloud-Basis unverändert ist:

```powershell
python -m tools.cloud_sync prepare --local profiles/MEIN_PROFIL/jobcockpit.db --remote sync/remote.db --state sync/profile.sync.json --remote-id DATEI_ID --output sync/candidate.db
```

Vor Upload nochmals Cloud-Metadaten und SHA prüfen; exklusives Schreibfenster weiter halten. In Drive über **Versionen verwalten / neue Version hochladen** dieselbe Datei-ID aktualisieren, nicht eine neue Masterdatei anlegen. Sofort erneut herunterladen als `sync/readback.db`. Erst jetzt Sync-Basis bestätigen:

```powershell
python -m tools.cloud_sync accept --local profiles/MEIN_PROFIL/jobcockpit.db --remote sync/readback.db --state sync/profile.sync.json --remote-id DATEI_ID --candidate sync/candidate.db
```

Datei- und SHA-Gleichheit werden geprüft. Bei Konflikt/Fehler beide Kopien sichern und manuell Änderungen abgleichen; kein Force-Flag. Kandidaten-/Readback-Dateinamen bei erneutem Lauf ändern oder private Altdateien getrennt archivieren. Alte Sicherungen sind privat. Ein Hashvergleich ist konservativ: rein physische SQLite-Änderungen können ebenfalls als Konflikt gelten.

### ChatGPT → Cloud
Agent lädt DB frisch herunter, speichert Hash/Metadaten, bearbeitet Kopie (CSV-Bridge, Repository oder transaktionale SQL), prüft `validate` vor/nach Bearbeitung, kontrolliert Statushistorie/Dubletten, lädt erst nach erneuter Prüfung und bestätigtem exklusivem Schreibfenster dieselbe ID hoch, lädt zurück und vergleicht SHA. Falls Connector den Upload nicht unterstützt, Arbeitskopie oder CSV bereitstellen; Nutzer übernimmt Upload. Lokale GUI danach per pull aktualisieren. Ein Cloud-Agent muss nicht dauerhaft laufen; Cloud- und lokale Arbeitskopien sind ausdrücklich getrennt.

## Alternative: CSV-Übergabe ohne Cloud-Schreibrechte
Nur offizielle verifizierte Stellen in UTF-8-CSV nach Muster `examples/verified_jobs.example.csv`. In eigener lokaler DB zuerst Vorschau:

```powershell
python -m tools.chatgpt_bridge import --db profiles/MEIN_PROFIL/jobcockpit.db --csv private/jobs.csv
python -m tools.chatgpt_bridge import --db profiles/MEIN_PROFIL/jobcockpit.db --csv private/jobs.csv --apply
```

Nach Import ggf. DB-Sync durchführen. Die Bridge setzt neue Stellen auf FOUND, keine Bewerbung wird versendet. Geplante Suchen können mehrere CSV liefern, Import aber nacheinander durchführen.

## Bewerbungsunterlagen (neutral, ohne persönliche Originalvorlagen)
Kopiere `examples/profile.example.json` und `examples/letter.example.json` nach `private/`, ersetze die Beispieldaten durch deine eigenen bestätigten Daten. Erstelle den individuellen Anschreibentext selbst oder mit KI, prüfe jede Angabe. Generiere die Mappe:

```powershell
python -m tools.neutral_documents --profile private/profile.json --letter private/letter.json --output private/mappe-01 --certificates private/Zeugnisse.pdf
```

`--certificates` ist optional (beliebig viele eigene unverschlüsselte PDFs). Ausgabe: einseitiges Anschreiben, maximal zweiseitiger Lebenslauf, unveränderte Eingaben, kombinierte Mappe. Bei Textüberlauf bricht der Renderer ab, statt Inhalte zu kürzen. Deutsch/lateinische WinAnsi-Zeichen, keine Foto-/Unterschriftspflicht. Prüfe PDF visuell. CLI ist separat von der alten GUI-Vorlagenfunktion, deren persönliche Renderer weiterhin nicht mitgeliefert werden.

## Gmail / Kalender / geplante Aufgaben
Nur mit eigenen Konten; keine mitgelieferten Schlüssel. ChatGPT kann verfügbare Connectoren nach Nutzerauftrag verwenden; der lokale Client nutzt eigene OAuth-/IMAP-Einstellungen. Live-Verbindung wurde nicht als Teil dieser Release geprüft. Entwürfe statt automatischem Versand. Suchautomationen über ChatGPT separat anlegen, keine parallelen DB-Writer.
