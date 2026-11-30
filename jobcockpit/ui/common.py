"""Gemeinsame Bausteine der CustomTkinter-Oberflaeche (T61).

Die Stuecke dieses Moduls brauchen mehrere UI-Module: die Pfade der
Standarddaten, die Fehlerfamilien, den abgesicherten Aufruf ``call_guarded``
und den Bereichsrahmen ``SectionContainer``. Sie liegen hier, damit
``jobcockpit.ui.app`` und ``jobcockpit.ui.sources_dialog`` einander nicht
importieren muessen; ``app.py`` importiert sie zurueck, damit
``from jobcockpit.ui.app import X`` unveraendert funktioniert.

Das Modul importiert customtkinter auf Modulebene und ist daher nur mit
installierter Oberflaeche (install_ui.bat) lauffaehig.
"""
from __future__ import annotations

import logging
import sqlite3
import sys
import tkinter as tk
from pathlib import Path
from typing import Any, Callable, TypeVar

import customtkinter as ctk

from jobcockpit.application_pack.exceptions import ApplicationPackError
from jobcockpit.calendar.exceptions import CalendarError
from jobcockpit.feedback.exceptions import FeedbackError
from jobcockpit.ingestion.exceptions import IngestionError
from jobcockpit.profiles.service import ProfileService
from jobcockpit.storage.exceptions import RepositoryError
from jobcockpit.ui.exceptions import UiError
from jobcockpit.ui.presenter import CockpitPresenter


#: Repository-Wurzel relativ zu jobcockpit/ui/common.py.
BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = BASE_DIR / "data" / "jobcockpit.db"
DEFAULT_PACK_ROOT = BASE_DIR / "application_packs"
DEFAULT_PROFILES_ROOT = BASE_DIR / "profiles"

#: Fehlerfamilien, deren Meldung direkt dem Nutzer gezeigt wird.
_USER_FACING_ERRORS = (
    UiError,
    RepositoryError,
    IngestionError,
    ApplicationPackError,
    FeedbackError,
    CalendarError,
)

#: Fehlerfamilien, die ein UI-Aufruf erwartbar selbst abfängt (T45). Dazu
#: gehören die Domain-Fehler oben sowie Datei-, Eingabe- und Datenbankfehler.
_GUARDED_ERRORS = _USER_FACING_ERRORS + (OSError, ValueError, sqlite3.Error)

#: Logger der Oberfläche: unerwartete Fehler sind hier nachvollziehbar, statt
#: nur als Traceback auf der Konsole zu landen (T45).
LOGGER = logging.getLogger("jobcockpit.ui")

#: Ergebnistyp eines abgesicherten Aufrufs.
_T = TypeVar("_T")


def call_guarded(
    action: str,
    call: Callable[[], _T],
    report: Callable[[Exception], None],
) -> _T | None:
    """Führt einen UI-Aufruf so aus, dass sein Fehler das Programm nicht beendet.

    Presenter-, Lese- und Zeichenaufrufe dürfen ein Fenster nie mit einem
    Traceback verlassen: Der Bereich bleibt bedienbar und die Ursache wird
    sichtbar gemeldet. Erwartbare Fehlerfamilien werden gefangen und
    protokolliert, der letzte Zweig ist der klar benannte Grenzadapter für
    alles Unerwartete.

    Args:
        action: lesbarer Name des Vorgangs für Protokoll und Meldung.
        call: Funktion ohne Argumente, deren Ergebnis interessiert.
        report: bekommt den Fehler für eine sichtbare Rückmeldung.

    Returns:
        Das Ergebnis von ``call`` oder ``None``, wenn der Aufruf
        fehlgeschlagen ist.
    """
    try:
        return call()
    except _GUARDED_ERRORS as exc:
        LOGGER.warning("%s fehlgeschlagen: %s", action, exc)
        report(exc)
        return None
    except Exception as exc:  # Grenzadapter (T45): UI bleibt bedienbar
        LOGGER.exception("Unerwarteter Fehler bei: %s", action)
        report(exc)
        return None


ctk.set_appearance_mode("system")
ctk.set_default_color_theme("blue")


class SectionContainer(ctk.CTkFrame):
    """Rahmen eines Bereichs im Hauptfenster: Kopfzeile plus Inhalt.

    Quellen, Import, Konten und die übrigen früheren Zusatzfenster werden
    als Bereiche innerhalb desselben Fensters gezeigt. Dieser Rahmen bringt
    die Ueberschrift und den Zurück-Knopf mit und stellt den Bereichen
    dieselben Zugriffe bereit wie das Hauptfenster (``master_app``,
    ``presenter``, ``profile_service``), damit deren Aufbau unverändert
    bleiben kann.
    """

    def __init__(self, master: Any, title: str) -> None:
        """Erzeugt die Kopfzeile über der Inhaltsfläche des Bereichs.

        Args:
            master: das Hauptfenster ``JobCockpitApp``, das den Bereich wieder
                schließt. Als ``Any`` typisiert, weil dieser Rahmen sonst
                ``jobcockpit.ui.app`` importieren müsste (Modulzyklus, T61);
                die Bereiche greifen über die typisierten Attribute unten zu.
            title: Ueberschrift des Bereichs.
        """
        super().__init__(master, corner_radius=0)
        self.master_app = master
        self.presenter: CockpitPresenter = master.presenter
        self.profile_service: ProfileService | None = master.profile_service
        #: Inhalt des Bereichs (wird von ``JobCockpitApp.open_section`` gesetzt).
        self.section_body: ctk.CTkFrame | None = None
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(self, corner_radius=0)
        header.grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(
            header,
            text=title,
            font=ctk.CTkFont(size=18, weight="bold"),
        ).pack(side="left", padx=20, pady=14)
        ctk.CTkButton(
            header,
            text="Zurück zur Liste",
            command=master.close_section,
        ).pack(side="right", padx=20, pady=14)

    def close_section(self) -> None:
        """Schließt diesen Bereich im Hauptfenster."""
        self.master_app.close_section()


#: Zahl der bisher unterdrueckten Tcl-Nachlaufmeldungen (Diagnose, Tests).
suppressed_tcl_bgerrors = 0


def is_stale_tk_after_error(message: str) -> bool:
    """Erkennt die Restmeldung eines nach dem Zerstören laufenden Jobs.

    Args:
        message: Von Tcl übergebene Hintergrundfehlermeldung.

    Returns:
        True nur bei einer Meldung, die ein zerstörtes Widget- Kommando
        betrifft; alles andere bleibt sichtbar.
    """
    return message.startswith("invalid command name")


def install_tcl_bgerror_filter(window: tk.Misc) -> None:
    """Fängt die Restmeldungen von CustomTkinter-Nachlaufjobs ab.

    CustomTkinter plant interne Timer ein (DPI-Prüfung aller Fenster,
    100-ms-Klickanimation der Buttons). Zerstört ein Button-Callback das
    Fenster selbst — zum Beispiel bei erfolgreicher Anmeldung — ist die
    zugehörige Tcl-Kommando schon gelöscht, der eingeplante ``after``-Aufruf
    aber noch da. Tcl meldet das als Hintergrundfehler
    (``invalid command name "..."``), den Nutzer leicht als Absturz lesen.
    Der Handler schluckt ausschließlich diese bekannte Meldung und zählt
    sie; jede andere Tcl-Meldung bleibt unverändert auf der Konsole.

    Args:
        window: Irgendein Widget des betroffenen Tcl-Interpreters; die
            Anmeldung und das Hauptfenster brauchen je einen eigenen Handler.
    """

    def _handle(message: str) -> None:
        """Einzelne Tcl-Hintergrundmeldung bewerten.

        Args:
            message: Von Tcl übergebene Fehlermeldung.
        """
        global suppressed_tcl_bgerrors
        if is_stale_tk_after_error(message):
            suppressed_tcl_bgerrors += 1
            return
        print(f"Tcl-Hintergrundfehler: {message}", file=sys.stderr)

    window.tk.createcommand("bgerror", _handle)
