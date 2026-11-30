"""HTML-Listen-Adapter mit konfigurierbaren Selektoren (T05, Adapter 4).

PHASE2.md verlangt als vierten Adapter 'einfache HTML-Listen mit
konfigurierbaren Selektoren (CSS-aehnlich, nur mit Standardbibliothek)'.
Dieses Modul enthaelt deshalb einen minimalen, deterministischen HTML-DOM
(auf Basis von ``html.parser``) und eine minimale Selektor-Sprache. Es wird
ausschliesslich die Standardbibliothek verwendet.

Unterstuetzte Selektorsyntax (bewusst klein gehalten):

- ``tag``:            Elementname, z. B. ``div`` oder ``a``
- ``#id``:            Element mit dieser ``id``
- ``.klasse``:        Element, dessen ``class``-Attribut die Klasse traegt
- ``[attr]``:         Element mit diesem Attribut
- ``[attr=wert]``:    Element mit exakt diesem Attributwert
- Nachfahren-Kombinator durch Leerzeichen (``ul.jobs li a``) und
  ODER mehrerer ganzer Ketten durch Komma (``div.job, li.card``).

Nicht unterstuetzt (bewusst, um Vorhersagbarkeit zu halten): ``>``, ``+``,
``~``, ``:pseudo``, Teilstrings in Attributwerten. Unbekannte Syntax fuehrt
zu ``CrawlerError`` mit klarer Meldung, nie zu stiller Fehlinterpretation.

Der Adapter ist ein reiner Parser auf den Roobytes einer bereits abgerufenen
Seite; er startet keine Abrufe und interpretiert den Inhalt ausschliesslich
als Daten (untrusted content).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

from jobcockpit.ingestion.crawler.adapters import DiscoveredJob, derive_job_id
from jobcockpit.ingestion.crawler.exceptions import CrawlerError
from jobcockpit.ingestion.crawler.fetcher import FetchResult

#: Elemente ohne eigenen Abschluss (leere Elemente nach HTML-Standard).
VOID_ELEMENTS: frozenset[str] = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
     "meta", "param", "source", "track", "wbr"}
)

#: Offene Elemente, die ein neues Geschwisterelement implizit schliessen.
_IMPLICIT_CLOSE: dict[str, set[str]] = {
    "li": {"li"},
    "p": {"p"},
    "dt": {"dt", "dd"},
    "dd": {"dt", "dd"},
    "tr": {"tr", "tbody", "thead"},
    "td": {"td", "th", "tr"},
    "th": {"td", "th", "tr"},
}

# Ein einfacher Selektor: optional tag, dann #id, .klasse, [attr] oder
# [attr=wert] in beliebiger Reihenfolge. Die Teile werden einzeln gescannt;
# Attributwerte duerfen dabei auch Punkte enthalten.
_TAG_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*")
_SELECTOR_PART_RE = re.compile(
    r"#(?P<id>\w+)|\.(?P<cls>\w+)|\[(?P<attr>[^\]]+)\]"
)


class _Element:
    """Minimaler HTML-Knoten mit Tag, Attributen und geordneten Inhalten.

    Attribute:
        tag: Klein geschriebener Elementname.
        attrs: Attributname -> Rohwert (None bei Attribut ohne Wert).
        content: Kinder und direkte Textknoten in Dokumentreihenfolge.
        order: Praedorder-Index des Builders (fuer stabile Trefferordnung).
    """

    def __init__(self, tag: str, attrs: dict[str, str | None]) -> None:
        """Initialisiert einen leeren Knoten.

        Args:
            tag: Elementname (wird klein geschrieben gespeichert).
            attrs: Attributdict des startenden Tags.
        """
        self.tag = tag.lower()
        self.attrs = attrs
        self.content: list["_Element | str"] = []
        self.order = 0  # Praedorder-Index, vom Builder gesetzt

    @property
    def children(self) -> list["_Element"]:
        """Die Kind-Elemente in Dokumentreihenfolge (ohne Textknoten)."""
        return [item for item in self.content if isinstance(item, _Element)]

    def text(self) -> str:
        """Liefert den Text des Teilbaums in Dokumentreihenfolge.

        Returns:
            Direkte und verschachtelte Texte, Whitespace komprimiert;
            leerer String, wenn der Teilbaum keinen Text traegt.
        """
        parts = [item if isinstance(item, str) else item.text()
                 for item in self.content]
        return " ".join(" ".join(parts).split())

    def get_attr(self, name: str) -> str | None:
        """Liefert den Attributwert oder None.

        Args:
            name: Attributname (case-insensitive, HTML-Konvention).

        Returns:
            Rohwert des Attributs oder None, wenn es fehlt.
        """
        return self.attrs.get(name.lower())

    def find_all(self, chains: list[list[_SimpleSelector]]) -> list["_Element"]:
        """Findet alle Nachfahren, die einer der Selektorketten entsprechen.

        Args:
            chains: Mehrere Selektorketten (ODER); jede Kette ist eine Liste
                einfacher Selektoren, die per Nachfahren-Kombinator (Leer-
                zeichen) verkettet sind.

        Returns:
            Knoten in Dokumentreihenfolge (Praedorder), ohne Duplikate und
            ohne das Startelement selbst.
        """
        matches: dict[int, _Element] = {}
        for chain in chains:
            self._collect_chain(chain, 0, matches)
        return sorted(matches.values(), key=lambda node: node.order)

    def _collect_chain(
        self,
        chain: list[_SimpleSelector],
        depth: int,
        out: dict[int, "_Element"],
    ) -> None:
        """Rekursiver Abgleich einer Selektorkette im Teilbaum.

        Args:
            chain: Die Kette einfacher Selektoren.
            depth: Aktuelle Position in der Kette.
            out: Sammler der Treffer (id -> Knoten), gegen Duplikate.
        """
        for child in self.children:
            if chain[depth].matches(child):
                if depth == len(chain) - 1:
                    out[id(child)] = child
                else:
                    child._collect_chain(chain, depth + 1, out)
            child._collect_chain(chain, depth, out)


@dataclass(frozen=True)
class _SimpleSelector:
    """Ein einfacher Selektor (Tag, id, Klassen, Attribte).

    Attribute:
        tag: Erwarteter Elementname oder None (beliebiger Tag).
        element_id: Erwartete ``id`` oder None.
        classes: Erwartete Klassen (alle muessen vorhanden sein).
        attributes: (Name, Wert) - Wert None verlangt nur die Existenz.
        source: Originaltext fuer Fehlermeldungen.
    """

    tag: str | None
    element_id: str | None
    classes: tuple[str, ...]
    attributes: tuple[tuple[str, str | None], ...]
    source: str

    def matches(self, node: _Element) -> bool:
        """Prueft, ob ein Knoten diesem Selektor entspricht.

        Args:
            node: Zu pruefender HTML-Knoten.

        Returns:
            True bei vollstaendiger Uebereinstimmung aller Teile.
        """
        if self.tag is not None and node.tag != self.tag:
            return False
        if self.element_id is not None and node.get_attr("id") != self.element_id:
            return False
        class_attr = (node.get_attr("class") or "").split()
        if any(cls not in class_attr for cls in self.classes):
            return False
        for name, value in self.attributes:
            actual = node.get_attr(name)
            if actual is None:
                return False
            if value is not None and actual != value:
                return False
        return True


def parse_selector(selector: str) -> list[list[_SimpleSelector]]:
    """Parst eine Selektorsignatur in ODER-verknuepfte Nachfahrenketten.

    Args:
        selector: Selektortext, z. B. ``ul.jobs li a, div.card a``.

    Returns:
        Liste von Ketten; jede Kette ist eine Liste einfacher Selektoren,
        per Nachfahren-Kombinator (Leerzeichen) verkettet. Ein Komma trennt
        ganze Ketten (CSS-ODER), kein ODER innerhalb eines Schritts.

    Raises:
        CrawlerError: Wenn der Selektor leer ist oder unbekannte Syntax
            enthaelt (z. B. ``>``, ``+``, ``:hover``, ``[a~=x]``).
    """
    text = selector.strip()
    if not text:
        raise CrawlerError("Selektor ist leer", "Erwartet z. B. 'div.job a'")
    if any(char in text for char in "()>+~*"):
        raise CrawlerError(
            f"Selektor verwendet nicht unterstuetzte Syntax: {selector!r}",
            "Erlaubt: tag, #id, .klasse, [attr], [attr=wert], Komma, Leerzeichen",
        )
    chains: list[list[_SimpleSelector]] = []
    for chain_text in text.split(","):
        parts = chain_text.split()
        if not parts:
            raise CrawlerError(
                f"Leerer Selektorabschnitt in {selector!r}",
                "Ein Komma trennt ganze Ketten, nicht einzelne Schritte.",
            )
        chains.append([_parse_simple_selector(part) for part in parts])
    return chains


def _parse_simple_selector(text: str) -> _SimpleSelector:
    """Parst einen einzelnen (nicht zusammengesetzten) Selektor.

    Args:
        text: Selektortext ohne Nachfahren-Kombinator, z. B. ``a.link``.

    Returns:
        Der einfache Selektor.

    Raises:
        CrawlerError: Bei unbekannter oder unvollstaendiger Syntax.
    """
    cleaned = text.strip()
    if not cleaned:
        raise CrawlerError("Leerer Selektorabschnitt")
    tag: str | None = None
    pos = 0
    tag_match = _TAG_RE.match(cleaned)
    if tag_match is not None:
        tag = tag_match.group(0).lower()
        pos = tag_match.end()
    classes: list[str] = []
    element_id: str | None = None
    attributes: list[tuple[str, str | None]] = []
    while pos < len(cleaned):
        part_match = _SELECTOR_PART_RE.match(cleaned, pos)
        if part_match is None:
            raise CrawlerError(f"Unbekannter Selektor: {text!r}")
        if part_match.group("id") is not None:
            element_id = part_match.group("id")
        elif part_match.group("cls") is not None:
            classes.append(part_match.group("cls"))
        else:
            attributes.append(
                _parse_attribute_part(part_match.group("attr") or "", text)
            )
        pos = part_match.end()
    return _SimpleSelector(
        tag=tag,
        element_id=element_id,
        classes=tuple(classes),
        attributes=tuple(attributes),
        source=cleaned,
    )


def _parse_attribute_part(body: str, original: str) -> tuple[str, str | None]:
    """Parst den Inhalt eines ``[attr]``- oder ``[attr=wert]``-Selektors.

    Args:
        body: Inhalt der eckigen Klammern (ohne Klammern).
        original: Volltext des Selektors fuer Fehlermeldungen.

    Returns:
        Tuple (Attributname, Wert oder None bei reiner Existenzpruefung).

    Raises:
        CrawlerError: Bei leerem Attributnamen oder unbekanntem Operator.
    """
    if "=" not in body:
        name = body.strip()
        if not name:
            raise CrawlerError(f"Selektor ohne Attributnamen: {original!r}")
        return (name.lower(), None)
    name, _, value = body.partition("=")
    name = name.strip()
    value = value.strip().strip('"').strip("'").strip()
    if not name or name.endswith(("~", "|", "^", "$", "*")):
        raise CrawlerError(
            f"Selektor mit unbekanntem Attribut-Operator: {original!r}",
            "Erlaubt ist nur [attr] und [attr=wert].",
        )
    return (name.lower(), value)


class _DomBuilder(HTMLParser):
    """Baut aus HTML-Text einen deterministischen Elementbaum.

    Leere Elemente und implizite Abschluesse (``li``, ``p`` ...) werden
    regelbasiert behandelt; unpaarige Abschluss-Tags werden ignoriert. Der
    Builder wirft nie - fehlerhaftes HTML fuehrt zu einem moeglichst
    treuen Baum, nicht zu einer Ausnahme.
    """

    def __init__(self) -> None:
        """Initialisiert den Builder mit einer unsichtbaren Wurzel."""
        super().__init__(convert_charrefs=True)
        self.root = _Element("#root", {})
        self._stack: list[_Element] = [self.root]
        self._counter = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Fuegt ein Start-Element ein und schliesst implizite Vorgaenger.

        Args:
            tag: Elementname.
            attrs: Attributliste des Start-Tags.
        """
        name = tag.lower()
        open_attrs: dict[str, str | None] = {}
        for key, value in attrs:
            open_attrs[key.lower()] = value
        top = self._stack[-1]
        implicit = _IMPLICIT_CLOSE.get(top.tag, set())
        if name in implicit:
            self._stack.pop()
        element = _Element(name, open_attrs)
        self._counter += 1
        element.order = self._counter
        self._stack[-1].content.append(element)
        if name not in VOID_ELEMENTS:
            self._stack.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Behandelt ``<br/>`` wie ein leeres Element ohne Stack-Eintritt.

        Args:
            tag: Elementname.
            attrs: Attributliste des Tags.
        """
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        """Schliesst das naechstpassende offene Element (Toleranz).

        Args:
            tag: Elementname des Abschluss-Tags.
        """
        name = tag.lower()
        if name in VOID_ELEMENTS:
            return
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == name:
                del self._stack[index:]
                return

    def handle_data(self, data: str) -> None:
        """Haengt Text an das aktuell offene Element.

        Args:
            data: Rohtext zwischen den Tags.
        """
        if data:
            self._stack[-1].content.append(data)


def parse_html(html: str) -> _Element:
    """Parst HTML-Text in einen minimalen Elementbaum.

    Args:
        html: HTML-Rohtext (untrusted content).

    Returns:
        Wurzelknoten (Tag ``#root``) mit den Dokumentkindern.
    """
    builder = _DomBuilder()
    builder.feed(html)
    builder.close()
    return builder.root


@dataclass(frozen=True)
class HtmlListConfig:
    """Selektorkonfiguration einer html_list-Quelle (PHASE2: konfigurierbar).

    Attribute:
        item_selector: Selektor der Listenelemente (Pflicht).
        title_selector: Selektor des Titels innerhalb des Listenelements;
            leer bedeutet das Listenelement selbst.
        url_selector: Selektor des Links; leer bedeutet das erste ``a``-
            Element (oder das Listenelement selbst, wenn es ``a`` ist).
        url_attribute: Attribut mit der Ziel-URL (Standard ``href``).
        company_selector: Optionaler Selektor fuer den Firmennamen.
        location_selector: Optionaler Selektor fuer den Arbeitsort.
        description_selector: Optionaler Selektor fuer den Anriss.
    """

    item_selector: str
    title_selector: str = ""
    url_selector: str = ""
    url_attribute: str = "href"
    company_selector: str = ""
    location_selector: str = ""
    description_selector: str = ""


#: Schluessel der JSON-Konfiguration, die in job_sources.notes abgelegt wird.
CONFIG_KEYS: frozenset[str] = frozenset(
    {
        "item_selector",
        "title_selector",
        "url_selector",
        "url_attribute",
        "company_selector",
        "location_selector",
        "description_selector",
    }
)


def parse_html_list_config(raw: str | None) -> HtmlListConfig:
    """Parst die Selektorkonfiguration aus dem Notizfeld einer Quelle.

    Die Konfiguration wird als JSON-Objekt in ``job_sources.notes``
    gespeichert, z. B.
    ``{"item_selector": "div.job", "title_selector": "a"}``.

    Args:
        raw: Notiztext der Quelle oder None.

    Returns:
        Die gelesene Konfiguration.

    Raises:
        CrawlerError: Wenn keine Konfiguration gesetzt ist, das JSON
            ungueltig oder kein Objekt ist, Werte nicht vom richtigen Typ
            sind oder unbekannte Schluessel enthaelt.
    """
    if raw is None or not raw.strip():
        raise CrawlerError(
            "html_list-Quelle ohne Selektorkonfiguration",
            "Erwartet JSON in der Quellennotiz, z. B. "
            '{"item_selector": "div.job", "title_selector": "a"}',
        )
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CrawlerError(
            "Selektorkonfiguration ist kein gueltiges JSON", details=str(exc)
        ) from exc
    if not isinstance(data, dict):
        raise CrawlerError(
            "Selektorkonfiguration muss ein JSON-Objekt sein",
            details=f"gefunden: {type(data).__name__}",
        )
    unknown = sorted(set(data) - CONFIG_KEYS)
    if unknown:
        raise CrawlerError(
            "Unbekannte Schluessel in der Selektorkonfiguration",
            details=", ".join(unknown),
        )
    values: dict[str, str] = {}
    for key in CONFIG_KEYS:
        value = data.get(key, "")
        if not isinstance(value, str):
            raise CrawlerError(
                f"Selektor {key!r} muss eine Zeichenkette sein",
                details=f"gefunden: {type(value).__name__}",
            )
        values[key] = value
    if not values["item_selector"].strip():
        raise CrawlerError(
            "Selektorkonfiguration ohne item_selector",
            "Der Selektor der Listenelemente ist Pflicht.",
        )
    if not values["url_attribute"].strip():
        values["url_attribute"] = "href"
    return HtmlListConfig(**values)


class HtmlListJobAdapter:
    """Entdeckt Stellenanzeigen in einfachen HTML-Listen (Adapter 4).

    Der Adapter wendet die konfigurierbare Selektorkonfiguration auf die
    Roobytes einer bereits abgerufenen Seite an. Relative Links werden gegen
    die Seiten-URL aufgelöst; Titel ohne Link werden mit Warnung in der
    Engine verworfen (hier: uebersprungen), weil ohne URL keine
    Nachweisbarkeit gegeben ist.
    """

    def __init__(self, config: HtmlListConfig) -> None:
        """Initialisiert den Adapter mit einer Selektorkonfiguration.

        Args:
            config: Die (validierte) Selektorkonfiguration der Quelle.
        """
        self._config = config
        self._item_steps = parse_selector(config.item_selector)
        self._title_steps = (
            parse_selector(config.title_selector)
            if config.title_selector.strip()
            else None
        )
        self._url_steps = (
            parse_selector(config.url_selector)
            if config.url_selector.strip()
            else None
        )
        #: Fallback fuer die Link-Suche, wenn url_selector nicht gesetzt ist.
        self._anchor_steps = parse_selector("a")
        self._company_steps = (
            parse_selector(config.company_selector)
            if config.company_selector.strip()
            else None
        )
        self._location_steps = (
            parse_selector(config.location_selector)
            if config.location_selector.strip()
            else None
        )
        self._description_steps = (
            parse_selector(config.description_selector)
            if config.description_selector.strip()
            else None
        )

    def discover(self, page_url: str, result: FetchResult) -> list[DiscoveredJob]:
        """Entdeckt Stellenanzeigen in einer HTML-Liste.

        Args:
            page_url: URL der abgerufenen Seite (Basis fuer relative Links).
            result: Antwort mit HTML-Roobytes.

        Returns:
            Liste der Entdeckungen in Dokumentreihenfolge; Eintraege ohne
            Titel oder ohne Link werden uebersprungen.

        Raises:
            CrawlerError: Wenn ein konfigurierter Selektor ungueltige Syntax
                verwendet (bereits im Konstruktor geprueft) oder das HTML
                nicht dekodierbar ist.
        """
        html = result.body.decode("utf-8", errors="replace")
        root = parse_html(html)
        items = root.find_all(self._item_steps)
        jobs: list[DiscoveredJob] = []
        for item in items:
            job = self._item_to_job(item, page_url)
            if job is not None:
                jobs.append(job)
        return jobs

    def _item_to_job(self, item: _Element, page_url: str) -> DiscoveredJob | None:
        """Uebersetzt ein Listenelement in eine DiscoveredJob.

        Args:
            item: Das gefundene Listenelement.
            page_url: URL der Seite fuer relative Link-Aufloesung.

        Returns:
            Die Entdeckung oder None, wenn Titel oder Link fehlen.
        """
        title_node = self._find_one(item, self._title_steps) or item
        title = title_node.text()
        if not title:
            return None
        url_node = self._find_one(item, self._url_steps)
        if url_node is None:
            if item.tag == "a":
                url_node = item
            elif self._url_steps is None:
                url_node = self._find_one(item, self._anchor_steps)
        if url_node is None:
            return None
        href = url_node.get_attr(self._config.url_attribute)
        if not href or not href.strip():
            return None
        url = urljoin(page_url, href.strip())
        company = self._text_of(item, self._company_steps)
        location = self._text_of(item, self._location_steps)
        description = self._text_of(item, self._description_steps)
        return DiscoveredJob(
            url=url,
            title=title,
            company=company,
            location=location,
            external_job_id=derive_job_id(url),
            description=description,
        )

    def _text_of(
        self, item: _Element, steps: list[list[_SimpleSelector]] | None
    ) -> str | None:
        """Liefert den Text eines optionalen Unterselektors oder None.

        Args:
            item: Das Listenelement.
            steps: Geparste Selektorstufen oder None (Selektor nicht gesetzt).

        Returns:
            Nicht-leerer Text oder None.
        """
        if steps is None:
            return None
        node = self._find_one(item, steps)
        if node is None:
            return None
        text = node.text()
        return text or None

    @staticmethod
    def _find_one(
        item: _Element, steps: list[list[_SimpleSelector]] | None
    ) -> _Element | None:
        """Findet das erste Nachfahren-Element fuer die Selektorstufen.

        Args:
            item: Das Listenelement.
            steps: Geparste Selektorstufen oder None.

        Returns:
            Erster Treffer oder None.
        """
        if steps is None:
            return None
        found = item.find_all(steps)
        return found[0] if found else None


def config_from_mapping(data: dict[str, Any]) -> HtmlListConfig:
    """Baut eine Konfiguration aus einem Dict (fur UI und Tests).

    Args:
        data: Dict mit denselben Schluesseln wie ``CONFIG_KEYS``.

    Returns:
        Die gelesene Konfiguration.

    Raises:
        CrawlerError: Bei unbekannten Schluesseln oder Typfehlern -
            dieselben Regeln wie ``parse_html_list_config``.
    """
    return parse_html_list_config(json.dumps(data))
