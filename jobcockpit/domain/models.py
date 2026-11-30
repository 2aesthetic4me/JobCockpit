"""Fachliche Domain-Modelle fuer JobCockpit (Speicher-Schema V3).

Die Datenklassen bilden exakt die Kern-Tabellen des kanonischen Schemas
aus init_db.py bzw. jobcockpit.storage.schema ab:

- statuses      -> Status
- companies     -> Company
- job_sources   -> JobSource (V3: Pause, Herkunft, Freigabe, Statistik)
- applications  -> Application

Provenance ist ein rein fachliches Wertobjekt zur Herkunftsnachweisung und
wird in dieser Ausbaustufe (I02) nicht persistiert.

Alle Datums-/Zeitwerte werden in Dict-Darstellung als ISO-8601-Zeichenketten
serialisiert (datetime.isoformat()). Das Modul ist UI- und persistenzfrei.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Optional, TypeVar

_E = TypeVar("_E", bound=Enum)


class JobStatus(Enum):
    """Zustaende eines Bewerbungsprozesses.

    Die zehn Codes entsprechen exakt dem Referenz-Seed des aktuellen Schemas
    (init_db.STATUSES). T35 ergaenzt FOUND ('Neu gefunden'): Stellen, die ein
    Quellenlauf dauerhaft uebernommen hat.
    """

    NEW = "NEW"
    FOUND = "FOUND"
    INTERESTING = "INTERESTING"
    READY_TO_APPLY = "READY_TO_APPLY"
    APPLIED = "APPLIED"
    INTERVIEW = "INTERVIEW"
    OFFER = "OFFER"
    REJECTED = "REJECTED"
    NO_INTEREST = "NO_INTEREST"
    ARCHIVED = "ARCHIVED"

    @classmethod
    def allowed_transitions(cls, from_status: "JobStatus") -> set["JobStatus"]:
        """Gibt die Menge der direkt erlaubten Folgestatus zurueck.

        Args:
            from_status: Aktueller Status des Bewerbungsprozesses.

        Returns:
            Menge der erlaubten Zielstatus. ARCHIVED ist final und liefert
            eine leere Menge; unbekannte Werte liefern ebenfalls eine leere
            Menge statt zu werfen.
        """
        transitions: dict[JobStatus, set[JobStatus]] = {
            cls.NEW: {cls.INTERESTING, cls.NO_INTEREST, cls.REJECTED},
            # T35: FOUND verhaelt sich wie NEW; Quellenlauf-Treffer koennen
            # weiterverfolgt oder verworfen werden.
            cls.FOUND: {cls.INTERESTING, cls.NO_INTEREST, cls.REJECTED},
            cls.INTERESTING: {cls.READY_TO_APPLY, cls.NO_INTEREST, cls.REJECTED},
            cls.READY_TO_APPLY: {cls.APPLIED, cls.NO_INTEREST, cls.REJECTED},
            cls.APPLIED: {cls.INTERVIEW, cls.NO_INTEREST, cls.REJECTED},
            cls.INTERVIEW: {cls.OFFER, cls.APPLIED, cls.NO_INTEREST, cls.REJECTED},
            cls.OFFER: {cls.ARCHIVED, cls.REJECTED},
            cls.REJECTED: {cls.NEW},
            cls.NO_INTEREST: {cls.NEW},
            cls.ARCHIVED: set(),
        }
        return transitions.get(from_status, set())


def is_status_transition_valid(from_status: str, to_status: str) -> bool:
    """Prueft, ob ein Statusuebergang fachlich erlaubt ist.

    Args:
        from_status: Aktueller Statuscode als String.
        to_status: Zielstatuscode als String.

    Returns:
        True nur, wenn beide Codes bekannte JobStatus-Werte sind und der
        Uebergang laut Uebergangsmatrix erlaubt ist. Unbekannte oder
        fehlerhafte Strings ergeben False, ohne eine Ausnahme zu werfen.
    """
    try:
        source = JobStatus(from_status)
        target = JobStatus(to_status)
    except ValueError:
        return False
    return target in JobStatus.allowed_transitions(source)


class SourceOrigin(str, Enum):
    """Herkunft einer Stellensquelle (Spalte job_sources.origin, V3).

    Attribute:
        NUTZER: Vom Nutzer manuell angelegt.
        VORSCHLAG: Vom Programm vorgeschlagen (muss erst freigegeben werden).
    """

    NUTZER = "nutzer"
    VORSCHLAG = "vorschlag"


class SourceApproval(str, Enum):
    """Freigabestatus einer Stellensquelle (Spalte approval_status, V3).

    Eine Quelle darf nur gecrawlt werden, wenn sie FREIGEGEBEN ist
    (tasks/PHASE2.md, Abschnitt Quellenverwaltung).

    Attribute:
        VORGESCHLAGEN: Wartet auf Entscheidung des Nutzers.
        FREIGEGEBEN: Vom Nutzer bestaetigt, crawlbar.
        ABGELEHNT: Vom Nutzer verworfen, nie crawlbar.
    """

    VORGESCHLAGEN = "vorgeschlagen"
    FREIGEGEBEN = "freigegeben"
    ABGELEHNT = "abgelehnt"


# Quellentypen, die automatisiert gecrawlt werden koennen (PHASE2.md).
# T34 ergaenzt die fuenf offiziellen Programm-Schnittstellen: die vier
# JSON-APIs der Arbeitsagentur (v6), SmartRecruiters, Greenhouse und Ashby
# sowie den RSS-Feed von SAP SuccessFactors.
CRAWLABLE_SOURCE_TYPES: frozenset[str] = frozenset(
    {
        "rss",
        "jsonld_page",
        "sitemap",
        "html_list",
        "ba_api",
        "successfactors_rss",
        "smartrecruiters",
        "greenhouse",
        "ashby",
    }
)

# Alle fachlich erlaubten Quellentypen inklusive manueller Eingabe.
KNOWN_SOURCE_TYPES: frozenset[str] = CRAWLABLE_SOURCE_TYPES | {"manuell"}


def _enum_from_value(
    enum_cls: type[_E],
    value: object,
    field_name: str,
) -> _E:
    """Wandelt einen gespeicherten String in einen Enum-Wert um.

    Args:
        enum_cls: Ziel-Enum-Klasse (z. B. SourceOrigin oder SourceApproval).
        value: Roher Wert aus Dict oder Datenbank.
        field_name: Feldname fuer die Fehlermeldung.

    Returns:
        Der passende Enum-Wert.

    Raises:
        ValueError: Wenn der Wert kein bekannter Code des Enums ist.
    """
    try:
        return enum_cls(value)
    except ValueError as exc:
        raise ValueError(
            f"JobSource.{field_name}: unbekannter Wert {value!r}"
        ) from exc


def _to_iso(value: Optional[datetime]) -> Optional[str]:
    """Serialisiert ein Datetime verlustfrei als ISO-8601-Zeichenkette.

    Args:
        value: Datetime oder None.

    Returns:
        ISO-8601-Zeichenkette oder None.
    """
    return value.isoformat() if value is not None else None


def _from_iso(value: Any) -> Optional[datetime]:
    """Parst einen ISO-Datumswert zurueck in ein Datetime.

    Args:
        value: None, leerer String, Datetime oder ISO-8601-Zeichenkette.

    Returns:
        Datetime oder None bei fehlendem/leerem Wert.

    Raises:
        ValueError: Wenn der Wert weder None/leer noch ein gueltiges
            ISO-8601-Format ist.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


@dataclass
class Company:
    """Ein Unternehmen aus der Tabelle companies (Schema V2).

    Attribute:
        id: Primerschluessel, None vor dem ersten Speichern.
        name: Eindeutiger Firmenname (case-insensitive eindeutig im Schema).
        website: Webseite des Unternehmens.
        career_url: Karriereseite des Unternehmens.
        location: Standortangabe.
        description: Beschreibung des Unternehmens.
        notes: Interne Notizen.
        created_at: Erstellungszeitpunkt.
        updated_at: Letzte Aktualisierung.
    """

    id: Optional[int] = None
    name: str = ""
    website: Optional[str] = None
    career_url: Optional[str] = None
    location: Optional[str] = None
    description: Optional[str] = None
    notes: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    def to_dict(self) -> dict[str, Any]:
        """Wandelt das Modell in ein Dict mit ISO-Datumswerten um.

        Returns:
            Dict mit allen Feldern; Datumsfelder als ISO-Zeichenkette oder None.
        """
        return {
            "id": self.id,
            "name": self.name,
            "website": self.website,
            "career_url": self.career_url,
            "location": self.location,
            "description": self.description,
            "notes": self.notes,
            "created_at": _to_iso(self.created_at),
            "updated_at": _to_iso(self.updated_at),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Company":
        """Erzeugt ein Company-Modell aus einem Dict.

        Args:
            data: Dict mit den Schluesseln des Modells; optionale Schluessel
                duerfen fehlen.

        Returns:
            Neues Company-Objekt.

        Raises:
            ValueError: Wenn ein Datumsfeld ein ungueltiges ISO-Format hat.
        """
        return cls(
            id=data.get("id"),
            name=data.get("name", ""),
            website=data.get("website"),
            career_url=data.get("career_url"),
            location=data.get("location"),
            description=data.get("description"),
            notes=data.get("notes"),
            created_at=_from_iso(data.get("created_at")),
            updated_at=_from_iso(data.get("updated_at")),
        )


@dataclass
class Status:
    """Ein Referenzstatus aus der Tabelle statuses (Schema V2).

    Attribute:
        id: Primerschluessel, None vor dem ersten Speichern.
        code: Eindeutiger Statuscode (z. B. NEW, APPLIED).
        label: Menschlich lesbarer Anzeigename.
        sort_order: Sortierreihenfolge fuer Listen.
        is_terminal: True fuer finalen Status (Seed: OFFER, REJECTED,
            NO_INTEREST, ARCHIVED).
    """

    id: Optional[int] = None
    code: str = ""
    label: str = ""
    sort_order: int = 0
    is_terminal: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Wandelt das Modell in ein Dict um.

        Returns:
            Dict mit allen Feldern des Status.
        """
        return {
            "id": self.id,
            "code": self.code,
            "label": self.label,
            "sort_order": self.sort_order,
            "is_terminal": self.is_terminal,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Status":
        """Erzeugt ein Status-Modell aus einem Dict.

        Args:
            data: Dict mit den Schluesseln des Modells; optionale Schluessel
                duerfen fehlen. Integer 0/1 fuer is_terminal werden zu bool.

        Returns:
            Neues Status-Objekt.
        """
        return cls(
            id=data.get("id"),
            code=data.get("code", ""),
            label=data.get("label", ""),
            sort_order=int(data.get("sort_order", 0)),
            is_terminal=bool(data.get("is_terminal", False)),
        )


@dataclass
class JobSource:
    """Eine konfigurierbare Stellensource aus der Tabelle job_sources (V3).

    Attribute:
        id: Primerschluessel, None vor dem ersten Speichern.
        name: Eindeutiger Source-Name (case-insensitive eindeutig im Schema).
        source_type: Technischer Quellentyp (rss, jsonld_page, sitemap,
            html_list, ba_api, successfactors_rss, smartrecruiters,
            greenhouse, ashby, manuell; Altdaten koennen Legacy-Typen tragen).
        base_url: Basis-URL der Plattform (lesbare Karriereseite fuer Nutzer).
        endpoint: Technische Abfrage-URL einer API- oder Feed-Quelle (T34);
            ein optionaler Platzhalter ``{q}`` wird pro Abfragebegriff durch
            den URL-kodierten Begriff ersetzt. Leer/None bei Seiten-Quellen.
        enabled: True, wenn die Source aktiv ist.
        request_pause_seconds: Pause zwischen Requests pro Host in Sekunden
            (Standard 3.0, crawlbar mindestens 2.0).
        origin: Herkunft der Quelle (nutzer | vorschlag).
        approval_status: Freigabestatus (vorgeschlagen | freigegeben |
            abgelehnt); gecrawlt wird nur bei FREIGEGEBEN.
        found_total: kumulierte Anzahl gefundener Anzeigen aller Laeufe.
        new_total: kumulierte Anzahl neuer Anzeigen aller Laeufe.
        interesting_total: kumulierte Anzahl interessanter Anzeigen.
        last_run_at: Zeitpunkt des letzten Source-Laufs.
        notes: Interne Notizen.
        kategorie: Kategorie aus dem Quellenkatalog, zum Beispiel 'Technik';
            None bei Quellen ohne Katalogkategorie (V12).
        hinweis: Manueller Hinweis zum Umgang mit der Quelle, zum Beispiel
            'Suchmaske im Browser bedienen' (V12).
        search_url_template: Such-URL-Vorlage mit Platzhalter ``{q}`` fuer
            die manuelle Linkliste; None, wenn nur ``base_url`` geoeffnet
            werden kann (V12).
        last_opened_at: Zeitpunkt, wann die Quelle zuletzt aus der Linkliste
            geoeffnet wurde (V12).
        created_at: Erstellungszeitpunkt.
        updated_at: Letzte Aktualisierung.
    """

    id: Optional[int] = None
    name: str = ""
    source_type: str = ""
    base_url: Optional[str] = None
    endpoint: Optional[str] = None
    enabled: bool = True
    request_pause_seconds: float = 3.0
    origin: SourceOrigin = SourceOrigin.NUTZER
    approval_status: SourceApproval = SourceApproval.FREIGEGEBEN
    found_total: int = 0
    new_total: int = 0
    interesting_total: int = 0
    last_run_at: Optional[datetime] = None
    notes: Optional[str] = None
    kategorie: Optional[str] = None
    hinweis: Optional[str] = None
    search_url_template: Optional[str] = None
    last_opened_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @property
    def is_crawlable(self) -> bool:
        """True, wenn die Quelle automatisiert angefragt werden darf.

        Crawlbar ist nur, was aktiviert ist, vom Nutzer freigegeben wurde
        und einen technisch crawlbaren Typ hat (PHASE2.md: 'Eine Quelle
        wird nur gecrawlt, wenn sie vom Nutzer freigegeben ist').

        Returns:
            True nur bei aktiviert + FREIGEGEBEN + CRAWLABLE_SOURCE_TYPES.
        """
        return (
            self.enabled
            and self.approval_status is SourceApproval.FREIGEGEBEN
            and self.source_type in CRAWLABLE_SOURCE_TYPES
        )

    def to_dict(self) -> dict[str, Any]:
        """Wandelt das Modell in ein Dict mit ISO-Datumswerten um.

        Returns:
            Dict mit allen Feldern; Datumsfelder als ISO-Zeichenkette oder
            None, Enums als deren Code-Werte.
        """
        return {
            "id": self.id,
            "name": self.name,
            "source_type": self.source_type,
            "base_url": self.base_url,
            "endpoint": self.endpoint,
            "enabled": self.enabled,
            "request_pause_seconds": self.request_pause_seconds,
            "origin": self.origin.value,
            "approval_status": self.approval_status.value,
            "found_total": self.found_total,
            "new_total": self.new_total,
            "interesting_total": self.interesting_total,
            "last_run_at": _to_iso(self.last_run_at),
            "notes": self.notes,
            "kategorie": self.kategorie,
            "hinweis": self.hinweis,
            "search_url_template": self.search_url_template,
            "last_opened_at": _to_iso(self.last_opened_at),
            "created_at": _to_iso(self.created_at),
            "updated_at": _to_iso(self.updated_at),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JobSource":
        """Erzeugt ein JobSource-Modell aus einem Dict.

        Args:
            data: Dict mit den Schluesseln des Modells; optionale Schluessel
                duerfen fehlen. Integer 0/1 fuer enabled werden zu bool;
                origin und approval_status als Strings zu Enums.

        Returns:
            Neues JobSource-Objekt.

        Raises:
            ValueError: Wenn ein Datumsfeld ein ungueltiges ISO-Format hat
                oder origin/approval_status einen unbekannten Code traegt.
        """
        return cls(
            id=data.get("id"),
            name=data.get("name", ""),
            source_type=data.get("source_type", ""),
            base_url=data.get("base_url"),
            endpoint=data.get("endpoint"),
            enabled=bool(data.get("enabled", True)),
            request_pause_seconds=float(
                data.get("request_pause_seconds", 3.0)
            ),
            origin=_enum_from_value(
                SourceOrigin,
                data.get("origin", SourceOrigin.NUTZER.value),
                "origin",
            ),
            approval_status=_enum_from_value(
                SourceApproval,
                data.get("approval_status", SourceApproval.FREIGEGEBEN.value),
                "approval_status",
            ),
            found_total=int(data.get("found_total", 0)),
            new_total=int(data.get("new_total", 0)),
            interesting_total=int(data.get("interesting_total", 0)),
            last_run_at=_from_iso(data.get("last_run_at")),
            notes=data.get("notes"),
            kategorie=data.get("kategorie"),
            hinweis=data.get("hinweis"),
            search_url_template=data.get("search_url_template"),
            last_opened_at=_from_iso(data.get("last_opened_at")),
            created_at=_from_iso(data.get("created_at")),
            updated_at=_from_iso(data.get("updated_at")),
        )


@dataclass(frozen=True)
class SourceRunRecord:
    """Ein abgeschlossener Source-Lauf (Tabelle search_runs, T05).

    Die Laeufe bilden die Ertragsstatistik 'Treffer pro Lauf' fuer die
    Quellenauswertung (tasks/PHASE2.md, Abschnitt Quellenvorschlaege).

    Attribute:
        source_id: Primerschluessel der Quelle.
        started_at: Startzeitpunkt des Laufs.
        finished_at: Abschlusszeitpunkt oder None (Abbruch/Fehler frueh).
        found_total: Gefundene Aufnahmen im Lauf (inkl. Duplikate).
        new_total: Aufnahmen ohne Duplikattreffer.
        interesting_total: Aufnahmen, die ein aktives Suchprofil treffen.
        success: True, wenn der Lauf regulaer (OK) endete.
        error_message: Ueberspringen-/Abbruchgrund oder None.
    """

    source_id: int
    started_at: datetime
    finished_at: Optional[datetime] = None
    found_total: int = 0
    new_total: int = 0
    interesting_total: int = 0
    success: bool = False
    error_message: Optional[str] = None


@dataclass
class Application:
    """Eine Bewerbung aus der Tabelle applications (Schema V2).

    Attribute:
        id: Primerschluessel, None vor dem ersten Speichern.
        company_id: Fremdschluessel auf companies.id (Pflicht beim Anlegen).
        title: Stellentitel (Pflicht beim Anlegen).
        location: Standort der Stelle.
        url: URL der Ausschreibung.
        source: Name der Quelle, ueber die die Stelle gefunden wurde.
        external_job_id: Stabile Job-ID der Ausserequelle.
        status_id: Fremdschluessel auf statuses.id (Pflicht beim Anlegen).
        discovered_at: Zeitpunkt des Auffindens der Stelle.
        applied_at: Zeitpunkt der Bewerbung.
        deadline: Bewerbungsfrist.
        job_text: Vollstaendiger gesicherter Ausschreibungstext.
        job_summary: Kurze Zusammenfassung der Stelle.
        job_data_json: Normalisierte Rohdaten als JSON-Zeichenkette.
        match_score: Passungsgrad 0..100 oder None.
        match_reason: Begruendung des Passungsgrads.
        notes: Interne Notizen.
        created_at: Erstellungszeitpunkt.
        updated_at: Letzte Aktualisierung.
    """

    id: Optional[int] = None
    company_id: Optional[int] = None
    title: str = ""
    location: Optional[str] = None
    url: Optional[str] = None
    source: Optional[str] = None
    external_job_id: Optional[str] = None
    status_id: Optional[int] = None
    discovered_at: Optional[datetime] = None
    applied_at: Optional[datetime] = None
    deadline: Optional[datetime] = None
    job_text: Optional[str] = None
    job_summary: Optional[str] = None
    job_data_json: Optional[str] = None
    match_score: Optional[int] = None
    match_reason: Optional[str] = None
    notes: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    def to_dict(self) -> dict[str, Any]:
        """Wandelt das Modell in ein Dict mit ISO-Datumswerten um.

        Returns:
            Dict mit allen Feldern; Datumsfelder als ISO-Zeichenkette oder None.
        """
        return {
            "id": self.id,
            "company_id": self.company_id,
            "title": self.title,
            "location": self.location,
            "url": self.url,
            "source": self.source,
            "external_job_id": self.external_job_id,
            "status_id": self.status_id,
            "discovered_at": _to_iso(self.discovered_at),
            "applied_at": _to_iso(self.applied_at),
            "deadline": _to_iso(self.deadline),
            "job_text": self.job_text,
            "job_summary": self.job_summary,
            "job_data_json": self.job_data_json,
            "match_score": self.match_score,
            "match_reason": self.match_reason,
            "notes": self.notes,
            "created_at": _to_iso(self.created_at),
            "updated_at": _to_iso(self.updated_at),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Application":
        """Erzeugt ein Application-Modell aus einem Dict.

        Args:
            data: Dict mit den Schluesseln des Modells; optionale Schluessel
                duerfen fehlen.

        Returns:
            Neues Application-Objekt.

        Raises:
            ValueError: Wenn ein Datumsfeld ein ungueltiges ISO-Format hat.
        """
        return cls(
            id=data.get("id"),
            company_id=data.get("company_id"),
            title=data.get("title", ""),
            location=data.get("location"),
            url=data.get("url"),
            source=data.get("source"),
            external_job_id=data.get("external_job_id"),
            status_id=data.get("status_id"),
            discovered_at=_from_iso(data.get("discovered_at")),
            applied_at=_from_iso(data.get("applied_at")),
            deadline=_from_iso(data.get("deadline")),
            job_text=data.get("job_text"),
            job_summary=data.get("job_summary"),
            job_data_json=data.get("job_data_json"),
            match_score=data.get("match_score"),
            match_reason=data.get("match_reason"),
            notes=data.get("notes"),
            created_at=_from_iso(data.get("created_at")),
            updated_at=_from_iso(data.get("updated_at")),
        )


@dataclass
class Provenance:
    """Wertobjekt zur Herkunftsnachweisung eines Jobangebots.

    Rein fachlich und wird in I02 nicht persistiert. Damit bleibt getrennt
    nachvollziehbar, wo und wann ein nicht vertrauenswuerdiger Inhalt
    gesichert wurde (AGENTS.md: Rohquelle getrennt von Normalisierung).

    Attribute:
        source_url: URL, von der der Inhalt abgerufen wurde.
        source_name: Name der Quelle (z. B. Jobbnorge).
        retrieved_at: Zeitpunkt des Abrufs.
        content_fingerprint: Optionaler Fingerabdruck des gesicherten Inhalts.
    """

    source_url: str = ""
    source_name: str = ""
    retrieved_at: Optional[datetime] = None
    content_fingerprint: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        """Wandelt das Wertobjekt in ein Dict mit ISO-Datumswerten um.

        Returns:
            Dict mit allen Feldern; retrieved_at als ISO-Zeichenkette oder None.
        """
        return {
            "source_url": self.source_url,
            "source_name": self.source_name,
            "retrieved_at": _to_iso(self.retrieved_at),
            "content_fingerprint": self.content_fingerprint,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Provenance":
        """Erzeugt ein Provenance-Objekt aus einem Dict.

        Args:
            data: Dict mit den Schluesseln des Modells; optionale Schluessel
                duerfen fehlen.

        Returns:
            Neues Provenance-Objekt.

        Raises:
            ValueError: Wenn retrieved_at ein ungueltiges ISO-Format hat.
        """
        return cls(
            source_url=data.get("source_url", ""),
            source_name=data.get("source_name", ""),
            retrieved_at=_from_iso(data.get("retrieved_at")),
            content_fingerprint=data.get("content_fingerprint"),
        )
