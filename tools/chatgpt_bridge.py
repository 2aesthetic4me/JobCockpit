"""Lokale CSV-Uebergabe ChatGPT -> sichtbare JobCockpit-Jobliste (ohne LLM/API).

Eingangsdateien sind nicht vertrauenswuerdig. Standard ist Dry-run. Im
Watch-Modus werden ausschliesslich CSV-Dateien des expliziten Inbox-Ordners
verarbeitet; weder Bewerbungen versendet noch bestehende Status geaendert.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sqlite3
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from jobcockpit.matching.job_type import classify_job_type
from jobcockpit.storage.schema import inspect_schema
from jobcockpit.storage.seen_jobs import fold_text, seen_job_match_key
from tools.import_verified_jobs import _validate

CSV_HEADERS: tuple[str, ...] = (
    "Unternehmen", "Stelle", "Ort", "Stellenanzeige", "Quelle",
    "Geprueft_am", "Fit", "Begruendung", "Kurztext",
)
MAX_BYTES = 2_000_000
MAX_ROWS = 500
_SAFE_TO_PROMOTE = {"", "bereits gesehen", "pruefen", "prüfen", "neu gefunden"}


@dataclass(frozen=True)
class BridgeReport:
    """Importstatistik ohne Behauptung ueber Bewerbung oder Quellenabruf."""
    visible_new: int = 0
    known: int = 0
    skipped: int = 0
    errors: tuple[str, ...] = ()


def read_csv(path: Path) -> list[dict[str, str]]:
    """Liest eine begrenzte, UTF-8-CSV und prueft den benoetigten Header."""
    if not path.is_file():
        raise ValueError(f"CSV nicht gefunden: {path}")
    if path.stat().st_size > MAX_BYTES:
        raise ValueError(f"CSV zu gross (Maximum {MAX_BYTES} Byte): {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or not set(CSV_HEADERS[:-1]).issubset(reader.fieldnames):
            raise ValueError("CSV braucht die Pflichtspalten: " + ", ".join(CSV_HEADERS[:-1]))
        result: list[dict[str, str]] = []
        for line, row in enumerate(reader, start=2):
            if line - 1 > MAX_ROWS:
                raise ValueError(f"Maximal {MAX_ROWS} CSV-Zeilen erlaubt")
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"CSV-Zeile {line}: falsche Feldanzahl")
            result.append({key: value for key, value in row.items() if key is not None})
    return result


def _job_specific_url(url: str) -> bool:
    """Erkennt nur sicher einzeln adressierbare Stellenlinks, nicht Karriereseiten."""
    path = urlsplit(url).path.casefold()
    parts = [part for part in path.split("/") if part]
    if not parts:
        return False
    # Nur eindeutige Job-IDs oder spezialisierte Detailpfade duerfen einen
    # Firmentitel trotz Namensabweichung ueberstimmen.
    if any(part.isdigit() and len(part) >= 4 for part in parts):
        return True
    if "detail" in parts or "jobad" in parts or "jobdetail" in parts:
        return True
    if "jobs" in parts and len(parts) >= 2 and parts[-1] not in {"jobs", "jobangebote"}:
        return True
    return False


def _canonical_url(url: str) -> str:
    """Vereinheitlicht URL-Host und Trackingfragmente ohne Job-ID-Parameter zu entfernen."""
    parsed = urlsplit(url.strip())
    return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), parsed.query, ""))


def _existing_application(conn: sqlite3.Connection, company: str, title: str, url: str, location: str) -> bool:
    """Prueft Jobliste nach Firma/Titel und eindeutigen Detail-URLs."""
    key = seen_job_match_key(company, title)
    for saved_company, saved_title, saved_url, saved_location in conn.execute(
        "SELECT c.name, a.title, a.url, a.location FROM applications a "
        "JOIN companies c ON a.company_id=c.id"
    ):
        if seen_job_match_key(saved_company, saved_title) == key:
            # Dieselbe Rollenbezeichnung an mehreren Standorten kann eine
            # andere ausgeschriebene Stelle sein. Nur eindeutig verschiedene
            # Detail-URLs duerfen die Standort-Dublette aufheben.
            separate = (
                saved_location and location and fold_text(saved_location) != fold_text(location)
                and saved_url and _job_specific_url(saved_url) and _job_specific_url(url)
                and _canonical_url(saved_url) != _canonical_url(url)
            )
            if not separate:
                return True
        if saved_url and _job_specific_url(url) and _job_specific_url(saved_url):
            if _canonical_url(saved_url) == _canonical_url(url):
                return True
    return False


def _existing_seen(conn: sqlite3.Connection, company: str, title: str,
                   location: str, url: str) -> tuple[int, str | None, int | None] | None:
    """Vergleicht Altbestand und Mehrstandort-Rollen ohne Statusverlust."""
    key = seen_job_match_key(company, title)
    for item in conn.execute(
        "SELECT id, disposition, application_id, location, url FROM seen_jobs "
        "WHERE match_key=? OR match_key LIKE ?",
        (key, key + "|%"),
    ):
        _, _, _, saved_location, saved_url = item
        separate = (
            saved_location and location and fold_text(saved_location) != fold_text(location)
            and saved_url and _job_specific_url(saved_url) and _job_specific_url(url)
            and _canonical_url(saved_url) != _canonical_url(url)
        )
        if not separate:
            return item[:3]
    return None


def import_for_joblist(conn: sqlite3.Connection, rows: list[dict[str, str]], *, apply: bool = False) -> BridgeReport:
    """Prueft CSV-Datensaetze und erfasst passende, neue Rollen in applications.

    Die Jobliste verwendet Status FOUND; 'beworben' wird nie allein aufgrund
    eines Recherche-Snapshots gesetzt. Bereits vorhandene Eintraege bleiben
    einschliesslich Status, Notizen und Bewerbungsbelegen unangetastet.
    """
    inspect_schema(conn)
    found = conn.execute("SELECT id FROM statuses WHERE code='FOUND'").fetchone()
    if not found:
        raise ValueError("DB-Migration erforderlich: Status FOUND fehlt")
    visible_new = known = skipped = 0
    errors: list[str] = []
    already_in_batch: set[str] = set()
    for index, row in enumerate(rows, start=2):
        try:
            _validate(row)
            company, title = row["Unternehmen"].strip(), row["Stelle"].strip()
            fit = row["Fit"].strip()
            short_text = (row.get("Kurztext") or "").strip()
            key = seen_job_match_key(company, title)
            batch_key = f"{key}|{_canonical_url(row['Stellenanzeige'])}"
            if batch_key in already_in_batch or _existing_application(
                conn, company, title, row["Stellenanzeige"], row["Ort"]):
                known += 1
                continue
            prior = _existing_seen(conn, company, title, row["Ort"], row["Stellenanzeige"])
            if prior is not None and (prior[2] is not None or fold_text(prior[1] or "") not in _SAFE_TO_PROMOTE):
                known += 1
                continue
            kind = classify_job_type(title, short_text).name
            excluded_kinds = {"PRAKTIKUM", "AUSBILDUNG", "DUALES_STUDIUM", "WERKSTUDENT"}
            # Eine bezahlte PhD-Stelle kann im Beschreibungstext "Dissertation"
            # enthalten, ohne eine studentische Abschlussarbeit zu sein.
            if fit != "PROMOTIONEN":
                excluded_kinds.add("ABSCHLUSSARBEIT")
            if fit == "AUSSCHLUSS" or kind in excluded_kinds:
                skipped += 1
                continue
            already_in_batch.add(batch_key)
            visible_new += 1
            if not apply:
                continue
            # Ein kompletter Datensatz wird je Rolle in einer SQLite-Transaktion
            # angelegt; weder Bewerbungsstatus noch vorherige Notizen werden ersetzt.
            with conn:
                conn.execute("INSERT OR IGNORE INTO companies(name) VALUES (?)", (company,))
                company_id = conn.execute(
                    "SELECT id FROM companies WHERE name=? COLLATE NOCASE", (company,)
                ).fetchone()[0]
                automated = row["Quelle"].startswith("Automatisch abgerufen:")
                source_description = ("Oeffentlicher ATS-Feed; nicht manuell verifiziert"
                                      if automated else "ChatGPT-CSV; Quellenpruefung laut Datei")
                payload = {
                    "source": source_description,
                    "verified_at": row["Geprueft_am"],
                    "official_url": row["Stellenanzeige"],
                    "fit": fit,
                    "evidence": row["Begruendung"],
                    "short_text": short_text,
                }
                app_id = conn.execute(
                    "INSERT INTO applications(company_id,title,location,url,source,status_id,discovered_at,"
                    "job_text,job_summary,job_data_json,match_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        company_id, title, row["Ort"].strip(), row["Stellenanzeige"].strip(),
                        f"Quellenrecherche: {row['Quelle'].strip()}", found[0],
                        row["Geprueft_am"].strip() + "T12:00:00+00:00", short_text or None,
                        row["Begruendung"].strip(), json.dumps(payload, ensure_ascii=False),
                        f"{fit} – {row['Begruendung'].strip()}",
                    ),
                ).lastrowid
                conn.execute(
                    "INSERT INTO status_history (application_id,new_status_id,note,source) "
                    "VALUES (?,?,?, 'manuell')",
                    (app_id, found[0], "CSV aus ChatGPT-Recherche; keine Bewerbung versendet"),
                )
                if prior is not None:
                    conn.execute(
                        "UPDATE seen_jobs SET application_id=?, disposition='Neu gefunden', "
                        "last_seen=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                        (app_id, row["Geprueft_am"].strip(), prior[0]),
                    )
                else:
                    conn.execute(
                        "INSERT INTO seen_jobs(match_key,company_name,title,location,url,source,fit_class,"
                        "disposition,note,first_seen,last_seen,application_id) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (key if conn.execute("SELECT 1 FROM seen_jobs WHERE match_key=?", (key,)).fetchone() is None
                         else f"{key}|{fold_text(row['Ort'])}|{hashlib.sha256(row['Stellenanzeige'].encode()).hexdigest()[:10]}",
                         company, title, row["Ort"].strip(), row["Stellenanzeige"].strip(),
                         row["Quelle"].strip(), fit, "Neu gefunden", row["Begruendung"].strip(),
                         row["Geprueft_am"].strip(), row["Geprueft_am"].strip(), app_id),
                    )
        except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:
            errors.append(f"Zeile {index}: {exc}")
    return BridgeReport(visible_new, known, skipped, tuple(errors))


def _backup(conn: sqlite3.Connection, db_path: Path, backup_dir: Path) -> Path:
    """Legt vor jeder importierenden CSV-Datei eine konsistente SQLite-Sicherung an."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = backup_dir / f"{db_path.stem}_{timestamp}.db"
    with sqlite3.connect(target) as destination:
        conn.backup(destination)
    return target


def process_file(csv_path: Path, db_path: Path, *, apply: bool, backup_dir: Path | None = None) -> BridgeReport:
    """Importiert CSV in die explizite Profil-DB, mit Sicherung vor Schreibzugriff."""
    rows = read_csv(csv_path)
    if not db_path.is_file():
        raise ValueError(f"Profil-Datenbank fehlt: {db_path}")
    uri = f"file:{db_path.resolve().as_posix()}?mode=rw"
    with sqlite3.connect(uri, uri=True, timeout=30) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        preview = import_for_joblist(conn, rows, apply=False)
        if not apply or preview.visible_new == 0:
            return preview
        _backup(conn, db_path, backup_dir or db_path.parent / "chatgpt_backups")
        return import_for_joblist(conn, rows, apply=True)


def _archive(path: Path, directory: Path) -> Path:
    """Verschiebt verarbeitete CSV ohne Datenverlust in einen Unterordner."""
    directory.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    target = directory / f"{path.stem}_{digest}{path.suffix}"
    if target.exists():
        target = directory / f"{path.stem}_{digest}_{time.time_ns()}{path.suffix}"
    shutil.move(str(path), str(target))
    return target


def scan_inbox(inbox: Path, db_path: Path, *, apply: bool) -> list[tuple[Path, BridgeReport | str]]:
    """Verarbeitet CSV-Dateien im Inbox-Verzeichnis genau einmal pro Scan."""
    inbox.mkdir(parents=True, exist_ok=True)
    results: list[tuple[Path, BridgeReport | str]] = []
    for path in sorted(inbox.glob("*.csv")):
        try:
            report = process_file(path, db_path, apply=apply)
            if apply:
                _archive(path, inbox / ("fehler" if report.errors else "verarbeitet"))
            results.append((path, report))
        except (OSError, ValueError, sqlite3.Error) as exc:
            if apply:
                _archive(path, inbox / "fehler")
            results.append((path, f"FEHLER: {exc}"))
    return results


def _parse_arguments() -> argparse.Namespace:
    """Liest CLI-Parameter ohne automatisch einen Profilnamen zu erraten."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("import", "scan", "watch"))
    parser.add_argument("--db", type=Path, required=True, help="Bestehende Profil-jobcockpit.db")
    parser.add_argument("--csv", type=Path, help="CSV fuer direkten Einzelimport")
    parser.add_argument("--inbox", type=Path, default=Path("imports/chatgpt_inbox"))
    parser.add_argument("--apply", action="store_true", help="Tatsaechlich neue Stellen speichern")
    parser.add_argument("--interval", type=int, default=15, help="Pruefintervall Watch-Modus (Sekunden)")
    return parser.parse_args()


def main() -> int:
    """CLI-Einstieg mit nachvollziehbarem Dry-run und Fehlercode."""
    args = _parse_arguments()
    if args.command == "import":
        if args.csv is None:
            print("--csv fehlt", file=sys.stderr)
            return 2
        try:
            report = process_file(args.csv, args.db, apply=args.apply)
        except (OSError, ValueError, sqlite3.Error) as exc:
            print(f"FEHLER: {exc}", file=sys.stderr)
            return 1
        print(report)
        return 1 if report.errors else 0
    if args.command == "watch" and not args.apply:
        print("Watch-Modus erfordert --apply (keine stillen Schreibzugriffe).", file=sys.stderr)
        return 2
    if args.interval < 2:
        print("--interval muss mindestens 2 sein", file=sys.stderr)
        return 2
    try:
        while True:
            for path, report in scan_inbox(args.inbox, args.db, apply=args.apply):
                print(f"{path.name}: {report}", flush=True)
            if args.command != "watch":
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("Import-Ueberwachung beendet.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
