"""Fachliches Stellendetail einer Bewerbung (T12, tasks/PHASE3.md Abschnitt 4).

Das Stellendetail ist die strukturierte, bereinigte Sicht auf eine Stelle:
Beschreibung, Anforderungen, Aufgaben, Ansprechpartner, Frist und
Bewerbungsroute. Es ist bewusst von ``applications.job_data_json`` getrennt,
das die normalisierten Rohdaten des Imports inklusive Fingerprint enthaelt.

Der Anzeigentext bleibt unveraendert nicht vertrauenswuerdig: dieses Modul
speichert ihn nur als Text und fuehrt niemals eine darin enthaltene Anweisung
aus. Die Herkunft des Details wird mit ``source_kind`` nachvollziehbar
getrennt gehalten (Rohquelle, normalisierte Daten, Aufbereitung).
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping

#: Erlaubte Auspraegungen der Anforderungsart (Spiegel von RequirementKind).
REQUIREMENT_KINDS: frozenset[str] = frozenset({"Pflicht", "Wunsch"})
#: Erlaubte Auspraegungen des Profilabgleichs (Spiegel von RequirementStatus).
REQUIREMENT_STATUSES: frozenset[str] = frozenset(
    {"erfuellt", "nicht erfuellt", "unbewertet"}
)


class DetailSourceKind(str, Enum):
    """Herkunft der aufbereiteten Detailfelder.

    Attribute:
        MANUAL: manuell erfasste Stelle ohne importierten Anzeigentext.
        FILE_IMPORT: Detail aus einer lokal importierten HTML-/JSON-Datei.
        CRAWL: Detail aus einem Phase-2-Crawl-Ergebnis.
        EXCEL: Detail aus dem Excel-Bestand (Stellenhistorie).
    """

    MANUAL = "manuell"
    FILE_IMPORT = "dateiimport"
    CRAWL = "crawl"
    EXCEL = "excel"

    @classmethod
    def from_value(cls, value: str) -> "DetailSourceKind":
        """Liefert die Herkunft zu ihrem Speicherwert.

        Args:
            value: gespeicherter Wert, z. B. 'crawl'.

        Returns:
            Der passende Enum-Wert.

        Raises:
            ValueError: Wenn der Wert keiner Herkunft entspricht.
        """
        for member in cls:
            if member.value == value:
                return member
        raise ValueError(f"Unbekannte Detail-Herkunft: {value!r}")


@dataclass(frozen=True)
class JobRequirement:
    """Eine gelesene Anforderung der Stelle fuer Detailfenster und Pack.

    Args:
        text: Wortlaut der Anforderung (immer noch untrusted).
        kind: ``Pflicht`` oder ``Wunsch``.
        category: Kategorie des Abgleichs, z. B. ``Abschluss``.
        status: Ergebnis des Profilabgleichs; ``unbewertet`` ohne Profil.
        evidence: Profilsignal, das die Anforderung erfuellt, sonst leer.
    """

    text: str
    kind: str = "Wunsch"
    category: str = "allgemein"
    status: str = "unbewertet"
    evidence: str = ""

    def to_dict(self) -> dict[str, str]:
        """Zeigt die Anforderung als dict mit reinen Textwerten."""
        return {
            "text": self.text,
            "kind": self.kind,
            "category": self.category,
            "status": self.status,
            "evidence": self.evidence,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "JobRequirement":
        """Baut die Anforderung aus einem gespeicherten dict.

        Args:
            payload: gespeicherte Anforderung (Schluessel wie in ``to_dict``).

        Returns:
            Die validierte Anforderung.

        Raises:
            ValueError: Wenn ``text`` fehlt oder kind/status unbekannte Werte
                hat (Beschädigung statt stiller Toleranz).
        """
        text = str(payload.get("text") or "").strip()
        if not text:
            raise ValueError("Anforderung ohne Text")
        kind = str(payload.get("kind") or "Wunsch")
        if kind not in REQUIREMENT_KINDS:
            raise ValueError(f"Unbekannte Anforderungsart: {kind!r}")
        status = str(payload.get("status") or "unbewertet")
        if status not in REQUIREMENT_STATUSES:
            raise ValueError(f"Unbekannter Abgleichstatus: {status!r}")
        return cls(
            text=text,
            kind=kind,
            category=str(payload.get("category") or "allgemein"),
            status=status,
            evidence=str(payload.get("evidence") or ""),
        )


@dataclass(frozen=True)
class JobDetail:
    """Strukturiertes Stellendetail genau einer Bewerbung.

    Args:
        application_id: Bewerbung, zu der das Detail gehoert.
        description: bereinigter Beschreibungstext der Anzeige (untrusted).
        requirements: gelesene Anforderungen in Lesereihenfolge.
        tasks: Aufgabenabschnitt, sonst leer.
        contact: Ansprechpartner oder Kontaktweg, sonst leer.
        deadline: Bewerbungsfrist als ISO-Datum, sonst leer.
        route: Bewerbungsroute als lesbarer Text, sonst leer.
        source_kind: Herkunft der Detailfelder.
        warnings: Hinweise zur Aufbereitung (z. B. Injection-Verdaacht).
        created_at: Zeitstempel der Anlage, leer vor dem ersten Speichern.
        updated_at: Zeitstempel der letzten Aenderung, leer vor dem Speichern.
    """

    application_id: int
    description: str = ""
    requirements: tuple[JobRequirement, ...] = ()
    tasks: str = ""
    contact: str = ""
    deadline: str = ""
    route: str = ""
    source_kind: DetailSourceKind = DetailSourceKind.MANUAL
    warnings: tuple[str, ...] = ()
    created_at: str = ""
    updated_at: str = ""

    @property
    def gaps(self) -> tuple[JobRequirement, ...]:
        """Anforderungen, die laut Profilabgleich noch offen sind."""
        return tuple(
            requirement
            for requirement in self.requirements
            if requirement.status == "nicht erfuellt"
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialisiert das Detail fuer JSON (job.json, job_details-Tabelle)."""
        return {
            "application_id": self.application_id,
            "description": self.description,
            "requirements": [
                requirement.to_dict() for requirement in self.requirements
            ],
            "tasks": self.tasks,
            "contact": self.contact,
            "deadline": self.deadline,
            "route": self.route,
            "source_kind": self.source_kind.value,
            "warnings": list(self.warnings),
        }

    @classmethod
    def from_dict(
        cls,
        payload: Mapping[str, Any],
        *,
        application_id: int | None = None,
        created_at: str = "",
        updated_at: str = "",
    ) -> "JobDetail":
        """Baut das Detail aus einem gespeicherten dict.

        Args:
            payload: gespeicherte Detailstruktur.
            application_id: Bewerbungsbezug; Standard ist der Wert aus dem
                payload (Pflicht, wenn er dort fehlt).
            created_at: gelesener Anlage-Zeitstempel der Tabelle.
            updated_at: gelesener Aenderungs-Zeitstempel der Tabelle.

        Returns:
            Das validierte Stellendetail.

        Raises:
            ValueError: Wenn kein application_id bestimmbar ist, die
                Anforderungen keine Liste/Objekte sind oder eine Anforderung
                ungueltig ist.
        """
        raw_id = payload.get("application_id", application_id)
        if raw_id is None:
            raise ValueError("Stellendetail ohne application_id")
        try:
            resolved_id = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"application_id ist keine Zahl: {raw_id!r}"
            ) from exc
        raw_requirements = payload.get("requirements") or []
        if not isinstance(raw_requirements, list):
            raise ValueError("requirements ist keine Liste")
        requirements: list[JobRequirement] = []
        for entry in raw_requirements:
            if not isinstance(entry, Mapping):
                raise ValueError(
                    f"Anforderung ist kein Objekt: {entry!r}"
                )
            requirements.append(JobRequirement.from_dict(entry))
        raw_warnings = payload.get("warnings") or []
        if not isinstance(raw_warnings, list):
            raise ValueError("warnings ist keine Liste")
        try:
            source_kind = DetailSourceKind.from_value(
                str(payload.get("source_kind") or DetailSourceKind.MANUAL.value)
            )
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
        return cls(
            application_id=resolved_id,
            description=str(payload.get("description") or ""),
            requirements=tuple(requirements),
            tasks=str(payload.get("tasks") or ""),
            contact=str(payload.get("contact") or ""),
            deadline=str(payload.get("deadline") or ""),
            route=str(payload.get("route") or ""),
            source_kind=source_kind,
            warnings=tuple(str(warning) for warning in raw_warnings),
            created_at=created_at,
            updated_at=updated_at,
        )
