"""Deterministische Suchprofil-Filterung mit Treffererklaerung (T02).

Die Filterfunktion ist eine reine Funktion: gleiches Profil plus gleicher
Text ergeben immer dasselbe Ergebnis, ohne Netzwerk, ohne LLM, ohne
Zufall. Behandelt werden (tasks/PHASE2.md, Abschnitt Suchprofile):

- Gross-/Kleinschreibung: wird ignoriert (casefold),
- Umlaute: ä/ae, ö/oe, ü/ue, ß/ss werden auf beide Schreibweisen
  gleich behandelt (Normalisierung),
- Wortgrenzen: Begriffe treffen nur als eigenwoertiges Wort oder als
  durch Nicht-Buchstaben abgegrenzter Wortteil ('CAD' trifft in
  'CAD-Konstrukteur', aber nicht in 'AutoCAD'),
- Synonyme je Gruppe (ODER) und Gruppen-Verknuepfung UND/ODER,
- Ausschluesse, Ortsliste, Mindestbedingungen,
- Treffererklaerung nach dem Muster 'passt wegen: ...'.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from jobcockpit.domain.search_profile import GroupCombination, SearchProfile, TermGroup
from jobcockpit.matching.curated_search import CURATED_PROFILE_NAMES, assess_curated_role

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


def normalize_text(text: str) -> str:
    """Normalisiert Text fuer vergleichbares Wortgrenzen-Matching.

    Args:
        text: Beliebiger Rohtext (Stellentext, Begriff, Ort).

    Returns:
        Kleingeschriebener Text mit aufgelosten Umlauten
        (ae/oe/ue/ss); damit sind 'Mädchen' und 'Maedchen' bzw.
        'Schweißen' und 'Schweissen' vergleichbar.
    """
    return text.casefold().translate(_UMLAUT_FOLD)


def _term_pattern(term: str) -> re.Pattern[str] | None:
    """Baut den Wortgrenzen-Regex fuer einen einzelnen Suchbegriff.

    Args:
        term: Roher Suchbegriff (mehrwortig erlaubt; interne Leerzeichen
            werden zu beliebig viel Whitespace).

    Returns:
        Kompilierter Regex mit Wortgrenzen, oder None, wenn der Begriff
        nur aus Leerzeichen besteht.
    """
    normalized = normalize_text(term)
    parts = normalized.split()
    if not parts:
        return None
    body = r"\s+".join(re.escape(part) for part in parts)
    return re.compile(rf"(?<!\w){body}(?!\w)", re.UNICODE)


def contains_term(text: str, term: str) -> bool:
    """Prueft, ob ein Begriff in einem Text als eigenwoertiges Wort steht.

    Args:
        text: Zu durchsuchender Text (z. B. Stellentitel plus -text).
        term: Suchbegriff; Gross-/Kleinschreibung und Umlautschreibweise
            sind egal, Wortgrenzen werden eingehalten.

    Returns:
        True bei mindestens einem Treffer mit Wortgrenze.
    """
    pattern = _term_pattern(term)
    if pattern is None:
        return False
    return pattern.search(normalize_text(text)) is not None


@dataclass(frozen=True)
class FilterResult:
    """Ergebnis einer Suchprofil-Pruefung mit menschlicher Begruendung.

    Attribute:
        matched: True, wenn die Stelle zum Profil passt.
        reason: Menschenlesbare Erklaerung ('passt wegen: ...' oder
            Begruendung der Ablehnung).
        matched_terms: Gefundene Synonyme je getroffener Gruppe, in
            Profilreihenfolge.
        excluded_by: Treffer auf Ausschlussbegriffe (leer ohne Ausschluss).
        missing: Fehlende Pflichtstuecke (Gruppen, Mindestbedingungen, Ort).
    """

    matched: bool
    reason: str
    matched_terms: tuple[str, ...] = ()
    excluded_by: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()


def _group_label(group: TermGroup, index: int) -> str:
    """Liefert einen stabilen Anzeigenamen fuer eine Begriffsgruppe.

    Args:
        group: Die Begriffsgruppe.
        index: Laufnummer der Gruppe (0-basiert) als Rueckfallebene.

    Returns:
        Gruppenlabel oder 'Gruppe N', falls kein Label gesetzt ist.
    """
    return group.label if group.label else f"Gruppe {index + 1}"


def _first_group_hit(group: TermGroup, text: str) -> str | None:
    """Findet den ersten Synonym-Treffer einer Gruppe im Text.

    Args:
        group: Die Begriffsgruppe (Reihenfolge der Synonyme ist deterministisch).
        text: Normalisierter oder Rohtext des Stellenangebots.

    Returns:
        Der erste treffende Begriff oder None bei keinem Treffer.
    """
    for term in group.terms:
        if contains_term(text, term):
            return term
    return None


def apply_search_profile(
    profile: SearchProfile,
    text: str,
    location: str | None = None,
    *,
    title: str | None = None,
) -> FilterResult:
    """Prueft ein Stellenangebot deterministisch gegen ein Suchprofil.

    Reihenfolge der Pruefungen: Aktiv-Schalter, leeres Profil,
    Ausschlussbegriffe, Begriffsgruppen (UND/ODER), Mindestbedingungen,
    Ortsliste. Jede Ablehnung und jeder Treffer wird begruendet.

    Args:
        profile: Das anzuwendende Suchprofil.
        text: Suchbarer Text des Stellenangebots (Titel + Beschreibung).
        location: Stellenort oder None, wenn unbekannt.
        title: Exakter Stellentitel fuer die vier kuratierten Profile.

    Returns:
        FilterResult mit matched, reason und Detaillisten.
    """
    if not profile.active:
        return FilterResult(
            matched=False,
            reason=f"Suchprofil '{profile.name}' ist deaktiviert.",
        )

    if profile.is_empty():
        return FilterResult(
            matched=False,
            reason=(
                "Leeres Suchprofil: keine Begriffsgruppen definiert, "
                "daher kann nichts passen."
            ),
        )

    if profile.name in CURATED_PROFILE_NAMES and title is not None:
        decision = assess_curated_role(profile.name, title, text)
        if not decision.accepted:
            return FilterResult(matched=False, reason=f"Rollenfilter: {decision.reason}")
        # Diese Kategorien brauchen wenigstens ein fachlich relevantes
        # Wort im Titel; ein CAD-Tool im Footer reicht nicht als Match.
        if not any(
            contains_term(title, term)
            for group in profile.term_groups
            for term in group.terms
        ):
            return FilterResult(
                matched=False,
                reason="Rollenfilter: keine passende Berufsbezeichnung im Titel",
            )

    excluded = tuple(
        term for term in profile.exclude_terms if contains_term(text, term)
    )
    if excluded:
        return FilterResult(
            matched=False,
            reason="ausgeschlossen wegen: " + ", ".join(excluded),
            excluded_by=excluded,
        )

    matched_terms: list[str] = []
    missing_groups: list[str] = []
    group_text = (
        f"{title}\n{text}"
        if profile.name in CURATED_PROFILE_NAMES and title is not None
        else text
    )
    for index, group in enumerate(profile.term_groups):
        hit = _first_group_hit(group, group_text)
        if hit is None:
            missing_groups.append(_group_label(group, index))
        else:
            matched_terms.append(hit)

    group_ok = bool(matched_terms)
    if profile.group_combination is GroupCombination.ALL:
        group_ok = not missing_groups

    if not group_ok:
        if profile.group_combination is GroupCombination.ALL:
            detail = "keine Gruppe ohne Treffer erlaubt; ohne Treffer: " + ", ".join(
                missing_groups
            )
        else:
            detail = "kein Begriff einer Gruppe getroffen"
        return FilterResult(
            matched=False,
            reason="passt nicht: " + detail,
            matched_terms=tuple(matched_terms),
            missing=tuple(missing_groups),
        )

    missing_conditions = tuple(
        condition
        for condition in profile.minimum_conditions
        if not contains_term(text, condition)
    )
    if missing_conditions:
        return FilterResult(
            matched=False,
            reason="Mindestbedingungen nicht erfuellt: "
            + ", ".join(missing_conditions),
            matched_terms=tuple(matched_terms),
            missing=missing_conditions,
        )

    if profile.locations:
        location_ok = location is not None and any(
            contains_term(location, place) for place in profile.locations
        )
        if not location_ok:
            return FilterResult(
                matched=False,
                reason="Ort passt nicht: erwartet "
                + ", ".join(profile.locations)
                + (f", gefunden {location!r}" if location else ", kein Ort bekannt"),
                matched_terms=tuple(matched_terms),
                missing=profile.locations,
            )

    return FilterResult(
        matched=True,
        reason="passt wegen: "
        + "; ".join(f"Treffer '{term}'" for term in matched_terms),
        matched_terms=tuple(matched_terms),
    )
