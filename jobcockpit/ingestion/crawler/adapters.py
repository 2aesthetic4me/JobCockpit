"""Entdeckungs-Adapter fuer RSS/Atom, JSON-LD und Sitemap (T04).

Reihenfolge laut PHASE2.md: (1) RSS/Atom, (2) schema.org `JobPosting` als
JSON-LD, (3) Sitemap-basierte Entdeckung. Alle Adapter sind reine Parser auf
den Roobytes eines bereits abgerufenen Dokuments: sie starten keine Abrufe
und interpretieren den Inhalt ausschliesslich als Daten (untrusted content).

XML wird mit ``xml.etree.ElementTree`` (Standardbibliothek) gelesen; JSON-LD
mit ``json``. Unbekannte oder defekte Strukturen fuehren zu ``CrawlerError``
bzw. zu leeren Ergebnissen mit Warnung im Engine-Report, nie zu Schweigen.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Protocol
from xml.etree import ElementTree

from jobcockpit.ingestion.crawler.exceptions import CrawlerError
from jobcockpit.ingestion.crawler.fetcher import FetchResult

# URL-Pfadmuster fuer eine stabile externe Job-ID (wie in extraction.py).
_URL_JOB_ID_RE = re.compile(
    r"/(?:job|jobs|stelle|stellen|vacancy|vacancies|position|announcement)"
    r"/([A-Za-z0-9][A-Za-z0-9_-]{2,})",
    re.IGNORECASE,
)
_URL_TRAILING_ID_RE = re.compile(r"/(\d{3,})(?:/|$)")

# Pfadteile, die auf eine Stellenanzeige schliessen lassen (Sitemap-Vorfilter).
JOB_PATH_RE = re.compile(
    r"/(job|jobs|stelle|stellen|career|karriere|vacancy|vacancies|position)"
    r"(/|-|$)",
    re.IGNORECASE,
)

# JSON-LD-Blocke im HTML (schema.org-Standardauslieferung).
_LD_JSON_RE = re.compile(
    r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)


def _local_name(tag: str) -> str:
    """Liefert den Tag-Namen ohne XML-Namespace-Präfix.

    Args:
        tag: Tag-Marke aus ElementTree (z. B. '{http://...}item').

    Returns:
        Lokaler Name ('item'); leerer Name bleibt leer.
    """
    return tag.rsplit("}", 1)[-1]


def derive_job_id(url: str) -> str | None:
    """Leitet eine stabile externe Job-ID aus dem URL-Pfad ab.

    Args:
        url: Absoluter oder relativer Pfad der Stellenanzeige.

    Returns:
        Gefundene ID oder None, wenn das Muster nicht passt.
    """
    match = _URL_JOB_ID_RE.search(url) or _URL_TRAILING_ID_RE.search(url)
    return match.group(1) if match else None


@dataclass(frozen=True)
class DiscoveredJob:
    """In einer Quelle entdeckte Stellenanzeige (noch ungefiltert).

    Attribute:
        url: Exakte URL der Stellenanzeige.
        title: Stellentitel (Pflicht fuer die Aufnahme).
        company: Firmenname oder None (Ingestion faellt auf Anbieter zurueck).
        location: Arbeitsort oder None.
        external_job_id: Stabile Job-ID der Quelle oder None.
        deadline: Bewerbungsfrist als ISO-Text oder None.
        description: Beschreibungstext oder None.
        published_at: Veroeffentlichungsdatum als ISO-Text (YYYY-MM-DD) oder
            None. Wird von den API-Adaptern der T34-Quellen gefuellt und
            bleibt als Payload-Bestandteil der Rohquelle nachvollziehbar; die
            jobs-Tabelle fuehrt dafuer keine eigene Spalte.
        country: Zweistelliger ISO-Laendercode des Einsatzorts oder None,
            wenn die Quelle kein Land liefert. Der Crawler nutzt das Feld
            fuer den Laenderfilter (T34).
    """

    url: str
    title: str
    company: str | None = None
    location: str | None = None
    external_job_id: str | None = None
    deadline: str | None = None
    description: str | None = None
    published_at: str | None = None
    country: str | None = None


class PageAdapter(Protocol):
    """Gemeinsame Schnittstelle der Entdeckungs-Adapter."""

    def discover(self, page_url: str, result: FetchResult) -> list[DiscoveredJob]:
        """Entdeckt Stellenanzeigen in einem abgerufenen Dokument.

        Args:
            page_url: URL, von der das Dokument stammt.
            result: Antwort inklusive Roobytes.

        Returns:
            Liste der entdeckten Anzeigen (leer, wenn keine enthalten sind).

        Raises:
            CrawlerError: Wenn das Dokument nicht parsebar ist.
        """
        ...


class RssAtomAdapter:
    """Entdeckt Stellenanzeigen in RSS- und Atom-Feeds (Adapter 1)."""

    def discover(self, page_url: str, result: FetchResult) -> list[DiscoveredJob]:
        """Parst den Feed-Body und liefert alle Eintraege als Anzeigen.

        Args:
            page_url: URL des Feeds.
            result: Antwort mit XML-Bytes des Feeds.

        Returns:
            Liste der Feed-Eintraege (item bzw. entry).

        Raises:
            CrawlerError: Wenn das XML nicht parsebar ist oder der Wurzeltyp
                weder RSS noch Atom-Feed ist.
        """
        root = self._parse_root(result.body, page_url)
        local_root = _local_name(root.tag)
        company = self._feed_company(root)
        if local_root == "rss":
            channel = root.find("channel")
            if channel is None:
                raise CrawlerError(
                    "RSS-Feed ohne channel-Element", details=page_url
                )
            feed_company = company or self._text(channel, "title")
            entries = [
                self._rss_item(item, feed_company)
                for item in channel
                if _local_name(item.tag) == "item"
            ]
        elif local_root == "feed":
            feed_company = company or self._text(root, "title")
            entries = [
                self._atom_entry(entry, feed_company)
                for entry in root
                if _local_name(entry.tag) == "entry"
            ]
        else:
            raise CrawlerError(
                "Wurzel ist weder RSS- noch Atom-Feed",
                details=f"{page_url}: {local_root or root.tag}",
            )
        return [entry for entry in entries if entry is not None]

    def _parse_root(self, body: bytes, page_url: str) -> ElementTree.Element:
        """Parst XML-Bytes mit klarer Fehlermeldung.

        Args:
            body: Roobytes des Feeds.
            page_url: URL fuer die Fehlermeldung.

        Returns:
            Wurzelelement des Feeds.

        Raises:
            CrawlerError: Bei Syntaxfehlern im XML.
        """
        try:
            return ElementTree.fromstring(body)
        except ElementTree.ParseError as exc:
            raise CrawlerError(
                "Feed-XML kann nicht geparst werden",
                details=f"{page_url}: {exc}",
            ) from exc

    def _feed_company(self, root: ElementTree.Element) -> str | None:
        """Findet eine Firmenangabe auf Feed-Ebene (dc:creator / author).

        Args:
            root: Wurzelelement des Feeds.

        Returns:
            Firmenname oder None.
        """
        for child in root.iter():
            if _local_name(child.tag) in {"creator", "author"}:
                if _local_name(child.tag) == "author":
                    name = self._text(child, "name")
                    if name:
                        return name
                text = (child.text or "").strip()
                if text:
                    return text
        return None

    def _rss_item(
        self, item: ElementTree.Element, feed_company: str | None
    ) -> DiscoveredJob | None:
        """Uebersetzt ein RSS-item in eine DiscoveredJob.

        Args:
            item: Das item-Element.
            feed_company: Firmenname von der Feed-Ebene (Fallback).

        Returns:
            Die Entdeckung oder None, wenn Titel/Link fehlen.
        """
        title = self._text(item, "title")
        link = self._text(item, "link")
        if not title or not link:
            return None
        description = self._text(item, "description") or self._text(item, "encoded")
        return DiscoveredJob(
            url=link,
            title=title,
            company=feed_company,
            location=self._text(item, "location"),
            external_job_id=derive_job_id(link),
            description=description,
        )

    def _atom_entry(
        self, entry: ElementTree.Element, feed_company: str | None
    ) -> DiscoveredJob | None:
        """Uebersetzt ein Atom-entry in eine DiscoveredJob.

        Args:
            entry: Das entry-Element.
            feed_company: Firmenname von der Feed-Ebene (Fallback).

        Returns:
            Die Entdeckung oder None, wenn Titel/Link fehlen.
        """
        title = self._text(entry, "title")
        link = self._atom_link(entry)
        if not title or not link:
            return None
        description = (
            self._text(entry, "summary") or self._text(entry, "content")
        )
        author = self._text(entry, "name")
        return DiscoveredJob(
            url=link,
            title=title,
            company=author or feed_company,
            location=self._text(entry, "location"),
            external_job_id=derive_job_id(link),
            description=description,
        )

    @staticmethod
    def _atom_link(entry: ElementTree.Element) -> str | None:
        """Liefert den Alternate-Link eines Atom-entry (href-Attribut).

        Args:
            entry: Das entry-Element.

        Returns:
            Link-Ziel oder None.
        """
        for child in entry:
            if _local_name(child.tag) != "link":
                continue
            rel = child.get("rel", "alternate")
            href = child.get("href")
            if href and rel == "alternate":
                return href
        return None

    @staticmethod
    def _text(element: ElementTree.Element, name: str) -> str | None:
        """Liefert den Text des ersten Kind-Elements mit dem lokalen Namen.

        Args:
            element: Eltern-Element.
            name: Lokaler Tag-Name ohne Namespace.

        Returns:
            Geplanter Text oder None bei fehlendem/leerem Element.
        """
        for child in element:
            if _local_name(child.tag) == name:
                text = (child.text or "").strip()
                if text:
                    return text
        return None


class JsonLdJobPostingAdapter:
    """Entdeckt schema.org `JobPosting` in JSON-LD-Blocken einer Seite (Adapter 2)."""

    def discover(self, page_url: str, result: FetchResult) -> list[DiscoveredJob]:
        """Findet alle JobPosting-Objekte in application/ld+json-Blocken.

        Args:
            page_url: URL der abgerufenen Seite.
            result: Antwort mit HTML-Bytes.

        Returns:
            Liste der JobPosting-Entdeckungen; leer ohne passende Blocke.
            Defekte JSON-Blocke werden uebersprungen (der Rest der Seite zahlt).
        """
        text = result.body.decode("utf-8", errors="replace")
        jobs: list[DiscoveredJob] = []
        for match in _LD_JSON_RE.finditer(text):
            try:
                data = json.loads(match.group(1))
            except json.JSONDecodeError:
                continue
            for posting in _iter_job_postings(data):
                job = self._posting_to_job(posting, page_url)
                if job is not None:
                    jobs.append(job)
        return jobs

    def _posting_to_job(
        self, posting: dict[str, Any], page_url: str
    ) -> DiscoveredJob | None:
        """Uebersetzt ein JobPosting-Objekt in eine DiscoveredJob.

        Args:
            posting: Das JSON-LD-Objekt mit @type JobPosting.
            page_url: URL der Seite (Fallback fuer die Stellen-URL).

        Returns:
            Die Entdeckung oder None, wenn der Titel fehlt.
        """
        title = _clean_str(posting.get("title"))
        if title is None:
            return None
        org = posting.get("hiringOrganization")
        company = _clean_str(org.get("name")) if isinstance(org, dict) else _clean_str(org)
        location_value = posting.get("jobLocation")
        location = _location_text(location_value)
        identifier = posting.get("identifier")
        external_id = _identifier_value(identifier)
        url = _clean_str(posting.get("url")) or page_url
        return DiscoveredJob(
            url=url,
            title=title,
            company=company,
            location=location,
            external_job_id=external_id or derive_job_id(url),
            deadline=_clean_str(posting.get("validThrough")),
            description=_clean_str(posting.get("description")),
        )


class SitemapAdapter:
    """Sitemap-basierte Entdeckung von Kandidaten-URLs (Adapter 3)."""

    def discover(self, page_url: str, result: FetchResult) -> list[DiscoveredJob]:
        """Liefert Stellen-Kandidaten-URLs einer Sitemap als Entdeckungen.

        Die Eintraege tragen nur die URL (Titel leer); der Engine-Lauf ruft
        fuer jede Kandidaten-URL die Seite ab und laesst sie vom JSON-LD-
        Adapter auswerten.

        Args:
            page_url: URL der Sitemap.
            result: Antwort mit Sitemap-XML-Bytes.

        Returns:
            DiscoveredJob-Einträge mit URL und leerem Titel; nur Pfade, die
            wie Stellenanzeigen aussehen (JOB_PATH_RE), in Dateireihenfolge.

        Raises:
            CrawlerError: Wenn das Sitemap-XML nicht parsebar ist.
        """
        try:
            root = ElementTree.fromstring(result.body)
        except ElementTree.ParseError as exc:
            raise CrawlerError(
                "Sitemap-XML kann nicht geparst werden",
                details=f"{page_url}: {exc}",
            ) from exc
        jobs: list[DiscoveredJob] = []
        seen: set[str] = set()
        for element in root.iter():
            if _local_name(element.tag) != "loc":
                continue
            loc = (element.text or "").strip()
            if not loc or loc in seen or not JOB_PATH_RE.search(loc):
                continue
            seen.add(loc)
            jobs.append(
                DiscoveredJob(
                    url=loc,
                    title="",
                    external_job_id=derive_job_id(loc),
                )
            )
        return jobs


def _iter_job_postings(data: Any) -> list[dict[str, Any]]:
    """Sammelt alle JobPosting-Objekte eines JSON-LD-Dokuments.

    Unterstuetzt Einzelobjekte, Top-Level-Listen und @graph-Konstrukte.

    Args:
        data: Dekodiertes JSON-LD-Dokument.

    Returns:
        Liste der JobPosting-Dicts (in Dokumentreihenfolge).
    """
    found: list[dict[str, Any]] = []
    if isinstance(data, dict):
        if _is_type(data, "JobPosting"):
            found.append(data)
        graph = data.get("@graph")
        if isinstance(graph, list):
            for node in graph:
                if isinstance(node, dict) and _is_type(node, "JobPosting"):
                    found.append(node)
    elif isinstance(data, list):
        for node in data:
            if isinstance(node, dict) and _is_type(node, "JobPosting"):
                found.append(node)
    return found


def _is_type(node: dict[str, Any], wanted: str) -> bool:
    """Prueft den @type-Wert eines JSON-LD-Knotens (String oder Liste).

    Args:
        node: Das JSON-LD-Objekt.
        wanted: Erwarteter Typname, z. B. 'JobPosting'.

    Returns:
        True, wenn @type genau oder in einer Liste passt.
    """
    type_value = node.get("@type")
    if isinstance(type_value, str):
        return type_value == wanted
    if isinstance(type_value, list):
        return wanted in type_value
    return False


def _clean_str(value: Any) -> str | None:
    """Liefert einen nicht-leeren String oder None (keine Typ-Erfindung).

    Args:
        value: Beliebiger JSON-Wert.

    Returns:
        Geplanter String bei String-Eingabe, sonst None.
    """
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _location_text(value: Any) -> str | None:
    """Formt die jobLocation-Angabe eines JobPosting zu einem Ortstext.

    Args:
        value: jobLocation-Wert (Dict, Liste von Dicts oder String).

    Returns:
        'strasse, plz ort' bzw. der String selbst, sonst None.
    """
    if isinstance(value, list) and value:
        value = value[0]
    if isinstance(value, dict):
        address = value.get("address")
        if isinstance(address, dict):
            parts = [
                _clean_str(address.get(key))
                for key in ("streetAddress", "postalCode", "addressLocality")
            ]
            text = ", ".join(part for part in parts if part)
            return text or None
        return None
    return _clean_str(value)


def _identifier_value(value: Any) -> str | None:
    """Extrahiert den Wert eines JobPosting-identifier (PropertyValue).

    Args:
        value: identifier-Wert (Dict mit name/value, PropertyValue-Liste
            oder einfacher String).

    Returns:
        Kennung als String oder None.
    """
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, list) and value:
        value = value[0]
    if isinstance(value, dict):
        return _clean_str(value.get("value")) or _clean_str(value.get("name"))
    return None
