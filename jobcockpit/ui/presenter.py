"""Displayfreie Praesentator-Logik der JobCockpit-Oberflaeche (I05).

Dieses Modul enthaelt bewusst keine tkinter-/customtkinter-Importe: die
gesamte Fachlogik der UI (Liste, Filter, manuelle Erfassung, Statuswechsel,
lokaler Dateiimport, Bewerbungsordner) ist damit ohne Display, Netzwerk und
Produktionsdatenbank testbar. Die CustomTkinter-Widgets in
jobcockpit.ui.app leiten Benutzeraktionen nur an diesen Presenter weiter und
zeigen seine Ergebnisse an.

Der Presenter arbeitet ausschliesslich gegen das kanonische V2-Schema
(jobcockpit.storage) und verandert die geoeffnete Datenbank niemals: er
prueft die Struktur nur lesend (inspect_schema) und meldet Abweichungen mit
einer handlungsfaehigen UiSetupError. Eine produktive Datenmigration beim
Modulimport findet nicht statt.

Seit R07/I08 schreibt der Presenter Statusuebergaenge in status_history,
protokolliert jeden LLM-Analyseaufruf in llm_runs und bindet einen optional
gesetzten LLM-Provider in den Bewerbungsordner ein; ohne Provider laeuft der
Kern unveraendert ohne Eignungsanalyse.

Seit T07 bündelt der Presenter zusaetzlich die Phase-2-Funktionen:
Quellenverwaltung (SourceService), Suchprofile inkl. Presets und
Filtertest (SearchProfileStore, Tabelle search_profiles), Excel-Import mit
Vorschau (ExcelImportService) und den nutzerausgeloesten Crawl-Lauf
(CrawlEngine mit injizierbarem Fetcher). Der Crawl laeuft synchron und wird
nie automatisch gestartet; das UI kann ihn in einem Hintergrundthread rufen
und ueber abort_crawl() abbrechen.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Final, Optional, Union

from jobcockpit.application_pack.cover_letter import (
    CoverLetterDraft,
    draft_to_payload,
)
from jobcockpit.application_pack.cv_selection import CvLanguage, default_selection
from jobcockpit.application_pack.documents import (
    CV_LAYOUT_BLUEFADE,
    CV_LAYOUT_MASTERPROFIL,
    generate_application_documents,
    generate_cv_document,
)
from jobcockpit.application_pack.evidence import (
    EvidenceLedger,
    ledger_from_profile,
)
from jobcockpit.application_pack.form_fields import (
    FormFields,
    load_form_fields,
    parse_form_fields,
    save_form_fields,
    template_form_fields,
)
from jobcockpit.application_pack.exceptions import (
    ApplicationPackError,
    EvidenceError,
    FormFieldsError,
)
from jobcockpit.application_pack.master_profile import (
    CvMasterProfile,
    load_master_profile,
)
from jobcockpit.application_pack.service import (
    ApplicationPackResult,
    ApplicationPackService,
)
from jobcockpit.candidate.profile_file import (
    KNOWN_PROFILE_KEYS,
    ProfileConfigError,
    load_candidate_profile,
    save_candidate_profile,
)
from jobcockpit.calendar.models import CalendarEvent, EventStatus
from jobcockpit.calendar.service import CalendarService
from jobcockpit.calendar.store import EventStore
from jobcockpit.calendar.suggestions import EventSuggestion
from jobcockpit.domain.candidate_profile import CandidateProfile
from jobcockpit.domain.job_detail import DetailSourceKind, JobDetail, JobRequirement
from jobcockpit.domain.models import (
    CRAWLABLE_SOURCE_TYPES,
    Application,
    Company,
    JobSource,
    Status,
)
from jobcockpit.domain.search_profile import SearchProfile
from jobcockpit.domain.url_safety import is_safe_http_url
from jobcockpit.feedback.classification import MailClassificationGateway
from jobcockpit.feedback.exceptions import MailAccessError
from jobcockpit.feedback.gmail import MailGatewayProtocol
from jobcockpit.feedback.gmail_setup import (
    GmailConnectionMode,
    GmailConnectionState,
    GmailConnectionStatus,
    GmailSetupService,
)
from jobcockpit.feedback.mail_llm_setup import (
    AUDIT_DIRNAME,
    MODE_LLM,
    MODE_LOCAL,
    build_profile_mail_classifier,
)
from jobcockpit.feedback.imap_gateway import (
    ImapGmailGateway,
    KeyringPasswordStore,
    PasswordStoreProtocol,
)
from jobcockpit.feedback.models import (
    FeedbackReport,
    MailCategory,
    MailCheckResult,
    MailSuggestion,
    SuggestionStatus,
    TimelineItem,
)
from jobcockpit.feedback.service import MailFeedbackService
from jobcockpit.feedback.store import MailFeedbackStore
from jobcockpit.ingestion.crawl_adoption import (
    AdoptionOutcome,
    CrawlAdoptionError,
    CrawlJobAdopter,
    FOUND_STATUS_CODE,
    SEEN_DISPOSITION_FOUND,
)
from jobcockpit.ingestion.crawl_settings import (
    CRAWL_SETTINGS_FILENAME,
    CrawlSettings,
    CrawlSettingsError,
    load_crawl_settings,
    save_crawl_settings,
)
from jobcockpit.ingestion.crawler.engine import (
    CrawlEngine,
    CrawlRunReport,
    SourceCrawlReport,
    SourceStatus,
)
from jobcockpit.ingestion.crawler.fetcher import Fetcher, UrllibFetcher
from jobcockpit.ingestion.duplicates import DuplicateCandidate, DuplicateIndex
from jobcockpit.ingestion.exceptions import (
    ExcelImportError,
    IngestionError,
    SourceValidationError,
)
from jobcockpit.ingestion.excel.service import (
    ExcelImportPreview,
    ExcelImportService,
    ImportResult,
)
from jobcockpit.ingestion.extraction import scan_injection
from jobcockpit.ingestion.job_detail import extract_job_detail
from jobcockpit.ingestion.normalization import NormalizedJob, normalize_url
from jobcockpit.ingestion.service import IngestionResult, IngestionService
from jobcockpit.ingestion.source_catalog import (
    CatalogImportResult,
    CatalogPreview,
    SourceCatalog,
    SourceCatalogError,
    approve_auto_sources,
    build_search_url,
    default_catalog_path,
    import_source_catalog,
    load_source_catalog,
    preview_source_catalog,
)
from jobcockpit.ingestion.source_service import (
    DEFAULT_REQUEST_PAUSE_SECONDS,
    TOS_GENERAL_HINT,
    SourceService,
    tos_caution_for_url,
)
from jobcockpit.matching.fit_classes import classify_fit
from jobcockpit.matching.job_type import (
    EXCLUDABLE_JOB_TYPES,
    JobType,
    classify_job_type,
    job_type_from_name,
)
from jobcockpit.matching.profile_filter import FilterResult, apply_search_profile
from jobcockpit.matching.presets import (
    berechnungsingenieur_profile,
    konstrukteur_cad_profile,
    phd_spur_profile,
    good_fit_profile,
    middle_fit_profile,
    stretch_profile,
    promotionen_profile,
)
from jobcockpit.llm.exceptions import LLMError, LlmSettingsError
from jobcockpit.llm.cover_letter_gateway import (
    COVER_LETTER_POLICY,
    CoverLetterGateway,
    detect_job_language,
)
from jobcockpit.llm.gateway import (
    FIT_ANALYSIS_POLICY,
    FIT_ANALYSIS_TASK,
    FitAnalysisGateway,
    LLMProviderProtocol,
    LlmRunRecord,
)
from jobcockpit.llm.models import FitAnalysisRequest, FitAnalysisResponse
from jobcockpit.llm.privacy import PrivacyGate
from jobcockpit.llm.connection_test import ConnectionTestResult, test_provider_entry
from jobcockpit.llm.profile_settings import (
    COVER_LETTER_TASK,
    FIT_ANALYSIS_FLAG,
    KNOWN_TASKS,
    SETTINGS_FILENAME,
    TASK_LABELS,
    TASK_OFF,
    WEB_READER_DAILY_LIMIT_MAX,
    WEB_READER_DAILY_LIMIT_MIN,
    WEB_READER_SEARCH_DAILY_LIMIT_MAX,
    WEB_READER_SEARCH_DAILY_LIMIT_MIN,
    ProfileLlmSettings,
    ProviderEntry,
    ProviderKind,
    WebReaderSettings,
    build_llm_provider,
    default_provider_presets,
    load_profile_llm_settings,
    load_profile_web_reader_settings,
    lookup_server_models,
    parse_llm_section,
    provider_to_dict,
    save_profile_llm_settings,
    save_profile_web_reader_settings,
)
from jobcockpit.llm.web_reader import (
    MAX_SEARCH_TERMS,
    WebReadResult,
    WebSearchHit,
    WebSearchRequest,
    WebSearchResult,
)
from jobcockpit.llm.web_reader_service import (
    WebReaderService,
    check_web_reader_manual_path,
    test_web_reader_command,
)
from jobcockpit.llm.opencode_cli import SubprocessRunnerProtocol
from jobcockpit.llm.providers import (
    CostClass,
    HttpTransportProtocol,
    JsonCompletionProviderProtocol,
)
from jobcockpit.storage.activity import ActivityEntry, ActivityStore
from jobcockpit.storage.exceptions import (
    DuplicateEntityError,
    EntityNotFoundError,
    SchemaError,
)
from jobcockpit.storage.job_details import JobDetailStore
from jobcockpit.storage.migrations import SCHEMA_UPGRADE_HINT
from jobcockpit.storage.schema import SCHEMA_VERSION, inspect_schema
from jobcockpit.storage.search_profiles import (
    SearchProfileStore,
    seed_default_profiles,
)
from jobcockpit.storage.seen_jobs import SeenJobStore
from jobcockpit.storage.sqlite_repository import (
    ApplicationStore,
    CompanyStore,
    JobSourceStore,
    LlmRunStore,
    SourceRunStore,
    StatusStore,
)
from jobcockpit.storage.status_history import (
    StatusHistoryEntry,
    StatusHistoryStore,
)
from jobcockpit.statistics.models import ApplicationRecord
from jobcockpit.statistics.sankey import ApplicationJourney
from jobcockpit.ui.crawl_feedback import (
    crawl_guidance,
    crawl_result_notice,
)
from jobcockpit.ui.exceptions import UiError, UiSetupError, UiValidationError
from jobcockpit.ui.formatting import (
    EMPTY,
    format_datetime,
    format_deadline,
    format_match,
)

#: Erlaubte Dateiendungen fuer den lokalen Dateiimport.
_SUPPORTED_SUFFIXES = frozenset({".html", ".htm", ".json"})


@dataclass(frozen=True)
class ApplicationView:
    """Anzeigefertige Sicht einer Bewerbung fuer Liste und Details.

    Die Werte sind reiner Lesezustand; die Widgets formatieren daraus
    Tabellenzeilen und Detailtexte, ohne selbst Fachlogik zu besitzen.
    """

    id: int
    company: str
    title: str
    location: Optional[str]
    url: Optional[str]
    source: Optional[str]
    status_code: str
    status_label: str
    match_score: Optional[int]
    discovered_at: Optional[datetime]
    applied_at: Optional[datetime]
    deadline: Optional[datetime]
    job_summary: Optional[str]
    notes: Optional[str]
    job_type: Optional[str]
    """Label der Stellenart (z. B. 'Praktikum'); None bei einer regulaeren Stelle."""
    detail_deadline: str = ""
    """Aus dem Anzeigentext extrahierte Frist als ISO-Text; '' ohne Detail (T60).

    Zusammen mit ``deadline`` bildet die Liste die Frist-Anzeige ueber
    ``format_deadline`` (T44): zuerst die Bewerbungsfrist, dann die
    extrahierte Detailfrist.
    """


@dataclass(frozen=True)
class JobTypeCount:
    """Anzahl Bewerbungen einer Stellenart (T55, Aufraeumen und Anzeige)."""

    name: str
    label: str
    count: int


#: Statuscode, den das Aufraeumen unpassender Stellenarten setzt (T55).
NO_INTEREST_STATUS_CODE = "NO_INTEREST"


def _job_type_counts(counts: dict[JobType, int]) -> tuple[JobTypeCount, ...]:
    """Formiert Zaehlen je Stellenart zur Anzeige um.

    Args:
        counts: Zaehlen je Stellenart aus Bestand oder Lauf.

    Returns:
        Eintrag je Stellenart mit mindestens einem Treffer, in Reihenfolge
        der Einstellungsliste.
    """
    return tuple(
        JobTypeCount(name=job_type.name, label=job_type.value, count=counts[job_type])
        for job_type in EXCLUDABLE_JOB_TYPES
        if counts.get(job_type, 0) > 0
    )


@dataclass(frozen=True)
class LlmProviderRow:
    """Eine Zeile der LLM-Einstellungsansicht (T56).

    Anbieterzeilen tragen 'openai_compatible' oder 'opencode' in 'kind',
    Aufgabenzeilen tragen 'aufgabe' und in 'model' die gewaehlte Zuordnung.
    """

    name: str
    kind: str
    base_url: str = ""
    model: str = ""
    api_key_env: str = ""
    cost_class: str = ""


@dataclass(frozen=True)
class LlmProviderDraft:
    """Ein Anbieter aus der Eingabemaske der Einstellungsansicht (T56)."""

    name: str
    kind: str
    base_url: str = ""
    model: str = ""
    api_key_env: str = ""
    cost_class: str = ""


@dataclass(frozen=True)
class LlmConnectionReport:
    """Ergebnis eines Verbindungstests je Anbieter (T56)."""

    name: str
    ok: bool
    message: str
    duration_seconds: float
    models: tuple[str, ...] = ()

    @property
    def summary(self) -> str:
        """Einzeilige Rueckmeldung fuer die Oberflaeche."""
        status = "erreichbar" if self.ok else "nicht erreichbar"
        return f"{self.name}: {status} ({self.duration_seconds:.1f} s)"


#: Kostenklassen der Auswahlliste, in Anzeigereihenfolge (T56).
COST_CLASS_LABELS: tuple[str, ...] = (
    CostClass.FREE.value,
    CostClass.PAID.value,
    CostClass.UNKNOWN.value,
)

#: Arten der Auswahlliste, in Anzeigereihenfolge (T56).
PROVIDER_KIND_LABELS: tuple[str, ...] = (
    ProviderKind.OPENAI_COMPATIBLE.value,
    ProviderKind.OPENCODE.value,
)

#: Marker in 'kind', der in der Ansicht eine Aufgabe von einem Anbieter trennt (T56).
TASK_ROW_KIND = "aufgabe"


def _cost_class_of_label(label: str, provider_name: str) -> CostClass:
    """Kostenschluessel der Maske als Kostenklasse (T56).

    Args:
        label: gewaehlter Text der Kostenklassen-Auswahl.
        provider_name: Anbietername fuer die Meldung.

    Returns:
        Die passende ``CostClass``.

    Raises:
        LlmSettingsError: Der Text ist keine bekannte Kostenklasse.
    """
    text = label.strip().lower()
    for member in CostClass:
        if text in (member.value, member.name.lower()):
            return member
    raise LlmSettingsError(
        f"llm.providers.{provider_name}.cost_class ist unbekannt: '{label}'",
        details=f"erlaubt: {', '.join(COST_CLASS_LABELS)}",
    )


def _provider_entry_from_draft(draft: LlmProviderDraft) -> ProviderEntry:
    """Formiert eine Maskenzeile zum Anbieter-Datensatz (T56).

    Args:
        draft: Anbieterzeile aus der Eingabemaske.

    Returns:
        Anbieter-Datensatz; inhaltliche Fehler prueft die Validierung.

    Raises:
        LlmSettingsError: Art oder Kostenklasse der Maske ist unbekannt.
    """
    name = draft.name.strip()
    try:
        kind = ProviderKind(draft.kind.strip())
    except ValueError as exc:
        raise LlmSettingsError(
            f"llm.providers.{name}.type ist unbekannt: '{draft.kind}'",
            details=f"erlaubt: {', '.join(PROVIDER_KIND_LABELS)}",
        ) from exc
    return ProviderEntry(
        name=name,
        kind=kind,
        base_url=draft.base_url.strip(),
        model=draft.model.strip(),
        api_key_env=draft.api_key_env.strip(),
        cost_class=_cost_class_of_label(draft.cost_class, name),
    )


def _llm_settings_error_text(exc: LlmSettingsError) -> str:
    """Formiert einen Einstellungsfehler zur einzeiligen Anzeige um (T56)."""
    text = exc.message
    if exc.details:
        text = f"{text} ({exc.details})"
    return text


def llm_task_cost_label(settings: ProfileLlmSettings, task: str) -> str:
    """Nennt die Kostenklasse des einer Aufgabe zugewiesenen Anbieters (T56).

    Args:
        settings: Wirksame LLM-Einstellungen.
        task: Aufgabenschluessel aus ``KNOWN_TASKS``.

    Returns:
        Kostenklasse des zugewiesenen Anbieters, sonst 'aus'.
    """
    entry = settings.provider_for_task(task)
    if entry is None:
        return TASK_OFF
    return entry.cost_class.value


def _llm_section_dict(
    providers: Sequence[ProviderEntry],
    tasks: Mapping[str, str],
    *,
    monthly_token_budget: Optional[int] = None,
) -> dict[str, object]:
    """Baut aus Maske und Zuordnung den rohen llm-Abschnitt (T56).

    Args:
        providers: Anbieter in Eingabereihenfolge.
        tasks: Zuordnung je Aufgabe ('aus' oder Anbieterschluessel).
        monthly_token_budget: bestehende Tokengrenze, None ohne Begrenzung.

    Returns:
        Abschnitt mit 'providers' und 'tasks' fuer die Validierung.
    """
    section: dict[str, object] = {
        "enabled": any(value != TASK_OFF for value in tasks.values()),
        "providers": {entry.name: provider_to_dict(entry) for entry in providers},
        "tasks": dict(tasks),
    }
    if monthly_token_budget is not None:
        section["monthly_token_budget"] = monthly_token_budget
    return section


#: Erlaubte Sortierschluessel der Bewerbungsliste (T22).
_SORT_KEYS: frozenset[str] = frozenset(
    {
        "company",
        "title",
        "location",
        "status",
        "deadline",
        "match",
        "discovered",
        "art",
    }
)


def _search_norm(text: str) -> str:
    """Normalisiert Such- und Feldtext vergleichbar: NFC plus casefold.

    Args:
        text: Rohtext aus Benutzereingabe oder Datenbankfeld.

    Returns:
        NFC-normalisierter, ge-casefoldter Text; dadurch findet 'müller'
        auch 'MÜLLER' und umgekehrt, unabhaengig von der Kodierungsform.
    """
    return unicodedata.normalize("NFC", text).casefold()


def _as_utc(moment: Optional[datetime]) -> Optional[datetime]:
    """Macht Zeitstempel vergleichbar; naive Werte gelten als UTC.

    Args:
        moment: Zeitstempel oder None.

    Returns:
        Bewusster Zeitstempel (naive werden als UTC interpretiert) oder
        None; nur so sortieren gemischte Zeitzonen fachlich richtig.
    """
    if moment is None:
        return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment


def _view_matches_query(view: ApplicationView, needle: str) -> bool:
    """Prueft, ob der normalisierte Suchtext in einem Anzeigefeld steht.

    Args:
        view: Sicht einer Bewerbung.
        needle: Normalisierter, nicht leerer Suchtext (NFC + casefold).

    Returns:
        True, wenn Firma, Stelle, Ort oder Notiz den Suchtext enthaelt.
    """
    for text in (view.company, view.title, view.location, view.notes):
        if text and needle in _search_norm(text):
            return True
    return False


def _sort_value(
    view: ApplicationView, sort_key: str
) -> Optional[Union[str, int, datetime]]:
    """Liefert den vergleichbaren Sortierwert einer Sicht oder None.

    Args:
        view: Sicht einer Bewerbung.
        sort_key: Erlaubter Schluessel aus ``_SORT_KEYS``.

    Returns:
        Normalisierter Text, bewusster Zeitstempel oder Punktzahl; None,
        wenn das Feld leer ist - solche Zeilen wandern ans Listenende.
    """
    if sort_key == "company":
        return _search_norm(view.company) or None
    if sort_key == "title":
        return _search_norm(view.title) or None
    if sort_key == "location":
        return _search_norm(view.location) if view.location else None
    if sort_key == "status":
        return _search_norm(view.status_label) or None
    if sort_key == "art":
        return _search_norm(view.job_type) if view.job_type else None
    if sort_key == "deadline":
        return _as_utc(view.deadline)
    if sort_key == "match":
        return view.match_score
    return _as_utc(view.discovered_at)


def _sort_views(
    views: list[ApplicationView], sort_key: str, descending: bool
) -> list[ApplicationView]:
    """Sortiert Sichten; leere Werte bleiben in beide Richtungen am Ende.

    Args:
        views: Unsortierte Sicht-Objekte.
        sort_key: Erlaubter Schluessel aus ``_SORT_KEYS``.
        descending: True fuer absteigende Reihenfolge der gefuellten Werte.

    Returns:
        Neue Liste: gefuellte Werte nach sort_key (bei Gleichstand nach ID),
        anschliessend die leeren Werte stabil nach ID aufsteigend.
    """
    filled: list[tuple[Union[str, int, datetime], int, ApplicationView]] = []
    empty: list[ApplicationView] = []
    for view in views:
        value = _sort_value(view, sort_key)
        if value is None:
            empty.append(view)
        else:
            filled.append((value, view.id, view))
    filled.sort(key=lambda entry: (entry[0], entry[1]), reverse=descending)
    empty.sort(key=lambda view: view.id)
    return [view for _value, _view_id, view in filled] + empty


@dataclass(frozen=True)
class ManualEntry:
    """Fachliche Eingabe des Dialogs 'Stelle hinzufuegen' (manuelle Erfassung)."""

    company: str
    title: str
    location: str = ""
    url: str = ""
    source: str = "Manuell"
    status_code: str = "NEW"
    notes: str = ""


#: Quellenname einer Stelle, die der KI-Webleser gelesen hat (T72).
KI_WEB_READER_SOURCE: Final[str] = "KI-Webleser"

#: Notiz, die jede aus einer Vorschau uebernommene Stelle traegt (T72).
KI_WEB_READER_NOTE: Final[str] = (
    "Von der KI gelesen - bitte im Original pruefen"
)
KI_WEB_SEARCH_NOTE: Final[str] = "Von der KI gefunden - bitte im Original pruefen"

#: Warnhinweis, wenn der Seitentext moegliche Anweisungszeilen enthaelt (T72).
KI_WEB_READER_INJECTION_NOTE: Final[str] = (
    "Warnung: Der Text der Seite enthaelt moegliche Anweisungszeilen. "
    "Er wird nur als Text gespeichert und nirgends ausgefuehrt."
)


@dataclass(frozen=True)
class JobLinkPreview:
    """Vorschau einer von der KI gelesenen Stelle vor der Uebernahme (T72).

    Die Felder tragen die vom Dialog ggf. geaenderten Werte; ``evidence``,
    ``read_at``, ``reader`` und ``reader_answer`` bleiben ungeaendert aus dem
    validierten Leseergebnis, damit die Provenienz erhalten bleibt.

    Attribute:
        title: Stellenbezeichnung aus der Vorschau.
        company: Firmenname aus der Vorschau.
        location: Einsatzort aus der Vorschau.
        description: Anzeigentext (untrusted, nur Daten).
        url: exakte gelesene Adresse der Stellenanzeige.
        evidence: kurzer Beleg, was und wo die KI gelesen hat.
        read_at: Zeitpunkt des Lesens (tz-bewusst).
        reader: Kennung des Lesers (z. B. 'codex').
        reader_answer: die validierte JSON-Antwort der KI als Felddict.
        notes: eigene Notiz aus dem Dialog (vor der Uebernahme ergaenzbar).
        duplicate_of: Bewerbung-id einer bereits vorhandenen Dublette oder None.
        warnings: Hinweistexte (Injection, Dublette) fuer die Oberflaeche.
    """

    title: str
    company: str
    location: str
    description: str
    url: str
    evidence: str
    read_at: datetime
    reader: str
    reader_answer: Mapping[str, Any]
    notes: str = ""
    duplicate_of: Optional[int] = None
    warnings: tuple[str, ...] = ()
    source_note: str = KI_WEB_READER_NOTE


@dataclass(frozen=True)
class PortalSearchState:
    """Auskunft vor der KI-Portalsuche fuer die Oberflaeche (T73).

    Attribute:
        ready: True, wenn die Suche heute noch starten darf.
        reason: Grund, warum die Suche nicht bereit ist; leer, wenn bereit.
        used: bereits genutzte Portalsuchen des heutigen Tages.
        limit: erlaubte Portalsuchen pro Kalendertag.
    """

    ready: bool
    reason: str
    used: int
    limit: int


@dataclass(frozen=True)
class PortalSearchHit:
    """Ein Fund einer KI-Portalsuche, noch nicht geprueft oder uebernommen (T73).

    Attribute:
        preview: Vorschau im Format der Linkuebernahme (T72), mit der Notiz
            "Von der KI gefunden - bitte im Original pruefen".
        duplicate_label: Hinweis auf eine bereits vorhandene Stelle oder leer.
    """

    preview: JobLinkPreview
    duplicate_label: str = ""


@dataclass(frozen=True)
class PortalSearchOutcome:
    """Ergebnis einer KI-Portalsuche fuer die Oberflaeche (T73).

    Attribute:
        portal_name: Name der durchsuchten Quelle.
        portal_url: Adresse, gegen die die Fundstellen geprueft wurden.
        hits: Fundstellen der KI, in ihrer Reihenfolge.
        discarded: Zahl der verworfenen Fundstellen (fremde Adresse oder ohne
            Titel), die die Oberflaeche nie zu sehen bekommt.
        evidence: kurzer Beleg des Lesers, was durchsucht wurde.
    """

    portal_name: str
    portal_url: str
    hits: tuple[PortalSearchHit, ...] = ()
    discarded: int = 0
    evidence: str = ""


def _web_read_answer(result: WebReadResult) -> dict[str, Any]:
    """Rekonstruiert die validierte JSON-Antwort des Weblesers als Felddict.

    Der Reader hat die Antwort streng gegen ``WEB_READ_SCHEMA`` geprueft;
    dieses Dict sammelt genau diese Schemafelder, damit die Uebernahme die
    KI-Antwort als Rohquellenbeleg mitschreiben kann, ohne das Leseergebnis
    als Objekt durch die UI zu schleifen.

    Args:
        result: validiertes Leseergebnis des Weblesers.

    Returns:
        Dict der Schemafelder der Antwort (Werte wie vom Reader geliefert).
    """
    return {
        "readable": result.readable,
        "title": result.title,
        "company": result.company,
        "location": result.location,
        "description_excerpt": result.description_excerpt,
        "apply_url": result.apply_url,
        "posted": result.posted,
        "evidence": result.evidence,
    }


@dataclass(frozen=True)
class ImportOutcome:
    """Ergebnis eines lokalen Dateiimports.

    Args:
        application_id: ID der neu angelegten Bewerbung oder None, wenn der
            Import als Duplikat erkannt und nicht angelegt wurde.
        duplicate: Erkannter Duplikatkandidat oder None.
        normalized: Normalisierte Jobdaten aus der Ingestion.
    """

    application_id: Optional[int]
    duplicate: Optional[DuplicateCandidate]
    normalized: NormalizedJob


@dataclass(frozen=True)
class PackOutcome:
    """Ergebnis einer Bewerbungsordner-Erzeugung.

    Args:
        pack_dir: Endgueltiger Ordner des Bewerbungsordners.
        files: darin erzeugte Dateien.
        warnings: Hinweise (z. B. fehlende Rohquelle, unbelegte Angaben).
    """

    pack_dir: Path
    files: tuple[Path, ...]
    warnings: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class JobDetailView:
    """Anzeigefertige Sicht des aufbereiteten Stellendetails (T12).

    Args:
        application_id: Bewerbung, zu der das Detail gehoert.
        found: False, wenn fuer diese Bewerbung noch kein Detail gespeichert
            ist; die uebrigen Felder sind dann leer.
        description: bereinigter Beschreibungstext (immer noch untrusted).
        requirements: gelesene Anforderungen mit Profilabgleich.
        gaps: Anforderungen, die laut Profilabgleich noch offen sind.
        tasks: Aufgabenabschnitt, sonst leer.
        contact: Ansprechpartner bzw. Kontaktweg, sonst leer.
        deadline: Bewerbungsfrist als ISO-Datum, sonst leer.
        route: Bewerbungsroute, z. B. 'E-Mail', sonst leer.
        source_kind: Herkunft der Details als lesbarer Wert.
        warnings: Hinweise der Aufbereitung (z. B. Injection-Verdaacht).
        updated_at: Zeitstempel der letzten Speicherung, sonst leer.
    """

    application_id: int
    found: bool = False
    description: str = ""
    requirements: tuple[JobRequirement, ...] = field(default_factory=tuple)
    gaps: tuple[JobRequirement, ...] = field(default_factory=tuple)
    tasks: str = ""
    contact: str = ""
    deadline: str = ""
    route: str = ""
    source_kind: str = ""
    warnings: tuple[str, ...] = field(default_factory=tuple)
    updated_at: str = ""


@dataclass(frozen=True)
class FitView:
    """Deterministische Fit-Einschaetzung fuer das Detailfenster (T12).

    Die Werte stammen aus ``matching.fit_classes`` und damit ohne jedes LLM;
    erfundene Kandidatenaussagen sind damit ausgeschlossen.

    Args:
        available: False, wenn kein Profil oder kein Anzeigentext vorliegt.
        fit_class: Fit-Klasse als lesbarer Text, sonst leer.
        excluded: True, wenn eine harte Pflichtanforderung fehlt.
        reasons: Begruendung der Einstufung in deutscher Sprache.
        gaps: Luecken, also offen gebliebene Anforderungen.
        note: Grund fuer ``available=False``, sonst leer.
    """

    available: bool = False
    fit_class: str = ""
    excluded: bool = False
    reasons: tuple[str, ...] = field(default_factory=tuple)
    gaps: tuple[str, ...] = field(default_factory=tuple)
    note: str = ""


@dataclass(frozen=True)
class ApplyPreview:
    """Datenschutz-Vorschau vor dem Anlegen des Bewerbungsordners (T12).

    Die Vorschau zeigt ausschliesslich lokal, welche Dateien in welchen Ordner
    geschrieben wuerden, und stellt unmissverstaendlich klar, dass nichts
    versendet und kein Formular ausgefuellt wird.

    Args:
        application_id: Bewerbung, fuer die der Ordner entstehen wuerde.
        target_dir: Ordner, den der naechste Lauf anlegen wuerde.
        files: geplante Dateinamen.
        route: erkannte Bewerbungsroute, sonst leer.
        deadline: Bewerbungsfrist als ISO-Datum, sonst leer.
        url: exakte Anzeige-URL der Stelle.
        missing_fields: Labels leer gebliebener Personalfelder.
        warnings: Hinweise (z. B. fehlende Personalkonfiguration).
        privacy_notes: feste Datenschutz-Hinweise der Vorschau.
    """

    application_id: int
    target_dir: Path
    files: tuple[str, ...] = field(default_factory=tuple)
    route: str = ""
    deadline: str = ""
    url: str = ""
    missing_fields: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)
    privacy_notes: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class DocumentsOutcome:
    """Ergebnis des Dokumentenlaufs zu einem Bewerbungsordner (T58).

    Der Lauf ist absichtlich gespraechig: Auch wenn das Anschreiben nicht
    entstehen konnte (LLM aus, Providerfehler, Timeout, Abbruch), bleiben
    Ordner und Lebenslauf benutzbar, und ``error`` nennt den Grund in
    verstehbarer Sprache.

    Attributes:
        pack_dir: Bewerbungsordner, in dem gerendert wurde.
        cover_pdf: Gerendertes Anschreiben, sonst None.
        cv_pdf: Gerendeter Lebenslauf, sonst None.
        cover_preview: Vorschautext des Anschreibens (Absatzfoermig).
        evidence_note: Kurzfassung der Belegpruefung aus dem Entwurf.
        warnings: Hinweise (z. B. uebersprungene Zertifikate, Sprachwahl).
        error: Grund fuer ein fehlendes Anschreiben, sonst leer.
        cover_enabled: True, wenn die Aufgabe ``cover_letter`` im Profil
            freigeschaltet war.
        cancelled: True, wenn der Nutzer den Lauf abgebrochen hat.
    """

    pack_dir: Path
    cover_pdf: Optional[Path] = None
    cv_pdf: Optional[Path] = None
    cover_preview: str = ""
    evidence_note: str = ""
    warnings: tuple[str, ...] = field(default_factory=tuple)
    error: str = ""
    cover_enabled: bool = False
    cancelled: bool = False


class _ApplicationRunRecorder:
    """Adapter: haelt LLM-Laeufe einer konkreten Bewerbung fest (M2).

    Der Gateway erwartet ein Recorder-Objekt mit record_llm_run; dieser
    Adapter reichert jeden LlmRunRecord mit der Bewerbungs-ID an und
    schreibt ihn in den llm_runs-Store.
    """

    def __init__(self, store: LlmRunStore, application_id: int | None) -> None:
        """Initialisiert den Adapter mit Store und Bewerbungsbezug.

        Args:
            store: Schreibender llm_runs-Store.
            application_id: Bewerbung, der die Laeufe zugeordnet werden.
        """
        self._store = store
        self._application_id = application_id

    def record_llm_run(self, run: LlmRunRecord) -> None:
        """Reichert die Bewerbungs-ID an und schreibt den Nachweis.

        Args:
            run: Abgeschlossener oder fehlgeschlagener LLM-Lauf.
        """
        self._store.record_llm_run(
            replace(run, application_id=self._application_id)
        )


def _require_search_terms(profile: SearchProfile) -> None:
    """Leeres Suchprofil: wirft dieselbe Meldung fuer Anlage und Update (T60).

    Ein Profil ohne einzigen Begriff trifft im Filter nie eine Stelle
    (``apply_search_profile`` begruendet das mit "leeres Suchprofil").
    Sowohl ``create_search_profile`` als auch ``update_search_profile``
    fangen diese Falle ab, statt das Profil stillzulegen.

    Args:
        profile: Das zu pruefende Suchprofil.

    Raises:
        UiValidationError: Alle Begriffsgruppen sind leer oder enthalten
            nur Leerzeichen.
    """
    if not any(
        term.strip() for group in profile.term_groups for term in group.terms
    ):
        raise UiValidationError(
            "Suchprofil braucht mindestens einen Suchbegriff.",
            details=(
                "Ohne Begriffe in den Begriffsgruppen trifft das Profil "
                "keine einzige Stelle. Bitte mindestens einen Begriff "
                "eintragen, z. B. 'Beruf: CAD, Konstruktion'."
            ),
        )


class CockpitPresenter:
    """Fachlogik der JobCockpit-Oberflaeche ohne jedes GUI.

    Der Presenter kapselt die SQLite-Stores, die Ingestion, den
    Bewerbungsordner-Service sowie die Phase-2-Dienste (Quellenverwaltung,
    Suchprofile, Excel-Import, Crawl-Engine). Er oeffnet genau eine
    Verbindung auf die angegebene Datenbank, prueft sie lesend gegen das
    aktuelle Schema (``SCHEMA_VERSION``) und legt niemals Schemaenderungen
    an. Der Crawl-Lauf oeffnet
    fuer die Dauer des Laufs eine eigene Verbindung, damit das UI ihn in
    einem Hintergrundthread ohne Thread-Konflikte steuern kann.

    Raises:
        UiSetupError: Wenn die Datenbankdatei fehlt oder ein fremdes Schema
            hat; die Meldung nennt den Login als naechsten Schritt, weil dort
            die Profildatenbank migriert wird.
    """

    def __init__(
        self,
        db_path: Path,
        pack_root: Optional[Path] = None,
        fit_provider: Optional[LLMProviderProtocol] = None,
        evidence_ledger: Optional[EvidenceLedger] = None,
        fetcher_factory: Optional[Callable[[], Fetcher]] = None,
        mail_gateway: Optional[MailGatewayProtocol] = None,
        mail_classifier: Optional[MailClassificationGateway] = None,
        catalog_path: Optional[Path] = None,
        gmail_token_dir: Optional[Path] = None,
        imap_credential_store: Optional[PasswordStoreProtocol] = None,
        imap_gateway_factory: Optional[Callable[[str], MailGatewayProtocol]] = None,
        settings_path: Optional[Path] = None,
        templates_dir: Optional[Path] = None,
    ) -> None:
        """Oeffnet die Datenbank und richtet Stores, Ingestion und Packs ein.

        Args:
            db_path: Pfad zur SQLite-Datei im aktuellen Schema
                (``SCHEMA_VERSION``, z. B. data/jobcockpit.db).
            pack_root: Zielwurzel fuer Bewerbungsordner; Standard ist
                application_packs/ neben dem data-Ordner der Datenbank.
            fit_provider: Optionaler LLM-Provider fuer die Eignungsanalyse;
                None laeuft den Kern ohne LLM (R07-Finding M1). Seit T50 wird
                in diesem Fall aus den Profileinstellungen gebaut: nur wenn
                ``llm.enabled`` und ``llm.fit_analysis`` gesetzt sind, sonst
                bleibt die Analyse regelbasiert. Jeder Versuch wird
                automatisch in llm_runs protokolliert (R07-Finding M2).
            evidence_ledger: Optionales Kandidatenprofil fuer Packs und die
                Eignungsanalyse; None bedeutet 'kein freigegebenes Profil'.
                Seit T50 fuellt der Presenter den Ledger in diesem Fall aus
                der Personalkonfiguration neben der Datenbank.
            fetcher_factory: Factory fuer den Crawl-Fetcher; Default ist
                UrllibFetcher. Tests injizieren einen Fake-Fetcher, damit nie
                ein echtes Netzwerk angefasst wird.
            mail_gateway: Optionaler, nur lesender Postfach-Zugang (T13);
                None bedeutet 'Gmail nicht eingerichtet' und laesst jede
                Postfachpruefung mit einer klaren Meldung scheitern.
            mail_classifier: Optionaler LLM-Klassifikator hinter dem
                Datenschutz-Gate; ohne ihn klassifiziert die lokale Heuristik.
            catalog_path: Optionaler Pfad zum Quellenkatalog (T36); Standard
                ist quellen/katalog.json in der Repository-Wurzel.
            gmail_token_dir: Optionaler Profil-Tokens-Ordner (T38); wenn
                angegeben, stehen Einrichtungsassistent, Verbindungsstatus
                und Trennen fuer Gmail zur Verfuegung.
            imap_credential_store: Optionale Ablage fuer App-Passwoerter
                (T39); Standard ist der Betriebsystem-Schluesselbund
                (keyring). Tests injizieren eine Attrappe ohne Dateiablage.
            imap_gateway_factory: Optionale Factory fuer den
                nur lesenden IMAP-Gateway (T39); Tests injizieren eine
                Attrappe, damit nie ein echtes Postfach angefasst wird.
            settings_path: Optionale ``settings.json`` des Profils (T50);
                Standard ist die Datei neben der Datenbank. Sie enthaelt den
                ``llm``-Abschnitt, aus dem der Provider der Eignungsanalyse
                gebaut wird, und das Zielverzeichnis des LLM-Audit-Logs.
            templates_dir: Optionale Vorlagenwurzel fuer die Dokumenten-
                renderer und die Master-JSON (T58); Standard ist ``templates``
                in der Repository-Wurzel. Tests zeigen sie auf einen Temp-
                Ordner mit synthetischen Vorlagen, damit die echten
                Personenvorlagen im Test nie geoeffnet werden.

        Raises:
            UiSetupError: Datenbank fehlt oder weicht vom aktuellen Schema ab.
        """
        self._db_path = Path(db_path)
        if not self._db_path.exists():
            raise UiSetupError(
                f"Datenbank nicht gefunden: {self._db_path}",
                details=SCHEMA_UPGRADE_HINT,
            )
        try:
            self._conn = sqlite3.connect(self._db_path)
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            inspect_schema(self._conn)
        except SchemaError as exc:
            self._conn.close()
            raise UiSetupError(
                f"Datenbank weicht vom erwarteten V{SCHEMA_VERSION}-Schema ab: "
                f"{exc.message}",
                details=(
                    SCHEMA_UPGRADE_HINT
                    + " Das UI selbst veraendert die Datenbank nicht; die "
                    "Pruefung meldet jede fehlende Tabelle und jede fehlende "
                    "Spalte."
                ),
            ) from exc
        self._apps = ApplicationStore(self._conn)
        self._companies = CompanyStore(self._conn)
        self._statuses = StatusStore(self._conn)
        self._history = StatusHistoryStore(self._conn)
        self._llm_runs = LlmRunStore(self._conn)
        self._source_store = JobSourceStore(self._conn)
        self._source_service = SourceService(self._source_store)
        self._profile_store = SearchProfileStore(self._conn)
        self._seen = SeenJobStore(self._conn)
        self._run_store = SourceRunStore(self._conn)
        self._activity = ActivityStore(self._conn)
        self._details = JobDetailStore(self._conn)
        self._excel = ExcelImportService(self._conn)
        self._mail_feedback = MailFeedbackStore(self._conn)
        self._mail = MailFeedbackService(
            self._apps,
            self._companies,
            self._statuses,
            self._history,
            self._mail_feedback,
            gateway=mail_gateway,
            classification_gateway=mail_classifier,
        )
        self._mail_gateway = mail_gateway
        self._mail_classifier = mail_classifier
        self._mail_llm_mode = (
            MODE_LLM if mail_classifier is not None else MODE_LOCAL
        )
        self._gmail_setup = (
            GmailSetupService(gmail_token_dir)
            if gmail_token_dir is not None
            else None
        )
        self._imap_store: PasswordStoreProtocol = (
            imap_credential_store if imap_credential_store is not None
            else KeyringPasswordStore()
        )
        self._imap_gateway_factory: Callable[[str], MailGatewayProtocol] = (
            imap_gateway_factory
            if imap_gateway_factory is not None
            else self._build_imap_gateway
        )
        self._sync_active_mail_gateway()
        self._events = EventStore(self._conn)
        self._calendar = CalendarService(self._events, self._mail_feedback)
        self._fetcher_factory: Callable[[], Fetcher] = (
            fetcher_factory if fetcher_factory is not None else UrllibFetcher
        )
        self._crawl_engine: Optional[CrawlEngine] = None
        self._last_crawl_report: Optional[CrawlRunReport] = None
        self._fit_provider = fit_provider
        self._evidence_ledger = (
            evidence_ledger if evidence_ledger is not None else EvidenceLedger()
        )
        self._ingestion = IngestionService(duplicate_index=DuplicateIndex())
        self._pack_root = (
            Path(pack_root)
            if pack_root is not None
            else self._db_path.resolve().parent.parent / "application_packs"
        )
        self._profile_path = self._db_path.resolve().parent / "profile.json"
        self._form_fields_path = self._db_path.resolve().parent / "form_fields.json"
        self._catalog_path = (
            Path(catalog_path)
            if catalog_path is not None
            else default_catalog_path()
        )
        self._crawl_settings_path = (
            self._db_path.resolve().parent / CRAWL_SETTINGS_FILENAME
        )
        self._crawl_settings: Optional[CrawlSettings] = None
        self._last_crawl_adoption: Optional[AdoptionOutcome] = None
        # Merkt je Bewerbung die erkannte Stellenart, damit die Liste sie
        # nicht bei jedem Aufbau erneut im Anzeigentext suchen muss (T55).
        self._job_type_cache: dict[int, tuple[tuple[str, int, int], Optional[str]]] = {}
        self._seed_duplicate_index()

        # --- LLM aus den Profileinstellungen (T50) ---
        # Der 'llm'-Abschnitt der Profildatei entscheidet, ob die
        # Eignungsanalyse ein lokales Modell fragt. Ohne Hauptschalter oder
        # ohne ausdrueckliche Freigabe der Funktion bleibt der Regelbefund
        # der einzige Befund; ein ungueltiger Abschnitt wird nicht
        # verschluckt, sondern als Warnung im Bewerbungsordner sichtbar.
        self._settings_path = (
            Path(settings_path)
            if settings_path is not None
            else self._db_path.resolve().parent / SETTINGS_FILENAME
        )
        self._templates_dir = (
            Path(templates_dir)
            if templates_dir is not None
            else Path(__file__).resolve().parents[2] / "templates"
        )
        self._llm_setup_warnings: list[str] = []
        self._fit_privacy_gate: Optional[PrivacyGate] = None
        if fit_provider is None:
            fit_provider, gate_enabled = self._load_profile_fit_provider()
            if gate_enabled and fit_provider is not None:
                self._fit_privacy_gate = self._build_fit_privacy_gate()
        if fit_provider is not None:
            self._fit_provider = fit_provider
        # Jeder LLM-Lauf zaehlt: der Mail-Klassifikator schreibt in dasselbe
        # Lauf-Archiv wie die Eignungsanalyse.
        if self._mail_classifier is not None:
            self._mail_classifier.attach_run_recorder(self._llm_runs)
        # Nachweise stammen aus der Personalkonfiguration; nur eine injizierte
        # Nachweisliste laesst diese Bruecke entfallen.
        if evidence_ledger is None:
            self._evidence_ledger = self._ledger_from_profile()

    # ------------------------------------------------------------------
    # Umgebung / Lifecycle
    # ------------------------------------------------------------------

    @property
    def pack_root(self) -> Path:
        """Zielwurzel, in der Bewerbungsordner angelegt werden."""
        return self._pack_root

    def close(self) -> None:
        """Schliesst die Datenbankverbindung des Presenters."""
        self._conn.close()

    # ------------------------------------------------------------------
    # Liste, Filter, Details
    # ------------------------------------------------------------------

    def statuses(self) -> list[Status]:
        """Liefert alle Status in Sortierreihenfolge fuer Auswahlmenues."""
        return self._statuses.list()

    def list_applications(
        self,
        status_code: Optional[str] = None,
        query: str = "",
        sort_key: str = "discovered",
        descending: bool = True,
    ) -> list[ApplicationView]:
        """Liefert Bewerbungen mit Statusfilter, Suche und Sortierung (T22).

        Args:
            status_code: Optionaler Filter (z. B. 'NEW'); None liefert alle.
            query: Suchtext ueber Firma, Stelle, Ort und Notizen; Vergleiche
                nutzen NFC-Normalisierung und casefold, Teiltreffer zaehlen.
                Leerer oder nur aus Leerzeichen bestehender Suchtext filtert
                nichts.
            sort_key: Eine der Spalten 'company', 'title', 'location',
                'status', 'art', 'deadline', 'match', 'discovered'.
            descending: True fuer absteigende Reihenfolge der gefuellten
                Werte.

        Returns:
            Sicht-Objekte in Sortierreihenfolge; leere Werte (None bzw.
            leerer Text) stehen in beide Richtungen am Ende. Datumswerte
            werden als datetime verglichen, naive Zeitstempel gelten als
            UTC, damit gemischte Zeitzonen fachlich richtig liegen.

        Raises:
            UiValidationError: Wenn sort_key nicht einer der erlaubten
                Schluessel aus ``_SORT_KEYS`` ist.
        """
        if sort_key not in _SORT_KEYS:
            raise UiValidationError(
                f"Unbekannter Sortierschluessel {sort_key!r}; erlaubt sind: "
                + ", ".join(sorted(_SORT_KEYS))
                + "."
            )
        status_by_id = {s.id: s for s in self._statuses.list()}
        company_by_id = {c.id: c for c in self._companies.list()}
        needle = _search_norm(query.strip())
        views: list[ApplicationView] = []
        for app in self._apps.list():
            status = status_by_id.get(app.status_id)
            if status_code is not None and (
                status is None or status.code != status_code
            ):
                continue
            company = company_by_id.get(app.company_id)
            detail = self._details.find(app.id if app.id is not None else -1)
            view = ApplicationView(
                id=app.id if app.id is not None else -1,
                company=company.name if company else "Unbekannte Firma",
                title=app.title,
                location=app.location,
                url=app.url,
                source=app.source,
                status_code=status.code if status else "?",
                status_label=status.label if status else "Unbekannt",
                match_score=app.match_score,
                discovered_at=app.discovered_at,
                applied_at=app.applied_at,
                deadline=app.deadline,
                job_summary=app.job_summary,
                notes=app.notes,
                job_type=self._job_type_label(app),
                detail_deadline=detail.deadline if detail is not None else "",
            )
            if needle and not _view_matches_query(view, needle):
                continue
            views.append(view)
        return _sort_views(views, sort_key, descending)

    def _job_type_label(self, app: Application) -> Optional[str]:
        """Liefert das Stellenart-Label einer Bewerbung fuer die Liste (T55).

        Die Erkennung laeuft ueber Titel und Anzeigentext; das Ergebnis wird
        je Bewerbung bis zu einer Aenderung von Titel oder Text gemerkt.

        Args:
            app: Bewerbung aus der Datenbank.

        Returns:
            Deutsches Label der Stellenart ('Praktikum', 'Ausbildung',
            ...) oder None, wenn die Stelle regulaer ist.
        """
        if app.id is None:
            return None
        text = app.job_text or ""
        fingerprint = (app.title, len(text), hash(text))
        cached = self._job_type_cache.get(app.id)
        if cached is not None and cached[0] == fingerprint:
            return cached[1]
        job_type = classify_job_type(app.title, text)
        label = None if job_type is JobType.REGULAER else job_type.value
        self._job_type_cache[app.id] = (fingerprint, label)
        return label

    def overview_counts(self) -> list[tuple[str, str, int]]:
        """Zaehlt Bewerbungen je Status fuer Uebersicht und Statuschips.

        Die Zaehlen stammen aus derselben Quelle wie ``list_applications``
        (ohne Statusfilter), damit die Sidebar-Zahlen und die Liste nie
        voneinander abweichen.

        Returns:
            Liste der Triple (Code, Label, Anzahl). Der erste Eintrag ist
            'Alle' mit der Gesamtzahl, danach folgt jeder Status in exakt
            derselben Reihenfolge wie ``statuses()``. Bewerbungen ohne
            gueltigen Status (code '?') zahlen nur in die Gesamtzahl, damit
            kein Status doppelt gezaehlt wird und die Liste der Statuszeilen
            vollstaendig bleibt.
        """
        statuses = self._statuses.list()
        status_by_id = {status.id: status for status in statuses}
        counts: dict[str, int] = {}
        total = 0
        for app in self._apps.list():
            total += 1
            status = status_by_id.get(app.status_id)
            if status is not None:
                counts[status.code] = counts.get(status.code, 0) + 1
        rows: list[tuple[str, str, int]] = [("Alle", "Alle", total)]
        rows.extend(
            (status.code, status.label, counts.get(status.code, 0))
            for status in statuses
        )
        return rows

    def application(self, application_id: int) -> Optional[ApplicationView]:
        """Liefert die Ansicht einer einzelnen Bewerbung oder None."""
        try:
            app = self._apps.get(application_id)
        except EntityNotFoundError:
            return None
        status = self._statuses.get(app.status_id) if app.status_id else None
        company = self._companies.get(app.company_id) if app.company_id else None
        detail = self._details.find(app.id if app.id is not None else application_id)
        return ApplicationView(
            id=app.id if app.id is not None else application_id,
            company=company.name if company else "Unbekannte Firma",
            title=app.title,
            location=app.location,
            url=app.url,
            source=app.source,
            status_code=status.code if status else "?",
            status_label=status.label if status else "Unbekannt",
            match_score=app.match_score,
            discovered_at=app.discovered_at,
            applied_at=app.applied_at,
            deadline=app.deadline,
            job_summary=app.job_summary,
            notes=app.notes,
            job_type=self._job_type_label(app),
            detail_deadline=detail.deadline if detail is not None else "",
        )

    def application_detail_rows(
        self, application_id: int
    ) -> list[tuple[str, str]] | None:
        """Baut die Label-Wert-Zeilen des strukturierten Detailpanels (T24).

        Args:
            application_id: ID der ausgewaehlten Bewerbung.

        Returns:
            Sechs Zeilen ``(Label, Wert)`` in der Reihenfolge Status,
            Quelle, Gefunden, Beworben, Frist, Match; Zeit- und Match-Werte
            ueber ``jobcockpit.ui.formatting`` einheitlich formatiert und
            fehlende Werte als ``—``. Die Frist nimmt zuerst den Wert der
            Bewerbung und faellt auf die aus dem Anzeigentext extrahierte
            Detailfrist zurueck (T44). None, wenn es die Bewerbung nicht gibt.
        """
        view = self.application(application_id)
        if view is None:
            return None
        return [
            ("Status", view.status_label),
            ("Quelle", view.source or EMPTY),
            ("Gefunden", format_datetime(view.discovered_at)),
            ("Beworben", format_datetime(view.applied_at)),
            (
                "Frist",
                format_deadline(
                    view.deadline,
                    view.detail_deadline,
                    empty=EMPTY,
                ),
            ),
            ("Match", format_match(view.match_score)),
        ]

    def job_url(self, application_id: int) -> Optional[str]:
        """Liefert die Job-URL zur ID, damit das UI sie im Browser oeffnet.

        T28: Unsichere URLs (``file:``, ``javascript:``, eingebettete
        Newlines, Text) werden als None zurueckgegeben, damit das UI sie
        nie an ``webbrowser.open`` uebergibt. Der Presenter oeffnet selbst
        keinen Browser und fragt kein Netzwerk ab.
        """
        app = self._app_or_error(application_id)
        url = app.url or None
        if url is None or not is_safe_http_url(url):
            return None
        return url

    # ------------------------------------------------------------------
    # Manuelle Erfassung und Statuswechsel
    # ------------------------------------------------------------------

    def add_manual_application(self, entry: ManualEntry) -> int:
        """Legt eine manuell erfasste Stelle inkl. Firma/Status an.

        Args:
            entry: Fachliche Eingabe aus dem Erfassungsdialog.

        Returns:
            Die ID der neu angelegten Bewerbung.

        Raises:
            UiValidationError: Firma oder Stelle leer, Status unbekannt oder
                die URL ist keine sichere http/https-Adresse (T28).
            UiError: Statusreferenz besitzt keine ID.
        """
        company_name = entry.company.strip()
        title = entry.title.strip()
        if not company_name or not title:
            raise UiValidationError("Firma und Stelle sind Pflichtfelder.")
        url = entry.url.strip()
        if url and not is_safe_http_url(url):
            raise UiValidationError(
                "Die Stellenanzeigen-URL ist ungueltig oder unsicher.",
                details="Erlaubt sind nur http://- und https://-Adressen "
                "ohne Leerzeichen und Steuerzeichen.",
            )
        status_id = self._status_id_or_error(entry.status_code)
        company = self._get_or_create_company(company_name)
        application = Application(
            company_id=company.id,
            title=title,
            location=entry.location.strip() or None,
            url=url or None,
            source=entry.source.strip() or "Manuell",
            status_id=status_id,
            discovered_at=datetime.now(timezone.utc),
            notes=entry.notes.strip() or None,
        )
        self._apps.create(application)
        if application.id is None:
            raise UiError("Bewerbung wurde nicht gespeichert.")
        self._history.record(
            application_id=application.id,
            old_status_id=None,
            new_status_id=status_id,
            note="Bewerbung angelegt",
        )
        return application.id

    def set_status(self, application_id: int, status_code: str) -> None:
        """Setzt den Status einer Bewerbung (wie im Prototyp frei waehlbar).

        Wie im Prototyp wird bei unveraendertem Status keine Historienzeile
        geschrieben; beim Wechsel nach APPLIED setzt der Presenter
        applied_at, falls noch kein Bewerbungsdatum gesetzt ist.

        Args:
            application_id: ID der Bewerbung.
            status_code: Zielstatuscode aus der Statusliste.

        Raises:
            UiValidationError: Bewerbung oder Status unbekannt.
            UiError: Statusreferenz besitzt keine ID.
        """
        status = self._status_or_error(status_code)
        new_status_id = self._require_status_id(status)
        app = self._app_or_error(application_id)
        old_status_id = app.status_id
        if old_status_id == new_status_id:
            return
        app.status_id = new_status_id
        if status.code == "APPLIED" and app.applied_at is None:
            app.applied_at = datetime.now(timezone.utc)
        self._apps.update(app)
        self._history.record(
            application_id=application_id,
            old_status_id=old_status_id,
            new_status_id=new_status_id,
        )

    # ------------------------------------------------------------------
    # Gmail-Rueckmeldungen (T13: nur lesend, Bestaetigung ist Pflicht)
    # ------------------------------------------------------------------

    def check_mailbox(self, max_results: int = 50) -> MailCheckResult:
        """Prueft das Postfach und legt Klassifikationsvorschlaege ab.

        Der Abruf ist nur lesend. Es wird kein Status geaendert und keine Mail
        versendet; Bestaetigungen erfolgen spaeter ueber
        `confirm_mail_suggestion`.

        Args:
            max_results: Hoechstzahl abzurufender Mails.

        Returns:
            MailCheckResult mit Zaehlen fuer die UI.

        Raises:
            MailAccessError: Gmail ist nicht eingerichtet oder der Zugriff
                wurde abgelehnt.
            FeedbackError: Speichern oder Klassifikation fehlgeschlagen.
        """
        return self._mail.check_mailbox(max_results=max_results)

    def run_mail_check(self, max_results: int = 50) -> MailCheckResult:
        """Fuehrt die Postfachpruefung aus einem Hintergrundthread heraus aus.

        SQLite-Verbindungen sind an ihren Erzeuger-Thread gebunden. Deshalb
        oeffnet dieser Lauf - wie der Crawl-Lauf - eine eigene Verbindung
        und baut die Stores vollstaendig in dem Thread auf, der ihn startet.

        Args:
            max_results: Hoechstzahl abzurufender Mails.

        Returns:
            MailCheckResult mit Zaehlen fuer die UI.

        Raises:
            MailAccessError: Gmail ist nicht eingerichtet oder der Zugriff
                wurde abgelehnt.
            FeedbackError: Speichern oder Klassifikation fehlgeschlagen.
        """
        worker_conn = sqlite3.connect(self._db_path)
        try:
            worker_conn.execute("PRAGMA foreign_keys=ON")
            worker_conn.execute("PRAGMA busy_timeout=5000")
            worker_service = MailFeedbackService(
                ApplicationStore(worker_conn),
                CompanyStore(worker_conn),
                StatusStore(worker_conn),
                StatusHistoryStore(worker_conn),
                MailFeedbackStore(worker_conn),
                gateway=self.active_mail_gateway(),
                classification_gateway=self._mail_classifier,
            )
            return worker_service.check_mailbox(max_results=max_results)
        finally:
            worker_conn.close()

    # ------------------------------------------------------------------
    # Gmail-Einrichtung (T38): Status, Schluesseldatei, Verbinden, Trennen
    # ------------------------------------------------------------------

    def gmail_connection_status(self) -> GmailConnectionStatus:
        """Liefert den Gmail-Verbindungsstatus ohne jeden Netzwerkzugriff.

        Bei gewaehlter IMAP-Schiene (T39) haengt der Status an Kontodatei,
        App-Passwort im Schluesselbund und erfolgreichem Login-Test.

        Returns:
            Status mit Zustand, ggf. Kontoadresse und Hinweis. Ohne
            Profil-Tokens-Ordner gilt Gmail als nicht eingerichtet.
        """
        if self._gmail_setup is None:
            return GmailConnectionStatus(
                GmailConnectionState.NOT_CONFIGURED,
                detail="Dieses Profil besitzt keinen Gmail-Tokens-Ordner.",
            )
        if self._gmail_setup.get_connection_mode() is GmailConnectionMode.IMAP:
            return self._imap_connection_status()
        return self._gmail_setup.status()

    def set_gmail_client_secret(self, source_path: Path | str) -> str:
        """Uebernimmt eine ausgewaehlte OAuth-Schluesseldatei ins Profil.

        Args:
            source_path: vom Nutzer gewaehlte JSON-Datei.

        Returns:
            Die ausgelesene ``client_id`` (ohne Geheimnis).

        Raises:
            UiError: Der Einrichtungsassistent ist nicht verfuegbar.
            MailAccessError: Datei fehlt oder ist ungueltig; sie wird dann
                nicht kopiert.
        """
        setup = self._gmail_setup_or_error()
        return setup.install_client_secret(source_path)

    def connect_gmail(self) -> GmailConnectionStatus:
        """Verbindet Gmail passend zur gewaehlten Verbindungsart.

        OAuth (T38): loest die Browserfreigabe aus; der Aufruf ist
        blockierend und gehoert in einem Hintergrundthread der Oberflaeche.
        IMAP (T39): prueft das gespeicherte App-Passwort mit einem Login-Test
        gegen den IMAP-Server und markiert das Konto bei Erfolg als geprueft.

        Returns:
            Aktueller Status nach dem Verbindungsversuch.

        Raises:
            UiError: Assistent oder Postfach-Zugang fehlen, oder der Status
                laedt zu Verbinden nicht ein.
            MailAccessError: Freigabe abgebrochen oder API-Fehler.
        """
        setup = self._gmail_setup_or_error()
        if setup.get_connection_mode() is GmailConnectionMode.IMAP:
            return self._connect_gmail_imap(setup)
        status = setup.status()
        if status.state not in (
            GmailConnectionState.READY_TO_CONNECT,
            GmailConnectionState.TOKEN_EXPIRED,
        ):
            raise UiError(
                "Gmail kann in diesem Zustand nicht verbunden werden.",
                details=f"Status: {status.label}. Bitte zuerst die "
                "Schluesseldatei auswaehlen.",
            )
        if self._mail_gateway is None:
            raise UiError(
                "Der Gmail-Zugang ist in diesem Profil nicht aktiv.",
                details="Beim Start des Fensters wurde kein Postfach-Zugang "
                "eingerichtet.",
            )
        account = self._mail_gateway.connected_account()
        setup.save_account(account)
        return setup.status()

    def disconnect_gmail(self) -> GmailConnectionStatus:
        """Trennt Gmail passend zur gewaehlten Verbindungsart.

        OAuth (T38): loescht nur Token und Kontoadresse des Profils; die
        OAuth-Schluesseldatei bleibt erhalten. Der gecachte API-Client des
        Gateways wird verworfen, damit die Trennung sofort wirksam ist.
        IMAP (T39): entfernt Kontoadresse und App-Passwort aus
        Schluesselbund und Profil.

        Returns:
            Status nach der Trennung.

        Raises:
            UiError: Der Einrichtungsassistent ist nicht verfuegbar.
            MailAccessError: Token, Kontodatei oder Passwort konnten nicht
                geloescht werden.
        """
        setup = self._gmail_setup_or_error()
        if setup.get_connection_mode() is GmailConnectionMode.IMAP:
            account = setup.read_imap_account()
            if account:
                self._imap_store.forget(account)
            setup.clear_imap_account()
            self._sync_active_mail_gateway()
            return self._imap_connection_status()
        setup.disconnect()
        if self._mail_gateway is not None:
            self._mail_gateway.reset()
        return setup.status()

    def mail_classification_mode(self) -> str:
        """Benennt die aktive Art der Mail-Klassifikation fuer die UI.

        Returns:
            Text 'LLM-Unterstuetzung aktiv', wenn Provider und
            Datenschutz-Gate fuer Mails freigeschaltet sind, sonst der Text
            fuer die lokalen Regeln.
        """
        if self._mail_classifier is not None and self._mail_classifier.is_available:
            return "Klassifikation: LLM-Unterstuetzung aktiv"
        return "Klassifikation: lokale Regeln"

    def _gmail_setup_or_error(self) -> GmailSetupService:
        """Liefert den Einrichtungsassistenten oder erklaert das Fehlen.

        Returns:
            Der Gmail-Einrichtungsassistent dieses Profils.

        Raises:
            UiError: Der Assistent wurde ohne Tokens-Ordner nicht gebaut.
        """
        if self._gmail_setup is None:
            raise UiError(
                "Der Gmail-Einrichtungsassistent ist nicht verfuegbar.",
                details="Das Profil besitzt keinen tokens-Ordner; bitte "
                "JobCockpit ueber die Profilanmeldung starten.",
            )
        return self._gmail_setup

    # ------------------------------------------------------------------
    # Gmail-Zugang IMAP (T39): Verbindungsart, App-Passwort, aktiver Gateway
    # ------------------------------------------------------------------

    def gmail_connection_mode(self) -> GmailConnectionMode:
        """Aktive Verbindungsart: OAuth (T38) oder IMAP mit App-Passwort (T39).

        Returns:
            Ohne Profil-Tokens-Ordner gilt die OAuth-Schiene.
        """
        if self._gmail_setup is None:
            return GmailConnectionMode.OAUTH
        return self._gmail_setup.get_connection_mode()

    def set_gmail_connection_mode(
        self, mode: GmailConnectionMode
    ) -> GmailConnectionStatus:
        """Stellt die Verbindungsart ein und schaltet die Postfachpruefung um.

        Args:
            mode: OAuth- oder IMAP-Schiene.

        Returns:
            Status der gewaehlten Schiene nach dem Wechsel.

        Raises:
            UiError: Der Einrichtungsassistent ist nicht verfuegbar.
            MailAccessError: Die Verbindungsart konnte nicht gespeichert werden.
        """
        setup = self._gmail_setup_or_error()
        setup.set_connection_mode(mode)
        self._sync_active_mail_gateway()
        return self.gmail_connection_status()

    def set_gmail_imap_credentials(
        self, account: str, app_password: str
    ) -> GmailConnectionStatus:
        """Speichert IMAP-Konto plus App-Passwort und prueft die Anmeldung.

        Das App-Passwort geht ausschliesslich in den Schluesselbund; die
        Datei im Token-Ordner traegt nur die Adresse. Nach dem Speichern
        folgt ein Login-Test, damit ein falsches Passwort sofort
        verstaendlich zurueckgemeldet wird.

        Args:
            account: Gmail-Adresse des Postfachs.
            app_password: das in Google erzeugte App-Passwort.

        Returns:
            Status nach dem Login-Test (CONNECTED bei Erfolg).

        Raises:
            UiError: Der Einrichtungsassistent ist nicht verfuegbar.
            MailAccessError: Adresse ungueltig, Schluesselbund nicht
                verfuegbar oder Passwort konnte nicht abgelegt werden.
        """
        setup = self._gmail_setup_or_error()
        normalized = setup.save_imap_account(account)
        self._imap_store.save(normalized, app_password)
        status = self._imap_login_test(normalized)
        self._sync_active_mail_gateway()
        return status

    def active_mail_gateway(self) -> Optional[MailGatewayProtocol]:
        """Postfach-Zugang passend zur aktiven Verbindungsart (T39).

        Returns:
            Bei IMAP ein frischer, nur lesender IMAP-Gateway, sofern eine
            Kontoadresse hinterlegt ist; sonst der OAuth-Gateway des
            Profils, ggf. None ('nicht eingerichtet').
        """
        if (
            self._gmail_setup is not None
            and self._gmail_setup.get_connection_mode() is GmailConnectionMode.IMAP
        ):
            account = self._gmail_setup.read_imap_account()
            if account:
                return self._imap_gateway_factory(account)
            return None
        return self._mail_gateway

    def _sync_active_mail_gateway(self) -> None:
        """Gibt der Mailpruefung den Gateway der aktiven Verbindungsart."""
        self._mail.set_gateway(self.active_mail_gateway())

    def _build_imap_gateway(self, account: str) -> MailGatewayProtocol:
        """Standard-Factory des nur lesenden IMAP-Gateways.

        Args:
            account: Gmail-Adresse des Postfachs.

        Returns:
            Frischer ``ImapGmailGateway`` mit der Passwort-Ablage dieses
            Presenters; ein Netzwerkzugriff findet dabei noch nicht statt.
        """
        return ImapGmailGateway(account, self._imap_store)

    def _imap_connection_status(self) -> GmailConnectionStatus:
        """IMAP-Status allein aus Kontodatei und Schluesselbund (offline).

        Returns:
            NOT_CONFIGURED ohne Adresse oder ohne App-Passwort,
            READY_TO_CONNECT vor dem ersten Login-Test, CONNECTED danach.
        """
        setup = self._gmail_setup_or_error()
        account = setup.read_imap_account()
        if not account:
            return GmailConnectionStatus(
                GmailConnectionState.NOT_CONFIGURED,
                detail="Fuer die IMAP-Variante gehoeren E-Mail-Adresse und "
                "App-Passwort eingetragen.",
            )
        try:
            has_secret = self._imap_store.has_password(account)
        except MailAccessError as exc:
            return GmailConnectionStatus(
                GmailConnectionState.NOT_CONFIGURED,
                account=account,
                detail=exc.message,
            )
        if not has_secret:
            return GmailConnectionStatus(
                GmailConnectionState.NOT_CONFIGURED,
                account=account,
                detail="Das App-Passwort fehlt noch im Schluesselbund.",
            )
        if setup.is_imap_verified():
            return GmailConnectionStatus(
                GmailConnectionState.CONNECTED, account=account
            )
        return GmailConnectionStatus(
            GmailConnectionState.READY_TO_CONNECT,
            account=account,
            detail="Mit 'Verbinden' pruefst du das App-Passwort am Postfach.",
        )

    def _imap_login_test(self, account: str) -> GmailConnectionStatus:
        """Login-Test gegen den IMAP-Server; Fehler als erklaerender Status.

        Args:
            account: zu pruefende Kontoadresse.

        Returns:
            CONNECTED bei erfolgreicher Anmeldung; sonst READY_TO_CONNECT
            mit der verstaendlichen Fehlermeldung im Detail.
        """
        gateway = self._imap_gateway_factory(account)
        try:
            gateway.connected_account()
        except MailAccessError as exc:
            detail = exc.message if not exc.details else f"{exc.message} ({exc.details})"
            return GmailConnectionStatus(
                GmailConnectionState.READY_TO_CONNECT, account=account, detail=detail
            )
        self._gmail_setup_or_error().mark_imap_verified(account)
        return GmailConnectionStatus(GmailConnectionState.CONNECTED, account=account)

    def _connect_gmail_imap(self, setup: GmailSetupService) -> GmailConnectionStatus:
        """Verbinden-Handlung der IMAP-Schiene: Login-Test des App-Passworts.

        Args:
            setup: Einrichtungsassistent des Profils.

        Returns:
            Status nach dem Login-Test.

        Raises:
            UiError: Es ist keine IMAP-Kontoadresse hinterlegt.
        """
        account = setup.read_imap_account()
        if not account:
            raise UiError(
                "Fuer die IMAP-Variante ist keine Kontoadresse hinterlegt.",
                details="Bitte zuerst E-Mail-Adresse und App-Passwort "
                "eintragen und speichern.",
            )
        status = self._imap_login_test(account)
        self._sync_active_mail_gateway()
        return status

    def mail_suggestions(self) -> list[MailSuggestion]:
        """Liefert die offenen Vorschlaege des Postfachlaufs.

        Returns:
            Vorschlaege inkl. Bewerbung, aktuellem und vorgeschlagenem Status.
        """
        return self._mail.suggestions()

    def confirm_mail_suggestion(self, feedback_id: int) -> MailSuggestion:
        """Bestaetigt einen Vorschlag und setzt dabei den Status.

        Erst dieser Schritt aendert den Bewerbungsstatus; die Historie erhaelt
        die Herkunft 'gmail'.

        Args:
            feedback_id: ID des Vorschlags.

        Returns:
            Der aktualisierte Vorschlag.

        Raises:
            SuggestionError: Vorschlag fehlt, ist nicht mehr offen oder die
                Bewerbung/der Status ist unbekannt.
        """
        return self._mail.confirm_suggestion(feedback_id)

    def discard_mail_suggestion(self, feedback_id: int) -> MailSuggestion:
        """Verwirft einen Vorschlag ohne jede Statusaenderung.

        Args:
            feedback_id: ID des Vorschlags.

        Returns:
            Der aktualisierte Vorschlag.

        Raises:
            SuggestionError: Vorschlag fehlt oder ist nicht mehr offen.
        """
        return self._mail.discard_suggestion(feedback_id)

    def feedback_report(self) -> FeedbackReport:
        """Erstellt den Bericht 'Rueckmeldungen'.

        Returns:
            Bericht mit Kategorien, Bewerbungen ohne Antwort und Zaehlungen.
        """
        return self._mail.report()

    def feedback_timeline(
        self,
        source: Optional[str] = None,
        limit: int = 50,
    ) -> list[TimelineItem]:
        """Liefert die Zeitleiste aller Statusaenderungen und Mails.

        Args:
            source: optionaler Filter 'manuell', 'excel' oder 'gmail'.
            limit: Hoechstzahl der Eintraege.

        Returns:
            Eintraege, neueste zuerst.

        Raises:
            ValueError: limit kleiner als 1.
            RepositoryError: unbekannte Quelle.
        """
        return self._mail.timeline(limit=limit, source=source)

    # ------------------------------------------------------------------
    # Lokaler Dateiimport (bestaetigte Aktion im UI)
    # ------------------------------------------------------------------

    def import_local_file(
        self, path: Path, url: str = "", provider: str = "Dateiimport"
    ) -> ImportOutcome:
        """Importiert eine lokal gespeicherte HTML-/JSON-Datei.

        Duplikate werden nicht ein zweites Mal angelegt; der Rueckgabewert
        enthaelt dann den Duplikatgrund fuer die UI-Meldung.

        Args:
            path: Lokale Datei (.html, .htm oder .json).
            url: Optionale Herkunft-URL der gespeicherten Seite.
            provider: Quelle/Anbieter fuer die Provenienz.

        Returns:
            ImportOutcome mit neuer ID oder Duplikatinformation.

        Raises:
            UiValidationError: Nicht unterstuetzte Dateiendung.
            IngestionError-Typen: Bei fehlender/ungueltiger/leerer Datei
                oder fehlenden Pflichtfeldern (verstaendliche Meldung).
            UiError: Statusreferenz besitzt keine ID.
        """
        file_path = Path(path)
        suffix = file_path.suffix.lower()
        if suffix not in _SUPPORTED_SUFFIXES:
            raise UiValidationError(
                "Nur .html-, .htm- oder .json-Dateien werden unterstuetzt.",
                details=f"Ausgewaehlt: {file_path.name or file_path}",
            )
        if suffix == ".json":
            result: IngestionResult = self._ingestion.ingest_json_file(
                file_path, url=url, provider=provider
            )
        else:
            result = self._ingestion.ingest_html_file(
                file_path, url=url, provider=provider
            )
        normalized = result.normalized
        if result.duplicate is not None:
            return ImportOutcome(
                application_id=None, duplicate=result.duplicate,
                normalized=normalized,
            )
        company = self._get_or_create_company(
            normalized.company or "Ohne Firmenangabe"
        )
        status_id = self._status_id_or_error("NEW")
        application = Application(
            company_id=company.id,
            title=normalized.title,
            location=normalized.location,
            url=normalized.url or None,
            source=normalized.source_name or provider,
            external_job_id=normalized.external_job_id,
            status_id=status_id,
            discovered_at=normalized.retrieved_at,
            deadline=normalized.deadline,
            job_text=normalized.job_text,
            job_data_json=json.dumps(
                normalized.to_dict(), ensure_ascii=False, sort_keys=True
            ),
        )
        self._apps.create(application)
        if application.id is not None:
            self._history.record(
                application_id=application.id,
                old_status_id=None,
                new_status_id=status_id,
                note="Lokale Datei importiert",
            )
        return ImportOutcome(
            application_id=application.id, duplicate=None,
            normalized=normalized,
        )

    # ------------------------------------------------------------------
    # Bewerbungsordner (bestaetigte Aktion im UI)
    # ------------------------------------------------------------------

    def create_application_pack(self, application_id: int) -> PackOutcome:
        """Erzeugt den Bewerbungsordner zu einer gespeicherten Bewerbung.

        Ohne hinterlegtes Kandidatenprofil wird ein leerer Evidence Ledger
        verwendet; das Pack kennzeichnet alle Angaben ehrlich als unbelegt.
        Eine Rohquelle liegt in der Datenbank nicht vor und fehlt im Ordner
        mit Warnung. Ist ein LLM-Provider gesetzt, ergaenzt der Presenter
        eine streng validierte Eignungsanalyse (fit_analysis.md); bei
        Providerfehlern entsteht das Pack ohne Analyse mit sichtbarer Warnung.

        Args:
            application_id: ID der Bewerbung.

        Returns:
            PackOutcome mit Ordnerpfad, Dateien und Warnungen.

        Raises:
            UiValidationError: Bewerbung unbekannt.
            PackWriteError: Bei Schreibfehlern im Zielsystem.
        """
        app = self._app_or_error(application_id)
        company_name = self._company_name_for(app)
        normalized, extra_warnings = self._normalized_for_pack(app, company_name)
        fit, fit_warnings = self._analyze_fit(app, normalized, company_name)
        extra_warnings.extend(fit_warnings)
        detail, detail_warnings = self._detail_for_pack(app)
        extra_warnings.extend(detail_warnings)
        service = ApplicationPackService(self._pack_root)
        result: ApplicationPackResult = service.create_pack(
            normalized,
            self._evidence_ledger,
            fit=fit,
            detail=detail,
            form_fields=self._form_fields_for_pack(),
        )
        return PackOutcome(
            pack_dir=result.pack_dir,
            files=result.files,
            warnings=tuple(result.warnings) + tuple(extra_warnings),
        )

    # ------------------------------------------------------------------
    # Stellendetail, Bewerben und Personalfelder (Phase 3, T12)
    # ------------------------------------------------------------------

    @property
    def form_fields_path(self) -> Path:
        """Pfad der gitigierten Personalkonfiguration neben der Datenbank."""
        return self._form_fields_path

    def job_detail_view(self, application_id: int) -> JobDetailView:
        """Liefert das gespeicherte Stellendetail einer Bewerbung.

        Args:
            application_id: ID der Bewerbung.

        Returns:
            ``JobDetailView``; ``found`` ist False, wenn noch kein Detail
            aufbereitet wurde.

        Raises:
            UiValidationError: Bewerbung unbekannt.
        """
        app = self._app_or_error(application_id)
        detail = self._details.find(app.id or 0)
        if detail is None:
            return JobDetailView(application_id=app.id or 0)
        return self._to_detail_view(detail)

    def refresh_job_detail(
        self,
        application_id: int,
        *,
        source_kind: DetailSourceKind = DetailSourceKind.MANUAL,
    ) -> JobDetailView:
        """Bereinigt den gespeicherten Anzeigentext neu und speichert ihn.

        Die Aufbereitung ist rein deterministisch: kein LLM, kein Netzwerk,
        keine Anfrage an die Quelle. Anweisungen im Anzeigentext bleiben
        ungelesener Text und werden nicht ausgefuehrt.

        Args:
            application_id: ID der Bewerbung.
            source_kind: Herkunft, die mit dem Detail gespeichert wird.

        Returns:
            Die frisch gespeicherte Detail-Sicht.

        Raises:
            UiValidationError: Bewerbung unbekannt oder Detail konnte nicht
                aufgebaut werden.
        """
        app = self._app_or_error(application_id)
        if app.id is None:
            raise UiValidationError(
                "Stellendetail benoetigt eine Bewerbung mit ID.",
                details=f"Bewerbung {application_id} ohne ID",
            )
        try:
            detail = extract_job_detail(
                app.id,
                job_text=app.job_text or "",
                url=app.url or "",
                deadline=app.deadline.date().isoformat()
                if app.deadline is not None
                else "",
                profile=self._candidate_profile_or_none()[0],
                source_kind=source_kind,
            )
        except ValueError as exc:
            raise UiValidationError(
                "Stellendetail konnte nicht aufgebaut werden.", details=str(exc)
            ) from exc
        self._details.upsert(detail)
        return self._to_detail_view(detail)

    def fit_view(self, application_id: int) -> FitView:
        """Bestimmt Fit-Klasse, Begruendung und Luecken ohne jedes LLM.

        Args:
            application_id: ID der Bewerbung.

        Returns:
            ``FitView``; ``available`` ist False ohne Profil oder ohne
            Anzeigentext, der Grund steht in ``note``.

        Raises:
            UiValidationError: Bewerbung unbekannt.
        """
        app = self._app_or_error(application_id)
        text = (app.job_text or "").strip()
        if not text:
            return FitView(note="Kein Anzeigentext gespeichert; keine Fit-Bewertung.")
        profile, note = self._candidate_profile_or_none()
        if profile is None:
            return FitView(note=note)
        assessment = classify_fit(text, profile, region=app.location or "")
        gaps = tuple(
            check.text
            for check in assessment.requirements
            if check.status.value == "nicht erfuellt"
        )
        return FitView(
            available=True,
            fit_class=assessment.fit_class.value
            if assessment.fit_class is not None
            else "",
            excluded=assessment.excluded,
            reasons=tuple(assessment.reasons),
            gaps=gaps,
        )

    def apply_preview(self, application_id: int) -> ApplyPreview:
        """Zeigt lokal an, was das Bewerben erzeugen wuerde, ohne zu schreiben.

        Die Vorschau ist die Datenschutz-Grenze des Bewerben-Dialogs: sie zeigt
        den konkreten Zielordner, die konkreten Dateien und die Personalfelder,
        die leer bleiben, und sie versichert, dass nichts versendet und kein
        Formular ausgefuellt wird.

        Args:
            application_id: ID der Bewerbung.

        Returns:
            ``ApplyPreview`` mit Zielordner, Dateinamen und Hinweisen.

        Raises:
            UiValidationError: Bewerbung unbekannt.
        """
        app = self._app_or_error(application_id)
        company_name = self._company_name_for(app)
        normalized, _ = self._normalized_for_pack(app, company_name)
        detail = self._details.find(app.id or 0)
        fields, field_warnings = self._load_form_fields_or_template()
        planned = [
            "job.json",
            "job_summary.md",
            "fit_analysis.md",
            "felder.json",
            "checkliste.md",
        ]
        from jobcockpit.application_pack.ai_handoff import (
            enabled as ai_handoff_enabled, plan_files, missing_assets
        )
        if ai_handoff_enabled():
            planned.extend(plan_files())
            missing = missing_assets()
            if missing:
                field_warnings.append(
                    "Keine versandfertige KI-ZIP: Originaldateien fehlen / SHA256-Abweichung: "
                    + ", ".join(missing)
                )
        if normalized.url:
            planned.append("Stellenanzeige.url")
        else:
            field_warnings.append(
                "keine Anzeige-URL gespeichert; Stellenanzeige.url fehlt"
            )
        field_warnings.append(
            "keine Rohquelle in der Datenbank; job_source.* fehlt"
        )
        return ApplyPreview(
            application_id=app.id or 0,
            target_dir=ApplicationPackService(self._pack_root).plan_pack(normalized),
            files=tuple(sorted(planned)),
            route=detail.route if detail is not None else "",
            deadline=detail.deadline if detail is not None else "",
            url=normalized.url,
            missing_fields=fields.missing_labels(),
            warnings=tuple(field_warnings),
            privacy_notes=self.privacy_notes(),
        )

    @staticmethod
    def privacy_notes() -> tuple[str, ...]:
        """Feste Datenschutz-Hinweise der Bewerben-Vorschau (T12).

        Returns:
            Texte, die der Bestaetigungsdialog unveraendert anzeigt.
        """
        return (
            "Es wird nichts versendet: der Ordner bleibt lokal auf diesem Rechner.",
            "Kein Formular wird ausgefuellt und keine Bewerbung abgeschickt.",
            "Der Status wechselt erst, wenn du spaeter ausdruecklich "
            "bestaetigst, dass du dich beworben hast.",
            "Fehlende Personalfelder bleiben leer und werden nicht erfunden.",
        )

    def apply_confirmed(
        self, application_id: int, confirmed: bool
    ) -> PackOutcome:
        """Legt den Bewerbungsordner an - ausschliesslich nach Bestaetigung.

        Ohne Bestaetigung passiert nichts: es wird kein Ordner, keine Datei und
        kein Status geschrieben. Bestehende Ordner werden nie ueberschrieben;
        der Service vergibt bei einem Konflikt einen neuen Ordnernamen.

        Args:
            application_id: ID der Bewerbung.
            confirmed: True nur nach ausdruecklicher Bestaetigung im UI.

        Returns:
            ``PackOutcome`` des angelegten Ordners.

        Raises:
            UiValidationError: Bestaetigung fehlt oder Bewerbung unbekannt.
            PackWriteError: Bei Schreibfehlern im Zielsystem.
        """
        if not confirmed:
            raise UiValidationError(
                "Bewerbung nicht bestaetigt.",
                details="Es wurde kein Ordner angelegt und kein Status geaendert.",
            )
        return self.create_application_pack(application_id)

    # ------------------------------------------------------------------
    # Bewerbungsdokumente: Anschreiben und Lebenslauf (T58)
    # ------------------------------------------------------------------

    #: Anschreiben-Vorlage in ``templates/`` (wird nie veraendert).
    COVER_TEMPLATE_NAME = "Anschreiben_BlueFade_Strength_First_Master_v2.py"

    #: Master-JSON je Anzeigesprache in ``templates/``.
    MASTER_JSON_NAMES: Mapping[str, str] = {
        "de": "CV_Masterprofil_DE_v4.json",
        "en": "CV_Masterprofil_EN_v1.json",
    }

    #: CV-Adapter je Anzeigesprache; sie laden die Vorlage aus ``templates/``.
    #: Deutsch ist auf den BlueFade-Branch umgestellt (T75).
    CV_ADAPTER_NAMES: Mapping[str, str] = {
        "de": "cv_bluefade_industry.py",
        "en": "cv_masterprofil_en.py",
    }

    #: Ersatz-Adapter je Sprache, wenn die Standardvorlage aus dem
    #: Masterprofil nicht baubar ist; sie bleiben erhalten und waehlbar.
    CV_LEGACY_ADAPTER_NAMES: Mapping[str, str] = {
        "de": "cv_masterprofil_de.py",
        "en": "cv_masterprofil_en.py",
    }

    #: Sichtbarer Hinweis, wenn die Anschreiben-Aufgabe nicht freigeschaltet ist.
    COVER_OFF_HINT = "Anschreiben braucht ein LLM: Einstellungen -> Anschreiben"

    def create_application_documents(
        self,
        application_id: int,
        pack_dir: Path,
        *,
        cancel_event: Optional[threading.Event] = None,
        progress: Optional[Callable[[str], None]] = None,
    ) -> DocumentsOutcome:
        """Erzeugt ``Anschreiben.pdf`` und ``Lebenslauf.pdf`` im Bewerbungsordner.

        Der Lauf ist fuer den Hintergrundthread des Bewerben-Dialogs gebaut und
        oeffnet deshalb eine eigene SQLite-Verbindung: SQLite-Objekte sind an
        ihren Erzeuger-Thread gebunden, die Hauptverbindung des Presenters darf
        der Worker-Thread nicht benutzen. Steht die Aufgabe ``cover_letter`` im
        Profil auf einem Provider, entwirft der T57-Gateway das Anschreiben
        (PrivacyGate, Belegpruefung, ``llm_runs``-Nachweis) und der Lebenslauf
        folgt der LLM-Auswahl. Steht die Aufgabe aus, oder scheitert der
        Entwurf, wird der Lebenslauf aus der Standardauswahl gedruckt und der
        Grund bleibt als Meldung sichtbar; der Ordner bleibt benutzbar.
        Bestehende Dateien werden nie ueberschrieben: ein zweiter Lauf bekommt
        ``Anschreiben_v2.pdf`` und ``Lebenslauf_v2.pdf``.

        Args:
            application_id: ID der Bewerbung.
            pack_dir: Bereits angelegter Bewerbungsordner des Packlaufs.
            cancel_event: Optionales Abbruchsignal des Dialogs.
            progress: Optionaler Rueckruf mit Text des Zwischenschritts.

        Returns:
            ``DocumentsOutcome``; Fehler und Abbruch stehen in ``error``.

        Raises:
            UiValidationError: Bewerbung unbekannt.
        """
        worker_conn = sqlite3.connect(self._db_path)
        try:
            worker_conn.execute("PRAGMA foreign_keys=ON")
            worker_conn.execute("PRAGMA busy_timeout=5000")
            return self._generate_documents(
                Path(pack_dir),
                ApplicationStore(worker_conn),
                CompanyStore(worker_conn),
                LlmRunStore(worker_conn),
                application_id,
                cancel_event=cancel_event,
                progress=progress,
            )
        finally:
            worker_conn.close()

    def _generate_documents(
        self,
        pack_dir: Path,
        apps: ApplicationStore,
        companies: CompanyStore,
        llm_runs: LlmRunStore,
        application_id: int,
        *,
        cancel_event: Optional[threading.Event],
        progress: Optional[Callable[[str], None]],
    ) -> DocumentsOutcome:
        """Fuhrt den Dokumentenlauf auf einer Worker-Verbindung aus (T58).

        Args:
            pack_dir: Bewerbungsordner, in den gerendert wird.
            apps: Bewerbungsstore der Worker-Verbindung.
            companies: Unternehmensstore der Worker-Verbindung.
            llm_runs: Lauf-Archiv der Worker-Verbindung.
            application_id: ID der Bewerbung.
            cancel_event: Optionales Abbruchsignal.
            progress: Optionaler Fortschritt-Rueckruf.

        Returns:
            ``DocumentsOutcome`` des Laufs.

        Raises:
            UiValidationError: Bewerbung unbekannt.
        """
        try:
            app = apps.get(application_id)
        except EntityNotFoundError as exc:
            raise UiValidationError(
                f"Bewerbung mit ID {application_id} wurde nicht gefunden.",
                details="Bitte die Liste zuerst aktualisieren.",
            ) from exc
        language = detect_job_language(app.job_text or "")
        warnings: list[str] = []
        cover_enabled, provider, settings_note = self._cover_letter_setup()
        if settings_note:
            warnings.append(settings_note)
        if cancel_event is not None and cancel_event.is_set():
            return DocumentsOutcome(
                pack_dir=pack_dir,
                warnings=tuple(warnings),
                error="Dokumente abgebrochen, bevor das LLM gefragt wurde.",
                cover_enabled=cover_enabled,
                cancelled=True,
            )
        try:
            master = load_master_profile(
                self._master_json_path(language), CvLanguage.from_value(language)
            )
        except ApplicationPackError as exc:
            details = "" if exc.details is None else f" ({exc.details})"
            return DocumentsOutcome(
                pack_dir=pack_dir,
                warnings=tuple(warnings),
                error=f"Masterprofil fehlt oder ist ungueltig: {exc.message}{details}",
                cover_enabled=cover_enabled,
            )
        if not cover_enabled or provider is None:
            return self._documents_without_cover(
                pack_dir, master, language, warnings, progress
            )
        return self._documents_with_cover(
            pack_dir,
            app,
            companies,
            llm_runs,
            master,
            language,
            provider,
            warnings,
            cancel_event,
            progress,
        )

    def _cover_letter_setup(
        self,
    ) -> tuple[bool, Optional[JsonCompletionProviderProtocol], str]:
        """Prueft die Anschreiben-Freigabe und baut ihren Provider (T58).

        Returns:
            (freigeschaltet, Provider oder None, Hinweis). Der Hinweis erklart
            einen ungueltigen ``llm``-Abschnitt; ohne Freigabe ist er der
            feste Text aus ``COVER_OFF_HINT``.
        """
        try:
            settings = load_profile_llm_settings(self._settings_path)
        except LlmSettingsError as exc:
            details = "" if exc.details is None else f" ({exc.details})"
            return False, None, (
                f"Anschreiben ohne LLM: llm-Abschnitt ungueltig: "
                f"{exc.message}{details}"
            )
        if not settings.is_feature_enabled(COVER_LETTER_TASK):
            return False, None, self.COVER_OFF_HINT
        try:
            provider = build_llm_provider(settings, COVER_LETTER_TASK)
        except LlmSettingsError as exc:
            details = "" if exc.details is None else f" ({exc.details})"
            return False, None, f"Anschreiben ohne LLM: {exc.message}{details}"
        if provider is None:
            return False, None, self.COVER_OFF_HINT
        return True, provider, ""

    def _documents_with_cover(
        self,
        pack_dir: Path,
        app: Application,
        companies: CompanyStore,
        llm_runs: LlmRunStore,
        master: CvMasterProfile,
        language: str,
        provider: JsonCompletionProviderProtocol,
        warnings: Sequence[str],
        cancel_event: Optional[threading.Event],
        progress: Optional[Callable[[str], None]],
    ) -> DocumentsOutcome:
        """Entwirft das Anschreiben per LLM und rendert beide Dokumente (T58).

        Args:
            pack_dir: Bewerbungsordner.
            app: Bewerbung (Text, Titel, Ort).
            companies: Unternehmensstore der Worker-Verbindung.
            llm_runs: Lauf-Archiv der Worker-Verbindung.
            master: Masterprofil als einzige Faktenbasis.
            language: Anzeigesprache ('de' oder 'en').
            provider: JSONfaehiger Provider der Aufgabe ``cover_letter``.
            warnings: bereits gesammelte Hinweise.
            cancel_event: optionales Abbruchsignal.
            progress: optionaler Fortschritt-Rueckruf.

        Returns:
            ``DocumentsOutcome``; bei Provider-, Beleg- oder Renderfehler bleibt
            der Lebenslauf als Einzel Dokument erhalten.
        """
        collected = list(warnings)
        if progress is not None:
            progress("Anschreiben wird entworfen (LLM, Belegpruefung inklusive)")
        gateway = CoverLetterGateway(
            provider,
            privacy_gate=self._build_cover_privacy_gate(),
            run_recorder=_ApplicationRunRecorder(llm_runs, app.id),
        )
        try:
            result = gateway.generate(
                job_title=app.title,
                company_name=self._company_name_on(companies, app),
                job_text=app.job_text or "",
                master=master,
                job_location=app.location or "",
                application_id=app.id,
            )
        except (LLMError, ApplicationPackError, ValueError) as exc:
            message = self._error_text(exc)
            collected.append("Lebenslauf ohne Anschreiben gedruckt.")
            cv_pdf = self._render_cv_only(pack_dir, master, language, collected)
            return DocumentsOutcome(
                pack_dir=pack_dir,
                cv_pdf=cv_pdf,
                warnings=tuple(collected),
                error=f"Anschreiben konnte nicht erstellt werden: {message}",
                cover_enabled=True,
            )
        if cancel_event is not None and cancel_event.is_set():
            collected.append("Anschreiben entworfen, aber nicht gerendert.")
            return DocumentsOutcome(
                pack_dir=pack_dir,
                cover_preview=self._cover_preview_text(result.draft),
                evidence_note=self._evidence_note(result.draft),
                warnings=tuple(collected),
                error="Dokumente abgebrochen; der Entwurf wurde nicht gerendert.",
                cover_enabled=True,
                cancelled=True,
            )
        if progress is not None:
            progress("Anschreiben und Lebenslauf werden gerendert")
        cover_name = self._versioned_output_name(pack_dir, "Anschreiben", ".pdf")
        cv_name = self._versioned_output_name(pack_dir, "Lebenslauf", ".pdf")
        try:
            rendered = generate_application_documents(
                cover_payload=draft_to_payload(result.draft),
                cover_script=self._cover_script_path(),
                cv_script=self._cv_adapter_path(language),
                cv_layout=self._cv_layout_for(language),
                cv_fallback_script=self._cv_legacy_adapter_path(language),
                master=master,
                cv_selection=result.selection,
                output_dir=pack_dir,
                cover_output_name=cover_name,
                cv_output_name=cv_name,
            )
        except (ApplicationPackError, OSError) as exc:
            message = self._error_text(exc)
            collected.append(
                "Das Anschreiben ist geprueft; nur der Renderer meldete einen Fehler."
            )
            cv_pdf = self._render_cv_only(pack_dir, master, language, collected)
            return DocumentsOutcome(
                pack_dir=pack_dir,
                cv_pdf=cv_pdf,
                cover_preview=self._cover_preview_text(result.draft),
                evidence_note=self._evidence_note(result.draft),
                warnings=tuple(collected),
                error=f"Dokumente konnten nicht gerendert werden: {message}",
                cover_enabled=True,
            )
        if progress is not None:
            progress("Fertig")
        return DocumentsOutcome(
            pack_dir=pack_dir,
            cover_pdf=rendered.cover_pdf,
            cv_pdf=rendered.cv_pdf,
            cover_preview=self._cover_preview_text(result.draft),
            evidence_note=self._evidence_note(result.draft),
            warnings=tuple(collected + list(rendered.warnings)),
            cover_enabled=True,
        )

    def _documents_without_cover(
        self,
        pack_dir: Path,
        master: CvMasterProfile,
        language: str,
        warnings: Sequence[str],
        progress: Optional[Callable[[str], None]],
    ) -> DocumentsOutcome:
        """Druckt nur den Lebenslauf, wenn das Anschreiben nicht freigegeben ist.

        Args:
            pack_dir: Bewerbungsordner.
            master: Masterprofil als einzige Faktenbasis.
            language: Anzeigesprache ('de' oder 'en').
            warnings: bereits gesammelte Hinweise (enthalten den Anschreiben-
                Hinweis aus ``_cover_letter_setup``).
            progress: optionaler Fortschritt-Rueckruf.

        Returns:
            ``DocumentsOutcome`` mit Lebenslauf und ``cover_enabled=False``.
        """
        if progress is not None:
            progress("Lebenslauf wird gerendert")
        collected = list(warnings)
        cv_pdf = self._render_cv_only(pack_dir, master, language, collected)
        if progress is not None:
            progress("Fertig")
        return DocumentsOutcome(
            pack_dir=pack_dir,
            cv_pdf=cv_pdf,
            warnings=tuple(collected),
            error="",
            cover_enabled=False,
        )

    def _render_cv_only(
        self,
        pack_dir: Path,
        master: CvMasterProfile,
        language: str,
        warnings: list[str],
    ) -> Optional[Path]:
        """Rendert den Lebenslauf allein und meldet Fehler als Warnung (T58, T75).

        Args:
            pack_dir: Bewerbungsordner.
            master: Masterprofil als einzige Faktenbasis.
            language: Anzeigesprache ('de' oder 'en').
            warnings: Liste, in die ein Renderfehler oder ein Hinweis zur
                Kurzfassung, Vorlagenabweichung oder Seitenzahl eingetragen wird.

        Returns:
            Pfad des Lebenslaufs, sonst None.
        """
        try:
            outcome = generate_cv_document(
                cv_script=self._cv_adapter_path(language),
                master=master,
                cv_selection=default_selection(CvLanguage.from_value(language)),
                output_dir=pack_dir,
                cv_output_name=self._cv_output_name(pack_dir, language),
                cv_layout=self._cv_layout_for(language),
                cv_fallback_script=self._cv_legacy_adapter_path(language),
            )
        except (ApplicationPackError, OSError) as exc:
            warnings.append(
                f"Lebenslauf konnte nicht gerendert werden: {self._error_text(exc)}"
            )
            return None
        warnings.extend(outcome.warnings)
        return outcome.cv_pdf

    def _cv_layout_for(self, language: str) -> str:
        """Registrierter Name der CV-Vorlage einer Sprache (T75).

        Args:
            language: Anzeigesprache ('de' oder 'en').

        Returns:
            ``CV_LAYOUT_BLUEFADE`` fuer Deutsch, sonst das Masterprofil.
        """
        return (
            CV_LAYOUT_BLUEFADE
            if language == "de"
            else CV_LAYOUT_MASTERPROFIL
        )

    def _cv_output_name(self, pack_dir: Path, language: str) -> str:
        """Zielfilename des Lebenslaufs inklusive Versionszusatz (T58, T75).

        Args:
            pack_dir: Bewerbungsordner.
            language: Anzeigesprache ('de' oder 'en').

        Returns:
            Name fuer ``Lebenslauf.pdf`` bzw. ``Lebenslauf_v2.pdf``.
        """
        return self._versioned_output_name(pack_dir, "Lebenslauf", ".pdf")

    def _cover_script_path(self) -> Path:
        """Pfad der Anschreiben-Vorlage in ``templates/`` (T58)."""
        return self._templates_dir / self.COVER_TEMPLATE_NAME

    def _cv_adapter_path(self, language: str) -> Path:
        """Pfad des CV-Standardadapters einer Sprache (T58, T75).

        Args:
            language: Anzeigesprache ('de' oder 'en').

        Returns:
            Adapter im Paket ``jobcockpit/application_pack/render_adapters``.
        """
        return self._cv_adapter_named(self.CV_ADAPTER_NAMES[language])

    def _cv_legacy_adapter_path(self, language: str) -> Optional[Path]:
        """Pfad des Ersatzadapters, wenn die Standardvorlage nicht baubar ist.

        Args:
            language: Anzeigesprache ('de' oder 'en').

        Returns:
            Pfad des Ersatzadapters, oder None, wenn die Datei fehlt.
        """
        path = self._cv_adapter_named(self.CV_LEGACY_ADAPTER_NAMES[language])
        return path if path.is_file() else None

    def _cv_adapter_named(self, file_name: str) -> Path:
        """Pfad eines CV-Adapters nach Dateinamen (T75).

        Args:
            file_name: Dateiname des Adapters.

        Returns:
            Pfad im Paket ``jobcockpit/application_pack/render_adapters``.
        """
        return (
            Path(__file__).resolve().parents[1]
            / "application_pack"
            / "render_adapters"
            / file_name
        )

    def _master_json_path(self, language: str) -> Path:
        """Pfad des Master-JSON einer Sprache in ``templates/`` (T58).

        Args:
            language: Anzeigesprache ('de' oder 'en').

        Returns:
            Master-Datei im Templates-Verzeichnis des Presenters.
        """
        return self._templates_dir / self.MASTER_JSON_NAMES[language]

    @staticmethod
    def _versioned_output_name(pack_dir: Path, stem: str, suffix: str) -> str:
        """Nächsten freien Dokumentnamen im Ordner (T58, nie ueberschreiben).

        Args:
            pack_dir: Bewerbungsordner.
            stem: Dateistamm, z. B. 'Anschreiben'.
            suffix: Endung, z. B. '.pdf'.

        Returns:
            'Anschreiben.pdf' wenn frei, sonst 'Anschreiben_v2.pdf' usw.
        """
        first = f"{stem}{suffix}"
        if not (pack_dir / first).exists():
            return first
        counter = 2
        while (pack_dir / f"{stem}_v{counter}{suffix}").exists():
            counter += 1
        return f"{stem}_v{counter}{suffix}"

    def _build_cover_privacy_gate(self) -> PrivacyGate:
        """Erzeugt das Datenschutz-Gate des Anschreibens (T58).

        Returns:
            Gate mit registrierter ``COVER_LETTER_POLICY`` und freigeschalteter
            Aufgabe; das Audit-Log liegt neben der Profildatei.
        """
        gate = PrivacyGate(audit_dir=self._settings_path.parent / AUDIT_DIRNAME)
        gate.register_policy(COVER_LETTER_POLICY)
        gate.set_feature_enabled(COVER_LETTER_TASK, True)
        return gate

    @staticmethod
    def _cover_preview_text(draft: CoverLetterDraft) -> str:
        """Formt den geprueften Entwurf als lesbare Vorschau (T58).

        Args:
            draft: Validierter Anschreiben-Entwurf.

        Returns:
            Mehrzeiliger Text mit Adresszeilen, Betreff und Absaetzen.
        """
        lines = list(draft.recipient_lines)
        lines.extend(["", draft.date, "", draft.subject, "", draft.greeting, ""])
        lines.extend(f"{paragraph.text}\n" for paragraph in draft.paragraphs)
        lines.append(draft.closing)
        return "\n".join(lines)

    @staticmethod
    def _evidence_note(draft: CoverLetterDraft) -> str:
        """Kurzfassung der bereits geprueften Belegpflicht (T58).

        Der Gateway hat ``verify_cover_letter`` vor diesem Lauf ausgefuehrt;
        die Zahl der Absaetze und Belege macht das Ergebnis im Dialog fassbar.

        Args:
            draft: Validierter Anschreiben-Entwurf.

        Returns:
            Einzeilige Meldung mit Absatz- und Belegzaehlung.
        """
        refs = sum(len(paragraph.evidence_refs) for paragraph in draft.paragraphs)
        return (
            f"Belegpruefung bestanden: {len(draft.paragraphs)} Absaetze, "
            f"{refs} Belege aus dem Masterprofil."
        )

    @staticmethod
    def _error_text(exc: BaseException) -> str:
        """Einzeilige, verstaendliche Fehlerzeile eines Fachfehlers (T58).

        Args:
            exc: Fachfehler mit moeglichen ``message``-/``details``-Attributen
                oder eine Fremdexception ohne diese Attribute.

        Returns:
            Meldungstext mit Details in Klammern, ohne Traceback.
        """
        message = getattr(exc, "message", None) or str(exc)
        details = getattr(exc, "details", None)
        return f"{message} ({details})" if details else str(message)

    @staticmethod
    def _company_name_on(companies: CompanyStore, app: Application) -> str:
        """Firmenname einer Bewerbung ueber den Store einer Worker-Verbindung.

        Args:
            companies: Unternehmensstore der Worker-Verbindung.
            app: Bewerbung mit moeglichem ``company_id``-Bezug.

        Returns:
            Firmenname, sonst 'Unbekannte Firma'.
        """
        if app.company_id is None:
            return "Unbekannte Firma"
        try:
            return companies.get(app.company_id).name
        except EntityNotFoundError:
            return "Unbekannte Firma"

    def confirm_submission(self, application_id: int, confirmed: bool) -> bool:
        """Setzt 'beworben' erst nach ausdruecklicher Nutzerbestaetigung.

        Args:
            application_id: ID der Bewerbung.
            confirmed: True nur nach Bestaetigung im UI-Dialog.

        Returns:
            True, wenn der Status gesetzt wurde, sonst False.

        Raises:
            UiValidationError: Bewerbung oder Status unbekannt.
        """
        if not confirmed:
            return False
        self.set_status(application_id, "APPLIED")
        return True

    def form_fields_json(self) -> str:
        """Liefert den Text der Personalkonfiguration fuer den Editor.

        Returns:
            JSON-Text der Datei; fehlt sie, eine gueltige Leer-Vorlage.

        Raises:
            UiValidationError: Die Datei existiert, ist aber ungueltig.
        """
        fields, _ = self._load_form_fields_or_template()
        return json.dumps(fields.to_dict(), ensure_ascii=False, indent=2)

    def form_field_items(self) -> tuple[tuple[str, str, str], ...]:
        """Liefert (Schluessel, Label, Wert) der Personalfelder fuer die UI.

        Returns:
            Felder in fester Anzeigereihenfolge; fehlende Werte sind leer.
            Eine defekte Konfigurationsdatei liefert eine Leer-Vorlage, damit
            das Detailfenster bedienbar bleibt - erfunden wird nichts.
        """
        fields, _ = self._load_form_fields_or_template()
        return fields.ordered_items()

    def save_form_fields_json(self, text: str) -> Path:
        """Validiert und speichert die Personalkonfiguration des Editors.

        Args:
            text: JSON-Text aus dem Editor.

        Returns:
            Pfad der geschriebenen Datei.

        Raises:
            UiValidationError: JSON ungueltig oder Feld ungueltig.
        """
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise UiValidationError(
                "Personalkonfiguration ist kein gueltiges JSON.",
                details=f"Zeile {exc.lineno}, Spalte {exc.colno}",
            ) from exc
        try:
            fields = parse_form_fields(payload, source_path=str(self._form_fields_path))
        except FormFieldsError as exc:
            raise self._validation_error(
                exc, "Personalkonfiguration ist ungueltig."
            ) from exc
        try:
            return save_form_fields(fields, self._form_fields_path)
        except FormFieldsError as exc:
            raise self._validation_error(
                exc, "Personalkonfiguration konnte nicht gespeichert werden."
            ) from exc

    # ------------------------------------------------------------------
    # Quellenverwaltung (Phase 2, T07)
    # ------------------------------------------------------------------

    def list_sources(self, automatic: bool | None = None) -> list[JobSource]:
        """Liefert alle Quellen in deterministischer Reihenfolge.

        Args:
            automatic: None liefert alle Quellen, True nur Quellen mit
                crawlbarem Typ (automatisch), False nur Seiten- und
                Browser-Quellen (manuell).

        Returns:
            Liste der passenden Quellen.
        """
        sources = self._source_service.list_sources()
        if automatic is None:
            return sources
        return [
            source
            for source in sources
            if (source.source_type in CRAWLABLE_SOURCE_TYPES) is automatic
        ]

    def crawlable_sources(self) -> list[JobSource]:
        """Liefert nur die aktiven, freigegebenen, crawlbaren Quellen."""
        return self._source_service.crawlable_sources()

    def source_tos_hint(self, base_url: str) -> str | None:
        """Prueft eine Quellen-URL auf bekannte Portale mit Crawl-Verbot.

        PHASE2.md verlangt, dass die UI beim Hinzufuegen einer Quelle auf die
        eigene Pruefung der Nutzungsbedingungen hinweist. Diese Methode ist
        die GUI-freie, testbare Grenze dieses Hinweises; der allgemeine Text
        steht in ``TOS_GENERAL_HINT``.

        Args:
            base_url: Basis-URL der geplanten Quelle.

        Returns:
            Konkreter Warnhinweis fuer bekannte Portal-Domains, sonst None.
        """
        return tos_caution_for_url(base_url)

    def source_tos_general_hint(self) -> str:
        """Liefert den allgemeinen Nutzungsbedingungen-Hinweis der UI."""
        return TOS_GENERAL_HINT

    def create_source(
        self,
        name: str,
        base_url: str,
        source_type: str,
        request_pause_seconds: float = DEFAULT_REQUEST_PAUSE_SECONDS,
    ) -> JobSource:
        """Legt eine validierte, nutzerangelegte Quelle an.

        Args:
            name: Eindeutiger Quellenname.
            base_url: Startadresse (http/https).
            source_type: Einer der bekannten Quellentypen.
            request_pause_seconds: Pause pro Host, mindestens 2 s.

        Returns:
            Die gespeicherte Quelle mit gesetzter ID.

        Raises:
            UiValidationError: Name/Typ/URL/Pause ungueltig oder Name existiert.
        """
        try:
            return self._source_service.create_source(
                name=name,
                base_url=base_url,
                source_type=source_type,
                request_pause_seconds=request_pause_seconds,
            )
        except (SourceValidationError, DuplicateEntityError) as exc:
            raise self._validation_error(exc, "Quelle konnte nicht angelegt werden.") from exc

    def update_source(
        self,
        source_id: int,
        name: str,
        base_url: str,
        source_type: str,
        request_pause_seconds: float,
        endpoint: str | None = None,
        notes: str | None = None,
    ) -> JobSource:
        """Aktualisiert eine bestehende Quelle nach denselben Regeln wie create.

        Args:
            source_id: ID der zu bearbeitenden Quelle.
            name: Neuer eindeutiger Quellenname.
            base_url: Neue Startadresse (http/https).
            source_type: Neuer Quellentyp.
            request_pause_seconds: Neue Pause pro Host, mindestens 2 s.
            endpoint: Neue technische Abfrage-URL; None laesst den bestehenden
                Wert unveraendert, ein leerer Text loescht ihn (T36).
            notes: Neue Notiz; None laesst den bestehenden Wert unveraendert,
                ein leerer Text loescht sie (T36).

        Returns:
            Die aktualisierte Quelle.

        Raises:
            UiValidationError: Quelle unbekannt oder Eingaben ungueltig.
        """
        source = self._source_or_error(source_id)
        source.name = name
        source.base_url = base_url
        source.source_type = source_type
        source.request_pause_seconds = request_pause_seconds
        if endpoint is not None:
            source.endpoint = endpoint.strip() or None
        if notes is not None:
            source.notes = notes.strip() or None
        try:
            self._source_service.update_source(source)
        except (SourceValidationError, DuplicateEntityError) as exc:
            raise self._validation_error(exc, "Quelle konnte nicht aktualisiert werden.") from exc
        return source

    def set_source_enabled(self, source_id: int, enabled: bool) -> JobSource:
        """Aktiviert oder deaktiviert eine Quelle.

        Args:
            source_id: ID der Quelle.
            enabled: True fuer aktiv, False fuer inaktiv.

        Returns:
            Die aktualisierte Quelle.

        Raises:
            UiValidationError: Quelle unbekannt.
        """
        try:
            return self._source_service.set_enabled(source_id, enabled)
        except EntityNotFoundError as exc:
            raise self._missing_source_error(source_id) from exc

    def approve_source(self, source_id: int) -> JobSource:
        """Gibt eine Quelle frei; erst danach ist sie crawlbar.

        Args:
            source_id: ID der Quelle.

        Returns:
            Die aktualisierte Quelle.

        Raises:
            UiValidationError: Quelle unbekannt.
        """
        try:
            return self._source_service.approve(source_id)
        except EntityNotFoundError as exc:
            raise self._missing_source_error(source_id) from exc

    def reject_source(self, source_id: int) -> JobSource:
        """Lehnt eine Quelle ab; das Crawling ist damit gesperrt.

        Args:
            source_id: ID der Quelle.

        Returns:
            Die aktualisierte Quelle.

        Raises:
            UiValidationError: Quelle unbekannt.
        """
        try:
            return self._source_service.reject(source_id)
        except EntityNotFoundError as exc:
            raise self._missing_source_error(source_id) from exc

    def delete_source(self, source_id: int) -> None:
        """Entfernt eine Quelle.

        Args:
            source_id: ID der Quelle.

        Raises:
            UiValidationError: Quelle unbekannt.
            UiError: Abhaengige Zeilen sperren das Loeschen.
        """
        try:
            self._source_service.remove(source_id)
        except EntityNotFoundError as exc:
            raise self._missing_source_error(source_id) from exc
        except Exception as exc:  # Grenzadapter: Speicherfehler als UI-Meldung
            raise UiError(
                "Quelle konnte nicht entfernt werden.",
                details=str(exc),
            ) from exc

    # ------------------------------------------------------------------
    # Quellenkatalog und manuelle Linkliste (Phase 2, T36)
    # ------------------------------------------------------------------

    @property
    def source_catalog_path(self) -> Path:
        """Pfad des Quellenkatalogs, den die Importfunktionen verwenden."""
        return self._catalog_path

    def _catalog_or_error(self) -> SourceCatalog:
        """Laedt den Quellenkatalog und meldet Probleme als UI-Fehler.

        Returns:
            Der geladene Katalog.

        Raises:
            UiValidationError: Katalog fehlt, ist defekt oder unvollstaendig.
        """
        try:
            return load_source_catalog(self._catalog_path)
        except SourceCatalogError as exc:
            raise UiValidationError(
                "Quellenkatalog konnte nicht gelesen werden.",
                details=str(exc),
            ) from exc

    def preview_source_catalog(self) -> CatalogPreview:
        """Vergleicht den Quellenkatalog mit dem Bestand, ohne zu aendern.

        Returns:
            Vorschau mit den Namen der neuen, geaenderten und
            unveraenderten Quellen.

        Raises:
            UiValidationError: Katalog fehlt oder ist ungueltig.
        """
        return preview_source_catalog(self._source_service, self._catalog_or_error())

    def import_source_catalog(self) -> CatalogImportResult:
        """Importiert den Quellenkatalog idempotent als Quellen-Vorschlaege.

        Jede neu angelegte Quelle bleibt 'vorgeschlagen' und ist erst nach
        der Freigabe crawlbar; vom Nutzer gepflegte Felder werden nie
        ueberschrieben.

        Returns:
            Ergebnis mit den Namen der angelegten, nachgezogenen und
            unveraenderten Quellen.

        Raises:
            UiValidationError: Katalog fehlt/ungueltig oder ein Eintrag ist
                fachlich ungueltig.
            UiError: Ein Speicherfehler beim Anlegen oder Aktualisieren.
        """
        catalog = self._catalog_or_error()
        try:
            return import_source_catalog(self._source_service, catalog)
        except (SourceValidationError, DuplicateEntityError) as exc:
            raise UiValidationError(
                "Quellenkatalog konnte nicht importiert werden.",
                details=str(exc),
            ) from exc
        except Exception as exc:  # Grenzadapter: Speicherfehler als UI-Meldung
            raise UiError(
                "Quellenkatalog konnte nicht importiert werden.",
                details=str(exc),
            ) from exc

    def approve_all_auto_sources(self) -> int:
        """Gibt alle automatischen Katalogquellen frei (T36-Buttons).

        Freigegeben werden nur Bestandquellen, die einem Katalogeintrag mit
        'automatisch: true' zugeordnet sind. Manuelle Quellen bleiben
        unberuehrt.

        Returns:
            Anzahl der jetzt freigegebenen Quellen.

        Raises:
            UiValidationError: Katalog fehlt oder ist ungueltig.
            UiError: Ein Speicherfehler bei der Freigabe.
        """
        catalog = self._catalog_or_error()
        try:
            approved = approve_auto_sources(self._source_service, catalog)
        except EntityNotFoundError as exc:
            raise UiValidationError(
                "Eine Quelle existiert nicht mehr.", details=str(exc)
            ) from exc
        except Exception as exc:  # Grenzadapter: Speicherfehler als UI-Meldung
            raise UiError(
                "Automatische Quellen konnten nicht freigegeben werden.",
                details=str(exc),
            ) from exc
        return len(approved)

    def catalog_query_term_suggestions(self) -> tuple[str, ...]:
        """Liefert die Abfragebegriffe des Quellenkatalogs als Vorschlaege.

        Die Begriffe sind ein Angebot fuer die Suchprofile und werden nie
        automatisch in einem Profil aktiviert.

        Returns:
            Geordnete, eindeutige Begriffe; leere Tuple ohne Katalog.

        Raises:
            UiValidationError: Katalog fehlt oder ist ungueltig.
        """
        return self._catalog_or_error().query_terms

    def link_for_source(self, source_id: int, term: str) -> str | None:
        """Baut die oeffnbare Linklisten-URL einer Quelle, ohne zu oeffnen.

        Die URL wird ueber dieselbe Sicherheitspruefung wie die
        Stellenlinks (T28) gepraft; eine unsichere oder fehlende URL liefert
        None und wird von der UI nicht geoeffnet.

        Args:
            source_id: ID der Quelle.
            term: Abfragebegriff fuer die Such-URL-Vorlage.

        Returns:
            Die sichere URL oder None.

        Raises:
            UiValidationError: Quelle unbekannt.
        """
        source = self._source_or_error(source_id)
        return self._link_for_source_row(source, term)

    def _link_for_source_row(self, source: JobSource, term: str) -> str | None:
        """Baut die sichere Linklisten-URL einer bereits geladenen Quelle.

        Args:
            source: die geladene Quelle.
            term: Abfragebegriff fuer die Such-URL-Vorlage.

        Returns:
            Die sichere URL oder None.
        """
        url = build_search_url(source, term)
        if url is None or not is_safe_http_url(url):
            return None
        return url

    def mark_source_opened(self, source_id: int) -> JobSource:
        """Merkt den Zeitpunkt, wann eine Quelle geoeffnet wurde (T36).

        Args:
            source_id: ID der Quelle.

        Returns:
            Die aktualisierte Quelle mit gesetzem last_opened_at.

        Raises:
            UiValidationError: Quelle unbekannt.
        """
        source = self._source_or_error(source_id)
        source.last_opened_at = datetime.now(timezone.utc)
        try:
            self._source_service.update_source(source)
        except (SourceValidationError, DuplicateEntityError) as exc:
            raise self._validation_error(exc, "Geoeffnet-Zeitpunkt konnte nicht gespeichert werden.") from exc
        return source

    # ------------------------------------------------------------------
    # Suchprofile und Filtertest (Phase 2, T07)
    # ------------------------------------------------------------------

    def list_search_profiles(self) -> list[SearchProfile]:
        """Liefert alle gespeicherten Suchprofile alphabetisch."""
        return self._profile_store.list()

    def active_search_profiles(self) -> list[SearchProfile]:
        """Liefert nur die aktiven Suchprofile (Grundlage fuer Crawl-Treffer)."""
        return self._profile_store.list_active()

    def seed_search_profile_presets(self) -> int:
        """Legt die drei alten und vier kuratierten Profile idempotent an.

        Returns:
            Anzahl der neu angelegten Preset-Profile.
        """
        return seed_default_profiles(
            self._profile_store,
            [
                konstrukteur_cad_profile(),
                berechnungsingenieur_profile(),
                phd_spur_profile(),
                good_fit_profile(),
                middle_fit_profile(),
                stretch_profile(),
                promotionen_profile(),
            ],
        )

    def create_search_profile(self, profile: SearchProfile) -> SearchProfile:
        """Legt ein neues Suchprofil an.

        Ein Profil ohne einzigen Begriff würde im Filter nie treffen;
        dieselbe Pruefung wie ``update_search_profile`` fängt die Falle
        schon bei der Anlage ab (T60).

        Args:
            profile: Das anzulegende Profil; name und mindestens ein
                Suchbegriff sind Pflicht.

        Returns:
            Das gespeicherte Profil mit gesetzter ID.

        Raises:
            UiValidationError: Name leer, alle Begriffsgruppen leer oder
                Profilname existiert bereits.
        """
        _require_search_terms(profile)
        try:
            self._profile_store.create(profile)
        except (ValueError, DuplicateEntityError) as exc:
            raise self._validation_error(exc, "Suchprofil konnte nicht angelegt werden.") from exc
        return profile

    def get_search_profile(self, profile_id: int) -> SearchProfile | None:
        """Liefert ein gespeichertes Suchprofil für das Bearbeitungsformular.

        Args:
            profile_id: ID des Profils aus der Profilliste.

        Returns:
            Das Profil oder None, wenn es nicht (mehr) existiert.
        """
        try:
            return self._profile_store.get(profile_id)
        except EntityNotFoundError:
            return None

    def update_search_profile(self, profile: SearchProfile) -> SearchProfile:
        """Aktualisiert ein bestehendes Suchprofil.

        Ein Profil ohne einzigen Begriff würde im Filter nie treffen
        (``apply_search_profile`` begründet das mit "leeres Suchprofil");
        diese Falle fängt der Presenter ab, statt das Profil stillzulegen.

        Args:
            profile: Profil mit aktueller ID und neuen Werten.

        Returns:
            Das aktualisierte Profil.

        Raises:
            UiValidationError: Profil unbekannt, ID fehlt, Name belegt oder
                alle Begriffsgruppen leer.
        """
        _require_search_terms(profile)
        try:
            self._profile_store.update(profile)
        except (ValueError, EntityNotFoundError, DuplicateEntityError) as exc:
            raise self._validation_error(exc, "Suchprofil konnte nicht aktualisiert werden.") from exc
        return profile

    def set_search_profile_active(self, profile_id: int, active: bool) -> SearchProfile:
        """Aktiviert oder deaktiviert ein Suchprofil.

        Args:
            profile_id: ID des Profils.
            active: True fuer aktiv, False fuer inaktiv.

        Returns:
            Das aktualisierte Profil.

        Raises:
            UiValidationError: Profil unbekannt.
        """
        try:
            return self._profile_store.set_active(profile_id, active)
        except EntityNotFoundError as exc:
            raise UiValidationError(
                f"Suchprofil mit ID {profile_id} wurde nicht gefunden.",
                details="Bitte die Profilliste zuerst aktualisieren.",
            ) from exc

    def delete_search_profile(self, profile_id: int) -> None:
        """Entfernt ein Suchprofil.

        Args:
            profile_id: ID des Profils.

        Raises:
            UiValidationError: Profil unbekannt.
        """
        try:
            self._profile_store.delete(profile_id)
        except EntityNotFoundError as exc:
            raise UiValidationError(
                f"Suchprofil mit ID {profile_id} wurde nicht gefunden.",
                details="Bitte die Profilliste zuerst aktualisieren.",
            ) from exc

    def test_search_profile(
        self, profile_id: int, text: str, location: str = ""
    ) -> FilterResult:
        """Filtertest: prueft einen Probetext gegen ein gespeichertes Profil.

        Args:
            profile_id: ID des anzuwendenden Profils.
            text: Titel und Beschreibung der Teststelle als Freitext.
            location: Optionaler Testort.

        Returns:
            FilterResult mit matched und nachvollziehbarer Begruendung.

        Raises:
            UiValidationError: Profil unbekannt.
        """
        try:
            profile = self._profile_store.get(profile_id)
        except EntityNotFoundError as exc:
            raise UiValidationError(
                f"Suchprofil mit ID {profile_id} wurde nicht gefunden.",
                details="Bitte die Profilliste zuerst aktualisieren.",
            ) from exc
        return apply_search_profile(profile, text, location or None)

    # ------------------------------------------------------------------
    # Excel-Import mit Vorschau (Phase 2, T07)
    # ------------------------------------------------------------------

    def preview_excel_import(
        self,
        path: Path,
        mapping_overrides: Optional[Mapping[str, Mapping[str, str]]] = None,
    ) -> ExcelImportPreview:
        """Trockenlauf des Excel-Imports: klassifiziert ohne zu schreiben.

        Args:
            path: Pfad zur .xlsx-Datei.
            mapping_overrides: Optionale Spaltenzuordnung-Korrekturen.

        Returns:
            Vorschau mit Zaehlungen, Zeilenklassifikation und Warnungen.

        Raises:
            UiValidationError: Datei fehlt, ist defekt oder das Override
                ist ungueltig.
        """
        try:
            return self._excel.preview(Path(path), mapping_overrides)
        except (ExcelImportError, ValueError) as exc:
            raise self._validation_error(exc, "Excel-Vorschau fehlgeschlagen.") from exc

    def commit_excel_import(self, preview: ExcelImportPreview) -> ImportResult:
        """Schreibt den importierbaren Anteil einer zuvor erstellten Vorschau.

        Args:
            preview: Vorschau aus preview_excel_import.

        Returns:
            ImportResult mit Zaehlungen, Fehlern und Warnungen.

        Raises:
            UiError: Ein Store-Schreibvorgang ist fehlgeschlagen.
        """
        try:
            return self._excel.commit(preview)
        except Exception as exc:  # Grenzadapter: Speicherfehler als UI-Meldung
            raise UiError(
                "Excel-Import konnte nicht geschrieben werden.",
                details=str(exc),
            ) from exc

    # ------------------------------------------------------------------
    # Crawl-Lauf (Phase 2, T07): Start, Fortschritt, Abbruch, Ergebnisse
    # ------------------------------------------------------------------

    def start_crawl(
        self,
        source_ids: Optional[Sequence[int]] = None,
        on_progress: Optional[Callable[[str, int], None]] = None,
    ) -> CrawlRunReport:
        """Startet einen nutzerausgeloesten Crawl-Lauf ueber freigegebene Quellen.

        Der Lauf ist synchron und wird niemals automatisch gestartet. Fuer
        die Dauer des Laufs oeffnet der Presenter eine eigene
        Datenbankverbindung, damit das UI ihn in einem Hintergrundthread
        laufen lassen kann, waehrend die Hauptverbindung responsiv bleibt.
        Auch Quellen- und Suchprofil-Lesung laufen ueber diese Verbindung,
        weil SQLite-Objekte an ihren Erzeuger-Thread gebunden sind.
        Nach jedem Lauf uebernimmt der Presenter neu gefundene Stellen als
        Bewerbungen mit Status 'Neu gefunden' (T35); bereits bekannte oder
        beworbene Stellen werden nie ein zweites Mal angelegt. Der Bericht
        bleibt die Liste mit Treffererklaerung und Markierung.

        Args:
            source_ids: Optional auf IDs beschraenkte Auswahl; None crawlt
                alle crawlbaren Quellen. Nicht crawlbare ausgewaehlte
                Quellen ueberspringt die Engine mit Begruendung.
            on_progress: Optionaler Rueckruf (quellenname, bereits
                verarbeitete anzahl) nach jeder Quelle.

        Returns:
            CrawlRunReport mit Einzelberichten, Zaehlungen und Abbruch-Flag.

        Raises:
            UiError: Es laeuft bereits ein Crawl-Lauf, die Crawl-Einstellung
                ist beschaedigt oder die Uebernahme in die Jobliste
                schlaegt fehl.
            UiValidationError: Eine ausgewaehlte Quelle existiert nicht.
        """
        if self._crawl_engine is not None:
            raise UiError("Es laeuft bereits ein Crawl-Lauf.")

        # Der UI-Presenter darf die Hauptverbindung nicht im Hintergrundthread
        # benutzen: SQLite-Objekte sind threadgebunden. Deshalb oeffnet der
        # Lauf zuerst seine eigene Verbindung und liest wie schreibt ueber sie
        # alles in genau diesem Thread.
        crawl_conn = sqlite3.connect(self._db_path)
        try:
            crawl_conn.execute("PRAGMA foreign_keys=ON")
            crawl_conn.execute("PRAGMA busy_timeout=5000")
            worker_source_store = JobSourceStore(crawl_conn)
            if source_ids is None:
                sources: list[JobSource] = SourceService(
                    worker_source_store
                ).crawlable_sources()
            else:
                sources = [
                    self._source_or_error(source_id, store=worker_source_store)
                    for source_id in source_ids
                ]
            if not sources:
                report = CrawlRunReport(reports=(), aborted=False)
                self._last_crawl_report = report
                self._last_crawl_adoption = AdoptionOutcome(0, 0, 0, ())
                return report

            engine = CrawlEngine(
                self._fetcher_factory(),
                ingestion=self._ingestion,
                seen_store=SeenJobStore(crawl_conn),
                source_store=JobSourceStore(crawl_conn),
                run_store=SourceRunStore(crawl_conn),
                profiles=SearchProfileStore(crawl_conn).list_active(),
            )
            self._crawl_engine = engine
            reports: list[SourceCrawlReport] = []
            for source in sources:
                source_report = engine.crawl_source(source)
                reports.append(source_report)
                if on_progress is not None:
                    on_progress(source.name, len(reports))
            report = CrawlRunReport(
                reports=tuple(reports),
                aborted=any(
                    r.status is SourceStatus.ABORTED for r in reports
                ),
            )
            # T35: gefundene Stellen bleiben nicht im Bericht liegen. Die
            # Uebernahme laeuft auf der Lauf-Verbindung, weil SQLite-Objekte
            # an ihren Erzeuger-Thread gebunden sind.
            try:
                adoption = CrawlJobAdopter(
                    crawl_conn, self._crawl_settings_or_error()
                ).adopt(report)
            except CrawlAdoptionError as exc:
                raise UiError(exc.message, details=exc.details) from exc
        finally:
            self._crawl_engine = None
            crawl_conn.close()
        self._last_crawl_report = report
        self._last_crawl_adoption = adoption
        return report

    def abort_crawl(self) -> None:
        """Bricht einen laufenden Crawl-Lauf beim naechsten Pruefpunkt ab.

        Thread-sicher; ohne laufenden Lauf tut der Aufruf nichts.
        """
        engine = self._crawl_engine
        if engine is not None:
            engine.abort()

    def last_crawl_report(self) -> Optional[CrawlRunReport]:
        """Liefert den Bericht des letzten Crawl-Laufs oder None."""
        return self._last_crawl_report

    def last_crawl_adoption(self) -> Optional[AdoptionOutcome]:
        """Liefert die Uebernahme-Bilanz des letzten Crawl-Laufs oder None."""
        return self._last_crawl_adoption

    def crawl_adopt_only_matched(self) -> bool:
        """Liefert den Schalter 'Nur Treffer aktiver Suchprofile uebernehmen'.

        Returns:
            True (Standard) uebernimmt nur Profil-Treffer als Bewerbungen.

        Raises:
            UiValidationError: Die Einstellungsdatei ist beschaedigt.
        """
        return self._crawl_settings_or_error().adopt_only_matched

    def set_crawl_adopt_only_matched(self, enabled: bool) -> None:
        """Setzt den Schalter 'Nur Treffer aktiver Suchprofile uebernehmen'.

        Args:
            enabled: True uebernimmt nur Profil-Treffer, False alle neuen
                gefundenen Stellen.

        Raises:
            UiError: Die Einstellungsdatei kann nicht geschrieben werden.
        """
        settings = replace(
            self._crawl_settings_or_error(), adopt_only_matched=enabled
        )
        self._save_crawl_settings(settings)

    def crawl_excluded_job_types(self) -> tuple[str, ...]:
        """Liefert die nicht uebernommenen Stellenarten (T55).

        Returns:
            Namen der ausgeschlossenen Stellenarten, z. B.
            ``('PRAKTIKUM', 'AUSBILDUNG', 'DUALES_STUDIUM')``.

        Raises:
            UiValidationError: Die Einstellungsdatei ist beschaedigt.
        """
        return self._crawl_settings_or_error().excluded_job_types

    def set_crawl_excluded_job_types(self, names: Sequence[str]) -> None:
        """Setzt die nicht uebernommenen Stellenarten (T55).

        Args:
            names: Namen der ausschliessbaren Stellenarten; unbekannte
                Namen werden abgelehnt, doppelte zusammengefasst.

        Raises:
            UiValidationError: Ein Name ist keine ausschliessbare
                Stellenart.
            UiError: Die Einstellungsdatei kann nicht geschrieben werden.
        """
        wanted: set[str] = set()
        for name in names:
            job_type = job_type_from_name(name)
            if job_type is None or job_type not in EXCLUDABLE_JOB_TYPES:
                raise UiValidationError(
                    "Unbekannte Stellenart in den Crawl-Einstellungen",
                    details=f"'{name}' ist nicht ausschliessbar "
                    f"(erlaubt: {', '.join(t.name for t in EXCLUDABLE_JOB_TYPES)}).",
                )
            wanted.add(job_type.name)
        ordered = tuple(t.name for t in EXCLUDABLE_JOB_TYPES if t.name in wanted)
        settings = replace(
            self._crawl_settings_or_error(), excluded_job_types=ordered
        )
        self._save_crawl_settings(settings)

    def crawl_job_type_choices(self) -> tuple[tuple[str, str], ...]:
        """Liefert die wählbaren Stellenarten für die Crawl-Einstellung (T55).

        Returns:
            Paare ``(Name, deutsche Bezeichnung)`` in fester Reihenfolge der
            ausschliessbaren Arten, z. B. ``('PRAKTIKUM', 'Praktikum')``.
        """
        return tuple((job_type.name, job_type.value) for job_type in EXCLUDABLE_JOB_TYPES)

    def _save_crawl_settings(self, settings: CrawlSettings) -> None:
        """Schreibt die Crawl-Einstellung und ersetzt den Cache.

        Args:
            settings: die neue Einstellung.

        Returns:
            None.

        Raises:
            UiError: Die Datei kann nicht geschrieben werden.
        """
        try:
            save_crawl_settings(settings, self._crawl_settings_path)
        except CrawlSettingsError as exc:
            raise UiError(exc.message, details=exc.details) from exc
        self._crawl_settings = settings

    def _crawl_settings_or_error(self) -> CrawlSettings:
        """Liefert die Crawl-Einstellung (lazy geladen, dann gecacht).

        Returns:
            Die gespeicherte Einstellung oder die Standardwerte.

        Raises:
            UiValidationError: Die Datei existiert, ist aber ungueltig.
        """
        if self._crawl_settings is None:
            try:
                self._crawl_settings = load_crawl_settings(
                    self._crawl_settings_path
                )
            except CrawlSettingsError as exc:
                raise UiValidationError(exc.message, details=exc.details) from exc
        return self._crawl_settings

    # ------------------------------------------------------------------
    # Unpassende Stellenarten im Bestand (T55)
    # ------------------------------------------------------------------

    def job_type_cleanup_counts(self) -> tuple[JobTypeCount, ...]:
        """Zaehlt betroffene Bewerbungen je ausgeschlossener Stellenart.

        Gezählt werden nur Bewerbungen mit Status 'Neu gefunden', deren
        Stellenart der Nutzer laut Crawl-Einstellung nicht uebernimmt.
        Andere Status werden nicht gezaehlt und nie angefasst.

        Returns:
            Zaehlen je Stellenart (nur Arten mit Treffern), in Reihenfolge
            der Einstellungsliste; leer, wenn nichts aufzuraeumen ist.

        Raises:
            UiValidationError: Der Status 'Neu gefunden' fehlt in der
                Datenbank oder die Einstellungsdatei ist beschaedigt.
        """
        found_id = self._require_status_id(self._status_or_error(FOUND_STATUS_CODE))
        excluded = set(self._crawl_settings_or_error().excluded_types())
        counts: dict[JobType, int] = {}
        for app in self._apps.list():
            if app.status_id != found_id:
                continue
            job_type = classify_job_type(app.title, app.job_text or "")
            if job_type not in excluded:
                continue
            counts[job_type] = counts.get(job_type, 0) + 1
        return _job_type_counts(counts)

    def cleanup_job_types(self) -> tuple[JobTypeCount, ...]:
        """Setzt unpassende Stellenarten des Bestands auf 'Kein Interesse'.

        Nur Bewerbungen mit Status 'Neu gefunden' und einer ausgeschlossenen
        Stellenart werden umgestellt; jeder andere Status bleibt
        unangetastet. Je Bewerbung wird die Stellenart als Notiz angehaengt
        ('Stellenart: Praktikum') und der Wechsel im Statusverlauf notiert.

        Returns:
            Zaehlen je Stellenart, die tatsaechlich umgestellt wurde.

        Raises:
            UiValidationError: 'Neu gefunden' oder 'Kein Interesse' fehlt in
                der Datenbank.
            UiError: Eine Bewerbung konnte nicht gespeichert werden.
        """
        found_id = self._require_status_id(self._status_or_error(FOUND_STATUS_CODE))
        no_interest_id = self._require_status_id(
            self._status_or_error(NO_INTEREST_STATUS_CODE)
        )
        excluded = set(self._crawl_settings_or_error().excluded_types())
        counts: dict[JobType, int] = {}
        for app in self._apps.list():
            if app.status_id != found_id or app.id is None:
                continue
            job_type = classify_job_type(app.title, app.job_text or "")
            if job_type not in excluded:
                continue
            note = f"Stellenart: {job_type.value}"
            app.status_id = no_interest_id
            app.notes = f"{app.notes}\n{note}" if app.notes else note
            self._apps.update(app)
            self._history.record(
                application_id=app.id,
                old_status_id=found_id,
                new_status_id=no_interest_id,
                note=note,
            )
            self._job_type_cache.pop(app.id, None)
            counts[job_type] = counts.get(job_type, 0) + 1
        return _job_type_counts(counts)

    # --- LLM-Einstellungen (T56) -------------------------------------------

    def _llm_view_providers(self) -> dict[str, ProviderEntry]:
        """Anbieter der Einstellungsansicht, ohne Datei die Vorschlaege (T56).

        Returns:
            Name -> Anbieter; stehen in der Datei keine Anbieter, die
            Vorschlaege aus der Umgebung (Strata/Ollama und OpenCode).

        Raises:
            UiValidationError: Die Einstellungsdatei enthaelt ungueltige Angaben.
        """
        settings = self._profile_llm_settings_or_error()
        entries = settings.effective_providers()
        if not entries:
            return default_provider_presets(lambda *_: "")
        return entries

    def llm_provider_rows(self) -> tuple[LlmProviderRow, ...]:
        """Anbieterzeilen der Einstellungsansicht (T56).

        Returns:
            Eine Zeile je Anbieter in Dateireihenfolge.

        Raises:
            UiValidationError: Die Einstellungsdatei ist beschaedigt.
        """
        return tuple(
            LlmProviderRow(
                name=entry.name,
                kind=entry.kind.value,
                base_url=entry.base_url,
                model=entry.model,
                api_key_env=entry.api_key_env,
                cost_class=entry.cost_class.value,
            )
            for entry in self._llm_view_providers().values()
        )

    def llm_task_rows(self) -> tuple[LlmProviderRow, ...]:
        """Aufgabenzeilen der Einstellungsansicht (T56).

        Jede Aufgabe traegt in 'name' ihren Schluessel, in 'base_url' die
        Beschriftung, in 'model' die gewaehlte Zuordnung ('aus' oder
        Anbieterschluessel) und in 'cost_class' die Kostenklasse des
        gewaehlten Anbieters.

        Returns:
            Eine Zeile je Aufgabe aus ``KNOWN_TASKS``.

        Raises:
            UiValidationError: Die Einstellungsdatei ist beschaedigt.
        """
        settings = self._profile_llm_settings_or_error()
        rows: list[LlmProviderRow] = []
        for task in KNOWN_TASKS:
            try:
                cost_label = llm_task_cost_label(settings, task)
            except LlmSettingsError as exc:
                raise UiValidationError(_llm_settings_error_text(exc)) from exc
            rows.append(
                LlmProviderRow(
                    name=task,
                    kind=TASK_ROW_KIND,
                    base_url=TASK_LABELS.get(task, task),
                    model=settings.task_assignment(task),
                    cost_class=cost_label,
                )
            )
        return tuple(rows)

    def llm_provider_names(self) -> tuple[str, ...]:
        """Namen der verfuegbaren Anbieter, fuer die Auswahl je Aufgabe.

        Returns:
            Anbieterschluessel in Dateireihenfolge; leer ohne Anbieter.

        Raises:
            UiValidationError: Die Einstellungsdatei ist beschaedigt.
        """
        return tuple(self._llm_view_providers())

    def llm_provider_check(self, draft: LlmProviderDraft) -> str:
        """Prueft einen Anbieterentwurf, ohne ihn zu speichern (T56).

        Args:
            draft: Anbieterzeile aus der Eingabemaske.

        Returns:
            Leerer Text bei gueltigem Entwurf, sonst die Meldung des
            ungueltigen Feldes.
        """
        try:
            entry = _provider_entry_from_draft(draft)
            parse_llm_section(_llm_section_dict((entry,), {}))
        except LlmSettingsError as exc:
            return _llm_settings_error_text(exc)
        return ""

    def _check_task_keys(self, tasks: Mapping[str, str]) -> None:
        """Weist unbekannte Aufgabenschluessel der Maske zurueck (T56).

        Ohne diese Pruefung wuerde ein Tippfehler in einer Aufgaben-ID still
        verschwinden, weil nur die bekannten Aufgaben geschrieben werden.

        Args:
            tasks: Zuordnung Aufgabe -> Providername oder 'aus' aus der Maske.

        Raises:
            UiValidationError: Ein Schluessel ist keine bekannte Aufgabe.
        """
        unknown = sorted(task for task in tasks if task not in KNOWN_TASKS)
        if unknown:
            raise UiValidationError(
                "llm.tasks: unbekannte Aufgabe: " + ", ".join(unknown),
                details=f"erlaubt sind: {', '.join(KNOWN_TASKS)}",
            )

    def save_llm_settings(
        self,
        providers: Sequence[LlmProviderDraft],
        tasks: Mapping[str, str],
    ) -> str:
        """Schreibt Anbieter und Aufgaben in settings.json und aktiviert neu (T56).

        Der ``llm``-Abschnitt wird vollstaendig neu geschrieben; alle uebrigen
        Schluessel der Datei bleiben erhalten. Nach dem Speichern werden
        Eignungsanalyse und Mail-Klassifikation neu aufgebaut, damit die
        Auswahl ohne Neustart wirkt.

        Args:
            providers: Anbieterzeilen aus der Eingabemaske.
            tasks: Zuordnung je Aufgabe ('aus' oder Anbieterschluessel).

        Returns:
            Bestaetigungstext fuer die Oberflaeche.

        Raises:
            UiValidationError: Ein Eintrag ist ungueltig oder die Datei ist
                nicht lesbar bzw. nicht schreibbar.
        """
        self._check_task_keys(tasks)
        try:
            entries = tuple(_provider_entry_from_draft(draft) for draft in providers)
            current = self._profile_llm_settings_or_error()
            settings = parse_llm_section(
                _llm_section_dict(
                    entries,
                    {task: tasks.get(task, TASK_OFF) for task in KNOWN_TASKS},
                    monthly_token_budget=current.monthly_token_budget,
                )
            )
        except LlmSettingsError as exc:
            raise UiValidationError(_llm_settings_error_text(exc)) from exc
        try:
            save_profile_llm_settings(self._settings_path, settings)
        except LlmSettingsError as exc:
            raise UiValidationError(
                "Einstellungen konnten nicht gespeichert werden: "
                f"{_llm_settings_error_text(exc)}"
            ) from exc
        except OSError as exc:
            raise UiValidationError(
                f"Einstellungen konnten nicht geschrieben werden: {exc}"
            ) from exc
        self._reload_llm_features()
        return "LLM-Einstellungen gespeichert."

    def _reload_llm_features(self) -> None:
        """Baut Eignungsanalyse und Mail-Klassifikation aus der Datei neu (T56).

        Ohne diesen Neuaufbau wirkte eine gerade gespeicherte Auswahl erst nach
        einem Neustart, weil beide Bausteine beim Start erzeugt wurden.

        Der Mail-Klassifikator bekommt denselben Lauf-Aufzeichner wie vorher;
        ohne ihn wuerde jede spaetere Klassifikation spurlos an der Statistik
        vorbeigehen.
        """
        provider, gate_enabled = self._load_profile_fit_provider()
        self._fit_provider = provider
        self._fit_privacy_gate = (
            self._build_fit_privacy_gate()
            if gate_enabled and provider is not None
            else None
        )
        classifier, mode = build_profile_mail_classifier(self._settings_path)
        self._mail_classifier = classifier
        self._mail_llm_mode = mode
        if classifier is not None:
            classifier.attach_run_recorder(self._llm_runs)

    @property
    def mail_llm_mode(self) -> str:
        """Anzeigetext der aktiven Mail-Klassifikationsart (T56)."""
        return self._mail_llm_mode

    def test_llm_connection(
        self,
        name: str,
        *,
        transport: Optional[HttpTransportProtocol] = None,
        runner: Optional[SubprocessRunnerProtocol] = None,
        model_lookup: Optional[Callable[[str, str], tuple[str, ...]]] = None,
    ) -> LlmConnectionReport:
        """Prueft einen Anbieter ohne echte Aufgabenanfrage (T56).

        ``openai_compatible`` prueft Konfiguration, Schluessel in der
        Umgebung und die Modelliste des Servers; ``opencode`` prueft nur, ob
        das OpenCode-Kommando erreichbar ist und ein Modell nennt. Eine echte
        Prompt-Anfrage stellt dieser Test bei ``opencode`` nie, damit das Abo
        unangetastet bleibt.

        Args:
            name: Anbieterschluessel aus der Ansicht.
            transport: optionaler HTTP-Transport fuer den JSON-Durchlauf;
                None nutzt urllib. Tests setzen eine Attrappe ein.
            runner: optionaler Prozess-Runner fuer die OpenCode-CLI; None
                nutzt subprocess. Tests setzen eine Attrappe ein.
            model_lookup: optionale Modellabfrage des Servers; None nutzt die
                echte Nachfrage. Tests setzen eine Attrappe ein.

        Returns:
            Bericht mit Erreichbarkeit, Dauer, Meldung und Modelliste.

        Raises:
            UiValidationError: Der Anbieter existiert nicht oder die
                Einstellungsdatei ist beschaedigt.
        """
        entry = self._llm_view_providers().get(name)
        if entry is None:
            raise UiValidationError(f"Es gibt keinen LLM-Anbieter '{name}'.")
        result = test_provider_entry(
            entry,
            model_lookup=model_lookup or lookup_server_models,
            transport=transport,
            runner=runner,
        )
        return LlmConnectionReport(
            name=name,
            ok=result.ok,
            message=result.message,
            duration_seconds=result.duration_seconds,
            models=result.models,
        )

    @property
    def llm_settings_path(self) -> Path:
        """Pfad der Datei, aus der die LLM-Einstellungen kommen (T56)."""
        return self._settings_path

    def _profile_llm_settings_or_error(self) -> ProfileLlmSettings:
        """Liest die LLM-Einstellungen des Profils (T56).

        Returns:
            Wirksame Einstellungen; ohne Abschnitt durchgehend deaktiviert.

        Raises:
            UiValidationError: Die Datei enthaelt einen ungueltigen llm-Wert.
        """
        try:
            return load_profile_llm_settings(self._settings_path)
        except LlmSettingsError as exc:
            raise UiValidationError(_llm_settings_error_text(exc)) from exc

    # --- KI-Webleser (T71) ---------------------------------------------------

    def web_reader_rows(self) -> WebReaderSettings:
        """Webleser-Einstellungen der Einstellungsansicht (T71).

        Returns:
            Wirksame Einstellungen; ohne Abschnitt durchgehend deaktiviert.

        Raises:
            UiValidationError: Die Datei enthaelt einen ungueltigen
                web_reader-Wert.
        """
        try:
            return load_profile_web_reader_settings(self._settings_path)
        except LlmSettingsError as exc:
            raise UiValidationError(_llm_settings_error_text(exc)) from exc

    def save_web_reader_settings(
        self,
        *,
        enabled: bool,
        command: str,
        daily_limit: str,
        search_daily_limit: str = "",
    ) -> str:
        """Schreibt den ``web_reader``-Abschnitt in settings.json (T71, T73).

        Ein manuell getippter Pfad muss eine vorhandene Datei sein; sonst
        bleibt die Speicherung verweigert und die Meldung nennt den Pfad. Ein
        leeres Feld bedeutet automatische Suche. Das Zeitlimit uebernimmt die
        Datei, weil die Maske es nicht zeigt. Ein leeres Suchlimit uebernimmt
        den gespeicherten Wert, damit die Maske nie still auf null faellt.

        Args:
            enabled: Hauptschalter des Weblesers.
            command: getippter Codex-Pfad oder leer fuer automatische Suche.
            daily_limit: Tageslimit der Lesungen als Text aus der Maske.
            search_daily_limit: Tageslimit der Portalsuchen als Text; leer
                uebernimmt den gespeicherten Wert.

        Returns:
            Bestaetigungstext fuer die Oberflaeche.

        Raises:
            UiValidationError: Ein Limit ist keine Zahl im erlaubten Bereich,
                der Pfad existiert nicht oder die Datei ist nicht lesbar bzw.
                nicht schreibbar.
        """
        cleaned = command.strip()
        if cleaned:
            check = check_web_reader_manual_path(cleaned)
            if not check.ok:
                raise UiValidationError(check.message)
        try:
            limit = int(daily_limit.strip())
        except ValueError as exc:
            raise UiValidationError(
                "Das Tageslimit muss eine Ganzzahl sein.",
                details=(
                    f"erlaubt sind {WEB_READER_DAILY_LIMIT_MIN} bis "
                    f"{WEB_READER_DAILY_LIMIT_MAX}"
                ),
            ) from exc
        if not WEB_READER_DAILY_LIMIT_MIN <= limit <= WEB_READER_DAILY_LIMIT_MAX:
            raise UiValidationError(
                "Das Tageslimit ist ausserhalb des Erlaubten.",
                details=(
                    f"erlaubt sind {WEB_READER_DAILY_LIMIT_MIN} bis "
                    f"{WEB_READER_DAILY_LIMIT_MAX}"
                ),
            )
        search_text = search_daily_limit.strip()
        search_limit: int | None = None
        if search_text:
            try:
                search_value = int(search_text)
            except ValueError as exc:
                raise UiValidationError(
                    "Das Suchlimit muss eine Ganzzahl sein.",
                    details=(
                        f"erlaubt sind {WEB_READER_SEARCH_DAILY_LIMIT_MIN} bis "
                        f"{WEB_READER_SEARCH_DAILY_LIMIT_MAX}"
                    ),
                ) from exc
            if not (
                WEB_READER_SEARCH_DAILY_LIMIT_MIN
                <= search_value
                <= WEB_READER_SEARCH_DAILY_LIMIT_MAX
            ):
                raise UiValidationError(
                    "Das Suchlimit ist ausserhalb des Erlaubten.",
                    details=(
                        f"erlaubt sind {WEB_READER_SEARCH_DAILY_LIMIT_MIN} bis "
                        f"{WEB_READER_SEARCH_DAILY_LIMIT_MAX}"
                    ),
                )
            search_limit = search_value
        try:
            current = load_profile_web_reader_settings(self._settings_path)
            settings = WebReaderSettings(
                enabled=enabled,
                command=cleaned or None,
                timeout_s=current.timeout_s,
                daily_limit=limit,
                search_daily_limit=(
                    current.search_daily_limit
                    if search_limit is None
                    else search_limit
                ),
            )
            save_profile_web_reader_settings(self._settings_path, settings)
        except LlmSettingsError as exc:
            raise UiValidationError(
                f"Einstellungen zum KI-Webleser speichern: "
                f"{_llm_settings_error_text(exc)}"
            ) from exc
        except OSError as exc:
            raise UiValidationError(
                f"Einstellungen konnten nicht geschrieben werden: {exc}"
            ) from exc
        return "Einstellungen zum KI-Webleser gespeichert."

    def test_web_reader_path(self, command_text: str) -> ConnectionTestResult:
        """Prueft den Webleser-Pfad der Maske, ohne etwas zu starten (T71).

        Ein getipptes Feld wird nur gegen sich selbst geprueft - ein Tippfehler
        darf nicht still auf die automatische Suche umfallen. Ein leeres Feld
        laeuft durch dieselbe Automatik wie spaeter der Reader.

        Args:
            command_text: Feldinhalt; leer fuer die automatische Suche.

        Returns:
            Ergebnis mit gefundenem Pfad oder Fehlertext; ein fehlendes
            Programm ist ein Ergebnis, nie eine Ausnahme.
        """
        cleaned = command_text.strip()
        if cleaned:
            return check_web_reader_manual_path(cleaned)
        return test_web_reader_command(None)

    def web_reader_service(self) -> WebReaderService:
        """Dienst fuer Webleser-Anfragen dieses Profils (T71).

        Returns:
            ``WebReaderService`` mit den Einstellungen der Datei; Audit-Log
            und Tageszaehler liegen im Profilordner neben der Profildatei.

        Raises:
            UiValidationError: Die Datei enthaelt einen ungueltigen
                web_reader-Wert.
        """
        return WebReaderService(
            self.web_reader_rows(),
            self._settings_path.parent,
            self._settings_path.parent / AUDIT_DIRNAME,
        )

    # --- KI-Webleser: Stelle aus Link lesen und uebernehmen (T72) -----------

    def web_reader_ready(self) -> bool:
        """Prueft knapp, ob der KI-Webleser eine Stelle lesen darf (T72).

        Das Dialogfeld nutzt die Auskunft fuer seinen Leseknopf. Gepruft
        werden Hauptschalter und Lesbarkeit der Einstellungen; das Tageslimit
        bleibt ausser Betracht, weil eine Vorabfrage den Zaehler erhoehen
        wuerde. Der endgueltige Guard bleibt ``WebReaderService.read_page``.

        Returns:
            True, wenn der Leser eingeschaltet ist und die Datei lesbar ist.
        """
        try:
            return self.web_reader_rows().enabled
        except UiValidationError:
            return False

    def read_job_from_link(self, url: str) -> JobLinkPreview:
        """Laesst eine Stellenanzeige ueber den KI-Webleser lesen (T72).

        Die Seite liest ausschliesslich der dafuer vorgesehene Dienst; diese
        Methode prueft nur die Dublettenlage gegen die bereits gesehenen
        Stellen dieses Profils und bereitet die Vorschau vor. Es wird nichts
        gespeichert, nichts beworben und nichts analysiert. Der Anzeigentext
        bleibt unvertraut: moegliche Anweisungszeilen werden nur gewarnt.

        Args:
            url: Link aus dem Feld "Link der Stellenanzeige".

        Returns:
            Vorschau mit Feldern, Beleg, Abrufzeit und Warnungen.

        Raises:
            UiValidationError: Der Link ist keine http(s)-Adresse.
            UiError: Webleser aus, Limit erreicht, Codex nicht gefunden,
                Zeitueberschreitung, gleichzeitiger Lauf oder die Seite war
                nicht lesbar; die Meldung nennt den Beleg des Lesers.
        """
        cleaned = url.strip()
        if not is_safe_http_url(cleaned):
            raise UiValidationError(
                "Der Link ist keine gueltige Internetadresse.",
                details="Erlaubt sind http://- und https://-Adressen "
                "ohne Leerzeichen und Steuerzeichen.",
            )
        try:
            result = self.web_reader_service().read_page(cleaned)
        except LLMError as exc:
            raise UiError(exc.message, details=exc.details or None) from exc
        if not result.readable:
            evidence = result.evidence or "kein Grund vom Webleser gemeldet"
            raise UiError(
                f"Diese Seite konnte nicht gelesen werden: {evidence}",
                details="Bitte fuellen Sie die Felder der Stelle manuell aus.",
            )
        duplicate_of, duplicate_label = self._link_duplicate_for_thread(
            cleaned, result.company or "", result.title or ""
        )
        warnings: list[str] = []
        if scan_injection(result.description_excerpt or ""):
            warnings.append(KI_WEB_READER_INJECTION_NOTE)
        if duplicate_label:
            warnings.append(
                f"Warnung: gleiche Stelle schon vorhanden ({duplicate_label})."
            )
        return JobLinkPreview(
            title=result.title or "",
            company=result.company or "",
            location=result.location or "",
            description=result.description_excerpt or "",
            url=result.source_url or cleaned,
            evidence=result.evidence,
            read_at=result.read_at,
            reader=result.reader,
            reader_answer=_web_read_answer(result),
            duplicate_of=duplicate_of,
            warnings=tuple(warnings),
        )

    def _link_duplicate_for_thread(
        self, url: str, company: str, title: str
    ) -> tuple[Optional[int], str]:
        """Prueft die Dublettenlage aus einem Worker-Thread heraus (T72).

        Die Hauptverbindung des Presenters ist threadgebunden; der
        Lesevorgang laeuft im Dialog-Thread und oeffnet dafuer eine eigene,
        nur lesende Verbindung auf dieselbe Datenbankdatei.

        Args:
            url: gelesene Stellenadresse.
            company: Firma aus der Vorschau.
            title: Stellenbezeichnung aus der Vorschau.

        Returns:
            Das Ergebnis von ``_link_duplicate`` fuer diese Verbindung.
        """
        conn = sqlite3.connect(self._db_path)
        try:
            return self._link_duplicate(conn, url, company, title)
        finally:
            conn.close()

    def _link_duplicate(
        self,
        connection: sqlite3.Connection,
        url: str,
        company: str,
        title: str,
    ) -> tuple[Optional[int], str]:
        """Sucht dieselbe Stelle bei den gesehenen und im Duplikatindex (T72).

        Es gilt dieselbe Logik wie beim Crawl: erst die URL (gross/klein
        egal), dann Firma und Stelle zusammen, zuletzt der Duplikatindex
        der Anwendung ueber die normalisierte URL.

        Args:
            connection: offene Verbindung zur Datenbank dieses Profils.
            url: Stellenadresse der Vorschau.
            company: Firmenname der Vorschau (darf leer sein).
            title: Stellenbezeichnung der Vorschau (darf leer sein).

        Returns:
            Paar aus Bewerbung-id (None bei einem nur gesehenen Eintrag)
            und lesbarem Verweistext; ohne Treffer ``(None, "")``.
        """
        record = SeenJobStore(connection).find(company, title, url)
        if record is not None:
            if record.application_id is not None:
                return record.application_id, f"Bewerbung #{record.application_id}"
            return None, f"gesehener Eintrag #{record.id}"
        candidate = self._ingestion.duplicate_index.find(
            fingerprint="", external_job_id=None, url=url
        )
        if candidate is not None:
            if candidate.ref.isdigit():
                return int(candidate.ref), f"Bewerbung #{candidate.ref}"
            return None, f"bekannter Eintrag {candidate.ref}"
        return None, ""

    def adopt_job_link_preview(self, preview: JobLinkPreview) -> int:
        """Uebernimmt eine gelesene Vorschau als Stelle 'Neu gefunden' (T72).

        Es prueft zuerst erneut die Dublettenlage, nimmt die Felder ueber den
        Aufnahmepfad des Programms auf (Rohquelle, Normalisierung,
        Duplikatbefund) und legt genau eine Bewerbung an: Quelle
        'KI-Webleser', exakte URL und Abrufzeit aus der Vorschau, die
        validierte KI-Antwort zusaetzlich zur Normalisierung in der
        Rohquellen-Herkunft der Bewerbung und die KI-Notiz als erster
        Notizzeile. Es wird nichts automatisch beworben oder analysiert;
        eine Dublette fuehrt zu keiner zweiten Bewerbung.

        Args:
            preview: Vorschau aus dem Dialog, mit ggf. geaenderten Feldern.

        Returns:
            Die ID der neu angelegten Bewerbung.

        Raises:
            UiValidationError: Firma oder Stelle leer, oder der Link ist
                keine gueltige http(s)-Adresse.
            UiError: Die Stelle ist bereits vorhanden, die Aufnahme
                scheitert oder die Bewerbung wurde nicht gespeichert.
        """
        company_name = preview.company.strip()
        title = preview.title.strip()
        if not company_name or not title:
            raise UiValidationError("Firma und Stelle sind Pflichtfelder.")
        url = preview.url.strip()
        if not is_safe_http_url(url):
            raise UiValidationError(
                "Die Stellenanzeigen-URL ist ungueltig oder unsicher.",
                details="Erlaubt sind nur http://- und https://-Adressen "
                "ohne Leerzeichen und Steuerzeichen.",
            )
        _duplicate_id, duplicate_label = self._link_duplicate(
            self._conn, url, company_name, title
        )
        if duplicate_label:
            raise UiError(
                f"Diese Stelle ist bereits vorhanden: {duplicate_label}. "
                "Es wurde nichts neu angelegt."
            )
        try:
            outcome = self._ingestion.ingest_manual(
                {
                    "title": title,
                    "company": company_name,
                    "location": preview.location.strip(),
                    "url": url,
                    "job_text": preview.description,
                },
                provider=KI_WEB_READER_SOURCE,
                url=url,
                retrieved_at=preview.read_at,
            )
        except IngestionError as exc:
            raise UiError(
                f"Stelle uebernehmen: {exc}",
                details=getattr(exc, "details", "") or None,
            ) from exc
        if outcome.duplicate is not None:
            ref = outcome.duplicate.ref
            label = (
                f"Bewerbung #{ref}" if ref.isdigit() else f"bekannter Eintrag {ref}"
            )
            raise UiError(
                f"Diese Stelle ist bereits vorhanden: {label}. "
                "Es wurde nichts neu angelegt."
            )
        normalized = outcome.normalized
        job_data = normalized.to_dict()
        job_data["ki_webleser_antwort"] = dict(preview.reader_answer)
        status_id = self._status_id_or_error(FOUND_STATUS_CODE)
        company = self._get_or_create_company(normalized.company)
        application = Application(
            company_id=company.id,
            title=normalized.title,
            location=normalized.location or None,
            url=normalized.url or None,
            source=KI_WEB_READER_SOURCE,
            external_job_id=normalized.external_job_id,
            status_id=status_id,
            discovered_at=preview.read_at,
            job_text=normalized.job_text,
            job_data_json=json.dumps(job_data, ensure_ascii=False, sort_keys=True),
            notes=self._link_notes(preview),
        )
        self._apps.create(application)
        if application.id is None:
            raise UiError("Bewerbung wurde nicht gespeichert.")
        self._history.record(
            application_id=application.id,
            old_status_id=None,
            new_status_id=status_id,
            note=f"Stelle aus Link uebernommen (Beleg: {preview.evidence})",
        )
        seen_at = preview.read_at.isoformat()
        self._seen.upsert(
            company_name=normalized.company,
            title=normalized.title,
            location=normalized.location or None,
            url=normalized.url or None,
            source=KI_WEB_READER_SOURCE,
            disposition=SEEN_DISPOSITION_FOUND,
            first_seen=seen_at,
            last_seen=seen_at,
            application_id=application.id,
        )
        self._seed_duplicate_index()
        return application.id

    @staticmethod
    def _link_notes(preview: JobLinkPreview) -> Optional[str]:
        """Notiztext fuer eine uebernommene Vorschau (T72, T73).

        Args:
            preview: Vorschau mit moeglicher eigener Notiz des Nutzers.

        Returns:
            Die KI-Kennzeichnung, mit eigener Notiz in der zweiten Zeile.
        """
        own = preview.notes.strip()
        marker = preview.source_note.strip() or KI_WEB_READER_NOTE
        if not own:
            return marker
        return f"{marker}\n{own}"

    # --- KI-Webleser: Portalsuche in der Linkliste (T73) ---------------------

    def portal_search_suggestions(
        self, profile_id: int
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Liefert Suchbegriffe und Orte eines Suchprofils als Vorschlag (T73).

        Args:
            profile_id: ID des Suchprofils aus der Auswahl.

        Returns:
            Begriffe aus allen Begriffsgruppen und Orte; leer bei unbekanntem
            Profil. Die Vorschlaege sind uebernehmbar, nicht verpflichtend.
        """
        profile = self.get_search_profile(profile_id)
        if profile is None:
            return (), ()
        terms = [
            term.strip()
            for group in profile.term_groups
            for term in group.terms
            if term.strip()
        ]
        locations = [loc.strip() for loc in profile.locations if loc.strip()]
        return tuple(terms), tuple(locations)

    def portal_search_state(self) -> PortalSearchState:
        """Prueft knapp, ob eine KI-Portalsuche heute starten darf (T73).

        Geprueft werden Hauptschalter, Lesbarkeit der Einstellungen und der
        eigene Tageszaehler des Suchens. Eine Vorabfrage erhoeht den Zaehler
        nicht; der endgueltige Guard bleibt ``WebReaderService.search_portal``.

        Returns:
            Auskunft mit Bereitschaft, Grund, genutzten und erlaubten Suchen.
        """
        try:
            settings = self.web_reader_rows()
        except UiValidationError as exc:
            return PortalSearchState(
                ready=False, reason=str(exc), used=0, limit=0
            )
        if not settings.enabled:
            return PortalSearchState(
                ready=False,
                reason="Der KI-Webleser ist in den Einstellungen ausgeschaltet.",
                used=0,
                limit=settings.search_daily_limit,
            )
        try:
            service = self.web_reader_service()
        except UiValidationError as exc:
            return PortalSearchState(
                ready=False, reason=str(exc), used=0, limit=settings.search_daily_limit
            )
        used = service.search_calls_today()
        limit = service.search_daily_limit
        if used >= limit:
            return PortalSearchState(
                ready=False,
                reason=(
                    f"Das Suchlimit von {limit} Suchen pro Tag ist heute "
                    f"schon erreicht ({used} gesucht)."
                ),
                used=used,
                limit=limit,
            )
        return PortalSearchState(ready=True, reason="", used=used, limit=limit)

    def search_portal_source(
        self,
        source_id: int,
        terms_text: str,
        location_text: str = "",
    ) -> PortalSearchOutcome:
        """Laesst die KI ein Portal der Linkliste absuchen (T73).

        Diese Methode legt nichts an: sie bereitet je Fund eine Vorschau im
        Format der Linkuebernahme (T72) vor, prueft die Dublettenlage und
        warnt vor moeglichen Anweisungszeilen im Fundtext. Adressen ausserhalb
        des Portals verwirft schon der Webleser; die Zahl der Verwuerfe bleibt
        sichtbar. Die Uebernahme bleibt ein ausdruecklicher Knopf je Fund.
        Der Suchdialog ruft die Methode in einem Hintergrundthread auf; Quelle,
        Adresse und Dublettenlage werden deshalb ueber eigene Verbindungen
        gelesen, nie ueber die threadgebundene Hauptverbindung.

        Args:
            source_id: ID der manuellen Quelle aus der Linkliste.
            terms_text: Suchbegriffe, einer pro Zeile (hochstens fuenf).
            location_text: gewuenschter Ort oder leer.

        Returns:
            Ergebnis mit Funden, Verworfenem und Beleg des Lesers.

        Raises:
            UiValidationError: Quelle unbekannt, ohne oeffnbare Adresse oder
                es fehlt mindestens ein Suchbegriff.
            UiError: Webleser aus, Suchlimit erreicht, Codex nicht gefunden,
                Zeitueberschreitung, gleichzeitiger Lauf oder die Suche kam
                nicht gueltig zurueck; die Meldung nennt den Beleg des Lesers.
        """
        terms = [term.strip() for term in terms_text.splitlines() if term.strip()]
        if not terms:
            raise UiValidationError(
                "Mindestens ein Suchbegriff ist noetig.",
                details="Bitte einen Begriff pro Zeile eingeben.",
            )
        if len(terms) > MAX_SEARCH_TERMS:
            raise UiValidationError(
                "Zu viele Suchbegriffe.",
                details=(
                    f"erlaubt sind {MAX_SEARCH_TERMS}; weitere Begriffe "
                    "bitte in einer zweiten Suche verwenden."
                ),
            )
        # Der Suchdialog ruft diese Methode in einem Hintergrundthread auf.
        # Die Hauptverbindung des Presenters ist threadgebunden, deshalb
        # oeffnet die Suche - wie der Crawl-Lauf (T35) - eine eigene
        # Verbindung und liest Quelle und Adresse in genau diesem Thread.
        search_conn = sqlite3.connect(self._db_path)
        try:
            search_conn.execute("PRAGMA foreign_keys=ON")
            search_conn.execute("PRAGMA busy_timeout=5000")
            source = self._source_or_error(
                source_id, store=JobSourceStore(search_conn)
            )
            portal_url = self._link_for_source_row(source, terms[0]) or ""
        finally:
            search_conn.close()
        if not portal_url:
            raise UiValidationError(
                "Diese Quelle hat keine oeffnbare Internetadresse.",
                details="Bitte die Quelle in der Linkliste berichtigen.",
            )
        try:
            service = self.web_reader_service()
            result = service.search_portal(
                WebSearchRequest(
                    portal_name=source.name,
                    portal_url=portal_url,
                    search_terms=tuple(terms),
                    location=location_text.strip() or None,
                )
            )
        except LLMError as exc:
            raise UiError(exc.message, details=exc.details or None) from exc
        hits = tuple(self._portal_search_hit(hit, result) for hit in result.hits)
        return PortalSearchOutcome(
            portal_name=source.name,
            portal_url=portal_url,
            hits=hits,
            discarded=result.discarded,
            evidence=result.evidence,
        )

    def _portal_search_hit(
        self, hit: WebSearchHit, result: WebSearchResult
    ) -> PortalSearchHit:
        """Bereitet einen KI-Fund als Vorschau mit Pruefhinweisen vor (T73).

        Args:
            hit: Fund des validierten Suchergebnisses.
            result: Ergebnis der Suche mit Abrufzeit, Portal und Leser.

        Returns:
            Vorschau mit Dublettenhinweis und Warnungen, ohne sie zu speichern.
        """
        duplicate_of, duplicate_label = self._link_duplicate_for_thread(
            hit.url, hit.company or "", hit.title
        )
        warnings: list[str] = []
        if scan_injection(f"{hit.title}\n{hit.snippet or ''}"):
            warnings.append(KI_WEB_READER_INJECTION_NOTE)
        if duplicate_label:
            warnings.append(
                f"Warnung: gleiche Stelle schon vorhanden ({duplicate_label})."
            )
        preview = JobLinkPreview(
            title=hit.title,
            company=hit.company or "",
            location=hit.location or "",
            description=hit.snippet or "",
            url=hit.url,
            evidence=result.evidence,
            read_at=result.read_at,
            reader=result.reader,
            reader_answer={
                "title": hit.title,
                "company": hit.company or "",
                "location": hit.location or "",
                "url": hit.url,
                "snippet": hit.snippet or "",
                "portal_url": result.portal_url,
                "evidence": result.evidence,
            },
            duplicate_of=duplicate_of,
            warnings=tuple(warnings),
            source_note=KI_WEB_SEARCH_NOTE,
        )
        return PortalSearchHit(preview=preview, duplicate_label=duplicate_label)

    def crawl_summary_rows(
        self, report: CrawlRunReport
    ) -> list[tuple[str, str, int, int, str]]:
        """Baut die Crawl-Ergebnistabelle pro Quelle (T33).

        Jede Quelle erhaelt genau eine Zeile, damit ein uebersprungenen
        Lauf sichtbar bleibt und nicht fehlt.

        Args:
            report: Bericht eines abgeschlossenen Crawl-Laufs.

        Returns:
            Zeilen ``(quelle, status, gefunden, neu, grund)`` in
            Quellenreihenfolge. Status ist 'ok', 'übersprungen' oder
            'abgebrochen'; der Grund ist die Skip-Begruendung, sonst die
            erste Lauf-Warnung, sonst leer.
        """
        labels = {
            SourceStatus.OK: "ok",
            SourceStatus.SKIPPED: "übersprungen",
            SourceStatus.ABORTED: "abgebrochen",
        }
        rows: list[tuple[str, str, int, int, str]] = []
        for source_report in report.reports:
            grund = source_report.skip_reason or (
                source_report.warnings[0] if source_report.warnings else ""
            )
            rows.append(
                (
                    source_report.source_name,
                    labels[source_report.status],
                    len(source_report.jobs),
                    source_report.new_count,
                    grund,
                )
            )
        return rows

    def crawl_summary_counts(self, report: CrawlRunReport) -> tuple[int, int]:
        """Zaehlt Quellen mit erfolgreichem Lauf und uebersprungene Quellen.

        Args:
            report: Bericht eines abgeschlossenen Crawl-Laufs.

        Returns:
            ``(quellen_ok, quellen_uebersprungen)``; abgebrochene Laeufe
            zaehlen in keine der beiden Gruppen.
        """
        ok = sum(1 for r in report.reports if r.status is SourceStatus.OK)
        skipped = sum(1 for r in report.reports if r.status is SourceStatus.SKIPPED)
        return ok, skipped

    def crawl_foreign_notice(self, report: CrawlRunReport) -> str:
        """Formuliert den Hinweis auf ausgeblendete Auslandsstellen (T34).

        Der Laenderfilter verwirft Stellen ausserhalb der erlaubten Laender,
        bevor sie in der Ergebnisliste erscheinen. Ohne diesen Hinweis waere
        der Wegfall fuer den Nutzer nicht nachvollziehbar.

        Args:
            report: Bericht eines abgeschlossenen Crawl-Laufs.

        Returns:
            Text '<n> Auslandsstelle(n) ausgeblendet' ab n > 0, sonst leer.
        """
        foreign = report.foreign_total
        if foreign <= 0:
            return ""
        if foreign == 1:
            return "1 Auslandsstelle ausgeblendet"
        return f"{foreign} Auslandsstellen ausgeblendet"

    def crawl_guidance(
        self, report: CrawlRunReport, sources: Sequence[JobSource]
    ) -> list[str]:
        """Liefert die handlungsfaehigen Hinweise zu einem Crawl-Lauf (T52).

        Die reine Logik liegt in ``jobcockpit.ui.crawl_feedback``; diese
        Methode ist die Presenter-Grenze fuer das UI.

        Args:
            report: Bericht des abgeschlossenen oder leeren Crawl-Laufs.
            sources: Alle Quellen der Liste, nicht nur die crawlbaren.

        Returns:
            Hinweise in Reihenfolge der Regeln; leer bei normalem Erfolg.
        """
        return crawl_guidance(report, sources)

    def crawl_preflight_guidance(self) -> list[str]:
        """Prueft vor dem Crawl-Start, was dem Lauf im Weg steht (T52).

        Ein Klick ohne crawlbare Quelle darf keinen leeren Lauf starten. Der
        leere Bericht steht fuer "noch nicht gelaufen"; die Hinweise erklaeren
        Katalog-Import und Freigabe.

        Returns:
            Hinweise aus ``crawl_guidance`` fuer alle vorhandenen Quellen.
        """
        return crawl_guidance(CrawlRunReport(), self.list_sources())

    def crawl_result_notice(
        self,
        report: CrawlRunReport,
        adoption: Optional[AdoptionOutcome],
        guidance: Sequence[str],
    ) -> list[str]:
        """Baut die mehrzeilige Ergebnis-Zusammenfassung fuer das UI (T52).

        Args:
            report: Bericht des abgeschlossenen Crawl-Laufs.
            adoption: Uebernahme-Bilanz oder None.
            guidance: Hinweise aus ``crawl_guidance``.

        Returns:
            Zeilen fuer den Hinweisbereich des Crawl-Laufs.
        """
        return crawl_result_notice(report, adoption, guidance)

    # ------------------------------------------------------------------
    # Aktivitaets-Log: wann ist was passiert (nur lesend)
    # ------------------------------------------------------------------

    def activity_entries(self, limit: int = 100) -> list[ActivityEntry]:
        """Liefert die neuesten Cockpit-Aktivitaeten ueber alle Nachweise.

        Zusammengefuehrte Quellen sind die Status-Historie, die Quellenlaeufe
        (``search_runs``) und die LLM-Nachweise. Es wird nichts geschrieben
        und nichts erfunden: jede Zeile stammt aus einer bestehenden
        Nachweistabelle.

        Args:
            limit: Maximale Anzahl Eintraege, neueste zuerst.

        Returns:
            Aktivitaetseintraege absteigend nach Zeitstempel.

        Raises:
            UiValidationError: ``limit`` ist kleiner als 1.
            RepositoryError: Die Datenbankantwort ist fehlerhaft.
        """
        if limit < 1:
            raise UiValidationError(
                "Die Anzahl der Aktivitaetseintraege muss mindestens 1 sein."
            )
        return self._activity.list_activity(limit=limit)

    # ------------------------------------------------------------------
    # Kandidatenprofil-Editor (T08, PHASE2.md: 'Editor in der UI')
    # ------------------------------------------------------------------

    @property
    def candidate_profile_path(self) -> Path:
        """Pfad des lokalen Kandidatenprofils neben der Datenbankdatei."""
        return self._profile_path

    def candidate_profile_json(self) -> str:
        """Liefert den Profiltext fuer den Editor oder eine leere Vorlage.

        Args:
            (keine)

        Returns:
            JSON-Text der Profildatei; fehlt die Datei, eine gueltige
            Leer-Vorlage mit allen erlaubten Schluesseln.

        Raises:
            UiValidationError: Die Datei existiert, ist aber ungueltig; die
                Meldung nennt Grund und Pfad.
        """
        if not self._profile_path.exists():
            template = CandidateProfile().to_dict()
            return json.dumps(template, ensure_ascii=False, indent=2)
        try:
            raw = self._profile_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise UiValidationError(
                "Kandidatenprofil konnte nicht gelesen werden.",
                details=f"{self._profile_path} ({exc.strerror or exc})",
            ) from exc
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise UiValidationError(
                "Kandidatenprofil ist kein gueltiges JSON.",
                details=(
                    f"{self._profile_path} Zeile {exc.lineno}, "
                    f"Spalte {exc.colno}"
                ),
            ) from exc
        if not isinstance(payload, dict):
            raise UiValidationError(
                "Kandidatenprofil muss ein JSON-Objekt sein.",
                details=f"{self._profile_path}; gefunden {type(payload).__name__}",
            )
        self._validate_profile_payload(payload)
        return raw

    def save_candidate_profile_json(self, text: str) -> Path:
        """Validiert und speichert den Profiltext des Editors.

        Unbekannte Schluessel, kaputtes JSON und fachlich ungueltige Felder
        werden mit handlungsfaehiger Meldung abgelehnt; geschrieben wird nur
        das validierte Profil nach ``candidate_profile_path``.

        Args:
            text: JSON-Text aus dem Editor.

        Returns:
            Der Pfad der geschriebenen Profildatei.

        Raises:
            UiValidationError: JSON ungueltig, unbekannter Schluessel oder
                fachlich ungueltiges Profil.
        """
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise UiValidationError(
                "Kandidatenprofil ist kein gueltiges JSON.",
                details=f"Zeile {exc.lineno}, Spalte {exc.colno}",
            ) from exc
        if not isinstance(payload, dict):
            raise UiValidationError(
                "Kandidatenprofil muss ein JSON-Objekt sein.",
                details=f"gefunden {type(payload).__name__}",
            )
        self._validate_profile_payload(payload)
        try:
            profile = CandidateProfile.from_dict(payload)
        except (ValueError, TypeError) as exc:
            raise UiValidationError(
                "Kandidatenprofil ist fachlich ungueltig.", details=str(exc)
            ) from exc
        try:
            return save_candidate_profile(profile, self._profile_path)
        except ProfileConfigError as exc:
            raise self._validation_error(exc, "Kandidatenprofil konnte nicht gespeichert werden.") from exc

    def _validate_profile_payload(self, payload: Mapping[str, object]) -> None:
        """Lehnt unbekannte Top-Level-Schluessel des Profils ab.

        Args:
            payload: Gelesenes Profil-Objekt.

        Raises:
            UiValidationError: Bei mindestens einem unbekannten Schluessel.
        """
        unknown = sorted(set(payload) - KNOWN_PROFILE_KEYS)
        if unknown:
            raise UiValidationError(
                "Kandidatenprofil enthaelt unbekannte Schluessel.",
                details=", ".join(unknown),
            )

    # ------------------------------------------------------------------
    # Interne Helfer
    # ------------------------------------------------------------------

    @staticmethod
    def _validation_error(exc: Exception, message: str) -> UiValidationError:
        """Baut aus Fach- oder Speicherfehlern eine UI-Meldung mit Details."""
        details: Optional[str] = None
        if isinstance(exc, IngestionError):
            details = exc.message
            if exc.details:
                details = f"{exc.message} ({exc.details})"
        else:
            details = str(exc) or None
        return UiValidationError(message, details=details)

    def _source_or_error(
        self, source_id: int, *, store: Optional[JobSourceStore] = None
    ) -> JobSource:
        """Holt die Quelle oder wirft eine verstaendliche UI-Meldung.

        Args:
            source_id: ID der Quelle.
            store: Optionaler Store einer eigenen Verbindung; Crawl-Laeufe im
                Hintergrundthread muessen ihn mitgeben, weil die
                Hauptverbindung threadgebunden ist.
        """
        try:
            return (store if store is not None else self._source_store).get(source_id)
        except EntityNotFoundError as exc:
            raise self._missing_source_error(source_id) from exc

    @staticmethod
    def _missing_source_error(source_id: int) -> UiValidationError:
        """Einheitliche UI-Meldung fuer eine unbekannte Quellen-ID."""
        return UiValidationError(
            f"Quelle mit ID {source_id} wurde nicht gefunden.",
            details="Bitte die Quellenliste zuerst aktualisieren.",
        )

    def _load_profile_fit_provider(self) -> tuple[Optional[LLMProviderProtocol], bool]:
        """Baut den Provider der Eignungsanalyse aus der Profildatei (T50).

        Der Provider entsteht nur, wenn ``llm.enabled`` an ist UND derselbe
        Abschnitt die Eignungsanalyse ausdruecklich freigibt. Ein ungueltiger
        Abschnitt wird als Warnung gemerkt, weil ein stiller Rueckfall auf
        'kein LLM' einen Konfigurationsfehler verstecken wuerde.

        Returns:
            (Provider oder None, Freigabe durch das Profil). Die Freigabe ist
            nur True, wenn der Nutzer die Funktion in seiner Profildatei
            eingeschaltet hat; nur dann greift das Datenschutz-Gate.
        """
        provider: Optional[LLMProviderProtocol] = None
        try:
            settings: ProfileLlmSettings = load_profile_llm_settings(
                self._settings_path
            )
            if settings.is_feature_enabled(FIT_ANALYSIS_FLAG):
                provider = build_llm_provider(settings, FIT_ANALYSIS_TASK)
        except LlmSettingsError as exc:
            details = "" if exc.details is None else f" ({exc.details})"
            self._llm_setup_warnings.append(
                f"Eignungsanalyse ohne LLM: llm-Abschnitt ungueltig: "
                f"{exc.message}{details}"
            )
            return None, False
        return provider, provider is not None

    def _build_fit_privacy_gate(self) -> PrivacyGate:
        """Erzeugt das Datenschutz-Gate der Eignungsanalyse (T50).

        Das Gate erzwingt die Allow-Liste der Aufgabe, lehnt grundsaetzlich
        verbotene Felder ab und schreibt jede freigegebene Sendung in das
        Audit-Verzeichnis neben der Profildatei. Es wird nur gebaut, wenn die
        Freigabe aus der Profildatei kommt; ein im Test injizierter Provider
        laeuft ohne Gate, weil dort keine Profildatei im Spiel ist.

        Returns:
            aktiviertes Gate mit registrierter ``FIT_ANALYSIS_POLICY``.
        """
        gate = PrivacyGate(audit_dir=self._settings_path.parent / AUDIT_DIRNAME)
        gate.register_policy(FIT_ANALYSIS_POLICY)
        gate.set_feature_enabled(FIT_ANALYSIS_TASK, True)
        return gate

    def _ledger_from_profile(self) -> EvidenceLedger:
        """Liest die Kandidatennachweise aus der Personalkonfiguration (T50).

        Eine defekte Profildatei darf den UI-Start nicht verhindern; die
        Bruecke liefert dann einen leeren Ledger und eine sichtbare Warnung,
        damit ein LLM-Befund nicht ohne Beleg dasteht.

        Returns:
            Ledger mit den freigegebenen Profilangaben, sonst leer.
        """
        try:
            return ledger_from_profile(self._candidate_profile_or_none()[0])
        except EvidenceError as exc:
            details = "" if exc.details is None else f" ({exc.details})"
            self._llm_setup_warnings.append(
                f"Nachweise aus der Personalkonfiguration ungueltig: "
                f"{exc.message}{details}"
            )
            return EvidenceLedger()

    def _analyze_fit(
        self, app: Application, normalized: NormalizedJob, company_name: str
    ) -> tuple[Optional[FitAnalysisResponse], list[str]]:
        """Fragt die Eignungsanalyse ab und degradiert sichtbar bei Fehlern.

        Ohne konfigurierten Provider oder ohne gespeicherten Anzeigentext
        wird die Analyse still uebersprungen (Kern laeuft ohne LLM). Bei
        Provider- oder Nachweisfehlern bleibt das Pack moeglich; der Fehler
        erscheint als Warnung, und der fehlgeschlagene Lauf wird in
        llm_runs protokolliert.

        Args:
            app: Bewerbung (fuer den llm_runs-Bewerbungsbezug).
            normalized: Normalisierte Anzeigendaten als Analysegrundlage.
            company_name: Firmenname fuer die Anfrage.

        Returns:
            (validierte Analyse oder None, zusaetzliche Warnungen).
        """
        warnings = list(self._llm_setup_warnings)
        if self._fit_provider is None:
            return None, warnings
        job_text = normalized.job_text
        if job_text is None or not job_text.strip():
            return None, warnings + [
                "Eignungsanalyse uebersprungen: kein Anzeigentext gespeichert."
            ]
        gateway = FitAnalysisGateway(
            provider=self._fit_provider,
            run_recorder=_ApplicationRunRecorder(self._llm_runs, app.id),
            privacy_gate=self._fit_privacy_gate,
        )
        request = FitAnalysisRequest(
            job_title=normalized.title,
            company_name=company_name,
            job_text=job_text,
            evidence=self._evidence_ledger.approved_entries(),
        )
        try:
            response = gateway.analyze_fit(request)
        except LLMError as exc:
            message = exc.message if exc.details is None else (
                f"{exc.message} ({exc.details})"
            )
            return None, [f"Eignungsanalyse fehlgeschlagen: {message}"]
        return response, []

    def _app_or_error(self, application_id: int) -> Application:
        """Holt die Bewerbung oder wirft eine verstaendliche UI-Meldung."""
        try:
            return self._apps.get(application_id)
        except EntityNotFoundError as exc:
            raise UiValidationError(
                f"Bewerbung mit ID {application_id} wurde nicht gefunden.",
                details="Bitte die Liste zuerst aktualisieren.",
            ) from exc

    def _status_or_error(self, status_code: str) -> Status:
        """Holt den Status oder wirft eine verstaendliche UI-Meldung."""
        try:
            return self._statuses.get_by_code(status_code)
        except EntityNotFoundError as exc:
            known = ", ".join(s.code for s in self._statuses.list())
            raise UiValidationError(
                f"Unbekannter Status: {status_code}",
                details=f"Erlaubt sind: {known}",
            ) from exc

    @staticmethod
    def _require_status_id(status: Status) -> int:
        """Liefert die ID eines geladenen Referenzstatus als nicht-optionalen Wert.

        Das Domainmodell erlaubt `id=None` vor dem ersten Speichern; die
        Status-Tabelle ist aber Referenzdatenbestand, und die Historie sowie
        `applications.status_id` verlangen eine echte ID. Eine Zeile ohne ID
        ist ein Datenfehler, der hier offen gemeldet wird, statt als None in
        Persistenz oder Historie weitergereicht zu werden.

        Args:
            status: Aus dem Status-Store gelesener Referenzstatus.

        Returns:
            Die ID des Status.

        Raises:
            UiError: Der Status besitzt keine ID (beschadigter Referenzbestand).
        """
        if status.id is None:
            raise UiError(
                "Status hat keine gueltige ID in der Datenbank.",
                details=f"Betroffener Statuscode: {status.code or '(leer)'}",
            )
        return status.id

    def _status_id_or_error(self, status_code: str) -> int:
        """Liefert die ID eines Statuscodes (Kurzform der beiden Guard-Helfer).

        Args:
            status_code: Gewuenschter Statuscode, z. B. NEW.

        Returns:
            Die ID des zugehoerigen Status.

        Raises:
            UiValidationError: Statuscode existiert nicht.
            UiError: Status existiert, hat aber keine ID.
        """
        return self._require_status_id(self._status_or_error(status_code))

    def _get_or_create_company(self, name: str) -> Company:
        """Findet die Firma beim Namen oder legt sie an (race-sicher)."""
        try:
            return self._companies.get_by_name(name)
        except EntityNotFoundError:
            pass
        company = Company(name=name)
        try:
            self._companies.create(company)
        except DuplicateEntityError:
            # Parallel angelegte Firma (UNIQUE): erneut lesen statt verlieren.
            return self._companies.get_by_name(name)
        return company

    def _seed_duplicate_index(self) -> None:
        """Bekommt den Duplikatindex mit bereits gespeicherten Bewerbungen.

        Nur Eintraege mit echtem Rohquellen-Fingerprint (64 Hex-Zeichen)
        werden indexiert: Der Duplikatindex vergleicht auch leere Werte,
        und manuelle Erfassungen ohne Rohquelle sollen keine
        Scheintreffer ausloesen.
        """
        for app in self._apps.list():
            fingerprint = self._stored_fingerprint(app)
            if not fingerprint:
                continue
            self._ingestion.duplicate_index.register(
                ref=str(app.id),
                fingerprint=fingerprint,
                external_job_id=app.external_job_id,
                url=app.url,
            )

    def _stored_fingerprint(self, app: Application) -> str:
        """Liefert den persistierten Rohquellen-Fingerprint oder ''."""
        if not app.job_data_json:
            return ""
        try:
            data = json.loads(app.job_data_json)
        except json.JSONDecodeError:
            return ""
        fingerprint = str(data.get("fingerprint") or "")
        return fingerprint if len(fingerprint) == 64 else ""

    def _company_name_for(self, app: Application) -> str:
        """Liefert den Firmennamen einer Bewerbung oder einen Platzhalter.

        Args:
            app: Bewerbung mit moeglichem company_id-Bezug.

        Returns:
            Firmenname; 'Unbekannte Firma', wenn kein Unternehmen referenziert
            ist oder die Referenz ins Leere zeigt.
        """
        if app.company_id is None:
            return "Unbekannte Firma"
        try:
            return self._companies.get(app.company_id).name
        except EntityNotFoundError:
            return "Unbekannte Firma"

    @staticmethod
    def _to_detail_view(detail: JobDetail) -> JobDetailView:
        """Uebertraegt ein gespeichertes Stellendetail auf die UI-Sicht.

        Args:
            detail: Detail aus dem ``job_details``-Store.

        Returns:
            ``JobDetailView`` mit ``found=True``.
        """
        return JobDetailView(
            application_id=detail.application_id,
            found=True,
            description=detail.description,
            requirements=detail.requirements,
            gaps=detail.gaps,
            tasks=detail.tasks,
            contact=detail.contact,
            deadline=detail.deadline,
            route=detail.route,
            source_kind=detail.source_kind.value,
            warnings=detail.warnings,
            updated_at=detail.updated_at,
        )

    def _candidate_profile_or_none(self) -> tuple[CandidateProfile | None, str]:
        """Liest die gitigierte Personalkonfiguration neben der Datenbank.

        Returns:
            (Profil oder None, Hinweis). Vor der ersten Befuellung ist der
            Hinweis 'keine Personalkonfiguration'; eine defekte Datei wird
            mit Meldung gemeldet statt still ignoriert.
        """
        if not self._profile_path.exists():
            return None, f"keine Personalkonfiguration: {self._profile_path}"
        try:
            return load_candidate_profile(self._profile_path), ""
        except ProfileConfigError as exc:
            return None, f"Personalkonfiguration ungueltig: {exc.message}"

    def _detail_for_pack(self, app: Application) -> tuple[JobDetail | None, list[str]]:
        """Liefert das Stellendetail fuer job.json und checkliste.md.

        Ein bereits gespeichertes Detail wird direkt uebernommen; fehlt es,
        wird es aus dem gespeicherten Anzeigentext deterministisch aufgebaut und
        gespeichert. Ohne Anzeigentext bleibt es leer, damit der Ordner
        trotzdem entsteht und die Luecke sichtbar bleibt.

        Args:
            app: Bewerbung, deren Detail in den Pack gehoert.

        Returns:
            (Detail oder None, zusaetzliche Warnungen des Presenters).
        """
        if app.id is None:
            return None, ["Bewerbung ohne ID; Stellendetail nicht moeglich"]
        stored = self._details.find(app.id)
        if stored is not None:
            return stored, []
        if not (app.job_text or "").strip():
            return None, ["kein Anzeigentext gespeichert; Stellendetail fehlt"]
        try:
            fresh = extract_job_detail(
                app.id,
                job_text=app.job_text or "",
                url=app.url or "",
                deadline=app.deadline.date().isoformat()
                if app.deadline is not None
                else "",
                profile=self._candidate_profile_or_none()[0],
            )
        except ValueError as exc:
            return None, [f"Stellendetail konnte nicht aufgebaut werden: {exc}"]
        self._details.upsert(fresh)
        return fresh, []

    def _form_fields_for_pack(self) -> FormFields | None:
        """Liest die Personalkonfiguration fuer ``felder.json``.

        Returns:
            Die gelesenen Felder; None, wenn die Datei fehlt oder ungueltig
            ist. Der Pack-Service vermerkt beides als sichtbare Warnung in
            ``checkliste.md``-Naehe, erfunden wird nichts.
        """
        if not self._form_fields_path.exists():
            return None
        try:
            return load_form_fields(self._form_fields_path)
        except FormFieldsError:
            # Der Pack-Service meldet 'keine Personalkonfiguration geladen';
            # eine defekte Datei waere hier dasselbe Ergebnis mit derselben
            # Warnung, deshalb wird der Grund nicht doppelt getragen.
            return None

    def _load_form_fields_or_template(self) -> tuple[FormFields, list[str]]:
        """Liest die Personalkonfiguration oder liefert eine Leer-Vorlage.

        Returns:
            (Felder, Hinweise). Eine fehlende Datei ist der Normalfall vor
            der ersten Befuellung und liefert die Vorlage ohne Hinweis; eine
            ungueltige Datei wird namentlich gemeldet.
        """
        if not self._form_fields_path.exists():
            return template_form_fields(), []
        try:
            return load_form_fields(self._form_fields_path), []
        except FormFieldsError as exc:
            return (
                template_form_fields(),
                [f"Personalkonfiguration ungueltig: {exc.message}"],
            )

    def _normalized_for_pack(
        self, app: Application, company_name: str
    ) -> tuple[NormalizedJob, list[str]]:
        """Rekonstruiert das NormalizedJob fuer den Bewerbungsordner.

        Returns:
            (normalisiertes Jobobjekt, zusaetzliche Warnungen des Presenters).
        """
        warnings: list[str] = []
        fingerprint = self._stored_fingerprint(app)
        if not fingerprint:
            fingerprint = self._fallback_fingerprint(app)
            warnings.append(
                "Fingerprint wurde aus den gespeicherten Felldaten berechnet "
                "(keine Rohquelle in der Datenbank)."
            )
        normalized = NormalizedJob(
            title=app.title,
            company=company_name,
            location=app.location,
            url=app.url or "",
            normalized_url=normalize_url(app.url or ""),
            external_job_id=app.external_job_id,
            deadline=app.deadline,
            job_text=app.job_text,
            source_name=app.source or "Unbekannt",
            retrieved_at=app.discovered_at or datetime.now(timezone.utc),
            fingerprint=fingerprint,
        )
        return normalized, warnings

    @staticmethod
    def _fallback_fingerprint(app: Application) -> str:
        """Deterministischer SHA-256 ueber die gespeicherten Fachfelder."""
        payload = {
            key: value
            for key, value in app.to_dict().items()
            if key not in {"id", "created_at", "updated_at"}
        }
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    # ------------------------------------------------------------------
    # Kalender (T14/T16): Termine, Vorschlaege, ICS-Export
    # ------------------------------------------------------------------

    def upcoming_events(self, *, days: int = 30) -> list[CalendarEvent]:
        """Termine der naechsten ``days`` Tage fuer die Startseite.

        Args:
            days: Anzahl Tage ab heute.

        Returns:
            Termine sortiert nach Beginn; uebernommene, aber noch
            unbestaetigte Mail-Termine sind enthalten.
        """
        return self._calendar.agenda(date.today(), days=days)

    def events_between(
        self, range_start: datetime, range_end: datetime
    ) -> list[CalendarEvent]:
        """Termine, die den Bereich ``[start, end)`` ueberlappen.

        Args:
            range_start: Bereichsbeginn als naive Berliner Wandzeit.
            range_end: Bereichsende als naive Berliner Wandzeit.

        Returns:
            Die ueberlappenden Termine sortiert nach Beginn.
        """
        return self._events.list_in_range(range_start, range_end)

    def calendar_suggestions(self) -> list[EventSuggestion]:
        """Terminvorschlaege aus noch offenen Mail-Rueckmeldungen.

        Returns:
            Vorschlaege, die noch nicht als Termin uebernommen oder
            verworfen wurden; uebernommen wird erst nach Bestaetigung.
        """
        return self._calendar.suggestions()

    def create_event(
        self,
        *,
        title: str,
        start_local: datetime,
        end_local: datetime,
        location: str = "",
        note: str = "",
    ) -> CalendarEvent:
        """Legt einen manuellen Termin an.

        Args:
            title: Terminname (nicht leer).
            start_local: Beginn als naive Berliner Wandzeit.
            end_local: Ende als naive Berliner Wandzeit.
            location: Ort oder leer.
            note: Notiz oder leer.

        Returns:
            Der gespeicherte Termin.

        Raises:
            CalendarError: Bei ungueltigen Angaben (z. B. Ende vor Start).
        """
        return self._calendar.create_event(
            title=title,
            start_local=start_local,
            end_local=end_local,
            location=location,
            note=note,
        )

    def update_event(self, event: CalendarEvent) -> CalendarEvent:
        """Aendert einen bestehenden Termin.

        Args:
            event: Termin mit Zielwerten (``id`` muss existieren).

        Returns:
            Der gespeicherte Termin.

        Raises:
            CalendarError: Bei ungueltigen Angaben oder unbekannter ID.
        """
        return self._calendar.update_event(event)

    def delete_event(self, event_id: int) -> None:
        """Loescht einen Termin.

        Args:
            event_id: Primerschluessel des Termins.

        Raises:
            CalendarError: Wenn kein Termin mit dieser ID existiert.
        """
        self._calendar.delete_event(event_id)

    def event_conflicts(self, event_id: int) -> list[CalendarEvent]:
        """Termine, die sich mit dem gegebenen Termin ueberschneiden.

        Args:
            event_id: Primerschluessel des Termins.

        Returns:
            Die ueberlappenden anderen Termine.

        Raises:
            CalendarError: Wenn kein Termin mit dieser ID existiert.
        """
        return self._calendar.conflicts_for(event_id)

    def adopt_suggestion(
        self,
        suggestion: EventSuggestion,
        *,
        start_local: Optional[datetime] = None,
        end_local: Optional[datetime] = None,
        title: Optional[str] = None,
        location: Optional[str] = None,
        note: Optional[str] = None,
    ) -> CalendarEvent:
        """Uebernimmt einen Mail-Terminvorschlag als bestaetigten Termin.

        Der Aufruf erfolgt erst nach ausdruecklicher Bestaetigung im
        Editor; unvollstaendige Vorschlaege werden mit korrigierten
        Zeiten uebernommen. Vom Nutzer im Editor geaenderte Titel, Ort
        und Notiz werden weitergegeben und gespeichert (T46). Es wird
        nichts versendet.

        Args:
            suggestion: Der Vorschlag aus dem Kalenderdienst.
            start_local: Bestaetigter Beginn oder None fuer den Vorschlag.
            end_local: Bestaetigtes Ende oder None fuer den Vorschlag.
            title: Bearbeiteter Titel oder None fuer den Vorschlag.
            location: Bearbeiteter Ort oder None fuer den Vorschlag.
            note: Eigene Notiz oder None fuer den Herkunftsnachweis.

        Returns:
            Der angelegte Termin.

        Raises:
            CalendarError: Wenn der Vorschlag unvollstaendig bleibt oder
              die Zeiten ungueltig sind.
        """
        return self._calendar.adopt_suggestion(
            suggestion,
            start_local=start_local,
            end_local=end_local,
            title=title,
            location=location,
            note=note,
        )

    def export_ics(self, path: Path) -> int:
        """Exportiert bestaetigte Termine als lokale ICS-Datei.

        Args:
            path: Zieldatei (wird ueberschrieben).

        Returns:
            Anzahl der exportierten bestaetigten Termine.

        Raises:
            CalendarError: Bei Schreibproblemen der Datei.
        """
        self._calendar.export_ics(path)
        return sum(
            1
            for event in self._events.list_all()
            if event.status is EventStatus.BESTAETIGT
        )

    # ------------------------------------------------------------------
    # Statistik (T15/T16): Kennzahlen und Sankey-Grundlagen
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_utc(value: Optional[str]) -> Optional[datetime]:
        """Wandelt einen ISO-Zeitstempel-Text in bewusste UTC-Zeit um.

        Naive Altdaten gelten als UTC; ein ``Z``-Suffix wird verstanden.
        Ungueltige Texte liefern bewusst None statt zu raten.

        Args:
            value: Zeitstempel-Text oder None.

        Returns:
            Bewusster UTC-Zeitpunkt oder None.
        """
        if not value:
            return None
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    def _status_code_map(self) -> dict[Optional[int], str]:
        """Kurzschluss von Status-ID auf Statuscode fuer Auswertungen."""
        return {
            status.id: status.code
            for status in self._statuses.list()
            if status.id is not None
        }

    def _first_response_at(
        self,
        application_id: int,
        history: Sequence[StatusHistoryEntry],
        status_by_id: Mapping[Optional[int], str],
    ) -> Optional[datetime]:
        """Frueheste nachweisbare Rueckmeldung nach der Bewerbung.

        Kandidaten sind die erste Statusaenderung nach APPLIED (mit
        Zeitstempel) und der Eingang bestaetigter Mail-Rueckmeldungen.
        Ohne belegbaren Kandidaten wird None zurueckgegeben.

        Args:
            application_id: Bewerbung, deren Antwort gesucht wird.
            history: Historieneintraege in Zeitreihenfolge.
            status_by_id: Status-ID -> Statuscode.

        Returns:
            Bewusster UTC-Zeitpunkt der ersten Antwort oder None.
        """
        candidates: list[datetime] = []
        applied_index = next(
            (
                index
                for index, entry in enumerate(history)
                if status_by_id.get(entry.new_status_id) == "APPLIED"
            ),
            None,
        )
        if applied_index is not None:
            for entry in history[applied_index + 1 :]:
                moment = self._parse_utc(entry.changed_at)
                if moment is not None:
                    candidates.append(moment)
                    break
        for feedback in self._mail_feedback.list_for_application(
            application_id
        ):
            if feedback.status_enum is SuggestionStatus.BESTAETIGT:
                moment = self._parse_utc(feedback.received_at)
                if moment is not None:
                    candidates.append(moment)
        return min(candidates) if candidates else None

    def statistics_records(self) -> list[ApplicationRecord]:
        """Flache Statistikgrundlage aus den echten Tabellen.

        ``fit_class`` kommt aus ``seen_jobs`` (Firma+Titel), die Antwort-
        zeit aus Statushistorie und bestaetigtem Mail-Feedback. Der
        Bereich ``area`` bleibt None, weil Branchen nie erfunden werden.

        Returns:
            Ein Datensatz je Bewerbung, in Bewerbungs-ID-Reihenfolge.
        """
        status_by_id = self._status_code_map()
        company_by_id = {c.id: c.name for c in self._companies.list()}
        records: list[ApplicationRecord] = []
        for app in self._apps.list():
            if app.id is None:
                continue
            company_name = company_by_id.get(app.company_id, "")
            seen = self._seen.find(company_name, app.title, app.url)
            history = self._history.list_for_application(app.id)
            current_code = status_by_id.get(app.status_id, "")
            history_codes = [
                status_by_id.get(entry.new_status_id, "")
                for entry in history
            ]
            reached_interview = (
                "INTERVIEW" in history_codes
                or "OFFER" in history_codes
                or current_code in ("INTERVIEW", "OFFER")
            )
            records.append(
                ApplicationRecord(
                    application_id=app.id,
                    status=current_code,
                    fit_class=seen.fit_class if seen is not None else None,
                    area=None,
                    source=app.source,
                    applied_at=app.applied_at,
                    first_response_at=self._first_response_at(
                        app.id, history, status_by_id
                    ),
                    reached_interview=reached_interview,
                )
            )
        records.sort(key=lambda record: record.application_id)
        return records

    def statistics_journeys(self) -> list[ApplicationJourney]:
        """Statusverlaeufe der Bewerbungen fuer den Sankey-Funnel.

        Beruecksichtigt nur Bewerbungen, die nachweislich gesendet wurden
        (APPLIED in der Historie oder aktueller Status APPLIED). Die
        Stufen sind die Statuscodes nach dem ersten APPLIED; eine
        bestaetigte Eingangsbestaetigung ohne Statuswechsel zaehlt als
        ``acknowledged``.

        Returns:
            Verlaeufe in Bewerbungs-ID-Reihenfolge.
        """
        status_by_id = self._status_code_map()
        journeys: list[ApplicationJourney] = []
        for app in self._apps.list():
            if app.id is None:
                continue
            history = self._history.list_for_application(app.id)
            codes = [
                status_by_id.get(entry.new_status_id, "")
                for entry in history
            ]
            applied_index = next(
                (i for i, code in enumerate(codes) if code == "APPLIED"),
                None,
            )
            current_code = status_by_id.get(app.status_id, "")
            if applied_index is None and current_code != "APPLIED":
                continue
            transitions = (
                tuple(code for code in codes[applied_index + 1 :] if code)
                if applied_index is not None
                else ()
            )
            acknowledged = not transitions and any(
                feedback.category_enum is MailCategory.EINGANGSBESTAETIGUNG
                and feedback.status_enum is SuggestionStatus.BESTAETIGT
                for feedback in self._mail_feedback.list_for_application(
                    app.id
                )
            )
            journeys.append(
                ApplicationJourney(
                    application_id=app.id,
                    transitions=transitions,
                    acknowledged=acknowledged,
                )
            )
        journeys.sort(key=lambda journey: journey.application_id)
        return journeys
