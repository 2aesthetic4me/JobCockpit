"""Verwaltungsbereich: sechs Bereiche gesammelt in einem Reiterwerkzeug (T65).

Die Sidebar des Hauptfensters nennt nur noch die Hauptbereiche. Importieren,
Suchprofile, Kandidatenprofil, Einstellungen, Konten und Aktivität liegen
seit T65 gemeinsam in einem Bereich mit Reitern. Die Reiter betten die
bestehenden Bereichsklassen unveraendert ein; sie erhalten zusaetzlich den
``parent``-Parameter, damit sie im Reiter statt direkt im Bereichsrahmen
liegen. Der Bereich leitet das Schliessen an die Einhaengsel weiter, damit
deren ``_on_close``-Haken (abgesagte Worker, geschlossene Fenster) erhalten
bleiben.
"""
from __future__ import annotations

from typing import Callable

import customtkinter as ctk

from jobcockpit.ui.activity_section import ActivitySection
from jobcockpit.ui.common import SectionContainer
from jobcockpit.ui.import_section import ImportSection
from jobcockpit.ui.llm_settings_section import LlmSettingsSection
from jobcockpit.ui.profiles_section import CandidateProfileDialog, ProfilesDialog
from jobcockpit.ui.search_profiles_section import SearchProfilesDialog

#: Bereichsklasse je Reiter des Verwaltungsbereichs, in Reiterreihenfolge.
ADMIN_PANEL_CLASSES: tuple[tuple[str, Callable[..., ctk.CTkFrame]], ...] = (
    ("Importieren", ImportSection),
    ("Suchprofile", SearchProfilesDialog),
    ("Kandidatenprofil", CandidateProfileDialog),
    ("Einstellungen", LlmSettingsSection),
    ("Konten", ProfilesDialog),
    ("Aktivität", ActivitySection),
)

#: Reiternamen des Verwaltungsbereichs (Reihenfolge wie oben).
ADMIN_TABS: tuple[str, ...] = tuple(
    name for name, _panel in ADMIN_PANEL_CLASSES
)


class VerwaltungSection(ctk.CTkFrame):
    """T65: bündelt die sechs Verwaltungsbereiche in einem Reiterbereich.

    Statt sechs dauerhafter Sidebar-Knoepfe oeffnet ein Knopf diesen Bereich;
    seine Reiter zeigen dieselben Bereichsklassen, die vorher einzeln
    geoeffnet wurden. Der aktive Reiter bleibt, solange der Bereich offen
    ist; ein Wechsel zwischen Reitern veraendert nichts an den Daten.
    """

    def __init__(self, master: SectionContainer) -> None:
        """Erzeugt das Reiterwerkzeug und bettet die sechs Bereiche ein.

        Args:
            master: Bereichsrahmen mit Presenter des Hauptfensters.
        """
        super().__init__(master, corner_radius=0)
        self.master_app = master.master_app
        #: Die eingebetteten Bereiche in Reiterreihenfolge ( fuer ``_on_close``).
        self.panels: list[ctk.CTkFrame] = []
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.tabs = ctk.CTkTabview(self)
        self.tabs.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        for tab_name, panel_class in ADMIN_PANEL_CLASSES:
            tab = self.tabs.add(tab_name)
            tab.grid_columnconfigure(0, weight=1)
            tab.grid_rowconfigure(0, weight=1)
            panel = panel_class(master, parent=tab)
            panel.grid(row=0, column=0, sticky="nsew")
            self.panels.append(panel)

    def _on_close(self) -> None:
        """Baut die eingebetteten Bereiche ueber deren eigenen Schliesshaken ab.

        Ohne diese Weitergabe liefen zusaetzliche Worker (etwa die
        Anbieter-Pruefung des Einstellungen-Reiters) nach dem Schliessen
        gegen zerstoeserte Widgets; jeder Bereich regelt das selbst.
        """
        for panel in self.panels:
            on_close = getattr(panel, "_on_close", None)
            if on_close is not None:
                on_close()
