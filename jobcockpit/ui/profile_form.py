"""Reine Hilfsfunktionen für das Suchprofil-Bearbeitungsformular (T51).

Das Bearbeiten-Formular in ``jobcockpit/ui/app.py`` pflegt ein
``SearchProfile`` über einfache Textfelder: eine Begriffsgruppe pro Zeile
(``Label: Begriff, Begriff``) und kommagetrennte Listen für Ausschluss,
Orte, Mindest- und Abfragebegriffe. Dieses Modul übersetzt diese
Formular-Texte in die fachlichen Objekte und zurück - ohne jede GUI-Abhängigkeit,
deterministisch und ohne Seiteneffekte.

Es wird nichts erfunden: leere Eingaben ergeben leere Tuple, und Begriffe
werden nur von Leerzeichen befreit, nie umgeschrieben.
"""
from __future__ import annotations

from jobcockpit.domain.search_profile import (
    GroupCombination,
    SearchProfile,
    TermGroup,
)

#: Anzeigetexte der Gruppenverknüpfung (Reihenfolge = Reihenfolge im Menü).
COMBINATION_LABELS: tuple[tuple[GroupCombination, str], ...] = (
    (GroupCombination.ALL, "Alle Gruppen (UND)"),
    (GroupCombination.ANY, "Mindestens eine Gruppe (ODER)"),
)


def split_terms(text: str) -> tuple[str, ...]:
    """Zerlegt eine kommagetrennte Formularzeile in Begriffe.

    Args:
        text: Rohtext aus einem Eingabefeld, z. B. ``"CAD, Konstruktion ,"``.

    Returns:
        Tuple der Begriffe ohne Rand-Leerzeichen; leere Teile entfallen.
    """
    return tuple(stripped for part in text.split(",") if (stripped := part.strip()))


def parse_term_groups(text: str) -> tuple[TermGroup, ...]:
    """Liest Begriffsgruppen aus Mehrzeilentext, eine Gruppe pro Zeile.

    Das Zeilenformat ist ``Label: Begriff, Begriff``; ohne Doppelpunkt ist
    die ganze Zeile die Begriffsliste und das Label bleibt leer. Leere Zeilen
    und Gruppen ohne Begriffe entfallen ersatzlos.

    Args:
        text: Mehrzeiliger Formulartext der Begriffsgruppen.

    Returns:
        Tuple der gültigen Gruppen in Eingabereihenfolge.
    """
    groups: list[TermGroup] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        label, separator, term_part = line.partition(":")
        if not separator:
            label, term_part = "", line
        terms = split_terms(term_part)
        if terms:
            groups.append(TermGroup(label=label.strip(), terms=terms))
    return tuple(groups)


def format_term_groups(groups: tuple[TermGroup, ...]) -> str:
    """Formt Begriffsgruppen für die Vorbelegung des Editors.

    Ist die Umkehrung von :func:`parse_term_groups`: eine Gruppe pro Zeile
    als ``Label: Begriff, Begriff``; ohne Label nur die Begriffe.

    Args:
        groups: die Begriffsgruppen eines Profils.

    Returns:
        Mehrzeiliger Text; leere Gruppenliste ergibt einen leeren Text.
    """
    lines = []
    for group in groups:
        terms = ", ".join(group.terms)
        lines.append(f"{group.label}: {terms}" if group.label else terms)
    return "\n".join(lines)


def combination_to_label(combination: GroupCombination) -> str:
    """Liefert den Anzeigetext einer Gruppenverknüpfung.

    Args:
        combination: die UND-/ODER-Verknüpfung des Profils.

    Returns:
        Der passende Text aus :data:`COMBINATION_LABELS`.
    """
    for value, label in COMBINATION_LABELS:
        if value is combination:
            return label
    return COMBINATION_LABELS[0][1]


def combination_from_label(label: str) -> GroupCombination:
    """Übersetzt einen Anzeigetext zurück in die Gruppenverknüpfung.

    Args:
        label: ausgewählter Text aus dem Auswahlmenü.

    Returns:
        Die passende ``GroupCombination``; unbekannte Texte fallen auf UND
        (die sicherere UND-Verknüpfung) zurück.
    """
    for value, known in COMBINATION_LABELS:
        if label == known:
            return value
    return GroupCombination.ALL


def build_search_profile(
    *,
    profile_id: int | None,
    name: str,
    groups_text: str,
    combination_label: str,
    exclude_text: str,
    locations_text: str,
    minimum_text: str,
    query_text: str,
    active: bool,
) -> SearchProfile:
    """Baut ein ``SearchProfile`` aus den rohen Formularwerten.

    Die Funktion validiert nicht fachlich (das übernimmt der Presenter);
    sie übersetzt nur die Formular-Texte in die Modellfelder.

    Args:
        profile_id: ID des bestehenden Profils (None für einen Neubau).
        name: Profilname aus dem Namensfeld.
        groups_text: Mehrzeiliger Text der Begriffsgruppen.
        combination_label: gewählter Text der Gruppenverknüpfung.
        exclude_text: kommagetrennte Ausschlussbegriffe.
        locations_text: kommagetrennte Ortsliste.
        minimum_text: kommagetrennte Mindestbedingungen.
        query_text: kommagetrennte Abfragebegriffe (leer = Standardliste).
        active: Zustand des Aktiv-Kästchens.

    Returns:
        Das zusammengesetzte ``SearchProfile``.
    """
    return SearchProfile(
        id=profile_id,
        name=name.strip(),
        term_groups=parse_term_groups(groups_text),
        group_combination=combination_from_label(combination_label),
        exclude_terms=split_terms(exclude_text),
        locations=split_terms(locations_text),
        minimum_conditions=split_terms(minimum_text),
        query_terms=split_terms(query_text),
        active=active,
    )
