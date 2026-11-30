"""Tests fuer den Quellenkatalog-Import und die Such-URL-Notiz (T36).

Alle Datenbanktests laufen auf temporren SQLite-Dateien in tmp_path mit
vollem Schema (ensure_schema inkl. Seed). Der reale Katalog
quellen/katalog.json wird gelesen, die reale Datenbank data/jobcockpit.db
niemals geoeffnet.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from jobcockpit.domain.models import JobSource, SourceApproval
from jobcockpit.ingestion.exceptions import SourceValidationError
from jobcockpit.ingestion.source_catalog import (
    CatalogEntry,
    SourceCatalog,
    SourceCatalogError,
    approve_auto_sources,
    build_search_url,
    default_catalog_path,
    import_source_catalog,
    load_source_catalog,
    preview_source_catalog,
)
from jobcockpit.ingestion.source_service import SourceService
from jobcockpit.storage.schema import ensure_schema
from jobcockpit.storage.sqlite_repository import JobSourceStore

#: Anzahl der Eintraege im mitgelieferten Katalog quellen/katalog.json.
REAL_CATALOG_SIZE = 89

#: Anzahl der als automatisch markierten Katalogeintrage.
REAL_AUTOMATIC_SIZE = 13


@pytest.fixture()
def service(tmp_path: Path) -> Iterator[SourceService]:
    """SourceService auf frischer Temp-DB inklusive der drei Seed-Quellen."""
    conn = sqlite3.connect(tmp_path / "catalog.db")
    ensure_schema(conn)
    yield SourceService(JobSourceStore(conn))
    conn.close()


def _write_catalog(path: Path, payload: dict) -> Path:
    """Schreibt einen Testkatalog als JSON-Datei.

    Args:
        path: Zieldatei.
        payload: Katalog-Dokument.

    Returns:
        Der Pfad der geschriebenen Datei.
    """
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _mini_catalog(path: Path) -> SourceCatalog:
    """Baut einen kleinen Zweierkatalog (eine automatische, eine manuelle Quelle).

    Args:
        path: Zieldatei fuer den Katalog.

    Returns:
        Der geladene Minikatalog.
    """
    file_path = _write_catalog(
        path,
        {
            "schema": 1,
            "stand": "test",
            "suchbegriffe": {"deutsch": ["CAE-Ingenieur"]},
            "quellen": [
                {
                    "name": "AutoQuelle",
                    "kategorie": "2. Arbeitgeber",
                    "beschreibung": "Feed-Quelle",
                    "base_url": "https://auto.example.invalid/jobs",
                    "source_type": "greenhouse",
                    "automatisch": True,
                    "endpoint": "https://api.example.invalid/v1/boards/x/jobs",
                    "hinweis": "Laeuft automatisch.",
                },
                {
                    "name": "ManuelleQuelle",
                    "kategorie": "1. Plattformen",
                    "beschreibung": "Nur im Browser",
                    "base_url": "https://manual.example.invalid/suche",
                    "source_type": "manuell",
                    "automatisch": False,
                    "search_url_template": (
                        "https://manual.example.invalid/suche?q={q}"
                    ),
                    "hinweis": "Suchmaske im Browser bedienen.",
                },
            ],
        },
    )
    return load_source_catalog(file_path)


# --- Katalog laden ------------------------------------------------------------


def test_default_catalog_path_points_to_repo_catalog() -> None:
    """Der Standardpfad zeigt auf den mitgelieferten Katalog im Repository."""
    path = default_catalog_path()
    assert path.name == "katalog.json"
    assert path.parent.name == "quellen"
    assert path.is_file()


def test_load_real_catalog_has_all_entries_and_terms() -> None:
    """Der echte Katalog laedt 89 Eintraege, Stand und Abfragebegriffe."""
    catalog = load_source_catalog(default_catalog_path())

    assert len(catalog.entries) == REAL_CATALOG_SIZE
    assert catalog.stand
    assert len(catalog.query_terms) > 0
    assert "Simulation Engineer" in catalog.query_terms or any(
        "Engineer" in term for term in catalog.query_terms
    )
    assert len({entry.name for entry in catalog.entries}) == REAL_CATALOG_SIZE
    assert (
        sum(1 for entry in catalog.entries if entry.automatisch)
        == REAL_AUTOMATIC_SIZE
    )


def test_load_catalog_missing_file_raises(tmp_path: Path) -> None:
    """Eine fehlende Katalogdatei wird mit Pfad gemeldet."""
    with pytest.raises(SourceCatalogError) as excinfo:
        load_source_catalog(tmp_path / "missing.json")

    assert "nicht gefunden" in str(excinfo.value)
    assert "missing.json" in str(excinfo.value)


def test_load_catalog_invalid_json_raises(tmp_path: Path) -> None:
    """Defektes JSON fuehrt zu SourceCatalogError mit Position."""
    path = tmp_path / "broken.json"
    path.write_text("{ nicht json", encoding="utf-8")

    with pytest.raises(SourceCatalogError) as excinfo:
        load_source_catalog(path)

    assert "kein gueltiges JSON" in str(excinfo.value)


def test_load_catalog_entry_without_name_raises(tmp_path: Path) -> None:
    """Ein Eintrag ohne Namen bricht den Import mit Feldangabe ab."""
    path = _write_catalog(
        tmp_path / "noname.json",
        {
            "quellen": [
                {"base_url": "https://a.example.invalid", "source_type": "manuell"}
            ]
        },
    )

    with pytest.raises(SourceCatalogError) as excinfo:
        load_source_catalog(path)

    assert "'name'" in str(excinfo.value)


def test_load_catalog_duplicate_names_raise(tmp_path: Path) -> None:
    """Zwei gleiche Quellennamen im Katalog sind ein Fehler."""
    path = _write_catalog(
        tmp_path / "dupes.json",
        {
            "quellen": [
                {
                    "name": "Gleich",
                    "base_url": "https://a.example.invalid",
                    "source_type": "manuell",
                },
                {
                    "name": "gleich",
                    "base_url": "https://b.example.invalid",
                    "source_type": "manuell",
                },
            ]
        },
    )

    with pytest.raises(SourceCatalogError) as excinfo:
        load_source_catalog(path)

    assert "doppelte Quellennamen" in str(excinfo.value)


# --- Import in eine Temp-DB ---------------------------------------------------


def test_import_real_catalog_creates_all_sources_as_suggestions(
    service: SourceService,
) -> None:
    """Der echte Katalog legt 76 Quellen an; keine ist ohne Freigabe crawlbar.

    Die Seed-Quelle 'AcademicTransfer' existiert bereits und wird ueber den
    Namen wiedererkannt, deshalb 75 neue plus eine nachgezogene Quelle.
    """
    catalog = load_source_catalog(default_catalog_path())

    result = import_source_catalog(service, catalog)

    assert result.total == REAL_CATALOG_SIZE
    assert len(result.created) == REAL_CATALOG_SIZE - 1
    assert result.updated == ("AcademicTransfer",)
    assert len(service.list_sources()) == REAL_CATALOG_SIZE + 2
    assert service.crawlable_sources() == []
    imported = service.get_by_name("LinkedIn Jobs")
    assert imported.approval_status is SourceApproval.VORGESCHLAGEN
    assert imported.kategorie
    assert imported.search_url_template


def test_import_is_idempotent_on_second_run(service: SourceService) -> None:
    """Ein zweiter Import desselben Katalogs legt nichts neu an und aendert nichts."""
    catalog = load_source_catalog(default_catalog_path())
    import_source_catalog(service, catalog)
    before = len(service.list_sources())

    second = import_source_catalog(service, catalog)

    assert second.created == ()
    assert second.updated == ()
    assert len(second.unchanged) == REAL_CATALOG_SIZE
    assert len(service.list_sources()) == before


def test_import_keeps_user_fields_and_updates_catalog_fields(
    service: SourceService,
) -> None:
    """Nutzerfelder bleiben erhalten; katalogeigene Felder werden nachgezogen."""
    catalog = load_source_catalog(default_catalog_path())
    import_source_catalog(service, catalog)
    source = service.get_by_name("Bosch")
    service.update_source(
        JobSource(
            id=source.id,
            name=source.name,
            source_type=source.source_type,
            base_url=source.base_url,
            endpoint=source.endpoint,
            enabled=False,
            request_pause_seconds=9.0,
            origin=source.origin,
            approval_status=SourceApproval.ABGELEHNT,
            notes="Ich nutze die Quelle nicht",
            kategorie=source.kategorie,
            hinweis=source.hinweis,
            search_url_template=source.search_url_template,
        )
    )

    result = import_source_catalog(service, catalog)

    assert result.created == ()
    assert "Bosch" not in result.updated
    kept = service.get_by_name("Bosch")
    assert kept.notes == "Ich nutze die Quelle nicht"
    assert kept.enabled is False
    assert kept.approval_status is SourceApproval.ABGELEHNT
    assert kept.request_pause_seconds == 9.0


def test_import_matches_by_url_when_catalog_name_changed(
    service: SourceService, tmp_path: Path
) -> None:
    """Gleiche Basis-URL mit neuem Namen erzeugt keine Doppelquelle."""
    catalog = _mini_catalog(tmp_path / "mini.json")
    import_source_catalog(service, catalog)

    renamed = _write_catalog(
        tmp_path / "mini2.json",
        {
            "quellen": [
                {
                    "name": "AutoQuelle Umbenannt",
                    "base_url": "https://auto.example.invalid/jobs",
                    "source_type": "greenhouse",
                    "automatisch": True,
                }
            ]
        },
    )
    result = import_source_catalog(service, load_source_catalog(renamed))

    assert result.created == ()
    assert result.updated == ("AutoQuelle Umbenannt",)
    names = {source.name for source in service.list_sources()}
    assert "AutoQuelle" in names
    assert "AutoQuelle Umbenannt" not in names


def test_preview_reports_new_then_unchanged(
    service: SourceService, tmp_path: Path
) -> None:
    """Die Vorschau zunaechst neu, nach dem Import unveraendert."""
    catalog = _mini_catalog(tmp_path / "mini.json")

    preview = preview_source_catalog(service, catalog)
    assert preview.new_names == ("AutoQuelle", "ManuelleQuelle")
    assert preview.changed_names == ()
    assert preview.total == 2
    assert preview.automatic_names == ("AutoQuelle",)

    import_source_catalog(service, catalog)
    after = preview_source_catalog(service, catalog)
    assert after.new_names == ()
    assert after.unchanged_names == ("AutoQuelle", "ManuelleQuelle")


def test_preview_reports_changed_when_endpoint_differs(
    service: SourceService, tmp_path: Path
) -> None:
    """Weicht der katalogeigene Endpunkt ab, meldet die Vorschau 'geaendert'."""
    catalog = _mini_catalog(tmp_path / "mini.json")
    import_source_catalog(service, catalog)
    source = service.get_by_name("AutoQuelle")
    source.endpoint = None
    service.update_source(source)

    preview = preview_source_catalog(service, catalog)

    assert preview.changed_names == ("AutoQuelle",)
    assert preview.unchanged_names == ("ManuelleQuelle",)


def test_approve_auto_sources_frees_only_auto_entries(
    service: SourceService, tmp_path: Path
) -> None:
    """Nur die automatischen Katalogquellen werden freigegeben und crawlbar."""
    catalog = _mini_catalog(tmp_path / "mini.json")
    import_source_catalog(service, catalog)

    approved = approve_auto_sources(service, catalog)

    assert approved == ("AutoQuelle",)
    crawlable = {source.name for source in service.crawlable_sources()}
    assert crawlable == {"AutoQuelle"}
    assert service.get_by_name("ManuelleQuelle").approval_status is (
        SourceApproval.VORGESCHLAGEN
    )


def test_approve_auto_sources_is_idempotent(
    service: SourceService, tmp_path: Path
) -> None:
    """Ein zweites Freigabe-Lauf findet nichts mehr zu tun."""
    catalog = _mini_catalog(tmp_path / "mini.json")
    import_source_catalog(service, catalog)
    approve_auto_sources(service, catalog)

    assert approve_auto_sources(service, catalog) == ()


def test_approve_all_auto_sources_matches_catalog_count(
    service: SourceService,
) -> None:
    """Nach dem echten Import sind genau die automatischen Eintraege crawlbar."""
    catalog = load_source_catalog(default_catalog_path())
    import_source_catalog(service, catalog)

    approved = approve_auto_sources(service, catalog)

    assert len(approved) == REAL_AUTOMATIC_SIZE
    assert len(service.crawlable_sources()) == REAL_AUTOMATIC_SIZE


def test_import_rejects_unknown_source_type(
    service: SourceService, tmp_path: Path
) -> None:
    """Ein unbekannter Quellentyp im Katalog wird fachlich abgelehnt."""
    path = _write_catalog(
        tmp_path / "badtype.json",
        {
            "quellen": [
                {
                    "name": "Kaputt",
                    "base_url": "https://kaputt.example.invalid",
                    "source_type": "wildebeest",
                }
            ]
        },
    )

    with pytest.raises(SourceValidationError):
        import_source_catalog(service, load_source_catalog(path))


# --- Such-URL fuer die Linkliste ----------------------------------------------


def _link_source(**overrides: object) -> JobSource:
    """Baut eine Quelle fr die Linkliste mit optionalen Ueberschreibungen.

    Args:
        overrides: Felder, die vom Standardwert abweichen sollen.

    Returns:
        Ein JobSource-Objekt ohne id.
    """
    values: dict[str, object] = {
        "id": 1,
        "name": "Portal",
        "source_type": "manuell",
        "base_url": "https://portal.example.invalid/jobs",
    }
    values.update(overrides)
    return JobSource(**values)  # type: ignore[arg-type]


def test_build_search_url_encodes_term_with_percent_20() -> None:
    """'Simulation Engineer' wird in der Vorlage zu Simulation%20Engineer."""
    source = _link_source(
        search_url_template="https://portal.example.invalid/search?keywords={q}"
    )

    url = build_search_url(source, "Simulation Engineer")

    assert url == "https://portal.example.invalid/search?keywords=Simulation%20Engineer"


def test_build_search_url_encodes_umlauts() -> None:
    """Umlaute und Sonderzeichen werden URL-kodiert, nicht roher eingesetzt."""
    source = _link_source(
        search_url_template="https://portal.example.invalid/s?q={q}"
    )

    url = build_search_url(source, "Strukturdynamik & Festigkeit")

    assert url is not None
    assert "Strukturdynamik%20%26%20Festigkeit" in url
    assert "&" not in url.split("?", 1)[1].split("=", 1)[1]


def test_build_search_url_without_placeholder_uses_base_url() -> None:
    """Eine Vorlage ohne {q} fuehrt auf die Basis-URL der Quelle."""
    source = _link_source(
        base_url="https://portal.example.invalid/jobs",
        search_url_template="https://portal.example.invalid/jobs/neu",
    )

    assert build_search_url(source, "CAE") == "https://portal.example.invalid/jobs"


def test_build_search_url_without_template_uses_base_url() -> None:
    """Ohne Vorlage wird die Basis-URL geoeffnet."""
    source = _link_source(base_url="https://portal.example.invalid/jobs")

    assert build_search_url(source, "CAE") == "https://portal.example.invalid/jobs"


def test_build_search_url_without_any_url_returns_none() -> None:
    """Eine Quelle ohne jede URL hat keinen Link und liefert None."""
    source = _link_source(base_url=None)

    assert build_search_url(source, "CAE") is None


def test_build_search_url_template_only_without_base_url() -> None:
    """Nur eine Vorlage ohne Platzhalter wird als Link benutzt."""
    source = _link_source(
        base_url=None, search_url_template="https://portal.example.invalid/x"
    )

    assert build_search_url(source, "CAE") == "https://portal.example.invalid/x"


def test_catalog_entry_defaults_optional_fields() -> None:
    """Ein Katalogeintrag ohne optionale Felder liefert None statt leer."""
    entry = CatalogEntry(
        name="Minimal",
        base_url="https://min.example.invalid",
        source_type="manuell",
        automatisch=False,
    )

    assert entry.endpoint is None
    assert entry.kategorie is None
    assert entry.hinweis is None
    assert entry.search_url_template is None


def test_empty_catalog_query_terms_are_tolerated(tmp_path: Path) -> None:
    """Ein Katalog ohne suchbegriffe laedt mit leerer Begriffsliste."""
    path = _write_catalog(
        tmp_path / "noterms.json",
        {
            "quellen": [
                {
                    "name": "Ohne Begriffe",
                    "base_url": "https://ohne.example.invalid",
                    "source_type": "manuell",
                }
            ]
        },
    )

    catalog = load_source_catalog(path)

    assert catalog.query_terms == ()
    assert catalog.entries[0].name == "Ohne Begriffe"


def test_empty_quellen_list_raises(tmp_path: Path) -> None:
    """Ein Katalog ohne Quellen ist ein Fehler, kein leerer Erfolg."""
    path = _write_catalog(tmp_path / "empty.json", {"quellen": []})

    with pytest.raises(SourceCatalogError):
        load_source_catalog(path)


def test_source_catalog_defaults_are_empty() -> None:
    """Ein leerer SourceCatalog ist gueltig und zaehlt null Eintraege."""
    catalog = SourceCatalog()

    assert catalog.entries == ()
    assert catalog.query_terms == ()
