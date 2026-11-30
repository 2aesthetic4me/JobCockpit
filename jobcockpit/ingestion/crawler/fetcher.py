"""Austauschbare Fetcher-Schnittstelle und `urllib`-Implementierung (T04, T33).

PHASE2.md verlangt den Fetcher als austauschbares Protocol: produktiv arbeitet
``UrllibFetcher`` mit der Standardbibliothek, Tests arbeiten mit einem
Fake-Fetcher und lokalen Fixtures. Ein echter Crawl laeuft ausschliesslich
nach ausdruecklichem Nutzerklick; dieses Modul startet von sich aus nichts.

T33 ergaenzt zwei Punkte:

* **TLS:** Der HTTPS-Kontext nutzt bevorzugt den Windows-Zertifikatsspeicher
  ueber ``truststore``; fehlt oder versagt das Paket, gilt der
  Standard-Zertifikatsspeicher (``ssl.create_default_context()``).
* **Weiterleitungen:** 3xx-Antworten werden nicht blind verfolgt. Der Fetcher
  folgt maximal ``_MAX_REDIRECTS`` Hops, und nur wenn das Ziel ein
  https-Schema besitzt (ein Upgrade von http auf https ist erlaubt) und zum
  gleichen Host bzw. zur gleichen Domain gehoert. Fremde Domains,
  http-Downgrades, Nicht-HTTP-Schemata (``file:``, ``javascript:``; T28) und
  Redirect-Ketten ueber der Grenze werden mit handlungsfaehiger Begruendung
  abgebrochen. Die Schluss-URL der letzten Antwort wird in ``FetchResult.url``
  zurueckgegeben.

Fehlerpfad: Timeout und Netzwerkprobleme werden zu ``FetchError``,
unerwartete HTTP-Status (einschliesslich 403/429) zu ``HttpFetchError`` mit
Statuscode. Nichts wird verschluckt.
"""
from __future__ import annotations

import socket
import ssl
from dataclasses import dataclass
from typing import Mapping, Protocol
from urllib import request
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from jobcockpit.ingestion.crawler.exceptions import FetchError, HttpFetchError

#: Eindeutiger User-Agent mit Projektbezeichnung (PHASE2.md: Pflicht).
USER_AGENT = "JobCockpitBot/1.0 (lokales JobCockpit; Nutzer-Crawl per Klick)"

#: Standard-Timeout pro Anfrage in Sekunden.
DEFAULT_TIMEOUT_SECONDS = 15.0

#: Harte Obergrenze fuer verfolgte HTTP-Weiterleitungen pro Abruf (T33).
MAX_REDIRECTS = 3

#: HTTP-Statuscodes, die als Weiterleitung gelten.
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})


@dataclass(frozen=True)
class FetchResult:
    """Antwort eines Abrufs einschliesslich Roobytes.

    Attribute:
        url: Schluss-URL des Abrufs (nach verfolgten Weiterleitungen).
        status_code: HTTP-Statuscode der Antwort.
        body: Unveraenderte Roobytes der Antwort.
        content_type: Content-Type-Header (leer, wenn nicht gesetzt).
    """

    url: str
    status_code: int
    body: bytes
    content_type: str = ""


class Fetcher(Protocol):
    """Austauschbare Abruf-Schnittstelle (Produktion: urllib, Test: Fake)."""

    def fetch(
        self,
        url: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = USER_AGENT,
        headers: Mapping[str, str] | None = None,
    ) -> FetchResult:
        """Ruft eine URL abrufend auf und liefert Roobytes plus Status.

        Args:
            url: Abzurufende URL (http/https).
            timeout: Timeout in Sekunden.
            user_agent: Versandter User-Agent.
            headers: Optionale zusaetzliche Header (T34: API-Schluessel der
                Arbeitsagentur). ``None`` sendet nur den User-Agent.

        Returns:
            FetchResult mit Statuscode und unveraenderten Roobytes.

        Raises:
            FetchError: Bei Timeout, DNS-, Verbindungs- oder TLS-Fehlern sowie
                bei abgelehnten Weiterleitungen (T33).
            HttpFetchError: Bei einem HTTP-Status ausserhalb 200..299.
        """
        ...


def _build_ssl_context() -> ssl.SSLContext:
    """Erzeugt den TLS-Kontext fuer HTTPS-Abrufe (T33).

    Bevorzugt wird der Windows-Zertifikatsspeicher ueber ``truststore``
    eingebunden, damit gueltig signierte Behoerden- und Unternehmensseiten
    ohne manuelle CA-Pflege funktionieren. Ist ``truststore`` nicht
    installierbar, faellt der Abruf auf den Standard-Zertifikatsspeicher
    (``ssl.create_default_context()``) zurueck.

    Returns:
        Fertig konfigurierter :class:`ssl.SSLContext`.

    Raises:
        FetchError: Wenn auch der Standard-Kontext nicht erzeugt werden kann.
    """
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        try:
            return ssl.create_default_context()
        except ssl.SSLError as exc:
            raise FetchError(
                "TLS-Kontext konnte nicht erzeugt werden",
                details=str(exc),
            ) from exc


def _registrable_host(host: str) -> str:
    """Liefert den Domain-Kern einer Hostangabe fuer die Gleichbereichsregel.

    Ohne oeffentliche Public-Suffix-Liste wird der Kern als die letzten zwei
    DNS-Labels gebildet (``www.ohb.de`` -> ``ohb.de``). Laenderdomains mit
    zweistufiger Endung (``example.co.uk``) fuehren dazu, dass nur die Endung
    selbst als Kern gilt; die Regel wird dort enger als ideal, niemals weiter.
    Diese Einschraenkung ist bewusst dokumentiert.

    Args:
        host: Vollstaendiger Hostname oder IP-Text.

    Returns:
        Kleingeschriebener Domain-Kern mit spaetestens zwei Labels.
    """
    host = host.strip(".").strip().lower()
    parts = [part for part in host.split(".") if part]
    if len(parts) <= 2:
        return ".".join(parts)
    return ".".join(parts[-2:])


def _is_same_site(source_host: str, target_host: str) -> bool:
    """Prueft, ob zwei Hosts laut Gleichbereichsregel zusammengehoeren (T33).

    Args:
        source_host: Host der ausgegangenen URL.
        target_host: Host der Weiterleitungsziel-URL.

    Returns:
        True bei identischem Host oder identischem Domain-Kern; sonst False.
    """
    if not source_host or not target_host:
        return False
    if source_host == target_host:
        return True
    return _registrable_host(source_host) == _registrable_host(target_host)


class _RedirectSignal(Exception):
    """Interne Steuerungsmeldung: der Offner hat eine Weiterleitung vorgefunden.

    Der Offner folgt der Weiterleitung nicht selbst; dieses Signal traegt
    Statuscode und Ziel-URL zum Redirect-Zyklus von :meth:`UrllibFetcher.fetch`,
    der dort sicherheitsgeprueft entscheidet.
    """

    def __init__(self, code: int, target: str) -> None:
        super().__init__(f"HTTP-{code}-Weiterleitung nach {target}")
        self.code = code
        self.target = target


class _NoFollowRedirectHandler(request.HTTPRedirectHandler):
    """Handler, der Weiterleitungen nicht selbst verfolgt (Sicherheit, T33).

    Der Handler uebergibt die Antwort nicht an das folgende Handlerglied und
    wirft ein :class:`_RedirectSignal` mit Ziel-URL. Allein ``UrllibFetcher``
    entscheidet, ob und wie oft der Weiterleitung gefolgt wird.
    """

    def redirect_request(
        self,
        req: request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> None:
        """Lehnt automatisches Folgen ab und meldet das Ziel als Signal.

        Args:
            req: Ausgegangene Anfrage (unverwendet).
            fp: Antwort-Dateiobjekt (unverwendet).
            code: HTTP-Statuscode der Weiterleitung.
            msg: HTTP-Grundtext (unverwendet).
            headers: Antwort-Header (unverwendet).
            newurl: Aufgeloeste Ziel-URL der Weiterleitung.

        Returns:
            Nie; die Methode wirft stets.

        Raises:
            _RedirectSignal: Tragt Code und Ziel-URL zum Redirect-Zyklus.
        """
        raise _RedirectSignal(code=code, target=newurl)


class UrllibFetcher:
    """Produktiver Fetcher auf Basis von ``urllib.request`` (T04, T33).

    Weiterleitungen werden kontrolliert verfolgt: maximal ``MAX_REDIRECTS``
    Hops, nur auf https-Ziele (http->https-Upgrade erlaubt) und nur innerhalb
    der gleichen Domain. Alles andere bricht mit begruendeter ``FetchError``
    ab, damit der Crawler keine unbekannten Ziele ohne `robots.txt`-Pruefung
    des neuen Hosts erreicht und niemals Nicht-HTTP-Schemata bedient.
    """

    def __init__(self) -> None:
        """Erzeugt einen Opener mit eigenem TLS-Kontext ohne Auto-Redirect."""
        https_handler = request.HTTPSHandler(context=_build_ssl_context())
        self._opener = request.build_opener(
            _NoFollowRedirectHandler(), https_handler
        )

    def fetch(
        self,
        url: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = USER_AGENT,
        headers: Mapping[str, str] | None = None,
    ) -> FetchResult:
        """Ruft ``url`` mit User-Agent und Timeout ab (inkl. sicherer Redirects).

        Args:
            url: Abzurufende URL (http/https).
            timeout: Timeout pro HTTP-Anfrage in Sekunden.
            user_agent: Versandter User-Agent.
            headers: Optionale zusaetzliche Header; der User-Agent gewinnt,
                damit die Kennzeichnung des Bots nicht ueberschrieben wird.

        Returns:
            FetchResult mit Statuscode, Roobytes, Content-Type und Schluss-URL.

        Raises:
            FetchError: Bei Timeout, DNS-, Verbindungs- oder TLS-Fehlern sowie
                bei abgelehnter Weiterleitung (fremde Domain, http-Downgrade,
                Nicht-HTTP-Schema, Redirect-Kette ueber ``MAX_REDIRECTS``).
            HttpFetchError: Bei HTTP-Status ausserhalb 200..299.
        """
        current = self._validated_start_url(url)
        redirects_used = 0
        request_headers = dict(headers or {})
        request_headers["User-Agent"] = user_agent
        while True:
            req = request.Request(current, headers=request_headers)
            try:
                with self._opener.open(req, timeout=timeout) as response:
                    status = int(response.status)
                    if status in _REDIRECT_CODES:
                        # Der eigene Handler meldet 3xx als Signal; taucht
                        # trotzdem eine 3xx-Antwort auf, bleibt sie ein Fehler.
                        raise HttpFetchError(
                            f"HTTP-Status {status}: Weiterleitung nicht verfolgt",
                            status_code=status,
                            details=current,
                        )
                    return FetchResult(
                        url=response.geturl() or current,
                        status_code=status,
                        body=response.read(),
                        content_type=response.headers.get("Content-Type", ""),
                    )
            except _RedirectSignal as signal:
                current = self._validate_redirect(
                    origin=current, signal=signal, redirects_used=redirects_used
                )
                redirects_used += 1
            except HTTPError as exc:
                raise HttpFetchError(
                    f"HTTP-Status {exc.code} beim Abruf",
                    status_code=exc.code,
                    details=current,
                ) from exc
            except (socket.timeout, TimeoutError) as exc:
                raise FetchError(
                    "Zeitueberschreitung beim Abruf", details=current
                ) from exc
            except URLError as exc:
                raise FetchError(
                    "Netzwerkfehler beim Abruf", details=f"{current}: {exc.reason}"
                ) from exc

    @staticmethod
    def _validated_start_url(url: str) -> str:
        """Prueft die Start-URL auf http/https-Schema mit Host (T28/T33).

        Args:
            url: Urspruenglich angeforderte URL.

        Returns:
            Die unveraenderte URL, wenn sie sicher ist.

        Raises:
            FetchError: Bei Nicht-HTTP-Schema (z. B. ``file:``,
                ``javascript:``) oder fehlendem Host.
        """
        parts = urlsplit(url)
        if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
            raise FetchError(
                "Nur http/https-Adressen sind erlaubt",
                details=f"{url!r} hat kein http/https-Schema oder keinen Host",
            )
        return url

    @staticmethod
    def _validate_redirect(origin: str, signal: _RedirectSignal, redirects_used: int) -> str:
        """Prueft eine Weiterleitung und liefert die erlaubte Ziel-URL.

        Args:
            origin: URL der Anfrage, die die Weiterleitung ausloeste.
            signal: Signal mit Statuscode und Ziel-URL.
            redirects_used: Bereits verfolgte Hops in dieser Abrufkette.

        Returns:
            Die Ziel-URL, wenn Schema- und Domainregel erfuellt sind.

        Raises:
            FetchError: Bei Redirect-Kette ueber ``MAX_REDIRECTS``, bei
                http-Downgrade oder Nicht-HTTP-Schema, bei fehlendem Host
                oder bei Weiterleitung auf eine fremde Domain.
        """
        if redirects_used >= MAX_REDIRECTS:
            raise FetchError(
                f"Zu viele Weiterleitungen (max. {MAX_REDIRECTS})",
                details=f"kette endet bei {signal.target!r}",
            )
        target = urlsplit(signal.target)
        scheme = target.scheme.lower()
        if scheme == "http":
            raise FetchError(
                "Weiterleitung auf unsicheres http-Ziel abgelehnt",
                details=f"{origin!r} -> {signal.target!r}",
            )
        if scheme != "https" or not target.netloc:
            raise FetchError(
                "Weiterleitung auf nicht-HTTP-Schema abgelehnt",
                details=f"{origin!r} -> {signal.target!r}",
            )
        origin_host = (urlsplit(origin).netloc or "").lower()
        target_host = target.netloc.lower()
        if not _is_same_site(origin_host, target_host):
            raise FetchError(
                "Weiterleitung auf fremde Domain abgelehnt",
                details=f"{origin_host} -> {target_host} (Ziel {signal.target!r})",
            )
        return signal.target
