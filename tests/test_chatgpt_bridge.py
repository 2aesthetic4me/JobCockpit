"""Deterministische End-to-End-Tests fuer ChatGPT-CSV -> Jobliste."""
from __future__ import annotations

import csv
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest

from jobcockpit.storage.schema import ensure_schema
from tools.chatgpt_bridge import (
    import_for_joblist, process_file, read_csv, scan_inbox,
)
from tools.start_jobcockpit_chatgpt import select_db


def _db(tmp_path: Path) -> Path:
    """Erzeugt eine neue isolierte und gueltige Profildatenbank."""
    path = tmp_path / "jobcockpit.db"
    with sqlite3.connect(path) as conn:
        ensure_schema(conn)
    return path


def _row(company: str = "AVAT Automation", title: str = "Projektingenieur Automatisierung", url: str = "https://jobs.example.de/jobs/12345") -> dict[str, str]:
    """Baut eine gueltige Testzeile mit belegtem Pruefdatum."""
    return {
        "Unternehmen": company, "Stelle": title, "Ort": "Tübingen",
        "Stellenanzeige": url, "Quelle": "Offizielle Karriereseite",
        "Geprueft_am": date.today().isoformat(), "Fit": "MIDDLE FIT",
        "Begruendung": "UR5 passt, SPS ist eine Luecke", "Kurztext": "Ingenieur, Systemintegration",
    }


def _write(path: Path, rows: list[dict[str, str]]) -> None:
    """Schreibt einen konkreten CSV-Eingang ohne Netzwerkzugriff."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(_row()))
        writer.writeheader()
        writer.writerows(rows)


def _statuses(path: Path) -> list[tuple[str, str]]:
    """Liest UI-sichtbare Stellen und Statuscodes."""
    with sqlite3.connect(path) as conn:
        return conn.execute(
            "SELECT a.title, s.code FROM applications a "
            "JOIN statuses s ON a.status_id=s.id ORDER BY a.title"
        ).fetchall()


def test_new_results_are_visible_and_idempotent(tmp_path: Path) -> None:
    """Neue Rollen landen in der UI, wiederholte CSV nicht erneut."""
    db = _db(tmp_path)
    csv_file = tmp_path / "runde.csv"
    _write(csv_file, [_row(), _row(title="Berechnungsingenieur", url="https://jobs.example.de/jobs/67890")])
    preview = process_file(csv_file, db, apply=False)
    assert preview.visible_new == 2
    assert _statuses(db) == []
    applied = process_file(csv_file, db, apply=True)
    assert applied.visible_new == 2
    assert _statuses(db) == [
        ("Berechnungsingenieur", "FOUND"), ("Projektingenieur Automatisierung", "FOUND")
    ]
    assert process_file(csv_file, db, apply=True).known == 2
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM seen_jobs WHERE application_id IS NOT NULL").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM status_history").fetchone()[0] == 2
    assert len(list((tmp_path / "chatgpt_backups").glob("*.db"))) == 1


def test_applied_job_status_is_never_overwritten(tmp_path: Path) -> None:
    """Bestehende Bewerbung bleibt APPLIED und unveraendert."""
    db = _db(tmp_path)
    with sqlite3.connect(db) as conn:
        company_id = conn.execute("INSERT INTO companies(name) VALUES ('AVAT Automation')").lastrowid
        status = conn.execute("SELECT id FROM statuses WHERE code='APPLIED'").fetchone()[0]
        conn.execute("INSERT INTO applications(company_id,title,status_id,url,notes) VALUES(?,?,?,?,?)",
                     (company_id, "Projektingenieur Automatisierung", status, "https://jobs.example.de/jobs/12345", "Eingangsbestätigung"))
    csv_file = tmp_path / "runde.csv"
    _write(csv_file, [_row()])
    assert process_file(csv_file, db, apply=True).known == 1
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*),MAX(notes) FROM applications").fetchone() == (1, "Eingangsbestätigung")
    assert _statuses(db) == [("Projektingenieur Automatisierung", "APPLIED")]


def test_two_jobs_share_general_career_page(tmp_path: Path) -> None:
    """Verschiedene Positionen auf allgemeiner Firmen-URL bleiben getrennt."""
    db = _db(tmp_path)
    url = "https://jobs.example.de/karriere"
    with sqlite3.connect(db) as conn:
        report = import_for_joblist(conn, [
            _row(title="Entwicklungsingenieur", url=url),
            _row(title="Versuchsingenieur", url=url),
        ], apply=True)
    assert report.visible_new == 2
    assert len(_statuses(db)) == 2


def test_prior_seen_record_becomes_visible_without_status_loss(tmp_path: Path) -> None:
    """Die alte Recherche-Version schrieb nur ins Register; jetzt UI sichtbar."""
    db = _db(tmp_path)
    with sqlite3.connect(db) as conn:
        from jobcockpit.storage.seen_jobs import SeenJobStore
        SeenJobStore(conn).upsert(company_name="AVAT Automation", title="Projektingenieur Automatisierung", disposition="Bereits gesehen")
        result = import_for_joblist(conn, [_row()], apply=True)
        assert result.visible_new == 1
        assert conn.execute("SELECT application_id FROM seen_jobs").fetchone()[0] is not None
    assert len(_statuses(db)) == 1


def test_rejected_and_invalid_are_not_treated_as_open(tmp_path: Path) -> None:
    """Ausschluesse, Praktika und falsche Belege gehen nicht in die Jobliste."""
    db = _db(tmp_path)
    out = _row(title="CAD Consultant")
    out["Fit"] = "AUSSCHLUSS"
    invalid = _row(title="Roboter")
    invalid["Geprueft_am"] = (date.today() + timedelta(days=4)).isoformat()
    with sqlite3.connect(db) as conn:
        result = import_for_joblist(conn, [out, _row(title="Praktikum Automatisierung"), invalid], apply=True)
    assert result.skipped == 2
    assert len(result.errors) == 1
    assert _statuses(db) == []


def test_inbox_consumes_only_csv_and_archives(tmp_path: Path) -> None:
    """Inbox-Watcher importiert, sichert und archiviert ohne Duplikate."""
    db = _db(tmp_path)
    inbox = tmp_path / "inbox"
    csv_file = inbox / "runde.csv"
    _write(csv_file, [_row()])
    (inbox / "unfertig.csv.part").write_text("noch kein CSV")
    results = scan_inbox(inbox, db, apply=True)
    assert len(results) == 1
    assert len(_statuses(db)) == 1
    assert len(list((inbox / "verarbeitet").glob("*.csv"))) == 1
    assert len(scan_inbox(inbox, db, apply=True)) == 0


def test_invalid_csv_to_error_folder_without_db_change(tmp_path: Path) -> None:
    """Defekter Export wird sichtbar ausgesondert und niemals importiert."""
    db = _db(tmp_path)
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "defekt.csv").write_text("hello,world\n1,2", encoding="utf-8")
    results = scan_inbox(inbox, db, apply=True)
    assert len(results) == 1
    assert isinstance(results[0][1], str)
    assert list((inbox / "fehler").glob("*.csv"))
    assert _statuses(db) == []


def test_missing_user_or_ambiguous_profile_is_not_guessed(tmp_path: Path) -> None:
    """Ohne eindeutiges Profil startet keine automatische Importueberwachung."""
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    with pytest.raises(ValueError):
        select_db(None, profiles)
    for name in ("Test1", "Test2"):
        (profiles / name).mkdir()
        (profiles / name / "jobcockpit.db").touch()
    with pytest.raises(ValueError):
        select_db(None, profiles)


def test_csv_malformed_rows_rejected(tmp_path: Path) -> None:
    """Zu viele oder zu wenige CSV-Felder werden erkannt."""
    path = tmp_path / "bad.csv"
    path.write_text(
        "Unternehmen,Stelle,Ort,Stellenanzeige,Quelle,Geprueft_am,Fit,Begruendung\n"
        "A,B,C,D,E,F,G\n", encoding="utf-8"
    )
    with pytest.raises(ValueError):
        read_csv(path)


def test_hold_in_seen_register_is_never_reset(tmp_path: Path) -> None:
    """Manuell vorbereitete Stellen bleiben vorbereitet, auch ohne App-ID."""
    db = _db(tmp_path)
    with sqlite3.connect(db) as conn:
        from jobcockpit.storage.seen_jobs import SeenJobStore
        SeenJobStore(conn).upsert(
            company_name="AVAT Automation", title="Projektingenieur Automatisierung",
            disposition="Unterlagen vorbereitet", note="Vier PDFs angelegt",
        )
        result = import_for_joblist(conn, [_row()], apply=True)
        assert result.known == 1
        assert conn.execute("SELECT disposition, note FROM seen_jobs").fetchone() == (
            "Unterlagen vorbereitet", "Vier PDFs angelegt")
    assert _statuses(db) == []


def test_paid_phd_not_filtered_as_student_thesis(tmp_path: Path) -> None:
    """PROMOTIONEN duerfen trotz Beschreibung 'Dissertation' gefunden werden."""
    db = _db(tmp_path)
    phd = _row(title="Wissenschaftlicher Mitarbeiter Promotion")
    phd["Kurztext"] = "Bezahlte Promotion zur Dissertation in Robotik"
    phd["Fit"] = "PROMOTIONEN"
    with sqlite3.connect(db) as conn:
        report = import_for_joblist(conn, [phd], apply=True)
    assert report.visible_new == 1
    assert _statuses(db) == [("Wissenschaftlicher Mitarbeiter Promotion", "FOUND")]
