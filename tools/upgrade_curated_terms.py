"""Ergaenzt neue Suchbegriffe schon vorhandener, aktiver Profile additiv.

Bestehende Nutzer-Gruppen, Sortierungen und Ausschluesse bleiben erhalten.
Standard: DRY-RUN.
"""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path
from jobcockpit.domain.search_profile import TermGroup
from jobcockpit.storage.search_profiles import SearchProfileStore
from jobcockpit.storage.exceptions import EntityNotFoundError

ADDITIONS = {
    "MIDDLE FIT": ("CAD Consultant", "NX Consultant", "Technischer Berater CAD"),
    "STRETCH": ("CAD Consultant", "Engineering Consultant"),
}


def add_curated_terms(conn: sqlite3.Connection, *, apply: bool = False) -> int:
    """Ergaenzt Begriffe idempotent, ohne bestehende Gruppen zu ersetzen."""
    store = SearchProfileStore(conn)
    changed = 0
    for name, terms in ADDITIONS.items():
        try:
            profile = store.get_by_name(name)
        except EntityNotFoundError:
            continue
        if not profile.term_groups:
            continue
        existing = {term.casefold() for group in profile.term_groups for term in group.terms}
        missing = tuple(term for term in terms if term.casefold() not in existing)
        if missing:
            changed += 1
            if apply:
                first = profile.term_groups[0]
                profile.term_groups = (TermGroup(first.label, first.terms + missing),) + profile.term_groups[1:]
                profile.query_terms = tuple(dict.fromkeys(profile.query_terms + missing))
                store.update(profile)
    return changed


def main() -> None:
    """Prueft oder schreibt neue Suchbegriffe auf eine lokale DB-Kopie."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("db_file", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with sqlite3.connect(args.db_file) as conn:
        print(f"{'IMPORT' if args.apply else 'DRY-RUN'}: {add_curated_terms(conn, apply=args.apply)} Profile zu ergaenzen")

if __name__ == "__main__":
    main()
