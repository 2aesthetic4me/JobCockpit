"""Abstrakte Repository-Interfaces fuer die JobCockpit-Domaenen (Schema V2).

Die Interfaces definieren den Zugriffsvertrag auf die Kern-Tabellen
applications, companies, statuses und job_sources. Die SQLite-Implementierung
befindet sich in jobcockpit.storage.sqlite_repository.

Alle Implementierungen werfen die in den Raises-Abschnitten genannten
Ausnahmen aus jobcockpit.storage.exceptions; Fehler werden nie verschluckt.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Sequence

from jobcockpit.domain.models import (
    Application,
    Company,
    JobSource,
    SourceRunRecord,
    Status,
)


class ApplicationRepository(ABC):
    """Zugriffsvertrag auf Bewerbungen (Tabelle applications)."""

    @abstractmethod
    def get(self, application_id: int) -> Application:
        """Liefert die Bewerbung mit dieser ID.

        Args:
            application_id: Primerschluessel der Bewerbung.

        Returns:
            Das Application-Objekt.

        Raises:
            EntityNotFoundError: Wenn keine Bewerbung mit dieser ID existiert.
        """

    @abstractmethod
    def get_by_job_offer_id(self, external_job_id: str) -> Application:
        """Liefert die Bewerbung zu einer externen Stellens-ID.

        Args:
            external_job_id: Stabile Job-ID der Ausserequelle
                (Spalte applications.external_job_id).

        Returns:
            Das Application-Objekt.

        Raises:
            EntityNotFoundError: Wenn keine Bewerbung mit dieser externen
                Stellens-ID existiert.
        """

    @abstractmethod
    def list(self) -> Sequence[Application]:
        """Listet alle Bewerbungen in deterministischer Reihenfolge.

        Returns:
            Sequenz aller Application-Objekte.
        """

    @abstractmethod
    def create(self, application: Application) -> None:
        """Legt eine neue Bewerbung an und setzt application.id neu.

        Args:
            application: Die anzulegende Bewerbung. company_id, status_id und
                ein nicht leerer title sind Pflichtfelder.

        Raises:
            ValueError: Wenn ein Pflichtfeld fehlt (company_id, status_id,
                title leer).
            DuplicateEntityError: Wenn eine eindeutige Constraint verletzt wird.
            IntegrityError: Wenn ein Fremdschluessel oder eine CHECK-Bedingung
                verletzt wird.
        """

    @abstractmethod
    def update(self, application: Application) -> None:
        """Aktualisiert eine bestehende Bewerbung.

        Args:
            application: Bewerbung mit aktueller id und neuen Werten.
                created_at bleibt in der Datenbank erhalten.

        Raises:
            ValueError: Wenn application.id None ist.
            EntityNotFoundError: Wenn keine Bewerbung mit dieser ID existiert.
            IntegrityError: Wenn ein Fremdschluessel oder eine CHECK-Bedingung
                verletzt wird.
        """

    @abstractmethod
    def delete(self, application_id: int) -> None:
        """Loescht die Bewerbung mit dieser ID.

        Args:
            application_id: Primerschluessel der Bewerbung.

        Raises:
            EntityNotFoundError: Wenn keine Bewerbung mit dieser ID existiert.
            IntegrityError: Wenn abhaengige Zeilen das Loeschen sperren.
        """


class CompanyRepository(ABC):
    """Zugriffsvertrag auf Unternehmen (Tabelle companies)."""

    @abstractmethod
    def get(self, company_id: int) -> Company:
        """Liefert das Unternehmen mit dieser ID.

        Args:
            company_id: Primerschluessel des Unternehmens.

        Returns:
            Das Company-Objekt.

        Raises:
            EntityNotFoundError: Wenn kein Unternehmen mit dieser ID existiert.
        """

    @abstractmethod
    def get_by_name(self, name: str) -> Company:
        """Liefert das Unternehmen mit diesem Namen (case-insensitive).

        Args:
            name: Firmenname; die Gross-/Kleinschreibung ist egal.

        Returns:
            Das Company-Objekt.

        Raises:
            EntityNotFoundError: Wenn kein solches Unternehmen existiert.
        """

    @abstractmethod
    def list(self) -> Sequence[Company]:
        """Listet alle Unternehmen in deterministischer Reihenfolge.

        Returns:
            Sequenz aller Company-Objekte.
        """

    @abstractmethod
    def create(self, company: Company) -> None:
        """Legt ein neues Unternehmen an und setzt company.id neu.

        Args:
            company: Das anzulegende Unternehmen; name ist Pflichtfeld.

        Raises:
            ValueError: Wenn company.name leer ist.
            DuplicateEntityError: Wenn ein Unternehmen mit diesem Namen
                (case-insensitive) bereits existiert.
            IntegrityError: Bei sonstigen Constraint-Verletzungen.
        """

    @abstractmethod
    def update(self, company: Company) -> None:
        """Aktualisiert ein bestehendes Unternehmen.

        Args:
            company: Unternehmen mit aktueller id und neuen Werten.
                created_at bleibt in der Datenbank erhalten.

        Raises:
            ValueError: Wenn company.id None ist.
            EntityNotFoundError: Wenn kein Unternehmen mit dieser ID existiert.
            DuplicateEntityError: Wenn der neue Name case-insensitive bereits
                einem anderen Unternehmen gehoert.
            IntegrityError: Bei sonstigen Constraint-Verletzungen.
        """

    @abstractmethod
    def delete(self, company_id: int) -> None:
        """Loescht das Unternehmen mit dieser ID.

        Args:
            company_id: Primerschluessel des Unternehmens.

        Raises:
            EntityNotFoundError: Wenn kein Unternehmen mit dieser ID existiert.
            IntegrityError: Wenn Bewerbungen auf das Unternehmen verweisen
                (ON DELETE RESTRICT).
        """


class StatusRepository(ABC):
    """Zugriffsvertrag auf Referenzstatus (Tabelle statuses).

    Statuswerte sind Referenzdaten aus dem Schema-Seed und werden ueber
    dieses Interface nur gelesen.
    """

    @abstractmethod
    def get(self, status_id: int) -> Status:
        """Liefert den Status mit dieser ID.

        Args:
            status_id: Primerschluessel des Status.

        Returns:
            Das Status-Objekt.

        Raises:
            EntityNotFoundError: Wenn kein Status mit dieser ID existiert.
        """

    @abstractmethod
    def get_by_code(self, code: str) -> Status:
        """Liefert den Status mit diesem Code (exakte Schreibweise).

        Args:
            code: Statuscode wie NEW oder APPLIED.

        Returns:
            Das Status-Objekt.

        Raises:
            EntityNotFoundError: Wenn kein Status mit diesem Code existiert.
        """

    @abstractmethod
    def list(self) -> Sequence[Status]:
        """Listet alle Status sortiert aufsteigend nach sort_order.

        Returns:
            Sequenz aller Status-Objekte.
        """


class JobSourceRepository(ABC):
    """Zugriffsvertrag auf Stellensquellen (Tabelle job_sources)."""

    @abstractmethod
    def get(self, source_id: int) -> JobSource:
        """Liefert die Quelle mit dieser ID.

        Args:
            source_id: Primerschluessel der Quelle.

        Returns:
            Das JobSource-Objekt.

        Raises:
            EntityNotFoundError: Wenn keine Quelle mit dieser ID existiert.
        """

    @abstractmethod
    def get_by_name(self, name: str) -> JobSource:
        """Liefert die Quelle mit diesem Namen (case-insensitive).

        Args:
            name: Quellenname; die Gross-/Kleinschreibung ist egal.

        Returns:
            Das JobSource-Objekt.

        Raises:
            EntityNotFoundError: Wenn keine solche Quelle existiert.
        """

    @abstractmethod
    def list(self) -> Sequence[JobSource]:
        """Listet alle Quellen in deterministischer Reihenfolge.

        Returns:
            Sequenz aller JobSource-Objekte.
        """

    @abstractmethod
    def create(self, source: JobSource) -> None:
        """Legt eine neue Quelle an und setzt source.id neu.

        Args:
            source: Die anzulegende Quelle; name und source_type sind Pflicht.

        Raises:
            ValueError: Wenn source.name oder source.source_type leer ist.
            DuplicateEntityError: Wenn der Name (case-insensitive) existiert.
            IntegrityError: Bei sonstigen Constraint-Verletzungen.
        """

    @abstractmethod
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
        """

    @abstractmethod
    def delete(self, source_id: int) -> None:
        """Loescht die Quelle mit dieser ID.

        Args:
            source_id: Primerschluessel der Quelle.

        Raises:
            EntityNotFoundError: Wenn keine Quelle mit dieser ID existiert.
            IntegrityError: Wenn abhaengige Zeilen das Loeschen sperren.
        """


class SourceRunRepository(ABC):
    """Zugriffsvertrag auf die Tabelle search_runs (Ertragsstatistik, T05).

    Jeder regulaer behandelte Source-Lauf wird genau einmal geschrieben;
    die Auswertung (Treffer pro Lauf) liest die Laeufe pro Quelle.
    """

    @abstractmethod
    def record_run(self, run: SourceRunRecord) -> None:
        """Schreibt genau einen Source-Lauf.

        Args:
            run: Abgeschlossener Lauf inkl. Zaehler und Erfolgsmarkierung.

        Raises:
            ValueError: Wenn run.source_id None ist.
            RepositoryError: Bei SQL-Fehlern, einschliesslich unbekannter
                source_id (Foreign-Key-Verletzung).
        """

    @abstractmethod
    def list_runs(self, source_id: int) -> list[SourceRunRecord]:
        """Liefert alle Laeufe einer Quelle in zeitlicher Reihenfolge.

        Args:
            source_id: Primerschluessel der Quelle.

        Returns:
            Liste der Laeufe aufsteigend nach started_at und id.

        Raises:
            RepositoryError: Bei SQL-Fehlern.
        """
