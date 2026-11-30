"""`robots.txt`-Auswertung fuer den kontrollierten Crawler (T04).

Die Auswertung ist eine reine Funktion auf dem Abruftext: Gruppen werden
strikt nach User-Agent matchend, dann global gelesen; Disallow/Allow-Regeln
nach langstem Pfadpraefix ausgewertet. Leere Disallow-Werte erlauben alles.

Konservative Grundregeln (PHASE2.md: blockiert `robots.txt` die Quelle, wird
sie uebersprungen):
- HTTP-Abruffehler oder Status ausserhalb 200..299: keine Regeln, aber der
  Aufrufer erhaelt den Grund (404/410 bedeuten konventionsgemaess keine Sperre).
- Eine Gruppe ohne expliziten User-Agent gilt fuer alle Bots.
"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from jobcockpit.ingestion.crawler.exceptions import FetchError
from jobcockpit.ingestion.crawler.fetcher import Fetcher

#: Pfad, unter dem jede Host-Robots-Datei liegt (RFC 9309).
ROBOTS_PATH = "/robots.txt"


@dataclass(frozen=True)
class RobotsRule:
    """Eine Disallow/Allow-Regel einer Robots-Gruppe.

    Attribute:
        path: Pfadpraefix der Regel (rohe Schreibweise aus der Datei).
        allow: True fuer Allow, False fuer Disallow.
    """

    path: str
    allow: bool


@dataclass(frozen=True)
class RobotsPolicy:
    """Ausgewertete Robots-Richtlinie eines Hosts fuer einen User-Agent.

    Attribute:
        rules: Matchende Regeln (Gruppenreihenfolge erhalten).
        crawl_delay_seconds: Optionale Crawl-Delay-Angabe der Gruppe.
        group_found: True, wenn eine passende (oder globale) Gruppe existierte.
    """

    rules: tuple[RobotsRule, ...] = ()
    crawl_delay_seconds: float | None = None
    group_found: bool = False

    def is_allowed(self, url: str) -> bool:
        """Prueft, ob der URL-Pfad gegen die Richtlinie abgerufen werden darf.

        Args:
            url: Zu pruefende absolute URL.

        Returns:
            True, wenn keine Disallow-Regel den langsten Pfadpraefix trifft.
        """
        path = urlsplit(url).path or "/"
        best: RobotsRule | None = None
        for rule in self.rules:
            if path.startswith(rule.path) and (
                best is None or len(rule.path) > len(best.path)
            ):
                best = rule
        if best is None:
            return True
        return best.allow


def parse_robots_txt(content: str, user_agent: str) -> RobotsPolicy:
    """Parst Robots-Text und waehlt die Regeln fuer den User-Agent aus.

    Gruppen werden in Dateireihenfolge gelesen. Zuerst werden Gruppen mit
    exakt passendem User-Agent (case-insensitive, Praefix wie im RFC ueblich)
    ausgewertet; findet sich keine, zahlen nur globale Gruppen ('*').

    Args:
        content: Rohtext der robots.txt.
        user_agent: Eigener User-Agent (z. B. 'JobCockpitBot/1.0').

    Returns:
        RobotsPolicy mit den passenden Regeln und optionalem Crawl-Delay.
    """
    own_agent = user_agent.split("/")[0].casefold()
    groups: list[tuple[list[str], list[tuple[str, str]]]] = []
    current: tuple[list[str], list[tuple[str, str]]] | None = None
    for raw_line in content.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            # Leerzeilen beenden die Gruppe (RFC 9309): ohne das wuerden
            # mehrere Gruppen zu einer verschmelzen und die
            # User-Agent-Prioritaet ginge verloren.
            current = None
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip()
        if key == "user-agent":
            # Eine User-Agent-Zeile nach Direktiven beginnt auch ohne
            # Leerzeile eine neue Gruppe.
            if current is None or current[1]:
                current = ([], [])
                groups.append(current)
            current[0].append(value)
        elif key in {"disallow", "allow", "crawl-delay"} and current is not None:
            current[1].append((key, value))

    def matches(agent: str) -> bool:
        """Prueft RFC-uebliche Praefix-Uebereinstimmung (case-insensitive)."""
        agent_fold = agent.casefold()
        return agent_fold == "*" or own_agent.startswith(agent_fold)

    # RFC 9309: Die spezifischste passende User-Agent-Gruppe zaehlt; nur wenn
    # keine solche Gruppe existiert, greifen die globalen Gruppen ('*').
    specific_groups = [
        directives
        for agents, directives in groups
        if any(matches(agent) and agent.strip() != "*" for agent in agents)
    ]
    global_groups = [
        directives
        for agents, directives in groups
        if any(matches(agent) and agent.strip() == "*" for agent in agents)
    ]
    matched_groups = specific_groups or global_groups
    if not matched_groups:
        return RobotsPolicy()

    rules: list[RobotsRule] = []
    crawl_delay: float | None = None
    for directives in matched_groups:
        for key, value in directives:
            if key == "crawl-delay":
                try:
                    delay = float(value)
                except ValueError:
                    continue
                if crawl_delay is None or delay > crawl_delay:
                    crawl_delay = delay
                continue
            if not value:
                continue
            rules.append(RobotsRule(path=value, allow=key == "allow"))
    return RobotsPolicy(
        rules=tuple(rules),
        crawl_delay_seconds=crawl_delay,
        group_found=True,
    )


def evaluate_robots(
    fetcher: Fetcher,
    base_url: str,
    user_agent: str,
    timeout: float,
) -> tuple[RobotsPolicy, str | None]:
    """Laedt die robots.txt eines Hosts und wertet sie aus.

    Args:
        fetcher: Aktiver Fetcher (Produktion urllib, Test Fake).
        base_url: Basis-URL der Quelle (Schema und Host bestimmen den Pfad).
        user_agent: Eigener User-Agent fuer die Gruppenauswahl.
        timeout: Timeout des robots-Abrufs in Sekunden.

    Returns:
        Tuple (policy, grund): grund ist None bei regularem Abruf, sonst ein
        lesbarer Grund (Netzwerkfehler oder Status ausserhalb 200..299). Bei
        einem Grund ist die Policy regellos; der Aufrufer entscheidet, ob er
        die Quelle trotzdem ueberspringt (PHASE2.md: Sperre -> ueberspringen).
    """
    parts = urlsplit(base_url)
    robots_url = f"{parts.scheme}://{parts.netloc}{ROBOTS_PATH}"
    try:
        result = fetcher.fetch(robots_url, timeout=timeout)
    except FetchError as exc:
        return RobotsPolicy(), f"robots.txt nicht abrufbar: {exc.message}"
    if not 200 <= result.status_code < 300:
        if result.status_code in (404, 410):
            # RFC 9309: keine Robots-Datei bedeutet konventionsgemaess keine
            # Sperre; der Host erlaubt alles. Regellose Policy ohne Grund.
            return RobotsPolicy(), None
        return RobotsPolicy(), (
            f"robots.txt antwortete mit HTTP {result.status_code}"
        )
    text = result.body.decode("utf-8", errors="replace")
    return parse_robots_txt(text, user_agent), None
