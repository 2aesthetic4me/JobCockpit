"""Quellenkatalog importieren und Such-URLs bauen (T36, tasks/PHASE2.md).

Der Katalog ``quellen/katalog.json`` ist eine lokal gepflegte, geprüfte Liste
von Jobquellen mit Kategorie, Hinweis, Quellentyp und optionaler Such-URL-
Vorlage. Dieses Modul liest den Katalog, vergleicht ihn mit dem Bestand
(Vorschau: neu / vorhanden / geaendert) und importiert ihn idempotent.

Eiserne Grenze aus PHASE2.md: "Das Programm fuegt nie selbststaendig Quellen
zum Crawl hinzu. Der Nutzer entscheidet." Deshalb landet jede importierte
Quelle als ``vorgeschlagen`` (origin ``vorschlag``) und ist erst nach der
Freigabe crawlbar. Der Import ueberschreibt niemals vom Nutzer gepflegte
Felder (Name, Basis-URL, Notiz, Aktivstatus, Freigabe, Pause); er pflegt nur
die katalogeigenen Felder Quellentyp, Endpunkt, Kategorie, Hinweis und
Such-URL-Vorlage nach.

Die Such-URL-Vorlage mit Platzhalter ``{q}`` gehoert zur manuellen Linkliste:
Sie wird pro Abfragebegriff mit URL-kodiertem Begriff gefuellt. Ein Katalog-
eintrag ohne Vorlage fuehrt auf die lesbare Karriereseite (``base_url``).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

from jobcockpit.domain.models import JobSource, SourceOrigin
from jobcockpit.ingestion.exceptions import IngestionError
from jobcockpit.ingestion.source_service import SourceService

#: Platzhalter fuer den Abfragebegriff in einer Such-URL-Vorlage.
SEARCH_TERM_PLACEHOLDER = "{q}"

#: Dateiname des Standardkatalogs relativ zur Repository-Wurzel.
CATALOG_FILENAME = "katalog.json"

#: Ordner des Standardkatalogs relativ zur Repository-Wurzel.
CATALOG_DIRECTORY = "quellen"


class SourceCatalogError(IngestionError):
    """Der Quellenkatalog fehlt, ist defekt oder fachlich unvollstaendig."""


@dataclass(frozen=True)
class CatalogEntry:
    """Ein einzelner Katalogeintrag aus ``quellen/katalog.json``.

    Attribute:
        name: Eindeutiger Quellenname.
        base_url: Lesbare Karriereseite der Quelle.
        source_type: Quellentyp, zum Beispiel ``manuell`` oder ``greenhouse``.
        automatisch: True, wenn die Quelle automatisiert crawlbbar ist.
        endpoint: Technische Abfrage-URL mit optionalem Platzhalter ``{q}``.
        kategorie: Katalogkategorie, zum Beispiel '1. Top-20 Jobplattformen'.
        hinweis: Hinweis zum Umgang mit der Quelle oder None.
        search_url_template: Such-URL-Vorlage mit ``{q}`` oder None.
        beschreibung: Kurzbeschreibung; wird bei Neuanlage zur Quellennotiz.
    """

    name: str
    base_url: str
    source_type: str
    automatisch: bool
    endpoint: str | None = None
    kategorie: str | None = None
    hinweis: str | None = None
    search_url_template: str | None = None
    beschreibung: str | None = None


@dataclass(frozen=True)
class SourceCatalog:
    """Der geladene Quellenkatalog inklusive seiner Abfragebegriffe.

    Attribute:
        stand: Versionsstand des Katalogs (Feld 'stand') oder None.
        herkunft: Herkunft/Erklaerung des Katalogs oder None.
        entries: Katalogeintrage in Katalogreihenfolge.
        query_terms: Abfragebegriffe aus 'suchbegriffe' (deutsch, englisch),
            in Reihenfolge und ohne Duplikate. Nur als Vorschlag gedacht;
            sie werden nie automatisch in einem Suchprofil aktiviert.
    """

    stand: str | None = None
    herkunft: str | None = None
    entries: tuple[CatalogEntry, ...] = ()
    query_terms: tuple[str, ...] = ()


@dataclass(frozen=True)
class CatalogPreview:
    """Vorschau auf einen Katalogimport, ohne etwas zu aendern.

    Attribute:
        new_names: Namen der Quellen, die neu angelegt wuerden.
        changed_names: Namen vorhandener Quellen, deren katalogeigene Felder
            nachgezogen wuerden.
        unchanged_names: Namen vorhandener Quellen, die unveraendert bleiben.
        automatic_names: Namen der als automatisch markierten Eintraege.
    """

    new_names: tuple[str, ...] = ()
    changed_names: tuple[str, ...] = ()
    unchanged_names: tuple[str, ...] = ()
    automatic_names: tuple[str, ...] = ()

    @property
    def total(self) -> int:
        """Anzahl aller Katalogeintrage dieser Vorschau."""
        return len(self.new_names) + len(self.changed_names) + len(
            self.unchanged_names
        )


@dataclass(frozen=True)
class CatalogImportResult:
    """Ergebnis eines Katalogimports (T36).

    Attribute:
        created: Namen der neu angelegten Quellen.
        updated: Namen der nachgezogenen vorhandenen Quellen.
        unchanged: Namen der unveraendert gebliebenen Quellen.
    """

    created: tuple[str, ...] = ()
    updated: tuple[str, ...] = ()
    unchanged: tuple[str, ...] = ()

    @property
    def total(self) -> int:
        """Anzahl aller verarbeiteten Katalogeintrage."""
        return len(self.created) + len(self.updated) + len(self.unchanged)


def default_catalog_path() -> Path:
    """Liefert den Pfad des Standardkatalogs im Repository.

    Der Anker ist das installierte Paket ``jobcockpit``: eine Ebene darueber
    liegt die Repository-Wurzel mit dem Ordner ``quellen``.

    Returns:
        Pfad zu ``quellen/katalog.json`` (existiert nicht garantiert).
    """
    repo_root = Path(__file__).resolve().parent.parent.parent
    return repo_root / CATALOG_DIRECTORY / CATALOG_FILENAME


def _clean_text(value: Any, field: str, entry_index: int) -> str:
    """Prueft ein Pflichtfeld des Katalogs auf nicht-leeren Text.

    Args:
        value: Roher Feldwert aus dem JSON.
        field: Feldname fuer die Fehlermeldung.
        entry_index: Index des Eintrags fuer die Fehlermeldung.

    Returns:
        Der Wert als stripsamer Text.

    Raises:
        SourceCatalogError: Wenn das Feld fehlt, kein Text ist oder leer ist.
    """
    if not isinstance(value, str) or not value.strip():
        raise SourceCatalogError(
            f"Katalogeintrag {entry_index} hat kein gueltiges Feld '{field}'",
            details="Erwartet wird ein nicht-leerer Text.",
        )
    return value.strip()


def _optional_text(value: Any) -> str | None:
    """Liefert ein optionales Textfeld bereinigt oder None.

    Args:
        value: Roher Feldwert; fehlend, None oder leer ergeben None.

    Returns:
        Der stripsame Text oder None.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _parse_entry(raw: Any, index: int) -> CatalogEntry:
    """Wandelt ein Katalog-JSON-Objekt in einen Eintrag um.

    Args:
        raw: Rohes JSON-Objekt des Eintrags.
        index: Eintragsindex fuer praezise Fehlermeldungen.

    Returns:
        Der validierte Katalogeintrag.

    Raises:
        SourceCatalogError: Wenn das Objekt kein Objekt ist oder Pflichtfelder
            (name, base_url, source_type) fehlen oder leer sind.
    """
    if not isinstance(raw, dict):
        raise SourceCatalogError(
            f"Katalogeintrag {index} ist kein Objekt",
            details="Jeder Eintrag muss ein JSON-Objekt sein.",
        )
    name = _clean_text(raw.get("name"), "name", index)
    base_url = _clean_text(raw.get("base_url"), "base_url", index)
    source_type = _clean_text(raw.get("source_type"), "source_type", index)
    return CatalogEntry(
        name=name,
        base_url=base_url,
        source_type=source_type,
        automatisch=bool(raw.get("automatisch", False)),
        endpoint=_optional_text(raw.get("endpoint")),
        kategorie=_optional_text(raw.get("kategorie")),
        hinweis=_optional_text(raw.get("hinweis")),
        search_url_template=_optional_text(raw.get("search_url_template")),
        beschreibung=_optional_text(raw.get("beschreibung")),
    )


def _parse_query_terms(raw: Any) -> tuple[str, ...]:
    """Liest die Abfragebegriffe des Katalogs als geordnete, eindeutige Liste.

    Args:
        raw: Feld 'suchbegriffe'; erwartet ein Objekt mit Textlisten.

    Returns:
        Tuple aller Begriffe in Katalogreihenfolge ohne Duplikate. Ein
        fehlendes oder ungueltiges Feld ergibt eine leere Tuple.
    """
    if not isinstance(raw, dict):
        return ()
    terms: list[str] = []
    seen: set[str] = set()
    for value in raw.values():
        if not isinstance(value, list):
            continue
        for item in value:
            if not isinstance(item, str):
                continue
            cleaned = item.strip()
            if not cleaned or cleaned.casefold() in seen:
                continue
            seen.add(cleaned.casefold())
            terms.append(cleaned)
    return tuple(terms)


def load_source_catalog(path: Path | str) -> SourceCatalog:
    """Laedt und validiert den Quellenkatalog aus einer JSON-Datei.

    Args:
        path: Pfad zu ``katalog.json``.

    Returns:
        Der validierte Katalog mit Eintraegen und Abfragebegriffen.

    Raises:
        SourceCatalogError: Wenn die Datei fehlt, keine JSON-Liste enthaelt,
            die Wurzel kein Objekt ist oder ein Eintrag Pflichtfelder vermisst.
    """
    catalog_path = Path(path)
    if not catalog_path.is_file():
        raise SourceCatalogError(
            "Quellenkatalog nicht gefunden", details=str(catalog_path)
        )
    try:
        raw_text = catalog_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SourceCatalogError(
            "Quellenkatalog konnte nicht gelesen werden",
            details=f"{catalog_path}: {exc}",
        ) from exc
    try:
        document = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise SourceCatalogError(
            "Quellenkatalog ist kein gueltiges JSON",
            details=f"{catalog_path}: Zeile {exc.lineno}, Spalte {exc.colno}",
        ) from exc
    if not isinstance(document, dict):
        raise SourceCatalogError(
            "Quellenkatalog hat kein Objekt als Wurzel",
            details=f"{catalog_path}: erwartet wurde {{...}} mit Feld 'quellen'.",
        )
    raw_entries = document.get("quellen")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise SourceCatalogError(
            "Quellenkatalog hat keine Quellen",
            details=f"{catalog_path}: Feld 'quellen' muss eine Liste sein.",
        )
    entries = tuple(
        _parse_entry(raw, index) for index, raw in enumerate(raw_entries)
    )
    names = [entry.name.casefold() for entry in entries]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise SourceCatalogError(
            "Quellenkatalog hat doppelte Quellennamen",
            details=", ".join(duplicates),
        )
    return SourceCatalog(
        stand=_optional_text(document.get("stand")),
        herkunft=_optional_text(document.get("herkunft")),
        entries=entries,
        query_terms=_parse_query_terms(document.get("suchbegriffe")),
    )


def _url_key(base_url: str | None) -> str:
    """Normalisiert eine Basis-URL als Vergleichsschluessel.

    Args:
        base_url: Basis-URL oder None.

    Returns:
        Kleingeschriebener URL-Text ohne abschliessenden Schraegstrich oder
        leerer String, wenn keine URL gesetzt ist.
    """
    if not base_url:
        return ""
    return base_url.strip().rstrip("/").casefold()


def _name_key(name: str) -> str:
    """Normalisiert einen Quellenname als Vergleichsschluessel.

    Args:
        name: Quellenname.

    Returns:
        Kleingeschriebener, stripsamer Name.
    """
    return name.strip().casefold()


def _index_sources(sources: Iterable[JobSource]) -> dict[str, JobSource]:
    """Baut einen Index ueber den Quellenbestand nach URL- dann Namensschluessel.

    Args:
        sources: Bestehende Quellen.

    Returns:
        Mapping von Vergleichsschluesseln auf Quellen. URL-Schluessel sind mit
        dem Praefix 'url:' versehen, Namensschluessel mit 'name:'.
    """
    index: dict[str, JobSource] = {}
    for source in sources:
        url_key = _url_key(source.base_url)
        if url_key:
            index.setdefault(f"url:{url_key}", source)
        if source.name.strip():
            index.setdefault(f"name:{_name_key(source.name)}", source)
    return index


def _find_existing(
    entry: CatalogEntry, index: dict[str, JobSource]
) -> JobSource | None:
    """Findet die bestehende Quelle zu einem Katalogeintrag.

    Zuerst wird die Basis-URL verglichen, danach der Name; das verhindert
    Duplikate, wenn ein Katalogeintrag spaeter umbenannt wird.

    Args:
        entry: Katalogeintrag.
        index: Index aus _index_sources.

    Returns:
        Die bestehende Quelle oder None, wenn der Eintrag neu ist.
    """
    url_key = _url_key(entry.base_url)
    if url_key:
        found = index.get(f"url:{url_key}")
        if found is not None:
            return found
    return index.get(f"name:{_name_key(entry.name)}")


def _catalog_fields(entry: CatalogEntry) -> dict[str, str | None]:
    """Liefert die katalogeigenen Feldwerte eines Eintrags.

    Args:
        entry: Katalogeintrag.

    Returns:
        Mapping der Felder source_type, endpoint, kategorie, hinweis und
        search_url_template auf ihre Zielwerte.
    """
    return {
        "source_type": entry.source_type,
        "endpoint": entry.endpoint,
        "kategorie": entry.kategorie,
        "hinweis": entry.hinweis,
        "search_url_template": entry.search_url_template,
    }


def _differs(source: JobSource, entry: CatalogEntry) -> bool:
    """Prueft, ob eine Quelle bei einem Import nachgezogen wuerde.

    Args:
        source: Bestehende Quelle.
        entry: Katalogeintrag.

    Returns:
        True, wenn mindestens ein katalogeigenes Feld abweicht.
    """
    for field, value in _catalog_fields(entry).items():
        if getattr(source, field) != value:
            return True
    return False


def preview_source_catalog(
    service: SourceService, catalog: SourceCatalog
) -> CatalogPreview:
    """Vergleicht den Katalog mit dem Bestand, ohne etwas zu aendern.

    Args:
        service: Quellen-Service mit aktuellem Bestand.
        catalog: Geladener Katalog.

    Returns:
        Vorschau mit den Namen der neuen, geaenderten und unveraenderten
        Quellen sowie der automatisch crawlbaren Eintraege.
    """
    index = _index_sources(service.list_sources())
    new_names: list[str] = []
    changed_names: list[str] = []
    unchanged_names: list[str] = []
    automatic_names: list[str] = []
    for entry in catalog.entries:
        if entry.automatisch:
            automatic_names.append(entry.name)
        existing = _find_existing(entry, index)
        if existing is None:
            new_names.append(entry.name)
        elif _differs(existing, entry):
            changed_names.append(entry.name)
        else:
            unchanged_names.append(entry.name)
    return CatalogPreview(
        new_names=tuple(new_names),
        changed_names=tuple(changed_names),
        unchanged_names=tuple(unchanged_names),
        automatic_names=tuple(automatic_names),
    )


def import_source_catalog(
    service: SourceService, catalog: SourceCatalog
) -> CatalogImportResult:
    """Importiert den Katalog idempotent in den Quellenbestand.

    Neue Eintraege werden als Vorschlag mit Freigabestatus ``vorgeschlagen``
    angelegt und sind damit erst nach der Freigabe crawlbar. Vorhandene
    Quellen (Schluessel: Basis-URL, sonst Name) erhalten nur die
    katalogeigenen Felder; Nutzerfelder wie Name, Basis-URL, Notiz,
    Aktivstatus, Freigabe und Pause bleiben unveraendert. Ein zweiter Import
    desselben Katalogs aendert nichts mehr.

    Args:
        service: Quellen-Service fuer Bestand und Schreibzugriff.
        catalog: Geladener Katalog.

    Returns:
        Ergebnis mit den Namen der neu angelegten, nachgezogenen und
        unveraenderten Quellen.

    Raises:
        SourceValidationError: Wenn ein Eintrag einen unbekannten Quellentyp
            oder eine ungueltige Basis-URL hat (gemeldet durch SourceService).
        DuplicateEntityError: Wenn ein Name gleichzeitig neu angelegt wird.
    """
    index = _index_sources(service.list_sources())
    created: list[str] = []
    updated: list[str] = []
    unchanged: list[str] = []
    for entry in catalog.entries:
        existing = _find_existing(entry, index)
        if existing is None:
            service.create_source(
                name=entry.name,
                base_url=entry.base_url,
                source_type=entry.source_type,
                origin=SourceOrigin.VORSCHLAG,
                notes=entry.beschreibung,
                endpoint=entry.endpoint,
                kategorie=entry.kategorie,
                hinweis=entry.hinweis,
                search_url_template=entry.search_url_template,
            )
            created.append(entry.name)
            continue
        changed = False
        for field, value in _catalog_fields(entry).items():
            if getattr(existing, field) != value:
                setattr(existing, field, value)
                changed = True
        if changed:
            service.update_source(existing)
            updated.append(entry.name)
        else:
            unchanged.append(entry.name)
    return CatalogImportResult(
        created=tuple(created),
        updated=tuple(updated),
        unchanged=tuple(unchanged),
    )


def approve_auto_sources(
    service: SourceService, catalog: SourceCatalog
) -> tuple[str, ...]:
    """Gibt genau die als automatisch markierten Katalogquellen frei.

    Freigegeben werden nur Bestandquellen, die einem Katalogeintrag mit
    ``automatisch: true`` zugeordnet sind und noch ``vorgeschlagen`` sind.
    Manuelle Quellen und Quellenvorschlaege aus der Firmenliste bleiben
    unberuehrt; ohne Katalogimport aendert der Aufruf nichts.

    Args:
        service: Quellen-Service mit Schreibzugriff.
        catalog: Geladener Katalog.

    Returns:
        Namen der jetzt freigegebenen Quellen in Katalogreihenfolge.
    """
    index = _index_sources(service.list_sources())
    approved: list[str] = []
    for entry in catalog.entries:
        if not entry.automatisch:
            continue
        existing = _find_existing(entry, index)
        if existing is None:
            continue
        if existing.approval_status.value != "vorgeschlagen":
            continue
        if existing.id is None:
            # Nur gespeicherte Quellen besitzen eine ID; ohne ID fuehrt auch
            # keine Freigabe, deshalb wird der Eintrag offen uebersprungen.
            continue
        service.approve(existing.id)
        approved.append(existing.name)
    return tuple(approved)


def build_search_url(source: JobSource, term: str) -> str | None:
    """Baut die oeffnbare Such-URL einer Quelle fuer einen Abfragebegriff.

    Eine Vorlage mit Platzhalter ``{q}`` wird mit dem URL-kodierten Begriff
    gefuellt (Leerzeichen werden zu ``%20``). Eine Vorlage ohne Platzhalter
    oder ohne Vorlage fuehrt auf die Basis-URL der Quelle.

    Args:
        source: Die Quelle aus der Linkliste.
        term: Abfragebegriff, zum Beispiel 'Simulation Engineer'.

    Returns:
        Die fertige URL oder None, wenn die Quelle keine oeffnbare URL hat.
    """
    cleaned_term = term.strip()
    template = (source.search_url_template or "").strip()
    if SEARCH_TERM_PLACEHOLDER in template:
        encoded = quote(cleaned_term, safe="")
        return template.replace(SEARCH_TERM_PLACEHOLDER, encoded)
    if source.base_url:
        return source.base_url.strip()
    return template or None
