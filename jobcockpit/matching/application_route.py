"""Bewerbungsroute erkennen (T06, tasks/PHASE2.md).

Erkannt wird nur anhand von URL und gespeichertem Seiteninhalt: ohne Konto,
ohne Captcha, ohne Absenden und ohne jeden Netzwerkzugriff. Unterstuetzte
Routen sind E-Mail, einfaches Formular, die gaengigen Bewerbungssysteme
(Workday, SuccessFactors, SmartRecruiters, Varbi, Personio, Greenhouse,
Lever), Sonstiges und defekt.

Alle Erkennungsmerkmale sind konfigurierbare Daten (Modul-Konstanten und
Parameter), damit der Nutzer sie spaeter in der Oberflaeche pflegen kann,
statt dass Regeln im Code verdrahtet sind.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from urllib.parse import urlparse

from jobcockpit.matching.timestamps import to_utc


class ApplicationRoute(Enum):
    """Bewerbungsroute einer Stelle (PHASE2.md).

    Attribute:
        EMAIL: Bewerbung per E-Mail (mailto-Link oder ausdueckliche Angabe).
        FORMULAR: Einfaches Bewerbungsformular auf der Seite.
        WORKDAY: Workday-Stellenportal.
        SUCCESSFACTORS: SAP SuccessFactors / sapsf.
        SMARTRECRUITERS: SmartRecruiters.
        VARBI: Varbi.
        PERSONIO: Personio.
        GREENHOUSE: Greenhouse Job Board.
        LEVER: Lever.
        SONSTIGES: Andere, nicht einordenbare Route.
        DEFEKT: Route nicht erreichbar, abgelaufen oder nur generisch.
    """

    EMAIL = "E-Mail"
    FORMULAR = "einfaches Formular"
    WORKDAY = "Workday"
    SUCCESSFACTORS = "SuccessFactors"
    SMARTRECRUITERS = "SmartRecruiters"
    VARBI = "Varbi"
    PERSONIO = "Personio"
    GREENHOUSE = "Greenhouse"
    LEVER = "Lever"
    SONSTIGES = "Sonstiges"
    DEFEKT = "defekt"


#: Host-Muster je Bewerbungs-system. Werte sind Teil-Muster des Hosts
#: (casefold), damit Subdomains wie 'acme.myworkdayjobs.com' treffen.
ATS_HOST_PATTERNS: dict[ApplicationRoute, tuple[str, ...]] = {
    ApplicationRoute.WORKDAY: ("myworkdayjobs.com", "workday.com/s/"),
    ApplicationRoute.SUCCESSFACTORS: ("successfactors", "sapsf.com", "jobs.sap.com"),
    ApplicationRoute.SMARTRECRUITERS: ("smartrecruiters.com",),
    ApplicationRoute.VARBI: ("varbi.com", "d-vlab"),
    ApplicationRoute.PERSONIO: ("personio",),
    ApplicationRoute.GREENHOUSE: ("greenhouse.io", "job-boards.greenhouse.io"),
    ApplicationRoute.LEVER: ("lever.co",),
}

#: Host-Namen, die nur Aggregate oder Jobboersen sind (PHASE2.md: reine
#: Entdeckungshilfen, kein Nachweis fuer eine aktuelle Anzeige).
AGGREGATOR_HOSTS: frozenset[str] = frozenset(
    {
        "linkedin.com",
        "stepstone.de",
        "stepstone.com",
        "indeed.com",
        "kununu.com",
        "arbeitsagentur.de",
        "jobware.de",
        "monster.de",
        "meinestadt.de",
        "glassdoor.de",
        "glassdoor.com",
        "chaos.de",
        "workingworld.de",
    }
)

#: Pfadteile, die auf eine generische Karriereseite statt eine konkrete
#: Anzeige deuten (Gate-Grund 6).
GENERIC_CAREER_PATHS: frozenset[str] = frozenset(
    {
        "",
        "/",
        "/career",
        "/careers",
        "/karriere",
        "/jobs",
        "/job",
        "/stellen",
        "/stellenangebote",
        "/de/jobs",
        "/de/karriere",
        "/de/stellenangebote",
        "/aktuelle-stellenausschreibungen",
    }
)

#: Textmarkierungen einer defekten oder abgelaufenen Route.
BROKEN_ROUTE_MARKERS: tuple[str, ...] = (
    "404",
    "not found",
    "not_found",
    "stelle nicht mehr verfuegbar",
    "anzeige nicht mehr verfuegbar",
    "nicht mehr verfuegbar",
    "nicht mehr verfügbar",
    "bewerbung nicht mehr moeglich",
    "bewerbungsfrist abgelaufen",
    "position closed",
    "job closed",
)

#: Textmarkierungen fuer ein Bewerbungsformular.
FORM_MARKERS: tuple[str, ...] = (
    "<form",
    "jetzt bewerben",
    "hier bewerben",
    "apply now",
    "apply for this job",
    "bewerbungsformular",
    "online bewerben",
)

#: Textmarkierungen fuer eine E-Mail-Bewerbung.
EMAIL_MARKERS: tuple[str, ...] = ("mailto:", "bewerben sie sich per e-mail")


@dataclass(frozen=True)
class RouteDetection:
    """Ergebnis der Bewerbungsroute-Erkennung.

    Attribute:
        route: Erkannte Route.
        is_generic_career_page: True, wenn die URL nur eine generische
            Karriereseite ist (Gate-Grund 6).
        is_broken: True bei defekter, nicht erreichbarer oder abgelaufener
            Route (Gate-Grund 6).
        evidence: Textstelle oder URL-Teil, der die Entscheidung begruendet.
    """

    route: ApplicationRoute
    is_generic_career_page: bool = False
    is_broken: bool = False
    evidence: str = ""

    @property
    def is_unusable(self) -> bool:
        """True, wenn die Route fuer eine Bewerbung nicht nutzbar ist."""
        return self.route is ApplicationRoute.DEFEKT or self.is_broken


def host_of(url: str) -> str:
    """Liefert den normalisierten Host einer URL.

    Args:
        url: Beliebige URL (darf leer sein).

    Returns:
        Host in Grossbuchstaben-freier Form (casefold) oder leerer String,
        wenn kein Host erkennbar ist.
    """
    if not url:
        return ""
    return urlparse(url).netloc.casefold()


def is_aggregator_url(url: str) -> bool:
    """Prueft, ob eine URL zu einer Jobboerse oder einem Aggregator gehoert.

    Args:
        url: Zu pruefende URL.

    Returns:
        True, wenn der Host (oder eine Subdomain) in AGGREGATOR_HOSTS steht.
    """
    host = host_of(url)
    if not host:
        return False
    return any(
        host == blocked or host.endswith(f".{blocked}")
        for blocked in AGGREGATOR_HOSTS
    )


def ats_route_for_url(url: str) -> ApplicationRoute | None:
    """Ordnet eine URL einem bekannten Bewerbungs-system zu.

    Args:
        url: Zu pruefende URL.

    Returns:
        Die passende Route oder None, wenn kein Muster trifft. Die
        Reihenfolge folgt der Deklarationsreihenfolge von ATS_HOST_PATTERNS
        und ist damit deterministisch.
    """
    if not url:
        return None
    haystack = f"{urlparse(url).netloc.casefold()}{urlparse(url).path.casefold()}"
    for route, patterns in ATS_HOST_PATTERNS.items():
        for pattern in patterns:
            if pattern in haystack:
                return route
    return None


def is_generic_career_page(url: str) -> bool:
    """Prueft, ob eine URL nur eine generische Karriereseite adressiert.

    Args:
        url: Zu pruefende URL.

    Returns:
        True, wenn der Pfad leer, '/' oder ein bekannter Karrierelisten-Pfad
        ist. Eine URL ohne Host gilt nicht als generische Karriereseite.
    """
    if not url:
        return False
    parsed = urlparse(url)
    if not parsed.netloc:
        return False
    path = parsed.path.casefold().rstrip("/") or "/"
    return path in GENERIC_CAREER_PATHS or path in {
        candidate.rstrip("/") for candidate in GENERIC_CAREER_PATHS
    }


def detect_route(
    url: str | None,
    page_text: str | None = None,
    deadline: datetime | None = None,
    now: datetime | None = None,
    broken_markers: tuple[str, ...] = BROKEN_ROUTE_MARKERS,
) -> RouteDetection:
    """Erkennt die Bewerbungsroute einer Stelle deterministisch.

    Reihenfolge: fehlende/ungueltige URL, defekte Markierungen im gespeicherten
    Text, abgelaufene Frist, E-Mail-Route, generische Karriereseite,
    Bewerbungs-system, Formular, Sonstiges. Es wird kein Netzwerkzugriff
    ausgefuehrt; Grundlage sind ausschliesslich URL und gespeicherter Text.

    Args:
        url: Anzeige-URL oder None.
        page_text: Gespeicherter, bereinigter Seiteninhalt oder None.
        deadline: Bewerbungsfrist oder None.
        now: Referenzzeitpunkt fur die Fristpruefung oder None (dann keine
            Fristpruefung).
        broken_markers: Konfigurierbare Markierungen fuer defekte Routen.

    Returns:
        RouteDetection mit Route, Generik-/Defekt-Markierung und Begruendung.
    """
    if not url or not url.strip():
        return RouteDetection(
            route=ApplicationRoute.DEFEKT,
            is_broken=True,
            evidence="keine Anzeige-URL gespeichert",
        )
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") and cleaned.casefold() != "mailto:":
        if not cleaned.casefold().startswith("mailto:"):
            return RouteDetection(
                route=ApplicationRoute.DEFEKT,
                is_broken=True,
                evidence=f"URL-Schema {parsed.scheme!r} ist keine Bewerbungsroute",
            )

    lowered = (page_text or "").casefold()
    for marker in broken_markers:
        if marker.casefold() in lowered:
            return RouteDetection(
                route=ApplicationRoute.DEFEKT,
                is_broken=True,
                evidence=f"Textstelle: ...{marker}...",
            )
    if deadline is not None and now is not None and to_utc(deadline) < to_utc(now):
        return RouteDetection(
            route=ApplicationRoute.DEFEKT,
            is_broken=True,
            evidence=f"Bewerbungsfrist {deadline.date().isoformat()} abgelaufen",
        )

    if cleaned.casefold().startswith("mailto:") or any(
        marker in lowered for marker in EMAIL_MARKERS
    ):
        return RouteDetection(
            route=ApplicationRoute.EMAIL,
            evidence="mailto-Link oder E-Mail-Bewerbung im Text",
        )

    if is_generic_career_page(cleaned):
        return RouteDetection(
            route=ApplicationRoute.SONSTIGES,
            is_generic_career_page=True,
            evidence=f"generische Karriereseite: {parsed.path or '/'}",
        )

    ats_route = ats_route_for_url(cleaned)
    if ats_route is not None:
        return RouteDetection(
            route=ats_route,
            evidence=f"Bewerbungssystem-Host: {parsed.netloc}",
        )

    if any(marker in lowered for marker in FORM_MARKERS):
        return RouteDetection(
            route=ApplicationRoute.FORMULAR,
            evidence="Formular-Markierung im gespeicherten Text",
        )

    return RouteDetection(
        route=ApplicationRoute.SONSTIGES,
        evidence=f"keine bekannte Route erkannt ({parsed.netloc or cleaned})",
    )
