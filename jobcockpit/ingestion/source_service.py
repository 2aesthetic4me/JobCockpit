"""Fachlicher Service fuer die Quellenverwaltung (T02, tasks/PHASE2.md).

Der SourceService ergaenzt das reine JobSourceRepository um die fachlichen
Regeln der Quellenverwaltung:

- URL-Pruefung (Format, Schema http/https, Host vorhanden),
- Typ- und Pause-Pruefung (crawlbare Pausen mindestens 2 s, Standard 3 s),
- Herkunft/Freigabe: nutzerangelegte Quellen sind freigegeben,
  vorgeschlagene Quellen bleiben 'vorgeschlagen' und sind erst nach
  approve() crawlbar,
- Aktivieren/Deaktivieren, Freigeben/Ablehnen, Entfernen,
- Liste der crawlbaren Quellen (nur aktiv + freigegeben + crawlbarer Typ).

Der Service kennt keine UI- und keine Crawler-Logik; er arbeitet gegen das
abstrakte Repository-Interface und ist damit ohne GUI testbar.
"""
from __future__ import annotations

from urllib.parse import urlparse

from jobcockpit.domain.models import (
    KNOWN_SOURCE_TYPES,
    JobSource,
    SourceApproval,
    SourceOrigin,
)
from jobcockpit.ingestion.exceptions import SourceValidationError
from jobcockpit.storage.repository import JobSourceRepository

#: Unterhalb dieser Pause pro Host verbietet PHASE2 das Crawling.
MIN_REQUEST_PAUSE_SECONDS: float = 2.0

#: Standardpause zwischen Requests pro Host (PHASE2: 3 s).
DEFAULT_REQUEST_PAUSE_SECONDS: float = 3.0

#: Registrbare Domains grosser kommerzieller Jobportale, deren
#: Nutzungsbedingungen automatisches Abrufen untersagen (PHASE2.md: solche
#: Portale werden nicht als Standardquelle ausgeliefert; die UI weist beim
#: Hinzufuegen auf die eigene Nutzungsbedingungen-Pruefung hin).
TOS_CAUTION_DOMAINS: frozenset[str] = frozenset(
    {
        "stepstone.de",
        "stepstone.com",
        "indeed.com",
        "monster.de",
        "monsterboard.de",
        "arbeitsagentur.de",
    }
)

#: Allgemeiner Hinweis, den die UI beim Quellen-Hinzufuegen immer zeigt.
TOS_GENERAL_HINT: str = (
    "Bitte pruefen Sie vor dem Crawlen selbst die Nutzungsbedingungen der "
    "Quelle: mehrere grosse Jobportale untersagen automatisches Abrufen."
)


def tos_caution_for_url(url: str) -> str | None:
    """Prueft eine Quellen-URL auf bekannte Portal-Domiten mit Crawl-Verbot.

    Die Funktion fuehrt keinen Netzwerkzugriff aus; sie vergleicht nur die
    registrbare Domain der URL mit ``TOS_CAUTION_DOMAINS``.

    Args:
        url: Basis-URL der Quelle (z. B. https://www.stepstone.de/jobs).

    Returns:
        Warnhinweis-Text, wenn die Domain bekannt ist; sonst None. Eine
        ungueltige URL ergibt None, weil die Anlage selbst schon durch
        ``validate_base_url`` geprueft wird.
    """
    try:
        hostname = urlparse(url.strip()).hostname
    except ValueError:
        return None
    if not hostname:
        return None
    host = hostname.casefold().rstrip(".")
    for domain in TOS_CAUTION_DOMAINS:
        if host == domain or host.endswith("." + domain):
            return (
                f"Die Domain {domain} ist ein grosses Jobportal, dessen "
                "Nutzungsbedingungen automatisches Abrufen untersagen. "
                "Crawlen Sie diese Quelle nur nach eigener Pruefung der "
                "Nutzungsbedingungen."
            )
    return None


def validate_base_url(url: str) -> str:
    """Prueft eine Basis-URL auf Format und erlaubtes Schema.

    Args:
        url: Kandidatin der Basis-URL (z. B. https://www.example.com).

    Returns:
        Die URL ohne fuehrenden und abschliessenden Leerzeichen.

    Raises:
        SourceValidationError: Wenn die URL leer ist, kein http/https-Schema
            hat oder keinen Host angibt.
    """
    cleaned = url.strip()
    if not cleaned:
        raise SourceValidationError(
            "Basis-URL fehlt", "Eine Quelle braucht eine Startadresse."
        )
    if any(character.isspace() for character in cleaned):
        raise SourceValidationError(
            f"Basis-URL enthaelt Leerzeichen: {url!r}",
            "Bitte die URL ohne Leerzeichen angeben.",
        )
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise SourceValidationError(
            f"Basis-URL hat kein http/https-Schema: {url!r}",
            "Erlaubt sind nur http:// und https://.",
        )
    if not parsed.netloc or not parsed.hostname:
        raise SourceValidationError(
            f"Basis-URL hat keinen Host: {url!r}",
            "Beispiel: https://karriere.example.com",
        )
    return cleaned


class SourceService:
    """Verwaltet Stellensquellen mit Validierung und Freigaberegel.

    Attribute:
        _store: Repository-Interface fuer die Tabelle job_sources.
    """

    def __init__(self, store: JobSourceRepository) -> None:
        """Initialisiert den Service auf einem Quellen-Repository.

        Args:
            store: Aktive Implementierung von JobSourceRepository.
        """
        self._store = store

    def create_source(
        self,
        name: str,
        base_url: str,
        source_type: str,
        *,
        request_pause_seconds: float = DEFAULT_REQUEST_PAUSE_SECONDS,
        origin: SourceOrigin = SourceOrigin.NUTZER,
        notes: str | None = None,
        endpoint: str | None = None,
        kategorie: str | None = None,
        hinweis: str | None = None,
        search_url_template: str | None = None,
    ) -> JobSource:
        """Legt eine neue, validierte Quelle an.

        Nutzerangelegte Quellen (origin=NUTZER) erhalten den Freigabestatus
        FREIGEGEBEN, vorgeschlagene Quellen (origin=VORSCHLAG) bleiben
        VORGESCHLAGEN und sind erst nach approve() crawlbar.

        Args:
            name: Eindeutiger Quellenname.
            base_url: Basis-URL (http/https, Pruefung ueber validate_base_url).
            source_type: Einer der Typen aus KNOWN_SOURCE_TYPES.
            request_pause_seconds: Pause pro Host in Sekunden, mindestens
                MIN_REQUEST_PAUSE_SECONDS.
            origin: Herkunft der Quelle.
            notes: Optionale Notiz.
            endpoint: Optionale technische Abfrage-URL (T34).
            kategorie: Optionale Kategorie aus dem Quellenkatalog (T36).
            hinweis: Optionale Anleitung zur manuellen Bedienung (T36).
            search_url_template: Optionale Such-URL-Vorlage mit Platzhalter
                ``{q}`` fuer die Linkliste (T36).

        Returns:
            Die gespeicherte Quelle mit gesetzter id.

        Raises:
            SourceValidationError: Bei leerem Namen, unbekanntem Typ oder
                ungueltiger Pause/URL.
            DuplicateEntityError: Wenn der Name bereits existiert.
        """
        cleaned_name = name.strip()
        if not cleaned_name:
            raise SourceValidationError(
                "Quellenname fehlt", "Bitte einen eindeutigen Namen angeben."
            )
        cleaned_type = source_type.strip()
        if cleaned_type not in KNOWN_SOURCE_TYPES:
            raise SourceValidationError(
                f"Unbekannter Quellentyp: {source_type!r}",
                "Erlaubt: " + ", ".join(sorted(KNOWN_SOURCE_TYPES)),
            )
        if request_pause_seconds < MIN_REQUEST_PAUSE_SECONDS:
            raise SourceValidationError(
                f"Request-Pause zu klein: {request_pause_seconds}s",
                f"Mindestens {MIN_REQUEST_PAUSE_SECONDS}s pro Host erlaubt.",
            )
        checked_url = validate_base_url(base_url)

        approval = (
            SourceApproval.FREIGEGEBEN
            if origin is SourceOrigin.NUTZER
            else SourceApproval.VORGESCHLAGEN
        )
        source = JobSource(
            name=cleaned_name,
            source_type=cleaned_type,
            base_url=checked_url,
            enabled=True,
            request_pause_seconds=request_pause_seconds,
            origin=origin,
            approval_status=approval,
            notes=notes,
            endpoint=endpoint,
            kategorie=kategorie,
            hinweis=hinweis,
            search_url_template=search_url_template,
        )
        self._store.create(source)
        return source

    def update_source(self, source: JobSource) -> None:
        """Aktualisiert eine Quelle nach denselben Regeln wie create_source.

        Args:
            source: Quelle mit aktueller id und neuen Werten.

        Raises:
            SourceValidationError: Bei leerem Namen, unbekanntem Typ oder
                ungueltiger Pause/URL.
            ValueError: Wenn source.id None ist.
            EntityNotFoundError: Wenn die Quelle nicht existiert.
            DuplicateEntityError: Bei Namenskonflikt mit einer anderen Quelle.
        """
        if not source.name or not source.name.strip():
            raise SourceValidationError(
                "Quellenname fehlt", "Eine Quelle braucht einen Namen."
            )
        if source.source_type not in KNOWN_SOURCE_TYPES:
            raise SourceValidationError(
                f"Unbekannter Quellentyp: {source.source_type!r}",
                "Erlaubt: " + ", ".join(sorted(KNOWN_SOURCE_TYPES)),
            )
        if source.request_pause_seconds < MIN_REQUEST_PAUSE_SECONDS:
            raise SourceValidationError(
                f"Request-Pause zu klein: {source.request_pause_seconds}s",
                f"Mindestens {MIN_REQUEST_PAUSE_SECONDS}s pro Host erlaubt.",
            )
        if source.base_url is not None:
            source.base_url = validate_base_url(source.base_url)
        self._store.update(source)

    def set_enabled(self, source_id: int, enabled: bool) -> JobSource:
        """Aktiviert oder deaktiviert eine Quelle.

        Args:
            source_id: Primerschluessel der Quelle.
            enabled: True fuer aktiv, False fuer inaktiv.

        Returns:
            Die aktualisierte Quelle.

        Raises:
            EntityNotFoundError: Wenn die Quelle nicht existiert.
        """
        source = self._store.get(source_id)
        source.enabled = enabled
        self._store.update(source)
        return source

    def approve(self, source_id: int) -> JobSource:
        """Gibt eine Quelle frei; erst danach ist sie crawlbar.

        Args:
            source_id: Primerschluessel der Quelle.

        Returns:
            Die aktualisierte Quelle mit Status FREIGEGEBEN.

        Raises:
            EntityNotFoundError: Wenn die Quelle nicht existiert.
        """
        return self._set_approval(source_id, SourceApproval.FREIGEGEBEN)

    def reject(self, source_id: int) -> JobSource:
        """Lehnt eine Quelle ab; ein Crawling ist damit dauerhaft gesperrt.

        Args:
            source_id: Primerschluessel der Quelle.

        Returns:
            Die aktualisierte Quelle mit Status ABGELEHNT.

        Raises:
            EntityNotFoundError: Wenn die Quelle nicht existiert.
        """
        return self._set_approval(source_id, SourceApproval.ABGELEHNT)

    def remove(self, source_id: int) -> None:
        """Entfernt eine Quelle.

        Args:
            source_id: Primerschluessel der Quelle.

        Raises:
            EntityNotFoundError: Wenn die Quelle nicht existiert.
            IntegrityError: Wenn abhaengige Zeilen das Loeschen sperren.
        """
        self._store.delete(source_id)

    def list_sources(self) -> list[JobSource]:
        """Listet alle Quellen in deterministischer Reihenfolge.

        Returns:
            Liste aller JobSource-Objekte (alphabetisch, case-insensitive).
        """
        return list(self._store.list())

    def get(self, source_id: int) -> JobSource:
        """Liefert die Quelle mit dieser ID.

        Args:
            source_id: Primerschluessel der Quelle.

        Returns:
            Das JobSource-Objekt.

        Raises:
            EntityNotFoundError: Wenn die Quelle nicht existiert.
        """
        return self._store.get(source_id)

    def get_by_name(self, name: str) -> JobSource:
        """Liefert die Quelle mit diesem Namen (case-insensitive).

        Args:
            name: Quellenname.

        Returns:
            Das JobSource-Objekt.

        Raises:
            EntityNotFoundError: Wenn keine solche Quelle existiert.
        """
        return self._store.get_by_name(name)

    def crawlable_sources(self) -> list[JobSource]:
        """Liefert alle Quellen, die automatisiert gecrawlt werden duerfen.

        Returns:
            Liste der aktiven, freigegebenen Quellen mit crawlbarem Typ.
        """
        return [source for source in self._store.list() if source.is_crawlable]

    def _set_approval(
        self, source_id: int, approval: SourceApproval
    ) -> JobSource:
        """Setzt den Freigabestatus einer Quelle und speichert ihn.

        Args:
            source_id: Primerschluessel der Quelle.
            approval: Ziel-Freigabestatus.

        Returns:
            Die aktualisierte Quelle.

        Raises:
            EntityNotFoundError: Wenn die Quelle nicht existiert.
        """
        source = self._store.get(source_id)
        source.approval_status = approval
        self._store.update(source)
        return source
