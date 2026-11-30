"""Tests fuer die API-Quellen T34 (Arbeitsagentur, SuccessFactors, SmartRecruiters, Greenhouse, Ashby).

Alle Antworten stammen aus den gespeicherten Live-Fixtures in
``tests/fixtures/live_samples``; ein Fake-Fetcher liefert sie ohne jedes
Netzwerk (AGENTS.md, PHASE2.md). Geprueft werden: Adapterergebnisse je Fixture
(Anzahl, Titel, Firma, Ort, Link des ersten Jobs), Endpoint- und Header-Planung
pro Suchbegriff, Deduplizierung ueber mehrere Begriffe, Laenderfilter mit
Auslandszaehler, Ueberspringen bei 403/429 inkl. Weiterlauf der naechsten
Quelle, der Wegfall der robots.txt-Anfrage bei API-Typen und die unveraenderte
Host-Pause.
"""
from __future__ import annotations

from pathlib import Path
from typing import Mapping
from urllib.parse import quote

import pytest

from jobcockpit.domain.models import JobSource, SourceApproval
from jobcockpit.ingestion.crawler.api_adapters import (
    API_SOURCE_TYPES,
    BA_API_KEY,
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
    MIN_PAUSE_SECONDS,
    CrawlConfig,
    CrawlEngine,
    SourceStatus,
)
from jobcockpit.ingestion.crawler.exceptions import (
    CrawlerError,
    FetchError,
    HttpFetchError,
)
from jobcockpit.ingestion.crawler.fetcher import USER_AGENT, FetchResult
from jobcockpit.ingestion.crawler.geo import (
    country_from_location,
    is_within_countries,
    normalize_country,
)

FIXTURES = Path(__file__).parent / "fixtures" / "live_samples"

BA_BASE = "https://www.arbeitsagentur.de/jobsuche/"
BA_HOST = "rest.arbeitsagentur.de"
BA_ENDPOINT = (
    f"https://{BA_HOST}/jobboerse/jobsuche-service/pc/v6/jobs"
    "?was={q}&size=5&page=1"
)
BA_URL_CAE = (
    f"https://{BA_HOST}/jobboerse/jobsuche-service/pc/v6/jobs"
    "?was=CAE&size=5&page=1"
)
BA_URL_FEM = (
    f"https://{BA_HOST}/jobboerse/jobsuche-service/pc/v6/jobs"
    "?was=FEM&size=5&page=1"
)

ZF_BASE = "https://jobs.zf.com/careers/"
ZF_ENDPOINT = "https://jobs.zf.com/services/rss/job/?locale=de_DE&keywords={q}"
ZF_URL = "https://jobs.zf.com/services/rss/job/?locale=de_DE&keywords=Simulation"

BMW_BASE = "https://jobs.bmwgroup.com/de"
BMW_ENDPOINT = "https://jobs.bmwgroup.com/services/rss/job/?locale=de_DE&keywords={q}"
BMW_URL = (
    "https://jobs.bmwgroup.com/services/rss/job/?locale=de_DE&keywords=CAE"
)

SR_BASE = "https://jobs.bosch.com/"
SR_ENDPOINT = (
    "https://api.smartrecruiters.com/v1/companies/BoschGroup/postings"
    "?q={q}&country=de&limit=100"
)
SR_URL = (
    "https://api.smartrecruiters.com/v1/companies/BoschGroup/postings"
    "?q=Simulation&country=de&limit=100"
)

GH_BASE = "https://boards.greenhouse.io/simscale"
GH_ENDPOINT = "https://boards-api.greenhouse.io/v1/boards/simscale/jobs"

ASHBY_BASE = "https://jobs.ashbyhq.com/neuralconcept"
ASHBY_ENDPOINT = "https://api.ashbyhq.com/posting-api/job-board/neuralconcept"


def _fixture(name: str) -> bytes:
    """Liest eine Live-Fixture als Roobytes."""
    path = FIXTURES / name
    if not path.is_file():
        pytest.skip(f"Historische Testfixture fehlt im Quellarchiv: {name}")
    return path.read_bytes()


def _result(url: str, body: bytes, status: int = 200) -> FetchResult:
    """Erzeugt eine FetchResult-Antwort fuer den Fake-Fetcher."""
    return FetchResult(url=url, status_code=status, body=body)


class FakeApiFetcher:
    """Deterministischer Fetcher mit festem URL-Plan; zeichnet Header auf.

    Unbekannte URLs brechen den Test sofort ab, damit kein stiller
    Netzwerkzugriff moeglich ist.
    """

    def __init__(self, responses: Mapping[str, FetchResult | Exception]) -> None:
        """Speichert den Antwortplan (URL -> Antwort oder Exception)."""
        self._responses = dict(responses)
        self.requested: list[str] = []
        self.headers: list[dict[str, str]] = []
        self.user_agents: list[str] = []

    def fetch(
        self,
        url: str,
        *,
        timeout: float = 15.0,
        user_agent: str = USER_AGENT,
        headers: Mapping[str, str] | None = None,
    ) -> FetchResult:
        """Liefert die geplante Antwort und protokolliert den Request."""
        self.requested.append(url)
        self.headers.append(dict(headers or {}))
        self.user_agents.append(user_agent)
        entry = self._responses.get(url)
        if entry is None:
            raise AssertionError(f"Unerwartete Anfrage im Test: {url}")
        if isinstance(entry, Exception):
            raise entry
        return entry


def _source(name: str, source_type: str, base_url: str, **overrides: object) -> JobSource:
    """Erzeugt eine aktivierte, freigegebene API-Quelle."""
    data: dict[str, object] = {
        "name": name,
        "source_type": source_type,
        "base_url": base_url,
        "enabled": True,
        "approval_status": SourceApproval.FREIGEGEBEN,
    }
    data.update(overrides)
    return JobSource(**data)  # type: ignore[arg-type]


def _engine(fetcher: FakeApiFetcher, sleeps: list[float], **kwargs: object) -> CrawlEngine:
    """Engine mit stiller Uhr (monotonic==0) und abgefangener sleep."""
    return CrawlEngine(
        fetcher,
        monotonic=lambda: 0.0,
        sleep=sleeps.append,
        **kwargs,
    )


def _discover(adapter: object, url: str, fixture_name: str) -> list[object]:
    """Laesst einen Adapter ueber einer Fixture-Antwort laufen."""
    return adapter.discover(url, _result(url, _fixture(fixture_name)))  # type: ignore[union-attr]


# --- Adapter: ein Fixture-Test pro Quelle ------------------------------------


def test_arbeitsagentur_adapter_liefert_anzahl_und_ersten_job() -> None:
    """Die v6-Antwort liefert 5 Stellen; der erste Job traegt Titel, Firma, Ort, Link."""
    source = _source("Bundesagentur fuer Arbeit", "ba_api", BA_BASE)
    jobs = _discover(ArbeitsagenturApiAdapter(source), BA_URL_CAE,
                     "ba_v6_jobs_berechnungsingenieur.json")
    assert len(jobs) == 5
    first = jobs[0]
    assert first.title == "Berechnungsingenieur (m/w/d)"
    assert first.company == "FERCHAU GmbH Niederlassung Berlin"
    assert first.location == "10117, Berlin, BERLIN"
    assert first.url == (
        "https://www.arbeitsagentur.de/jobsuche/jobdetail/"
        "12265-519148_JB5259045-S"
    )
    assert first.external_job_id == "12265-519148_JB5259045-S"
    assert first.country == "DE"
    assert first.published_at == "2026-09-29"


def test_successfactors_rss_adapter_liefert_bmw_job() -> None:
    """Ein RSS-Item liefert Titel, Quelle als Firma, Ort und Veroeffentlichung."""
    source = _source("BMW Group Careers", "successfactors_rss", BMW_BASE)
    jobs = _discover(SuccessFactorsRssAdapter(source), BMW_URL,
                     "successfactors_rss_bmw_cae.xml")
    assert len(jobs) == 1
    first = jobs[0]
    assert first.title.startswith("PhD Explainable VLMs")
    assert first.company == "BMW Group Careers"
    assert first.location == "Munich, BY, DE, 80809"
    assert first.country == "DE"
    assert first.published_at == "2026-09-22"
    assert first.url.startswith("https://jobs.bmwgroup.com/job/Munich-")


def test_smartrecruiters_adapter_liefert_ersten_job() -> None:
    """Die Posting-Antwort nennt 14 Treffer, uebermittelt aber 5 Inhalte."""
    source = _source("Bosch Group", "smartrecruiters", SR_BASE)
    jobs = _discover(SmartRecruitersApiAdapter(source), SR_URL,
                     "smartrecruiters_bosch_simulation.json")
    assert len(jobs) == 5
    first = jobs[0]
    assert first.title == "Master Thesis Agentic AI System for a Semiconductor Database"
    assert first.company == "Bosch Group"
    assert first.location == "Renningen, BW, Germany"
    assert first.url == "https://jobs.smartrecruiters.com/BoschGroup/744000152642229"
    assert first.country == "DE"
    assert first.published_at == "2026-09-30"


def test_greenhouse_adapter_liefert_ersten_job() -> None:
    """Die Board-Antwort liefert 2 Stellen inkl. gehaengtem Ort und Link."""
    source = _source("SimScale", "greenhouse", GH_BASE)
    jobs = _discover(GreenhouseApiAdapter(source), GH_ENDPOINT,
                     "greenhouse_simscale.json")
    assert len(jobs) == 2
    first = jobs[0]
    assert first.title == "Customer Success Manager (m/f/d)"
    assert first.company == "SimScale"
    assert first.location == "North America and Remote"
    assert first.url == "https://www.simscale.com/jobs/8429490002?gh_jid=8429490002"
    assert first.external_job_id == "8429490002"
    assert first.published_at == "2026-03-06"


def test_ashby_adapter_liefert_ersten_job() -> None:
    """Die Posting-Antwort liefert 6 Stellen; der erste Job traegt jobUrl und Ort."""
    source = _source("NeuralConcept", "ashby", ASHBY_BASE)
    jobs = _discover(AshbyApiAdapter(source), ASHBY_ENDPOINT, "ashby_neuralconcept.json")
    assert len(jobs) == 6
    first = jobs[0]
    assert first.title == "Revenue Operations Manager - Switzerland"
    assert first.company == "NeuralConcept"
    assert first.location == "Lausanne"
    assert first.url == (
        "https://jobs.ashbyhq.com/neuralconcept/"
        "1739d761-6522-4e92-a241-8f2305568073"
    )
    assert first.country == "CH"


def test_api_adapter_fuer_jeden_api_quellentyp() -> None:
    """Jeder freigegebene API-Typ bekommt seinen Adapter; unbekannte Typen nicht."""
    expected = {
        "ba_api": ArbeitsagenturApiAdapter,
        "successfactors_rss": SuccessFactorsRssAdapter,
        "smartrecruiters": SmartRecruitersApiAdapter,
        "greenhouse": GreenhouseApiAdapter,
        "ashby": AshbyApiAdapter,
    }
    assert set(expected) == set(API_SOURCE_TYPES)
    for source_type, adapter_class in expected.items():
        source = _source("Quelle", source_type, "https://example.de/")
        assert isinstance(api_adapter_for(source), adapter_class)
    assert api_adapter_for(_source("Q", "rss", "https://example.de/")) is None


# --- Adapter: Fehler- und Randfaelle ----------------------------------------


def test_json_adapter_scheitert_erklaerbar_bei_ungueltigem_json() -> None:
    """Kein JSON fuehrt zu CrawlerError statt zu einer leeren Ergebnisliste."""
    source = _source("Bosch Group", "smartrecruiters", SR_BASE)
    with pytest.raises(CrawlerError) as excinfo:
        SmartRecruitersApiAdapter(source).discover(
            SR_URL, _result(SR_URL, b"<html>kein json</html>")
        )
    assert "kein JSON" in excinfo.value.message


def test_json_adapter_leert_ohne_erwartete_liste() -> None:
    """Ein gueltiges JSON ohne Stellenliste ist kein Fehler, sondern leer."""
    source = _source("SimScale", "greenhouse", GH_BASE)
    jobs = GreenhouseApiAdapter(source).discover(
        GH_ENDPOINT, _result(GH_ENDPOINT, b'{"jobs": "keine Liste"}')
    )
    assert jobs == []


def test_successfactors_adapter_scheitert_ohne_rss_wurzel() -> None:
    """XML ohne RSS-Wurzel wird als unbrauchbarer Feed gemeldet."""
    source = _source("BMW Group Careers", "successfactors_rss", BMW_BASE)
    with pytest.raises(CrawlerError) as excinfo:
        SuccessFactorsRssAdapter(source).discover(
            BMW_URL, _result(BMW_URL, b"<html><body>kein Feed</body></html>")
        )
    assert "RSS" in excinfo.value.message


def test_successfactors_adapter_leert_ohne_items() -> None:
    """Ein leerer Feed ist kein Fehler: keine Entdeckungen."""
    source = _source("BMW Group Careers", "successfactors_rss", BMW_BASE)
    jobs = SuccessFactorsRssAdapter(source).discover(
        BMW_URL, _result(BMW_URL, b"<rss><channel></channel></rss>")
    )
    assert jobs == []


# --- Endpoint- und Header-Planung -------------------------------------------


def test_ba_endpoint_ohne_platzhalter_erhaelt_suchbegriff_und_parameter() -> None:
    """Der Katalog-Endpoint der Arbeitsagentur bekommt was/size/page ergaenzt."""
    source = _source(
        "Bundesagentur fuer Arbeit",
        "ba_api",
        BA_BASE,
        endpoint="https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs",
    )
    requests = build_api_requests(source, ["Strukturmechanik"])
    assert len(requests) == 1
    url = requests[0].url
    assert "was=Strukturmechanik" in url
    assert "size=50" in url
    assert "page=1" in url


def test_suchbegriffe_werden_url_kodiert() -> None:
    """Leerzeichen und Sonderzeichen im Begriff erreichen die API kodiert."""
    source = _source("BMW Group Careers", "successfactors_rss", BMW_BASE,
                     endpoint=BMW_ENDPOINT)
    requests = build_api_requests(source, ["Mechanical Engineer (m/w/d)"])
    assert "keywords=Mechanical%20Engineer%20%28m%2Fw%2Fd%29" in requests[0].url
    assert requests[0].term == "Mechanical Engineer (m/w/d)"


def test_vorhandene_query_parameter_haben_vorrang() -> None:
    """Ein Begriff wird ergaenzt, vorhandene Parameter werden nicht ersetzt."""
    source = _source(
        "Bundesagentur fuer Arbeit",
        "ba_api",
        BA_BASE,
        endpoint=(
            "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs"
            "?size=5&veroeffentlichtseit=28"
        ),
    )
    requests = build_api_requests(source, ["CAE"])
    url = requests[0].url
    assert "was=CAE" in url
    assert "size=5" in url
    assert "veroeffentlichtseit=28" in url


def test_doppelte_begriffe_produzieren_nur_einen_abruf() -> None:
    """Identische Begriffe (case-insensitive) werden zusammengefasst."""
    source = _source("BMW Group Careers", "successfactors_rss", BMW_BASE,
                     endpoint=BMW_ENDPOINT)
    requests = build_api_requests(source, ["CAE", "cae", "  ", "FEM"])
    assert [request.term for request in requests] == ["CAE", "FEM"]


def test_quellen_ohne_serverseitige_suche_werden_einmal_abgerufen() -> None:
    """Greenhouse und Ashby holen alle Stellen in einem Request."""
    for source_type, base, endpoint in (
        ("greenhouse", GH_BASE, GH_ENDPOINT),
        ("ashby", ASHBY_BASE, ASHBY_ENDPOINT),
    ):
        source = _source("Quelle", source_type, base, endpoint=endpoint)
        requests = build_api_requests(source, ["CAE", "FEM"])
        assert [request.url for request in requests] == [endpoint]


def test_build_api_requests_ohne_basis_url_oder_typ_scheitert() -> None:
    """Unvollstaendige Quellen werden mit lesbarem Fehler abgewiesen."""
    with pytest.raises(ValueError):
        build_api_requests(_source("Ohne URL", "ba_api", ""), ["CAE"])
    with pytest.raises(ValueError):
        build_api_requests(_source("Kein API-Typ", "rss", "https://x.example/feed"), ["CAE"])
    with pytest.raises(ValueError):
        build_api_requests(
            _source(
                "Bosch Group",
                "smartrecruiters",
                "https://jobs.bosch.com/",
                endpoint="https://api.smartrecruiters.com/v1/companies/{company}/postings",
            ),
            ["CAE"],
        )


def test_api_headers_nur_arbeitsagentur_mit_oeffentlichem_key() -> None:
    """Der Header der Arbeitsagentur ist der oeffentlich sichtbare Client-Key."""
    assert api_headers(_source("BA", "ba_api", BA_BASE)) == {"X-API-Key": BA_API_KEY}
    assert api_headers(_source("BMW", "successfactors_rss", BMW_BASE)) == {}
    assert api_headers(_source("Bosch", "smartrecruiters", SR_BASE)) == {}


def test_api_hosts_erlaubt_basis_und_api_host() -> None:
    """API-Host und Basis-URL-Host gelten beide als zur Quelle gehoerig."""
    source = _source("BA", "ba_api", BA_BASE, endpoint=BA_ENDPOINT.format(q="CAE"))
    assert api_hosts(source) == ("www.arbeitsagentur.de", BA_HOST)


# --- Laenderfilter (geo) -----------------------------------------------------


def test_laenderfilter_verwirft_ausland_und_behaelt_inland() -> None:
    """'(Jinan City 2, CN)' faellt durch den DE-Filter, '(Muenchen, DE)' bleibt."""
    assert country_from_location("Jinan City 2, CN") == "CN"
    assert country_from_location("Muenchen, DE") == "DE"
    assert not is_within_countries("CN", DEFAULT_ALLOWED_COUNTRIES)
    assert is_within_countries("DE", DEFAULT_ALLOWED_COUNTRIES)


def test_laenderfilter_laesst_unbekanntes_land_durch() -> None:
    """Ohne erkennbares Land wird die Stelle nicht verworfen (dokumentierte Grenze)."""
    assert country_from_location("North America and Remote") is None
    assert is_within_countries(None, DEFAULT_ALLOWED_COUNTRIES)


def test_bundesland_ist_kein_land() -> None:
    """'BY' und 'BW' duerfen nicht als Laendercode fehlgedeutet werden."""
    assert normalize_country("BY") is None
    assert country_from_location("Munich, BY, 80809") is None
    assert normalize_country("DEUTSCHLAND") == "DE"


# --- Engine-Integration ------------------------------------------------------


def test_engine_crawlt_arbeitsagentur_ohne_robots_mit_header() -> None:
    """API-Quellen fragen keine robots.txt ab; der API-Key und der User-Agent sitzen."""
    fetcher = FakeApiFetcher({BA_URL_CAE: _result(BA_URL_CAE, _fixture(
        "ba_v6_jobs_berechnungsingenieur.json"))})
    engine = _engine(
        fetcher,
        [],
        config=CrawlConfig(query_terms=("CAE",)),
    )
    report = engine.crawl_source(
        _source("Bundesagentur fuer Arbeit", "ba_api", BA_BASE, endpoint=BA_ENDPOINT)
    )
    assert report.status is SourceStatus.OK
    assert len(report.jobs) == 5
    assert fetcher.requested == [BA_URL_CAE]
    assert fetcher.headers[0] == {"X-API-Key": BA_API_KEY}
    assert fetcher.user_agents[0] == USER_AGENT
    first = report.jobs[0]
    assert first.normalized.title == "Berechnungsingenieur (m/w/d)"
    assert first.normalized.company == "FERCHAU GmbH Niederlassung Berlin"
    assert first.normalized.location == "10117, Berlin, BERLIN"
    assert first.normalized.url == (
        "https://www.arbeitsagentur.de/jobsuche/jobdetail/12265-519148_JB5259045-S"
    )


def test_engine_verwirft_alle_auslandsstellen_und_zaehlt_sie() -> None:
    """Das ZF-Fixture liegt komplett im Ausland: 20 Stellen, 0 Aufnahmen."""
    fetcher = FakeApiFetcher({ZF_URL: _result(ZF_URL, _fixture(
        "successfactors_rss_zf_simulation.xml"))})
    engine = _engine(fetcher, [], config=CrawlConfig(query_terms=("Simulation",), allowed_countries=("DE",)))
    report = engine.crawl_source(
        _source("ZF Careers", "successfactors_rss", ZF_BASE, endpoint=ZF_ENDPOINT)
    )
    assert report.jobs == ()
    assert report.foreign_count == 20
    assert report.status is SourceStatus.OK
    assert any("20 Auslandsstellen ausgeblendet" in warning for warning in report.warnings)


def test_engine_behaelt_inlandsstelle_aus_rss_titel() -> None:
    """Die BMW-Stelle (Munich, BY, DE) bleibt erhalten und wird aufgenommen."""
    fetcher = FakeApiFetcher({BMW_URL: _result(BMW_URL, _fixture(
        "successfactors_rss_bmw_cae.xml"))})
    engine = _engine(fetcher, [], config=CrawlConfig(query_terms=("CAE",)))
    report = engine.crawl_source(
        _source("BMW Group Careers", "successfactors_rss", BMW_BASE,
                endpoint=BMW_ENDPOINT)
    )
    assert report.foreign_count == 0
    assert len(report.jobs) == 1
    assert report.jobs[0].normalized.location == "Munich, BY, DE, 80809"


def test_engine_mischt_ausland_und_inland_zaehlt_richtig() -> None:
    """Ein Adapter mit Ausland und Inland liefert nur die Inlandsstelle."""
    mixed = (
        b"<rss><channel>"
        b"<item><title>Engineer (Jinan City 2, CN)</title>"
        b"<link>https://jobs.zf.com/job/cn-1</link></item>"
        b"<item><title>Simulationsingenieur (Muenchen, DE)</title>"
        b"<link>https://jobs.zf.com/job/de-1</link></item>"
        b"<item><title>Engineer (Krakow, PL)</title>"
        b"<link>https://jobs.zf.com/job/pl-1</link></item>"
        b"</channel></rss>"
    )
    fetcher = FakeApiFetcher({ZF_URL: _result(ZF_URL, mixed)})
    engine = _engine(fetcher, [], config=CrawlConfig(query_terms=("Simulation",), allowed_countries=("DE",)))
    report = engine.crawl_source(
        _source("ZF Careers", "successfactors_rss", ZF_BASE, endpoint=ZF_ENDPOINT)
    )
    assert len(report.jobs) == 1
    assert report.jobs[0].normalized.title == "Simulationsingenieur (Muenchen, DE)"
    assert report.foreign_count == 2


def test_engine_erlaubt_andere_laender_konfiguration() -> None:
    """Ein breiterer Laenderfilter (DE, CH) laesst die Ashby-Jobs durch."""
    fetcher = FakeApiFetcher({ASHBY_ENDPOINT: _result(
        ASHBY_ENDPOINT, _fixture("ashby_neuralconcept.json"))})
    engine = _engine(
        fetcher,
        [],
        config=CrawlConfig(allowed_countries=("DE", "CH")),
    )
    report = engine.crawl_source(
        _source("NeuralConcept", "ashby", ASHBY_BASE, endpoint=ASHBY_ENDPOINT)
    )
    assert len(report.jobs) == 4
    assert report.foreign_count == 2


def test_engine_dedupliziert_gleiche_stelle_ueber_mehrere_begriffe() -> None:
    """Zwei Begriffe mit derselben Antwort nehmen jede Stelle nur einmal auf."""
    fixture = _fixture("ba_v6_jobs_berechnungsingenieur.json")
    fetcher = FakeApiFetcher({
        BA_URL_CAE: _result(BA_URL_CAE, fixture),
        BA_URL_FEM: _result(BA_URL_FEM, fixture),
    })
    engine = _engine(fetcher, [], config=CrawlConfig(query_terms=("CAE", "FEM")))
    report = engine.crawl_source(
        _source("Bundesagentur fuer Arbeit", "ba_api", BA_BASE, endpoint=BA_ENDPOINT)
    )
    assert len(report.jobs) == 5
    assert fetcher.requested == [BA_URL_CAE, BA_URL_FEM]
    assert any("5 Mehrfachtreffer" in warning for warning in report.warnings)


@pytest.mark.parametrize("status", [403, 429])
def test_engine_ueberspringt_api_quelle_mit_grund_und_crawlt_weiter(status: int) -> None:
    """403/429 ueberspringen die Quelle mit Grund; die naechste Quelle laeuft weiter."""
    error = HttpFetchError(
        f"HTTP-Status {status} beim Abruf", status_code=status, details=BA_URL_CAE
    )
    fetcher = FakeApiFetcher({
        BA_URL_CAE: error,
        BMW_URL: _result(BMW_URL, _fixture("successfactors_rss_bmw_cae.xml")),
    })
    engine = _engine(fetcher, [], config=CrawlConfig(query_terms=("CAE",)))
    run = engine.run([
        _source("Bundesagentur fuer Arbeit", "ba_api", BA_BASE, endpoint=BA_ENDPOINT),
        _source("BMW Group Careers", "successfactors_rss", BMW_BASE,
                endpoint=BMW_ENDPOINT),
    ])
    ba_report, bmw_report = run.reports
    assert ba_report.status is SourceStatus.SKIPPED
    assert ba_report.skip_reason is not None
    assert str(status) in ba_report.skip_reason
    assert bmw_report.status is SourceStatus.OK
    assert len(bmw_report.jobs) == 1
    assert run.foreign_total == 0


def test_engine_bricht_begriffsliste_nach_fehler_ab_und_laeuft_weiter() -> None:
    """Scheitert ein Begriff, endet die Begriffsliste; die Quelle bleibt OK."""
    fixture = _fixture("ba_v6_jobs_berechnungsingenieur.json")
    fetcher = FakeApiFetcher({
        BA_URL_CAE: _result(BA_URL_CAE, fixture),
        BA_URL_FEM: HttpFetchError(
            "HTTP-Status 429 beim Abruf", status_code=429, details=BA_URL_FEM
        ),
    })
    engine = _engine(fetcher, [], config=CrawlConfig(query_terms=("CAE", "FEM")))
    report = engine.crawl_source(
        _source("Bundesagentur fuer Arbeit", "ba_api", BA_BASE, endpoint=BA_ENDPOINT)
    )
    assert report.status is SourceStatus.OK
    assert len(report.jobs) == 5
    assert fetcher.requested == [BA_URL_CAE, BA_URL_FEM]
    assert any("429" in warning for warning in report.warnings)


def test_engine_api_ohne_jeden_abruf_ueberspringt_quelle_mit_grund() -> None:
    """Ein Fehler gleich im ersten Abruf ueberspringt die Quelle erklaerbar."""
    fetcher = FakeApiFetcher({
        BA_URL_CAE: FetchError("Zeitueberschreitung beim Abruf")
    })
    engine = _engine(fetcher, [], config=CrawlConfig(query_terms=("CAE",)))
    report = engine.crawl_source(
        _source("Bundesagentur fuer Arbeit", "ba_api", BA_BASE, endpoint=BA_ENDPOINT)
    )
    assert report.status is SourceStatus.SKIPPED
    assert report.skip_reason is not None
    assert "Zeitueberschreitung" in report.skip_reason


def test_engine_paust_pro_api_host_mindestens_zwei_sekunden() -> None:
    """Die Host-Pause bleibt auch ohne robots.txt erhalten (min. 2 s)."""
    fixture = _fixture("ba_v6_jobs_berechnungsingenieur.json")
    fetcher = FakeApiFetcher({
        BA_URL_CAE: _result(BA_URL_CAE, fixture),
        BA_URL_FEM: _result(BA_URL_FEM, fixture),
    })
    sleeps: list[float] = []
    engine = _engine(
        fetcher,
        sleeps,
        config=CrawlConfig(query_terms=("CAE", "FEM")),
    )
    engine.crawl_source(
        _source("Bundesagentur fuer Arbeit", "ba_api", BA_BASE,
                endpoint=BA_ENDPOINT, request_pause_seconds=0.5)
    )
    assert len(fetcher.requested) == 2
    assert sleeps and all(pause >= MIN_PAUSE_SECONDS for pause in sleeps)


def test_engine_api_liefert_gleiche_job_objekte_wie_htmlquellen() -> None:
    """API-Jobs besitzen dieselben Provenienzfelder wie die bestehenden Adapter."""
    fetcher = FakeApiFetcher({SR_URL: _result(
        SR_URL, _fixture("smartrecruiters_bosch_simulation.json"))})
    engine = _engine(fetcher, [], config=CrawlConfig(query_terms=("Simulation",)))
    report = engine.crawl_source(
        _source("Bosch Group", "smartrecruiters", SR_BASE, endpoint=SR_ENDPOINT)
    )
    assert len(report.jobs) == 5
    job = report.jobs[0]
    assert job.normalized.url == "https://jobs.smartrecruiters.com/BoschGroup/744000152642229"
    assert job.normalized.fingerprint
    assert job.normalized.retrieved_at is not None
    assert not job.duplicate
    assert job.normalized.untrusted
    assert "optionales Feld 'deadline' fehlt" in job.normalized.warnings


def test_engine_liefert_default_begriffe_ohne_profil_konfiguration() -> None:
    """Ohne Profil- oder Konfigurationsbegriffe werden die fachlichen Defaults genutzt."""
    fixture = _fixture("ba_v6_jobs_berechnungsingenieur.json")
    base = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs"
    terms = (
        "Berechnungsingenieur", "CAE", "FEM", "Simulation", "Strukturmechanik",
        "CFD", "Konstruktionsingenieur", "Entwicklungsingenieur",
        "Mechanical Engineer", "Simulation Engineer",
    )
    responses = {
        f"{base}?was={quote(term, safe='')}&size=5&page=1": _result(
            f"{base}?was={quote(term, safe='')}&size=5&page=1", fixture
        )
        for term in terms
    }
    fetcher = FakeApiFetcher(responses)
    engine = _engine(fetcher, [], config=CrawlConfig(max_pages=200))
    report = engine.crawl_source(
        _source("Bundesagentur fuer Arbeit", "ba_api", BA_BASE, endpoint=BA_ENDPOINT)
    )
    assert len(fetcher.requested) == len(terms)
    assert fetcher.requested[-1].endswith("was=Simulation%20Engineer&size=5&page=1")
    assert len(report.jobs) == 5
    assert report.foreign_count == 0
    assert any("45 Mehrfachtreffer" in warning for warning in report.warnings)


def test_engine_api_ohne_endpoint_nutzt_vorlage_des_quellentyps() -> None:
    """Ohne gesetzten Endpoint greift die Typ-Vorlage aus api_adapters."""
    url = "https://jobs.zf.com/services/rss/job/?locale=de_DE&keywords=CAE"
    fetcher = FakeApiFetcher({url: _result(
        url, _fixture("successfactors_rss_zf_simulation.xml"))})
    engine = _engine(fetcher, [], config=CrawlConfig(query_terms=("CAE",), allowed_countries=("DE",)))
    report = engine.crawl_source(
        _source("ZF Careers", "successfactors_rss", ZF_BASE)
    )
    assert fetcher.requested == [url]
    assert report.foreign_count == 20
    assert report.jobs == ()
