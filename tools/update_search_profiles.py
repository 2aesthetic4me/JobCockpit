"""Schaltet die vier Jobsuche-Profile auf einer existierenden Profil-DB frei.

WICHTIG: Vor --apply die Datei jobcockpit.db sichern. Ohne --apply
werden nur geplante Aenderungen angezeigt, keine Tabellen geschrieben.
"""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from jobcockpit.matching.presets import (
    good_fit_profile,
    middle_fit_profile,
    stretch_profile,
    promotionen_profile,
)
from jobcockpit.storage.search_profiles import SearchProfileStore, seed_default_profiles

OLD_PRESETS = frozenset({"Konstrukteur / CAD", "Berechnungsingenieur", "PhD-Spur"})


def configure_profiles(conn: sqlite3.Connection) -> tuple[int, int]:
    """Legt vier neue Presets an und deaktiviert nur alte werkseitige Presets."""
    store = SearchProfileStore(conn)
    created = seed_default_profiles(store, [
        good_fit_profile(), middle_fit_profile(), stretch_profile(), promotionen_profile(),
    ])
    deactivated = 0
    for (id_,) in conn.execute(
        "SELECT id FROM search_profiles WHERE is_preset=1 "
        "AND name IN ('Konstrukteur / CAD', 'Berechnungsingenieur', 'PhD-Spur')"
    ):
        profile = store.get(int(id_))
        if profile.active:
            store.set_active(int(id_), False)
            deactivated += 1
    return created, deactivated


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db_file", type=Path, help="Kopie oder gesicherte lokale Profildatenbank")
    parser.add_argument("--apply", action="store_true", help="Aenderungen schreiben")
    args = parser.parse_args()
    if not args.apply:
        print("DRY-RUN: vier Profile anlegen (falls noch nicht vorhanden), "
              "alte drei Presets deaktivieren; vorhandene Nutzerprofile bewahren.")
        return
    with sqlite3.connect(args.db_file) as conn:
        created, deactivated = configure_profiles(conn)
    print(f"Suchprofile: {created} angelegt, {deactivated} alte Presets deaktiviert.")


if __name__ == "__main__":
    main()
