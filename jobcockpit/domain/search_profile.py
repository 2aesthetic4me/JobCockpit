"""Suchprofile fuer die Stellensuche (T02, tasks/PHASE2.md).

Ein Suchprofil bündelt:

- Begriffsgruppen: jede Gruppe ist eine ODER-Liste von Synonymen;
  zwischen den Gruppen ist UND/ODER einstellbar (GroupCombination),
- Ausschlussbegriffe,
- Ortsliste (einfache Liste, kein Radius),
- Mindestbedingungen (z. B. 'Vollzeit'),
- Aktiv-Schalter.

Das Modul ist rein fachlich: Es enthaelt keine Filterlogik (die sitzt in
jobcockpit.matching) und keine Persistenz. Die Persistenz uebernimmt
jobcockpit.storage.search_profiles (Tabelle search_profiles, Schema V5).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class GroupCombination(Enum):
    """Verknuepfung mehrerer Begriffsgruppen miteinander.

    Attribute:
        ALL: UND-Verknuepfung; jede Gruppe muss mindestens einen Treffer haben.
        ANY: ODER-Verknuepfung; mindestens eine Gruppe muss treffen.
    """

    ALL = "all"
    ANY = "any"


@dataclass(frozen=True)
class TermGroup:
    """Eine Begriffsgruppe: ODER-Liste gleichwertiger Suchbegriffe.

    Attribute:
        label: Lesbarer Gruppenname, z. B. 'Berufsbezeichnung'.
        terms: Synonyme innerhalb der Gruppe; die Gross-/Kleinschreibung ist
            fachlich egal, die Filterung normalisiert.
    """

    label: str = ""
    terms: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Wandelt die Gruppe in ein Dict um.

        Returns:
            Dict mit label und terms (terms als Liste fuer JSON-Freundlichkeit).
        """
        return {"label": self.label, "terms": list(self.terms)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TermGroup":
        """Erzeugt eine TermGroup aus einem Dict.

        Args:
            data: Dict mit optionalen Schluesseln label und terms.

        Returns:
            Neue TermGroup-Instanz.

        Raises:
            TypeError: Wenn terms keine Liste/Sequenz von Strings ist.
        """
        raw_terms = data.get("terms", ())
        if isinstance(raw_terms, str):
            raise TypeError("TermGroup.terms muss eine Liste von Begriffen sein")
        return cls(
            label=str(data.get("label", "")),
            terms=tuple(str(term) for term in raw_terms),
        )


def _as_term_tuple(value: Any) -> tuple[str, ...]:
    """Normalisiert ein Dict-/JSON-Feld zu einem Tuple von Strings.

    Args:
        value: None, eine Sequenz von Begriffen oder ein einzelner String.

    Returns:
        Tuple der Begriffe; None ergibt ein leeres Tuple.

    Raises:
        TypeError: Wenn value keine Sequenz von Strings ist.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        raise TypeError("Erwartet eine Liste von Begriffen, kein einzelner String")
    return tuple(str(item) for item in value)


#: Standard-Abfragebegriffe der API-Quellen (T34). Ein Suchprofil kann eigene
#: Begriffe setzen; ohne eigene Begriffe greift diese Vorgabe.
DEFAULT_QUERY_TERMS: tuple[str, ...] = (
    "Berechnungsingenieur",
    "CAE",
    "FEM",
    "Simulation",
    "Strukturmechanik",
    "CFD",
    "Konstruktionsingenieur",
    "Entwicklungsingenieur",
    "Mechanical Engineer",
    "Simulation Engineer",
)


@dataclass
class SearchProfile:
    """Ein benanntes Suchprofil mit Begriffsgruppen und Mindestbedingungen.

    Attribute:
        id: Optionaler Persistenzschluessel (None, solange das Profil nicht
            in der Datenbank liegt).
        name: Eindeutiger Profilname, z. B. 'Konstrukteur / CAD'.
        term_groups: Begriffsgruppen; jede Gruppe trifft, wenn mindestens
            ein Synonym im Stellentext vorkommt.
        group_combination: UND (ALL) oder ODER (ANY) ueber die Gruppen.
        exclude_terms: Ausschlussbegriffe; einer davon schliesst die Stelle aus.
        locations: Einfache Ortsliste; nicht-leer verlangt einen Treffer
            im Stellenort.
        minimum_conditions: Mindestbedingungen (z. B. 'Vollzeit'), die im
            Stellentext erscheinen muessen.
        query_terms: Abfragebegriffe, mit denen API- und Feed-Quellen
            tatsächlich angefragt werden (T34). Leer bedeutet: die Engine
            nutzt DEFAULT_QUERY_TERMS.
        active: False deaktiviert das Profil komplett.
    """

    id: Optional[int] = None
    name: str = ""
    term_groups: tuple[TermGroup, ...] = field(default_factory=tuple)
    group_combination: GroupCombination = GroupCombination.ALL
    exclude_terms: tuple[str, ...] = field(default_factory=tuple)
    locations: tuple[str, ...] = field(default_factory=tuple)
    minimum_conditions: tuple[str, ...] = field(default_factory=tuple)
    query_terms: tuple[str, ...] = field(default_factory=tuple)
    active: bool = True

    def is_empty(self) -> bool:
        """True, wenn das Profil keine Begriffsgruppen definiert.

        Returns:
            True bei leerer Gruppenliste; ein solches Profil kann fachlich
            nicht treffen (die Filterfunktion begruendet das).
        """
        return not self.term_groups

    def resolved_query_terms(self) -> tuple[str, ...]:
        """Liefert die Abfragebegriffe, mit denen Quellen angefragt werden.

        Eigene Begriffe haben Vorrang; ohne eigene Begriffe gilt die
        Vorgabeliste DEFAULT_QUERY_TERMS (T34). Leere oder nur aus
        Leerzeichen bestehende Begriffe werden entfernt.

        Returns:
            Tuple nicht-leerer Begriffe in Reihenfolge; nie leer.
        """
        cleaned = tuple(term.strip() for term in self.query_terms if term.strip())
        return cleaned or DEFAULT_QUERY_TERMS

    def to_dict(self) -> dict[str, Any]:
        """Wandelt das Profil in ein JSON-freundliches Dict um.

        Returns:
            Dict mit allen Feldern; Gruppen als Dicts, Enums als Codes.
        """
        return {
            "id": self.id,
            "name": self.name,
            "term_groups": [group.to_dict() for group in self.term_groups],
            "group_combination": self.group_combination.value,
            "exclude_terms": list(self.exclude_terms),
            "locations": list(self.locations),
            "minimum_conditions": list(self.minimum_conditions),
            "query_terms": list(self.query_terms),
            "active": self.active,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SearchProfile":
        """Erzeugt ein Suchprofil aus einem Dict.

        Args:
            data: Dict mit den Schluesseln des Modells; optionale Schluessel
                duerfen fehlen.

        Returns:
            Neues SearchProfile-Objekt.

        Raises:
            ValueError: Wenn group_combination kein bekannter Code ist.
            TypeError: Wenn terms/Listenfelder keine Listen von Strings sind.
        """
        combination_value = data.get("group_combination", GroupCombination.ALL.value)
        try:
            combination = GroupCombination(combination_value)
        except ValueError as exc:
            raise ValueError(
                f"SearchProfile.group_combination: unbekannter Wert "
                f"{combination_value!r}"
            ) from exc
        return cls(
            id=data.get("id"),
            name=str(data.get("name", "")),
            term_groups=tuple(
                TermGroup.from_dict(group) for group in data.get("term_groups", ())
            ),
            group_combination=combination,
            exclude_terms=_as_term_tuple(data.get("exclude_terms")),
            locations=_as_term_tuple(data.get("locations")),
            minimum_conditions=_as_term_tuple(data.get("minimum_conditions")),
            query_terms=_as_term_tuple(data.get("query_terms")),
            active=bool(data.get("active", True)),
        )
