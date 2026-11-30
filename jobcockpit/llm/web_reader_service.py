"""Rund um den KI-Webleser: Freigabe, Tageslimit, Audit und Pfadtest (T71).

Das Modul sitzt zwischen den Profileinstellungen und ``CodexWebReader`` und
traegt alles, was eine einzelne Leseanfrage im Programm absichert:

- **Freigabe:** ohne ``web_reader.enabled`` ruft der Dienst den Reader nie auf.
- **Tageslimit:** ein Zaehler in ``web_reader_usage.json`` im Profilordner
  zaehlt die Anfragen des Kalendertags; atomar geschrieben (Datei ersetzen),
  mit injizierbarer Uhr, damit ein Test den Tageswechsel durchspielen kann.
  Erreicht der Zaehler das Limit, meldet der Dienst "Tageslimit erreicht".
- **Audit:** jede freigegebene Anfrage schreibt in dasselbe PrivacyGate-
  Audit-Log wie die uebrigen LLM-Aufgaben. Gesendet wird nur die URL; der
  Auditinhalt enthaelt darum einzig ``url``. Lesbarkeit und Dauer stehen im
  Kostenhinweis des Nachweises, Tokenzahl 0 (Codex nennt sie nicht).
- **Gleichlauf:** pro Profilordner liegt ein Prozesslock; ein zweiter Aufruf
  waehrend eines laufenden Lesevorgangs scheitert sofort mit klarer Meldung.

Der Pfadtest ``test_web_reader_command`` loest bloss das Codex-Programm auf.
Er startet niemals ein Programm; ein Test belegt das, indem eine Startdatei
angeboten wird, deren Ausfuehrung eine Spur hinterlassen haette.

Seit T73 traegt der Dienst zusaetzlich die KI-Portalsuche (`search_portal`):
eigener Tageszaehler ``web_search_usage.json``, eigene Allow-Liste (nur
Portal, Begriffe und Suchort) und derselbe Profil-Lock, damit niemals zwei
KI-Laeufe parallel laufen.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import date
from pathlib import Path
from typing import Callable, Mapping

from jobcockpit.llm.connection_test import ConnectionTestResult
from jobcockpit.llm.exceptions import LLMError, ProviderUnavailableError
from jobcockpit.llm.profile_settings import WebReaderSettings
from jobcockpit.llm.privacy import PrivacyGate, TaskPrivacyPolicy
from jobcockpit.llm.web_reader import (
    DEFAULT_SEARCH_TIMEOUT_SECONDS,
    CodexWebReader,
    WebReadResult,
    WebSearchRequest,
    WebSearchResult,
    resolve_codex_program,
    validate_web_read_url,
    validate_web_search_request,
)

#: Aufgabenname im Audit-Log.
WEB_READER_TASK = "web_read"

#: Aufgabenname der KI-Portalsuche im Audit-Log (T73).
WEB_SEARCH_TASK = "web_search"

#: Modellname im Audit-Log; die Codex-CLI nennt kein einzelnes Modell.
WEB_READER_MODEL = "codex"

#: Dateiname des Tageszaehlers im Profilordner.
WEB_READER_USAGE_FILENAME = "web_reader_usage.json"

#: Dateiname des Tageszaehlers der KI-Portalsuche (T73).
WEB_SEARCH_USAGE_FILENAME = "web_search_usage.json"

#: Datenschutzhuelle des Weblesers: uebermittelbar ist ausschliesslich die URL.
WEB_READER_ALLOWED_FIELDS: frozenset[str] = frozenset({"url"})

#: Allow-Liste der KI-Portalsuche: nur Portal, Begriffe und Suchort (T73).
WEB_SEARCH_ALLOWED_FIELDS: frozenset[str] = frozenset(
    {"portal_name", "portal_url", "search_terms", "location"}
)

#: Sperrmeldung, waehrend ein anderer Lesevorgang laeuft.
CONCURRENT_CALL_MESSAGE = (
    "Der KI-Webleser liest gerade eine andere Seite. Warte, bis diese fertig "
    "ist, und versuche es dann erneut."
)

#: Prozessweite Locks je Profilordner, damit auch zwei Dienstobjekte eines
#: Profils einander nicht parallel lesen lassen.
_CALL_LOCKS: dict[str, threading.Lock] = {}
_CALL_LOCKS_GUARD = threading.Lock()


def _profile_call_lock(profile_dir: Path) -> threading.Lock:
    """Gibt den Lock des Profilordners zurueck (erzeugt ihn beim ersten Mal).

    Args:
        profile_dir: Ordner des Profils, der ``settings.json`` enthaelt.

    Returns:
        derselbe Lock fuer alle Dienstobjekte dieses Ordners.
    """
    key = str(profile_dir.expanduser().resolve())
    with _CALL_LOCKS_GUARD:
        return _CALL_LOCKS.setdefault(key, threading.Lock())


def test_web_reader_command(
    command: str | None,
    *,
    environ: Mapping[str, str] | None = None,
    extensions_root: Path | None = None,
) -> ConnectionTestResult:
    """Prueft den Codex-Pfad des Weblesers, ohne etwas zu starten (T71).

    Leert das Feld, sucht dieselbe Automatik wie spaeter der Reader:
    Umgebungsvariable ``JOBCOCKPIT_CODEX`` und die neueste Datei der
    VS-Code-Erweiterung.

    Args:
        command: konfigurierter Pfad oder None fuer die automatische Suche.
        environ: Umgebungsvariablen; None nutzt ``os.environ``.
        extensions_root: Suchordner der Erweiterung; None leitet ihn ab.

    Returns:
        ``ConnectionTestResult``; bei Erfolg nennt die Meldung den gefundenen
        Programmpfad. Ein nicht auffindbares Programm ist ein Fehler im
        Ergebnis, nie eine Ausnahme.
    """
    started = time.monotonic()
    try:
        program = resolve_codex_program(command, environ, extensions_root)
    except LLMError as exc:
        return ConnectionTestResult(
            ok=False,
            duration_seconds=time.monotonic() - started,
            message=exc.message if not exc.details else f"{exc.message} ({exc.details})",
        )
    return ConnectionTestResult(
        ok=True,
        duration_seconds=time.monotonic() - started,
        message=f"Gefunden: {program}. Es wurde nichts gestartet.",
    )


def check_web_reader_manual_path(command: str) -> ConnectionTestResult:
    """Prueft nur den manuell getipften Pfad, ohne Umgebung und Suche (T71, T78).

    Beim Speichern darf ein Tippfehler nicht an der automatischen Suche
    vorbeirutschen: diese Pruefung akzeptiert ausschliesslich die direkt
    angegebene, vorhandene Datei. Ein Befehlsname wie ``codex`` wird weder
    ueber ``PATH`` (``shutil.which``), noch ueber ``JOBCOCKPIT_CODEX``, noch
    ueber die VS-Code-Erweiterungssuche aufgeloesen -- selbst wenn dort
    ein Codex installiert ist.

    Args:
        command: manuell getippter Pfad (nicht leer).

    Returns:
        ``ConnectionTestResult``; bei Erfolg nennt die Meldung den Pfad.
    """
    started = time.monotonic()
    try:
        program = resolve_codex_program(command, direct_only=True)
    except LLMError:
        return ConnectionTestResult(
            ok=False,
            duration_seconds=time.monotonic() - started,
            message=f"Der angegebene Pfad ist keine vorhandene Datei: {command}",
        )
    return ConnectionTestResult(
        ok=True,
        duration_seconds=time.monotonic() - started,
        message=f"Gefunden: {program}. Es wurde nichts gestartet.",
    )


class WebReaderService:
    """Kapselt jede Anfrage des KI-Weblesers (T71).

    Prueft der Reihe nach: Freigabe, gueltige URL, freier Lock, Tageslimit.
    Erst danach beginnt der Lesevorgang; jede begonnene Anfrage -- egal ob
    lesbar oder fehlgeschlagen -- erhoht den Tageszaehler und erscheint im
    Audit-Log.

    Attribute (internal):
        _settings: wirksame Webleser-Einstellungen des Profils.
        _profile_dir: Profilordner mit dem Tageszaehler.
        _gate: PrivacyGate mit der ``web_read``-Allow-Liste (nur URL) und der
            ``web_search``-Allow-Liste (Portal, Begriffe, Suchort, T73).
        _reader: injizierter Reader oder None (dann entsteht er bei Bedarf).
        _today: injizierbare Uhr fuer den Kalendertag des Zaehlers.
    """

    def __init__(
        self,
        settings: WebReaderSettings,
        profile_dir: Path | str,
        audit_dir: Path | str,
        *,
        reader: CodexWebReader | None = None,
        environ: Mapping[str, str] | None = None,
        extensions_root: Path | None = None,
        today: Callable[[], date] = date.today,
    ) -> None:
        """Erzeugt den Dienst; der Reader wird erst bei Bedarf gebaut.

        Args:
            settings: gelesene Webleser-Einstellungen des Profils.
            profile_dir: Profilordner (Parent von ``settings.json``); dort
                liegt ``web_reader_usage.json``.
            audit_dir: Zielverzeichnis des PrivacyGate-Audit-Logs.
            reader: fertiger Reader; None baut ihn der Dienst aus den
                Einstellungen (Tests setzen eine Attrappe ein).
            environ: Umgebungsvariablen fuer die Programm-Suche des Readers.
            extensions_root: Suchordner der Erweiterung fuer den Reader.
            today: Uhr fuer den Kalendertag des Zaehlers (Test injiziert sie).
        """
        self._settings = settings
        self._profile_dir = Path(profile_dir)
        self._environ = environ
        self._extensions_root = extensions_root
        self._reader = reader
        self._today = today
        self._gate = PrivacyGate(audit_dir=Path(audit_dir))
        self._gate.register_policy(
            TaskPrivacyPolicy(
                task=WEB_READER_TASK,
                allowed_fields=WEB_READER_ALLOWED_FIELDS,
                enabled=True,
                preview_required=False,
            )
        )
        self._gate.register_policy(
            TaskPrivacyPolicy(
                task=WEB_SEARCH_TASK,
                allowed_fields=WEB_SEARCH_ALLOWED_FIELDS,
                enabled=True,
                preview_required=False,
            )
        )

    @property
    def usage_path(self) -> Path:
        """Pfad des Tageszaehlers der Lesevorgaenge im Profilordner."""
        return self._profile_dir / WEB_READER_USAGE_FILENAME

    @property
    def search_usage_path(self) -> Path:
        """Pfad des Tageszaehlers der KI-Portalsuchen (T73)."""
        return self._profile_dir / WEB_SEARCH_USAGE_FILENAME

    @property
    def search_daily_limit(self) -> int:
        """Obergrenze der KI-Portalsuchen pro Kalendertag (T73)."""
        return self._settings.search_daily_limit

    def search_calls_today(self) -> int:
        """Zaehlt die KI-Portalsuchen des aktuellen Kalendertags (T73)."""
        return self._read_usage_count(self._today(), self.search_usage_path)

    def read_page(self, url: str) -> WebReadResult:
        """Liest genau eine Seite, sofern Freigabe, Lock und Limit mitspielen.

        Args:
            url: Adresse der zu lesenden Seite; die einzige Angabe, die das
                Haus verlaesst.

        Returns:
            das validierte ``WebReadResult`` des Readers.

        Raises:
            InvalidRequestError: die Adresse verletzt die URL-Regeln; der
                Reader wird in diesem Fall nicht gestartet.
            ProviderUnavailableError: Webleser ausgeschaltet, ein anderer
                Lesevorgang laeuft, das Tageslimit ist erreicht oder das
                Codex-Programm ist nicht zu finden.
            LLMTimeoutError, InvalidOutputError: der Reader meldet einen
                laufenden oder fehlerhaften Lesevorgang; auch diese Anfragen
                zaehlen und erscheinen im Audit.
        """
        if not self._settings.enabled:
            raise ProviderUnavailableError(
                "Der KI-Webleser ist ausgeschaltet. In den Einstellungen kann "
                "er aktiviert werden; vorher liest er keine Seite."
            )
        validated = validate_web_read_url(url)
        lock = _profile_call_lock(self._profile_dir)
        if not lock.acquire(blocking=False):
            raise ProviderUnavailableError(CONCURRENT_CALL_MESSAGE)
        try:
            day = self._today()
            used = self._read_usage_count(day)
            if used >= self._settings.daily_limit:
                raise ProviderUnavailableError(
                    "Tageslimit erreicht",
                    details=(
                        f"{used} von {self._settings.daily_limit} moeglichen "
                        "Anfragen heute bereits gelesen"
                    ),
                )
            reader = self._reader or CodexWebReader(
                command=self._settings.command,
                timeout_s=self._settings.timeout_s,
                environ=self._environ,
                extensions_root=self._extensions_root,
            )
            self._write_usage_count(day, used + 1)
            started = time.monotonic()
            try:
                result = reader.read_job_page(validated)
            except LLMError:
                self._audit(validated, duration=time.monotonic() - started, readable=False)
                raise
            self._audit(
                validated, duration=time.monotonic() - started,
                readable=result.readable,
            )
            return result
        finally:
            lock.release()

    def search_portal(self, request: WebSearchRequest) -> WebSearchResult:
        """Sucht ein Portal, sofern Freigabe, Lock und Suchlimit mitspielen (T73).

        Zeitlimit des Suchlaufs ist die feste Konstante
        `DEFAULT_SEARCH_TIMEOUT_SECONDS` (600 s), unabhängig vom Lesezeitlimit.

        Args:
            request: der Suchauftrag; nur Portalname, Portal-URL, Begriffe
                und Suchort verlassen das Programm.

        Returns:
            das validierte ``WebSearchResult`` des Readers.

        Raises:
            InvalidRequestError: der Auftrag verletzt die Suchregeln; der
                Reader wird in diesem Fall nicht gestartet.
            ProviderUnavailableError: Webleser ausgeschaltet, ein anderer
                KI-Lauf laeuft, das Suchlimit des Tages ist erreicht oder das
                Codex-Programm ist nicht zu finden.
            LLMTimeoutError, InvalidOutputError: der Reader meldet einen
                fehlgeschlagenen Suchlauf; auch diese zaehlen und erscheinen
                im Audit.
        """
        if not self._settings.enabled:
            raise ProviderUnavailableError(
                "Der KI-Webleser ist ausgeschaltet. In den Einstellungen kann "
                "er aktiviert werden; vorher sucht er auf keinem Portal."
            )
        validated = validate_web_search_request(request)
        lock = _profile_call_lock(self._profile_dir)
        if not lock.acquire(blocking=False):
            raise ProviderUnavailableError(CONCURRENT_CALL_MESSAGE)
        try:
            day = self._today()
            used = self._read_usage_count(day, self.search_usage_path)
            if used >= self._settings.search_daily_limit:
                raise ProviderUnavailableError(
                    "Tageslimit der KI-Portalsuche erreicht",
                    details=(
                        f"{used} von {self._settings.search_daily_limit} "
                        "moeglichen Suchen heute bereits durchgefuehrt"
                    ),
                )
            reader = self._reader or CodexWebReader(
                command=self._settings.command,
                timeout_s=DEFAULT_SEARCH_TIMEOUT_SECONDS,
                environ=self._environ,
                extensions_root=self._extensions_root,
            )
            self._write_usage_count(day, used + 1, self.search_usage_path)
            started = time.monotonic()
            try:
                result = reader.search_portal(validated)
            except LLMError:
                self._audit_search(
                    validated, duration=time.monotonic() - started,
                    hits=0,
                    discarded=0,
                )
                raise
            self._audit_search(
                validated, duration=time.monotonic() - started,
                hits=len(result.hits),
                discarded=result.discarded,
            )
            return result
        finally:
            lock.release()

    # --- Tageszaehler -------------------------------------------------------

    def _read_usage_count(self, day: date, path: Path | None = None) -> int:
        """Stand eines Tageszaehlers; ein anderer Tag beginnt bei null.

        Args:
            day: der massgebliche Kalendertag.
            path: Pfad des Zaehlers; None nutzt den des Lesevorgangs.

        Returns:
            Die Zaehlerzahl des Tages; fehlende, beschaedigte oder fremde
            Zaehler datedateien zahlen null und werden gleich ueberschrieben.
        """
        counter_path = self.usage_path if path is None else path
        try:
            payload = json.loads(counter_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0
        if not isinstance(payload, dict):
            return 0
        if payload.get("date") != day.isoformat():
            return 0
        count = payload.get("count")
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            return count
        return 0

    def _write_usage_count(
        self, day: date, count: int, path: Path | None = None
    ) -> None:
        """Schreibt einen Tageszaehler atomar (Tempaerdatei, dann ersetzen).

        Args:
            day: der massgebliche Kalendertag.
            count: die neue Zahl.
            path: Pfad des Zaehlers; None nutzt den des Lesevorgangs.
        """
        counter_path = self.usage_path if path is None else path
        self._profile_dir.mkdir(parents=True, exist_ok=True)
        tmp = counter_path.with_name(counter_path.name + ".tmp")
        tmp.write_text(
            json.dumps({"date": day.isoformat(), "count": count}) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, counter_path)

    # --- Audit --------------------------------------------------------------

    def _audit(self, url: str, *, duration: float, readable: bool) -> None:
        """Schreibt den Audit-Nachweis einer begonnenen Anfrage (nur die URL).

        Args:
            url: die gesendete Adresse; sie ist der einzige Inhalt.
            duration: Laufzeit des Lesevorgangs in Sekunden.
            readable: True, wenn der Reader die Seite als lesbar meldete.
        """
        prepared = self._gate.prepare(WEB_READER_TASK, {"url": url})
        self._gate.record_call(
            prepared,
            model=WEB_READER_MODEL,
            tokens=0,
            cost_note=(
                "Codex-Abo, lesbar="
                + ("ja" if readable else "nein")
                + f", dauer={duration:.1f}s"
            ),
        )

    def _audit_search(
        self, request: WebSearchRequest, *, duration: float, hits: int, discarded: int
    ) -> None:
        """Schreibt den Audit-Nachweis einer begonnenen KI-Portalsuche (T73).

        Der Nachweis enthaelt ausschliesslich Portalname, Portal-URL,
        Suchbegriffe und Suchort - alles Angaben, die auch gesendet wurden.

        Args:
            request: der validierte Suchauftrag.
            duration: Laufzeit des Suchlaufs in Sekunden.
            hits: Zahl der gezeigten Treffer (0 bei fehlgeschlagenem Lauf).
            discarded: Zahl der verworfenen Treffer.
        """
        prepared = self._gate.prepare(
            WEB_SEARCH_TASK,
            {
                "portal_name": request.portal_name,
                "portal_url": request.portal_url,
                "search_terms": list(request.search_terms),
                "location": request.location or "",
            },
        )
        self._gate.record_call(
            prepared,
            model=WEB_READER_MODEL,
            tokens=0,
            cost_note=(
                f"Codex-Abo, treffer={hits}, verworfen={discarded}, "
                f"dauer={duration:.1f}s"
            ),
        )
