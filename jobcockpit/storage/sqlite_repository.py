"""SQLite-Implementierung der Repository-Interfaces (Speicher-Schema V3).

Die Stores arbeiten ausschliesslich gegen das kanonische Schema aus
jobcockpit.storage.schema bzw. init_db.py. Jedes Schreibkommando bildet eine
Transaktionsgrenze: commit bei Erfolg, rollback bei sqlite3.Error.

Fehlermapping (keine stillen Fehler):
- UNIQUE-Verletzung  -> DuplicateEntityError
- FK-/CHECK-Verletzung -> IntegrityError
- fehlende Zeile     -> EntityNotFoundError
- sonstiger sqlite3.Error -> RepositoryError
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from jobcockpit.domain.models import (
    Application,
    Company,
    JobSource,
    SourceRunRecord,
    Status,
)
from jobcockpit.llm.gateway import LlmRunRecord
from jobcockpit.storage.exceptions import (
    DuplicateEntityError,
    EntityNotFoundError,
    IntegrityError,
    RepositoryError,
)
from jobcockpit.storage.repository import (
    ApplicationRepository,
    CompanyRepository,
    JobSourceRepository,
    SourceRunRepository,
    StatusRepository,
)

# Explizite Spaltenlisten: SELECT- und INSERT-Reihenfolge bleiben stabil.
_APPLICATION_COLUMNS: tuple[str, ...] = (
    "id",
    "company_id",
    "title",
    "location",
    "url",
    "source",
    "external_job_id",
    "status_id",
    "discovered_at",
    "applied_at",
    "deadline",
    "job_text",
    "job_summary",
    "job_data_json",
    "match_score",
    "match_reason",
    "notes",
    "created_at",
    "updated_at",
)

_COMPANY_COLUMNS: tuple[str, ...] = (
    "id",
    "name",
    "website",
    "career_url",
    "location",
    "description",
    "notes",
    "created_at",
    "updated_at",
)

_STATUS_COLUMNS: tuple[str, ...] = (
    "id",
    "code",
    "label",
    "sort_order",
    "is_terminal",
)

_JOB_SOURCE_COLUMNS: tuple[str, ...] = (
    "id",
    "name",
    "source_type",
    "base_url",
    "endpoint",
    "enabled",
    "request_pause_seconds",
    "origin",
    "approval_status",
    "found_total",
    "new_total",
    "interesting_total",
    "last_run_at",
    "notes",
    "kategorie",
    "hinweis",
    "search_url_template",
    "last_opened_at",
    "created_at",
    "updated_at",
)


def _utc_now_iso() -> str:
    """Liefert den aktuellen UTC-Zeitpunkt als ISO-8601-Zeichenkette.

    Returns:
        ISO-8601-Zeitstempel mit UTC-Zonenangabe.
    """
    return datetime.now(timezone.utc).isoformat()


class SqliteStoreBase:
    """Gemeinsame Basis: Verbindung, PRAGMA, Lese- und Mapping-Helfer."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Initialisiert den Store mit einer aktiven SQLite-Verbindung.

        Args:
            connection: Aktive SQLite-Verbindung; foreign_keys wird aktiviert.
        """
        self._conn = connection
        self._conn.execute("PRAGMA foreign_keys=ON")

    def _fetch_one(
        self, sql: str, params: tuple[Any, ...]
    ) -> tuple[Any, ...] | None:
        """Fuehrt eine SELECT-Abfrage aus und liefert die erste Zeile.

        Args:
            sql: SELECT-Anweisung mit Platzhaltern.
            params: Parameter fuer die Platzhalter.

        Returns:
            Erste Ergebniszeile oder None.

        Raises:
            RepositoryError: Bei SQL- oder Verbindungsfehlern.
        """
        try:
            # typeshed typisiert Cursor.fetchone() als Any; die explizite
            # Annotation macht den tatsaechlichen Zeilentyp an der
            # Store-Grenze fest, statt Any unkontrolliert durchzureichen.
            row: tuple[Any, ...] | None = self._conn.execute(
                sql, params
            ).fetchone()
            return row
        except sqlite3.Error as exc:
            raise RepositoryError("Database query failed", str(exc)) from exc

    def _fetch_all(
        self, sql: str, params: tuple[Any, ...] = ()
    ) -> list[tuple[Any, ...]]:
        """Fuehrt eine SELECT-Abfrage aus und liefert alle Zeilen.

        Args:
            sql: SELECT-Anweisung mit optionalen Platzhaltern.
            params: Parameter fuer die Platzhalter.

        Returns:
            Liste aller Ergebniszeilen.

        Raises:
            RepositoryError: Bei SQL- oder Verbindungsfehlern.
        """
        try:
            return self._conn.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            raise RepositoryError("Database query failed", str(exc)) from exc

    @staticmethod
    def _map_sqlite_error(
        exc: sqlite3.Error,
        entity_type: str,
        identifier: str,
        action: str,
    ) -> RepositoryError:
        """Uebersetzt einen sqlite3.Error in eine Storage-Ausnahme.

        Args:
            exc: Die urspruengliche SQLite-Ausnahme.
            entity_type: Fachlicher Entitaetstyp, z. B. 'Company'.
            identifier: Betroffener eindeutiger Wert fuer die Meldung.
            action: Menschlich lesbare Aktion, z. B. 'Creating company'.

        Returns:
            DuplicateEntityError bei UNIQUE, IntegrityError bei FK/CHECK,
            sonst RepositoryError.
        """
        text = str(exc)
        lowered = text.lower()
        if isinstance(exc, sqlite3.IntegrityError):
            if "unique constraint failed" in lowered:
                return DuplicateEntityError(entity_type, identifier)
            if "foreign key constraint failed" in lowered:
                return IntegrityError(
                    f"{action}: foreign key constraint violated", text
                )
            if "check constraint failed" in lowered:
                return IntegrityError(
                    f"{action}: check constraint violated", text
                )
            return IntegrityError(
                f"{action}: integrity constraint violated", text
            )
        return RepositoryError(f"{action} failed", text)


class ApplicationStore(SqliteStoreBase, ApplicationRepository):
    """SQLite-Implementierung von ApplicationRepository (Tabelle applications)."""

    def get(self, application_id: int) -> Application:
        """Liefert die Bewerbung mit dieser ID.

        Args:
            application_id: Primerschluessel der Bewerbung.

        Returns:
            Das Application-Objekt.

        Raises:
            EntityNotFoundError: Wenn keine Bewerbung mit dieser ID existiert.
        """
        columns = ", ".join(_APPLICATION_COLUMNS)
        row = self._fetch_one(
            f"SELECT {columns} FROM applications WHERE id = ?",
            (application_id,),
        )
        if row is None:
            raise EntityNotFoundError("Application", application_id)
        return self._row_to_application(row)

    def get_by_job_offer_id(self, external_job_id: str) -> Application:
        """Liefert die Bewerbung zu einer externen Stellens-ID.

        Args:
            external_job_id: Wert der Spalte applications.external_job_id.

        Returns:
            Das Application-Objekt.

        Raises:
            EntityNotFoundError: Wenn keine Bewerbung mit dieser externen
                Stellens-ID existiert.
        """
        columns = ", ".join(_APPLICATION_COLUMNS)
        row = self._fetch_one(
            f"SELECT {columns} FROM applications WHERE external_job_id = ?",
            (external_job_id,),
        )
        if row is None:
            raise EntityNotFoundError("Application", external_job_id)
        return self._row_to_application(row)

    def list(self) -> list[Application]:
        """Listet alle Bewerbungen aufsteigend nach ID.

        Returns:
            Liste aller Application-Objekte.
        """
        columns = ", ".join(_APPLICATION_COLUMNS)
        rows = self._fetch_all(
            f"SELECT {columns} FROM applications ORDER BY id ASC"
        )
        return [self._row_to_application(row) for row in rows]

    def create(self, application: Application) -> None:
        """Legt eine neue Bewerbung an und setzt application.id neu.

        created_at wird uebernommen, falls gesetzt, sonst auf jetzt (UTC)
        gesetzt; updated_at wird immer auf jetzt (UTC) gesetzt.

        Args:
            application: Die anzulegende Bewerbung.

        Raises:
            ValueError: Wenn company_id oder status_id None oder title leer ist.
            DuplicateEntityError: Bei Verletzung einer UNIQUE-Constraint.
            IntegrityError: Bei FK- oder CHECK-Verletzung (z. B. unbekannter
                company_id oder match_score ausserhalb 0..100).
            RepositoryError: Bei sonstigen SQLite-Fehlern.
        """
        self._validate_required_fields(application)

        now = _utc_now_iso()
        if application.created_at is None:
            application.created_at = datetime.now(timezone.utc)
        application.updated_at = datetime.fromisoformat(now)

        data = application.to_dict()
        columns = ", ".join(_APPLICATION_COLUMNS[1:])
        placeholders = ", ".join("?" for _ in _APPLICATION_COLUMNS[1:])
        params = tuple(data[column] for column in _APPLICATION_COLUMNS[1:])

        try:
            cursor = self._conn.execute(
                f"INSERT INTO applications ({columns}) VALUES ({placeholders})",
                params,
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc, "Application", application.title, "Creating application"
            ) from exc

        self._conn.commit()
        if cursor.lastrowid is not None:
            application.id = cursor.lastrowid

    def update(self, application: Application) -> None:
        """Aktualisiert eine bestehende Bewerbung; created_at bleibt erhalten.

        Args:
            application: Bewerbung mit aktueller id und neuen Werten.

        Raises:
            ValueError: Wenn application.id None ist.
            EntityNotFoundError: Wenn keine Bewerbung mit dieser ID existiert.
            DuplicateEntityError: Bei Verletzung einer UNIQUE-Constraint.
            IntegrityError: Bei FK- oder CHECK-Verletzung.
            RepositoryError: Bei sonstigen SQLite-Fehlern.
        """
        if application.id is None:
            raise ValueError("Application.update requires an id")

        exists = self._fetch_one(
            "SELECT id FROM applications WHERE id = ?", (application.id,)
        )
        if exists is None:
            raise EntityNotFoundError("Application", application.id)

        application.updated_at = datetime.now(timezone.utc)
        data = application.to_dict()

        mutable = _APPLICATION_COLUMNS[1:-2]  # ohne id, created_at, updated_at
        assignments = ", ".join(f"{column} = ?" for column in mutable) + ", updated_at = ?"
        params = tuple(data[column] for column in mutable)
        params += (data["updated_at"], application.id)

        try:
            self._conn.execute(
                f"UPDATE applications SET {assignments} WHERE id = ?",
                params,
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc, "Application", str(application.id), "Updating application"
            ) from exc

        self._conn.commit()

    def delete(self, application_id: int) -> None:
        """Loescht die Bewerbung mit dieser ID.

        Args:
            application_id: Primerschluessel der Bewerbung.

        Raises:
            EntityNotFoundError: Wenn keine Bewerbung mit dieser ID existiert.
            IntegrityError: Wenn abhaengige Zeilen das Loeschen sperren.
            RepositoryError: Bei sonstigen SQLite-Fehlern.
        """
        exists = self._fetch_one(
            "SELECT id FROM applications WHERE id = ?", (application_id,)
        )
        if exists is None:
            raise EntityNotFoundError("Application", application_id)

        try:
            self._conn.execute(
                "DELETE FROM applications WHERE id = ?", (application_id,)
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc, "Application", str(application_id), "Deleting application"
            ) from exc

        self._conn.commit()

    @staticmethod
    def _validate_required_fields(application: Application) -> None:
        """Prueft die harten Pflichtfelder vor dem INSERT.

        Args:
            application: Die zu pruefende Bewerbung.

        Raises:
            ValueError: Wenn company_id, status_id oder title fehlt.
        """
        if application.company_id is None:
            raise ValueError("Application requires a company_id")
        if application.status_id is None:
            raise ValueError("Application requires a status_id")
        if not application.title or not application.title.strip():
            raise ValueError("Application requires a non-empty title")

    @staticmethod
    def _row_to_application(row: tuple[Any, ...]) -> Application:
        """Wandelt eine SELECT-Zeile in ein Application-Modell um.

        Args:
            row: Zeile in Reihenfolge von _APPLICATION_COLUMNS.

        Returns:
            Das Application-Objekt.
        """
        return Application.from_dict(dict(zip(_APPLICATION_COLUMNS, row)))


class CompanyStore(SqliteStoreBase, CompanyRepository):
    """SQLite-Implementierung von CompanyRepository (Tabelle companies)."""

    def get(self, company_id: int) -> Company:
        """Liefert das Unternehmen mit dieser ID.

        Args:
            company_id: Primerschluessel des Unternehmens.

        Returns:
            Das Company-Objekt.

        Raises:
            EntityNotFoundError: Wenn kein Unternehmen mit dieser ID existiert.
        """
        columns = ", ".join(_COMPANY_COLUMNS)
        row = self._fetch_one(
            f"SELECT {columns} FROM companies WHERE id = ?", (company_id,)
        )
        if row is None:
            raise EntityNotFoundError("Company", company_id)
        return self._row_to_company(row)

    def get_by_name(self, name: str) -> Company:
        """Liefert das Unternehmen mit diesem Namen (case-insensitive).

        Args:
            name: Firmenname; Gross-/Kleinschreibung ist egal.

        Returns:
            Das Company-Objekt.

        Raises:
            EntityNotFoundError: Wenn kein solches Unternehmen existiert.
        """
        columns = ", ".join(_COMPANY_COLUMNS)
        row = self._fetch_one(
            f"SELECT {columns} FROM companies WHERE name = ? COLLATE NOCASE",
            (name,),
        )
        if row is None:
            raise EntityNotFoundError("Company", name)
        return self._row_to_company(row)

    def list(self) -> list[Company]:
        """Listet alle Unternehmen alphabetisch (case-insensitive).

        Returns:
            Liste aller Company-Objekte.
        """
        columns = ", ".join(_COMPANY_COLUMNS)
        rows = self._fetch_all(
            f"SELECT {columns} FROM companies ORDER BY name COLLATE NOCASE ASC"
        )
        return [self._row_to_company(row) for row in rows]

    def create(self, company: Company) -> None:
        """Legt ein neues Unternehmen an und setzt company.id neu.

        created_at wird uebernommen, falls gesetzt, sonst auf jetzt (UTC)
        gesetzt; updated_at wird immer auf jetzt (UTC) gesetzt.

        Args:
            company: Das anzulegende Unternehmen.

        Raises:
            ValueError: Wenn company.name leer ist.
            DuplicateEntityError: Wenn der Name (case-insensitive) existiert.
            IntegrityError: Bei sonstigen Constraint-Verletzungen.
            RepositoryError: Bei sonstigen SQLite-Fehlern.
        """
        if not company.name or not company.name.strip():
            raise ValueError("Company requires a non-empty name")

        now = _utc_now_iso()
        if company.created_at is None:
            company.created_at = datetime.now(timezone.utc)
        company.updated_at = datetime.fromisoformat(now)

        data = company.to_dict()
        columns = ", ".join(_COMPANY_COLUMNS[1:])
        placeholders = ", ".join("?" for _ in _COMPANY_COLUMNS[1:])
        params = tuple(data[column] for column in _COMPANY_COLUMNS[1:])

        try:
            cursor = self._conn.execute(
                f"INSERT INTO companies ({columns}) VALUES ({placeholders})",
                params,
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc, "Company", company.name, "Creating company"
            ) from exc

        self._conn.commit()
        if cursor.lastrowid is not None:
            company.id = cursor.lastrowid

    def update(self, company: Company) -> None:
        """Aktualisiert ein bestehendes Unternehmen; created_at bleibt erhalten.

        Args:
            company: Unternehmen mit aktueller id und neuen Werten.

        Raises:
            ValueError: Wenn company.id None ist.
            EntityNotFoundError: Wenn kein Unternehmen mit dieser ID existiert.
            DuplicateEntityError: Wenn der neue Name case-insensitive bereits
                einem anderen Unternehmen gehoert.
            IntegrityError: Bei sonstigen Constraint-Verletzungen.
            RepositoryError: Bei sonstigen SQLite-Fehlern.
        """
        if company.id is None:
            raise ValueError("Company.update requires an id")

        exists = self._fetch_one(
            "SELECT id FROM companies WHERE id = ?", (company.id,)
        )
        if exists is None:
            raise EntityNotFoundError("Company", company.id)

        company.updated_at = datetime.now(timezone.utc)
        data = company.to_dict()

        mutable = _COMPANY_COLUMNS[1:-2]  # ohne id, created_at, updated_at
        assignments = ", ".join(f"{column} = ?" for column in mutable) + ", updated_at = ?"
        params = tuple(data[column] for column in mutable)
        params += (data["updated_at"], company.id)

        try:
            self._conn.execute(
                f"UPDATE companies SET {assignments} WHERE id = ?",
                params,
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc, "Company", str(company.id), "Updating company"
            ) from exc

        self._conn.commit()

    def delete(self, company_id: int) -> None:
        """Loescht das Unternehmen mit dieser ID.

        Args:
            company_id: Primerschluessel des Unternehmens.

        Raises:
            EntityNotFoundError: Wenn kein Unternehmen mit dieser ID existiert.
            IntegrityError: Wenn Bewerbungen auf das Unternehmen verweisen
                (ON DELETE RESTRICT).
            RepositoryError: Bei sonstigen SQLite-Fehlern.
        """
        exists = self._fetch_one(
            "SELECT id FROM companies WHERE id = ?", (company_id,)
        )
        if exists is None:
            raise EntityNotFoundError("Company", company_id)

        try:
            self._conn.execute(
                "DELETE FROM companies WHERE id = ?", (company_id,)
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc, "Company", str(company_id), "Deleting company"
            ) from exc

        self._conn.commit()

    @staticmethod
    def _row_to_company(row: tuple[Any, ...]) -> Company:
        """Wandelt eine SELECT-Zeile in ein Company-Modell um.

        Args:
            row: Zeile in Reihenfolge von _COMPANY_COLUMNS.

        Returns:
            Das Company-Objekt.
        """
        return Company.from_dict(dict(zip(_COMPANY_COLUMNS, row)))


class StatusStore(SqliteStoreBase, StatusRepository):
    """SQLite-Implementierung von StatusRepository (Tabelle statuses).

    Statuswerte sind Referenzdaten aus dem Schema-Seed; dieser Store liest
    sie nur.
    """

    def get(self, status_id: int) -> Status:
        """Liefert den Status mit dieser ID.

        Args:
            status_id: Primerschluessel des Status.

        Returns:
            Das Status-Objekt.

        Raises:
            EntityNotFoundError: Wenn kein Status mit dieser ID existiert.
        """
        columns = ", ".join(_STATUS_COLUMNS)
        row = self._fetch_one(
            f"SELECT {columns} FROM statuses WHERE id = ?", (status_id,)
        )
        if row is None:
            raise EntityNotFoundError("Status", status_id)
        return self._row_to_status(row)

    def get_by_code(self, code: str) -> Status:
        """Liefert den Status mit diesem Code (exakte Schreibweise).

        Args:
            code: Statuscode wie NEW oder APPLIED.

        Returns:
            Das Status-Objekt.

        Raises:
            EntityNotFoundError: Wenn kein Status mit diesem Code existiert.
        """
        columns = ", ".join(_STATUS_COLUMNS)
        row = self._fetch_one(
            f"SELECT {columns} FROM statuses WHERE code = ?", (code,)
        )
        if row is None:
            raise EntityNotFoundError("Status", code)
        return self._row_to_status(row)

    def list(self) -> list[Status]:
        """Listet alle Status aufsteigend nach sort_order.

        Returns:
            Liste aller Status-Objekte.
        """
        columns = ", ".join(_STATUS_COLUMNS)
        rows = self._fetch_all(
            f"SELECT {columns} FROM statuses ORDER BY sort_order ASC, id ASC"
        )
        return [self._row_to_status(row) for row in rows]

    @staticmethod
    def _row_to_status(row: tuple[Any, ...]) -> Status:
        """Wandelt eine SELECT-Zeile in ein Status-Modell um.

        Args:
            row: Zeile in Reihenfolge von _STATUS_COLUMNS.

        Returns:
            Das Status-Objekt.
        """
        return Status.from_dict(dict(zip(_STATUS_COLUMNS, row)))


class JobSourceStore(SqliteStoreBase, JobSourceRepository):
    """SQLite-Implementierung von JobSourceRepository (Tabelle job_sources).

    Neben den Lesemethoden des Interfaces bietet der Store create/update/
    delete an, damit Quellen gepflegt und Duplikate sauber gemeldet werden
    koennen.
    """

    def get(self, source_id: int) -> JobSource:
        """Liefert die Quelle mit dieser ID.

        Args:
            source_id: Primerschluessel der Quelle.

        Returns:
            Das JobSource-Objekt.

        Raises:
            EntityNotFoundError: Wenn keine Quelle mit dieser ID existiert.
        """
        columns = ", ".join(_JOB_SOURCE_COLUMNS)
        row = self._fetch_one(
            f"SELECT {columns} FROM job_sources WHERE id = ?", (source_id,)
        )
        if row is None:
            raise EntityNotFoundError("JobSource", source_id)
        return self._row_to_job_source(row)

    def get_by_name(self, name: str) -> JobSource:
        """Liefert die Quelle mit diesem Namen (case-insensitive).

        Args:
            name: Quellenname; Gross-/Kleinschreibung ist egal.

        Returns:
            Das JobSource-Objekt.

        Raises:
            EntityNotFoundError: Wenn keine solche Quelle existiert.
        """
        columns = ", ".join(_JOB_SOURCE_COLUMNS)
        row = self._fetch_one(
            f"SELECT {columns} FROM job_sources WHERE name = ? COLLATE NOCASE",
            (name,),
        )
        if row is None:
            raise EntityNotFoundError("JobSource", name)
        return self._row_to_job_source(row)

    def list(self) -> list[JobSource]:
        """Listet alle Quellen alphabetisch (case-insensitive).

        Returns:
            Liste aller JobSource-Objekte.
        """
        columns = ", ".join(_JOB_SOURCE_COLUMNS)
        rows = self._fetch_all(
            f"SELECT {columns} FROM job_sources ORDER BY name COLLATE NOCASE ASC"
        )
        return [self._row_to_job_source(row) for row in rows]

    def create(self, source: JobSource) -> None:
        """Legt eine neue Quelle an und setzt source.id neu.

        Args:
            source: Die anzulegende Quelle; name und source_type sind Pflicht.

        Raises:
            ValueError: Wenn source.name oder source.source_type leer ist.
            DuplicateEntityError: Wenn der Name (case-insensitive) existiert.
            IntegrityError: Bei sonstigen Constraint-Verletzungen.
            RepositoryError: Bei sonstigen SQLite-Fehlern.
        """
        if not source.name or not source.name.strip():
            raise ValueError("JobSource requires a non-empty name")
        if not source.source_type or not source.source_type.strip():
            raise ValueError("JobSource requires a non-empty source_type")

        now = _utc_now_iso()
        if source.created_at is None:
            source.created_at = datetime.now(timezone.utc)
        source.updated_at = datetime.fromisoformat(now)

        data = source.to_dict()
        data["enabled"] = 1 if source.enabled else 0

        columns = ", ".join(_JOB_SOURCE_COLUMNS[1:])
        placeholders = ", ".join("?" for _ in _JOB_SOURCE_COLUMNS[1:])
        params = tuple(data[column] for column in _JOB_SOURCE_COLUMNS[1:])

        try:
            cursor = self._conn.execute(
                f"INSERT INTO job_sources ({columns}) VALUES ({placeholders})",
                params,
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc, "JobSource", source.name, "Creating job source"
            ) from exc

        self._conn.commit()
        if cursor.lastrowid is not None:
            source.id = cursor.lastrowid

    def update(self, source: JobSource) -> None:
        """Aktualisiert eine bestehende Quelle; created_at bleibt erhalten.

        Args:
            source: Quelle mit aktueller id und neuen Werten.

        Raises:
            ValueError: Wenn source.id None ist.
            EntityNotFoundError: Wenn keine Quelle mit dieser ID existiert.
            DuplicateEntityError: Wenn der neue Name case-insensitive bereits
                einer anderen Quelle gehoert.
            IntegrityError: Bei sonstigen Constraint-Verletzungen.
            RepositoryError: Bei sonstigen SQLite-Fehlern.
        """
        if source.id is None:
            raise ValueError("JobSource.update requires an id")

        exists = self._fetch_one(
            "SELECT id FROM job_sources WHERE id = ?", (source.id,)
        )
        if exists is None:
            raise EntityNotFoundError("JobSource", source.id)

        source.updated_at = datetime.now(timezone.utc)
        data = source.to_dict()
        data["enabled"] = 1 if source.enabled else 0

        mutable = _JOB_SOURCE_COLUMNS[1:-2]  # ohne id, created_at, updated_at
        assignments = ", ".join(f"{column} = ?" for column in mutable) + ", updated_at = ?"
        params = tuple(data[column] for column in mutable)
        params += (data["updated_at"], source.id)

        try:
            self._conn.execute(
                f"UPDATE job_sources SET {assignments} WHERE id = ?",
                params,
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc, "JobSource", str(source.id), "Updating job source"
            ) from exc

        self._conn.commit()

    def delete(self, source_id: int) -> None:
        """Loescht die Quelle mit dieser ID.

        Args:
            source_id: Primerschluessel der Quelle.

        Raises:
            EntityNotFoundError: Wenn keine Quelle mit dieser ID existiert.
            IntegrityError: Wenn abhaengige Zeilen das Loeschen sperren.
            RepositoryError: Bei sonstigen SQLite-Fehlern.
        """
        exists = self._fetch_one(
            "SELECT id FROM job_sources WHERE id = ?", (source_id,)
        )
        if exists is None:
            raise EntityNotFoundError("JobSource", source_id)

        try:
            self._conn.execute(
                "DELETE FROM job_sources WHERE id = ?", (source_id,)
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise self._map_sqlite_error(
                exc, "JobSource", str(source_id), "Deleting job source"
            ) from exc

        self._conn.commit()

    @staticmethod
    def _row_to_job_source(row: tuple[Any, ...]) -> JobSource:
        """Wandelt eine SELECT-Zeile in ein JobSource-Modell um.

        Args:
            row: Zeile in Reihenfolge von _JOB_SOURCE_COLUMNS.

        Returns:
            Das JobSource-Objekt.
        """
        return JobSource.from_dict(dict(zip(_JOB_SOURCE_COLUMNS, row)))


@dataclass(frozen=True)
class LlmRunView:
    """Gelesener Nachweis eines LLM-Laufs (Tabelle llm_runs).

    Attribute:
        id: Primerschluessel des Laufs.
        application_id: Zugehoehrige Bewerbung oder None.
        task_type: Fachliche Aufgabe, z. B. 'fit_analysis'.
        provider: Providername.
        model: Modellname.
        success: True bei validierter Antwort.
        error_message: Fehlermeldung oder None.
        input_tokens: Geschaetzte Token der Anfrage oder None.
        output_tokens: Geschaetzte Token der Antwort oder None.
    """

    id: int
    application_id: int | None
    task_type: str
    provider: str
    model: str
    success: bool
    error_message: str | None
    input_tokens: int | None = None
    output_tokens: int | None = None


class LlmRunStore:
    """Persistiert LLM-Nachweislaeufe (Tabelle llm_runs, R07-Finding M2).

    Der Store ist der Speicher-Adapter fuer LlmRunRecorderProtocol: der
    FitAnalysisGateway reicht fertige LlmRunRecords durch, ohne das
    Speicherpaket zu kennen.
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        """Initialisiert den Store mit einer aktiven SQLite-Verbindung.

        Args:
            connection: Aktive Verbindung auf eine V2-Datenbank.
        """
        self._conn = connection
        self._conn.execute("PRAGMA foreign_keys=ON")

    def record_llm_run(self, run: LlmRunRecord) -> None:
        """Schreibt genau einen Laufnachweis und committet ihn.

        Args:
            run: Abgeschlossener oder fehlgeschlagener LLM-Lauf.

        Raises:
            RepositoryError: Bei SQL-Fehlern, einschliesslich unbekannter
                application_id (Foreign-Key-Verletzung).
        """
        try:
            self._conn.execute(
                "INSERT INTO llm_runs "
                "(application_id, task_type, provider, model, started_at, "
                " finished_at, duration_seconds, success, input_json, "
                " output_json, error_message, input_tokens, output_tokens) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run.application_id,
                    run.task_type,
                    run.provider,
                    run.model,
                    run.started_at.isoformat(),
                    run.finished_at.isoformat(),
                    run.duration_seconds,
                    1 if run.success else 0,
                    run.input_json,
                    run.output_json,
                    run.error_message,
                    run.input_tokens,
                    run.output_tokens,
                ),
            )
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise RepositoryError(
                "LLM-Nachweis konnte nicht geschrieben werden", str(exc)
            ) from exc
        self._conn.commit()

    def list_runs(self) -> list[LlmRunView]:
        """Liefert alle Laufnachweise aufsteigend nach ID (fuer Pruefungen).

        Returns:
            Liste aller LlmRunView-Eintraege.
        """
        rows = self._conn.execute(
            "SELECT id, application_id, task_type, provider, model, success, "
            " error_message, input_tokens, output_tokens "
            "FROM llm_runs ORDER BY id ASC"
        ).fetchall()
        return [
            LlmRunView(
                id=int(row[0]),
                application_id=None if row[1] is None else int(row[1]),
                task_type=str(row[2]),
                provider=str(row[3]),
                model=str(row[4]),
                success=bool(row[5]),
                error_message=None if row[6] is None else str(row[6]),
                input_tokens=None if row[7] is None else int(row[7]),
                output_tokens=None if row[8] is None else int(row[8]),
            )
            for row in rows
        ]


class SourceRunStore(SqliteStoreBase, SourceRunRepository):
    """SQLite-Zugriff auf die Tabelle search_runs (Ertragsstatistik, T05).

    Jeder Lauf einer Quelle wird genau einmal geschrieben; die Auswertung
    'Treffer pro Lauf' (SourceYieldAnalyzer) liest die Laeufe pro Quelle.
    """

    def record_run(self, run: SourceRunRecord) -> None:
        """Schreibt genau einen Source-Lauf und committet ihn.

        Args:
            run: Abgeschlossener Lauf inkl. Zaehler und Erfolgsmarkierung.

        Raises:
            ValueError: Wenn run.source_id None ist.
            IntegrityError: Bei FK-Verletzung (unbekannte source_id).
            RepositoryError: Bei sonstigen SQL-Fehlern.
        """
        if run.source_id is None:
            raise ValueError("SourceRunStore.record_run requires source_id")
        try:
            self._conn.execute(
                "INSERT INTO search_runs "
                "(source_id, started_at, finished_at, found_total, "
                " new_total, interesting_total, success, error_message) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run.source_id,
                    run.started_at.isoformat(),
                    run.finished_at.isoformat() if run.finished_at else None,
                    run.found_total,
                    run.new_total,
                    run.interesting_total,
                    1 if run.success else 0,
                    run.error_message,
                ),
            )
        except sqlite3.IntegrityError as exc:
            self._conn.rollback()
            raise IntegrityError(
                f"Unbekannte source_id {run.source_id} fuer search_runs",
                str(exc),
            ) from exc
        except sqlite3.Error as exc:
            self._conn.rollback()
            raise RepositoryError(
                "Source-Lauf konnte nicht geschrieben werden", str(exc)
            ) from exc
        self._conn.commit()

    def list_runs(self, source_id: int) -> list[SourceRunRecord]:
        """Liefert alle Laeufe einer Quelle in zeitlicher Reihenfolge.

        Args:
            source_id: Primerschluessel der Quelle.

        Returns:
            Liste der Laeufe aufsteigend nach started_at und id; Datumsfelder
            als datetime (UTC), unbekannte ISO-Werte als None mit Warnung
            durch den Aufrufer (hier: grobster Try/Except-Grenzpfad nicht
            erforderlich, da nur eigene Schreibungen gelesen werden).

        Raises:
            RepositoryError: Bei SQL-Fehlern.
        """
        try:
            rows = self._conn.execute(
                "SELECT source_id, started_at, finished_at, found_total, "
                "new_total, interesting_total, success, error_message "
                "FROM search_runs WHERE source_id = ? "
                "ORDER BY started_at ASC, id ASC",
                (source_id,),
            ).fetchall()
        except sqlite3.Error as exc:
            raise RepositoryError(
                "Source-Laeufe konnten nicht gelesen werden", str(exc)
            ) from exc
        return [
            SourceRunRecord(
                source_id=int(row[0]),
                started_at=datetime.fromisoformat(str(row[1])),
                finished_at=(
                    datetime.fromisoformat(str(row[2]))
                    if row[2] is not None
                    else None
                ),
                found_total=int(row[3]),
                new_total=int(row[4]),
                interesting_total=int(row[5]),
                success=bool(row[6]),
                error_message=None if row[7] is None else str(row[7]),
            )
            for row in rows
        ]
