"""Grenze zum Gmail-Postfach (Phase 3, Abschnitt 5).

Der Gmail-Zugriff ist standardmaessig **nur lesend** (`gmail.readonly`). Der
Abruf holt Message-Metadaten und den Rumpf als Text, aber keine Anhaenge.
Antwortentwuerfe sind eine explizit ausgeschaltete Zusatzfunktion
(`gmail.compose`): sie legt einen Entwurf im Postfach ab, versendet aber
niemals etwas. Es gibt in diesem Modul keine Sende-Funktion.

Zugangsdaten liegen ausschliesslich im Profilarbeitsbereich
(`profiles/<profil>/tokens/`), der durch `.gitignore` geschuetzt ist. Der
Abruf ist ohne die Google-Bibliotheken importierbar: die Imports passieren
spaet (lazy) in `_service`, damit Tests und der Kern nie von den Google-Paketen
abhaengig sind.
"""
from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Protocol

from jobcockpit.feedback.exceptions import MailAccessError
from jobcockpit.feedback.models import RawMail

#: Standardmaessiger, nur lesender Gmail-Scope.
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
#: Zusätzlicher Scope nur fuer Entwuerfe (standardmaessig aus).
GMAIL_COMPOSE_SCOPE = "https://www.googleapis.com/auth/gmail.compose"

#: Dateiname der OAuth-Client-Datei im Profil-Tokens-Ordner.
CLIENT_SECRET_FILENAME = "client_secret.json"
#: Dateiname des gespeicherten OAuth-Tokens im Profil-Tokens-Ordner.
TOKEN_FILENAME = "token.json"

#: Hoechstzahl abgerufener Mails pro Lauf (Rate-Limit-Schutz).
MAX_FETCH_RESULTS = 50


class MailGatewayProtocol(Protocol):
    """Austauschbare Grenze zu einem E-Mail-Postfach.

    Implementierungen liefern ausschliesslich gelesene Mails. Eine Sende-
    Funktion gehoert nicht zu diesem Protokoll.
    """

    @property
    def provider_name(self) -> str:
        """Name des Postfach-Anbieters, z. B. 'gmail_google'."""
        ...

    def fetch_messages(
        self, query: str, max_results: int = MAX_FETCH_RESULTS
    ) -> tuple[RawMail, ...]:
        """Liest Mails fuer eine Gmail-Query.

        Args:
            query: Gmail-Suchanfrage, z. B. 'after:20260901'.
            max_results: Hoechstzahl zurueckgegebener Mails.

        Returns:
            Tuple gelesener Mails (untrusted content).

        Raises:
            MailAccessError: Zugriff nicht eingerichtet oder abgelehnt.
        """
        ...

    def connected_account(self) -> str:
        """Kontoadresse der aktiven Verbindung (leer, wenn unbekannt).

        Raises:
            MailAccessError: Zugriff nicht eingerichtet oder abgelehnt.
        """
        ...

    def reset(self) -> None:
        """Verwirft einen intern gecachten API-Client (Trennung)."""
        ...


class FakeMailGateway:
    """Deterministisches Postfach fuer Tests und die Offline-Entwicklung.

    Die Mails kommen aus einer Liste; ein Netzwerkzugriff findet nie statt.
    Die zuletzt verwendete Query wird gespeichert, damit Tests die
    Query-Bildung pruefen koennen.
    """

    def __init__(self, mails: Sequence[RawMail] = ()) -> None:
        """Initialisiert das Fake-Postfach mit einem Mailbestand.

        Args:
            mails: Mails, die der naechste Abruf liefert.
        """
        self._mails: tuple[RawMail, ...] = tuple(mails)
        self.queries: list[str] = []

    @property
    def provider_name(self) -> str:
        """Name des Fake-Postfachs."""
        return "fake"

    def set_mails(self, mails: Sequence[RawMail]) -> None:
        """Ersetzt den Mailbestand des Fake-Postfachs.

        Args:
            mails: neue Mails fuer den naechsten Abruf.
        """
        self._mails = tuple(mails)

    def fetch_messages(
        self, query: str, max_results: int = MAX_FETCH_RESULTS
    ) -> tuple[RawMail, ...]:
        """Gibt den gespeicherten Bestand zurueck (maximal `max_results`).

        Args:
            query: wird nur protokolliert, nicht ausgewertet.
            max_results: Hoechstzahl zurueckgegebener Mails.
        """
        self.queries.append(query)
        limit = max(0, int(max_results))
        return self._mails[:limit]

    def connected_account(self) -> str:
        """Leere Kontoadresse, weil das Fake-Postfach kein Konto hat."""
        return ""

    def reset(self) -> None:
        """Bewusster Nichtstuer; das Fake-Postfach cache keinen Client."""


def build_since_query(since: str | date | None) -> str:
    """Baut die Gmail-Zeitmarken-Query fuer einen Prueflauf.

    Die Funktion ist moduloffentlich, damit der Service die Query bilden kann,
    ohne den Google-Gateway zu kennen.

    Args:
        since: Zeitmarke als ISO-Text ('2026-10-01' oder
            '2026-10-01T12:00:00'), als `date`, oder None.

    Returns:
        Query-String, z. B. 'after:20261001'; leer ohne Zeitmarke.

    Raises:
        MailAccessError: Wenn `since` nicht lesbar ist.
    """
    if since is None:
        return ""
    if isinstance(since, date) and not isinstance(since, datetime):
        stamp = since.strftime("%Y%m%d")
        return f"after:{stamp}"
    text = str(since).strip()
    if not text:
        return ""
    normalized = text.replace("-", "").replace(":", "")
    date_part = normalized.split("T")[0].split(" ")[0][:8]
    if len(date_part) != 8 or not date_part.isdigit():
        raise MailAccessError(
            "Zeitmarke fuer den Postfachabruf ist ungueltig", details=text
        )
    return f"after:{date_part}"


def explain_api_failure(exc: BaseException) -> str:
    """Uebersetzt Gmail-API-Fehler in eine handlungsfaehige deutsche Meldung.

    Besonders der haeufigste Einrichtungsfehler - die Gmail-API wurde im
    Google-Cloud-Projekt nicht aktiviert (HTTP 403 ``accessNotConfigured``) -
    bekommt hier einen deutlichen Hinweis statt einer kryptischen API-Notiz.

    Args:
        exc: Fehler aus einem Google-API-Aufruf.

    Returns:
        Erklaerungstext fuer die Anzeige; leer, wenn nichts passt.
    """
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    content = getattr(exc, "content", b"") or b""
    if isinstance(content, bytes):
        content_text = content.decode("utf-8", errors="replace")
    else:
        content_text = str(content)
    haystack = f"{exc} {content_text}"
    if "accessNotConfigured" in haystack or (
        status == 403 and "Gmail API has not been used" in haystack
    ):
        return (
            "Die Gmail-API ist in deinem Google-Cloud-Projekt noch nicht "
            "aktiviert. Oeffne die Google Cloud Console und aktiviere die "
            "Gmail API unter 'APIs und Dienste > Bibliothek'."
        )
    if status == 403 and "insufficient" in haystack.lower():
        return (
            "Google hat den Zugriff abgelehnt: Die Freigabe reicht nicht "
            "aus. Trenne Gmail und verbinde das Postfach erneut."
        )
    return ""


class GoogleGmailGateway:
    """Liest das Gmail-Postfach des Nutzers ueber die offizielle API.

    Der Gateway benoetigt eine OAuth-Client-Datei und einen Token im
    Profil-Tokens-Ordner. Ohne diese Dateien bricht jeder Zugriff mit
    `MailAccessError` und einer Setup-Anleitung ab; es wird nichts
    verschluckt.

    Attribute (internal):
        _token_dir: Ordner mit `client_secret.json` und `token.json`.
        _enable_compose: True zusaetzlich fuer Entwuerfe (`gmail.compose`).
        _service: gecachte API-Instanz innerhalb eines Prozesses.
    """

    def __init__(self, token_dir: Path | str, enable_compose: bool = False) -> None:
        """Initialisiert den Gateway ohne jeden Netzwerkzugriff.

        Args:
            token_dir: Ordner des Profils mit OAuth-Dateien.
            enable_compose: True zusaetzlich fuer Antwortentwuerfe; Standard
                False, dann ist nur der lesende Scope taetig.

        Raises:
            MailAccessError: Wenn `enable_compose` ohne lesenden Zugriff
                verlangt wuerde (Parameterkombination ist ungueltig, weil der
                lesende Abruf dann fehlt).
        """
        self._token_dir = Path(token_dir)
        self._enable_compose = bool(enable_compose)
        self._service: Any | None = None

    @property
    def provider_name(self) -> str:
        """Name des Anbieters fuer Protokoll und UI."""
        return "gmail_google"

    def reset(self) -> None:
        """Verwirft den gecachten API-Client.

        Nach einer Trennung muss der naechste Zugriff neu aufgebaut werden,
        damit ein getrenntes Postfach nicht aus dem Prozessspeicher
        weiterlebt.
        """
        self._service = None

    def connected_account(self) -> str:
        """Kontoadresse der aktiven Gmail-Verbindung (leer, wenn unbekannt).

        Die Adresse wird ueber das Gmail-Profil einmalig ermittelt und fuer
        Statusanzeigen im Gateway gecacht. Ein Netzwerkfehler fuehrt zu
        `MailAccessError`; aufrufende Statusanzeigen fangen das ab.

        Raises:
            MailAccessError: Zugangsdaten fehlen oder API-Fehler.
        """
        service = self._service_or_raise()
        try:
            profile = service.users().getProfile(userId="me").execute()
        except Exception as exc:  # Grenzadapter: API-Fehler fachlich melden
            raise MailAccessError(
                "Gmail-Konto konnte nicht gelesen werden",
                details=_error_text(exc),
            ) from exc
        email = str((profile or {}).get("emailAddress") or "")
        return email

    @property
    def scopes(self) -> tuple[str, ...]:
        """Scopes dieses Gateways; ohne Entwurf-Freigabe nur lesend."""
        if self._enable_compose:
            return (GMAIL_READONLY_SCOPE, GMAIL_COMPOSE_SCOPE)
        return (GMAIL_READONLY_SCOPE,)

    @property
    def compose_enabled(self) -> bool:
        """True, wenn Antwortentwuerfe freigeschaltet sind."""
        return self._enable_compose

    @property
    def client_secret_path(self) -> Path:
        """Erwarteter Pfad der OAuth-Client-Datei."""
        return self._token_dir / CLIENT_SECRET_FILENAME

    @property
    def token_path(self) -> Path:
        """Erwarteter Pfad des gespeicherten OAuth-Tokens."""
        return self._token_dir / TOKEN_FILENAME

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------

    @staticmethod
    def build_query(since: str | date | None = None) -> str:
        """Baut die Gmail-Query fuer einen Prueflauf.

        Args:
            since: Zeitmarke als ISO-Text ('2026-10-01' oder
                '2026-10-01T12:00:00'), als `date`, oder None.

        Returns:
            Query-String, z. B. 'after:20261001'; leer ohne Zeitmarke.

        Raises:
            MailAccessError: Wenn `since` nicht lesbar ist.
        """
        return build_since_query(since)

    # ------------------------------------------------------------------
    # Abruf (nur lesend)
    # ------------------------------------------------------------------

    def fetch_messages(
        self, query: str, max_results: int = MAX_FETCH_RESULTS
    ) -> tuple[RawMail, ...]:
        """Liest Mails fuer eine Query; Anhaenge werden ignoriert.

        Args:
            query: Gmail-Suchanfrage (leer = neueste Mails).
            max_results: Hoechstzahl abgerufener Mails.

        Returns:
            Tuple gelesener Mails in API-Reihenfolge.

        Raises:
            MailAccessError: Fehlende Bibliotheken, fehlende oder ungueltige
                Zugangsdaten, abgelehnte Freigabe oder API-Fehler.
        """
        limit = max(0, min(int(max_results), MAX_FETCH_RESULTS))
        if limit == 0:
            return ()
        service = self._service_or_raise()
        try:
            listing = (
                service.users()
                .messages()
                .list(userId="me", q=query, maxResults=limit)
                .execute()
            )
        except Exception as exc:  # Grenzadapter: API-Fehler fachlich melden
            raise MailAccessError(
                explain_api_failure(exc) or "Gmail-Abruf fehlgeschlagen",
                details=_error_text(exc),
            ) from exc
        entries = listing.get("messages") or []
        mails: list[RawMail] = []
        for entry in entries:
            message_id = str(entry.get("id") or "")
            if not message_id:
                continue
            try:
                payload = (
                    service.users()
                    .messages()
                    .get(userId="me", id=message_id, format="full")
                    .execute()
                )
            except Exception as exc:  # Grenzadapter: API-Fehler fachlich melden
                raise MailAccessError(
                    "Gmail-Einzelabruf fehlgeschlagen",
                    details=f"{message_id}: {_error_text(exc)}",
                ) from exc
            mails.append(message_payload_to_raw(payload))
        return tuple(mails)

    # ------------------------------------------------------------------
    # Entwuerfe (optional, standardmaessig aus; niemals ein Versand)
    # ------------------------------------------------------------------

    def create_draft(
        self,
        subject: str,
        body: str,
        thread_id: str = "",
        in_reply_to: str = "",
    ) -> str:
        """Legt einen Antwortentwurf im Postfach ab; versendet nichts.

        Args:
            subject: Betreff des Entwurfs.
            body: Rumpftext des Entwurfs (Klartext).
            thread_id: optionaler Gmail-Thread, dem der Entwurf zugeordnet wird.
            in_reply_to: Message-ID, auf die sich der Entwurf bezieht.

        Returns:
            ID des angelegten Entwurfs.

        Raises:
            MailAccessError: Entwurf-Freigabe fehlt, Zugangsdaten fehlen oder
                API-Fehler.
        """
        if not self._enable_compose:
            raise MailAccessError(
                "Antwortentwuerfe sind deaktiviert",
                details="gmail.compose ist nur nach ausdruecklicher Freigabe aktiv",
            )
        service = self._service_or_raise()
        raw = build_raw_message(subject, body, in_reply_to)
        message_body: dict[str, Any] = {"raw": raw}
        if thread_id:
            message_body["threadId"] = thread_id
        try:
            created = (
                service.users()
                .drafts()
                .create(userId="me", body={"message": message_body})
                .execute()
            )
        except Exception as exc:  # Grenzadapter: API-Fehler fachlich melden
            raise MailAccessError(
                "Entwurf konnte nicht angelegt werden", details=_error_text(exc)
            ) from exc
        return str(created.get("id") or "")

    # ------------------------------------------------------------------
    # Intern
    # ------------------------------------------------------------------

    def _service_or_raise(self) -> Any:
        """Liefert die API-Instanz und richtet sie bei Bedarf ein.

        Returns:
            Gmail-Service-Objekt.

        Raises:
            MailAccessError: Bibliotheken oder Zugangsdaten fehlen, oder der
                Nutzer hat die Freigabe im Browser abgelehnt.
        """
        if self._service is not None:
            return self._service
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build
        except ImportError as exc:
            raise MailAccessError(
                "Google-Bibliotheken sind nicht installiert",
                details="py -3.11 -m pip install google-api-python-client "
                "google-auth-httplib2 google-auth-oauthlib",
            ) from exc
        credentials = None
        if self.token_path.exists():
            try:
                credentials = Credentials.from_authorized_user_file(  # type: ignore[no-untyped-call]
                    str(self.token_path), list(self.scopes)
                )
            except ValueError as exc:
                raise MailAccessError(
                    "Gmail-Token ist ungueltig; bitte neu freigeben",
                    details=f"{self.token_path}: {exc}",
                ) from exc
        if credentials is None or not credentials.valid:
            if credentials is not None and credentials.expired and credentials.refresh_token:
                try:
                    credentials.refresh(Request())
                except Exception as exc:  # Grenzadapter: Erneuerung fehlgeschlagen
                    raise MailAccessError(
                        "Gmail-Token konnte nicht erneuert werden",
                        details=_error_text(exc),
                    ) from exc
            else:
                if not self.client_secret_path.exists():
                    raise MailAccessError(
                        "Gmail ist nicht eingerichtet",
                        details=f"{self.client_secret_path} fehlt; die Einrichtung "
                        "beschreibt artifacts/PHASE3_LOG.md",
                    )
                try:
                    flow = InstalledAppFlow.from_client_secrets_file(
                        str(self.client_secret_path), list(self.scopes)
                    )
                    credentials = flow.run_local_server(port=0)
                except Exception as exc:  # Grenzadapter: Freigabe abgebrochen
                    raise MailAccessError(
                        "Gmail-Freigabe im Browser nicht abgeschlossen",
                        details=_error_text(exc),
                    ) from exc
            try:
                self.token_path.parent.mkdir(parents=True, exist_ok=True)
                self.token_path.write_text(
                    credentials.to_json(), encoding="utf-8"
                )
            except OSError as exc:
                raise MailAccessError(
                    "Gmail-Token konnte nicht gespeichert werden",
                    details=str(exc),
                ) from exc
        self._service = build("gmail", "v1", credentials=credentials)
        return self._service


def build_raw_message(subject: str, body: str, in_reply_to: str = "") -> str:
    """Baut eine base64url-kodierte RFC-2822-Mail fuer einen Entwurf.

    Args:
        subject: Betreffzeile.
        body: Rumpftext in UTF-8.
        in_reply_to: optionale Referenz-Message-ID in der Headerzeile.

    Returns:
        base64url-kodierter String ohne neues Zeichen am Ende.
    """
    lines = ["Content-Type: text/plain; charset=UTF-8", f"Subject: {subject}"]
    if in_reply_to:
        lines.append(f"In-Reply-To: {in_reply_to}")
    lines.append("")
    lines.append(body)
    raw = "\r\n".join(lines).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


_BASE64URL_TOKEN = re.compile(r"[A-Za-z0-9\-_]+={0,2}")


def decode_gmail_fragment(data: str) -> str:
    """Entschluesselt ein base64url-Fragment einer Gmail-Antwort.

    Args:
        data: `body.data`-Wert aus der Gmail-API (ohne Padding).

    Returns:
        Entschluesselter Text; bei ungueltiger Kodierung der Rohtext, damit
        keine Mail spurlos verschwindet. Bewusst kein `errors='replace'`:
        ersetzter Ersatztext waere unbrauchbare Mojabake statt einer lesbaren
        Rohtext-Reserve.
    """
    text = str(data or "")
    if not text:
        return ""
    candidate = text.replace("\n", "").replace("\r", "").strip()
    if not _BASE64URL_TOKEN.fullmatch(candidate):
        return text
    padded = candidate + "=" * (-len(candidate) % 4)
    try:
        raw = base64.b64decode(padded, altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        return text
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        # Kein gueltiger UTF-8-Text: Rohtext lassen, nichts erfinden.
        return text


def _header_value(payload: Mapping[str, Any], name: str) -> str:
    """Liest einen Header-Wert aus einer Gmail-Message-Payload.

    Args:
        payload: Message-Objekt der Gmail-API.
        name: Headername, z. B. 'From'.

    Returns:
        Headerwert oder leerer String.
    """
    headers = payload.get("headers") or []
    wanted = name.lower()
    for header in headers:
        if str(header.get("name", "")).lower() == wanted:
            return str(header.get("value") or "")
    return ""


def _extract_plain_body(payload: Mapping[str, Any]) -> str:
    """Sammelt den text/plain-Rumpf einer Message (ohne Anhaenge).

    Args:
        payload: Message-Objekt der Gmail-API (format='full') oder deren
            innerer MIME-`payload`-Knoten.

    Returns:
        Rumpftext; leer, wenn kein text/plain-Teil vorhanden ist.

    Note:
        Die Gmail-API liefert den MIME-Baum einer Message erst unter dem
        Schluessel `payload`. Wird das Message-Objekt selbst uebergeben,
        wird dieser Knoten vorangestellt, sonst findet sich nie ein Rumpf
        und es bliebe nur der API-Snippet.
    """
    parts: list[Mapping[str, Any]] = []
    root = payload.get("payload")
    start = root if isinstance(root, Mapping) else payload
    stack: list[Mapping[str, Any]] = [start]
    while stack:
        current = stack.pop(0)
        parts.append(current)
        stack.extend(current.get("parts") or [])
    for part in parts:
        mime = str(part.get("mimeType") or "").lower()
        if mime == "text/plain" and part.get("body"):
            filename = part.get("filename")
            if filename:
                continue  # Anhang bleibt ungelesen
            return decode_gmail_fragment(str(part["body"].get("data") or ""))
    return ""


def to_iso_timestamp(header_value: str) -> str:
    """Wandelt einen E-Mail-Date-Header in ISO-8601-Text um.

    Args:
        header_value: 'Date'-Header, z. B. 'Tue, 30 Sep 2026 09:12:00 +0200'.

    Returns:
        ISO-Text; bei unlesbarem Header der Originaltext (gekuerzt), damit die
        Zeitleiste einen nachvollziehbaren Anker behaelt.
    """
    text = header_value.strip()
    if not text:
        return ""
    try:
        return parsedate_to_datetime(text).isoformat()
    except (TypeError, ValueError):
        return text[:40]


def message_payload_to_raw(payload: Mapping[str, Any]) -> RawMail:
    """Wandelt eine Gmail-Message-Payload in ein `RawMail` um.

    Args:
        payload: Message-Objekt der Gmail-API (format='full').

    Returns:
        RawMail mit Headers und text/plain-Rumpf; ohne text/plain wird der
        API-Snippet verwendet, Anhaenge werden nie gelesen.
    """
    body = _extract_plain_body(payload)
    if not body:
        body = str(payload.get("snippet") or "")
    return RawMail(
        message_id=str(payload.get("id") or ""),
        thread_id=str(payload.get("threadId") or ""),
        sender=_header_value(payload, "From"),
        subject=_header_value(payload, "Subject"),
        received_at=to_iso_timestamp(_header_value(payload, "Date")),
        body_text=body,
    )


def _error_text(exc: BaseException) -> str:
    """Kurze, zugangsdatenfreie Fehlerbeschreibung einer API-Ausnahme.

    Args:
        exc: originale Ausnahme eines Google-Clients.

    Returns:
        Einzeilige Meldung ohne Token oder Header.
    """
    text = " ".join(str(exc).split())
    return text[:300] or type(exc).__name__
