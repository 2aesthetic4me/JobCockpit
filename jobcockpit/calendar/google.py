"""Google-Kalender-Grenze (T14): optional, Standard aus.

Die Synchronisation ist eine bewusste Zusatzfunktion: Sie ist
standardmaessig deaktiviert und wird nur taetig, wenn der Benutzer sie
ausdruecklich einschaltet. Erlaubter Scope ist `calendar.events`
(Schreiben eigener Termine); fremde Kalender-Eingaenge werden nie
geaendert oder geloescht - dieses Modul kennt keine Loeschfunktion.

Eigene Termine erhalten eine deterministische Kennung
(``jobcockpit-event-<id>``), damit mehrfaches Synchronisieren denselben
Eintrag aktualisiert statt Duplikate zu erzeugen.

Die eigentliche Netzwerk-Gateway-Implementierung (googleapiclient,
OAuth-Scope calendar.events) ist bewusst nicht Teil dieses Moduls:
Netzwerkzugriffe sind im MVP verboten. Das ``CalendarGateway``-Protokoll
definiert die Grenze; Tests verwenden einen Fake ohne Netzwerk.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from jobcockpit.calendar.exceptions import CalendarSyncError
from jobcockpit.calendar.models import CalendarEvent, EventStatus
from jobcockpit.calendar.store import EventStore

#: Praefix eigener Kalender-Eintragungen (Wiedererkennungsmerkmal).
GOOGLE_EVENT_ID_PREFIX = "jobcockpit-event-"

#: Erlaubter OAuth-Scope der Grenze.
GOOGLE_SYNC_SCOPE = "https://www.googleapis.com/auth/calendar.events"


def google_event_id(event_id: int) -> str:
    """Liefert die deterministische Google-Kennung eines eigenen Termins.

    Args:
        event_id: Termin-ID im JobCockpit.

    Returns:
        Kennung der Form 'jobcockpit-event-<id>'.
    """
    return f"{GOOGLE_EVENT_ID_PREFIX}{event_id}"


class CalendarGateway(Protocol):
    """Grenze zu einem fremden Kalender (Standard: Google Calendar).

    Ein Gateway darf ausschliesslich eigene Eintraege lesen und
    schreiben. Eine Loeschfunktion existiert nicht, damit fremde
    Eintraege nie geloescht werden koennen.
    """

    def upsert_event(self, calendar_id: str, event: CalendarEvent) -> str:
        """Legt einen Termin an oder aktualisiert ihn per Kennung.

        Args:
            calendar_id: Zielkalender (Standard: 'primary').
            event: bestaetigter Termin; die Kennung ist
                ``google_event_id(event.id)``.

        Returns:
            Die Kennung des angelegten oder aktualisierten Eintrags.
        """
        ...

    def existing_event_ids(self, calendar_id: str) -> list[str]:
        """Liefert die Kennungen aller Eintraege des Zielkalenders.

        Args:
            calendar_id: Zielkalender.

        Returns:
            Kennungen (fremde und eigene) zur Diagnose; der Dienst
            veraendert daraus nichts.
        """
        ...


@dataclass(frozen=True)
class SyncReport:
    """Ergebnis eines Synchronisationslaufs.

    Args:
        enabled: True, wenn die Sync aktiviert war (sonst nichts gethan).
        pushed: Termin-IDs, die an den Kalender uebergeben wurden.
        skipped_suggestions: Anzahl uebersprungener vorgeschlagener
            Termine (nie synchronisiert).
        error: Fehlermeldung eines fehlgeschlagenen Laufs, sonst leer.
    """

    enabled: bool
    pushed: tuple[int, ...] = ()
    skipped_suggestions: int = 0
    error: str = ""


@dataclass
class FakeCalendarGateway:
    """Testdouble des Kalender-Gateways ohne Netzwerk.

    Zeichnet jeden Aufruf auf und verwaltet einen simulierten Kalender,
    in dem auch fremde Eintraege existieren koennen.

    Args:
        initial_entries: vorbefuellte Kennungen des Zielkalenders.
    """

    initial_entries: tuple[str, ...] = ()
    calls: list[tuple[str, str, int]] = field(default_factory=list)
    entries: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Setzt den simulierten Kalender aus den Starteintragen zusammen."""
        for identifier in self.initial_entries:
            self.entries[identifier] = "fremd"

    def upsert_event(self, calendar_id: str, event: CalendarEvent) -> str:
        """Zeichnet den Aufruf auf und speichert den Termin simuliert.

        Args:
            calendar_id: Zielkalender.
            event: zu uebergebener Termin.

        Returns:
            Die deterministische Kennung des Termins.
        """
        identifier = google_event_id(event.id)
        self.calls.append(("upsert", calendar_id, event.id))
        self.entries[identifier] = f"eigen:{event.title}"
        return identifier

    def existing_event_ids(self, calendar_id: str) -> list[str]:
        """Liefert die simulierten Kalender-Kennungen.

        Args:
            calendar_id: Zielkalender.

        Returns:
            Alle Kennungen des simulierten Kalenders.
        """
        return sorted(self.entries)


class GoogleSyncService:
    """Uebergibt bestaetigte Termine an einen externen Kalender.

    Der Dienst respektiert drei Grenzen strikt:
    1. Ohne aktivierte Option ruft er das Gateway kein einziges Mal auf.
    2. Vorgeschlagene Termine werden nie uebertragen.
    3. Er besitzt keine Loeschfunktion; fremde Eintraege bleiben unberuehrt.
    """

    def __init__(
        self,
        store: EventStore,
        gateway: CalendarGateway,
        *,
        enabled: bool = False,
        calendar_id: str = "primary",
    ) -> None:
        """Initialisiert den Sync-Dienst.

        Args:
            store: Termin-Store des Profils.
            gateway: Kalender-Gateway (in Tests ein Fake).
            enabled: True nur nach ausdruecklicher Benutzerfreigabe.
            calendar_id: Zielkalender.
        """
        self._store = store
        self._gateway = gateway
        self._enabled = enabled
        self._calendar_id = calendar_id

    @property
    def enabled(self) -> bool:
        """True, wenn die Synchronisation aktiviert ist."""
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        """Schaltet die Synchronisation ein oder aus.

        Args:
            enabled: neue Freigabe; Standard des Systems ist False.
        """
        self._enabled = enabled

    def sync(self) -> SyncReport:
        """Synchronisiert alle bestaetigten Termine in den Zielkalender.

        Returns:
            Bericht; bei deaktivierter Sync ohne jeden Gateway-Aufruf.

        Raises:
            CalendarSyncError: Das Gateway meldete einen Fehler; die
                Ausnahme fuehrt die Originalmeldung als Kontext.
        """
        if not self._enabled:
            return SyncReport(enabled=False)
        all_events = self._store.list_all(include_suggestions=True)
        confirmed = [
            event for event in all_events if event.status is EventStatus.BESTAETIGT
        ]
        skipped = len(all_events) - len(confirmed)
        pushed: list[int] = []
        try:
            for event in confirmed:
                self._gateway.upsert_event(self._calendar_id, event)
                pushed.append(event.id)
        except Exception as exc:  # Grenzadapter: Gateway-Fehler fachlich melden
            raise CalendarSyncError(
                "Google-Kalender-Synchronisation fehlgeschlagen", str(exc)
            ) from exc
        return SyncReport(
            enabled=True, pushed=tuple(pushed), skipped_suggestions=skipped
        )
