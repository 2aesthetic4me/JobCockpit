"""Gmail-Einrichtungsassistent (T38).

Das Modul haelt die rein dateibasierte Einrichtungsroutine fuer Gmail: Es
beantwortet ohne jeden Netzwerkzugriff, in welchem Verbindungsstatus sich ein
Profil befindet, prueft und uebernimmt eine heruntergeladene
OAuth-Schluesseldatei und trennt eine Verbindung, indem es ausschliesslich
das Token und die Kontoadresse loescht. Die eigentliche OAuth-Freigabe im
Browser bleibt dem ``GoogleGmailGateway`` ueberlassen.

Sicherheitsgrenzen:
- Es werden niemals Zugangsdaten aus den Dateien gelesen oder angezeigt;
  die Statuspruefung sieht nur, ob gueltige Dateien vorhanden sind.
- ``disconnect`` loescht ausschliesslich ``token.json`` und die lokal
  gecachte Kontoadresse. Die Schluesseldatei bleibt erhalten.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from jobcockpit.feedback.exceptions import MailAccessError
from jobcockpit.feedback.gmail import CLIENT_SECRET_FILENAME, TOKEN_FILENAME
from jobcockpit.feedback.imap_gateway import (
    IMAP_ACCOUNT_FILENAME,
    normalize_imap_account,
)

#: Dateiname der lokal gecachten Gmail-Kontoadresse im Tokens-Ordner.
ACCOUNT_FILENAME = "gmail_account.json"
#: Dateiname der gewaehlten Verbindungsart (T39: oauth oder imap).
CONNECTION_MODE_FILENAME = "connection_mode.json"


class GmailConnectionMode(Enum):
    """Die zwei Verbindungsarten fuer Gmail (T39, Standard seit T69: IMAP).

    OAUTH ist die T38-Schiene mit Google-Cloud-Schluesseldatei; IMAP liest
    das Postfach mit App-Passwort ohne Google-Cloud-Projekt und ist der
    Standardweg fuer Profile ohne OAuth-Dateien.
    """

    OAUTH = "oauth"
    IMAP = "imap"


class GmailConnectionState(Enum):
    """Die fuenf moeglichen Gmail-Verbindungsstatus eines Profils."""

    NOT_CONFIGURED = "not_configured"
    CLIENT_SECRET_MISSING = "client_secret_missing"
    READY_TO_CONNECT = "ready_to_connect"
    CONNECTED = "connected"
    TOKEN_EXPIRED = "token_expired"


@dataclass(frozen=True)
class GmailConnectionStatus:
    """Aktueller Gmail-Verbindungsstatus eines Profils.

    Args:
        state: der Verbindungsstatus.
        account: Kontoadresse bei aktiver Verbindung (sonst leer).
        detail: zusatzlicher, zugangsdatenfreier Hinweis fuer die UI.
    """

    state: GmailConnectionState
    account: str = ""
    detail: str = ""

    @property
    def label(self) -> str:
        """Kurztext fuer die Statuszeile in der Oberflaeche."""
        if self.state is GmailConnectionState.NOT_CONFIGURED:
            return "Gmail ist noch nicht eingerichtet"
        if self.state is GmailConnectionState.CLIENT_SECRET_MISSING:
            return "Schluesseldatei fehlt"
        if self.state is GmailConnectionState.READY_TO_CONNECT:
            return "Bereit zum Verbinden"
        if self.state is GmailConnectionState.TOKEN_EXPIRED:
            return "Token abgelaufen"
        if self.account:
            return f"Verbunden als {self.account}"
        return "Verbunden"


def validate_client_secret_payload(payload: Any) -> str:
    """Prueft eine OAuth-Client-Datei auf die noetigen Schluessel.

    Args:
        payload: aus einer JSON-Datei geladenes Objekt.

    Returns:
        Client-Kennung (``client_id``) bei gueltiger Datei.

    Raises:
        MailAccessError: Wenn die Datei nicht das Google-Format
            ``{"installed": {"client_id": ...}}`` besitzt.
    """
    if not isinstance(payload, dict):
        raise MailAccessError(
            "Schluesseldatei hat ein unerwartetes Format",
            details="Die JSON-Datei enthaelt kein Objekt an der Wurzel",
        )
    installed = payload.get("installed")
    if not isinstance(installed, dict):
        raise MailAccessError(
            "Schluesseldatei ist keine Desktop-Client-Datei",
            details="Der Abschnitt 'installed' fehlt. Lade in der Google Cloud "
            "Console den Clienttyp 'Desktop-App' herunter.",
        )
    client_id = str(installed.get("client_id") or "").strip()
    if not client_id:
        raise MailAccessError(
            "Schluesseldatei unvollstaendig",
            details="Der Schluessel 'client_id' im Abschnitt 'installed' fehlt.",
        )
    return client_id


def _parse_expiry(raw: str) -> datetime | None:
    """Liest das Google-Token-Ablaufdatum; None bei unlesbarem Wert.

    Args:
        raw: ``expiry``-Wert aus ``token.json`` (ISO-Text, mit oder ohne
            Zeitzone, bei Google oft naive UTC).

    Returns:
        Ablaufzeitpunkt oder None.
    """
    text = str(raw or "").strip().replace(" ", "T")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _token_usable(path: Path) -> tuple[bool, str]:
    """Bestimmt, ob eine ``token.json`` eine frische oder erneuerbare Sitzung traegt.

    Args:
        path: Pfad zu ``token.json``.

    Returns:
        Tuple aus (nutzbar, Hinweis). Ein Token mit ``refresh_token`` gilt als
        nutzbar, weil der Gateway es selbst erneuert. Ein abgelaufenes Token
        ohne Erneuerungsmarke fuehrt zu ``False``.
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, f"Token-Datei ist unlesbar: {exc}"
    if not isinstance(payload, dict) or not str(payload.get("token") or ""):
        return False, "Token-Datei enthaelt kein Zugriffstoken"
    if str(payload.get("refresh_token") or ""):
        return True, ""
    expiry = _parse_expiry(str(payload.get("expiry") or ""))
    if expiry is None:
        return False, "Token-Datei hat kein lesbares Ablaufdatum"
    if expiry > datetime.now(timezone.utc):
        return True, ""
    return False, "Das Zugriffstoken ist abgelaufen und nicht erneuerbar"


class GmailSetupService:
    """Dateibasierter Gmail-Einrichtungsassistent fuer ein Profil.

    Der Service arbeitet ausschliesslich im Tokens-Ordner eines Profils und
    loest niemals Netzwerk- oder OAuth-Aktionen aus. Er ist damit sicher in
    der Oberflaeche und in Tests einsetzbar.

    Args:
        token_dir: Ordner ``profiles/<profil>/tokens``.
    """

    def __init__(self, token_dir: Path | str) -> None:
        self.token_dir = Path(token_dir)

    # ------------------------------------------------------------------
    # Pfade
    # ------------------------------------------------------------------

    @property
    def client_secret_path(self) -> Path:
        """Zielpfad der OAuth-Schluesseldatei im Profil."""
        return self.token_dir / CLIENT_SECRET_FILENAME

    @property
    def token_path(self) -> Path:
        """Pfad des gespeicherten Gmail-Tokens."""
        return self.token_dir / TOKEN_FILENAME

    @property
    def account_path(self) -> Path:
        """Pfad der gecachten Kontoadresse."""
        return self.token_dir / ACCOUNT_FILENAME

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    def status(self) -> GmailConnectionStatus:
        """Ermittelt den aktuellen Verbindungsstatus ohne Netzwerkzugriff.

        Returns:
            Status mit Zustand, ggf. Kontoadresse und Hinweis.
        """
        account = self.read_account()
        if self.token_path.exists():
            usable, detail = _token_usable(self.token_path)
            if usable:
                return GmailConnectionStatus(
                    GmailConnectionState.CONNECTED, account=account
                )
            return GmailConnectionStatus(
                GmailConnectionState.TOKEN_EXPIRED, detail=detail
            )
        if self.client_secret_path.exists():
            try:
                validate_client_secret_payload(
                    json.loads(self.client_secret_path.read_text(encoding="utf-8"))
                )
            except (MailAccessError, json.JSONDecodeError) as exc:
                detail = (
                    exc.message
                    if isinstance(exc, MailAccessError)
                    else "Die Schluesseldatei ist keine gueltige JSON-Datei"
                )
                return GmailConnectionStatus(
                    GmailConnectionState.CLIENT_SECRET_MISSING, detail=detail
                )
            return GmailConnectionStatus(GmailConnectionState.READY_TO_CONNECT)
        return GmailConnectionStatus(GmailConnectionState.NOT_CONFIGURED)

    # ------------------------------------------------------------------
    # Schluesseldatei
    # ------------------------------------------------------------------

    def install_client_secret(self, source_path: Path | str) -> str:
        """Validiert eine heruntergeladene Schluesseldatei und uebernimmt sie.

        Die Datei wird erst nach erfolgreicher Pruefung in den Profil-Ordner
        kopiert; eine ungueltige Datei bleibt unveraendert an ihrem Ort.

        Args:
            source_path: vom Nutzer ausgewaehlte JSON-Datei.

        Returns:
            Die ausgelesene ``client_id`` (ohne Geheimnis).

        Raises:
            MailAccessError: Datei fehlt, ist kein JSON oder ungueltig, oder
                das Kopieren schlug fehl.
        """
        source = Path(source_path)
        if not source.is_file():
            raise MailAccessError(
                "Schluesseldatei nicht gefunden", details=str(source)
            )
        try:
            payload = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise MailAccessError(
                "Schluesseldatei ist keine lesbare JSON-Datei", details=str(exc)
            ) from exc
        client_id = validate_client_secret_payload(payload)
        try:
            self.token_dir.mkdir(parents=True, exist_ok=True)
            self.client_secret_path.write_text(
                json.dumps(payload, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            raise MailAccessError(
                "Schluesseldatei konnte nicht gespeichert werden", details=str(exc)
            ) from exc
        return client_id

    # ------------------------------------------------------------------
    # Kontoadresse (nur fuer die Statusanzeige)
    # ------------------------------------------------------------------

    def save_account(self, email: str) -> None:
        """Speichert die Kontoadresse fuer die Statusanzeige.

        Args:
            email: Adresse aus dem Gmail-Profil; leer loescht den Cache.
        """
        try:
            if not email:
                self.account_path.unlink(missing_ok=True)
                return
            self.token_dir.mkdir(parents=True, exist_ok=True)
            self.account_path.write_text(
                json.dumps({"email": email}, ensure_ascii=False), encoding="utf-8"
            )
        except OSError as exc:
            raise MailAccessError(
                "Kontoadresse konnte nicht gespeichert werden", details=str(exc)
            ) from exc

    def read_account(self) -> str:
        """Liest die gecachte Kontoadresse (leer, wenn nicht vorhanden)."""
        try:
            payload = json.loads(self.account_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return ""
        if not isinstance(payload, dict):
            return ""
        return str(payload.get("email") or "")

    # ------------------------------------------------------------------
    # Trennen
    # ------------------------------------------------------------------

    def disconnect(self) -> None:
        """Trennt die Gmail-Verbindung des Profils.

        Loescht ausschliesslich ``token.json`` und die gecachte Kontoadresse.
        Die OAuth-Schluesseldatei bleibt erhalten, damit das erneute
        Verbinden ohne erneuten Download moeglich ist.

        Raises:
            MailAccessError: Wenn eine der beiden Dateien nicht geloescht
                werden kann.
        """
        for path in (self.token_path, self.account_path):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                raise MailAccessError(
                    "Trennen fehlgeschlagen",
                    details=f"{path.name}: {exc}",
                ) from exc

    # ------------------------------------------------------------------
    # Verbindungsart und IMAP-Konto (T39)
    # ------------------------------------------------------------------

    @property
    def connection_mode_path(self) -> Path:
        """Pfad der gespeicherten Verbindungsart."""
        return self.token_dir / CONNECTION_MODE_FILENAME

    @property
    def imap_account_path(self) -> Path:
        """Pfad der IMAP-Kontoadresse (ohne jedes Geheimnis)."""
        return self.token_dir / IMAP_ACCOUNT_FILENAME

    def _default_connection_mode(self) -> GmailConnectionMode:
        """Verbindungsart fuer ein Profil ohne gespeicherte Auswahl (T69).

        Ein Profil mit OAuth-Schluesseldatei oder Token bleibt bei seiner
        bisherigen OAuth-Schiene; alle anderen (neuen) Profile starten mit
        der einfacheren IMAP-Schiene mit App-Passwort.

        Returns:
            ``GmailConnectionMode.OAUTH`` bei vorhandenen OAuth-Dateien,
            sonst ``GmailConnectionMode.IMAP``.
        """
        if self.client_secret_path.exists() or self.token_path.exists():
            return GmailConnectionMode.OAUTH
        return GmailConnectionMode.IMAP

    def get_connection_mode(self) -> GmailConnectionMode:
        """Liest die gewaehlte Verbindungsart; Standard ist IMAP (T69).

        Returns:
            Die gespeicherte Auswahl; ohne oder bei unlesbarer Datei die
            Standardart aus ``_default_connection_mode`` (IMAP fuer neue
            Profile, OAuth fuer Profile mit Schluesseldatei oder Token).
        """
        try:
            payload = json.loads(self.connection_mode_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return self._default_connection_mode()
        if not isinstance(payload, dict):
            return self._default_connection_mode()
        if str(payload.get("mode") or "") == GmailConnectionMode.IMAP.value:
            return GmailConnectionMode.IMAP
        return GmailConnectionMode.OAUTH

    def set_connection_mode(self, mode: GmailConnectionMode) -> None:
        """Speichert die gewaehlte Verbindungsart.

        Args:
            mode: OAuth- oder IMAP-Schiene.

        Raises:
            MailAccessError: Die Datei konnte nicht geschrieben werden.
        """
        try:
            self.token_dir.mkdir(parents=True, exist_ok=True)
            self.connection_mode_path.write_text(
                json.dumps({"mode": mode.value}), encoding="utf-8"
            )
        except OSError as exc:
            raise MailAccessError(
                "Die Verbindungsart konnte nicht gespeichert werden",
                details=str(exc),
            ) from exc

    def save_imap_account(self, email: str) -> str:
        """Speichert die IMAP-Kontoadresse (ohne Passwort) als ungeprueft.

        Args:
            email: Gmail-Adresse des Postfachs.

        Returns:
            Die normalisierte Adresse.

        Raises:
            MailAccessError: Adresse ungueltig oder Schreiben fehlgeschlagen.
        """
        normalized = normalize_imap_account(email)
        self._write_imap_account(normalized, verified=False)
        return normalized

    def read_imap_account(self) -> str:
        """Liest die gespeicherte IMAP-Kontoadresse (leer, wenn keine da ist)."""
        try:
            payload = json.loads(self.imap_account_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return ""
        if not isinstance(payload, dict):
            return ""
        return str(payload.get("email") or "")

    def is_imap_verified(self) -> str | None:
        """Liefert die Adresse, wenn die Anmeldung bereits erfolgreich war.

        Returns:
            Kontoadresse bei erfolgreich getesteter Anmeldung, sonst None.
        """
        try:
            payload = json.loads(self.imap_account_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict) or not payload.get("verified"):
            return None
        email = str(payload.get("email") or "")
        return email or None

    def mark_imap_verified(self, email: str) -> None:
        """Markiert die IMAP-Anmeldung nach erfolgreichem Login-Test.

        Args:
            email: Adresse, deren Anmeldung erfolgreich war.

        Raises:
            MailAccessError: Adresse ungueltig oder Schreiben fehlgeschlagen.
        """
        self._write_imap_account(normalize_imap_account(email), verified=True)

    def mark_imap_unverified(self) -> None:
        """Setzt das Pruefmark zurueck; Adresse bleibt fuer erneutes Testen erhalten.

        Raises:
            MailAccessError: Schreiben fehlgeschlagen.
        """
        account = self.read_imap_account()
        if not account:
            return
        self._write_imap_account(account, verified=False)

    def clear_imap_account(self) -> None:
        """Entfernt die IMAP-Kontoadresse aus dem Profil.

        Raises:
            MailAccessError: Die Datei konnte nicht entfernt werden.
        """
        try:
            self.imap_account_path.unlink(missing_ok=True)
        except OSError as exc:
            raise MailAccessError(
                "Die IMAP-Kontoadresse konnte nicht entfernt werden",
                details=str(exc),
            ) from exc

    def _write_imap_account(self, email: str, verified: bool) -> None:
        """Schreibt die IMAP-Kontodatei; sie enthaelt nie ein Geheimnis.

        Args:
            email: normalisierte Kontoadresse.
            verified: True nach erfolgreichem Login-Test.

        Raises:
            MailAccessError: Schreiben fehlgeschlagen.
        """
        try:
            self.token_dir.mkdir(parents=True, exist_ok=True)
            self.imap_account_path.write_text(
                json.dumps({"email": email, "verified": verified}, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError as exc:
            raise MailAccessError(
                "Die IMAP-Kontodatei konnte nicht gespeichert werden",
                details=str(exc),
            ) from exc
