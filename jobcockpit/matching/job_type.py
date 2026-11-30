"""Erkennt die Stellenart einer Anzeige (T55).

Praktika, Ausbildungsstellen und duale Studienplaetze stehen in denselben
Feeds wie regulaere Stellen, passen aber fast nie zu den Suchprofilen.
Dieses Modul entscheidet darueber deterministisch - ohne Netzwerk, ohne
LLM, ohne Zufall:

- Der Titel entscheidet zuerst, weil er die aussagekraeftigste Zeile
  einer Anzeige ist. Der Anzeigentext wird erst danach gefragt und dort
  zaehlen nur eindeutige Formulierungen.
- Die Begriffe sind Daten (``TITLE_TERMS`` und ``TEXT_TERMS``), nicht in
  Ablaufcode verstreut; deutsche und englische Schreibweisen sind gepflegt.
- Getroffen wird nur das eigenstaendige Wort: 'Internship' trifft nicht
  in 'International', 'Ausbildung' nicht in 'Ausbildungsleiter' und
  'Praktikum' nicht in 'Praktikumsbetreuer'.
- Mehrere passende Arten: die spezifischere gewinnt, weil die
  Pruefreihenfolge festgelegt ist (Duales Studium vor Ausbildung,
  Werkstudent vor Praktikum).

Die Namen der Aufzaehlung sind die Speicherform in
``crawl_settings.json`` (``excluded_job_types``), die Werte sind die
deutschen Labels fuer Oberflaeche und Notizen.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from re import Pattern, compile as _compile, escape as _escape
from typing import Final

from jobcockpit.matching.profile_filter import normalize_text


class JobType(Enum):
    """Stellenart einer Anzeige; der Wert ist das deutsche Anzeigelabel."""

    REGULAER = "Regulär"
    PRAKTIKUM = "Praktikum"
    AUSBILDUNG = "Ausbildung"
    DUALES_STUDIUM = "Duales Studium"
    WERKSTUDENT = "Werkstudent"
    ABSCHLUSSARBEIT = "Abschlussarbeit"
    TRAINEE = "Trainee"


#: Arten, die der Nutzer ueber die Einstellungen ausschliessen kann.
#: Werkstudent, Abschlussarbeit und Trainee sind waehlbar, aber nicht
#: voreingestellt ausgeschlossen.
EXCLUDABLE_JOB_TYPES: Final[tuple[JobType, ...]] = (
    JobType.PRAKTIKUM,
    JobType.AUSBILDUNG,
    JobType.DUALES_STUDIUM,
    JobType.WERKSTUDENT,
    JobType.ABSCHLUSSARBEIT,
    JobType.TRAINEE,
)

#: Voreinstellung fuer ``crawl_settings.json``: Praktika, Ausbildungs-
#: stellen und duale Studienplaetze werden nicht uebernommen.
DEFAULT_EXCLUDED_JOB_TYPES: Final[tuple[str, ...]] = (
    JobType.PRAKTIKUM.name,
    JobType.AUSBILDUNG.name,
    JobType.DUALES_STUDIUM.name,
)

#: Pruefreihenfolge fuer den Titel: spezifische Arten vor allgemeinen,
#: damit 'Praktikum im dualen Studium' als Duales Studium und
#: 'Werkstudent - Praktikum im Team' als Werkstudent zaehlt.
_TITLE_PRIORITY: Final[tuple[JobType, ...]] = (
    JobType.DUALES_STUDIUM,
    JobType.WERKSTUDENT,
    JobType.ABSCHLUSSARBEIT,
    JobType.TRAINEE,
    JobType.AUSBILDUNG,
    JobType.PRAKTIKUM,
)

#: Begriffe im Anzeigentitel, in Normalisierungsform (klein, ae/oe/ue/ss).
#: Zusammengesetzte Woerter werden nur aufgenommen, wenn sie selbst eine
#: Stellenart benennen ('praktikumsstelle'), nicht bei Rollen wie
#: 'praktikumsbetreuer' oder 'ausbildungsleiter'.
TITLE_TERMS: Final[dict[JobType, tuple[str, ...]]] = {
    JobType.DUALES_STUDIUM: (
        "duales studium",
        "dual studium",
        "dualen studium",
        "dualer student",
        "dual studierende",
        "dual studierender",
        "dhbw",
        "duale hochschule",
        "dualen hochschule",
        "praxisintegriertes studium",
        "praxisintegrierte studium",
        "ausbildungsintegriertes studium",
    ),
    JobType.WERKSTUDENT: (
        "werkstudent",
        "werkstudentin",
        "werkstudenten",
        "working student",
        "studentische hilfskraft",
        "studentische hilfskraefte",
        "hiwi",
        "studienbegleitende taetigkeit",
        "studienbegleitende taetigkeiten",
    ),
    JobType.ABSCHLUSSARBEIT: (
        "abschlussarbeit",
        "abschlussarbeiten",
        "bachelorarbeit",
        "masterarbeit",
        "diplomarbeit",
        "thesis",
        "dissertation",
    ),
    JobType.TRAINEE: (
        "trainee",
        "trainees",
        "traineeprogramm",
        "traineestelle",
        "traineestellen",
        "volontariat",
        "volontaer",
        "volontaerin",
    ),
    JobType.AUSBILDUNG: (
        "ausbildung",
        "ausbildungen",
        "auszubildende",
        "auszubildenden",
        "azubi",
        "azubis",
        "lehrling",
        "lehrlinge",
        "berufslehre",
        "lehrstelle",
        "lehrstellen",
        "ausbildungsplatz",
        "ausbildungsplaetze",
        "apprentice",
        "apprentices",
        "apprenticeship",
    ),
    JobType.PRAKTIKUM: (
        "praktikum",
        "praktika",
        "praktikant",
        "praktikanten",
        "praktikantin",
        "praktikumsstelle",
        "praktikumsstellen",
        "praktikumsplatz",
        "praktikumsplaetze",
        "praktikumsangebot",
        "pflichtpraktikum",
        "vorpraktikum",
        "intern",
        "interns",
        "internship",
        "internships",
        "hospitant",
        "hospitantin",
    ),
}

#: Begriffe im Anzeigentext. Strenger als im Titel, weil normale
#: Anzeigen haeufig Randwoerter wie 'Ausbildung' (im Sinne von
#: 'abgeschlossene Ausbildung') oder 'intern' enthalten.
TEXT_TERMS: Final[dict[JobType, tuple[str, ...]]] = {
    JobType.DUALES_STUDIUM: TITLE_TERMS[JobType.DUALES_STUDIUM],
    JobType.WERKSTUDENT: TITLE_TERMS[JobType.WERKSTUDENT],
    JobType.ABSCHLUSSARBEIT: TITLE_TERMS[JobType.ABSCHLUSSARBEIT],
    JobType.TRAINEE: TITLE_TERMS[JobType.TRAINEE],
    JobType.AUSBILDUNG: (
        "auszubildende",
        "auszubildenden",
        "azubi",
        "azubis",
        "ausbildungsvertrag",
        "ausbildungsverhaeltnis",
        "ausbildungsplatz",
        "ausbildungsplaetze",
        "apprentice",
        "apprentices",
        "apprenticeship",
    ),
    JobType.PRAKTIKUM: (
        "pflichtpraktikum",
        "vorpraktikum",
        "praktikumsstelle",
        "praktikumsstellen",
        "praktikumsplatz",
        "praktikumsplaetze",
        "ein praktikum",
        "praktikum als",
        "praktikum von",
        "als praktikant",
        "als praktikantin",
        "internship",
        "internships",
    ),
}

#: Reihenfolge der Textpruefung: wie im Titel, nur ohne 'intern'.
_TEXT_PRIORITY: Final[tuple[JobType, ...]] = _TITLE_PRIORITY


def _term_pattern(term: str) -> str:
    """Baut den Regex-Abschnitt fuer einen einzelnen Begriff.

    Args:
        term: Begriff in Normalisierungsform, mehrwortig erlaubt.

    Returns:
        Regex-Schnipsel mit Wortgrenzen; interne Leerzeichen treffen
        beliebig viel Whitespace.
    """
    escaped = r"\s+".join(_escape(part) for part in term.split())
    return rf"(?<!\w){escaped}(?!\w)"


def _compile_terms(terms: dict[JobType, tuple[str, ...]]) -> dict[JobType, Pattern[str]]:
    """Kompiliert je Stellenart einen Zusammen-Regex aller Begriffe.

    Args:
        terms: Begriffe je Stellenart.

    Returns:
        Kompilierte Muster je Stellenart.
    """
    return {
        job_type: _compile("|".join(_term_pattern(term) for term in term_tuple))
        for job_type, term_tuple in terms.items()
    }


_TITLE_PATTERNS: Final[dict[JobType, Pattern[str]]] = _compile_terms(TITLE_TERMS)
_TEXT_PATTERNS: Final[dict[JobType, Pattern[str]]] = _compile_terms(TEXT_TERMS)


def classify_job_type(title: str, text: str = "") -> JobType:
    """Bestimmt die Stellenart einer Anzeige.

    Args:
        title: Anzeigentitel; entscheidet zuerst.
        text: Anzeigentext, leer erlaubt. Er wird nur befragt, wenn der
            Titel nichts ergeben hat, und dort zaehlen nur eindeutige
            Formulierungen.

    Returns:
        Die erkannte Stellenart; ``JobType.REGULAER``, wenn Titel und
        Text nichts eindeutiges enthalten.
    """
    normalized_title = normalize_text(title)
    if normalized_title.strip():
        for job_type in _TITLE_PRIORITY:
            if _TITLE_PATTERNS[job_type].search(normalized_title):
                return job_type
    normalized_text = normalize_text(text)
    if normalized_text.strip():
        for job_type in _TEXT_PRIORITY:
            if _TEXT_PATTERNS[job_type].search(normalized_text):
                return job_type
    return JobType.REGULAER


def job_type_from_name(name: str) -> JobType | None:
    """Uebersetzt einen gespeicherten Namen in die Stellenart.

    Args:
        name: Name der Aufzaehlung, z. B. 'PRAKTIKUM'.

    Returns:
        Die Stellenart oder None, wenn der Name unbekannt ist.
    """
    for job_type in JobType:
        if job_type.name == name:
            return job_type
    return None


def excludable_names() -> tuple[str, ...]:
    """Namen der ausschliessbaren Stellenarten, in Anzeigereihenfolge.

    Returns:
        Tuple von Aufzaehlungsnamen fuer Einstellungen und Tests.
    """
    return tuple(job_type.name for job_type in EXCLUDABLE_JOB_TYPES)


@dataclass(frozen=True)
class JobTypeHit:
    """Eine gefundene Stellenart mit Label, fuer Meldungen und Notizen."""

    name: str
    label: str


def job_type_hit(job_type: JobType) -> JobTypeHit:
    """Erzeugt die meldbare Form einer Stellenart.

    Args:
        job_type: Erkannte Stellenart.

    Returns:
        Name und deutsches Label der Stellenart.
    """
    return JobTypeHit(name=job_type.name, label=job_type.value)
