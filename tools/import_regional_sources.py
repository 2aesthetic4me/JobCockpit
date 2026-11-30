"""Neue regionale Quellenvorschlaege aus katalog.json in eine Profil-DB uebernehmen.

Kein automatischer Crawl: neue Quellen bleiben in der vorhandenen
Nutzerfreigabe-Stufe 'vorgeschlagen'. Standard ist Dry-run.
"""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from jobcockpit.ingestion.source_catalog import (
    default_catalog_path, import_source_catalog, load_source_catalog,
    preview_source_catalog,
)
from jobcockpit.ingestion.source_service import SourceService
from jobcockpit.storage.sqlite_repository import JobSourceStore


def main() -> None:
    """Importiert nach expliziter CLI-Freigabe; keine automatische Aktivierung."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db_file", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with sqlite3.connect(args.db_file) as conn:
        service = SourceService(JobSourceStore(conn))
        catalog = load_source_catalog(default_catalog_path())
        preview = preview_source_catalog(service, catalog)
        print(f"Katalog: {preview.total}, neu: {len(preview.new_names)}, geaendert: {len(preview.changed_names)}")
        if args.apply:
            report = import_source_catalog(service, catalog)
            print(f"Quelle-Vorschlaege hinzugefuegt: {len(report.created)}, aktualisiert: {len(report.updated)}")
        else:
            print("DRY-RUN: Keine Datenbank geaendert.")


if __name__ == "__main__":
    main()
