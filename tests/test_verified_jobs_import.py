"""Offline-Regressionsfaelle fuer verifizierte Recherche und additive Profile."""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from jobcockpit.storage.schema import ensure_schema
from tools.import_verified_jobs import import_verified_rows
from tools.upgrade_curated_terms import add_curated_terms
from tools.update_search_profiles import configure_profiles
from jobcockpit.storage.search_profiles import SearchProfileStore
from jobcockpit.matching.profile_filter import apply_search_profile


def _db():
    """Erzeugt eine reine Test-DB ohne Nutzerdateien."""
    db = sqlite3.connect(":memory:")
    ensure_schema(db)
    configure_profiles(db)
    return db


def _row(company="AVAT Automation Tübingen", title="Projektingenieur Automatisierungstechnik", url="https://www.avat.de/karriere/jobangebote/detail/537198"):
    """Baut eine valide Recherchezeile als Eingabe."""
    return {"Unternehmen": company, "Stelle": title, "Ort": "Tübingen", "Stellenanzeige": url,
            "Quelle": "offizielle Webseite", "Geprueft_am": date.today().isoformat(),
            "Fit": "MIDDLE FIT", "Begruendung": "SPS ist nicht belegt"}


def test_dry_run_does_not_write():
    """Vorschau nimmt keine DB-Aenderungen vor."""
    db = _db()
    result = import_verified_rows(db, [_row()])
    assert result.new == 1
    assert db.execute("SELECT COUNT(*) FROM seen_jobs").fetchone()[0] == 0


def test_import_repeat_preserves_previous_disposition():
    """Idempotenz und Schutz einer bereits erledigten Bewerbung."""
    db = _db()
    row = _row()
    assert import_verified_rows(db, [row], apply=True).new == 1
    db.execute("UPDATE seen_jobs SET disposition='Beworben', note='Schon abgesendet'")
    db.commit()
    assert import_verified_rows(db, [row], apply=True).already_applied == 1
    assert db.execute("SELECT disposition,note FROM seen_jobs").fetchone() == ('Beworben', 'Schon abgesendet')


def test_different_jobs_on_same_career_page_are_not_duplicates():
    """Gemeinsame Karriere-URL darf verschiedene Rollen nicht zusammenfassen."""
    db = _db()
    a = _row(title="Konstrukteur")
    b = _row(title="Berechnungsingenieur")
    assert import_verified_rows(db, [a, b], apply=True).new == 2
    assert db.execute("SELECT COUNT(*) FROM seen_jobs").fetchone()[0] == 2


def test_missing_evidence_and_future_date_rejected():
    """Fehlerhafte URL und unrealistisches Abrufdatum werden nicht importiert."""
    db = _db()
    wrong = _row(url="http://example.com/job/123")
    future = _row()
    future["Geprueft_am"] = (date.today() + timedelta(days=3)).isoformat()
    assert import_verified_rows(db, [wrong, future], apply=True).rejected_input == 2
    assert db.execute("SELECT COUNT(*) FROM seen_jobs").fetchone()[0] == 0


def test_cad_consultant_new_term_and_additive_upgrader():
    """Der bislang uebersehene CAD-Berater wird erfasst, ohne duplizierte Begriffe."""
    db = _db()
    # Simuliere DB vom Vortag, als 'CAD Consultant' noch nicht gespeichert war.
    store = SearchProfileStore(db)
    from jobcockpit.domain.search_profile import TermGroup
    for name in ('MIDDLE FIT', 'STRETCH'):
        profile = store.get_by_name(name)
        profile.term_groups = tuple(TermGroup(g.label, tuple(t for t in g.terms if 'Consultant' not in t and t != 'Technischer Berater CAD')) for g in profile.term_groups)
        store.update(profile)
    assert add_curated_terms(db, apply=True) == 2
    assert add_curated_terms(db, apply=True) == 0
    profile = SearchProfileStore(db).get_by_name('MIDDLE FIT')
    text = 'Beratung in Siemens NX, Baugruppen und CAD-Methodik in der Entwicklung'
    assert apply_search_profile(profile, text, 'Homeoffice', title='CAD Consultant Siemens NX').matched
