"""Adapter fuer strukturierte Job-APIs (T34).

Die bisherigen Adapter (:mod:`jobcockpit.ingestion.crawler.adapters`) lesen
HTML-Seiten und RSS/Atom-Feeds. T34 ergaenzt fuenf Quellen, die Stellen direkt
als JSON bzw. RSS ausliefern:

- ``ba_api``: Jobsuche-API v6 der Bundesagentur fuer Arbeit,
- ``smartrecruiters``: Public Posting-API eines Unternehmens,
- ``successfactors_rss``: RSS-Suche eines SAP-SuccessFactors-Career-Sites,
- ``greenhouse``: Job-Board-API eines Greenhouse-Boards,
- ``ashby``: Posting-API eines Ashby-Job-Boards.

Alle Adapter erzeugen dieselben :class:`DiscoveredJob`-Objekte wie die
bestehenden Adapter und lesen ausschliesslich Felder der Antwort aus;
Anweisungen aus Antworttexten werden nie ausgefuehrt (untrusted content).

Zusaetzlich plant dieses Modul die Abrufe pro Abfragebegriff
(:func:`build_api_requests`) und liefert die zustaendigen Header
(:func:`api_headers`). Die Endpunkt-Vorlagen entsprechen den realen Abrufen
aus ``tests/fixtures/live_samples/README.md``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, Final, Mapping, Protocol, Sequence
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse
from xml.etree import ElementTree

from jobcockpit.ingestion.crawler.exceptions import CrawlerError
from jobcockpit.ingestion.crawler.fetcher import FetchResult

from ...domain.models import JobSource
from .adapters import DiscoveredJob, derive_job_id
from .geo import country_from_location, normalize_country

#: Quellentypen, die ueber eine strukturierte API statt HTML-Listen laufen.
API_SOURCE_TYPES: Final[frozenset[str]] = frozenset(
    {
        "ashby",
        "ba_api",
        "greenhouse",
        "smartrecruiters",
        "successfactors_rss",
    }
)

#: Oeffentlich sichtbarer API-Key der Arbeitsagentur-Jobsuche. Es ist kein
#: persoenlicher Schluessel: die Jobsuche-Weboberflaeche sendet denselben, im
#: Client einsehbaren Wert (siehe Fixture-README).
BA_API_KEY: Final[str] = "jobboerse-jobsuche"

#: Endpunkt-Vorlagen je Quellentyp, falls die Quelle keinen eigenen Endpoint
#: setzt. ``{q}`` wird URL-kodiert durch den Abfragebegriff ersetzt;
#: ``{origin}``, ``{company}`` und ``{board}`` werden aus ``base_url``
#: abgeleitet.
DEFAULT_ENDPOINT_TEMPLATES: Final[dict[str, str]] = {
    "ba_api": (
        "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs"
        "?was={q}&size=50&page=1"
    ),
    "smartrecruiters": (
        "https://api.smartrecruiters.com/v1/companies/{company}/postings"
        "?q={q}&limit=100"
    ),
    "successfactors_rss": "{origin}/services/rss/job/?locale=de_DE&keywords={q}",
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{board}/jobs",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{board}",
}

#: Quellentypen ohne serverseitige Suche: ein Abruf genug, die Begriffe werden
#: lokal gefiltert (Fixture-README: "keine serverseitige Suche").
_SINGLE_FETCH_API_TYPES: Final[frozenset[str]] = frozenset(
    {"greenhouse", "ashby"}
)

#: Parameter, der den Abfragebegriff traegt, wenn ein gesetzter Endpoint den
#: Platzhalter ``{q}`` nicht enthaelt.
_SEARCH_PARAM: Final[dict[str, str]] = {
    "ba_api": "was",
    "smartrecruiters": "q",
    "successfactors_rss": "keywords",
}

#: Zusaetzliche Parameter, die beim Ergaenzen eines Suchbegriffs fehlen duerfen
#: (APIs liefern sonst stark beschraenkte Seitengroessen).
_APPEND_DEFAULTS: Final[dict[str, dict[str, str]]] = {
    "ba_api": {"size": "50", "page": "1"},
    "smartrecruiters": {"limit": "100"},
}

#: Platzhalter, die aus der Basis-URL abgeleitet werden.
_PLACEHOLDER_ORIGIN: Final[str] = "{origin}"
_PLACEHOLDER_COMPANY: Final[str] = "{company}"
_PLACEHOLDER_BOARD: Final[str] = "{board}"

#: Typen, deren Platzhalter-Wert aus dem ersten Pfadsegment der Basis-URL kommt.
_BOARD_TYPES: Final[frozenset[str]] = frozenset(
    {"greenhouse", "ashby", "smartrecruiters"}
)

#: Basis der oeffentlichen SmartRecruiters-Stellenseiten.
_SR_JOB_BASE: Final[str] = "https://jobs.smartrecruiters.com"

#: Detailseiten-Basis der Arbeitsagentur (Fixture-README).
_BA_DETAIL_BASE: Final[str] = "https://www.arbeitsagentur.de/jobsuche/jobdetail"


class ApiRequest:
    """Ein geplanter HTTP-Abruf einer API-Quelle.

    Attribute:
        url: Absolute Ziel-URL inklusive Query-Parameter.
        term: Abfragebegriff, der diese Anfrage erzeugt hat; leer, wenn die
            Quelle ohne Suchbegriff abgerufen wird.
    """

    __slots__ = ("term", "url")

    def __init__(self, url: str, term: str = "") -> None:
        """Setzt URL und optionalen Begriff des geplanten Abrufs."""
        self.url = url
        self.term = term


class ApiJobAdapter(Protocol):
    """Gemeinsame Schnittstelle der API-Adapter.

    Die Signatur entspricht :class:`jobcockpit.ingestion.crawler.adapters.PageAdapter`,
    damit die Engine beide Adapterfamilien gleich behandeln kann.
    """

    def discover(self, page_url: str, result: FetchResult) -> list[DiscoveredJob]:
        """Entdeckt Stellen in einer API-Antwort.

        Args:
            page_url: URL, von der die Antwort stammt.
            result: Antwort inklusive Roobytes.

        Returns:
            Liste der entdeckten Anzeigen (leer, wenn keine enthalten sind).

        Raises:
            CrawlerError: Wenn die Antwort nicht parsebar ist.
        """
        ...


def api_headers(source: JobSource) -> dict[str, str]:
    """Liefert die zusaetzlichen Header eines API-Abrufs.

    Args:
        source: Quelle mit gueltigem ``source_type``.

    Returns:
        Header-Mapping; leer fuer Quellen ohne Sonderheader.
    """

    if source.source_type == "ba_api":
        return {"X-API-Key": BA_API_KEY}
    return {}


def build_api_requests(source: JobSource, terms: Sequence[str]) -> tuple[ApiRequest, ...]:
    """Plant die Abruf-URLs einer API-Quelle fuer alle Abfragebegriffe.

    Ein in der Quelle hinterlegter ``endpoint`` hat Vorrang vor der
    Vorlage des Quellentyps. Enthaelt der Endpoint keinen ``{q}``-Platzhalter,
    wird der Suchbegriff als typischer Parameter der API ergaenzt; bereits
    vorhandene Parameter werden nicht dupliziert. Quellen ohne serverseitige
    Suche (Greenhouse, Ashby) werden genau einmal abgerufen.

    Args:
        source: API-Quelle mit ``base_url`` und optional ``endpoint``.
        terms: Abfragebegriffe der aktiven Suchprofile.

    Returns:
        Tuple geplanter Anfragen in Reihenfolge der Begriffe.

    Raises:
        ValueError: Wenn der Quellentyp keine API ist, die Basis-URL fehlt oder
            ein benoetigter Platzhalter (``{company}``, ``{board}``) nicht aus
            der Basis-URL abgeleitet werden kann.
    """

    if source.source_type not in API_SOURCE_TYPES:
        raise ValueError(f"Quellentyp '{source.source_type}' ist keine API-Quelle.")
    base = (source.base_url or "").strip()
    if not base:
        raise ValueError(f"Quelle '{source.name}' hat keine Basis-URL.")
    parsed = urlparse(base)
    if not parsed.netloc:
        raise ValueError(
            f"Quelle '{source.name}' hat eine ungueltige Basis-URL: '{base}'"
        )

    template = (source.endpoint or "").strip() or DEFAULT_ENDPOINT_TEMPLATES[
        source.source_type
    ]
    substitutions = _placeholder_values(source, parsed)
    for placeholder in (_PLACEHOLDER_COMPANY, _PLACEHOLDER_BOARD):
        if placeholder in template and placeholder not in substitutions:
            raise ValueError(
                f"Quelle '{source.name}': Platzhalter '{placeholder}' kann aus "
                f"der Basis-URL '{base}' nicht abgeleitet werden."
            )

    if source.source_type in _SINGLE_FETCH_API_TYPES:
        return (ApiRequest(_render(template, substitutions, ""), ""),)

    requests: list[ApiRequest] = []
    for term in _unique_terms(terms):
        encoded = quote(term, safe="")
        if "{q}" in template:
            url = _render(template, substitutions, encoded)
        else:
            url = _append_search(
                _render(template, substitutions, ""),
                source.source_type,
                term,
            )
        requests.append(ApiRequest(url, term))
    if not requests:
        requests.append(ApiRequest(_render(template, substitutions, ""), ""))
    return tuple(requests)


def api_adapter_for(source: JobSource) -> ApiJobAdapter | None:
    """Erzeugt den passenden Adapter fuer eine API-Quelle.

    Args:
        source: Quelle mit ``source_type`` einer API-Art.

    Returns:
        Adapterinstanz oder ``None`` fuer unbekannte Quellentypen.
    """

    factories: dict[str, Callable[[JobSource], ApiJobAdapter]] = {
        "ashby": AshbyApiAdapter,
        "ba_api": ArbeitsagenturApiAdapter,
        "greenhouse": GreenhouseApiAdapter,
        "smartrecruiters": SmartRecruitersApiAdapter,
        "successfactors_rss": SuccessFactorsRssAdapter,
    }
    factory = factories.get(source.source_type)
    return factory(source) if factory is not None else None


def api_hosts(source: JobSource) -> tuple[str, ...]:
    """Liefert die Hosts, die zu einer API-Quelle gehoeren.

    Eine API-Quelle wohnt oft auf einem anderen Host als ihre karriere-
    seitige Basis-URL (Arbeitsagentur: ``www.arbeitsagentur.de`` gegen
    ``rest.arbeitsagentur.de``). Beide Hosts sind der Quelle zuzurechnen;
    alles andere bleibt eine Fremdstrecke.

    Args:
        source: API-Quelle mit ``base_url`` und optionalem ``endpoint``.

    Returns:
        Tuple eindeutiger, kleingeschriebener Hostnamen (ohne leere).
    """

    hosts: list[str] = []
    for candidate in (source.base_url, source.endpoint):
        text = (candidate or "").strip()
        if not text:
            continue
        host = (urlparse(text).netloc or "").lower()
        if host and host not in hosts:
            hosts.append(host)
    return tuple(hosts)


def _placeholder_values(source: JobSource, parsed: Any) -> dict[str, str]:
    """Bestimmt die Platzhalterwerte eines Endpoint-Templates.

    Args:
        source: API-Quelle.
        parsed: Geparste ``base_url``.

    Returns:
        Mapping der belegbaren Platzhalter auf URL-kodierte Werte.
    """

    origin = f"{parsed.scheme or 'https'}://{parsed.netloc}"
    values: dict[str, str] = {_PLACEHOLDER_ORIGIN: origin}
    if source.source_type in _BOARD_TYPES:
        first_segment = next((part for part in parsed.path.split("/") if part), "")
        if first_segment:
            key = (
                _PLACEHOLDER_COMPANY
                if source.source_type == "smartrecruiters"
                else _PLACEHOLDER_BOARD
            )
            values[key] = quote(first_segment, safe="")
    return values


def _unique_terms(terms: Sequence[str]) -> tuple[str, ...]:
    """Gibt die Begriffe in Reihenfolge ohne Duplikate zurueck.

    Args:
        terms: Rohe Abfragebegriffe.

    Returns:
        Tuple nicht leerer, eindeutiger Begriffe.
    """

    seen: set[str] = set()
    unique: list[str] = []
    for term in terms:
        cleaned = str(term).strip()
        if not cleaned or cleaned.casefold() in seen:
            continue
        seen.add(cleaned.casefold())
        unique.append(cleaned)
    return tuple(unique)


def _render(template: str, substitutions: Mapping[str, str], encoded_term: str) -> str:
    """Setzt die Platzhalter eines Endpoint-Templates ein.

    Args:
        template: URL-Template.
        substitutions: Werte fuer ``{origin}``, ``{company}``, ``{board}``.
        encoded_term: URL-kodierter Abfragebegriff (leer ohne Suchbegriff).

    Returns:
        Absolute URL.
    """

    url = template.replace("{q}", encoded_term)
    for key, value in substitutions.items():
        url = url.replace(key, value)
    return url


def _append_search(url: str, source_type: str, term: str) -> str:
    """Ergaenzt einen Suchbegriff und fehlende Standardparameter in einer URL.

    Args:
        url: Bereits gerenderte Endpoint-URL ohne Suchbegriff.
        source_type: Quellentyp (bestimmt den Parameternamen).
        term: Abfragebegriff im Klartext.

    Returns:
        URL mit Suchparameter und den noetigen Standardparametern.
    """

    param = _SEARCH_PARAM.get(source_type, "q")
    parts = urlparse(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    additions = {param: term}
    for key, value in _APPEND_DEFAULTS.get(source_type, {}).items():
        additions.setdefault(key, value)
    merged = dict(additions)
    merged.update(query)  # vorhandene Parameter der Quelle haben Vorrang.
    new_query = urlencode(merged)
    return urlunparse(parts._replace(query=new_query))


def _decode(result: FetchResult) -> str:
    """Decodiert den Antwortkorper tolerant als UTF-8.

    Args:
        result: Antwort des Fetchers.

    Returns:
        Antworttext; ungueltige Bytes werden ersetzt statt zu scheitern.
    """

    return result.body.decode("utf-8", errors="replace")


def _json_object(result: FetchResult, page_url: str) -> dict[str, Any]:
    """Parst den Antwortkorper als JSON-Objekt.

    Args:
        result: Antwort des Fetchers.
        page_url: URL fuer die Fehlermeldung.

    Returns:
        Dekodiertes JSON-Objekt.

    Raises:
        CrawlerError: Wenn die Antwort kein JSON-Objekt ist.
    """

    try:
        payload = json.loads(_decode(result))
    except json.JSONDecodeError as exc:
        raise CrawlerError(
            "API-Antwort ist kein JSON", details=f"{page_url}: {exc.msg}"
        ) from exc
    if not isinstance(payload, dict):
        raise CrawlerError(
            "API-Antwort ist kein JSON-Objekt", details=f"{page_url}: {type(payload).__name__}"
        )
    return payload


def _first_text(*values: Any) -> str:
    """Gibt den ersten nicht leeren Text einer Werteliste zurueck.

    Args:
        *values: Kandidaten beliebiger Typen.

    Returns:
        Text ohne Randlaeeren; leer, wenn kein Kandidat Text liefert.
    """

    for value in values:
        if value is None or isinstance(value, (dict, list)):
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def _as_mapping(value: Any) -> dict[str, Any]:
    """Gibt ``value`` als Dict zurueck, sonst ein leeres Dict.

    Args:
        value: Beliebiges JSON-Element.

    Returns:
        ``value`` bei ``Mapping``, sonst ``{}``.
    """

    return dict(value) if isinstance(value, Mapping) else {}


def _iso_date(value: Any) -> str:
    """Normalisiert einen ISO-8601-Zeitwert auf ein ISO-Datum.

    Args:
        value: Roher Wert, z. B. ``"2026-09-29"`` oder
            ``"2026-09-23T08:11:44-04:00"``.

    Returns:
        ``YYYY-MM-DD`` oder leerer String bei fehlendem/unlesbarem Wert.
    """

    text = _first_text(value)
    if not text:
        return ""
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return ""
    return parsed.date().isoformat()


def _rfc822_date(value: Any) -> str:
    """Normalisiert einen RSS-Zeitstempel (RFC 822) auf ein ISO-Datum.

    Args:
        value: Roher Wert, z. B. ``"Tue, 22 Sep 2026 0:00:00 GMT"``.

    Returns:
        ``YYYY-MM-DD`` oder leerer String bei fehlendem/unlesbarem Wert.
    """

    text = _first_text(value)
    if not text:
        return ""
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return ""
    return parsed.date().isoformat()


def _local_name(tag: str) -> str:
    """Liefert den Tag-Namen ohne XML-Namespace-Präfix.

    Args:
        tag: Tag-Marke aus ElementTree, z. B. ``'{http://...}item'``.

    Returns:
        Lokaler Name (``'item'``).
    """

    return tag.rsplit("}", 1)[-1]


class ArbeitsagenturApiAdapter:
    """Liest die Jobsuche-API v6 der Bundesagentur fuer Arbeit.

    Die Antwort traegt die Stellen in ``ergebnisliste``. Der Detail-Link wird
    aus ``referenznummer`` gebaut, weil die API im Fixture-Link keine
    stabile Stellen-URL liefert.
    """

    def __init__(self, source: JobSource) -> None:
        """Hält die Quelle fuer Rueckfalle (Firmenname) bereit."""
        self._source = source

    def discover(self, page_url: str, result: FetchResult) -> list[DiscoveredJob]:
        """Wandelt eine JSON-Antwort in Entdeckungen um.

        Args:
            page_url: URL des Abrufs.
            result: Antwort mit JSON-Bytes.

        Returns:
            Entdeckungen in Reihenfolge der Antwort.

        Raises:
            CrawlerError: Wenn die Antwort kein JSON-Objekt ist.
        """

        payload = _json_object(result, page_url)
        entries = payload.get("ergebnisliste")
        if not isinstance(entries, list):
            return []
        jobs: list[DiscoveredJob] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            reference = _first_text(entry.get("referenznummer"))
            if not reference:
                continue
            address = _as_mapping(
                _as_mapping(_first_list_entry(entry.get("stellenlokationen"))).get("adresse")
            )
            location = ", ".join(
                part
                for part in (
                    _first_text(address.get("strasse")),
                    _first_text(address.get("plz")),
                    _first_text(address.get("ort")),
                    _first_text(address.get("region")),
                )
                if part
            )
            jobs.append(
                DiscoveredJob(
                    url=f"{_BA_DETAIL_BASE}/{reference}",
                    title=_first_text(entry.get("stellenangebotsTitel")),
                    company=_first_text(entry.get("firma")) or self._source.name,
                    location=location or None,
                    external_job_id=reference,
                    deadline=_iso_date(
                        _as_mapping(entry.get("veroeffentlichungszeitraum")).get("bis")
                    ),
                    description=_first_text(_as_mapping(entry.get("daten")).get("text"))
                    or None,
                    published_at=_iso_date(entry.get("datumErsteVeroeffentlichung"))
                    or None,
                    country=normalize_country(address.get("land")),
                )
            )
        return jobs


class SmartRecruitersApiAdapter:
    """Liest die oeffentliche Posting-API von SmartRecruiters."""

    def __init__(self, source: JobSource) -> None:
        """Hält die Quelle fuer Rueckfalle (Firmenname) bereit."""
        self._source = source

    def discover(self, page_url: str, result: FetchResult) -> list[DiscoveredJob]:
        """Wandelt die Posting-Antwort in Entdeckungen um.

        Args:
            page_url: URL des Abrufs.
            result: Antwort mit JSON-Bytes.

        Returns:
            Entdeckungen in Reihenfolge der Antwort.

        Raises:
            CrawlerError: Wenn die Antwort kein JSON-Objekt ist.
        """

        payload = _json_object(result, page_url)
        postings = payload.get("content")
        if not isinstance(postings, list):
            return []
        jobs: list[DiscoveredJob] = []
        for entry in postings:
            if not isinstance(entry, dict):
                continue
            identifier = _first_text(entry.get("id"), entry.get("refNumber"))
            if not identifier:
                continue
            company = _as_mapping(entry.get("company"))
            location_map = _as_mapping(entry.get("location"))
            location = _first_text(
                location_map.get("fullLocation"), location_map.get("city")
            )
            company_identifier = _first_text(company.get("identifier"))
            url = _first_text(entry.get("applyUrl"))
            if not url and company_identifier:
                url = f"{_SR_JOB_BASE}/{company_identifier}/{identifier}"
            jobs.append(
                DiscoveredJob(
                    url=url or _first_text(entry.get("ref")),
                    title=_first_text(entry.get("name")),
                    company=_first_text(company.get("name")) or self._source.name,
                    location=location or None,
                    external_job_id=identifier,
                    description=_first_text(
                        _as_mapping(_as_mapping(entry.get("jobAd")).get("sections")).get(
                            "companyDescription"
                        )
                    )
                    or None,
                    published_at=_iso_date(entry.get("releasedDate")) or None,
                    country=normalize_country(location_map.get("country")),
                )
            )
        return jobs


class SuccessFactorsRssAdapter:
    """Liest die RSS-Suche eines SuccessFactors-Career-Sites.

    Der Feed ist RSS 2.0; der Einsatzort steht im Titel in der letzten
    Klammergruppe, z. B. ``(Munich, BY, DE, 80809)`` oder ``(Jinan City 2, CN)``.
    Der Adapter liest Titel, Link, ``guid``, ``pubDate`` und Beschreibung.
    """

    def __init__(self, source: JobSource) -> None:
        """Hält die Quelle fuer den Firmennamen bereit."""
        self._source = source

    def discover(self, page_url: str, result: FetchResult) -> list[DiscoveredJob]:
        """Wandelt den RSS-Feed in Entdeckungen um.

        Args:
            page_url: URL des Feeds.
            result: Antwort mit XML-Bytes.

        Returns:
            Entdeckungen in Reihenfolge des Feeds.

        Raises:
            CrawlerError: Wenn das XML nicht parsebar ist oder keine RSS-Struktur
                besitzt.
        """

        try:
            root = ElementTree.fromstring(result.body)
        except ElementTree.ParseError as exc:
            raise CrawlerError(
                "Feed-XML kann nicht geparst werden",
                details=f"{page_url}: {exc}",
            ) from exc
        if _local_name(root.tag) != "rss":
            raise CrawlerError(
                "Wurzel ist kein RSS-Feed",
                details=f"{page_url}: {_local_name(root.tag) or root.tag}",
            )
        jobs: list[DiscoveredJob] = []
        for item in root.iter():
            if _local_name(item.tag) != "item":
                continue
            title = _element_text(item, "title")
            link = _element_text(item, "link") or _element_text(item, "guid")
            if not title or not link:
                continue
            location = _last_parenthesised(title)
            jobs.append(
                DiscoveredJob(
                    url=link,
                    title=title,
                    company=self._source.name,
                    location=location or None,
                    external_job_id=(
                        _successfactors_job_id(link)
                        or derive_job_id(link)
                        or link
                    ),
                    description=_element_text(item, "description")
                    or _element_text(item, "encoded")
                    or None,
                    published_at=_rfc822_date(_element_text(item, "pubDate")) or None,
                    country=country_from_location(location) or country_from_location(title),
                )
            )
        return jobs


class GreenhouseApiAdapter:
    """Liest die Job-Board-API von Greenhouse."""

    def __init__(self, source: JobSource) -> None:
        """Hält die Quelle fuer Rueckfalle (Firmenname) bereit."""
        self._source = source

    def discover(self, page_url: str, result: FetchResult) -> list[DiscoveredJob]:
        """Wandelt die Board-Antwort in Entdeckungen um.

        Args:
            page_url: URL des Abrufs.
            result: Antwort mit JSON-Bytes.

        Returns:
            Entdeckungen in Reihenfolge der Antwort.

        Raises:
            CrawlerError: Wenn die Antwort kein JSON-Objekt ist.
        """

        payload = _json_object(result, page_url)
        postings = payload.get("jobs")
        if not isinstance(postings, list):
            return []
        jobs: list[DiscoveredJob] = []
        for entry in postings:
            if not isinstance(entry, dict):
                continue
            identifier = _first_text(entry.get("id"), entry.get("internal_job_id"))
            if not identifier:
                continue
            location = _first_text(_as_mapping(entry.get("location")).get("name"))
            jobs.append(
                DiscoveredJob(
                    url=_first_text(entry.get("absolute_url"), entry.get("hosted_url")),
                    title=_first_text(entry.get("title")),
                    company=_first_text(entry.get("company_name")) or self._source.name,
                    location=location or None,
                    external_job_id=identifier,
                    deadline=_iso_date(entry.get("application_deadline")) or None,
                    description=_first_text(entry.get("content")) or None,
                    published_at=_iso_date(entry.get("first_published")) or None,
                    country=country_from_location(location),
                )
            )
        return jobs


class AshbyApiAdapter:
    """Liest die Posting-API von Ashby."""

    def __init__(self, source: JobSource) -> None:
        """Hält die Quelle fuer den Firmennamen bereit."""
        self._source = source

    def discover(self, page_url: str, result: FetchResult) -> list[DiscoveredJob]:
        """Wandelt die Board-Antwort in Entdeckungen um.

        Args:
            page_url: URL des Abrufs.
            result: Antwort mit JSON-Bytes.

        Returns:
            Entdeckungen in Reihenfolge der Antwort.

        Raises:
            CrawlerError: Wenn die Antwort kein JSON-Objekt ist.
        """

        payload = _json_object(result, page_url)
        postings = payload.get("jobs")
        if not isinstance(postings, list):
            return []
        jobs: list[DiscoveredJob] = []
        for entry in postings:
            if not isinstance(entry, dict):
                continue
            identifier = _first_text(entry.get("id"))
            if not identifier:
                continue
            address = _as_mapping(_as_mapping(entry.get("address")).get("postalAddress"))
            location = _first_text(
                entry.get("location"),
                ", ".join(
                    part
                    for part in (
                        _first_text(address.get("addressLocality")),
                        _first_text(address.get("addressRegion")),
                    )
                    if part
                ),
            )
            jobs.append(
                DiscoveredJob(
                    url=_first_text(entry.get("jobUrl"), entry.get("applyUrl")),
                    title=_first_text(entry.get("title")),
                    company=self._source.name,
                    location=location or None,
                    external_job_id=identifier,
                    description=_first_text(
                        entry.get("descriptionPlain"), entry.get("descriptionHtml")
                    )
                    or None,
                    published_at=_iso_date(entry.get("publishedAt")) or None,
                    country=normalize_country(address.get("addressCountry"))
                    or country_from_location(location),
                )
            )
        return jobs


def _first_list_entry(value: Any) -> Any:
    """Gibt das erste Element einer Liste zurueck.

    Args:
        value: Beliebiges JSON-Element.

    Returns:
        Erstes Listenelement oder ``None``.
    """

    if isinstance(value, list) and value:
        return value[0]
    return None


def _element_text(parent: ElementTree.Element, name: str) -> str:
    """Liefert den Text eines Kind-Elements (Namespace-bereinigt).

    Args:
        parent: Eltern-Element.
        name: Lokaler Name des Kind-Elements.

    Returns:
        Text ohne Randlaeeren; leer, wenn das Element fehlt oder leer ist.
    """

    for child in parent:
        if _local_name(child.tag) == name:
            return (child.text or "").strip()
    return ""


def _successfactors_job_id(link: str) -> str:
    """Liefert die Requisitions-ID aus dem letzten numerischen Pfadsegment.

    SuccessFactors-Links haengen die eindeutige Kennung als Zahl hinter dem
    Titel-Slug an (``/job/Shanghai-Hardware-Engineer-SH-201814/1432784533/``).
    Der Slug allein ist nicht eindeutig: dieselbe Positionsbezeichnung kann
    mehrfach ausgeschrieben sein, dann unterscheiden nur die Zahlen.

    Args:
        link: Link- oder guid-Wert des RSS-Eintrags.

    Returns:
        Ziffernfolge ab drei Stellen oder leerer String.
    """

    segments = [part for part in urlparse(link).path.split("/") if part]
    for segment in reversed(segments):
        if segment.isdigit() and len(segment) >= 3:
            return segment
    return ""


def _last_parenthesised(text: str) -> str:
    """Gibt den Inhalt der letzten Klammergruppe eines Textes zurueck.

    Args:
        text: Titel oder Ortsangabe, z. B. ``"Job (m/w/d) (Munich, BY, DE)"``.

    Returns:
        Inhalt der letzten Gruppe; leer ohne Klammer.
    """

    depth = 0
    start = -1
    last = ""
    for index, char in enumerate(text):
        if char == "(":
            if depth == 0:
                start = index
            depth += 1
        elif char == ")" and depth > 0:
            depth -= 1
            if depth == 0:
                last = text[start + 1 : index].strip()
    return last
