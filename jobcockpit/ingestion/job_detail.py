"""Strukturiertes Stellendetail aus gespeichertem Anzeigentext (T12).

Das Modul zerlegt den bereinigten Anzeigentext einer Bewerbung in die Felder,
die das Detailfenster und der Bewerbungsordner brauchen: Beschreibung,
Anforderungen, Aufgaben, Ansprechpartner, Frist und Bewerbungsroute. Es wird
ausschliesslich mit bereits gespeicherten Daten gearbeitet; es findet kein
Netzwerkzugriff statt.

Der Anzeigentext bleibt nicht vertrauenswuerdig: enthaltene Anweisungen werden
nur als Injection-Verdacht markiert und niemals ausgefuehrt. Ohne Kandidaten-
profil werden die gelesenen Anforderungen durchgaengig als ``unbewertet``
ausgewiesen, damit das Detailfenster keine Qualifikation erfindet.
"""
from __future__ import annotations

import re
from datetime import datetime

from jobcockpit.domain.candidate_profile import CandidateProfile, fold
from jobcockpit.domain.job_detail import DetailSourceKind, JobDetail, JobRequirement
from jobcockpit.ingestion.extraction import scan_injection
from jobcockpit.ingestion.normalization import parse_deadline
from jobcockpit.matching.application_route import ApplicationRoute, detect_route
from jobcockpit.matching.fit_classes import (
    RequirementCheck,
    RequirementStatus,
    extract_requirements,
)

#: Abschnittsueberschriften, die Aufgaben sammeln.
TASK_HEADERS: tuple[str, ...] = (
    "aufgaben",
    "aufgabengebiet",
    "aufgabenschwerpunkte",
    "taetigkeiten",
    "taetigkeitsfeld",
    "deine aufgaben",
    "ihre aufgaben",
    "was sie bei uns tun",
    "was du bei uns tust",
    "tasks",
    "responsibilities",
    "what you will do",
    "what you'll do",
    "your responsibilities",
)

#: Abschnittsueberschriften, die einen Ansprechpartner oder Kontaktweg nennen.
CONTACT_HEADERS: tuple[str, ...] = (
    "ansprechpartner",
    "ansprechpartnerin",
    "ansprechpartner/in",
    "ihr ansprechpartner",
    "ihre ansprechpartnerin",
    "kontakt",
    "ihr kontakt",
    "contact",
    "contact person",
    "your contact",
)

#: Ueberschriften, die einen Abschnitt beenden (z. B. Anforderungen).
STOP_HEADERS: tuple[str, ...] = (
    "anforderungen",
    "anforderung",
    "profil",
    "qualifikation",
    "was du mitbringst",
    "was sie mitbringen",
    "was wir erwarten",
    "voraussetzungen",
    "requirements",
    "qualifications",
    "your profile",
    "what you bring",
    "skills",
    "wir bieten",
    "benefits",
    "ueber uns",
    "about us",
    "bewerbung",
    "application",
    "impressum",
    "datenschutz",
    "datenschutzerklaerung",
    "footer",
)

#: Maximal uebernommene Zeilen je Abschnitt, damit keine ganze Seite landet.
MAX_SECTION_LINES = 12

#: Laengste Zeile, die noch als Abschnittsueberschrift gelten kann.
MAX_HEADER_LENGTH = 60

#: Erkennung einer E-Mail-Adresse im Text (Kontaktweg der Anzeige).
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

#: Fristangabe im Fliesstext, wenn kein Frist-Feld gespeichert ist.
_DEADLINE_RE = re.compile(
    r"(?:deadline|frist|bewerbungsschluss|application deadline)"
    r"[:\s]*(\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)


def clean_job_text(text: str) -> str:
    """Bereinigt nur den Whitespace des Anzeigentexts.

    Der Wortlaut bleibt unveraendert; Zeilenumbrueche werden erhalten,
    Mehrfachleerzeilen auf eine reduziert und Zeilenraender glattgezogen.

    Args:
        text: Roher oder gespeicherter Anzeigentext (untrusted).

    Returns:
        Bereinigter Text; leerer String bei leerer Eingabe.
    """
    if not text:
        return ""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    kept: list[str] = []
    for line in normalized.split("\n"):
        stripped = re.sub(r"[ \t\u00a0]+", " ", line).strip()
        if not stripped:
            if kept and kept[-1]:
                kept.append("")
            continue
        kept.append(stripped)
    return "\n".join(kept).strip()


def _is_header(line: str, headers: tuple[str, ...]) -> bool:
    """Prueft, ob eine Zeile eine der gesuchten Ueberschriften ist.

    Args:
        line: Zeile im bereinigten Text.
        headers: Kandidaten als bereits sprachnormalisierte Kleinschreibung.

    Returns:
        True, wenn die Zeile als Ueberschrift der Gruppe gilt.
    """
    if not line or len(line) > MAX_HEADER_LENGTH:
        return False
    probe = fold(line).strip(" :.-\t")
    if not probe:
        return False
    probe = re.sub(r"\s+", " ", probe)
    return any(probe == header or probe.startswith(f"{header} ") for header in headers)


def _is_stop_header(line: str) -> bool:
    """Prueft, ob eine Zeile den aktuellen Abschnitt beendet.

    Args:
        line: Zeile im bereinigten Text.

    Returns:
        True bei einer bekannten Stopp-Ueberschrift.
    """
    return _is_header(line, TASK_HEADERS + CONTACT_HEADERS + STOP_HEADERS)


def _section_lines(text: str, headers: tuple[str, ...]) -> list[str]:
    """Sammelt die Zeilen des ersten Abschnitts mit einer dieser Ueberschriften.

    Args:
        text: bereinigter Anzeigentext.
        headers: gesuchte Ueberschriften.

    Returns:
        Abschnittszeilen ohne die Ueberschrift, hoechstens ``MAX_SECTION_LINES``.
    """
    lines = [line for line in text.split("\n") if line]
    collected: list[str] = []
    inside = False
    for line in lines:
        if not inside:
            if _is_header(line, headers):
                inside = True
            continue
        if _is_stop_header(line):
            break
        collected.append(line)
        if len(collected) >= MAX_SECTION_LINES:
            break
    return collected


def extract_tasks(text: str) -> str:
    """Liest den Aufgabenabschnitt des Anzeigentextes.

    Args:
        text: bereinigter Anzeigentext (untrusted).

    Returns:
        Aufgabentext oder leerer String, wenn kein Abschnitt gefunden wurde.
    """
    return "\n".join(_section_lines(text, TASK_HEADERS))


def extract_contact(text: str) -> str:
    """Liest Ansprechpartner oder Kontaktweg aus dem Anzeigentext.

    Findet zuerst einen Ansprechpartner-Abschnitt und ergaenzt eine gefundene
    E-Mail-Adresse. Ohne Abschnitt wird nur die E-Mail-Adresse uebernommen.

    Args:
        text: bereinigter Anzeigentext (untrusted).

    Returns:
        Kontakttext oder leerer String.
    """
    lines = _section_lines(text, CONTACT_HEADERS)
    body = "\n".join(lines)
    match = _EMAIL_RE.search(body or text)
    if not body:
        return match.group(0) if match else ""
    if match and match.group(0) not in body:
        body = f"{body}\n{match.group(0)}"
    return body


def extract_deadline(text: str, stored_value: str = "") -> tuple[str, str | None]:
    """Liest die Bewerbungsfrist aus gespeichertem Wert oder Text.

    Args:
        text: bereinigter Anzeigentext (untrusted).
        stored_value: bereits gespeicherter Frist-Rohwert, z. B. aus dem Import.

    Returns:
        Tuple (ISO-Frist oder leerer String, Warnung oder None).

    Raises:
        Keine: unparsebare Werte werden als Warnung zurueckgegeben.
    """
    candidate = stored_value.strip() if stored_value else ""
    if not candidate:
        match = _DEADLINE_RE.search(text)
        if match:
            candidate = match.group(1)
    if not candidate:
        return "", None
    parsed, warning = parse_deadline(candidate)
    if parsed is None:
        return "", warning
    return parsed.date().isoformat(), None


def _requirements_without_profile(text: str) -> tuple[JobRequirement, ...]:
    """Liest Anforderungen, ohne sie gegen ein Profil zu bewerten.

    Args:
        text: bereinigter Anzeigentext (untrusted).

    Returns:
        Anforderungen mit Status ``unbewertet`` und ohne Nachweis.
    """
    return tuple(
        JobRequirement(
            text=check.text,
            kind=check.kind.value,
            category=check.category.value,
            status=RequirementStatus.UNRATED.value,
            evidence="",
        )
        for check in extract_requirements(text, CandidateProfile())
    )


def _requirements_with_profile(
    text: str, profile: CandidateProfile
) -> tuple[JobRequirement, ...]:
    """Liest Anforderungen und gleicht sie dem Kandidatenprofil ab.

    Args:
        text: bereinigter Anzeigentext (untrusted).
        profile: Kandidatenprofil fuer den Abgleich.

    Returns:
        Anforderungen mit uebernommenem Abgleichstatus.
    """
    checks: tuple[RequirementCheck, ...] = extract_requirements(text, profile)
    return tuple(
        JobRequirement(
            text=check.text,
            kind=check.kind.value,
            category=check.category.value,
            status=check.status.value,
            evidence=check.evidence,
        )
        for check in checks
    )


def extract_job_detail(
    application_id: int,
    *,
    job_text: str = "",
    url: str = "",
    deadline: str = "",
    profile: CandidateProfile | None = None,
    source_kind: DetailSourceKind = DetailSourceKind.MANUAL,
    now: datetime | None = None,
) -> JobDetail:
    """Baut das strukturierte Stellendetail einer Bewerbung.

    Args:
        application_id: Bewerbung, zu der das Detail gehoert.
        job_text: gespeicherter Anzeigentext (untrusted).
        url: exakte Anzeige-URL der Bewerbung.
        deadline: gespeicherter Frist-Rohwert, leer wenn unbekannt.
        profile: Kandidatenprofil; ohne Profil bleibt der Abgleich unbewertet.
        source_kind: Herkunft der Detailfelder.
        now: Referenzzeitpunkt fuer die Fristpruefung der Route.

    Returns:
        Das :class:`JobDetail` mit bereinigtem Text, Anforderungen, Aufgaben,
        Ansprechpartner, Frist und Route.

    Raises:
        ValueError: Wenn ``application_id`` keine positive ganze Zahl ist.
    """
    if not isinstance(application_id, int) or application_id <= 0:
        raise ValueError(
            f"Stellendetail braucht eine positive Bewerbungs-ID, "
            f"bekommen: {application_id!r}"
        )

    description = clean_job_text(job_text)
    warnings: list[str] = []
    if not description:
        warnings.append("kein Anzeigentext gespeichert - Detail nur aus Stammdaten")

    if profile is None:
        requirements = _requirements_without_profile(description)
        if description:
            warnings.append(
                "kein Kandidatenprofil - Anforderungen bleiben unbewertet"
            )
    else:
        requirements = _requirements_with_profile(description, profile)

    warnings.extend(scan_injection(description))

    tasks = extract_tasks(description)
    if description and not tasks:
        warnings.append("kein Aufgabenabschnitt gefunden")
    contact = extract_contact(description)
    if description and not contact:
        warnings.append("kein Ansprechpartner und keine E-Mail gefunden")

    deadline_iso, deadline_warning = extract_deadline(description, deadline)
    if deadline_warning:
        warnings.append(deadline_warning)

    parsed_deadline, _ = (
        parse_deadline(deadline_iso) if deadline_iso else (None, None)
    )
    detection = detect_route(
        url,
        page_text=description,
        deadline=parsed_deadline,
        now=now,
    )
    route = detection.route.value
    if detection.is_broken or detection.route is ApplicationRoute.DEFEKT:
        warnings.append(f"Bewerbungsroute defekt: {detection.evidence}")

    return JobDetail(
        application_id=application_id,
        description=description,
        requirements=requirements,
        tasks=tasks,
        contact=contact,
        deadline=deadline_iso,
        route=route,
        source_kind=source_kind,
        warnings=tuple(warnings),
    )
