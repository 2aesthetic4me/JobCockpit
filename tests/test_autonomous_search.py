"""Deterministische Tests fuer kostenlose autonome ATS-Suche ohne Internet."""
from __future__ import annotations

import csv
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from jobcockpit.ingestion.crawler.fetcher import FetchResult
from tools.autonomous_search import (
    Board, Job, classify, collect, due, parse_jobs, read_boards, run_once,
    write_inbox, _https_job_url,
)
from tools.chatgpt_bridge import process_file
from jobcockpit.storage.schema import ensure_schema
import sqlite3


class FakeFetcher:
    """Antwortet aus lokaler URL-Fixture und speichert alle Netzwerkanfragen."""

    def __init__(self, mapping: dict[str, bytes], robots: bytes = b"User-agent: *\nAllow: /\n") -> None:
        """Belegt HTTP-Mappings fuer ATS-Endpunkte und robots.txt."""
        self.mapping = mapping
        self.robots = robots
        self.urls: list[str] = []

    def fetch(self, url: str, **kwargs: object) -> FetchResult:
        """Liefert lokale HTTP-200-Fixtures ohne Internet."""
        self.urls.append(url)
        if url.endswith("/robots.txt"):
            return FetchResult(url, 200, self.robots, "text/plain")
        if url not in self.mapping:
            raise ValueError(f"Unbekannte Fixture: {url}")
        return FetchResult(url, 200, self.mapping[url], "application/json")


def test_greenhouse_europe_and_austria_remote(tmp_path: Path) -> None:
    """Oesterreich-Remote und britische Stellen bleiben im Kandidatenpool."""
    b = Board("Agile Robots", "greenhouse", "agilerobotsse")
    payload = json.dumps({"jobs": [
        {"title": "Junior Mechanical Engineer", "location": {"name": "Vienna, Austria / Remote"},
         "absolute_url": "https://job-boards.eu.greenhouse.io/agilerobotsse/jobs/123456", "content": "CAD, SolidWorks"},
        {"title": "Simulation Engineer", "location": {"name": "London, United Kingdom"},
         "absolute_url": "https://job-boards.eu.greenhouse.io/agilerobotsse/jobs/246810", "content": "FEM"},
        {"title": "Mechanical Engineer", "location": {"name": "Austin, Texas, United States"},
         "absolute_url": "https://job-boards.eu.greenhouse.io/agilerobotsse/jobs/333333", "content": "Mechanical"},
        {"title": "Senior Mechanical Engineer", "location": {"name": "Berlin, Germany"},
         "absolute_url": "https://job-boards.eu.greenhouse.io/agilerobotsse/jobs/444444", "content": "Leader"},
        {"title": "Sales Manager", "location": {"name": "Berlin, Germany"},
         "absolute_url": "https://job-boards.eu.greenhouse.io/agilerobotsse/jobs/555555", "content": "Sales"},
    ]}).encode()
    f = FakeFetcher({b.url(): payload})
    delays: list[float] = []
    rows, errors = collect([b], fetcher=f, delay=delays.append)
    assert errors == []
    assert len(rows) == 2
    assert {r["Fit"] for r in rows} == {"GOOD FIT", "MIDDLE FIT"}
    assert "Austria" in rows[0]["Ort"]
    assert delays[0] >= 2
    assert f.urls[0] == "https://boards-api.greenhouse.io/robots.txt"


def test_ashby_and_unlisted_filtered() -> None:
    """Ashby liefert nur oeffentlich gelistete Jobs."""
    b = Board("Neural Concept", "ashby", "neuralconcept")
    jobs = parse_jobs(b, json.dumps({"jobs": [
        {"title": "CFD Engineer", "location": "Lausanne, Switzerland", "isListed": True,
         "jobUrl": "https://jobs.ashbyhq.com/neuralconcept/a", "descriptionPlain": "CFD"},
        {"title": "Hidden Mechanical Engineer", "isListed": False,
         "jobUrl": "https://jobs.ashbyhq.com/neuralconcept/b"}
    ]}).encode())
    assert len(jobs) == 1
    assert jobs[0].title == "CFD Engineer"


def test_personio_and_lever_parsing() -> None:
    """Personio-XML und Lever-JSON werden ohne KI verarbeitet."""
    p = Board("Wandelbots", "personio", "wandelbots", "jobs.personio.de")
    xml = b'<workzag-jobs><position><id>2820894</id><name>Simulation Engineer</name><office>Dresden</office><jobDescriptions><jobDescription><value>&lt;p&gt;Digital Twin&lt;/p&gt;</value></jobDescription></jobDescriptions></position></workzag-jobs>'
    jobs = parse_jobs(p, xml)
    assert len(jobs) == 1
    assert jobs[0].url.endswith("/job/2820894")
    assert "Digital Twin" in jobs[0].description
    l = Board("RIVR", "lever", "rivr")
    items = [{"text": "Robotics Engineer", "categories": {"location": "Zurich, Switzerland"},
              "hostedUrl": "https://jobs.lever.co/rivr/aaa", "descriptionPlain": "UR5 integration"}]
    assert parse_jobs(l, json.dumps(items).encode())[0].title == "Robotics Engineer"


def test_robots_block_skips_source() -> None:
    """Robots-Sperre verhindert jeden ATS-Abruf."""
    b = Board("SimScale", "greenhouse", "simscale")
    fetch = FakeFetcher({b.url(): b'{}'}, robots=b'User-agent: *\nDisallow: /\n')
    rows, errors = collect([b], fetcher=fetch, delay=lambda _: None)
    assert rows == [] and errors == []
    assert len(fetch.urls) == 1


def test_invalid_feed_only_affects_one_source() -> None:
    """Eine defekte Quelle beendet nicht den gesamten Suchlauf."""
    b1 = Board("PhysicsX", "greenhouse", "physicsx")
    b2 = Board("Neural Concept", "ashby", "neuralconcept")
    fetch = FakeFetcher({b1.url(): b'{invalid', b2.url(): b'{"jobs": [{"title": "Test Engineer", "location": "Munich, Germany", "jobUrl": "https://jobs.ashbyhq.com/neuralconcept/123", "isListed": true}]}'})
    rows, errors = collect([b1, b2], fetcher=fetch, delay=lambda _: None)
    assert len(errors) == 1
    assert len(rows) == 1


def test_invalid_config_and_url_rejected(tmp_path: Path) -> None:
    """Quellen erlauben keine Angreifer-URLs und keine privaten Zielhosts."""
    assert _https_job_url("http://example.com/job/1") is None
    assert _https_job_url("https://example.com:8080/job/1") is None
    with pytest.raises(ValueError):
        Board("Bad", "ashby", "../../secret").url()
    with pytest.raises(ValueError):
        Board("Bad", "personio", "known", "evil.example").url()
    path = tmp_path / "sources.json"
    path.write_text(json.dumps({"boards": [{"company": "Bad", "provider": "ashby", "token": "../bad", "enabled": False}, {"company": "Good", "provider": "greenhouse", "token": "good", "enabled": True}]}))
    assert len(read_boards(path)) == 1


def test_end_to_end_csv_and_bridge(tmp_path: Path) -> None:
    """ATS -> CSV -> JobCockpit-Datenbank, danach null Dubletten."""
    board = Board("Agile Robots", "greenhouse", "agilerobotsse")
    source = tmp_path / "sources.json"
    source.write_text(json.dumps({"boards": [dict(company=board.company, provider=board.provider, token=board.token, enabled=True)]}))
    fetch = FakeFetcher({board.url(): json.dumps({"jobs": [{"title": "Junior Mechanical Engineer", "location": {"name": "Wien, Austria"}, "absolute_url": "https://job-boards.eu.greenhouse.io/agilerobotsse/jobs/99999"}]}).encode()})
    output, count, errors = run_once(sources=source, inbox=tmp_path / "inbox", fetcher=fetch, delay=lambda _: None)
    assert count == 1 and not errors and output is not None
    with output.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["Stellenanzeige"].endswith("/99999")
    db = tmp_path / "test.db"
    with sqlite3.connect(db) as conn:
        ensure_schema(conn)
    first = process_file(output, db, apply=True)
    second = process_file(output, db, apply=True)
    assert first.visible_new == 1 and second.known == 1
    with sqlite3.connect(db) as conn:
        assert conn.execute("select count(*) from applications").fetchone()[0] == 1


def test_scheduling_and_empty_result(tmp_path: Path) -> None:
    """Der Scheduler vermeidet Mehrfachabrufe, leere Suchen erzeugen keine Datei."""
    stamp = tmp_path / "last"
    now = datetime.now(timezone.utc)
    assert due(stamp, now=now)
    stamp.touch()
    assert not due(stamp, now=now)
    assert write_inbox([], tmp_path / "inbox") is None


def test_deutsche_ingenieur_komposita_und_fernremote() -> None:
    """Berufstitel werden auch als deutsches Kompositum erkannt."""
    for title in ("Berechnungsingenieur", "Entwicklungsingenieur", "Konstruktionsingenieur",
                  "Versuchsingenieur", "Projektingenieur", "Automatisierungsingenieur"):
        got = classify(Job("Test GmbH", title, "Home Office, Österreich", "https://example.com/j/1", "", "Test"))
        assert got is not None, title
    assert classify(Job("Test GmbH", "Versuchsingenieur", "São Paulo, Brazil", "https://example.com/j/1", "", "Test")) is None


def test_ba_parser_fixture() -> None:
    """BA liefert Stellen aus bekanntem Offline-Fixture ohne Cloud-KI."""
    b = Board("Bundesagentur für Arbeit", "arbeitsagentur", "Berechnungsingenieur")
    fixture = Path(__file__).parent / "fixtures" / "live_samples" / "ba_v6_jobs_berechnungsingenieur.json"
    if not fixture.is_file():
        pytest.skip("Historische BA-Testfixture fehlt im Quellarchiv")
    jobs = parse_jobs(b, fixture.read_bytes())
    assert len(jobs) == 5
    assert jobs[0].url.startswith("https://www.arbeitsagentur.de/jobsuche/jobdetail/")
    assert "Berechnungsingenieur" in jobs[0].title


def test_same_role_two_cities_two_postings(tmp_path: Path) -> None:
    """Zwei verschiedene ATS-IDs an zwei Standorten sind keine Dublette."""
    db = tmp_path / "test.db"
    with sqlite3.connect(db) as conn:
        ensure_schema(conn)
    first = tmp_path / "jobs1.csv"
    second = tmp_path / "jobs2.csv"
    base = {
        "Unternehmen": "EuroTech GmbH", "Stelle": "Mechanical Engineer",
        "Ort": "Vienna, Austria", "Stellenanzeige": "https://jobs.example.com/jobs/12345",
        "Quelle": "Automatisch abgerufen: Greenhouse", "Geprueft_am": "2026-10-29",
        "Fit": "MIDDLE FIT", "Begruendung": "Fachanforderungen pruefen", "Kurztext": "CAD"
    }
    for path, city, jobid in [(first, "Vienna, Austria", "12345"),
                               (second, "Zurich, Switzerland", "67890")]:
        record = dict(base, Ort=city, Stellenanzeige=f"https://jobs.example.com/jobs/{jobid}")
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(record))
            writer.writeheader()
            writer.writerow(record)
    assert process_file(first, db, apply=True).visible_new == 1
    assert process_file(second, db, apply=True).visible_new == 1
    assert process_file(second, db, apply=True).known == 1
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM applications").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM seen_jobs").fetchone()[0] == 2
