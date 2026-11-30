"""Kandidatenprofil als konfigurierbare Fachlichkeit (T06, tasks/PHASE2.md).

Das Profil bildet den Teil des bisherigen ChatGPT-Prompts ab, der Aussagen
ueber den Kandidaten traegt: Abschluesse mit Status, Werkzeuge und
Faehigkeiten, Zielrollen, Regionen in Rangfolge, ausgeschlossene Arbeitgeber,
Erfahrungsjahre und vorhandene Nachweise/Zertifikate.

Alles ist reine Datenkonfiguration: Die harten Regeln (Gate, Fit-Klassen)
stehen in ``jobcockpit.matching`` und lesen dieses Profil, statt Aussagen im
Code zu verdrahten. Das Modul ist UI-, persistenz- und netzwerkfrei; das
Einlesen der JSON-Datei uebernimmt ``jobcockpit.candidate.profile_file``.

Fachliche Randbedingung aus AGENTS.md: Das Profil enthaelt
personenbezogene Daten und darf niemals eingecheckt werden. Die Datei liegt
in ``data/profile.json`` und ist bereits durch ``.gitignore`` ausgeschlossen.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Any, Optional

#: Format fuer "erwartet bis Monat/Jahr" (PHASE2.md).
EXPECTED_BY_PATTERN = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

#: Normalisierungstabelle nach casefold(); casefold wandelt ß bereits zu ss.
_UMLAUT_FOLD = str.maketrans(
    {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "Ä": "ae",
        "Ö": "oe",
        "Ü": "ue",
    }
)


def fold(value: str) -> str:
    """Normalisiert Profiltext fuer vergleichbare Zuordnungen.

    Args:
        value: Beliebiger Rohtext (Abschlussname, Werkzeug, Ort, Firma).

    Returns:
        Kleingeschriebener Text mit aufgelosten Umlauten (ae/oe/ue/ss) und
        auf einfache Leerzeichen komprimierten Whitespace-Folgen.
    """
    return " ".join(value.casefold().translate(_UMLAUT_FOLD).split())


class DegreeStatus(Enum):
    """Status eines Abschlusses im Kandidatenprofil (PHASE2.md).

    Attribute:
        ABGESCHLOSSEN: Der Abschluss liegt vor.
        ERWARTET: Der Abschluss wird bis zu einem Monat/Jahr erwartet
            (``expected_by`` im Format ``YYYY-MM``).
    """

    ABGESCHLOSSEN = "abgeschlossen"
    ERWARTET = "erwartet"


@dataclass(frozen=True)
class Degree:
    """Ein Abschluss des Kandidaten mit Status.

    Attribute:
        name: Abschlussbezeichnung, z. B. 'Master Maschinenbau'.
        status: abgeschlossen oder erwartet.
        expected_by: Erwarteter Abschlussmonat im Format 'YYYY-MM'; nur bei
            status ERWARTET erlaubt und dort Pflicht.
    """

    name: str = ""
    status: DegreeStatus = DegreeStatus.ABGESCHLOSSEN
    expected_by: Optional[str] = None

    def __post_init__(self) -> None:
        """Validiert Abschlussname und das Format von expected_by.

        Raises:
            ValueError: Bei leerem Namen, fehlendem expected_by bei
                ERWARTET, expected_by bei ABGESCHLOSSEN oder falschem Format.
        """
        if not self.name.strip():
            raise ValueError("Degree.name darf nicht leer sein")
        if self.status is DegreeStatus.ERWARTET:
            if not self.expected_by:
                raise ValueError(
                    f"Degree {self.name!r}: status ERWARTET erwartet "
                    "expected_by im Format YYYY-MM"
                )
            if not EXPECTED_BY_PATTERN.match(self.expected_by):
                raise ValueError(
                    f"Degree {self.name!r}: expected_by muss YYYY-MM sein, "
                    f"ist {self.expected_by!r}"
                )
        elif self.expected_by:
            raise ValueError(
                f"Degree {self.name!r}: expected_by ist nur bei status "
                "ERWARTET erlaubt"
            )

    def is_completed_as_of(self, day: date) -> bool:
        """Prueft, ob der Abschluss an diesem Tag bereits vorliegt.

        Ein erwarteter Abschluss zaehlt ab dem ersten Tag des erwarteten
        Monats als vorhanden; vorher fehlt er. Das ist die Grundlage fuer
        das harte Gate ('heute noch fehlender Abschluss').

        Args:
            day: Referenzdatum (typisch: heute).

        Returns:
            True, wenn der Abschluss an diesem Tag vorliegt.
        """
        if self.status is DegreeStatus.ABGESCHLOSSEN:
            return True
        assert self.expected_by is not None  # durch __post_init__ gesichert
        year, month = (int(part) for part in self.expected_by.split("-"))
        return date(year, month, 1) <= day

    def to_dict(self) -> dict[str, Any]:
        """Wandelt den Abschluss in ein JSON-freundliches Dict um.

        Returns:
            Dict mit name, status (Enum-Code) und expected_by.
        """
        return {
            "name": self.name,
            "status": self.status.value,
            "expected_by": self.expected_by,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Degree":
        """Erzeugt einen Abschluss aus einem Dict.

        Args:
            data: Dict mit optionalem Schluessel ``status`` (Enum-Code).

        Returns:
            Neues Degree-Objekt.

        Raises:
            ValueError: Bei unbekanntem status oder ungueltigen Feldern
                (weitergereicht aus ``__post_init__``).
        """
        raw_status = data.get("status", DegreeStatus.ABGESCHLOSSEN.value)
        try:
            status = DegreeStatus(raw_status)
        except ValueError as exc:
            raise ValueError(
                f"Degree.status: unbekannter Wert {raw_status!r}"
            ) from exc
        return cls(
            name=str(data.get("name", "")),
            status=status,
            expected_by=(
                None
                if data.get("expected_by") in (None, "")
                else str(data["expected_by"])
            ),
        )


def _as_tuple(value: Any, field_name: str) -> tuple[str, ...]:
    """Normalisiert ein JSON-Feld zu einem Tuple von Strings.

    Args:
        value: None, eine Sequenz von Werten oder ein einzelner String.
        field_name: Feldname fuer praezise Fehlermeldungen.

    Returns:
        Tuple der Werte als Strings; None ergibt ein leeres Tuple.

    Raises:
        TypeError: Wenn value ein String statt einer Liste ist oder keine
            Sequenz ist.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        raise TypeError(
            f"Kandidatenprofil.{field_name}: erwartet eine Liste, kein String"
        )
    try:
        return tuple(str(item) for item in value)
    except TypeError as exc:
        raise TypeError(
            f"Kandidatenprofil.{field_name}: erwartet eine Liste von Werten"
        ) from exc


def _as_degree_tuple(value: Any) -> tuple[Degree, ...]:
    """Normalisiert das JSON-Feld ``degrees`` zu einem Degree-Tuple.

    Args:
        value: None oder eine Liste von Abschluss-Dicts.

    Returns:
        Tuple der Abschluesse; None ergibt ein leeres Tuple.

    Raises:
        TypeError: Wenn value ein String oder ein Listenelement kein Dict ist.
    """
    if value is None:
        return ()
    if isinstance(value, str) or not hasattr(value, "__iter__"):
        raise TypeError("Kandidatenprofil.degrees: erwartet eine Liste von Objekten")
    items: list[Degree] = []
    for item in value:
        if not isinstance(item, dict):
            raise TypeError(
                "Kandidatenprofil.degrees: jedes Element muss ein Objekt sein"
            )
        items.append(Degree.from_dict(item))
    return tuple(items)


@dataclass
class CandidateProfile:
    """Lokales Kandidatenprofil fuer Gate, Fit-Klassen und Tagesbericht.

    Attribute:
        name: Anzeigename des Profils (z. B. 'Standard').
        degrees: Abschluesse mit Status.
        credentials: Vorhandene Nachweise und Zertifikate (z. B.
            'Sachkundenachweis').
        tools: Werkzeuge, z. B. Creo, Ansys.
        skills: Faehigkeiten, z. B. FEM, Toleranzrechnung.
        target_roles: Zielrollen laut Nutzer.
        regions: Regionen in Rangfolge (Index 0 = bevorzugt).
        excluded_employers: Ausdrueckliche Nutzerentscheidung; nur der Nutzer
            aendert die Liste (PHASE2.md).
        experience_years: Berufserfahrung in Jahren (0..60).
        notes: Freier Hinweis.
    """

    name: str = "Standard"
    degrees: tuple[Degree, ...] = field(default_factory=tuple)
    credentials: tuple[str, ...] = field(default_factory=tuple)
    tools: tuple[str, ...] = field(default_factory=tuple)
    skills: tuple[str, ...] = field(default_factory=tuple)
    target_roles: tuple[str, ...] = field(default_factory=tuple)
    regions: tuple[str, ...] = field(default_factory=tuple)
    excluded_employers: tuple[str, ...] = field(default_factory=tuple)
    experience_years: float = 0.0
    notes: Optional[str] = None

    def __post_init__(self) -> None:
        """Validiert den Erfahrungswert.

        Raises:
            ValueError: Wenn experience_years ausserhalb 0..60 liegt.
        """
        if self.experience_years < 0 or self.experience_years > 60:
            raise ValueError(
                "Kandidatenprofil.experience_years muss zwischen 0 und 60 "
                f"liegen, ist {self.experience_years}"
            )

    def degree_matching(self, term: str) -> Optional[Degree]:
        """Findet den Abschluss, der einen Suchbegriff enthaelt.

        Args:
            term: Abschlussbegriff, z. B. 'Master' oder 'Masterarbeit'.

        Returns:
            Der erste passende Abschluss oder None, wenn kein Abschluss den
            Begriff enthaelt.
        """
        needle = fold(term)
        if not needle:
            return None
        for degree in self.degrees:
            if needle in fold(degree.name):
                return degree
        return None

    def has_completed_degree(self, term: str, as_of: date) -> bool:
        """Prueft, ob ein Abschluss mit diesem Begriff heute vorliegt.

        Args:
            term: Abschlussbegriff, z. B. 'Master'.
            as_of: Referenzdatum (typisch: heute).

        Returns:
            True nur, wenn ein passender Abschluss an diesem Tag bereits
            abgeschlossen ist.
        """
        degree = self.degree_matching(term)
        return degree is not None and degree.is_completed_as_of(as_of)

    def holds_credential(self, term: str) -> bool:
        """Prueft, ob ein Nachweis/Zertifikat im Profil steht.

        Args:
            term: Nachweisbegriff, z. B. 'Sachkundenachweis'.

        Returns:
            True, wenn ein profilierter Nachweis den Begriff enthaelt.
        """
        needle = fold(term)
        if not needle:
            return False
        return any(needle in fold(item) for item in self.credentials)

    def region_rank(self, location: Optional[str]) -> Optional[int]:
        """Liefert den Rang der Region einer Stelle.

        Args:
            location: Stellenort oder None.

        Returns:
            Index der ersten treffenden Region (0 = bevorzugt) oder None,
            wenn keine Region passt bzw. kein Ort bekannt ist.
        """
        if not location:
            return None
        for index, region in enumerate(self.regions):
            if fold(region) and fold(region) in fold(location):
                return index
        return None

    def to_dict(self) -> dict[str, Any]:
        """Wandelt das Profil in ein JSON-freundliches Dict um.

        Returns:
            Dict mit allen Feldern; Abschluesse als Dicts.
        """
        return {
            "name": self.name,
            "degrees": [degree.to_dict() for degree in self.degrees],
            "credentials": list(self.credentials),
            "tools": list(self.tools),
            "skills": list(self.skills),
            "target_roles": list(self.target_roles),
            "regions": list(self.regions),
            "excluded_employers": list(self.excluded_employers),
            "experience_years": self.experience_years,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CandidateProfile":
        """Erzeugt ein Kandidatenprofil aus einem Dict.

        Args:
            data: Dict mit den Schluesseln des Modells; optionale Schluessel
                duerfen fehlen.

        Returns:
            Neues CandidateProfile-Objekt.

        Raises:
            ValueError: Wenn experience_years keine Zahl ist oder ausserhalb
                des Bereichs liegt, oder ein Abschluss ungueltig ist.
            TypeError: Wenn Listenfelder Strings statt Listen sind.
        """
        raw_years = data.get("experience_years", 0.0)
        if isinstance(raw_years, bool) or not isinstance(raw_years, (int, float)):
            raise ValueError(
                "Kandidatenprofil.experience_years muss eine Zahl sein, "
                f"ist {raw_years!r}"
            )
        return cls(
            name=str(data.get("name", "Standard")),
            degrees=_as_degree_tuple(data.get("degrees")),
            credentials=_as_tuple(data.get("credentials"), "credentials"),
            tools=_as_tuple(data.get("tools"), "tools"),
            skills=_as_tuple(data.get("skills"), "skills"),
            target_roles=_as_tuple(data.get("target_roles"), "target_roles"),
            regions=_as_tuple(data.get("regions"), "regions"),
            excluded_employers=_as_tuple(
                data.get("excluded_employers"), "excluded_employers"
            ),
            experience_years=float(raw_years),
            notes=(None if data.get("notes") in (None, "") else str(data["notes"])),
        )
