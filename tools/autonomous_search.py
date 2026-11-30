"""Kostenfreie Job-Recherche ueber freigegebene oeffentliche ATS-Feeds.

Kein LLM, keine Tokens, keine Bewerbung, keine Login-Automation. Die Ausgabe
entspricht dem bestehenden ChatGPT-Bridge-CSV-Vertrag und wird erst vom
getrennten Bridge-Importer in die normale Jobliste uebernommen.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Mapping, Sequence
from urllib.parse import urlsplit, quote
from xml.etree import ElementTree

from jobcockpit.ingestion.crawler.fetcher import Fetcher, UrllibFetcher, FetchResult
from jobcockpit.ingestion.crawler.api_adapters import ArbeitsagenturApiAdapter, BA_API_KEY
from jobcockpit.domain.models import JobSource
from jobcockpit.ingestion.crawler.robots import parse_robots_txt, RobotsPolicy
from jobcockpit.ingestion.crawler.exceptions import CrawlerError, FetchError, HttpFetchError
from jobcockpit.matching.curated_search import assess_curated_role
from jobcockpit.ingestion.crawler.geo import country_from_location
from tools.chatgpt_bridge import CSV_HEADERS

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "quellen" / "public_boards.json"
DEFAULT_INBOX = ROOT / "imports" / "chatgpt_inbox"
CHECK_EVERY_HOURS = 12
MIN_INTERVAL_SECONDS = 2.0
MAX_RESPONSE_BYTES = 5_000_000
MAX_JOBS_PER_SOURCE = 300
MAX_CSV_RESULTS = 450
MAX_DESCRIPTION = 1400
AUTO_USER_AGENT = "JobCockpitAutoSearch/1.0 (kostenfreie oeffentliche Feed-Suche; keine Bewerbung)"
_TOKEN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,79}$")
_TITLE = re.compile(
    r"\b(?:berechnungsingenieur|entwicklungsingenieur|konstruktionsingenieur|"
    r"versuchsingenieur|projektingenieur|applikationsingenieur|"
    r"inbetriebnahmeingenieur|simulationsingenieur|systemingenieur|"
    r"testingenieur|validierungsingenieur|automatisierungsingenieur|"
    r"projektmanager|project manager|"
    r"engineer|ingenieur(?:in)?|konstrukteur(?:in)?|berechnung|simulation|"
    r"mechanical|mechatronic|robotic|automation|automatisierung|"
    r"development|entwickl(?:er|ung)|cad|cae|cfd|fem|fea|"
    r"systemintegration|systems engineer|digital twin|scientist|"
    r"researcher|research associate|doktorand|doctoral|ph\.?d\.?|"
    r"product design|techniker|technical consultant|projektleiter technik|"
    r"versorgungstechnik|prozesstechnik|manufacturing engineer|"
    r"test engineer|testing engineer|validation engineer)\b", re.I,
)
_OUTSIDE_EUROPE = {"US", "CN", "IN", "AU", "CA", "MX", "BR", "JP", "KR", "SG", "AE", "SA", "ZA"}
# EU/EEA + GB/CH und weitere europaeische Laender. Die Grenze betrifft
# explizite Standorte, nicht beliebige Remote-Rollen in europaeischen Zeitzonen.
_EUROPE = {
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR",
    "HU", "IE", "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK",
    "SI", "ES", "SE", "IS", "LI", "NO", "CH", "GB", "UK", "AL", "AD", "BA",
    "ME", "MK", "MD", "MC", "RS", "SM", "UA", "VA", "XK",
}


class _StripHTML(HTMLParser):
    """Extrahiert Text aus HTML ohne Skripte und Style-Inhalte."""

    def __init__(self) -> None:
        """Initialisiert Textsammler und Skript-Blockierung."""
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.omit = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Blendet script/style samt darin enthaltenen Texten aus."""
        if tag in {"script", "style"}:
            self.omit += 1

    def handle_endtag(self, tag: str) -> None:
        """Beendet die Text-Unterdrueckung, sofern aktiv."""
        if tag in {"script", "style"} and self.omit:
            self.omit -= 1

    def handle_data(self, data: str) -> None:
        """Sammelt Text ausserhalb aktiver Skript-/Style-Tags."""
        if not self.omit:
            self.parts.append(data)


def plain_text(raw: object) -> str:
    """Wandelt fremde HTML-Stellentexte in begrenzten Klartext um."""
    parser = _StripHTML()
    parser.feed(str(raw or "")[:200_000])
    return " ".join(html.unescape(" ".join(parser.parts)).split())[:MAX_DESCRIPTION]


@dataclass(frozen=True)
class Board:
    """Freigegebener Firmen-Feed, der ohne Authentifizierung lesbar ist."""
    company: str
    provider: str
    token: str
    host: str = ""

    def url(self) -> str:
        """Baut die festgelegte HTTPS-API-URL; keine freie Ziel-URL erlaubt."""
        if not _TOKEN.fullmatch(self.token):
            raise ValueError(f"Ungueltiger Board-Token fuer {self.company}")
        if self.provider == "arbeitsagentur":
            return ("https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs"
                    f"?was={quote(self.token, safe='')}&size=50&page=1")
        if self.provider == "greenhouse":
            return f"https://boards-api.greenhouse.io/v1/boards/{self.token}/jobs?content=true"
        if self.provider == "ashby":
            return f"https://api.ashbyhq.com/posting-api/job-board/{self.token}"
        if self.provider == "lever":
            api_host = "api.eu.lever.co" if self.host == "eu" else "api.lever.co"
            return f"https://{api_host}/v0/postings/{self.token}?mode=json&limit=100"
        if self.provider == "personio":
            domain = self.host or "jobs.personio.de"
            if domain not in {"jobs.personio.de", "jobs.personio.com"}:
                raise ValueError("Nicht erlaubter Personio-Host")
            return f"https://{self.token}.{domain}/xml"
        raise ValueError(f"Nicht unterstuetzter Quellentyp: {self.provider}")


@dataclass(frozen=True)
class Job:
    """Normalisierte Stellenanzeige vor Dublettenpruefung."""
    company: str
    title: str
    location: str
    url: str
    description: str
    source: str


def read_boards(path: Path = SOURCES) -> list[Board]:
    """Liest bewusst freigegebene Quellen; deaktivierte Quellen ignorieren."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("boards"), list):
        raise ValueError("Quellendatei erwartet 'boards'-Liste")
    boards: list[Board] = []
    for item in raw["boards"]:
        if not isinstance(item, dict):
            raise ValueError("Quellendatei enthaelt ungueltigen Eintrag")
        if item.get("enabled") is not True:
            continue
        board = Board(str(item["company"]), str(item["provider"]), str(item["token"]), str(item.get("host", "")))
        board.url()  # Fail-closed fuer ungueltige URLs.
        boards.append(board)
    return boards


def _https_job_url(raw: object) -> str | None:
    """Validiert untrusted Stellen-URLs vor uebergabe an die CSV-Bridge."""
    url = str(raw or "").strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return None
    if parts.port not in (None, 443):
        return None
    return url if len(url) <= 1500 else None


def parse_jobs(board: Board, payload: bytes) -> list[Job]:
    """Liest einen strukturierten ATS-Feed ohne Codeausfuehrung."""
    if len(payload) > MAX_RESPONSE_BYTES:
        raise ValueError("API-Antwort ueber dem Groessenlimit")
    result: list[Job] = []
    if board.provider == "arbeitsagentur":
        adapter = ArbeitsagenturApiAdapter(JobSource(name=board.company,
            source_type="ba_api", base_url="https://www.arbeitsagentur.de/jobsuche/"))
        for found in adapter.discover(board.url(), FetchResult(board.url(), 200, payload))[:MAX_JOBS_PER_SOURCE]:
            url = _https_job_url(found.url)
            if url and found.title:
                result.append(Job(found.company or board.company, found.title,
                                  found.location or "Deutschland", url,
                                  plain_text(found.description or ""),
                                  "BA-Jobsuche-API"))
    elif board.provider == "personio":
        root = ElementTree.fromstring(payload)
        for item in list(root.findall(".//position"))[:MAX_JOBS_PER_SOURCE]:
            job_id = (item.findtext("id") or "").strip()
            if not job_id.isdigit():
                continue
            description = " ".join(v.text or "" for v in item.findall(".//jobDescriptions/jobDescription/value"))
            location = item.findtext("office") or item.findtext("subcompany") or "Unbekannt"
            domain = board.host or "jobs.personio.de"
            job_url = f"https://{board.token}.{domain}/job/{job_id}"
            title = (item.findtext("name") or "").strip()
            if title:
                result.append(Job(board.company, title, location.strip(), job_url, plain_text(description), f"Personio-XML: {board.company}"))
    else:
        data = json.loads(payload)
        if board.provider == "greenhouse":
            items = data.get("jobs", [])
        elif board.provider == "ashby":
            items = data.get("jobs", [])
        else:
            items = data
        if not isinstance(items, list):
            raise ValueError("ATS-Feed enthaelt keine Stellenliste")
        for item in items[:MAX_JOBS_PER_SOURCE]:
            if not isinstance(item, dict):
                continue
            if board.provider == "ashby" and item.get("isListed") is False:
                continue
            if board.provider == "greenhouse":
                title, location = item.get("title"), (item.get("location") or {}).get("name", "Unbekannt")
                link, description = item.get("absolute_url"), item.get("content", "")
            elif board.provider == "ashby":
                title, location = item.get("title"), item.get("location", "Unbekannt")
                link, description = item.get("jobUrl"), item.get("descriptionHtml", item.get("descriptionPlain", ""))
                if item.get("isRemote") and "remote" not in str(location).lower():
                    location = f"{location} / Remote"
            else:
                title, location = item.get("text"), (item.get("categories") or {}).get("location", "Unbekannt")
                link, description = item.get("hostedUrl"), item.get("descriptionPlain", "")
            url = _https_job_url(link)
            if title and url:
                result.append(Job(board.company, str(title).strip(), str(location or "Unbekannt"), url,
                                  plain_text(description), f"{board.provider}-API: {board.company}"))
    return result


def _is_europe_eligible(location: str) -> bool:
    """Akzeptiert Europa/Europa-Remote, markiert unklare Orte zur Sichtung."""
    lowered = location.casefold()
    if any(term in lowered for term in ("remote europe", "remote eu", "eu remote", "emea", "europe remote")):
        return True
    country = country_from_location(location)
    if country in _OUTSIDE_EUROPE:
        return False
    if re.search(r"(?i)\b(?:brazil|brasilien|canada|kanada|china|india|indien|"
                 r"united states|usa|japan|australia|australien|singapore|"
                 r"mexico|mexiko)\b", location) and country not in _EUROPE:
        return False
    # Unbekannte Laender und Remote-Orte werden nicht verworfen; sie erhalten
    # spaeter die Klasse PRUEFEN und koennen manuell bewertet werden.
    return True


def classify(job: Job) -> tuple[str, str] | None:
    """Konservative Kandidatenauswahl samt Lueckenhinweis (kein LLM-Fit)."""
    title = job.title.strip()
    if not _TITLE.search(title):
        return None
    if re.search(r"(?i)\b(?:postdoc|postdoctoral|professor|professur|internship|praktikum)\b", title):
        return None
    if not _is_europe_eligible(job.location):
        return None
    description = job.description[:MAX_DESCRIPTION]
    decision = assess_curated_role("MIDDLE FIT", title, description)
    if not decision.accepted:
        if "Senior-" in decision.reason or "Fuehrungsrolle" in decision.reason:
            return None
        # Promotionen werden separat klassifiziert.
        if "Promotionsrolle" not in decision.reason:
            return None
    phd = assess_curated_role("PROMOTIONEN", title, description)
    if phd.accepted and bool(re.search(r"\b(ph\.?d\.?|doctoral|doktorand|promotion|promotionsstelle)\b", title, re.I)):
        return "PROMOTIONEN", "Promotionsbezug im Titel; Bezahlung, Zulassung und Startdatum noch zu pruefen"
    junior_technical_pm = (
        bool(re.search(r"\b(?:projektmanager|project manager)\b", title, re.I))
        and bool(re.search(r"\b(?:junior|graduate|berufseinstieg|entry.level)\b", title, re.I))
        and bool(re.search(r"\b(?:technisch\w*|technical|engineering|maschinenbau|"
                           r"mechanical|automatisierung|konstruktion)\b", title, re.I))
    )
    if re.search(r"\b(?:leiter|manager|management|principal|chief|senior|lead)\b", title, re.I) and not junior_technical_pm:
        return None
    if re.search(r"\b(?:junior|graduate|absolvent|berufseinstieg|entry.level|nachwuchs)\b", title, re.I):
        fit = "GOOD FIT"
        reason = "Expliziter Berufseinstieg; Fachanforderungen noch zu pruefen"
    elif not assess_curated_role("GOOD FIT", title, description).accepted:
        fit = "MIDDLE FIT"
        reason = "Anforderungsprofil mit Berufserfahrung; genaue Pflichtjahre pruefen"
    elif re.search(r"robot|automa|cad|mechani|konstruk|simulation|fem|cfd|cae|berechnung|entwicklungsingenieur|versorgungs|strukt", title, re.I):
        fit = "MIDDLE FIT"
        reason = "Ingenieurrolle mit fachlicher Naehe; konkretes Qualifikationsprofil pruefen"
    else:
        fit = "STRETCH"
        reason = "Angrenzende technische Rolle; Fachrichtungs- und Erfahrungsanforderungen pruefen"
    if country_from_location(job.location) is None:
        reason += "; Arbeitsland/Remote-Berechtigung ungeprueft"
    return fit, reason


def _fetch_board(board: Board, fetcher: Fetcher, *, logger: logging.Logger, delay: Callable[[float], None]) -> list[Job]:
    """Prueft robots.txt und ruft eine oeffentliche API mit Mindestpause ab."""
    url = board.url()
    parts = urlsplit(url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    try:
        robots = fetcher.fetch(robots_url, timeout=15, user_agent=AUTO_USER_AGENT)
        policy = parse_robots_txt(robots.body.decode("utf-8", errors="replace"), AUTO_USER_AGENT)
    except HttpFetchError as exc:
        if exc.status_code in {404, 410}:
            # Kein robots.txt ist laut Standard keine Sperre.
            policy = RobotsPolicy()
        else:
            logger.warning("%s uebersprungen: robots.txt HTTP %d", board.company, exc.status_code)
            return []
    except FetchError as exc:
        logger.warning("%s uebersprungen: robots.txt nicht lesbar: %s", board.company, exc)
        return []
    if not policy.is_allowed(url):
        logger.warning("%s uebersprungen: robots.txt untersagt Abruf", board.company)
        return []
    delay(max(MIN_INTERVAL_SECONDS, policy.crawl_delay_seconds or 0.0))
    headers = {"X-API-Key": BA_API_KEY} if board.provider == "arbeitsagentur" else None
    result = fetcher.fetch(url, timeout=15, user_agent=AUTO_USER_AGENT, headers=headers)
    if result.status_code != 200:
        raise ValueError(f"HTTP {result.status_code}")
    return parse_jobs(board, result.body)


def collect(boards: Sequence[Board], *, fetcher: Fetcher | None = None,
            delay: Callable[[float], None] = time.sleep,
            logger: logging.Logger | None = None) -> tuple[list[dict[str, str]], list[str]]:
    """Liest freigegebene Firmenfeeds und erzeugt Bridge-kompatible Kandidaten."""
    current = date.today().isoformat()
    fetch = fetcher or UrllibFetcher()
    log = logger or logging.getLogger(__name__)
    rows: list[dict[str, str]] = []
    errors: list[str] = []
    keys: set[tuple[str, str, str]] = set()
    for board in boards:
        try:
            jobs = _fetch_board(board, fetch, logger=log, delay=delay)
        except (OSError, ValueError, json.JSONDecodeError, ElementTree.ParseError) as exc:
            message = f"{board.company}: {type(exc).__name__}: {exc}"
            errors.append(message)
            log.warning("Quelle fehlgeschlagen: %s", message)
            continue
        except (CrawlerError, AttributeError, TypeError, UnicodeError) as exc:
            message = f"{board.company}: {type(exc).__name__}: {exc}"
            errors.append(message)
            log.warning("Quelle fehlgeschlagen: %s", message)
            continue
        for job in jobs:
            result = classify(job)
            if result is None:
                continue
            key = (job.company.casefold(), job.title.casefold(), job.url)
            if key in keys:
                continue
            keys.add(key)
            fit, reason = result
            rows.append({
                "Unternehmen": job.company, "Stelle": job.title, "Ort": job.location,
                "Stellenanzeige": job.url, "Quelle": f"Automatisch abgerufen: {job.source}",
                "Geprueft_am": current, "Fit": fit,
                "Begruendung": reason + "; nicht manuell verifiziert",
                "Kurztext": job.description[:MAX_DESCRIPTION],
            })
            if len(rows) >= MAX_CSV_RESULTS:
                return rows, errors
    return rows, errors


def write_inbox(rows: Sequence[Mapping[str, str]], inbox: Path) -> Path | None:
    """Schreibt atomar eine CSV; der bestehende Watcher importiert danach."""
    if not rows:
        return None
    inbox.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    final = inbox / f"autonome_suche_{stamp}.csv"
    temporary = inbox / f".{final.stem}.part"
    try:
        with temporary.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=list(CSV_HEADERS))
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temporary, final)
    finally:
        if temporary.exists():
            temporary.unlink()
    return final


def run_once(*, sources: Path = SOURCES, inbox: Path = DEFAULT_INBOX,
             fetcher: Fetcher | None = None, delay: Callable[[float], None] = time.sleep,
             logger: logging.Logger | None = None) -> tuple[Path | None, int, tuple[str, ...]]:
    """Startet einen begrenzten Suchdurchlauf und legt die Ergebnisdatei ab."""
    rows, errors = collect(read_boards(sources), fetcher=fetcher, delay=delay, logger=logger)
    return write_inbox(rows, inbox), len(rows), tuple(errors)


def due(last_run: Path, *, hours: int = CHECK_EVERY_HOURS,
        now: datetime | None = None) -> bool:
    """Prueft intervallbasiert, ob eine neue Suche stattfinden darf."""
    if not last_run.exists():
        return True
    now = now or datetime.now(timezone.utc)
    return now - datetime.fromtimestamp(last_run.stat().st_mtime, timezone.utc) >= timedelta(hours=hours)


def scheduled_run(*, stamp: Path, sources: Path = SOURCES, inbox: Path = DEFAULT_INBOX,
                  logger: logging.Logger | None = None) -> tuple[Path | None, int, tuple[str, ...]] | None:
    """Fuehrt hoechstens einmal je Intervall einen Quellendurchlauf aus."""
    if not due(stamp):
        return None
    stamp.parent.mkdir(parents=True, exist_ok=True)
    # Der Startversuch wird protokolliert, auch wenn alle Quellen blockiert
    # oder ausgefallen sind. Verhindert sofortige erneute Last bei Neustart.
    stamp.touch()
    return run_once(sources=sources, inbox=inbox, logger=logger)


def main() -> int:
    """CLI: einmalige Recherche, optional Quellen/In-/Output-Verzeichnis."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, default=SOURCES)
    parser.add_argument("--inbox", type=Path, default=Path(os.environ.get(
        "JOBCOCKPIT_SYNC_INBOX", str(DEFAULT_INBOX))))
    parser.add_argument("--force", action="store_true",
                        help="Trotz 12-Stunden-Intervall sofort suchen")
    args = parser.parse_args()
    try:
        if args.force:
            report = run_once(sources=args.sources, inbox=args.inbox)
        else:
            report = scheduled_run(
                stamp=ROOT / "logs" / "letzte_autonome_suche",
                sources=args.sources, inbox=args.inbox)
        if report is None:
            print("Suche noch nicht faellig (12-Stunden-Schutz).")
            return 0
        path, count, errors = report
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"SUCHFEHLER: {exc}")
        return 1
    print(f"Recherche-Kandidaten: {count}; CSV: {path or 'keine'}; Quellenfehler: {len(errors)}")
    for error in errors:
        print("  ", error)
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
