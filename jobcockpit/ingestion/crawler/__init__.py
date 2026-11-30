"""Kontrollierte Crawler-Engine fuer freigegebene Quellen (T04, tasks/PHASE2.md).

Das Paket stellt eine austauschbare Fetcher-Schnittstelle (Protocol), eine
`urllib`-Produktimplementierung, `robots.txt`-Auswertung, Pause pro Host
(mindestens 2 s), Timeout, Seitenlimit, Abbruch und Fehlerbehandlung bereit.
Adapter entdecken Stellen in RSS/Atom-Feeds, JSON-LD `JobPosting`-Blöcken und
Sitemaps. Gefundene Anzeigen laufen durch die vorhandene Ingestion-Pipeline
(Rohquelle, URL, Abrufzeit, Fingerprint, Duplikaterkennung) und werden gegen
die Suchprofile gefiltert; bereits gesehene/beworbene Stellen werden markiert.

Grundsätze (PHASE2.md, AGENTS.md):
- Gecrawlt wird nur auf ausdruecklichen Nutzerklick und nur fuer freigegebene,
  aktivierte Quellen mit crawlbarem Typ.
- Kein Login, kein Captcha-Umgehen, keine Browser-Automation; 403/429 oder
  eine `robots.txt`-Sperre ueberspringen die Quelle mit klarer Meldung.
- Seiteninhalt bleibt untrusted content und wird nie als Anweisung gelesen.
- Tests verwenden ausschliesslich Fake-Fetcher mit Fixtures; dieses Modul
  fuehrt ohne Nutzeraktion niemals echte Netzwerkzugriffe aus.
"""
from jobcockpit.ingestion.crawler.adapters import (
    DiscoveredJob,
    JsonLdJobPostingAdapter,
    PageAdapter,
    RssAtomAdapter,
    SitemapAdapter,
)
from jobcockpit.ingestion.crawler.api_adapters import (
    API_SOURCE_TYPES,
    ApiJobAdapter,
    ApiRequest,
    ArbeitsagenturApiAdapter,
    AshbyApiAdapter,
    GreenhouseApiAdapter,
    SmartRecruitersApiAdapter,
    SuccessFactorsRssAdapter,
    api_adapter_for,
    api_headers,
    api_hosts,
    build_api_requests,
)
from jobcockpit.ingestion.crawler.engine import (
    DEFAULT_ALLOWED_COUNTRIES,
    CrawlConfig,
    CrawledJob,
    CrawlEngine,
    CrawlRunReport,
    SourceCrawlReport,
    SourceStatus,
)
from jobcockpit.ingestion.crawler.exceptions import (
    CrawlerError,
    FetchError,
    HttpFetchError,
)
from jobcockpit.ingestion.crawler.fetcher import (
    DEFAULT_TIMEOUT_SECONDS,
    USER_AGENT,
    Fetcher,
    FetchResult,
    UrllibFetcher,
)
from jobcockpit.ingestion.crawler.geo import (
    country_from_location,
    is_within_countries,
    normalize_country,
)
from jobcockpit.ingestion.crawler.robots import (
    RobotsPolicy,
    RobotsRule,
    evaluate_robots,
    parse_robots_txt,
)

__all__ = [
    "API_SOURCE_TYPES",
    "DEFAULT_ALLOWED_COUNTRIES",
    "DEFAULT_TIMEOUT_SECONDS",
    "USER_AGENT",
    "ApiJobAdapter",
    "ApiRequest",
    "ArbeitsagenturApiAdapter",
    "AshbyApiAdapter",
    "CrawlConfig",
    "CrawlEngine",
    "CrawlRunReport",
    "CrawledJob",
    "CrawlerError",
    "DiscoveredJob",
    "FetchError",
    "FetchResult",
    "Fetcher",
    "GreenhouseApiAdapter",
    "HttpFetchError",
    "JsonLdJobPostingAdapter",
    "PageAdapter",
    "RobotsPolicy",
    "RobotsRule",
    "RssAtomAdapter",
    "SitemapAdapter",
    "SmartRecruitersApiAdapter",
    "SourceCrawlReport",
    "SourceStatus",
    "SuccessFactorsRssAdapter",
    "UrllibFetcher",
    "api_adapter_for",
    "api_headers",
    "api_hosts",
    "build_api_requests",
    "country_from_location",
    "evaluate_robots",
    "is_within_countries",
    "normalize_country",
    "parse_robots_txt",
]
