"""Crawler-Engine: kontrollierter Lauf ueber freigegebene Quellen (T04).

Der CrawlEngine arbeitet ausschliesslich auf Quellen, die `is_crawlable`
erfuellen (aktiv + freigegeben + crawlbbarer Typ). Pro Quelle:

1. `robots.txt` des Hosts auswerten; eine Sperre ueberspringt die Quelle
   mit Grund (PHASE2.md).
2. Adapter je Quellentyp (rss, jsonld_page, sitemap) anwenden.
3. Jede Entdeckung durch die vorhandene Ingestion-Pipeline schicken
   (Rohquelle, URL, Abrufzeit, Fingerprint, Duplikaterkennung).
4. Gegen die aktiven Suchprofile filtern (Treffererklaerung) und bereits
   gesehene/beworbene Stellen ueber die seen_jobs-Liste markieren.

Pflichtgrenzen: Pause pro Host (mindestens 2 s), Timeout, Seitenlimit pro
Lauf, Abbruchschalter, Fehlerbehandlung mit klarer Meldung (403/429 und
Timeout ueberspringen die Quelle bzw. Seite mit Grund). Die Engine startet
niemals selbst einen Lauf; der Aufrufer (UI/Presenter)entscheidet per Klick.
"""
from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from urllib.parse import urlsplit

from jobcockpit.domain.models import JobSource, SourceRunRecord
from jobcockpit.domain.search_profile import DEFAULT_QUERY_TERMS, SearchProfile
from jobcockpit.ingestion.crawler.adapters import (
    DiscoveredJob,
    JsonLdJobPostingAdapter,
    PageAdapter,
    RssAtomAdapter,
    SitemapAdapter,
)
from jobcockpit.ingestion.crawler.api_adapters import (
    API_SOURCE_TYPES,
    api_adapter_for,
    api_headers,
    api_hosts,
    build_api_requests,
)
from jobcockpit.ingestion.crawler.exceptions import CrawlerError, FetchError
from jobcockpit.ingestion.crawler.fetcher import (
    DEFAULT_TIMEOUT_SECONDS,
    USER_AGENT,
    Fetcher,
    FetchResult,
)
from jobcockpit.ingestion.crawler.geo import (
    country_from_location,
    is_within_countries,
    normalize_country,
    EUROPEAN_COUNTRIES,
)
from jobcockpit.ingestion.crawler.html_list import (
    HtmlListConfig,
    HtmlListJobAdapter,
    parse_html_list_config,
)
from jobcockpit.ingestion.crawler.robots import RobotsPolicy, evaluate_robots
from jobcockpit.ingestion.exceptions import IngestionError
from jobcockpit.ingestion.normalization import NormalizedJob
from jobcockpit.ingestion.service import IngestionService
from jobcockpit.matching.profile_filter import FilterResult, apply_search_profile
from jobcockpit.storage.repository import JobSourceRepository, SourceRunRepository
from jobcockpit.storage.seen_jobs import SeenJobStore

#: Untergrenze der Pause pro Host (PHASE2.md: mindestens 2 s).
MIN_PAUSE_SECONDS = 2.0

#: Standard-Seitenlimit pro Quelle und Lauf.
DEFAULT_MAX_PAGES = 60

#: Standard-Laenderfilter der Laeufe (europaweit).
DEFAULT_ALLOWED_COUNTRIES: tuple[str, ...] = EUROPEAN_COUNTRIES


class SourceStatus(Enum):
    """Ergebniszustand eines Source-Laufs.

    Werte:
        OK: Lauf abgeschlossen (kann null Treffer enthalten).
        SKIPPED: Quelle wegen Sperre/Fehler nicht gecrawlt.
        ABORTED: Lauf durch Nutzerabbruch vorzeitig beendet.
    """

    OK = "ok"
    SKIPPED = "skipped"
    ABORTED = "aborted"


@dataclass(frozen=True)
class CrawlConfig:
    """Laufparameter der Engine.

    Attribute:
        max_pages: Seitenlimit pro Quelle und Lauf (ohne robots.txt-Abruf).
        timeout_seconds: Timeout pro Anfrage in Sekunden.
        user_agent: Versandter User-Agent mit Projektbezeichnung.
        allowed_countries: Erlaubte Einsatzlaender als ISO2-Codes (T34).
            Leer bedeutet keine Laenderbeschraenkung; eine Stelle ohne
            erkennbares Land wird nicht aussortiert.
        query_terms: Optionale Abfragebegriffe der API-Quellen. Ohne Angabe
            nutzt die Engine die Begriffe der aktiven Suchprofile bzw.
            DEFAULT_QUERY_TERMS.
    """

    max_pages: int = DEFAULT_MAX_PAGES
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    user_agent: str = USER_AGENT
    allowed_countries: tuple[str, ...] = DEFAULT_ALLOWED_COUNTRIES
    query_terms: tuple[str, ...] = ()


@dataclass(frozen=True)
class CrawledJob:
    """Eine gefundene Stelle nach Ingestion, Profilfilter und Markierung.

    Attribute:
        normalized: Normalisierte Jobdaten inkl. URL, Abrufzeit, Fingerprint.
        matched: True, wenn ein aktives Suchprofil passt.
        match_reason: Treffererklaerung ('passt wegen: ...') oder Begruendung.
        duplicate: True, wenn Inhalt/URL/Job-ID bereits bekannt war.
        seen: True, wenn die Stelle in der seen_jobs-Liste gefuehrt wird.
        seen_disposition: Disposition der gesehenen Stelle oder None.
        applied: True, wenn die Stelle laut Liste bereits beworben wurde.
        warnings: Warnungen aus Ingestion und Lauf.
    """

    normalized: NormalizedJob
    matched: bool
    match_reason: str
    duplicate: bool
    seen: bool
    seen_disposition: str | None
    applied: bool
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class SourceCrawlReport:
    """Ergebnis eines Laufs ueber eine Quelle.

    Attribute:
        source_name: Name der Quelle.
        status: OK, SKIPPED oder ABORTED.
        skip_reason: Grund des Ueberspringens/Abbruchs oder None.
        jobs: Verarbeitete Entdeckungen in Reihenfolge des Laufs.
        warnings: Lauf-Warnungen (defekte Seiten, Fremdstrecken, Limits).
        foreign_count: Anzahl der wegen Laenderfilter verworfenen Stellen (T34).
    """

    source_name: str
    status: SourceStatus
    skip_reason: str | None = None
    jobs: tuple[CrawledJob, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)
    foreign_count: int = 0

    @property
    def new_count(self) -> int:
        """Anzahl der Aufnahmen ohne Duplikattreffer."""
        return sum(1 for job in self.jobs if not job.duplicate)

    @property
    def interesting_count(self) -> int:
        """Anzahl der Aufnahmen, die ein aktives Suchprofil treffen."""
        return sum(1 for job in self.jobs if job.matched)


@dataclass(frozen=True)
class CrawlRunReport:
    """Aggregierte Ergebnisse eines Crawl-Laufs ueber mehrere Quellen.

    Attribute:
        reports: Einzelberichte in Quellenreihenfolge.
        aborted: True, wenn der Lauf durch Nutzerabbruch endete.
    """

    reports: tuple[SourceCrawlReport, ...] = ()
    aborted: bool = False

    @property
    def found_total(self) -> int:
        """Alle gefundenen Aufnahmen (einschliesslich Duplikate)."""
        return sum(len(report.jobs) for report in self.reports)

    @property
    def new_total(self) -> int:
        """Alle Aufnahmen ohne Duplikattreffer."""
        return sum(report.new_count for report in self.reports)

    @property
    def interesting_total(self) -> int:
        """Alle Profil-Treffer."""
        return sum(report.interesting_count for report in self.reports)

    @property
    def foreign_total(self) -> int:
        """Alle wegen Laenderfilter ausgeblendeten Stellen (T34)."""
        return sum(report.foreign_count for report in self.reports)

    @property
    def skipped_sources(self) -> tuple[str, ...]:
        """Namen der uebersprungenen Quellen."""
        return tuple(
            report.source_name
            for report in self.reports
            if report.status is SourceStatus.SKIPPED
        )


class _HostPacer:
    """Erzwingt die Mindestpause pro Host; zaehlt nur eigene Requests.

    Die Pause wird vor jedem Request gewaehlt, der weniger als ``seconds``
    (mindestens MIN_PAUSE_SECONDS) nach dem letzten Request desselben Hosts
    liegt. Fuer Tests sind Zeit- und Schlaf-Funktion injizierbar.
    """

    def __init__(
        self,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Initialisiert den Pacer mit injizierbaren Zeitquellen.

        Args:
            monotonic: Monotone Uhr (Default time.monotonic).
            sleep: Schlaf-Funktion (Default time.sleep).
        """
        self._monotonic = monotonic
        self._sleep = sleep
        self._last_request: dict[str, float] = {}

    def wait(self, host: str, seconds: float) -> None:
        """Wartet bis zur Mindestpause und markiert dann den Request.

        Args:
            host: Hostname des Ziels.
            seconds: Gewuenschte Pause; nach unten durch MIN_PAUSE_SECONDS
                begrenzt (PHASE2.md: mindestens 2 s).

        Raises:
            ValueError: Wenn seconds keine endliche Zahl ist.
        """
        if math.isnan(seconds) or math.isinf(seconds):
            raise ValueError("Host-Pause muss eine endliche Zahl sein")
        effective = max(seconds, MIN_PAUSE_SECONDS)
        now = self._monotonic()
        last = self._last_request.get(host)
        if last is not None:
            remaining = last + effective - now
            if remaining > 0:
                self._sleep(remaining)
        self._last_request[host] = self._monotonic()


class CrawlEngine:
    """Kontrollierter Crawl-Lauf ueber freigegebene Quellen (nutzerausgeloest).

    Die Engine kombiniert Fetcher, Robots-Auswertung, Adapter, die vorhandene
    Ingestion-Pipeline, die Suchprofil-Filterung und die seen_jobs-Liste. Sie
    aendert an Quellen nur die Statistikspalten (found/new/interesting,
    last_run_at) und legt keine neuen Quellen an.
    """

    def __init__(
        self,
        fetcher: Fetcher,
        *,
        ingestion: IngestionService | None = None,
        seen_store: SeenJobStore | None = None,
        source_store: JobSourceRepository | None = None,
        run_store: SourceRunRepository | None = None,
        profiles: Sequence[SearchProfile] = (),
        config: CrawlConfig | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Initialisiert die Engine mit austauschbaren Komponenten.

        Args:
            fetcher: Aktiver Fetcher (Produktion: UrllibFetcher, Test: Fake).
            ingestion: Ingestion-Pipeline; Default ist ein frischer Service
                mit eigenem Duplikatindex (wird ueber die Property geteilt).
            seen_store: Optionaler Zugriff auf die Liste bereits gesehener
                Stellen fuer die 'bereits beworben'-Markierung.
            source_store: Optionales Quellen-Repository zum Fuehren der
                Statistikspalten nach jedem Source-Lauf.
            run_store: Optionales search_runs-Repository; jeder behandelte
                Source-Lauf wird genau einmal geschrieben (Ertragsstatistik,
                T05). Ohne Store entfaellt der Nachweis.
            profiles: Suchprofile fuer die Trefferfilterung (nur aktive
                zaehlen; ohne Profil bleibt matched False).
            config: Laufparameter (Timeout, Seitenlimit, User-Agent).
            monotonic: Injizierbare monotone Uhr (Tests).
            sleep: Injizierbare Schlaf-Funktion (Tests).
        """
        self._fetcher = fetcher
        self._ingestion = ingestion or IngestionService()
        self._seen_store = seen_store
        self._source_store = source_store
        self._run_store = run_store
        self._profiles = tuple(profiles)
        self._config = config or CrawlConfig()
        self._pacer = _HostPacer(monotonic=monotonic, sleep=sleep)
        self._abort = threading.Event()
        self._adapters: dict[str, PageAdapter] = {
            "rss": RssAtomAdapter(),
            "jsonld_page": JsonLdJobPostingAdapter(),
        }
        self._sitemap_adapter = SitemapAdapter()
        self._jsonld_adapter = JsonLdJobPostingAdapter()

    @property
    def ingestion(self) -> IngestionService:
        """Die verwendete Ingestion-Pipeline (Duplikatindex bleibt erhalten)."""
        return self._ingestion

    @property
    def aborted(self) -> bool:
        """True, wenn der Nutzer den Lauf abgebrochen hat."""
        return self._abort.is_set()

    def abort(self) -> None:
        """Bricht den laufenden Lauf beim naechsten Pruefpunkt ab.

        Thread-sicher; der Abbruch wird im Report als ABORTED ausgewiesen.
        """
        self._abort.set()

    def reset_abort(self) -> None:
        """Setzt den Abbruchschalter fuer einen neuen Lauf zurueck."""
        self._abort.clear()

    def run(self, sources: Iterable[JobSource]) -> CrawlRunReport:
        """Crawlt die uebergebenen Quellen der Reihe nach.

        Args:
            sources: Zu crawlende Quellen (ueblich SourceService.crawlable_sources()).

        Returns:
            CrawlRunReport mit Einzelberichten und Abbruch-Flag.
        """
        reports = [self.crawl_source(source) for source in sources]
        return CrawlRunReport(
            reports=tuple(reports),
            aborted=any(
                report.status is SourceStatus.ABORTED for report in reports
            ),
        )

    def crawl_source(self, source: JobSource) -> SourceCrawlReport:
        """Fuehrt den kontrollierten Lauf fuer eine Quelle aus.

        Args:
            source: Die zu crawlende Quelle.

        Returns:
            SourceCrawlReport mit Status, Erklaerung und Aufnahmen.
        """
        if not source.is_crawlable:
            return SourceCrawlReport(
                source_name=source.name,
                status=SourceStatus.SKIPPED,
                skip_reason=(
                    "Quelle nicht crawlbar: nur aktive, freigegebene Quellen "
                    "mit crawlbarem Typ werden angefragt."
                ),
            )
        if not source.base_url:
            return SourceCrawlReport(
                source_name=source.name,
                status=SourceStatus.SKIPPED,
                skip_reason="Quelle hat keine Basis-URL.",
            )
        if (
            source.source_type not in self._adapters
            and source.source_type not in ("sitemap", "html_list")
            and source.source_type not in API_SOURCE_TYPES
        ):
            return SourceCrawlReport(
                source_name=source.name,
                status=SourceStatus.SKIPPED,
                skip_reason=f"Kein Adapter fuer Quellentyp {source.source_type!r}.",
            )
        if self._abort.is_set():
            return SourceCrawlReport(
                source_name=source.name,
                status=SourceStatus.ABORTED,
                skip_reason="Lauf vor Beginn abgebrochen.",
            )

        base_url = source.base_url
        host = (urlsplit(base_url).netloc or "").lower()
        warnings: list[str] = []
        is_api_source = source.source_type in API_SOURCE_TYPES

        list_config: HtmlListConfig | None = None
        list_adapter: HtmlListJobAdapter | None = None
        if source.source_type == "html_list":
            try:
                list_config = parse_html_list_config(source.notes)
                list_adapter = HtmlListJobAdapter(list_config)
            except CrawlerError as exc:
                return SourceCrawlReport(
                    source_name=source.name,
                    status=SourceStatus.SKIPPED,
                    skip_reason=f"HTML-Listen-Quelle unvollständig: {exc.message}",
                )

        if is_api_source:
            # Die offiziellen JSON-APIs und RSS-Suchen sind als maschinenlesbare
            # Schnittstellen ausgewiesen; ihre Nutzung ist durch die Anbieter-
            # Dokumentation freigegeben. Die Pause pro Host bleibt trotzdem
            # erhalten (PHASE2.md: mindestens 2 s).
            policy: RobotsPolicy = RobotsPolicy(group_found=True)
        else:
            robots_report = self._load_robots(source, base_url)
            if isinstance(robots_report, str):
                return SourceCrawlReport(
                    source_name=source.name,
                    status=SourceStatus.SKIPPED,
                    skip_reason=robots_report,
                )
            policy = robots_report
            if not policy.is_allowed(base_url):
                return SourceCrawlReport(
                    source_name=source.name,
                    status=SourceStatus.SKIPPED,
                    skip_reason=(
                        "robots.txt sperrt den Abruf dieser Quelle "
                        f"({base_url})."
                    ),
                )

        state = _RunState(budget=self._config.max_pages)
        started_at = datetime.now(timezone.utc)
        if source.source_type == "rss":
            self._crawl_feed(source, base_url, policy, host, state)
        elif source.source_type == "jsonld_page":
            self._crawl_page(source, base_url, policy, host, state)
        elif source.source_type == "html_list":
            assert list_config is not None and list_adapter is not None
            self._crawl_html_list(
                source, base_url, policy, host, state, list_config, list_adapter
            )
        elif is_api_source:
            self._crawl_api(source, policy, host, state)
        else:
            self._crawl_sitemap(source, base_url, policy, host, state)

        self._record_statistics(source, state, started_at)
        if state.aborted:
            status = SourceStatus.ABORTED
            reason: str | None = "Abbruch durch Nutzer."
        elif state.skip_reason is not None and not state.jobs:
            status = SourceStatus.SKIPPED
            reason = state.skip_reason
        else:
            status = SourceStatus.OK
            reason = None
            if state.skip_reason is not None:
                state.warnings.append(
                    f"Abruf abgebrochen: {state.skip_reason}"
                )
        if state.foreign:
            state.warnings.append(
                f"{state.foreign} Auslandsstellen ausgeblendet "
                f"(erlaubte Laender: {', '.join(self._allowed_countries())})."
            )
        return SourceCrawlReport(
            source_name=source.name,
            status=status,
            skip_reason=reason,
            jobs=tuple(state.jobs),
            warnings=tuple(warnings + state.warnings),
            foreign_count=state.foreign,
        )

    def _load_robots(
        self, source: JobSource, base_url: str
    ) -> RobotsPolicy | str:
        """Laedt und parst die robots.txt; Fehlergrund als String.

        Args:
            source: Quelle (bestimmt Host und Pause).
            base_url: Basis-URL der Quelle.

        Returns:
            RobotsPolicy bei regularem Abruf, sonst ein lesbarer Grund.
        """
        self._pacer.wait(_host_of(base_url), source.request_pause_seconds)
        policy, reason = evaluate_robots(
            self._fetcher, base_url, self._config.user_agent,
            self._config.timeout_seconds,
        )
        if reason is not None:
            return f"{reason}; Quelle uebersprungen."
        return policy

    def _crawl_feed(
        self,
        source: JobSource,
        base_url: str,
        policy: RobotsPolicy,
        host: str,
        state: _RunState,
    ) -> None:
        """Crawlt eine RSS/Atom-Quelle: Feed abrufen, Eintraege aufnehmen.

        Args:
            source: Die Quelle.
            base_url: Feed-URL.
            policy: Robots-Richtlinie des Hosts.
            host: Hostname fuer Robots-Pruefung der Eintrag-URLs.
            state: Laufzustand mit Budget und Ergebnissen.
        """
        result = self._fetch(source, base_url, policy, host, state)
        if result is None:
            return
        try:
            adapter = self._adapters["rss"]
            entries = adapter.discover(base_url, result)
        except CrawlerError as exc:
            state.warnings.append(f"Feed unbrauchbar: {exc.message}")
            return
        for index, entry in enumerate(entries):
            if not state.take_budget():
                state.warnings.append(
                    self._limit_warning(
                        state,
                        "Feed-Eintraege",
                        "Eintrag",
                        "Eintraege",
                        len(entries) - index,
                    )
                )
                return
            if not self._process(source, entry, policy, host, state):
                return

    def _crawl_page(
        self,
        source: JobSource,
        base_url: str,
        policy: RobotsPolicy,
        host: str,
        state: _RunState,
    ) -> None:
        """Crawlt eine einzelne Seite und wertet JSON-LD JobPostings aus.

        Args:
            source: Die Quelle.
            base_url: Seiten-URL.
            policy: Robots-Richtlinie des Hosts.
            host: Hostname fuer Robots-Pruefung der Posting-URLs.
            state: Laufzustand mit Budget und Ergebnissen.
        """
        result = self._fetch(source, base_url, policy, host, state)
        if result is None:
            return
        try:
            postings = self._jsonld_adapter.discover(base_url, result)
        except CrawlerError as exc:
            state.warnings.append(f"Seite unbrauchbar: {exc.message}")
            return
        for index, posting in enumerate(postings):
            if not state.take_budget():
                state.warnings.append(
                    self._limit_warning(
                        state,
                        "JobPostings auf der Seite",
                        "Posting",
                        "Postings",
                        len(postings) - index,
                    )
                )
                return
            if not self._process(source, posting, policy, host, state):
                return

    def _crawl_html_list(
        self,
        source: JobSource,
        base_url: str,
        policy: RobotsPolicy,
        host: str,
        state: _RunState,
        list_config: HtmlListConfig,
        adapter: HtmlListJobAdapter,
    ) -> None:
        """Crawlt eine HTML-Listenquelle mit konfigurierbaren Selektoren (T05).

        Die Selektorkonfiguration und der Adapter wurden vorab aus der
        Quellennotiz gelesen und validiert. Die Listenseite wird genau einmal
        abgerufen; jeder Kandidat durchlauft dasselbe Budget- und Pruefpunkt
        wie die anderen Adapter.

        Args:
            source: Die Quelle.
            base_url: URL der Listen-Seite.
            policy: Robots-Richtlinie des Hosts.
            host: Hostname fuer Robots-Pruefung der Kandidaten-URLs.
            state: Laufzustand mit Budget und Ergebnissen.
            list_config: Gueltige Selektorkonfiguration der Quelle.
            adapter: Vorab gebauter, validierter HTML-Listen-Adapter.
        """
        result = self._fetch(source, base_url, policy, host, state)
        if result is None:
            return
        try:
            discoveries = adapter.discover(base_url, result)
        except CrawlerError as exc:
            state.warnings.append(f"HTML-Liste unbrauchbar: {exc.message}")
            return
        if not discoveries:
            state.warnings.append(
                f"HTML-Liste von '{source.name}' enthaelt keine Kandidaten "
                f"fuer item_selector {list_config.item_selector!r}."
            )
            return
        for index, discovery in enumerate(discoveries):
            if not state.take_budget():
                state.warnings.append(
                    self._limit_warning(
                        state,
                        "Listeneintraege",
                        "Eintrag",
                        "Eintraege",
                        len(discoveries) - index,
                    )
                )
                return
            if not self._process(source, discovery, policy, host, state):
                return

    def _crawl_sitemap(
        self,
        source: JobSource,
        base_url: str,
        policy: RobotsPolicy,
        host: str,
        state: _RunState,
    ) -> None:
        """Crawlt sitemap-basiert: Kandidaten-URLs abrufen, JSON-LD auswerten.

        Args:
            source: Die Quelle.
            base_url: Sitemap-URL.
            policy: Robots-Richtlinie des Hosts.
            host: Hostname; Fremd-Host-URLs werden nicht angefragt.
            state: Laufzustand mit Budget und Ergebnissen.
        """
        result = self._fetch(source, base_url, policy, host, state)
        if result is None:
            return
        try:
            candidates = self._sitemap_adapter.discover(base_url, result)
        except CrawlerError as exc:
            state.warnings.append(f"Sitemap unbrauchbar: {exc.message}")
            return
        for index, candidate in enumerate(candidates):
            if not state.take_budget():
                state.warnings.append(
                    self._limit_warning(
                        state,
                        "Sitemap-Seiten",
                        "Seite",
                        "Seiten",
                        len(candidates) - index,
                        verb="abgerufen",
                    )
                )
                return
            if not self._same_host(candidate.url, host):
                state.warnings.append(
                    f"Sitemap-Eintrag {candidate.url} fuehrt zu fremdem Host; "
                    "nicht angefragt."
                )
                continue
            if not policy.is_allowed(candidate.url):
                state.warnings.append(
                    f"robots.txt sperrt {candidate.url}; nicht angefragt."
                )
                continue
            page = self._fetch(source, candidate.url, policy, host, state)
            if page is None:
                continue
            try:
                postings = self._jsonld_adapter.discover(candidate.url, page)
            except CrawlerError as exc:
                state.warnings.append(
                    f"Seite {candidate.url} unbrauchbar: {exc.message}"
                )
                continue
            if not postings:
                state.warnings.append(
                    f"Seite {candidate.url} enthaelt kein JobPosting."
                )
                continue
            for posting in postings:
                if not self._process(source, posting, policy, host, state):
                    return

    def _crawl_api(
        self,
        source: JobSource,
        policy: RobotsPolicy,
        host: str,
        state: _RunState,
    ) -> None:
        """Crawlt eine strukturierte API-Quelle pro Abfragebegriff (T34).

        Die Abruf-URLs stammen aus dem Quellen-Endpoint bzw. der Vorlage des
        Quellentyps. Jeder Begriff wird URL-kodiert abgesetzt; Ergebnisse werden
        ueber Job-ID bzw. URL quellweit dedupliziert, damit ein Begriff-Overlap
        eine Stelle nicht zweimal aufnimmt. Scheitert ein Abruf (403, 429,
        Timeout), endet die Begriffsliste; ohne jede Aufnahme gilt die Quelle
        als uebersprungen mit Grund.

        Args:
            source: Die API-Quelle.
            policy: Robots-Richtlinie (fuer API-Quellen erlaubend).
            host: Erwarteter Host der Abrufe.
            state: Laufzustand mit Budget und Ergebnissen.
        """
        adapter = api_adapter_for(source)
        if adapter is None:
            state.skip_reason = (
                f"Kein Adapter fuer Quellentyp {source.source_type!r}."
            )
            return
        try:
            requests = build_api_requests(source, self._query_terms())
        except ValueError as exc:
            state.skip_reason = f"API-Endpunkt nicht nutzbar: {exc}"
            return
        headers = api_headers(source)
        # API-Host darf vom Basis-Host abweichen (Arbeitsagentur: rest.*);
        # beide Hosts gehoeren zur Quelle, alles andere ist Fremdstrecke.
        allowed_hosts = api_hosts(source)
        seen_keys: set[str] = set()
        for request in requests:
            if self._abort.is_set():
                state.aborted = True
                return
            request_host = _host_of(request.url)
            if request_host not in allowed_hosts:
                state.warnings.append(
                    f"URL {request.url} fuehrt zu fremdem Host; nicht angefragt."
                )
                continue
            result = self._fetch(
                source, request.url, policy, request_host, state, headers=headers
            )
            if result is None:
                if state.skip_reason is not None:
                    # 403/429/Timeout: weitere Begriffe bringen dasselbe
                    # Fehlerbild; Quelle wird mit Grund uebersprungen.
                    return
                continue
            try:
                discoveries = adapter.discover(request.url, result)
            except CrawlerError as exc:
                state.warnings.append(
                    f"API-Antwort {request.url} unbrauchbar: {exc.message}"
                )
                continue
            for index, discovery in enumerate(discoveries):
                key = discovery.external_job_id or discovery.url
                if key in seen_keys:
                    state.deduped += 1
                    continue
                seen_keys.add(key)
                if not state.take_budget():
                    state.warnings.append(
                        self._limit_warning(
                            state,
                            f"Anfragen ueber {len(requests)} Suchbegriffe",
                            "Ergebnis",
                            "Ergebnisse",
                            len(discoveries) - index,
                        )
                    )
                    return
                if not self._process(source, discovery, policy, host, state):
                    return
        if state.deduped:
            state.warnings.append(
                f"{state.deduped} Mehrfachtreffer ueber mehrere Abfragebegriffe "
                "uebersprungen."
            )

    def _limit_warning(
        self,
        state: _RunState,
        scope: str,
        unit_singular: str,
        unit_plural: str,
        remaining: int,
        verb: str = "aufgenommen",
    ) -> str:
        """Formuliert die Limit-Warnung mit echten Mengen (T52).

        Die Meldung nennt die begrenzte Einheit, die tatsaechlich geprueften
        Eintraege, die uebernommenen Stellen und die vom Limit abgeschnittenen
        weiteren Eintraege. Sie entsteht ausschliesslich an der Stelle, an der
        das Limit eine noch nicht verarbeitete Entdeckungsliste real
        abgeschnitten hat; Quellen mit weniger Ergebnissen als dem Limit
        erzeugen sie nie.

        Args:
            state: Laufzustand mit Gepraef- und Aufnahmezaehlern.
            scope: Begrenzte Einheit in der Kopfzeile, z. B. "Feed-Eintraege".
            unit_singular: Einheit der Gezaehlten, Einzahl.
            unit_plural: Einheit der Gezaehlten, Mehrzahl.
            remaining: Von der Liste nicht mehr verarbeitete Entdeckungen.
            verb: Partizip fuer die abgeschnittenen Eintraege.

        Returns:
            Lesbare Warnmeldung fuer die Quellen-Zusammenfassung.
        """

        def unit(count: int) -> str:
            """Einheit inzahlkonform waehlen."""
            return unit_singular if count == 1 else unit_plural

        jobs = len(state.jobs)
        return (
            f"Abfragelimit {self._config.max_pages} {scope} erreicht: "
            f"{state.examined} {unit(state.examined)} geprueft, {jobs} "
            f"{'Stelle' if jobs == 1 else 'Stellen'} uebernommen, "
            f"{remaining} {unit(remaining)} nicht mehr {verb}."
        )

    def _fetch(
        self,
        source: JobSource,
        url: str,
        policy: RobotsPolicy,
        host: str,
        state: _RunState,
        headers: Mapping[str, str] | None = None,
    ) -> FetchResult | None:
        """Holt eine Seite nach Pause, Abbruch- und Robots-Pruefung.

        Args:
            source: Die Quelle (bestimmt Pause pro Host).
            url: Abzurufende URL.
            policy: Robots-Richtlinie (wird vorab geprueft).
            host: Erwarteter Host; Fremd-Hosts werden abgelehnt.
            state: Laufzustand (Abbruch, Fehlergruende).
            headers: Optionale zusaetzliche Header, z. B. der oeffentliche
                Schluessel der Arbeitsagentur-API. Der User-Agent des
                Crawl-Profils gewinnt, damit die Kennung des Laufs erhalten
                bleibt.

        Returns:
            FetchResult oder None bei Abbruch, Robots-Sperre, Fehler oder
            Fremdstrecke; der Grund liegt in state.skip_reason/warnings.
        """
        if self._abort.is_set():
            state.aborted = True
            return None
        if not self._same_host(url, host):
            state.warnings.append(f"URL {url} fuehrt zu fremdem Host; nicht angefragt.")
            return None
        if not policy.is_allowed(url):
            state.warnings.append(f"robots.txt sperrt {url}; nicht angefragt.")
            return None
        self._pacer.wait(host, source.request_pause_seconds)
        try:
            if not headers:
                return self._fetcher.fetch(
                    url,
                    timeout=self._config.timeout_seconds,
                    user_agent=self._config.user_agent,
                )
            return self._fetcher.fetch(
                url,
                timeout=self._config.timeout_seconds,
                user_agent=self._config.user_agent,
                headers=headers,
            )
        except FetchError as exc:
            state.skip_reason = f"{exc.message} ({url})"
            return None

    def _process(
        self,
        source: JobSource,
        job: DiscoveredJob,
        policy: RobotsPolicy,
        host: str,
        state: _RunState
    ) -> bool:
        """Nimmt eine Entdeckung auf, filtert und markiert sie.

        Args:
            source: Die Quelle (Name wird als Anbieter der Rohquelle genutzt).
            job: Die Entdeckung.
            policy: Robots-Richtlinie (unveraendert durchgereicht).
            host: Hostname der Quelle.
            state: Laufzustand mit Ergebnissen.

        Returns:
            False, wenn der Lauf abgebrochen wurde; sonst True.
        """
        if self._abort.is_set():
            state.aborted = True
            return False
        if not job.title.strip():
            state.warnings.append(f"Entdeckung ohne Titel uebersprungen: {job.url}")
            return True
        country = self._country_of(job)
        if not is_within_countries(country, self._allowed_countries()):
            # Nur zaehlen: die Zusammenfassung pro Quelle kommt in _crawl_source,
            # damit 20 Auslandsjobs nicht 20 Zeilen in der Oberflaeche erzeugen.
            state.foreign += 1
            return True
        payload = self._payload(job)
        try:
            result = self._ingestion.ingest_manual(
                payload, provider=source.name, url=job.url
            )
        except IngestionError as exc:
            state.warnings.append(
                f"Aufnahme von {job.url} fehlgeschlagen: {exc.message}"
            )
            return True

        normalized = result.normalized
        matched, reason = self._match_profiles(normalized)
        seen_record = None
        if self._seen_store is not None:
            seen_record = self._seen_store.find(
                company_name=normalized.company,
                title=normalized.title,
                url=normalized.url,
            )
        applied = (
            seen_record is not None
            and (seen_record.disposition or "").casefold().startswith("beworben")
        )
        state.found += 1
        if result.duplicate is None:
            state.new += 1
        if matched:
            state.interesting += 1
        state.jobs.append(
            CrawledJob(
                normalized=normalized,
                matched=matched,
                match_reason=reason,
                duplicate=result.duplicate is not None,
                seen=seen_record is not None,
                seen_disposition=seen_record.disposition if seen_record else None,
                applied=applied,
                warnings=tuple(normalized.warnings),
            )
        )
        return True

    def _payload(self, job: DiscoveredJob) -> dict[str, Any]:
        """Baut den Ingestion-Payload einer Entdeckung.

        Args:
            job: Die Entdeckung mit ihren Feldern.

        Returns:
            Dict fuer IngestionService.ingest_manual (nur gefuellte Felder).
        """
        payload: dict[str, Any] = {"title": job.title}
        if job.company:
            payload["company"] = job.company
        if job.location:
            payload["location"] = job.location
        if job.external_job_id:
            payload["external_job_id"] = job.external_job_id
        if job.deadline:
            payload["deadline"] = job.deadline
        if job.description:
            payload["job_text"] = job.description
        if job.published_at:
            payload["published_at"] = job.published_at
        return payload

    def _country_of(self, job: DiscoveredJob) -> str | None:
        """Ermittelt das Land einer Entdeckung fuer den Laenderfilter.

        API-Adapter liefern das Land meist direkt (Ländercode der API). Fehlt
        er, wird der Ort und zuletzt der Titel ausgewertet, weil RSS-Titel
        commonly 'Stelle (Muenchen, DE)' lauten.

        Args:
            job: Die Entdeckung.

        Returns:
            Zweistelliger Grossbuchstaben-Code oder None bei unbekanntem Land.
        """
        direct = normalize_country(job.country)
        if direct is not None:
            return direct
        return country_from_location(job.location or job.title)

    def _allowed_countries(self) -> tuple[str, ...]:
        """Liefert die erlaubten Ländercodes des Laufs.

        Returns:
            Grossbuchstaben-Codes; die Konfiguration des Crawlers, sonst der
            Default Deutschland.
        """
        countries = tuple(self._config.allowed_countries or DEFAULT_ALLOWED_COUNTRIES)
        return tuple(normalize_country(code) or code.strip().upper() for code in countries)

    def _query_terms(self) -> tuple[str, ...]:
        """Sammelt die Abfragebegriffe fuer API-Quellen.

        Eine ausdruecklich in :class:`CrawlConfig` gesetzte Begriffsliste hat
        Vorrang (z. B. ein einzelner Begriff aus der Suchmaske der
        Oberflaeche). Sonst werden die Begriffe der aktiven Profile in
        Reihenfolge der Profilverwaltung zusammengeführt; ohne aktive Profile
        oder ohne eigene Begriffe gilt der fachliche Default.

        Returns:
            Tuple nicht leerer, eindeutiger Suchbegriffe.
        """
        configured = tuple(self._config.query_terms)
        if configured:
            return configured
        terms: list[str] = []
        seen: set[str] = set()
        for profile in self._profiles:
            if not profile.active:
                continue
            for term in profile.resolved_query_terms():
                if term.casefold() not in seen:
                    seen.add(term.casefold())
                    terms.append(term)
        return tuple(terms) if terms else DEFAULT_QUERY_TERMS

    def _match_profiles(self, normalized: NormalizedJob) -> tuple[bool, str]:
        """Filtert eine Aufnahme gegen die aktiven Suchprofile.

        Args:
            normalized: Die normalisierte Aufnahme.

        Returns:
            Tuple (matched, Begruendung). Ohne aktive Profile lautet die
            Begruendung 'kein aktives Suchprofil'.
        """
        text = f"{normalized.title}\n{normalized.job_text or ''}"
        active = [profile for profile in self._profiles if profile.active]
        if not active:
            return False, "kein aktives Suchprofil"
        best: FilterResult | None = None
        for profile in active:
            outcome = apply_search_profile(profile, text, normalized.location, title=normalized.title)
            if outcome.matched:
                return True, outcome.reason
            if best is None:
                best = outcome
        return False, best.reason if best else "kein aktives Suchprofil"

    def _record_statistics(
        self, source: JobSource, state: _RunState, started_at: datetime
    ) -> None:
        """Aktualisiert die Statistikspalten der Quelle und schreibt den Lauf.

        Neben den additiven Spalten (found/new/interesting, last_run_at) wird
        genau ein ``SourceRunRecord`` in die Tabelle search_runs geschrieben,
        damit die Ertragsstatistik 'Treffer pro Lauf' (T05) auf echten
        Laeufen basiert.

        Args:
            source: Die Quelle.
            state: Abschlusszustand des Laufs.
            started_at: Startzeitpunkt des Laufs (UTC).
        """
        source.found_total += state.found
        source.new_total += state.new
        source.interesting_total += state.interesting
        finished_at = datetime.now(timezone.utc)
        source.last_run_at = finished_at
        if self._source_store is not None and source.id is not None:
            self._source_store.update(source)
        if self._run_store is not None and source.id is not None:
            if state.aborted:
                success, error = False, "Lauf durch Nutzer abgebrochen."
            elif state.skip_reason is not None and not state.jobs:
                success, error = False, state.skip_reason
            else:
                success, error = True, None
            self._run_store.record_run(
                SourceRunRecord(
                    source_id=source.id,
                    started_at=started_at,
                    finished_at=finished_at,
                    found_total=state.found,
                    new_total=state.new,
                    interesting_total=state.interesting,
                    success=success,
                    error_message=error,
                )
            )

    @staticmethod
    def _same_host(url: str, host: str) -> bool:
        """Prueft, ob eine URL auf denselben Host zeigt (Fremdstrecken-Schutz).

        Args:
            url: Zu pruefende URL.
            host: Erwarteter Hostname (netloc, lowercase).

        Returns:
            True bei gleichem netloc (case-insensitive).
        """
        return (urlsplit(url).netloc or "").lower() == host


class _RunState:
    """Interner Zustand eines Source-Laufs (Budget, Ergebnisse, Fehler).

    Attribute:
        jobs: Aufnahmen in Reihenfolge.
        warnings: Lauf-Warnungen.
        found/new/interesting: Zaehler fuer die Quellenstatistik.
        foreign: Auslandsstellen, die der Laenderfilter verworfen hat (T34).
        deduped: Mehrfachtreffer desselben Jobs ueber mehrere Suchbegriffe.
        aborted: True nach Nutzerabbruch im Lauf.
        skip_reason: Grund eines Request-Fehlers (403/429/Timeout).
        budget: Verbleibende Seiten (Seitenlimit).
        examined: Entdeckungen, die das Limit durchliefen (T52).
    """

    def __init__(self, budget: int = DEFAULT_MAX_PAGES) -> None:
        """Initialisiert den Laufzustand mit dem Standard-Budget.

        Args:
            budget: Seitenlimit des Laufs; wird vom Engine-Aufrufer gesetzt.
        """
        self.jobs: list[CrawledJob] = []
        self.warnings: list[str] = []
        self.found = 0
        self.new = 0
        self.interesting = 0
        self.foreign = 0
        self.deduped = 0
        self.aborted = False
        self.skip_reason: str | None = None
        self.budget = budget
        self.examined = 0

    def take_budget(self) -> bool:
        """Verbraucht eine Seiten-Einheit; False bei erschoepftem Budget.

        Bei erfolgreicher Entnahme wird der Gepraef-zaehler erhoeht, damit die
        Limit-Warnung beziffern kann, wie viele Eintraege tatsaechlich
        geprueft wurden und wie viele das Limit abgeschnitten hat.
        """
        if self.budget <= 0:
            return False
        self.budget -= 1
        self.examined += 1
        return True


def _host_of(url: str) -> str:
    """Extrahiert den Host (netloc, lowercase) aus einer URL.

    Args:
        url: Beliebige URL.

    Returns:
        netloc in Kleinschreibung; leerer String ohne Host.
    """
    return (urlsplit(url).netloc or "").lower()
