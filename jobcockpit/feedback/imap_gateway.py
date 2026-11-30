"""Gmail-Zugang ueber IMAP mit App-Passwort (T39).

Diese Modulhaelfte ist die Alternative zur Google-Cloud-OAuth-Schiene:
``ImapGmailGateway`` liest das Postfach ueber ``imaplib`` (IMAP4_SSL,
Port 993) und ist dabei streng **nur lesend**. Das Postfach wird mit
``readonly=True`` geoeffnet (IMAP-Kommando EXAMINE) und es werden
ausschliesslich die Kommandos LOGIN, SELECT, SEARCH, FETCH und LOGOUT
benutzt. Es werden keine Flags gesetzt, nichts geloescht und nichts
versendet.

Sicherheitsgrenzen:
- Das App-Passwort liegt ausschliesslich im Betriebsystem-Schluesselbund
  (keyring) und damit in keinem Datei- oder Profilordner.
- Die Kontoadresse ist kein Geheimnis; sie wird vom Einrichtungsassistenten
  im Profil-Tokens-Ordner gespeichert.
- Die Verbindung zum IMAP-Server ist injizierbar (``connector``), damit
  Tests vollstaendig ohne Netzwerk auskommen.
"""
from __future__ import annotations

import imaplib
import re
from collections.abc import Callable
from email import message_from_bytes
from email.header import decode_header, make_header
from email.message import Message
from typing import Any, Protocol

from jobcockpit.feedback.exceptions import MailAccessError
from jobcockpit.feedback.gmail import MAX_FETCH_RESULTS, to_iso_timestamp
from jobcockpit.feedback.models import RawMail

#: Host des Gmail-IMAP-Zugangs.
IMAP_HOST = "imap.gmail.com"
#: Port des Gmail-IMAP-Zugangs (SSL).
IMAP_PORT = 993

#: Dienstname der Schluesselbund-Eintraege fuer App-Passwoerter.
KEYRING_SERVICE = "jobcockpit.gmail.imap"

#: Dateiname der IMAP-Kontoadresse im Profil-Tokens-Ordner.
IMAP_ACCOUNT_FILENAME = "imap_account.json"


class PasswordStoreProtocol(Protocol):
    """Grenze fuer die Ablage des App-Passworts (Standard: Schluesselbund).

    Implementierungen speichern das Geheimnis ausserhalb von Dateien des
    Profils. Ein Passwort wird nie geloggt und nie zurueckgegeben, wenn
    die UI nur den Status anzeigt.
    """

    def save(self, account: str, secret: str) -> None:
        """Legt das App-Passwort fuer eine Kontoadresse ab.

        Args:
            account: Kontoadresse.
            secret: das App-Passwort; leer ist ungueltig.

        Raises:
            MailAccessError: Ablage fehlgeschlagen oder Passwort leer.
        """
        ...

    def load(self, account: str) -> str:
        """Liest das App-Passwort (leer, wenn nicht vorhanden).

        Raises:
            MailAccessError: Der Hintergrund ist nicht verfuegbar.
        """
        ...

    def has_password(self, account: str) -> bool:
        """True, wenn fuer die Adresse ein App-Passwort hinterlegt ist.

        Raises:
            MailAccessError: Der Hintergrund ist nicht verfuegbar.
        """
        ...

    def forget(self, account: str) -> None:
        """Entfernt das App-Passwort einer Adresse (fehlendes ist kein Fehler).

        Raises:
            MailAccessError: Entfernen fehlgeschlagen.
        """
        ...


class KeyringPasswordStore:
    """App-Passwoerter ausschliesslich im Betriebsystem-Schluesselbund.

    Der Import von ``keyring`` erfolgt spaet, damit der Kern ohne das Paket
    importierbar bleibt und Tests eine Attrappe einspielen koennen. Das
    Passwort taucht in keiner Datei, keinem Log und keiner Datenbank auf.

    Args:
        service: Dienstname der Schluesselbund-Eintraege.
    """

    def __init__(self, service: str = KEYRING_SERVICE) -> None:
        self._service = service

    def _ring(self) -> Any:
        """Liefert das keyring-Modul oder erklaert das Fehlen.

        Raises:
            MailAccessError: Das Paket keyring ist nicht installiert.
        """
        try:
            import keyring
        except ImportError as exc:
            raise MailAccessError(
                "Der Schluesselbund ist nicht verfuegbar",
                details="py -3.11 -m pip install keyring",
            ) from exc
        return keyring

    def save(self, account: str, secret: str) -> None:
        """Legt das App-Passwort im Schluesselbund ab.

        Args:
            account: Kontoadresse.
            secret: das App-Passwort.

        Raises:
            MailAccessError: Passwort leer, Schluesselbund fehlt oder
                Backend-Fehler.
        """
        if not str(secret or "").strip():
            raise MailAccessError(
                "Das App-Passwort ist leer",
                details="Bitte das in Google erzeugte App-Passwort eintragen.",
            )
        try:
            self._ring().set_password(self._service, account, secret)
        except MailAccessError:
            raise
        except Exception as exc:  # Grenzadapter: keyring-Backend-Fehler
            raise MailAccessError(
                "Das App-Passwort konnte nicht im Schluesselbund gespeichert werden",
                details=_error_text(exc),
            ) from exc

    def load(self, account: str) -> str:
        """Liest das App-Passwort; leer, wenn nichts hinterlegt ist.

        Raises:
            MailAccessError: Schluesselbund fehlt oder Backend-Fehler.
        """
        if not account:
            return ""
        try:
            value = self._ring().get_password(self._service, account)
        except MailAccessError:
            raise
        except Exception as exc:  # Grenzadapter: keyring-Backend-Fehler
            raise MailAccessError(
                "Der Schluesselbund ist nicht lesbar", details=_error_text(exc)
            ) from exc
        return str(value or "")

    def has_password(self, account: str) -> bool:
        """True, wenn ein App-Passwort im Schluesselbund liegt.

        Raises:
            MailAccessError: Schluesselbund fehlt oder Backend-Fehler.
        """
        return bool(self.load(account))

    def forget(self, account: str) -> None:
        """Entfernt das App-Passwort; ein fehlender Eintrag ist kein Fehler.

        Raises:
            MailAccessError: Schluesselbund fehlt oder Entfernen scheiterte.
        """
        if not self.has_password(account):
            return
        try:
            self._ring().delete_password(self._service, account)
        except MailAccessError:
            raise
        except Exception as exc:  # Grenzadapter: keyring-Backend-Fehler
            raise MailAccessError(
                "Das App-Passwort konnte nicht entfernt werden",
                details=_error_text(exc),
            ) from exc


def normalize_imap_account(account: str) -> str:
    """Prueft und normalisiert die IMAP-Kontoadresse.

    Args:
        account: eingegebene Adresse.

    Returns:
        Adresse ohne Randlaeufe.

    Raises:
        MailAccessError: Adresse fehlt oder sieht nicht nach E-Mail aus.
    """
    text = str(account or "").strip()
    if not text:
        raise MailAccessError(
            "Die E-Mail-Adresse fehlt",
            details="Bitte die Gmail-Adresse des Postfachs eintragen.",
        )
    local, separator, domain = text.partition("@")
    if not separator or not local or not domain or any(c.isspace() for c in text):
        raise MailAccessError(
            "Die E-Mail-Adresse ist ungueltig",
            details="Erwartet wird eine Adresse wie name@example.com.",
        )
    return text


class ImapSessionProtocol(Protocol):
    """Minimaler IMAP-Sitzungsvertrag, den ``imaplib.IMAP4_SSL`` erfuellt.

    Nur lesende Kommandos; ueber dieses Protokoll injizieren Tests eine
    Sitzungs-Attrappe ohne jedes Netzwerk.
    """

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        """Loggt die Kontoadresse mit dem App-Passwort ein."""
        ...

    def select(self, mailbox: str = "INBOX", readonly: bool = False) -> tuple[str, Any]:
        """Oeffnet ein Postfach; readonly entspricht dem EXAMINE-Kommando."""
        ...

    def search(self, charset: str | None, *criteria: str) -> tuple[str, list[bytes]]:
        """Sucht Mailnummern zu IMAP-Kriterien."""
        ...

    def fetch(self, message_set: str, message_parts: str) -> tuple[str, list[Any]]:
        """Holt Teile einer Mail (hier ausschliesslich RFC822 zum Lesen)."""
        ...

    def logout(self) -> tuple[str, Any]:
        """Schliesst die Sitzung."""
        ...


#: Factory fuer die IMAP-Sitzung (Tests injizieren eine Attrappe).
ImapConnector = Callable[[str, int], ImapSessionProtocol]


def _default_connector(host: str, port: int) -> ImapSessionProtocol:
    """Baut die echte, verschluesselte IMAP4-Verbindung auf."""
    return imaplib.IMAP4_SSL(host, port)


_MONTH_NAMES = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)

_AFTER_QUERY = re.compile(r"after:(\d{8})")


def imap_criteria_for_query(query: str) -> tuple[str, ...]:
    """Uebersetzt eine Gmail-Zeitmarken-Query in IMAP-Suchkriterien.

    Args:
        query: Gmail-Query aus ``build_since_query`` ('after:20261001')
            oder leer.

    Returns:
        IMAP-Kriterien, z. B. ('SINCE', '01-Oct-2026'); ohne Zeitmarke
        ('ALL',). Unbekannte Query-Teile werden bewusst zu ('ALL',) statt
        eine unkontrollierte IMAP-Syntax zu senden.
    """
    text = str(query or "").strip()
    if not text:
        return ("ALL",)
    match = _AFTER_QUERY.search(text)
    if match:
        stamp = match.group(1)
        year, month, day = int(stamp[:4]), int(stamp[4:6]), int(stamp[6:8])
        if 1 <= month <= 12 and 1 <= day <= 31:
            return ("SINCE", f"{day:02d}-{_MONTH_NAMES[month - 1]}-{year}")
    return ("ALL",)


def explain_imap_failure(exc: BaseException) -> str:
    """Uebersetzt IMAP-Anmeldefehler in eine handlungsfaehige deutsche Meldung.

    Args:
        exc: Fehler aus einem IMAP-Kommando.

    Returns:
        Erklaerungstext fuer die Anzeige; leer, wenn nichts passt.
    """
    haystack = str(exc).lower()
    if (
        "authenticationfailed" in haystack
        or "invalid credentials" in haystack
        or "username or password is invalid" in haystack
    ):
        return (
            "Google hat die Anmeldung abgelehnt. Fuer den IMAP-Weg brauchst "
            "du ein App-Passwort, nicht dein normales Konto-Passwort: "
            "Aktiviere die Zwei-Schritt-Pruefung und erzeuge ein App-Passwort "
            "unter myaccount.google.com/apppasswords."
        )
    if "unavailable" in haystack or "cannot establish" in haystack:
        return (
            "Der IMAP-Zugang von Google ist gerade nicht erreichbar. Pruefe "
            "die Internetverbindung und versuche es spaeter erneut."
        )
    return ""


def _error_text(exc: BaseException) -> str:
    """Kurze, zugangsdatenfreie Fehlerbeschreibung einer Ausnahme."""
    text = " ".join(str(exc).split())
    return text[:300] or type(exc).__name__


def _decoded_header(message: Message, name: str) -> str:
    """Liest einen MIME-kodierten Headerwert als lesbaren Text.

    Args:
        message: geparste MIME-Mail.
        name: Headername, z. B. 'Subject'.

    Returns:
        Dekodierter Wert; bei unlesbarer Kodierung der Rohtext.
    """
    raw = message.get(name)
    if raw is None:
        return ""
    text = str(raw)
    try:
        return str(make_header(decode_header(text)))
    except (ValueError, UnicodeDecodeError):
        return text


def _plain_body(message: Message) -> str:
    """Sammelt den ersten text/plain-Rumpf (Anhange bleiben ungelesen).

    Args:
        message: geparste MIME-Mail.

    Returns:
        Rumpftext; leer, wenn kein text/plain-Teil vorhanden ist.
    """
    parts: list[Message] = [message]
    if message.is_multipart():
        parts = [part for part in message.walk() if not part.is_multipart()]
    for part in parts:
        if part.get_content_type() != "text/plain" or part.get_filename():
            continue
        payload = part.get_payload(decode=True)
        if isinstance(payload, bytes):
            charset = part.get_content_charset() or "utf-8"
            return payload.decode(charset, errors="replace")
    return ""


def raw_bytes_to_mail(raw: bytes, fallback_number: str) -> RawMail:
    """Wandelt einen RFC822-Rohblock in ein ``RawMail`` um.

    Args:
        raw: vollstaendiger Mail-Rohblock aus dem FETCH-Kommando.
        fallback_number: IMAP-Mailnummer als Ersatztrenner ohne Message-ID.

    Returns:
        RawMail mit Headers und text/plain-Rumpf; Anhange werden nie gelesen.
    """
    message = message_from_bytes(raw)
    message_id = str(message.get("Message-ID") or "").strip().strip("<>")
    return RawMail(
        message_id=message_id or f"imap-{fallback_number}",
        thread_id="",
        sender=_decoded_header(message, "From"),
        subject=_decoded_header(message, "Subject"),
        received_at=to_iso_timestamp(_decoded_header(message, "Date")),
        body_text=_plain_body(message),
    )


def _searched_numbers(data: list[Any]) -> list[str]:
    """Extrahiert Mailnummern aus einer IMAP-SEARCH-Antwort."""
    numbers: list[str] = []
    for chunk in data or []:
        text = chunk.decode("ascii", errors="ignore") if isinstance(chunk, bytes) else str(chunk or "")
        numbers.extend(token for token in text.split() if token.isdigit())
    return numbers


def _fetch_raw_bytes(session: ImapSessionProtocol, number: str) -> bytes | None:
    """Holt den RFC822-Rohblock einer Mail; None bei leerem Ergebnis."""
    status, data = session.fetch(number, "(RFC822)")
    if status != "OK":
        return None
    for item in data or []:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
            return item[1]
    return None


def _quiet_logout(session: ImapSessionProtocol) -> None:
    """Schliesst die Sitzung; ein fehlgeschlagenes LOGOUT gefaehrdet kein Leseergebnis."""
    try:
        session.logout()
    except Exception:  # Grenzadapter: Sitzungsend nach erfolgreichem Lesen
        pass


class ImapGmailGateway:
    """Liest das Gmail-Postfach ueber IMAP - streng nur lesend (T39).

    Der Gateway erfuellt ``MailGatewayProtocol`` und braucht weder Google-
    Bibliotheken noch ein Google-Cloud-Projekt. Er verbindet sich erst bei
    einem ausdruecklichen Zugriff und cache keinen Client.

    Attribute (internal):
        _account: Kontoadresse des Postfachs.
        _password_store: Ablage des App-Passworts (Standard: keyring).
        _connector: Factory der IMAP-Sitzung; Tests injizieren eine Attrappe.
    """

    def __init__(
        self,
        account: str,
        password_store: PasswordStoreProtocol,
        host: str = IMAP_HOST,
        port: int = IMAP_PORT,
        connector: ImapConnector | None = None,
    ) -> None:
        """Initialisiert den Gateway ohne jeden Netzwerkzugriff.

        Args:
            account: Gmail-Adresse des Postfachs.
            password_store: Ablage fuer das App-Passwort.
            host: IMAP-Host (Standard imap.gmail.com).
            port: IMAP-Port (Standard 993).
            connector: Sitzungs-Factory; Standard ist ``imaplib.IMAP4_SSL``.
        """
        self._account = str(account or "").strip()
        self._password_store = password_store
        self._host = host
        self._port = port
        self._connector: ImapConnector = connector or _default_connector

    @property
    def provider_name(self) -> str:
        """Name des Anbieters fuer Protokoll und UI."""
        return "gmail_imap"

    def reset(self) -> None:
        """Bewusster Nichtstuer; dieser Gateway cache keinen Client."""

    def connected_account(self) -> str:
        """Prueft die Anmeldung per Login und meldet die Kontoadresse.

        Der Test verbindet sich, loggt ein und schliesst die Sitzung sofort
        wieder. Ein falsches App-Passwort fuehrt zu ``MailAccessError`` mit
        einer erklaerenden Meldung.

        Raises:
            MailAccessError: Passwort fehlt, Server nicht erreichbar oder
                Anmeldung abgelehnt.
        """
        session = self._open_session(self._password_or_raise())
        _quiet_logout(session)
        return self._account

    def fetch_messages(
        self, query: str, max_results: int = MAX_FETCH_RESULTS
    ) -> tuple[RawMail, ...]:
        """Liest Mails fuer eine Query; das Postfach bleibt unveraendert.

        Args:
            query: Gmail-Zeitmarken-Query ('after:YYYYMMDD' oder leer).
            max_results: Hoechstzahl abgerufener Mails.

        Returns:
            Tuple gelesener Mails, aufsteigend nach IMAP-Nummer, die
            neuesten zuletzt.

        Raises:
            MailAccessError: Passwort fehlt, Server nicht erreichbar,
                Anmeldung abgelehnt oder Postfach nicht lesbar.
        """
        limit = max(0, min(int(max_results), MAX_FETCH_RESULTS))
        if limit == 0:
            return ()
        session = self._open_session(self._password_or_raise())
        try:
            status, _ = session.select("INBOX", readonly=True)
            if status != "OK":
                raise MailAccessError(
                    "Das Postfach konnte nicht lesend geoeffnet werden",
                    details=f"IMAP-Status: {status}",
                )
            criteria = imap_criteria_for_query(query)
            status, data = session.search(None, *criteria)
            if status != "OK":
                raise MailAccessError(
                    "Die IMAP-Suche im Postfach schlug fehl",
                    details=" ".join(criteria),
                )
            numbers = _searched_numbers(data)
            mails: list[RawMail] = []
            for number in numbers[-limit:]:
                raw = _fetch_raw_bytes(session, number)
                if raw is None:
                    continue
                mails.append(raw_bytes_to_mail(raw, number))
            return tuple(mails)
        finally:
            _quiet_logout(session)

    # ------------------------------------------------------------------
    # Intern
    # ------------------------------------------------------------------

    def _password_or_raise(self) -> str:
        """Holt das App-Passwort aus dem Schluesselbund oder erklaert die Luecke.

        Raises:
            MailAccessError: Adresse fehlt, Passwort fehlt oder
                Schluesselbund nicht verfuegbar.
        """
        if not self._account:
            raise MailAccessError(
                "Keine IMAP-Kontoadresse hinterlegt",
                details="Bitte die Gmail-Adresse im Verbindungsbereich eintragen.",
            )
        password = self._password_store.load(self._account)
        if not password:
            raise MailAccessError(
                "Das App-Passwort fehlt im Schluesselbund",
                details="Bitte das App-Passwort erneut eintragen.",
            )
        return password

    def _open_session(self, password: str) -> ImapSessionProtocol:
        """Verbindet und loggt ein; Fehler als fachliche Meldung.

        Args:
            password: das App-Passwort (wird nie geloggt).

        Returns:
            angemeldete IMAP-Sitzung.

        Raises:
            MailAccessError: Server nicht erreichbar oder Anmeldung abgelehnt.
        """
        try:
            session = self._connector(self._host, self._port)
        except OSError as exc:
            raise MailAccessError(
                "Der IMAP-Server war nicht erreichbar",
                details=f"{self._host}: {_error_text(exc)}",
            ) from exc
        try:
            session.login(self._account, password)
        except imaplib.IMAP4.error as exc:
            raise MailAccessError(
                explain_imap_failure(exc) or "Die IMAP-Anmeldung wurde abgelehnt",
                details=_error_text(exc),
            ) from exc
        except OSError as exc:
            raise MailAccessError(
                "Die IMAP-Verbindung brach ab", details=_error_text(exc)
            ) from exc
        return session
