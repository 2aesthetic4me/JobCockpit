"""Uebernahme gefundener Crawl-Stellen in die Jobliste (T35, T55).

Der Crawl-Lauf fand gefundene Stellen bisher nur im Bericht; die Jobliste
blieb leer. Dieser Modulrand schreibt neu gefundene Stellen nach jedem Lauf
als Bewerbungen mit Status 'Neu gefunden' in die Datenbank — auf demselben
Weg wie der lokale Dateiimport: Firma race-sicher anlegen, Provenienz
(Abrufzeit, Quelle, URL) unveraendert uebernehmen, Statusverlauf notieren
und die Stelle in der seen_jobs-Liste fuehren.

Uebernommen wird genau dann, wenn die Stelle nicht bereits beworben oder
als Duplikat bekannt ist, ihre Stellenart nicht ausgeschlossen ist und
(bei aktiver Einstellung) ein aktives Suchprofil trifft. Nicht
uebernommene Stellen werden nur gezaehlt; keine bekannte oder bereits
beworbene Stelle wird je ein zweites Mal angelegt.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from jobcockpit.domain.models import Application, Company
from jobcockpit.ingestion.crawl_settings import CrawlSettings
from jobcockpit.ingestion.crawler.engine import CrawlRunReport, CrawledJob
from jobcockpit.matching.job_type import classify_job_type
from jobcockpit.storage.exceptions import (
    DuplicateEntityError,
    EntityNotFoundError,
)
from jobcockpit.storage.migrations import SCHEMA_UPGRADE_HINT
from jobcockpit.storage.seen_jobs import SeenJobStore
from jobcockpit.storage.sqlite_repository import (
    ApplicationStore,
    CompanyStore,
    StatusStore,
)
from jobcockpit.storage.status_history import StatusHistoryStore

#: Statuscode, den eine frisch uebernommene Crawl-Stelle erhaelt (T35).
FOUND_STATUS_CODE: Final[str] = "FOUND"

#: Eimer fuer die Uebernahme-Entscheidung je Stelle (Reihenfolge des Laufs).
BUCKET_CREATED: Final[str] = "neu"
BUCKET_KNOWN: Final[str] = "bekannt"
BUCKET_UNMATCHED: Final[str] = "nicht_passend"
BUCKET_EXCLUDED: Final[str] = "ausgeschlossen"

#: Disposition der seen_jobs-Liste fuer uebernommene Stellen.
SEEN_DISPOSITION_FOUND: Final[str] = "Neu gefunden"

#: Fit-Klasse der seen_jobs-Liste fuer Stellen mit Suchprofil-Treffer.
SEEN_FIT_PROFILE_MATCH: Final[str] = "Suchprofil-Treffer"


class CrawlAdoptionError(Exception):
    """Die Uebernahme gescheiterter Stellen schlaegt fehl.

    Attribute:
        message: Kurzbeschreibung fuer die UI-Meldung.
        details: handlungsfaehiger Zusatzhinweis oder leer.
    """

    def __init__(self, message: str, details: str = "") -> None:
        """Initialisiert die Meldung mit optionalem Detailtext.

        Args:
            message: Kurzbeschreibung des Fehlers.
            details: Zusatzhinweis (z. B. der Login-Hinweis aus T43) oder leer.
        """
        super().__init__(message)
        self.message = message
        self.details = details


@dataclass(frozen=True)
class AdoptionOutcome:
    """Ergebnis der Uebernahmeentscheidung eines Crawl-Laufs.

    Attribute:
        created: als Bewerbung neu angelegte Stellen.
        known: bereits beworbene oder als Duplikat bekannte Stellen.
        unmatched: nicht uebernommene Stellen ohne Suchprofil-Treffer.
        buckets: je Stelle des Laufs (identische Reihenfolge wie
            ``report.reports`` -> ``jobs``) der Eimer ``neu``/``bekannt``/
            ``nicht_passend``/``ausgeschlossen`` fuer die Markierung im UI.
        excluded: nicht uebernommene Stellen wegen ausgeschlossener
            Stellenart (Praktikum, Ausbildung, Duales Studium, ...).
    """

    created: int
    known: int
    unmatched: int
    buckets: tuple[str, ...]
    excluded: int = 0

    @property
    def total(self) -> int:
        """Alle im Bericht enthaltenen Stellen (Summe der Eimer)."""
        return self.created + self.known + self.unmatched + self.excluded

    def summary_text(self) -> str:
        """Formuliert die Zaehlung als Berichttext (T35-, T55-Vorgabe).

        Returns:
            Text '<x> neu, <y> bekannt, <z> nicht passend'; mit
            ', <e> ausgeschlossen (Stellenart)', wenn eine Stelle wegen
            ihrer Stellenart nicht uebernommen wurde.
        """
        base = f"{self.created} neu, {self.known} bekannt, {self.unmatched} nicht passend"
        if self.excluded:
            return f"{base}, {self.excluded} ausgeschlossen (Stellenart)"
        return base


class CrawlJobAdopter:
    """Legt aus einem Crawl-Bericht Bewerbungen mit Status 'Neu gefunden' an.

    Der Adopter benutzt genau die Verbindung des Crawl-Laufs (SQLite ist
    threadgebunden) und schreibt pro Stelle hoechstens eine Bewerbung.
    """

    def __init__(
        self, connection: sqlite3.Connection, settings: CrawlSettings
    ) -> None:
        """Initialisiert den Adopter mit Lauf-Verbindung und Einstellung.

        Args:
            connection: aktive, bereits fremdschluesselaktive Verbindung des
                Crawl-Laufs.
            settings: aktuelle Crawl-Einstellung (Schalter 'Nur Treffer').
        """
        self._apps = ApplicationStore(connection)
        self._companies = CompanyStore(connection)
        self._statuses = StatusStore(connection)
        self._history = StatusHistoryStore(connection)
        self._seen = SeenJobStore(connection)
        self._settings = settings

    def adopt(self, report: CrawlRunReport) -> AdoptionOutcome:
        """Uebernimmt gefundene Stellen des Berichts in die Jobliste.

        Args:
            report: Bericht eines abgeschlossenen Crawl-Laufs.

        Returns:
            AdoptionOutcome mit Zaehlungen und je Stelle einem Eimer.

        Raises:
            CrawlAdoptionError: Der Status 'Neu gefunden' fehlt in der
                Datenbank (z. B. unmigrierte Datenbank).
        """
        found_status_id = self._found_status_id()
        created = known = unmatched = excluded = 0
        buckets: list[str] = []
        for source_report in report.reports:
            for job in source_report.jobs:
                bucket = self._adopt_job(job, source_report.source_name, found_status_id)
                buckets.append(bucket)
                if bucket == BUCKET_CREATED:
                    created += 1
                elif bucket == BUCKET_KNOWN:
                    known += 1
                elif bucket == BUCKET_EXCLUDED:
                    excluded += 1
                else:
                    unmatched += 1
        return AdoptionOutcome(
            created=created, known=known, unmatched=unmatched,
            buckets=tuple(buckets), excluded=excluded,
        )

    # ------------------------------------------------------------------
    # Innenleben
    # ------------------------------------------------------------------

    def _found_status_id(self) -> int:
        """Liefert die ID des Status 'Neu gefunden'.

        Returns:
            Die Status-ID aus der Tabelle statuses.

        Raises:
            CrawlAdoptionError: Status fehlt (Datenbank nicht migriert) oder
                besitzt keine ID.
        """
        try:
            status = self._statuses.get_by_code(FOUND_STATUS_CODE)
        except EntityNotFoundError as exc:
            raise CrawlAdoptionError(
                "Status 'Neu gefunden' fehlt in der Profildatenbank.",
                details=SCHEMA_UPGRADE_HINT,
            ) from exc
        if status.id is None:
            raise CrawlAdoptionError(
                "Status 'Neu gefunden' hat keine gueltige ID.",
                details=SCHEMA_UPGRADE_HINT,
            )
        return status.id

    def _adopt_job(
        self, job: CrawledJob, source_name: str, found_status_id: int
    ) -> str:
        """Entscheidet und schreibt genau eine gefundene Stelle.

        Args:
            job: gefundene Stelle aus dem Laufbericht.
            source_name: Name der Quelle fuer die Provenienz.
            found_status_id: ID des Status 'Neu gefunden'.

        Returns:
            Eimer ``bekannt``, ``ausgeschlossen``, ``nicht_passend`` oder
            ``neu``.

        Raises:
            CrawlAdoptionError: Speichern der Bewerbung oder des Verlaufs
                ist fehlgeschlagen.
        """
        normalized = job.normalized
        if job.applied or job.duplicate:
            # Bereits beworben oder Duplikat: nie neu anlegen, nur letztes
            # Sehen nachziehen; eine vorhandene Disposition bleibt erhalten.
            self._mark_seen(job, source_name)
            return BUCKET_KNOWN
        if self._is_excluded_type(normalized.title, normalized.job_text or ""):
            # Stellenart laut Einstellung nicht uebernehmen (T55): die
            # Stelle bleibt ausserhalb der Jobliste, wird aber als gesehen
            # gefuehrt, damit spaetere Laeufe sie nicht erneut anbieten.
            self._mark_seen(job, source_name)
            return BUCKET_EXCLUDED
        if self._settings.adopt_only_matched and not job.matched:
            self._mark_seen(job, source_name)
            return BUCKET_UNMATCHED
        company = self._get_or_create_company(
            normalized.company or "Ohne Firmenangabe"
        )
        application = Application(
            company_id=company.id,
            title=normalized.title,
            location=normalized.location,
            url=normalized.url or None,
            source=normalized.source_name or source_name,
            external_job_id=normalized.external_job_id,
            status_id=found_status_id,
            discovered_at=normalized.retrieved_at,
            deadline=normalized.deadline,
            job_text=normalized.job_text,
            job_data_json=json.dumps(
                normalized.to_dict(), ensure_ascii=False, sort_keys=True
            ),
            match_reason=job.match_reason or None,
        )
        self._apps.create(application)
        if application.id is not None:
            self._history.record(
                application_id=application.id,
                old_status_id=None,
                new_status_id=found_status_id,
                note="Crawl-Lauf: neu gefunden",
            )
            self._seen.upsert(
                company_name=normalized.company or "Ohne Firmenangabe",
                title=normalized.title,
                location=normalized.location,
                url=normalized.url or None,
                source=source_name,
                fit_class=SEEN_FIT_PROFILE_MATCH if job.matched else None,
                disposition=SEEN_DISPOSITION_FOUND,
                first_seen=_iso(normalized.retrieved_at),
                last_seen=_iso(normalized.retrieved_at),
                application_id=application.id,
            )
        return BUCKET_CREATED

    def _mark_seen(self, job: CrawledJob, source_name: str) -> None:
        """Fuehrt eine nicht uebernommene Stelle in der seen_jobs-Liste.

        Args:
            job: gefundene Stelle aus dem Laufbericht.
            source_name: Name der Quelle fuer die Provenienz.

        Returns:
            None.
        """
        normalized = job.normalized
        self._seen.upsert(
            company_name=normalized.company or "Ohne Firmenangabe",
            title=normalized.title,
            location=normalized.location,
            url=normalized.url or None,
            source=source_name,
            last_seen=_iso(normalized.retrieved_at),
        )

    def _is_excluded_type(self, title: str, text: str) -> bool:
        """Prueft die Stellenart gegen die Einstellung (T55).

        Args:
            title: Anzeigentitel der Stelle.
            text: Anzeigentext der Stelle.

        Returns:
            True, wenn Titel oder Text eine Stellenart ergeben, die der
            Nutzer nicht uebernehmen moechte.
        """
        excluded = self._settings.excluded_types()
        if not excluded:
            return False
        return classify_job_type(title, text) in excluded

    def _get_or_create_company(self, name: str) -> Company:
        """Findet die Firma beim Namen oder legt sie race-sicher an.

        Args:
            name: Firmenname der Stelle.

        Returns:
            Die vorhandene oder neu angelegte Firma (mit ID).
        """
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


def _iso(value: datetime | None) -> str | None:
    """Wandelt eine Abrufzeit in ISO-Text fuer seen_jobs um.

    Args:
        value: tz-bewusste Abrufzeit oder None.

    Returns:
        ISO-Text oder None.
    """
    return value.isoformat() if value is not None else None
