# GitHub – privater Preview-Stand

1. https://github.com/new öffnen, Name `JobCockpit`, Sichtbarkeit **Private**, zunächst keine README/Lizenz initialisieren (für CLI-Upload). Nur dem gewünschten Kollegen Zugriff geben.
2. ZIP entpacken, im Ordner `JobCockpit/` ein Terminal öffnen. Prüfen, dass `jobcockpit/profiles/` Quellcode ist, `/profiles/` aber nicht eingecheckt wird. Kein privates `data/`, `sync/`, `private/`, Token, Profil-JSON oder eigene Dokumente in Git.
3. Git (mit eigenem GitHub-Login bzw. Git Credential Manager) verwenden:

```bash
git init -b main
git add .
git status --short
git diff --cached --stat
git commit -m "JobCockpit Community Edition 0.2.0 preview"
git remote add origin https://github.com/DEIN_LOGIN/JobCockpit.git
git push -u origin main
```

Vor `git commit` die Dateiliste überprüfen. Nicht öffentlich schalten, bis Rechte/Lizenzen, Datenschutz und Live-/GUI-Tests geklärt sind. Keine Open-Source-Lizenz wurde automatisch vergeben. Alternativ die entpackten Dateien im Browser hochladen; versteckte Verzeichnisse `.github` und `.gitignore` müssen erhalten bleiben, daher Git CLI bevorzugt. Für GitHub Actions unter Actions die Testläufe kontrollieren; die Windows-GUI-Prüfung ist erst nach erfolgreichem Lauf nachgewiesen. Keine API-Schlüssel in GitHub hinterlegen, um diesen Offline-Workflow auszuführen.
