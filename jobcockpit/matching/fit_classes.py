"""Fit-Klassen: Kernmatch, sinnvolle Dehnung, Fernkandidat.

Das Modul zerlegt Angebotsmerkmale in einzelne Anforderungen, unterscheidet
harte Pflichtanforderungen von Wuenschen und prueft jede Anforderung gegen das
Kandidatenprofil. Die Regeln sind bewusst konservativ:

- Fuehlt eine **harte Pflichtanforderung** nachweislich, ist das ein
  Ausschluss und keine Dehnung.
- Was nicht sicher lesbar ist, wird nicht als erfuellt oder als fehlend
  behandelt, sondern als unbewertet ausgewiesen.
- Regionale Praeferenz und promotionsnahe Taetigkeit werden als Faktoren
  beruecksichtigt, erfinden aber keine Profilqualitaeten.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Sequence

from jobcockpit.domain.candidate_profile import CandidateProfile, fold
from jobcockpit.matching.profile_filter import normalize_text

__all__ = [
    "FitClass",
    "RequirementKind",
    "RequirementStatus",
    "RequirementCategory",
    "RequirementCheck",
    "FitRules",
    "DEFAULT_FIT_RULES",
    "FitAssessment",
    "classify_fit",
    "extract_requirements",
]

_FIT_CORE = "Kernmatch"
_FIT_STRETCH = "sinnvolle Dehnung"
_FIT_LONG_SHOT = "Fernkandidat"

#: Merkmalsabschnitte, die Anforderungen enthalten.
_REQUIREMENT_HEADERS = (
    "anforderung",
    "anforderungen",
    "profil",
    "qualifikation",
    "was du mitbringst",
    "was sie mitbringen",
    "was wir erwarten",
    "voraussetzung",
    "voraussetzungen",
    "requirements",
    "qualifications",
    "your profile",
    "what you bring",
    "skills",
)

#: Abschnittsueberschriften, die ausdruecklich Wuensche sammeln.
_DESIRED_HEADERS = (
    "wuenschenwert",
    "wuensche",
    "wuenschenswert",
    "pluspunkte",
    "von vorteil",
    "nice to have",
    "nice-to-have",
    "desirable",
    "preferred",
    "idealerweise",
)

_MANDATORY_MARKERS = (
    "pflicht",
    "zwingend",
    "unbedingt",
    "erforderlich",
    "erforderlichen",
    "voraussetzung",
    "voraussetzungen",
    "setzen wir voraus",
    "bringen sie mit",
    "du bringst",
    "mitbringen",
    "must have",
    "must-have",
    "required",
    "requirement",
    "minimum",
    "mindestens",
)

_DESIRED_MARKERS = (
    "wuenschenswert",
    "von vorteil",
    "von nutzen",
    "pluspunkt",
    "nice to have",
    "nice-to-have",
    "idealerweise",
    "ideal",
    "preferred",
    "desirable",
    "advantage",
    "willkommen",
)

#: Marker, die einen Abschnitt als reine Info (keine Anforderung) ausweisen.
_INFO_MARKERS = (
    "ueber uns",
    "über uns",
    "aufgaben",
    "tasks",
    "responsibilities",
    "benefits",
    "wir bieten",
    "kontakt",
    "bewerbung",
    "ansprechpartner",
    "pr",
    "presse",
    "pressemitteilung",
    "newsletter",
    "impressum",
    "datenschutz",
    "cookie",
    "anfahrt",
    "barrierefreiheit",
    "karriere",
    "jobs",
    "stellenangebote",
    "home",
    "startseite",
    "menue",
    "footer",
    "login",
    "registrieren",
    "teilen",
    "weiterleiten",
    "social media",
    "folgen sie uns",
)

_DEGREE_MARKERS = (
    "abschluss",
    "abschlu",
    "bachelor",
    "master",
    "diplom",
    "promotion",
    "doktor",
    "phd",
    "promovieren",
    "studium",
    "studienfach",
)
_CREDENTIAL_MARKERS = (
    "zertifikat",
    "certification",
    "certified",
    "license",
    "lizenz",
    "berechtigung",
    "befaehigung",
    "befähigung",
    "clearance",
    "sicherheitsueberpruefung",
    "sicherheitsüberprüfung",
    "sü",
    "sue",
    "fuehrerschein",
    "führerschein",
)
_EXPERIENCE_MARKERS = (
    "jahre",
    "jahren",
    "jaehrig",
    "jährig",
    "erfahrung",
    "experience",
    "years",
)
_RESEARCH_MARKERS = (
    "promotion",
    "doktorand",
    "doktorarbeit",
    "phd",
    "ph.d",
    "research",
    "forschung",
    "forschungsgruppe",
    "institut",
    "publikation",
    "publikationen",
    "wissenschaft",
)


class FitClass(str, Enum):
    """Zuordnung eines Angebots zu einer der drei Fit-Klassen."""

    CORE_MATCH = _FIT_CORE
    STRETCH = _FIT_STRETCH
    LONG_SHOT = _FIT_LONG_SHOT


class RequirementKind(str, Enum):
    """Harte Pflichtanforderung oder weicher Wunsch."""

    MANDATORY = "Pflicht"
    DESIRED = "Wunsch"


class RequirementCategory(str, Enum):
    """Kategorie, nach der die Anforderung gegen das Profil geprueft wird."""

    DEGREE = "Abschluss"
    CREDENTIAL = "Zertifikat"
    EXPERIENCE = "Erfahrung"
    SKILL = "Qualifikation"
    GENERAL = "allgemein"


class RequirementStatus(str, Enum):
    """Ergebnis des Profilabgleichs einer Anforderung."""

    MATCHED = "erfuellt"
    MISSING = "nicht erfuellt"
    UNRATED = "unbewertet"


@dataclass(frozen=True)
class RequirementCheck:
    """Eine gelesene Anforderung inklusive Profilabgleich.

    Args:
        text: Wortlaut der Anforderung.
        kind: ``Pflicht`` oder ``Wunsch``.
        category: Kategorie des Abgleichs.
        status: ``erfuellt``, ``nicht erfuellt`` oder ``unbewertet``.
        evidence: Profilsignal, das die Anforderung erfuellt, sonst leer.
    """

    text: str
    kind: RequirementKind
    category: RequirementCategory
    status: RequirementStatus
    evidence: str = ""

    def to_dict(self) -> dict[str, str]:
        """Zeigt die Anforderung als dict mit reinen Textwerten."""
        return {
            "text": self.text,
            "kind": self.kind.value,
            "category": self.category.value,
            "status": self.status.value,
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class FitRules:
    """Schwellen fuer die Fit-Klassen gemaess PHASE2.md.

    Args:
        max_stretch_gaps: Anzahl nicht verpflichtender Luecken, die noch als
            sinnvolle Dehnung gelten (Standard: ein bis zwei).
        require_top_region_for_core: Ein Kernmatch verlangt die Region des
            Praeferenzplatzes 1, sofern die Anzeige eine Region nennt.
        count_research_as_desired: Eine promotionsnahe Rolle schliesst bei
            Profilen mit Promotionsabsicht eine nicht verpflichtende Luecke.
    """

    max_stretch_gaps: int = 2
    require_top_region_for_core: bool = True
    count_research_as_desired: bool = True


DEFAULT_FIT_RULES = FitRules()


@dataclass(frozen=True)
class FitAssessment:
    """Ergebnis der Fit-Klassifizierung.

    Args:
        fit_class: Zuordnung oder ``None`` bei Ausschluss.
        excluded: True, wenn eine harte Pflichtanforderung fehlt.
        reasons: Nachvollziehbare Begruendung in deutscher Sprache.
        requirements: Einzelne Anforderungen mit Abgleich.
        region_note: Hinweis zur regionalen Einordnung, sonst leer.
        research_adjacent: True, wenn die Rolle promotionsnah ist.
    """

    fit_class: FitClass | None
    excluded: bool
    reasons: tuple[str, ...]
    requirements: tuple[RequirementCheck, ...] = ()
    region_note: str = ""
    research_adjacent: bool = False

    @property
    def fit_label(self) -> str:
        """Fit-Klasse als Text, ``"Ausschluss"`` bei fehlender Klasse."""
        if self.excluded:
            return "Ausschluss"
        return self.fit_class.value if self.fit_class is not None else "unbekannt"

    @property
    def main_gap(self) -> str:
        """Wichtigste nicht verpflichtende Luecke, leer wenn keine offen ist."""
        for check in self.requirements:
            if (
                check.kind is RequirementKind.DESIRED
                and check.status is RequirementStatus.MISSING
            ):
                return check.text
        return ""

    def to_dict(self) -> dict[str, object]:
        """Zeigt die Klassifizierung als dict fuer Berichte."""
        return {
            "fit_class": self.fit_label,
            "excluded": self.excluded,
            "reasons": list(self.reasons),
            "requirements": [check.to_dict() for check in self.requirements],
            "region_note": self.region_note,
            "research_adjacent": self.research_adjacent,
        }


def _header_split(line: str) -> tuple[str, str]:
    """Trennt eine Zeile in Abschnittskopf und Inhalt.

    Einzeilige Abschnitte wie ``Voraussetzung: abgeschlossenes Studium`` verlieren
    ohne diese Trennung ihren Pflicht- oder Wunschcharakter, weil der Kopf als
    eigener Satz gelesen wuerde.

    Args:
        line: Zeile aus dem Anzeigentext.

    Returns:
        Paar aus ``(kopf, inhalt)``; Kopf ist leer, wenn die Zeile keinen
        erkennbaren Kopf vor einem Doppelpunkt traegt.
    """
    head, separator, rest = line.partition(":")
    if not separator:
        return "", line
    probe = normalize_text(head)
    if len(head) <= 40 and (
        _any_in(probe, _DESIRED_HEADERS) or _any_in(probe, _REQUIREMENT_HEADERS)
    ):
        return head, rest
    return "", line


def _is_header_line(line: str, probe: str) -> bool:
    """Prueft, ob eine Zeile ein Abschnittskopf statt einer Anforderung ist.

    Ein Satz wie ``Idealerweise Erfahrung mit Tableau.`` traegt zwar einen
    Wunschmarker, ist aber keine Ueberschrift. Erkannt werden nur kurze Zeilen
    ohne Satzzeichen am Ende.
    """
    if len(line) > 40 or line.endswith((".", "!", "?", ";", ",")):
        return False
    return _any_in(probe, _DESIRED_HEADERS) or _any_in(probe, _REQUIREMENT_HEADERS)


def _segments(text: str) -> list[tuple[str, str]]:
    """Zerlegt Merkmals- und Beschreibungstext in Abschnitt und Satz.

    Args:
        text: Rohtext aus Anzeige oder Merkmalsliste.

    Returns:
        Paare aus ``(abschnitt, satz)``. Der Abschnitt ist die zuletzt gelesene
        Liste oder Ueberschrift, leer wenn keine erkannt wurde.
    """
    result: list[tuple[str, str]] = []
    current = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        head, rest = _header_split(line)
        if head:
            current = head
            line = rest.strip()
            if not line:
                continue
        probe = normalize_text(line)
        if _is_header_line(line, probe):
            current = line
            continue
        if _any_in(probe, _INFO_MARKERS) and len(line) <= 60:
            current = ""
            continue
        for sentence in _split_sentences(line):
            result.append((current, sentence))
    return result


def _split_sentences(line: str) -> list[str]:
    """Trennt eine Zeile an Satzzeichen in Teilsaetze."""
    parts: list[str] = []
    current = ""
    for char in line:
        if char in ".;:|":
            if current.strip():
                parts.append(current.strip())
            current = ""
        else:
            current += char
    if current.strip():
        parts.append(current.strip())
    return parts


def _any_in(probe: str, terms: Sequence[str]) -> bool:
    """Prueft, ob einer der Begriffe im normalisierten Text vorkommt."""
    return any(term in probe for term in terms)


def _kind_for(segment: str, header: str) -> RequirementKind:
    """Bestimmt Pflicht- oder Wunschcharakter eines Abschnitts.

    Args:
        segment: normalisierter Satz.
        header: normalisierter Abschnittskopf.

    Returns:
        ``DESIRED`` bei Wuenschen, sonst ``MANDATORY``. Ohne Marker gilt der
        Satz nur als Pflicht, wenn er ein pruefbares Signal enthaelt.
    """
    if _any_in(segment, _DESIRED_MARKERS) or _any_in(header, _DESIRED_HEADERS):
        return RequirementKind.DESIRED
    if (
        _any_in(segment, _MANDATORY_MARKERS)
        or _any_in(header, _REQUIREMENT_HEADERS)
        or _any_in(header, _MANDATORY_MARKERS)
    ):
        return RequirementKind.MANDATORY
    return RequirementKind.DESIRED


def _category_for(segment: str) -> RequirementCategory:
    """Ordnet einem Satz die pruefbare Kategorie zu."""
    if _any_in(segment, _DEGREE_MARKERS):
        return RequirementCategory.DEGREE
    if _any_in(segment, _CREDENTIAL_MARKERS):
        return RequirementCategory.CREDENTIAL
    if _any_in(segment, _EXPERIENCE_MARKERS):
        return RequirementCategory.EXPERIENCE
    return RequirementCategory.GENERAL


def _profile_signals(profile: CandidateProfile) -> tuple[str, ...]:
    """Liefert alle Profilsignale, die eine Anforderung erfuellen koennen.

    Die Abschluesse werden ungeachtet ihres Status uebernommen: ob ein
    erwarteter Abschluss heute schon zaehlt, entscheidet das harte Gate mit
    dem Referenzdatum, nicht diese Textzuordnung.
    """
    signals: list[str] = []
    for degree in profile.degrees:
        signals.append(degree.name)
    signals.extend(profile.credentials)
    signals.extend(profile.tools)
    signals.extend(profile.skills)
    return tuple(signal for signal in signals if signal.strip())


def _matched_signal(
    segment: str,
    category: RequirementCategory,
    profile: CandidateProfile,
) -> str:
    """Findet ein Profilsignal, das zum Satz passt.

    Args:
        segment: normalisierter Satz der Anforderung.
        category: Kategorie des Abgleichs.
        profile: Kandidatenprofil.

    Returns:
        Signaltext des Profils, sonst leer.
    """
    for signal in _profile_signals(profile):
        probe = fold(signal)
        if len(probe) >= 3 and probe in segment:
            return signal
    return ""


def extract_requirements(
    text: str,
    profile: CandidateProfile,
) -> tuple[RequirementCheck, ...]:
    """Liest Anforderungen aus einem Text und gleicht sie dem Profil ab.

    Args:
        text: Merkmalsliste oder Beschreibungstext der Anzeige.
        profile: Kandidatenprofil fuer den Abgleich.

    Returns:
        Anforderungen in Lesereihenfolge, ohne Duplikate.
    """
    checks: list[RequirementCheck] = []
    seen: set[str] = set()
    for header, sentence in _segments(text):
        probe = normalize_text(sentence)
        if len(sentence) < 8 or probe in seen:
            continue
        seen.add(probe)
        category = _category_for(probe)
        kind = _kind_for(probe, normalize_text(header))
        signal = _matched_signal(probe, category, profile)
        if signal:
            status = RequirementStatus.MATCHED
        elif category is RequirementCategory.GENERAL:
            status = RequirementStatus.UNRATED
        else:
            status = RequirementStatus.MISSING
        checks.append(
            RequirementCheck(
                text=sentence,
                kind=kind,
                category=category,
                status=status,
                evidence=signal,
            )
        )
    return tuple(checks)


def _region_note(
    profile: CandidateProfile,
    region: str,
) -> str:
    """Beschreibt die regionale Einordnung des Angebots."""
    if not region.strip():
        return ""
    rank = profile.region_rank(region)
    if rank is None:
        return "Region liegt auBerhalb der Profilpraeferenz"
    # region_rank ist 0-basiert; die Anzeige der Praeferenzplaetze beginnt bei 1.
    return f"Region entspricht Praeferenzplatz {rank + 1}"


def classify_fit(
    text: str,
    profile: CandidateProfile,
    *,
    region: str = "",
    rules: FitRules | None = None,
    prefer_research: bool = False,
) -> FitAssessment:
    """Klassifiziert ein Angebot in eine Fit-Klasse.

    Args:
        text: Merkmalsliste oder Beschreibungstext der Anzeige.
        profile: Kandidatenprofil.
        region: Erkannte Regionsangabe der Anzeige, optional.
        rules: Schwellenwerte, standardmaessig ``DEFAULT_FIT_RULES``.
        prefer_research: Promotionsnahe Rollen bevorzugen, aus dem Suchprofil.

    Returns:
        :class:`FitAssessment`. Bei fehlender harter Pflichtanforderung ist
        ``excluded`` True und ``fit_class`` None.
    """
    active = rules or DEFAULT_FIT_RULES
    requirements = extract_requirements(text, profile)
    research = _any_in(normalize_text(text), _RESEARCH_MARKERS)
    note = _region_note(profile, region)

    missing_mandatory = tuple(
        check
        for check in requirements
        if check.kind is RequirementKind.MANDATORY
        and check.status is RequirementStatus.MISSING
    )
    if missing_mandatory:
        exclusion_reasons = tuple(
            f"Harte Pflichtanforderung nicht erfuellt: {check.text}"
            for check in missing_mandatory
        )
        return FitAssessment(
            fit_class=None,
            excluded=True,
            reasons=exclusion_reasons,
            requirements=requirements,
            region_note=note,
            research_adjacent=research,
        )

    reasons: list[str] = []
    matched = [
        check for check in requirements if check.status is RequirementStatus.MATCHED
    ]
    gaps = [
        check
        for check in requirements
        if check.kind is RequirementKind.DESIRED
        and check.status is RequirementStatus.MISSING
    ]
    mandatory_unrated = [
        check
        for check in requirements
        if check.kind is RequirementKind.MANDATORY
        and check.status is RequirementStatus.UNRATED
    ]

    research_closes_gap = (
        research and prefer_research and active.count_research_as_desired
    )
    if research_closes_gap:
        reasons.append("Promotionsnahe Rolle entspricht der Profilabsicht")
    open_gaps = max(0, len(gaps) - (1 if research_closes_gap else 0))

    if not matched and not gaps:
        return FitAssessment(
            fit_class=FitClass.LONG_SHOT,
            excluded=False,
            reasons=("Keine pruefbare Anforderung im Text erkennbar",),
            requirements=requirements,
            region_note=note,
            research_adjacent=research,
        )

    top_region = note == "Region entspricht Praeferenzplatz 1"
    region_blocks_core = (
        active.require_top_region_for_core and bool(note) and not top_region
    )

    if open_gaps == 0 and not mandatory_unrated and not region_blocks_core:
        reasons.append(
            f"{len(matched)} erfuellte Anforderungen ohne wesentliche Luecke"
        )
        return FitAssessment(
            fit_class=FitClass.CORE_MATCH,
            excluded=False,
            reasons=tuple(reasons),
            requirements=requirements,
            region_note=note,
            research_adjacent=research,
        )
    if open_gaps <= active.max_stretch_gaps:
        if gaps:
            reasons.append(
                f"{len(gaps)} nicht verpflichtende Luecke(n): "
                + "; ".join(check.text for check in gaps[: active.max_stretch_gaps])
            )
        if mandatory_unrated:
            reasons.append(
                f"{len(mandatory_unrated)} Pflichtanforderungen unbewertet"
            )
        if region_blocks_core:
            reasons.append(note)
        return FitAssessment(
            fit_class=FitClass.STRETCH,
            excluded=False,
            reasons=tuple(reasons) or ("Sinnvolle Dehnung",),
            requirements=requirements,
            region_note=note,
            research_adjacent=research,
        )
    reasons.append(
        f"{len(gaps)} erhebliche nicht verpflichtende Luecken; Profil ist "
        f"nur {len(matched)} Anforderungen belegt"
    )
    return FitAssessment(
        fit_class=FitClass.LONG_SHOT,
        excluded=False,
        reasons=tuple(reasons),
        requirements=requirements,
        region_note=note,
        research_adjacent=research,
    )
