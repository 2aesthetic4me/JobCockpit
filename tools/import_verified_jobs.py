"""Importiert verifizierte, manuell/webrecherchierte Stellen ohne Bewerbungsversand.

Es wird bewusst KEIN autonomes Web-Crawling und KEIN Cloud-LLM vorgetaeuscht.
CSV-Quelle: exakte offizielle Job-URL und Abrufdatum, der Mensch kontrolliert
bei jeder wiederholten Suche die Verfuegbarkeit. Standard ist DRY-RUN.
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from jobcockpit.storage.seen_jobs import SeenJobStore, fold_text

REQUIRED = frozenset({"Unternehmen", "Stelle", "Ort", "Stellenanzeige", "Quelle", "Geprueft_am", "Fit", "Begruendung"})
FITS = frozenset({"GOOD FIT", "MIDDLE FIT", "STRETCH", "PROMOTIONEN", "PRUEFEN", "AUSSCHLUSS"})


@dataclass(frozen=True)
class ImportReport:
    """Zahlen eines manuellen Web-Snapshot-Imports."""
    new: int = 0
    already_seen: int = 0
    already_applied: int = 0
    rejected_input: int = 0
    rejected_details: tuple[str, ...] = ()


def _validate(row: dict[str, str]) -> None:
    """Validiert eine Quellenzeile und verhindert generische/unbelegte URLs."""
    missing = [k for k in REQUIRED if not (row.get(k) or "").strip()]
    if missing:
        raise ValueError("Fehlende Daten: " + ", ".join(sorted(missing)))
    parsed = urlsplit(row["Stellenanzeige"].strip())
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Nur offizielle HTTPS-Links ohne Zugangsdaten erlaubt")
    if row["Fit"].strip() not in FITS:
        raise ValueError("Unbekannte Fit-Klasse")
    observed = date.fromisoformat(row["Geprueft_am"].strip())
    if observed > date.today():
        raise ValueError("Pruefdatum liegt in der Zukunft")


def import_verified_rows(conn: sqlite3.Connection, rows: list[dict[str, str]], *, apply: bool = False) -> ImportReport:
    """Importiert nur NEUE Rollen; beworbene/historische Eintraege bleiben exakt unangetastet.

    Args:
        conn: Geoeffnete Kopie der Profildatenbank.
        rows: Verifizierte Stellen, eine Rolle pro Zeile.
        apply: False prueft nur, True schreibt neue Treffer in `seen_jobs`.
    Returns:
        Anzahl neuer und bereits bekannter Rollen.
    Raises:
        ValueError: Bei unvollstaendiger oder unplausibler Quellenevidenz.
    """
    ledger = SeenJobStore(conn)
    new = already_seen = already_applied = rejected = 0
    seen_in_batch: set[str] = set()
    rejected_details: list[str] = []
    for index, row in enumerate(rows, start=2):
        try:
            _validate(row)
        except (ValueError, TypeError) as exc:
            rejected += 1
            rejected_details.append(f"CSV-Zeile {index}: {exc}")
            continue
        company, title = row["Unternehmen"].strip(), row["Stelle"].strip()
        key = f"{fold_text(company)}|{fold_text(title)}"
        existing = ledger.find(company, title, row["Stellenanzeige"].strip())
        if existing is None:
            # Auch Bewerbungen ohne gesehen-Register blockieren einen erneuten Vorschlag.
            application_rows = conn.execute(
                "SELECT c.name, a.title FROM applications a JOIN companies c ON c.id=a.company_id "
                "WHERE c.name=? COLLATE NOCASE", (company,)
            ).fetchall()
            applied = any(fold_text(c) == fold_text(company) and fold_text(t) == fold_text(title)
                          for c, t in application_rows)
        else:
            applied = bool(existing.application_id) or (existing.disposition or "").casefold() in {
                "beworben", "abgeschickt", "absage", "abgelehnt"
            }
        if applied:
            already_applied += 1
        elif existing is not None or key in seen_in_batch:
            already_seen += 1
        else:
            new += 1
            seen_in_batch.add(key)
            if apply:
                ledger.upsert(
                    company_name=company,
                    title=title,
                    location=row["Ort"].strip(),
                    url=row["Stellenanzeige"].strip(),
                    source=f"Recherche am {row['Geprueft_am']}: {row['Quelle'].strip()}",
                    fit_class=row["Fit"].strip(),
                    disposition="Bereits gesehen" if row["Fit"] != "AUSSCHLUSS" else "Ausschluss",
                    note=row["Begruendung"].strip(),
                    first_seen=row["Geprueft_am"].strip(),
                    last_seen=row["Geprueft_am"].strip(),
                )
    return ImportReport(new, already_seen, already_applied, rejected, tuple(rejected_details))


def main() -> None:
    """CLI: lies CSV, pruefe Evidenz, schreibe nur mit --apply in die Kopie."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_file", type=Path)
    parser.add_argument("db_file", type=Path)
    parser.add_argument("--apply", action="store_true", help="Neue Rollen in Datenbank eintragen")
    args = parser.parse_args()
    with args.csv_file.open("r", encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    with sqlite3.connect(args.db_file) as conn:
        result = import_verified_rows(conn, rows, apply=args.apply)
    print(("IMPORT" if args.apply else "DRY-RUN") + ": " + str(result))


if __name__ == "__main__":
    main()
