"""Gemeinsamer JobCockpit-Agent: beide Modi, nachvollziehbar und ohne Versand."""
from __future__ import annotations

import csv
import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest

from jobcockpit.ingestion.crawler.fetcher import FetchResult
from jobcockpit.storage.schema import ensure_schema
from tools.autonomous_search import Board
from tools.chatgpt_bridge import CSV_HEADERS
from tools.jobcockpit_agent import _read_input, execute_search, main, screen_rows


def _row(title: str = "Junior Mechanical Engineer", **changes: str) -> dict[str, str]:
    """Baut einen gueltigen ChatGPT-Datensatz mit demselben ATS-Feldvertrag."""
    result = {"Unternehmen": "Beispiel Robotics", "Stelle": title,
              "Ort": "Wien, Austria / Remote", "Stellenanzeige": "https://jobs.example.org/jobs/543210",
              "Quelle": "Offizielle ATS-Seite", "Geprueft_am": date.today().isoformat(),
              "Fit": "GOOD FIT", "Begruendung": "CAD und FEM im Profil belegt",
              "Kurztext": "Mechanical engineering, CAD, development and testing"}
    result.update(changes)
    return result


def _db(path: Path) -> Path:
    """Erzeugt ausschliesslich eine neue Test-Datenbank im tmp_path."""
    with sqlite3.connect(path) as conn:
        ensure_schema(conn)
    return path


def _csv(path: Path, rows: list[dict[str, str]]) -> None:
    """Schreibt einen kleinen gueltigen Webrecherche-Snapshot."""
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(CSV_HEADERS))
        writer.writeheader()
        writer.writerows(rows)


class FixtureFetcher:
    """ATS-Fetcher ohne Netzwerk; produziert feste Testantworten."""

    def __init__(self, url: str, payload: bytes) -> None:
        """Initialisiert den Fixture-Feed und den robots-Abruf."""
        self.url = url
        self.payload = payload

    def fetch(self, url: str, **kwargs: object) -> FetchResult:
        """Liefert robots.txt oder JSON; alle anderen URLs sind verboten."""
        if url.endswith("/robots.txt"):
            return FetchResult(url, 200, b"User-agent: *\nAllow: /\n")
        if url != self.url:
            raise ValueError("Fixture-URL nicht freigegeben")
        return FetchResult(url, 200, self.payload)


def test_chatgpt_dry_run_generates_evidence_and_never_writes(tmp_path: Path) -> None:
    """Dry-run bewertet und erstellt CSV/JSON/Markdown ohne Datenbankaenderung."""
    db = _db(tmp_path / "test.db")
    rows = [_row(), _row(), _row("Senior Mechanical Engineer", Stellenanzeige="https://jobs.example.org/jobs/555555")]
    file = tmp_path / "incoming.csv"
    _csv(file, rows)
    run, prefix, count = execute_search(mode="chatgpt", input_file=file, db_path=db, out_dir=tmp_path / "report")
    assert count is None
    assert [x.state for x in run.decisions] == ["READY", "DUPLICATE_IN_RUN", "EXCLUDED"]
    assert len(run.candidates) == 1
    assert "Quellen" in prefix.with_suffix(".md").read_text(encoding="utf-8") or "Web-Verfuegbarkeit" in prefix.with_suffix(".md").read_text(encoding="utf-8")
    assert len(json.loads(prefix.with_suffix(".json").read_text(encoding="utf-8"))["decisions"]) == 3
    with sqlite3.connect(db) as conn:
        assert conn.execute("select count(*) from applications").fetchone()[0] == 0


def test_apply_backup_idempotence_and_applied_status_unchanged(tmp_path: Path) -> None:
    """Nur neue Jobs gelangen in FOUND; erneuter Import loescht keinen Status."""
    db = _db(tmp_path / "test.db")
    file = tmp_path / "incoming.csv"
    _csv(file, [_row()])
    first, out, count = execute_search(mode="chatgpt", input_file=file, db_path=db,
                                       out_dir=tmp_path / "result", apply=True)
    assert first.decisions[0].state == "READY" and count == 1
    assert len(list((tmp_path / "result" / "db_backups").glob("*.db"))) == 1
    with sqlite3.connect(db) as conn:
        status_id = conn.execute("SELECT id FROM statuses WHERE code='APPLIED'").fetchone()[0]
        conn.execute("UPDATE applications SET status_id=?", (status_id,))
        conn.commit()
    second, _, count2 = execute_search(mode="chatgpt", input_file=file, db_path=db,
                                        out_dir=tmp_path / "result", apply=True)
    assert second.decisions[0].state == "KNOWN" and count2 == 0
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 1
        assert conn.execute("SELECT s.code FROM applications a JOIN statuses s ON a.status_id=s.id").fetchone()[0] == "APPLIED"


def test_json_input_and_fit_mismatch_are_auditable(tmp_path: Path) -> None:
    """ChatGPT-JSON und abweichende Fiteinschaetzung werden dokumentiert."""
    f = tmp_path / "results.json"
    f.write_text(json.dumps({"jobs": [_row(Fit="STRETCH")]}, ensure_ascii=False), encoding="utf-8")
    rows = _read_input(f)
    run = screen_rows(rows, mode="chatgpt")
    assert run.decisions[0].state == "READY"
    assert run.decisions[0].declared_fit == "STRETCH"
    assert run.decisions[0].assessed_fit == "GOOD FIT"
    assert any("Fit weicht ab" in s for s in run.decisions[0].notes)


def test_future_dates_and_non_job_links_invalid(tmp_path: Path) -> None:
    """Unzureichende Herkunft wird ausgesondert, statt gespeichert."""
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    rows = [_row(Geprueft_am=tomorrow), _row(Stellenanzeige="http://evil.example/jobs/1"),
            _row(Stelle="", Stellenanzeige="https://jobs.example.org/jobs/666666")]
    result = screen_rows(rows, mode="chatgpt")
    assert all(item.state == "INVALID" for item in result.decisions)
    assert result.candidates == ()


def test_local_and_chatgpt_use_same_screening_and_bridge(tmp_path: Path) -> None:
    """Lokaler ATS-Abruf und Web-CSV gehen durch identische Filter und Importregeln."""
    board = Board("Beispiel Robotics", "greenhouse", "beispielrobotics")
    source = tmp_path / "sources.json"
    source.write_text(json.dumps({"boards": [dict(company=board.company, provider=board.provider,
                                                    token=board.token, enabled=True)]}), encoding="utf-8")
    payload = json.dumps({"jobs": [{"title": "Junior Mechanical Engineer",
                                   "location": {"name": "Wien, Austria / Remote"},
                                   "absolute_url": "https://jobs.example.org/jobs/543210",
                                   "content": "Mechanical engineering, CAD, development and testing"}]}).encode()
    local, _, _ = execute_search(mode="local", sources=source, out_dir=tmp_path / "local",
                                  fetcher=FixtureFetcher(board.url(), payload), delay=lambda _: None)
    file = tmp_path / "incoming.csv"
    _csv(file, [_row(Quelle="Greenhouse API", Begruendung="Fachanforderungen pruefen")])
    external, _, _ = execute_search(mode="chatgpt", input_file=file, out_dir=tmp_path / "chatgpt")
    assert local.decisions[0].state == external.decisions[0].state == "READY"
    assert local.decisions[0].assessed_fit == external.decisions[0].assessed_fit == "GOOD FIT"
    db = _db(tmp_path / "test.db")
    imported, _, count = execute_search(mode="local", sources=source, out_dir=tmp_path / "local2",
                                         db_path=db, apply=True,
                                         fetcher=FixtureFetcher(board.url(), payload), delay=lambda _: None)
    assert count == 1 and imported.decisions[0].state == "READY"
    known, _, _ = execute_search(mode="chatgpt", input_file=file, out_dir=tmp_path / "chat2", db_path=db)
    assert known.decisions[0].state == "KNOWN"


def test_apply_requires_explicit_existing_db(tmp_path: Path) -> None:
    """Die Engine legt niemals bei --apply stillschweigend eine Datenbank an."""
    file = tmp_path / "incoming.csv"
    _csv(file, [_row()])
    with pytest.raises(ValueError, match="--db"):
        execute_search(mode="chatgpt", input_file=file, out_dir=tmp_path / "no_db", apply=True)
    with pytest.raises(ValueError, match="nicht vorhanden"):
        execute_search(mode="chatgpt", input_file=file, db_path=tmp_path / "missing.db",
                       out_dir=tmp_path / "missing_db", apply=True)


def test_untrusted_json_and_cli_error_cases(tmp_path: Path) -> None:
    """Objekte mit Nichttexten sowie fehlende CSV und CLI-Fehler enden kontrolliert."""
    file = tmp_path / "bad.json"
    file.write_text(json.dumps([{"Unternehmen": "AAA", "Stelle": ["bad"]}]), encoding="utf-8")
    with pytest.raises(ValueError, match="Textfeldern"):
        _read_input(file)
    assert main(["search", "--mode", "chatgpt", "--input", str(file),
                 "--out", str(tmp_path / "out")]) == 2
    assert main(["search", "--mode", "chatgpt", "--out", str(tmp_path / "out")]) == 2


def test_source_errors_documented(tmp_path: Path) -> None:
    """Quellenfehler erscheinen im maschinenlesbaren und menschlichen Report."""
    run = screen_rows([_row()], mode="local", source_errors=["Firma: HTTP 429"])
    assert run.source_errors == ("Firma: HTTP 429",)
    assert run.decisions[0].state == "READY"


def test_unknown_title_review_instead_of_silent_drop() -> None:
    """Nicht erkennbare, plausibel recherchierte Titel werden sichtbar geprueft."""
    result = screen_rows([_row("Technical Solutions Specialist")], mode="chatgpt")
    assert result.decisions[0].state == "REVIEW"
    assert not result.candidates
    senior = screen_rows([_row("Senior Mechanical Engineer")], mode="chatgpt")
    assert senior.decisions[0].state == "EXCLUDED"


def test_same_role_same_location_other_url_is_one_job() -> None:
    """Unterschiedliche Tracking-/ATS-URLs verdoppeln dieselbe lokale Rolle nicht."""
    result = screen_rows([_row(), _row(Stellenanzeige="https://jobs.example.org/jobs/888888")],
                         mode="chatgpt")
    assert [x.state for x in result.decisions] == ["READY", "DUPLICATE_IN_RUN"]
    other_city = screen_rows([_row(), _row(Ort="Berlin, Germany",
                                Stellenanzeige="https://jobs.example.org/jobs/888888")], mode="chatgpt")
    assert [x.state for x in other_city.decisions] == ["READY", "READY"]


def test_technical_junior_project_manager_allowed() -> None:
    """Junior-Projektmanager in technischem Umfeld werden nicht pauschal entfernt."""
    good = screen_rows([_row("Technischer (Junior) Projektmanager (m/w/d)")], mode="chatgpt")
    assert good.decisions[0].state == "READY"
    bad = screen_rows([_row("Senior Sales Manager")], mode="chatgpt")
    assert bad.decisions[0].state == "EXCLUDED"


def test_cli_success_prints_review_count(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Der CLI-Erfolgszweig nutzt alle im Report vorhandenen Zustandsnamen."""
    file = tmp_path / "valid.csv"
    _csv(file, [_row()])
    assert main(["search", "--input", str(file), "--out", str(tmp_path / "out")]) == 0
    assert "Kandidaten_ohne_DB=1" in capsys.readouterr().out


def test_export_sort_only_by_declared_fit() -> None:
    """Ausgabe wird vorlaeufig nach Kategorien geordnet, ohne Fit-Prozente zu erfinden."""
    rows = [_row("Simulation Engineer", Fit="MIDDLE FIT",
                 Stellenanzeige="https://jobs.example.org/jobs/456789"),
            _row("Junior Mechanical Engineer", Fit="GOOD FIT")]
    run = screen_rows(rows, mode="chatgpt")
    assert [candidate["Fit"] for candidate in run.candidates] == ["GOOD FIT", "MIDDLE FIT"]
