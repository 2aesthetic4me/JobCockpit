"""CV-Auswahl und Sortierung aus dem Master-JSON ohne neue Formulierungen (T11).

Das LLM darf fuer den Lebenslauf nur **auswaehlen und ordnen**: welche
Eintraege aus ``experience``, ``education``, ``competencies`` und ``tools``
in welcher Reihenfolge gedruckt werden. Es darf keine Texte schreiben. Der
Wrapper baut die Druckdaten deshalb ausschliesslich aus den Originalwerten
des Master-JSONs; der LLM-Beitrag sind ausschliesslich Ganzzahl-Indizes.

Sprache (DE/EN) folgt der Stellensprache; das Master-JSON muss in derselben
Sprache vorliegen.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Mapping

from jobcockpit.application_pack.exceptions import CvSelectionError

if TYPE_CHECKING:
    from jobcockpit.application_pack.master_profile import CvMasterProfile

#: Master-Bereiche, die der Auswahl/Sortierung unterliegen.
SELECTABLE_SECTIONS: tuple[str, ...] = (
    "experience",
    "education",
    "competencies",
    "tools",
)


class CvLanguage(Enum):
    """Sprache des Lebenslaufs.

    Werte:
        DE: Deutsch (Master ``CV_Masterprofil_DE_v4``).
        EN: Englisch (Master ``CV_Masterprofil_EN_v1``).
    """

    DE = "de"
    EN = "en"

    @classmethod
    def from_value(cls, value: str) -> "CvLanguage":
        """Waehlt die Sprache aus einem Stellensprachen-Kuerzel.

        Args:
            value: Sprachkuerzel wie 'de', 'DE', 'en' oder 'en-US'.

        Returns:
            CvLanguage.DE oder CvLanguage.EN.

        Raises:
            CvSelectionError: Sprache nicht eindeutig DE oder EN.
        """
        token = value.strip().lower().replace("_", "-")
        base = token.split("-", 1)[0]
        if base == "de":
            return cls.DE
        if base == "en":
            return cls.EN
        raise CvSelectionError(
            "CV-Sprache ist weder DE noch EN", details=value
        )


@dataclass(frozen=True)
class CvSelection:
    """Auswahl und Reihenfolge der Master-Eintraege pro Bereich.

    Jeder Tuple-Eintrag ist ein Index in die entsprechende Master-Liste.
    Ein Bereich darf gekuerzt werden (Auswahl); erfundene Texte gibt es nicht.

    Attribute:
        language: Sprache des gewuenschten Lebenslaufs.
        experience_order: Indizes in ``experience`` in gewuenschter Reihenfolge.
        education_order: Indizes in ``education``.
        competency_order: Indizes in ``competencies``.
        tool_order: Indizes in ``tools``.
    """

    language: CvLanguage
    experience_order: tuple[int, ...] = ()
    education_order: tuple[int, ...] = ()
    competency_order: tuple[int, ...] = ()
    tool_order: tuple[int, ...] = ()

    def order_for(self, section: str) -> tuple[int, ...]:
        """Liefert die Bestell-Indizes eines Bereichs.

        Args:
            section: Bereichsname (experience, education, competencies,
                tools).

        Returns:
            Indizes-Tuple dieses Bereichs.

        Raises:
            CvSelectionError: Unbekannter Bereichsname.
        """
        mapping = {
            "experience": self.experience_order,
            "education": self.education_order,
            "competencies": self.competency_order,
            "tools": self.tool_order,
        }
        if section not in mapping:
            raise CvSelectionError(
                "unbekannter CV-Bereich", details=section
            )
        return mapping[section]


def default_selection(language: CvLanguage) -> CvSelection:
    """Erzeugt eine Auswahl, die alle Bereiche in Master-Reihenfolge laesst.

    Args:
        language: Sprache des Lebenslaufs.

    Returns:
        CvSelection mit leeren Bestellungen (Renderer nutzt Masterordnung).
    """
    return CvSelection(language=language)


def parse_cv_selection(payload: Mapping[str, Any]) -> CvSelection:
    """Validiert eine LLM-Auswahl streng (nur Sprache und Ganzzahl-Indizes).

    Args:
        payload: JSON-artige Auswahl mit ``language`` und optional den
            vier ``*_order``-Listen aus eindeutigen, nicht negativen
            Ganzzahlen.

    Returns:
        Validierte ``CvSelection``.

    Raises:
        CvSelectionError: Fehlende Sprache, unbekannte Schluessel, keine
            Listen, keine Ganzzahlen, Duplikate oder negative Indizes.
    """
    if not isinstance(payload, Mapping):
        raise CvSelectionError(
            "CV-Auswahl ist kein JSON-Objekt", details=type(payload).__name__
        )
    if "language" not in payload:
        raise CvSelectionError("CV-Auswahl ohne 'language'")
    language_raw = payload["language"]
    if not isinstance(language_raw, str):
        raise CvSelectionError(
            "CV-Auswahl 'language' muss ein Text sein",
            details=type(language_raw).__name__,
        )
    language = CvLanguage.from_value(language_raw)

    allowed_keys = {"language", "experience_order", "education_order",
                    "competency_order", "tools_order"}
    unknown = sorted(set(payload.keys()) - allowed_keys)
    if unknown:
        raise CvSelectionError(
            "CV-Auswahl mit unbekannten Schluesseln", details=", ".join(unknown)
        )

    fields: dict[str, tuple[int, ...]] = {}
    for key in (
        "experience_order",
        "education_order",
        "competency_order",
        "tools_order",
    ):
        raw = payload.get(key, [])
        if not isinstance(raw, list):
            raise CvSelectionError(
                f"CV-Auswahl '{key}' muss eine Liste sein",
                details=type(raw).__name__,
            )
        indices: list[int] = []
        for item in raw:
            if isinstance(item, bool) or not isinstance(item, int):
                raise CvSelectionError(
                    f"CV-Auswahl '{key}' enthaelt keine Ganzzahl",
                    details=repr(item),
                )
            if item < 0:
                raise CvSelectionError(
                    f"CV-Auswahl '{key}' enthaelt negativen Index",
                    details=str(item),
                )
            indices.append(item)
        if len(set(indices)) != len(indices):
            raise CvSelectionError(
                f"CV-Auswahl '{key}' enthaelt Duplikate"
            )
        fields[key] = tuple(indices)
    return CvSelection(
        language=language,
        experience_order=fields["experience_order"],
        education_order=fields["education_order"],
        competency_order=fields["competency_order"],
        tool_order=fields["tools_order"],
    )


def build_cv_payload(
    master: "CvMasterProfile", selection: CvSelection
) -> dict[str, Any]:
    """Baut die CV-Druckdaten ausschliesslich aus Master-Originalwerten.

    Leere Bestell-Listen bedeuten: Master-Reihenfolge unveraendert uebernehmen.
    Nicht leere Listen filtern und sortieren die Master-Eintraege exakt nach
    den angegebenen Indizes. Texte werden kopiert, nie umformuliert.

    Args:
        master: Validiertes Master-Profil (CvMasterProfile).
        selection: Validierte Auswahl; Sprache muss zur Mastersprache passen.

    Returns:
        Druckdaten mit den Schluesseln ``profile``, ``experience``,
        ``education``, ``competencies`` und ``tools``.

    Raises:
        CvSelectionError: Sprachkonflikt oder Index ausserhalb der
            Master-Liste.
    """
    if selection.language is not master.language:
        raise CvSelectionError(
            "CV-Sprache passt nicht zum Master-Profil",
            details=f"{selection.language.value} != {master.language.value}",
        )
    payload: dict[str, Any] = {"profile": master.data["profile"]}
    for section, target in (
        ("experience", "experience"),
        ("education", "education"),
        ("competencies", "competencies"),
        ("tools", "tools"),
    ):
        entries = master.data[section]
        order = selection.order_for(section)
        if not order:
            payload[target] = list(entries)
            continue
        if max(order) >= len(entries):
            raise CvSelectionError(
                f"CV-Auswahl Index ausserhalb von '{section}'",
                details=f"index {max(order)} >= {len(entries)}",
            )
        payload[target] = [entries[i] for i in order]
    return payload
