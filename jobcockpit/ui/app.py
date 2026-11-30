"""CustomTkinter-Oberfläche von JobCockpit (I05).

Die Widgets besitzen keine Fachlogik: sie sammeln Eingaben, rufen
Methoden von jobcockpit.ui.presenter.CockpitPresenter auf und zeigen
deren Ergebnisse an. Fehler werden als verständliche Dialogmeldungen
ohne Traceback gezeigt.

Neu gegenüber dem Prototyp (als klar bestätigte Aktionen):

- "Gespeicherte Stellenanzeige" (Reiter im Bereich "Importieren", T37):
  HTML/JSON-Datei von der Festplatte über die Ingestion-Pipeline, mit
  Nachfragen nach URL/Quelle und Sicherheitsabfrage vor dem Anlegen;
- "Bewerbungsordner erzeugen": atomarer Bewerbungsordner über den
  ApplicationPackService, mit ausdrücklicher Bestätigung;
- T07 (Phase 2): "Quellen & Crawl" (Quellenverwaltung plus Crawl-Lauf mit
  Fortschritt, Abbruch und Ergebnisliste inkl. Treffererklärung und
  "bereits beworben"-Markierung), "Suchprofile" (Profile und Filtertest)
  und der Excel-Import als Reiter "Excel-Tabelle" (Trockenlauf-Vorschau,
  dann getrennter Commit).
- T09 (Phase 3): Anmeldebildschirm (Profil wählen, Passwort, neues Profil
  mit Passwort-Wiederholung und Stärkeprüfung) über den GUI-freien
  ProfileService. Wichtig: Die Passwortsperre ist nur eine App-Sperre, die
  Dateien in profiles/ sind nicht verschlüsselt.
- T13 (Phase 3): "Mail-Rückmeldungen" (Gmail nur mit Lesezugriff). Der
  Dialog prüft das Postfach nur auf Klick, zeigt gefundene Rückmeldungen
  als Vorschlag mit Zuordnungsbegründung und ändert den Status erst nach
  ausdrücklicher Bestätigung (Verlaufsquelle 'gmail'). "Verwerfen" ändert
  nichts. Das Modul besitzt keine Funktion, die eine Antwort versendet.
- T14-T16 (Phase 3): "Kalender" (Termine, Fristen, Terminvorschläge aus
  Mails mit Übernahme erst nach Bestätigung, ICS-Export) und "Statistik"
  (Kennzahlen, Balken-/Liniendiagramm, Sankey-Fluss, SVG-Export) über den
  Presenter; die Startseite zeigt Top-Stellen, die nächsten 30 Tage
  Termine, die Bewerbungsübersicht und die Zahl offener Mail-Vorschläge.
  Der Kalender versendet nichts und bewerben kann er auch nicht.
- T21: Die Jobliste ist die Ansicht nach der Anmeldung. Der Sidebar-Knopf
  heißt 'Übersicht' und zeigt die Liste; jeder Statusfilter verdeckt vorher
  einen offenen Bereich und die Startseite, damit der Klick sichtbar wirkt.
  Die Startseite bleibt über den Knopf 'Startseite' in der Kopfzeile der
  Liste erreichbar; ihre Bewerbungsübersicht zählt über
  ``CockpitPresenter.overview_counts``.
- T25: Die ttk-Tabellen folgen dem Hell/Dunkel-Modus (ttk ignoriert die
  Windows-Stufe, deshalb setzen die JobCockpit-Stile Hintergrund, Schrift
  und Kopfzeile selbst). Listezeilen tragen die Statusfarbe aus
  ``jobcockpit.ui.formatting.status_color`` als Tag und rote Schrift bei
  dringender Frist (``deadline_is_urgent``). Farbige Statuschips über der
  Liste filtern per Klick wie die Sidebar. Die Startseite ist kein
  Deckblatt mehr, sondern ein normaler Bereich; Termine und Mail-Vorschläge
  stehen dauerhaft als Zähler in der Sidebar.
- T37: Die beiden Sidebar-Knöpfe "Lokale Datei importieren" und
  "Excel-Import" sind durch einen Knopf "Importieren" weiter unten in der
  Sidebar ersetzt. Er öffnet den Bereich "Importieren" mit drei Reitern:
  "Excel-Tabelle", "Gespeicherte Stellenanzeige" (HTML/JSON-Dateiimport)
  und "Quellenkatalog" (Katalogaktionen aus T36). Die eingebetteten
  Dialoge bleiben eigenständige Klassen und schließen den Bereich nach
  Abschluss wie bisher.
- T46: Der Reiter "Gespeicherte Stellenanzeige" schließt den Bereich nur nach
  einem erfolgreichen Import. Bei Duplikat oder Fachfehler bleibt der Bereich
  offen und die Meldung steht im Bereich; die Entscheidung trifft die
  gui-freie Funktion ``jobcockpit.ui.import_flow.decision_from_outcome``.
  Beim Übernehmen eines Terminvorschlags werden auch der bearbeitete Titel,
  der Ort und die Notiz des Nutzers gespeichert.

Seit T63 liegen die Dialoge in eigenen Modulen unter ``jobcockpit.ui``:
``job_detail_dialog``, ``mail_feedback_dialog``, ``login_window``,
``calendar_dialog`` und ``statistics_dialog``; dieses Modul haelt das
Hauptfenster, seinen Aufbau und die Anmeldung bereit und fuehrt die
Dialoge nur noch zusammen.

Das Modul importiert customtkinter auf Modulebene und ist daher nur mit
installierter Oberfläche (install_ui.bat) lauffähig; die Fachtests laufen
gegen den displayfreien Presenter, gegen dieses Modul nur ein Importtest.
"""
from __future__ import annotations

import logging
import sys
import tkinter as tk
import webbrowser
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable

import customtkinter as ctk

from jobcockpit.domain.models import JobStatus
from jobcockpit.domain.url_safety import can_open_job_url
from jobcockpit.feedback.gmail import GoogleGmailGateway
from jobcockpit.feedback.mail_llm_setup import build_profile_mail_classifier
from jobcockpit.profiles.service import ProfileService
from jobcockpit.ui.exceptions import UiSetupError
from jobcockpit.ui.formatting import (
    EMPTY,
    FALLBACK_STATUS_COLOR,
    deadline_is_urgent,
    format_date,
    format_deadline,
    format_match,
    status_color,
)
from jobcockpit.ui.import_flow import (
    FileImportDecision,
    ImportFlowKind,
    decision_from_error,
    decision_from_outcome,
)
from jobcockpit.ui.presenter import (
    CockpitPresenter,
)
from jobcockpit.ui.common import (
    BASE_DIR,  # noqa: F401 - Rueckexport, app.py stellte die Konstante bereit
    DEFAULT_DB_PATH,
    DEFAULT_PACK_ROOT,
    DEFAULT_PROFILES_ROOT,
    LOGGER,
    SectionContainer,
    _GUARDED_ERRORS,
    _USER_FACING_ERRORS,
    call_guarded,  # noqa: F401 - Rueckexport, app.py stellte den Helfer bereit
)

# Rueckexport (T61): Die Quellenklassen wohnen seit T61 in
# ``jobcockpit.ui.sources_dialog``; dieser Import haelt
# ``from jobcockpit.ui.app import SourcesCrawlDialog, ...`` unveraendert gueltig.
from jobcockpit.ui.sources_dialog import (
    SourceCatalogImportPanel,  # noqa: F401 - nur Rueckexport, seit T62 hier ungenutzt
    SourceEditDialog,  # noqa: F401 - nur Rueckexport, hier ungenutzt
    SourcesCrawlDialog,
)

# Rueckexport (T62): Suchprofile, Konten, Import, Aktivitaet, Kandidatenprofil
# und LLM-Einstellungen wohnen seit T62 in eigenen Modulen; dieser Import haelt
# ``from jobcockpit.ui.app import ...`` und die App-Referenzen unveraendert gueltig.
from jobcockpit.ui.activity_section import (
    ActivitySection,
    _format_activity_time,  # noqa: F401 - nur Rueckexport, hier ungenutzt
)
from jobcockpit.ui.admin_section import VerwaltungSection
from jobcockpit.ui.import_section import (
    ExcelImportDialog,  # noqa: F401 - nur Rueckexport, seit T62 hier ungenutzt
    ImportFileDialog,  # noqa: F401 - nur Rueckexport, seit T62 hier ungenutzt
    ImportSection,
)
from jobcockpit.ui.llm_settings_section import (
    LlmSettingsSection,
    LlmProviderEditDialog,  # noqa: F401 - nur Rueckexport, hier ungenutzt
)
from jobcockpit.ui.manual_entry_section import AddApplicationDialog
from jobcockpit.ui.profiles_section import (
    CandidateProfileDialog,
    ProfilesDialog,
    _format_registry_timestamp,  # noqa: F401 - nur Rueckexport, hier ungenutzt
)
from jobcockpit.ui.search_profiles_section import (
    SearchProfilesDialog,
    SearchProfileEditDialog,  # noqa: F401 - nur Rueckexport, hier ungenutzt
)

# Rückexport (T63): Stellendetail, Mail-Rückmeldungen, Anmeldung, Kalender und
# Statistik wohnen seit T63 in eigenen Modulen; dieser Import hält
# ``from jobcockpit.ui.app import ...`` und die Referenzen des Hauptfensters
# unverändert gültig.
from jobcockpit.ui.calendar_dialog import (
    CalendarDialog,
    CalendarEventEditor,  # noqa: F401 - nur Rückexport, hier ungenutzt
)
from jobcockpit.ui.job_detail_dialog import (
    FormFieldsEditDialog,  # noqa: F401 - nur Rückexport, hier ungenutzt
    JobDetailDialog,
)
from jobcockpit.ui.login_window import LoginWindow
from jobcockpit.ui.mail_feedback_dialog import MailFeedbackDialog
from jobcockpit.ui.statistics_dialog import (
    SankeyWindow,  # noqa: F401 - nur Rückexport, hier ungenutzt
    StatisticsDialog,
)

# Rückexport (T63): Die Tcl-Helfer stellte app.py bis T63 selbst bereit; sie
# leben in ``jobcockpit.ui.common`` und bleiben hier unter dem alten Namen.
from jobcockpit.ui.common import (
    install_tcl_bgerror_filter,  # noqa: F401 - nur Rückexport, hier ungenutzt
    is_stale_tk_after_error,  # noqa: F401 - nur Rückexport, hier ungenutzt
)


#: Deutsch lesbare Labels der technischen Duplikatgruende (I03-Enumwerte)
#: stehen jetzt in ``jobcockpit.ui.import_flow`` (T46), weil die Meldung dort
#: gui-frei erzeugt und getestet wird.


def _system_prefers_dark() -> bool:
    """Fragt die Windows-Einstellung ab, ob Apps dunkel darstellen (T25).

    Returns:
        True bei AppsUseLightTheme=0; False bei Light, fehlendem Schlüssel
        oder Nicht-Windows-Systemen (winreg fehlt dort).
    """
    try:
        import winreg
    except ImportError:  # winreg existiert nur auf Windows
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return int(value) == 0
    except (OSError, ValueError):
        return False


def _effective_appearance_mode() -> str:
    """Löst die tatsächlich aktive Hell/Dunkel-Stufe auf (T25).

    ``ctk.get_appearance_mode()`` liefert bei "system" nur die Einstellung,
    nicht die erkannte Windows-Stufe. ttk-Tabellen und Statuschips brauchen
    aber die echte Stufe, weil ttk nicht mit customtkinter färbt.

    Returns:
        ``"Dark"`` oder ``"Light"``.
    """
    mode = ctk.get_appearance_mode()
    if mode == "Dark":
        return "Dark"
    if mode == "Light":
        return "Light"
    return "Dark" if _system_prefers_dark() else "Light"


class JobCockpitApp(ctk.CTk):
    """Hauptfenster: Sidebar, Bewerbungsliste, Details, Aktionen."""

    #: Spalten-IDs und Grundlabels der Listenkoepfe (T22, T23). Die ID ist
    #: gleichzeitig der Sortierschluessel des Praesentators.
    _LIST_HEADINGS: tuple[tuple[str, str], ...] = (
        ("company", "Firma"),
        ("title", "Stelle"),
        ("art", "Art"),
        ("location", "Ort"),
        ("status", "Status"),
        ("match", "Match"),
        ("deadline", "Frist"),
        ("discovered", "Gefunden"),
    )

    def __init__(self, db_path: Path = DEFAULT_DB_PATH,
                 pack_root: Path = DEFAULT_PACK_ROOT,
                 profile_name: str | None = None,
                 tokens_dir: Path | None = None,
                 profile_service: ProfileService | None = None,
                 settings_path: Path | None = None) -> None:
        """Baut das Fenster auf; bei Startproblemen erscheint ein Dialog.

        Args:
            db_path: Pfad zur V2-Datenbank (Standard: data/jobcockpit.db).
            pack_root: Zielwurzel für Bewerbungsordner.
            profile_name: Name des Bewerbungsprofils für die Startseite;
                None zeigt die Startseite ohne Profilgruß (Altstart).
            tokens_dir: Ordner des Profils mit den OAuth-Dateien (T16);
                nur wenn er existiert, wird der nur lesende Gmail-Zugang
                eingerichtet. ``GoogleGmailGateway`` verbindet sich erst
                bei einer ausdrücklichen Postfachprüfung in der UI.
            profile_service: Zugang zum Profilregister für die
                Kontenverwaltung; None blendet die Kontenliste aus.
            settings_path: ``settings.json`` des Profils (T38); nur wenn
                dort ein LLM-Anbieter beschrieben ist UND die
                Mail-Datenschutzfreigabe gesetzt ist, klassifiziert ein
                LLM mit - sonst gelten die lokalen Regeln.
        """
        super().__init__()

        self.title("JobCockpit")
        self.geometry("1500x820")
        self.minsize(1200, 700)
        self.profile_service = profile_service
        install_tcl_bgerror_filter(self)

        mail_gateway = (
            GoogleGmailGateway(tokens_dir) if tokens_dir is not None else None
        )
        mail_classifier, self.mail_llm_mode = (
            build_profile_mail_classifier(settings_path)
            if settings_path is not None
            else (None, "Klassifikation: lokale Regeln")
        )
        try:
            self.presenter = CockpitPresenter(
                db_path,
                pack_root=pack_root,
                mail_gateway=mail_gateway,
                mail_classifier=mail_classifier,
                gmail_token_dir=tokens_dir,
                settings_path=settings_path,
            )
        except UiSetupError as exc:
            message = exc.message
            if exc.details:
                message = f"{message}\n\n{exc.details}"
            messagebox.showerror("JobCockpit", message)
            self.destroy()
            return

        self.status_label_to_code = {
            status.label: status.code for status in self.presenter.statuses()
        }
        self.status_code_to_label = {
            status.code: status.label for status in self.presenter.statuses()
        }

        self.current_filter: str | None = None
        self.selected_application_id: int | None = None
        self.active_section: SectionContainer | None = None

        # T22: Such- und Sortierzustand der Bewerbungsliste.
        self.list_query: str = ""
        self.list_sort_key: str = "discovered"
        self.list_sort_descending: bool = True

        # T25: Startseite ist ein normaler Bereich (kein Deckblatt mehr);
        # die Labels existieren nur, solange der Bereich offen ist.
        self._start_page_open: bool = False
        self.start_top_list: ctk.CTkLabel | None = None
        self.start_dates_label: ctk.CTkLabel | None = None
        self.start_overview_label: ctk.CTkLabel | None = None
        self.start_mail_label: ctk.CTkLabel | None = None

        # T25: Hell/Dunkel-Beobachtung fuer ttk-Tabellen und Statuschips.
        self._appearance_mode: str = _effective_appearance_mode()
        self._appearance_watch_id: str | None = None

        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=3, minsize=560)
        self.grid_columnconfigure(2, weight=2, minsize=300)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()
        self._build_list()
        self._build_details()
        self._profile_name = profile_name

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.refresh_applications()
        # T21: Die Jobliste ist die Startansicht nach der Anmeldung; die
        # Startseite ist nur noch ein normaler Bereich auf Zuruf.
        self.hide_start_page()
        # T25: ttk faerbt nicht von selbst um; ein leichter Zyklus holt
        # Tabellen und Chips beim Systemwechsel auf dieselbe Stufe.
        self._appearance_watch_id = self.after(2000, self._watch_appearance_mode)

    @property
    def profile_name(self) -> str:
        """Name des angemeldeten Profils; leer beim Start ohne Anmeldung."""
        return self._profile_name or ""

    # ------------------------------------------------------------------
    # Aufbau
    # ------------------------------------------------------------------

    def _build_sidebar(self) -> None:
        """Linke Spalte: Hauptbereiche und Zähler (scrollbar, T31, T65).

        T65: Die Sidebar nennt nur noch die fünf Hauptbereiche plus den
        gesammelten Verwaltungsbereich. Die Statusfilter liegen ausschliesslich
        als Chips über der Liste, der Knopf "+ Stelle hinzufügen" gehört in die
        Kopfzeile der Liste; beides war hier doppelt vorhanden.
        """
        # CTkScrollableFrame, damit bei niedrigen Fenstern der unterste
        # Knopf und die Zähler nicht abgeschnitten werden.
        self.sidebar = ctk.CTkScrollableFrame(self, width=210, corner_radius=0)
        self.sidebar.grid(row=0, column=0, sticky="nsew")

        ctk.CTkLabel(
            self.sidebar,
            text="JobCockpit",
            font=ctk.CTkFont(size=24, weight="bold"),
        ).pack(padx=20, pady=(24, 16), anchor="w")

        ctk.CTkButton(
            self.sidebar,
            text="Übersicht",
            command=self.show_list_view,
        ).pack(fill="x", padx=16, pady=(0, 8))

        ctk.CTkButton(
            self.sidebar,
            text="Quellen & Crawl",
            command=self.open_sources_dialog,
        ).pack(fill="x", padx=16, pady=(0, 8))

        ctk.CTkButton(
            self.sidebar,
            text="Kalender",
            command=self.open_calendar_dialog,
        ).pack(fill="x", padx=16, pady=(0, 8))

        ctk.CTkButton(
            self.sidebar,
            text="Mail-Rückmeldungen",
            command=self.open_mail_feedback_dialog,
        ).pack(fill="x", padx=16, pady=(0, 8))

        ctk.CTkButton(
            self.sidebar,
            text="Statistik",
            command=self.open_statistics_dialog,
        ).pack(fill="x", padx=16, pady=(0, 8))

        # T65: Importieren, Suchprofile, Kandidatenprofil, Einstellungen,
        # Konten und Aktivität sind ein Bereich mit sechs Reitern.
        ctk.CTkButton(
            self.sidebar,
            text="Verwaltung",
            command=self.open_admin_section,
        ).pack(fill="x", padx=16, pady=(0, 20))

        # T25: Da die Startseite keine eigene Ebene mehr ist, bleiben ihre
        # wichtigsten Zahlen dauerhaft in der Sidebar stehen.
        self.sidebar_counters = ctk.CTkLabel(
            self.sidebar,
            text="",
            justify="left",
            anchor="w",
            font=ctk.CTkFont(size=12),
            text_color=("gray35", "gray65"),
        )
        self.sidebar_counters.pack(padx=20, pady=(14, 2), anchor="w")

    def _build_start_page_body(self, container: SectionContainer) -> ctk.CTkFrame:
        """Baut den Inhalt der Startseite als normaler Bereich (T25).

        Die Startseite ist keine eigene Ebene mehr über Liste und Details,
        sondern ein Bereich wie Kalender oder Statistik. Ihre vier Bereiche
        bleiben erhalten; Termine und Mail-Vorschläge stehen zusätzlich
        dauerhaft als Zähler in der Sidebar.

        Args:
            container: Bereichsrahmen mit Kopfzeile und Zurück-Knopf.

        Returns:
            Inhaltsrahmen mit den vier Bereichen.
        """
        body = ctk.CTkFrame(container, corner_radius=0)
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(1, weight=1)
        body.grid_rowconfigure(2, weight=1)

        ctk.CTkLabel(
            body,
            text=(
                f"Willkommen, {self.profile_name}"
                if self.profile_name
                else "JobCockpit Startseite"
            ),
            font=ctk.CTkFont(size=18, weight="bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=20, pady=(16, 6))

        self.start_top_list = self._start_section(
            body,
            1,
            0,
            "Top-Stellen (Fit-Klasse)",
            "Die besten Treffer aus dem Cockpit, sortiert nach Punktzahl.",
        )
        self.start_dates_label = self._start_section(
            body,
            1,
            1,
            "Nächste Termine",
            "Termine und Fristen aus dem Kalenderdialog; Vorschläge aus "
            "Mails erscheinen erst nach deiner Bestätigung als Termin.",
        )
        self.start_overview_label = self._start_section(
            body,
            2,
            0,
            "Bewerbungsübersicht",
            "Wie viele Bewerbungen in welchem Zustand sind.",
        )
        self.start_mail_label = self._start_section(
            body,
            2,
            1,
            "Zu prüfende Mail-Vorschläge",
            "Gmail-Rückmeldungen liegen im Dialog 'Mail-Rückmeldungen' "
            "immer zuerst als Vorschlag zur Kontrolle. Ohne dein Bestätigen "
            "ändert kein Status etwas, und es wird nichts versendet.",
        )
        return body

    def _start_section(
        self,
        parent: ctk.CTkFrame,
        row: int,
        column: int,
        title: str,
        intro: str,
    ) -> ctk.CTkLabel:
        """Rahmt einen Startseite-Bereich und gibt den Inhalts-Label zurück.

        Args:
            parent: Rahmen, in dem der Bereich liegt (Startseiten-Inhalt).
            row: Grid-Zeile des Bereichs auf der Startseite.
            column: Grid-Spalte des Bereichs auf der Startseite.
            title: Ueberschrift des Bereichs.
            intro: Einleitungssatz unter der Ueberschrift.

        Returns:
            Label, das der Inhalt des Bereichs füllt.
        """
        frame = ctk.CTkFrame(parent, corner_radius=8)
        frame.grid(row=row, column=column, sticky="nsew", padx=12, pady=12)
        ctk.CTkLabel(
            frame,
            text=title,
            font=ctk.CTkFont(size=14, weight="bold"),
        ).pack(anchor="w", padx=16, pady=(12, 2))
        ctk.CTkLabel(
            frame,
            text=intro,
            justify="left",
            wraplength=520,
            text_color=("gray35", "gray65"),
        ).pack(anchor="w", padx=16)
        content = ctk.CTkLabel(
            frame,
            text="",
            justify="left",
            anchor="w",
            wraplength=360,
        )
        content.pack(anchor="w", padx=16, pady=(6, 14), fill="x")
        return content

    def show_start_page(self) -> None:
        """Zeigt die Startseite als normalen Bereich (T25: keine Ebene mehr)."""
        self.open_section("Startseite", self._build_start_page_body)
        self._start_page_open = True
        self._refresh_start_page()

    def hide_start_page(self) -> None:
        """Schließt die Startseite, falls sie als Bereich offen ist (T25)."""
        if self._start_page_open:
            self.close_section()

    def show_list_view(self) -> None:
        """Zeigt die Jobliste als Hauptansicht (T21).

        Ein offener Bereich und die Startseite werden verdeckt, danach wird
        die Liste neu geladen. Der Sidebar-Knopf 'Übersicht' und jeder
        Statusfilter laufen über diese Methode, damit die Liste sichtbar
        bleibt und der Klick nie wirkungslos ist.
        """
        self.close_section()
        self.hide_start_page()
        self.refresh_applications()

    def _set_start_label(self, label: ctk.CTkLabel | None, text: str) -> None:
        """Setzt den Text eines Startseiten-Labels, falls es noch existiert.

        Die Labels existieren nur, während die Startseite als Bereich
        geöffnet ist; nach `close_section` sind sie zerstört und der
        Aufruf passiert bewusst nichts (T25).
        """
        if label is not None:
            label.configure(text=text)

    def _refresh_start_page(self) -> None:
        """Füllt alle vier Bereiche mit echten Zahlen und echten Terminen.

        Ohne offenen Startseiten-Bereich fehlen die Labels; dann passiert
        nichts, weil die Sidebar-Zähler dieselben Zahlen zeigen (T25).
        """
        if not self._start_page_open:
            return
        rows = self.presenter.list_applications()

        top = sorted(
            rows,
            key=lambda row: row.match_score if row.match_score is not None else -1,
            reverse=True,
        )[:5]
        if top:
            self._set_start_label(
                self.start_top_list,
                "\n".join(
                    f"{format_match(row.match_score):>5} | "
                    f"{row.company} | {row.title}"
                    for row in top
                ),
            )
        else:
            self._set_start_label(
                self.start_top_list,
                "Noch keine Bewerbungen im Cockpit. Importieren Sie eine "
                "Excel-Liste oder starten Sie einen Crawl.",
            )

        summary = self.presenter.overview_counts()
        total = summary[0][2] if summary else 0
        if total:
            lines = [f"{total} Bewerbungen im Cockpit"]
            for _code, label, count in summary[1:]:
                if count:
                    lines.append(f"  {count:>3} | {label}")
            self._set_start_label(
                self.start_overview_label, "\n".join(lines)
            )
        else:
            self._set_start_label(
                self.start_overview_label, "Noch keine Bewerbungen angelegt."
            )

        try:
            events = self.presenter.upcoming_events(days=30)
        except _USER_FACING_ERRORS as exc:
            self.show_error("Termine laden", exc)
            events = []
        if events:
            shown = events[:6]
            lines = [
                f"{event.start_local:%d.%m. %H:%M} | {event.title}"
                for event in shown
            ]
            if len(events) > len(shown):
                lines.append(f"  … und {len(events) - len(shown)} weitere")
            self._set_start_label(
                self.start_dates_label, "\n".join(lines)
            )
        else:
            self._set_start_label(
                self.start_dates_label,
                "Keine Termine in den nächsten 30 Tagen. Öffne den "
                "Kalender, um einen Termin anzulegen oder einen "
                "Mail-Vorschlag zu übernehmen.",
            )

        try:
            suggestions = self.presenter.mail_suggestions()
        except _USER_FACING_ERRORS as exc:
            self.show_error("Mail-Vorschläge laden", exc)
            suggestions = []
        if suggestions:
            self._set_start_label(
                self.start_mail_label,
                f"{len(suggestions)} Rückmeldung(en) warten auf deine "
                "Prüfung im Dialog 'Mail-Rückmeldungen'.",
            )
        else:
            self._set_start_label(
                self.start_mail_label,
                "Keine offenen Vorschläge. Der Dialog prüft das "
                "Postfach nur, wenn du ihn öffnest.",
            )

    def _build_list(self) -> None:
        """Mittlere Spalte: Bewerbungsliste mit Suche und Sortierung (T22).

        T65: Der Knopf "+ Stelle hinzufügen" sitzt in der Kopfzeile der Liste
        statt doppelt in der Sidebar, und die Tabelle bekommt den ganzen
        restlichen Höhenplatz -- vorher sammelte die Suchzeile die Höhe und
        liess eine leere Fläche zwischen Chips und Liste.
        """
        frame = ctk.CTkFrame(self, corner_radius=0)
        frame.grid(row=0, column=1, sticky="nsew", padx=(1, 1))
        frame.grid_rowconfigure(3, weight=1)
        frame.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(frame, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(18, 10))
        header.grid_columnconfigure(0, weight=1)

        self.list_title = ctk.CTkLabel(
            header,
            text="Bewerbungen",
            font=ctk.CTkFont(size=22, weight="bold"),
        )
        self.list_title.grid(row=0, column=0, sticky="w")

        # T65: Neue Stelle anlegen gehört zur Liste, nicht zur Navigation.
        ctk.CTkButton(
            header,
            text="+ Stelle hinzufügen",
            width=150,
            command=self.open_add_dialog,
        ).grid(row=0, column=1, sticky="e")

        ctk.CTkButton(
            header,
            text="↻ Aktualisieren",
            width=110,
            command=self.refresh_applications,
        ).grid(row=0, column=2, sticky="e", padx=(10, 0))

        # T21: Die Startseite ist nicht mehr die Ebene nach dem Login, bleibt
        # aber uber diesen Knopf erreichbar (Termine, Mail-Vorschlage).
        ctk.CTkButton(
            header,
            text="Startseite",
            width=100,
            command=self.show_start_page,
        ).grid(row=0, column=3, sticky="e", padx=(10, 0))

        # T25: Farbige Statuschips ueber der Suche; ein Klick setzt denselben
        # Filter wie der zugehoerige Sidebar-Knopf.
        self.chip_frame = ctk.CTkFrame(frame, fg_color="transparent")
        self.chip_frame.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 6))

        # T22: Suchfeld ueber der Tabelle; jeder Tastendruck filtert live.
        search_row = ctk.CTkFrame(frame, fg_color="transparent")
        search_row.grid(row=2, column=0, sticky="ew", padx=18, pady=(0, 8))
        search_row.grid_columnconfigure(0, weight=1)
        self.list_search = ctk.CTkEntry(
            search_row,
            placeholder_text="Suche in Firma, Stelle, Ort, Notizen",
        )
        self.list_search.grid(row=0, column=0, sticky="ew")
        self.list_search.bind("<KeyRelease>", self._on_search_key)

        # T55: Bestandspflege fuer Stellenarten, die der Crawl nicht
        # uebernimmt. Der Knopf steht neben der Suche, weil er die Liste
        # selbst aendert, und zeigt vor jeder Aenderung die Anzahl.
        self.job_type_cleanup_button = ctk.CTkButton(
            search_row,
            text="Unpassende Stellenarten aufraeumen",
            width=230,
            command=self.cleanup_job_types,
        )
        self.job_type_cleanup_button.grid(row=0, column=1, sticky="e", padx=(10, 0))

        tree_frame = ctk.CTkFrame(frame)
        tree_frame.grid(row=3, column=0, sticky="nsew", padx=18, pady=(0, 18))
        tree_frame.grid_rowconfigure(0, weight=1)
        tree_frame.grid_columnconfigure(0, weight=1)

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        columns = (
            "company",
            "title",
            "art",
            "location",
            "status",
            "match",
            "deadline",
            "discovered",
        )
        self.tree = ttk.Treeview(
            tree_frame,
            columns=columns,
            show="headings",
            style="JobCockpit.Treeview",
            selectmode="browse",
        )

        # T22: Ein Klick auf den Spaltenkopf sortiert, ein zweiter dreht die
        # Richtung; partial bindet die Spalten-ID schon beim Anlegen, damit der
        # Loop-Variablenwert nicht nachtraeglich geteilt wird.
        for column, label in self._LIST_HEADINGS:
            self.tree.heading(
                column,
                text=label,
                command=partial(self.toggle_sort, column),
            )

        # T23: Frist und Gefunden als eigene Spalten.
        # T55: 'Art' fuehrt nur bei nicht regulaeren Stellen einen Text
        # (Praktikum, Ausbildung, ...); die Mindestbreite bleibt klein.
        # T65: Firma, Stelle und Ort bekommen stretch, damit das vorhandene
        # Geld bei breiten Fenstern dorthin fliesst; "Gefunden" zeigt nur noch
        # das Datum (TT.MM.JJJJ) und ist entsprechend schmal. Status, Ort und
        # Match sind nachgemessen (Segoe UI 10): "Neu gefunden" braucht 96 px,
        # "Crailsheim, BW" 94 px, der Kopf "Match" 50 px. Die Summe der
        # Mindestbreiten liegt bei rund 610 px, damit die acht Spalten auch bei
        # 1280 px Fensterbreite und offenem Detailpanel ohne horizontalen
        # Scrollbalken passen.
        self.tree.column("company", width=100, minwidth=90, stretch=True)
        self.tree.column("title", width=130, minwidth=90, stretch=True)
        self.tree.column("art", width=80, minwidth=50, stretch=False)
        self.tree.column("location", width=95, minwidth=95, stretch=True)
        self.tree.column("status", width=100, minwidth=100, stretch=False)
        self.tree.column("match", width=52, minwidth=52, anchor="center",
                         stretch=False)
        self.tree.column("deadline", width=68, minwidth=60, stretch=False)
        self.tree.column("discovered", width=72, minwidth=72, stretch=False)

        scrollbar = ttk.Scrollbar(
            tree_frame, orient="vertical", command=self.tree.yview
        )
        self.tree.configure(yscrollcommand=scrollbar.set)

        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")

        self.tree.bind("<<TreeviewSelect>>", self.on_tree_select)
        self.tree.bind("<Double-1>", lambda _event: self.open_detail_dialog())

        # T25: Tabellenfarben passend zur aktuellen Hell/Dunkel-Stufe.
        self._apply_treeview_theme()

    def _apply_treeview_theme(self) -> None:
        """Färbt alle ttk-Tabellen passend zum Hell/Dunkel-Modus (T25).

        Das ttk-Thema "clam" ignoriert die Windows-Stufe und bleibt im
        Dunkelmodus weiß. Deshalb setzen die Stile Hintergrund, Schrift,
        Rand und Kopfzeile selbst: der Basis-Stil "Treeview" wirkt auf alle
        Tabellen (Quellen, Crawl, Excel, Konten), "JobCockpit.Treeview"
        zusätzlich auf Zeilenhöhe und Schrift der Bewerbungsliste. Jeder
        Statuscode bekommt einen Tag mit seiner Farbe aus
        ``formatting.status_color``; das Tag "urgent" färbt Zeilen mit
        dringender Frist rot.
        """
        dark = _effective_appearance_mode() == "Dark"
        background = "#2b2b2b" if dark else "#fbfbfb"
        foreground = "#e6e6e6" if dark else "#1a1a1a"
        heading_bg = "#3c3f41" if dark else "#dcdcdc"
        selected_bg = "#1f5c8b" if dark else "#cfe3f5"
        selected_fg = "#ffffff" if dark else "#1a1a1a"
        border = "#3c3f41" if dark else "#c8c8c8"

        style = ttk.Style()
        for style_name in ("Treeview", "JobCockpit.Treeview"):
            style.configure(
                style_name,
                background=background,
                fieldbackground=background,
                foreground=foreground,
                bordercolor=border,
                lightcolor=border,
                darkcolor=border,
            )
            style.map(
                style_name,
                background=[("selected", selected_bg)],
                foreground=[("selected", selected_fg)],
            )
        for heading_name in ("Treeview.Heading", "JobCockpit.Treeview.Heading"):
            style.configure(
                heading_name,
                background=heading_bg,
                foreground=foreground,
            )
        style.configure("JobCockpit.Treeview", rowheight=34,
                        font=("Segoe UI", 10))
        style.configure("JobCockpit.Treeview.Heading",
                        font=("Segoe UI", 10, "bold"))

        for code in self.status_code_to_label:
            light, dark_tint = status_color(code)
            self.tree.tag_configure(code, background=dark_tint if dark else light)
        self.tree.tag_configure(
            "urgent", foreground="#ff8080" if dark else "#b3261e"
        )

    def _build_details(self) -> None:
        """Rechte Spalte: Inhalt oben, alle Aktionen als fixe Gruppe unten.

        T65: Kopf (Stelle, Firma · Ort), das Label-Raster aus
        ``application_detail_rows`` (T24) sowie Zusammenfassung und Notizen
        liegen in einem scrollbaren Rahmen oben; darunter folgt eine einzige
        Aktionsgruppe mit Statusrahmen und den drei Aktionsknöpfen ohne Lücken
        dazwischen. Die Gruppe bleibt am unteren Rand stehen, der Inhalt
        scrollt, und bei niedrigen Fenstern wird kein Knopf mehr abgeschnitten.
        """
        self.details = ctk.CTkFrame(self, corner_radius=0)
        self.details.grid(row=0, column=2, sticky="nsew")
        self.details.grid_columnconfigure(0, weight=1)
        self.details.grid_rowconfigure(0, weight=1)
        self.details.grid_rowconfigure(1, weight=0)

        content = ctk.CTkScrollableFrame(self.details, corner_radius=0)
        content.grid(row=0, column=0, sticky="nsew")
        content.grid_columnconfigure(0, weight=1)

        self.detail_title = ctk.CTkLabel(
            content,
            text="Keine Bewerbung ausgewählt",
            font=ctk.CTkFont(size=20, weight="bold"),
            anchor="w",
            justify="left",
            wraplength=220,
        )
        self.detail_title.grid(row=0, column=0, padx=24, pady=(24, 4), sticky="ew")

        self.detail_company = ctk.CTkLabel(
            content,
            text="",
            font=ctk.CTkFont(size=16),
            anchor="w",
        )
        self.detail_company.grid(row=1, column=0, padx=24, pady=(0, 12), sticky="ew")

        # height=0: ein leerer CTkFrame ware sonst 200 px hoch und wirde im
        # Detailpanel eine grosse Lücke zwischen Kopf und Zusammenfassung lassen.
        self.detail_grid = ctk.CTkFrame(content, fg_color="transparent", height=0)
        self.detail_grid.grid(row=2, column=0, padx=24, pady=(0, 12), sticky="ew")
        self.detail_grid.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            content, text="Zusammenfassung", anchor="w",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=3, column=0, padx=24, pady=(0, 2), sticky="ew")
        self.detail_summary = ctk.CTkTextbox(content, height=100, wrap="word")
        self.detail_summary.grid(row=4, column=0, padx=24, pady=(0, 10), sticky="ew")
        self.detail_summary.configure(state="disabled")

        ctk.CTkLabel(
            content, text="Notizen", anchor="w",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=5, column=0, padx=24, pady=(0, 2), sticky="ew")
        self.detail_notes = ctk.CTkTextbox(content, height=60, wrap="word")
        self.detail_notes.grid(row=6, column=0, padx=24, pady=(0, 12), sticky="ew")
        self.detail_notes.configure(state="disabled")

        actions = ctk.CTkFrame(self.details, corner_radius=0)
        actions.grid(row=1, column=0, sticky="ew")
        actions.grid_columnconfigure(0, weight=1)

        status_frame = ctk.CTkFrame(actions)
        status_frame.grid(row=0, column=0, padx=24, pady=(12, 10), sticky="ew")
        status_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(status_frame, text="Status").grid(
            row=0, column=0, padx=12, pady=(10, 4), sticky="w"
        )
        status_labels = list(self.status_label_to_code)
        self.status_menu = ctk.CTkOptionMenu(
            status_frame,
            values=status_labels,
        )
        self.status_menu.grid(row=1, column=0, padx=12, pady=(0, 8), sticky="ew")

        ctk.CTkButton(
            status_frame,
            text="Status speichern",
            command=self.save_status,
        ).grid(row=2, column=0, padx=12, pady=(0, 12), sticky="ew")

        self.open_button = ctk.CTkButton(
            actions,
            text="Job öffnen",
            command=self.open_job_url,
            state="disabled",
        )
        self.open_button.grid(row=1, column=0, padx=24, pady=(0, 2), sticky="ew")

        # T44: Zeigt, warum "Job öffnen" deaktiviert ist. Ohne diesen Text
        # wirkt ein inaktiver Knopf wie ein Defekt.
        self.open_hint = ctk.CTkLabel(
            actions,
            text="",
            anchor="w",
            justify="left",
            text_color=("gray35", "gray65"),
            font=ctk.CTkFont(size=12),
        )
        self.open_hint.grid(row=2, column=0, padx=24, pady=(0, 6), sticky="ew")

        self.pack_button = ctk.CTkButton(
            actions,
            text="Bewerbungsordner erzeugen",
            command=self.create_pack,
            state="disabled",
        )
        self.pack_button.grid(row=3, column=0, padx=24, pady=(0, 8), sticky="ew")

        self.detail_button = ctk.CTkButton(
            actions,
            text="Stellendetail & Bewerben",
            command=self.open_detail_dialog,
            state="disabled",
        )
        self.detail_button.grid(row=4, column=0, padx=24, pady=(0, 16), sticky="ew")

    # ------------------------------------------------------------------
    # Liste und Details
    # ------------------------------------------------------------------

    def set_filter(self, status_code: str | None) -> None:
        """Setzt den Statusfilter und zeigt die aktualisierte Liste.

        Ein offener Bereich und die Startseite werden vorher verdeckt,
        damit der Filterklick nie wirkungslos bleibt (T21).
        """
        self.close_section()
        self.hide_start_page()
        self.current_filter = status_code
        self.refresh_applications()

    def _on_search_key(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        """Liest das Suchfeld und lädt die Liste sofort neu (T22)."""
        self.list_query = self.list_search.get()
        self.refresh_applications()

    def toggle_sort(self, sort_key: str) -> None:
        """Sortiert die Liste nach Spalte; zweiter Klick dreht die Richtung.

        Args:
            sort_key: Spalten-ID, die zugleich Sortierschlüssel des
                Präsentators ist. Erster Klick auf eine Spalte sortiert
                aufsteigend, jeder weitere Klick kehrt die Reihenfolge um.
        """
        if sort_key == self.list_sort_key:
            self.list_sort_descending = not self.list_sort_descending
        else:
            self.list_sort_key = sort_key
            self.list_sort_descending = False
        self.refresh_applications()

    def _update_sort_indicators(self) -> None:
        """Markiert die aktive Sortierspalte mit einem Pfeil im Kopf (T22).

        Die Kopftexte werden aus ``_LIST_HEADINGS`` neu gesetzt, damit sich
        Pfeile nie aufaddieren; die Command-Funktion bleibt erhalten, weil
        ``tree.heading`` nur die übergebenen Optionen ändert.
        """
        for column, label in self._LIST_HEADINGS:
            arrow = ""
            if column == self.list_sort_key:
                arrow = " ▼" if self.list_sort_descending else " ▲"
            self.tree.heading(column, text=f"{label}{arrow}")

    def refresh_applications(self, select_id: int | None = None) -> None:
        """Lädt Bewerbungsliste mit Suche und Sortierung neu (T22).

        T25 färbt jeder Durchlauf zusätzlich die Tabellen (fängt einen
        Hell/Dunkel-Wechsel seit dem letzten Aufbau auf), setzt die
        Status-Tags und das rote "urgent"-Tag je Zeile und erneuert die
        Statuschips sowie die Sidebar-Zähler. Die Frist-Spalte nutzt
        dieselbe Fallback-Funktion wie das Stellendetail: Bewerbungsfrist,
        sonst extrahierte Detailfrist, sonst Gestrich (T44, T60).
        """
        self._apply_treeview_theme()
        for item in self.tree.get_children():
            self.tree.delete(item)

        try:
            rows = self.presenter.list_applications(
                self.current_filter,
                self.list_query,
                self.list_sort_key,
                self.list_sort_descending,
            )
        except _USER_FACING_ERRORS as exc:
            self.show_error("Liste aktualisieren", exc)
            rows = []
        self._update_sort_indicators()

        now = datetime.now(timezone.utc)
        for view in rows:
            tags: list[str] = []
            if view.status_code in self.status_code_to_label:
                tags.append(view.status_code)
            if deadline_is_urgent(view.deadline, now):
                tags.append("urgent")
            self.tree.insert(
                "",
                "end",
                iid=str(view.id),
                values=(
                    view.company,
                    view.title,
                    view.job_type or "",
                    view.location or "",
                    view.status_label,
                    format_match(view.match_score),
                    format_deadline(
                        view.deadline, view.detail_deadline, empty=EMPTY
                    ),
                    format_date(view.discovered_at),
                ),
                tags=tuple(tags),
            )

        filter_name = (
            "Alle"
            if self.current_filter is None
            else self.status_code_to_label.get(self.current_filter,
                                               self.current_filter)
        )
        self.list_title.configure(text=f"Bewerbungen · {filter_name} ({len(rows)})")

        if select_id is not None and self.tree.exists(str(select_id)):
            self.tree.selection_set(str(select_id))
            self.tree.focus(str(select_id))
            self.tree.see(str(select_id))
            self.show_application(select_id)
        elif self.selected_application_id and self.tree.exists(
            str(self.selected_application_id)
        ):
            self.tree.selection_set(str(self.selected_application_id))
        else:
            self.clear_details()

        self._refresh_status_chips()
        self._refresh_sidebar_counters()

    def cleanup_job_types(self) -> None:
        """Setzt unpassende Stellenarten des Bestands auf 'Kein Interesse' (T55).

        Der Nutzer sieht zuerst die Anzahl je Stellenart; geschrieben wird
        erst nach seiner Bestaetigung. Betroffen sind ausschliesslich Stellen
        mit Status 'Neu gefunden' -- kein anderer Status wird angefasst.

        Raises:
            Keine: Presenter-Fehler werden als Dialog gemeldet.
        """
        try:
            counts = self.presenter.job_type_cleanup_counts()
        except _USER_FACING_ERRORS as exc:
            self.show_error("Stellenarten pruefen", exc)
            return
        if not counts:
            messagebox.showinfo(
                "Unpassende Stellenarten",
                (
                    "Keine Stelle mit Status 'Neu gefunden' hat eine "
                    "Stellenart, die du nicht uebernimmt.\n\n"
                    "Aendern laesst sich die Auswahl in 'Quellen & Crawl'."
                ),
                parent=self.winfo_toplevel(),
            )
            return
        total = sum(item.count for item in counts)
        breakdown = "\n".join(
            f"  {item.label}: {item.count}" for item in counts
        )
        if not messagebox.askyesno(
            "Unpassende Stellenarten aufraeumen",
            (
                f"{total} Stelle(n) mit Status 'Neu gefunden' haben eine "
                "Stellenart, die du nicht uebernimmt:\n\n"
                f"{breakdown}\n\n"
                "Diese Stellen werden auf 'Kein Interesse' gesetzt und "
                "bekommen die Notiz 'Stellenart: ...'. Jede andere Stelle "
                "und jeder andere Status bleibt unveraendert."
            ),
            parent=self.winfo_toplevel(),
        ):
            return
        try:
            done = self.presenter.cleanup_job_types()
        except _USER_FACING_ERRORS as exc:
            self.show_error("Stellenarten aufraeumen", exc)
            self.refresh_applications()
            return
        self.refresh_applications()
        changed = sum(item.count for item in done)
        messagebox.showinfo(
            "Unpassende Stellenarten aufraeumen",
            (
                f"{changed} Stelle(n) stehen jetzt auf 'Kein Interesse'."
                if changed
                else "Es wurde keine Stelle umgestellt."
            ),
            parent=self.winfo_toplevel(),
        )

    def _refresh_status_chips(self) -> None:
        """Baut die farbigen Statuschips über der Liste neu (T25).

        Gezeigt werden "Alle" und jeder Status mit mindestens einer
        Bewerbung; ein Klick setzt denselben Filter wie der Sidebar-Knopf.
        Chipfarbe ist die Statusfarbe der aktuellen Hell/Dunkel-Stufe,
        unbekannte Codes nutzen die Rückfallfarbe.
        """
        for child in self.chip_frame.winfo_children():
            child.destroy()
        try:
            summary = self.presenter.overview_counts()
        except _USER_FACING_ERRORS:
            return
        dark = _effective_appearance_mode() == "Dark"
        text_color = "#e6e6e6" if dark else "#1a1a1a"
        column = 0
        row = 0
        for code, label, count in summary:
            if code != "Alle" and count == 0:
                continue
            light, dark_tint = (
                FALLBACK_STATUS_COLOR if code == "Alle" else status_color(code)
            )
            ctk.CTkButton(
                self.chip_frame,
                text=f"{label} {count}",
                width=86,
                height=26,
                corner_radius=13,
                font=ctk.CTkFont(size=12),
                fg_color=dark_tint if dark else light,
                text_color=text_color,
                hover=False,
                command=(
                    lambda code=code: self.set_filter(
                        None if code == "Alle" else code
                    )
                ),
            ).grid(row=row, column=column, padx=(0, 6), pady=3)
            column += 1
            if column >= 5:
                column = 0
                row += 1

    def _refresh_sidebar_counters(self) -> None:
        """Zeigt Termine und Mail-Vorschläge als Zähler in der Sidebar (T25).

        Die Startseite ist keine eigene Ebene mehr, damit bleiben ihre
        wichtigsten Zahlen trotzdem dauerhaft sichtbar. Ein Ladefehler
        zeigt ein Gestrich statt eine erfundene Null.
        """
        events_text = "—"
        try:
            events_text = str(len(self.presenter.upcoming_events(days=30)))
        except _USER_FACING_ERRORS:
            pass  # Zahl bleibt "—"; der Kalenderdialog meldet den Fehler erneut
        mail_text = "—"
        try:
            mail_text = str(len(self.presenter.mail_suggestions()))
        except _USER_FACING_ERRORS:
            pass  # Zahl bleibt "—"; der Mail-Dialog meldet den Fehler erneut
        self.sidebar_counters.configure(
            text=f"Termine (30 Tage): {events_text}\nMail-Vorschläge: {mail_text}"
        )

    def _watch_appearance_mode(self) -> None:
        """Prüft alle zwei Sekunden auf einen Hell/Dunkel-Wechsel (T25).

        customtkinter färbt seine eigenen Widgets selbst; die ttk-Tabellen
        und Statuschips hängen an diesem Zyklus, damit sie nach einem
        Systemwechsel dieselben Farben wie der Rest zeigen.
        """
        mode = _effective_appearance_mode()
        if mode != self._appearance_mode:
            self._appearance_mode = mode
            self._apply_treeview_theme()
            self._refresh_status_chips()
        self._appearance_watch_id = self.after(2000, self._watch_appearance_mode)

    def on_tree_select(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        """Zeigt die Details zur ausgewählten Liste."""
        selection = self.tree.selection()
        if not selection:
            return
        application_id = int(selection[0])
        self.show_application(application_id)

    def show_application(self, application_id: int) -> None:
        """Füllt das strukturierte Detailpanel aus dem Presenter (T24)."""
        view = self.presenter.application(application_id)
        if view is None:
            self.clear_details()
            return

        self.selected_application_id = view.id
        self.detail_title.configure(text=view.title)
        self.detail_company.configure(
            text=f"{view.company}" + (f" · {view.location}" if view.location else "")
        )

        rows = self.presenter.application_detail_rows(view.id)
        self._fill_detail_grid(rows or [])

        self._set_textbox(
            self.detail_summary,
            view.job_summary or "Noch keine Zusammenfassung vorhanden.",
        )
        self._set_textbox(self.detail_notes, view.notes or "—")

        self.status_menu.set(view.status_label)
        self._set_open_job_button_state(view.url)
        self.pack_button.configure(state="normal")
        self.detail_button.configure(state="normal")

    def _set_open_job_button_state(self, url: str | None) -> None:
        """Aktiviert "Job öffnen" nur für sicher öffnbare Web-Adressen (T44).

        Vorher war der Knopf bei jedem gespeicherten Text aktiv, auch bei
        ``file:``- oder ``javascript:``-Adressen; der Klick blieb ohne Wirkung,
        weil der Presenter solche URLs verwirft. Jetzt entscheidet dieselbe
        reine Funktion wie im Presenter, und ein Hinweistext erklärt, warum der
        Knopf inaktiv ist.

        Args:
            url: Anzeige-URL der gewählten Bewerbung oder leer.
        """
        if can_open_job_url(url):
            self.open_button.configure(state="normal")
            self.open_hint.configure(text="")
        else:
            self.open_button.configure(state="disabled")
            self.open_hint.configure(
                text=(
                    "Keine sichere Web-Adresse (http/https) hinterlegt – "
                    "diese Stelle kann nicht geöffnet werden."
                )
            )

    def _fill_detail_grid(self, rows: list[tuple[str, str]]) -> None:
        """Baut das zweispaltige Label-Raster des Detailpanels neu auf (T24).

        Args:
            rows: Paare ``(Label, Wert)`` aus
                ``CockpitPresenter.application_detail_rows``; eine leere
                Liste leert das Raster.
        """
        for child in self.detail_grid.winfo_children():
            child.destroy()
        for index, (label, value) in enumerate(rows):
            ctk.CTkLabel(
                self.detail_grid,
                text=label,
                anchor="w",
                font=ctk.CTkFont(size=13, weight="bold"),
            ).grid(row=index, column=0, padx=(0, 12), pady=2, sticky="w")
            ctk.CTkLabel(
                self.detail_grid,
                text=value,
                anchor="w",
                justify="left",
            ).grid(row=index, column=1, pady=2, sticky="ew")

    @staticmethod
    def _set_textbox(box: ctk.CTkTextbox, text: str) -> None:
        """Ersetzt den Inhalt einer als gelesen markierten Textbox (T24)."""
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.configure(state="disabled")

    def clear_details(self) -> None:
        """Leert den Detailbereich."""
        self.selected_application_id = None
        self.detail_title.configure(text="Keine Bewerbung ausgewählt")
        self.detail_company.configure(text="")
        self._fill_detail_grid([])
        self._set_textbox(self.detail_summary, "")
        self._set_textbox(self.detail_notes, "")
        self.open_button.configure(state="disabled")
        self.open_hint.configure(text="")
        self.pack_button.configure(state="disabled")
        self.detail_button.configure(state="disabled")

    # ------------------------------------------------------------------
    # Aktionen (alle fachlich im Presenter)
    # ------------------------------------------------------------------

    def save_status(self) -> None:
        """Speichert die Statusauswahl, bei 'beworben' nur nach Bestätigung.

        Der Wechsel auf 'beworben' ist eine Aussage des Nutzers, dass er die
        Bewerbung selbst versendet hat. JobCockpit versendet nichts, deshalb
        fragt die Oberfläche vor diesem Status ausdrücklich nach; ohne
        Bestätigung bleibt der bisherige Status unverändert.
        """
        if self.selected_application_id is None:
            return

        label = self.status_menu.get()
        code = self.status_label_to_code.get(label)
        if not code:
            return

        if code == JobStatus.APPLIED.value:
            confirmed = messagebox.askyesno(
                "Bewerbung bestätigen",
                "Nur bestätigen, wenn du die Bewerbung selbst versendet hast.\n\n"
                "JobCockpit versendet nichts und füllt keine Formulare aus.",
                parent=self.winfo_toplevel(),
                icon="warning",
            )
            if not confirmed:
                self.refresh_applications(select_id=self.selected_application_id)
                return
            try:
                self.presenter.confirm_submission(
                    self.selected_application_id, True
                )
            except _USER_FACING_ERRORS as exc:
                self.show_error("Status speichern", exc)
                return
        else:
            try:
                self.presenter.set_status(self.selected_application_id, code)
            except _USER_FACING_ERRORS as exc:
                self.show_error("Status speichern", exc)
                return

        self.refresh_applications(select_id=self.selected_application_id)

    def open_section(
        self,
        title: str,
        build: Callable[[SectionContainer], ctk.CTkFrame],
    ) -> None:
        """Zeigt einen Bereich im Hauptfenster statt eines Zusatzfensters.

        Liste, Detailbereich und die als Bereich gezeigte Startseite werden
        verdeckt; der Bereich erhält eine Kopfzeile mit Titel und
        Zurück-Knopf. Es ist immer nur ein Bereich geöffnet, ein
        vorheriger wird vorher geschlossen. Schlägt der Aufbau fehl (T45),
        verschwindet der halbfertige Rahmen wieder und die Ursache erscheint
        als Fehlerdialog; es bleibt kein nicht schließbares Overlay zurück.

        Args:
            title: Ueberschrift des Bereichs.
            build: Fabrik, die den Inhaltsrahmen in den Bereichsrahmen baut.
        """
        self.close_section()
        container = SectionContainer(self, title)
        container.grid(row=0, column=1, columnspan=2, sticky="nsew")
        try:
            container.section_body = build(container)
            container.section_body.grid(row=1, column=0, sticky="nsew")
            self.active_section = container
        except _GUARDED_ERRORS as exc:
            LOGGER.warning("Bereich '%s' nicht aufgebaut: %s", title, exc)
            self._discard_failed_section(container)
            self.show_error(f"Bereich '{title}' öffnen", exc)
        except Exception as exc:  # Grenzadapter (T45): kein Overlay, kein Traceback
            LOGGER.exception("Unerwarteter Fehler im Bereich '%s'", title)
            self._discard_failed_section(container)
            self.show_error(f"Bereich '{title}' öffnen", exc)

    def _discard_failed_section(self, container: SectionContainer) -> None:
        """Baut einen Bereich ab, dessen Aufbau fehlgeschlagen ist (T45).

        Ohne diesen Abbau bliebe ein halbfertiger Rahmen über der Liste liegen
        und ließe sich nicht mehr schließen, weil ``active_section`` nie gesetzt
        wurde.

        Args:
            container: Bereichsrahmen, der nicht vollständig nutzbar ist.
        """
        self.active_section = None
        try:
            container.destroy()
        except tk.TclError:  # Der Rahmen ist bereits weg (vom Aufbau selbst).
            pass

    def close_section(self) -> None:
        """Schließt den offenen Bereich; Bereiche mit ``_on_close`` regeln selbst.

        Ein laufender Crawl oder ein offener Mail-Lauf braucht den Hinweis
        ``_closed`` des Bereichs, damit späte Worker-Rückmeldungen keine
        zerstörten Widgets mehr anfassen. Deshalb wird der Inhalt zuerst
        über seinen eigenen Schließhaken abgebaut, dann der Rahmen.
        """
        self._start_page_open = False
        if self.active_section is None:
            return
        container = self.active_section
        self.active_section = None
        body = container.section_body
        if body is not None:
            on_close = getattr(body, "_on_close", None)
            if on_close is not None:
                on_close()
        container.destroy()

    def open_detail_dialog(self) -> None:
        """Zeigt das Stellendetail mit Fit, Lücken und Bewerben-Knopf."""
        if self.selected_application_id is None:
            return
        application_id = self.selected_application_id
        self.open_section(
            "Stellendetail",
            lambda container: JobDetailDialog(container, application_id),
        )

    def open_job_url(self) -> None:
        """Öffnet die hinterlegte URL im lokalen Browser (keine Netzabfrage
        des Programms selbst).

        T44: Fehlt eine sichere Web-Adresse, sagt der Dialog es offen, statt
        stillschweigend nichts zu tun. Der Presenter liefert für unsichere
        Adressen grundsätzlich None, deshalb landet hier nie ``file:`` oder
        ``javascript:`` bei ``webbrowser.open``.
        """
        if self.selected_application_id is None:
            return
        try:
            url = self.presenter.job_url(self.selected_application_id)
        except _USER_FACING_ERRORS as exc:
            self.show_error("Job öffnen", exc)
            return
        if url is None:
            self._set_open_job_button_state(None)
            messagebox.showinfo(
                "Job öffnen",
                "Für diese Stelle ist keine sichere Web-Adresse (http/https) "
                "gespeichert. Der Link lässt sich deshalb nicht öffnen.",
                parent=self.winfo_toplevel(),
            )
            return
        webbrowser.open(url)

    def create_pack(self) -> None:
        """Erzeugt nach Bestätigung den Bewerbungsordner."""
        if self.selected_application_id is None:
            return
        view = self.presenter.application(self.selected_application_id)
        if view is None:
            self.clear_details()
            return

        confirmed = messagebox.askyesno(
            "Bewerbungsordner erzeugen",
            f"Bewerbungsordner für '{view.title}' ({view.company}) erzeugen?\n\n"
            f"Ziel: {self.presenter.pack_root}\n"
            "Ein bestehender Ordner wird nie überschrieben; es entsteht "
            "ein neuer Ordner mit Suffix.",
            parent=self.winfo_toplevel(),
        )
        if not confirmed:
            return

        try:
            outcome = self.presenter.create_application_pack(view.id)
        except _USER_FACING_ERRORS as exc:
            self.show_error("Bewerbungsordner erzeugen", exc)
            return

        notes = ""
        if outcome.warnings:
            notes = "\n\nHinweise:\n- " + "\n- ".join(outcome.warnings)
        messagebox.showinfo(
            "Bewerbungsordner",
            f"Ordner erzeugt:\n{outcome.pack_dir}\n\n"
            f"Dateien: {len(outcome.files)}{notes}",
            parent=self.winfo_toplevel(),
        )

    def open_add_dialog(self) -> None:
        """Zeigt den manuellen Erfassungsbereich im Hauptfenster."""
        self.open_section("Stelle hinzufügen", AddApplicationDialog)

    def open_admin_section(self) -> None:
        """Zeigt den gesammelten Verwaltungsbereich mit sechs Reitern (T65).

        Er ersetzt die sechs bisherigen Sidebar-Knoepfe Importieren,
        Suchprofile, Kandidatenprofil, Einstellungen, Konten und Aktivitaet;
        die Bereichsklassen bleiben unveraendert erhalten und liegen jetzt
        in Reitern.
        """
        self.open_section("Verwaltung", VerwaltungSection)

    def open_import_section(self) -> None:
        """Zeigt den Bereich 'Importieren' mit den drei Reitern (T37).

        Er ersetzt die beiden fruheren Sidebar-Knoepfe fuer den lokalen
        Dateiimport und den Excel-Import; beide Dialoge bleiben als
        eigenstaendige Klassen erhalten und liegen jetzt in Reitern.
        """
        self.open_section("Importieren", ImportSection)

    def open_sources_dialog(self) -> None:
        """Zeigt den Phase-2-Bereich für Quellen und Crawl-Lauf (T07)."""
        self.open_section("Quellen und Crawl", SourcesCrawlDialog)

    def open_profiles_dialog(self) -> None:
        """Zeigt den Phase-2-Bereich für Suchprofile und Filtertest (T07)."""
        self.open_section("Suchprofile und Filtertest", SearchProfilesDialog)

    def open_accounts_dialog(self) -> None:
        """Zeigt die Kontenübersicht mit Löschmöglichkeit."""
        self.open_section("Konten", ProfilesDialog)

    def open_settings_section(self) -> None:
        """Zeigt den Bereich 'Einstellungen' mit LLM-Anbietern und Aufgaben (T56)."""
        self.open_section("Einstellungen", LlmSettingsSection)

    def open_candidate_profile_dialog(self) -> None:
        """Zeigt den Phase-2-Editor für das lokale Kandidatenprofil (T08)."""
        self.open_section("Kandidatenprofil", CandidateProfileDialog)

    def open_mail_feedback_dialog(self) -> None:
        """Zeigt den Phase-3-Bereich für Gmail-Rückmeldungen (T13)."""
        self.open_section(
            "Mail-Rückmeldungen (Gmail, nur lesen)", MailFeedbackDialog
        )

    def open_calendar_dialog(self) -> None:
        """Zeigt den Kalenderbereich mit Terminen und Vorschlägen (T14)."""
        self.open_section("Kalender - Termine und Fristen", CalendarDialog)

    def open_statistics_dialog(self) -> None:
        """Zeigt den Statistikbereich inkl. Sankey-Fluss (T15)."""
        self.open_section("Statistik - Bewerbungsübersicht", StatisticsDialog)

    def open_activity_section(self) -> None:
        """Zeigt das Aktivitäts-Log: wann im Cockpit etwas passiert ist."""
        self.open_section("Aktivität", ActivitySection)

    def run_file_import(
        self, path: Path, url: str, provider: str
    ) -> FileImportDecision:
        """Führt den bestätigten Dateiimport aus und meldet das Ergebnis.

        T46: Der Aufruf entscheidet nicht selbst über das Schliessen des
        Importbereichs, sondern liefert die Entscheidung an den Dialog
        zurück. Nur ein erfolgreicher Import darf den Bereich schliessen;
        bei Duplikat oder Fehler bleibt er offen und zeigt die Meldung.

        Args:
            path: lokal gespeicherte Datei (.html, .htm oder .json).
            url: Herkunft-URL der gespeicherten Seite oder leer.
            provider: Quelle/Anbieter für die Provenienz.

        Returns:
            ``FileImportDecision`` mit Meldung und Schließ-Erlaubnis.
        """
        try:
            outcome = self.presenter.import_local_file(path, url, provider)
        except _USER_FACING_ERRORS as exc:
            decision = decision_from_error(exc)
        else:
            decision = decision_from_outcome(outcome)

        if decision.kind is ImportFlowKind.SUCCESS:
            messagebox.showinfo(
                "Dateiimport", decision.message, parent=self.winfo_toplevel()
            )
            if decision.application_id is not None:
                self.refresh_applications(select_id=decision.application_id)
        return decision

    # ------------------------------------------------------------------
    # Fehlerbehandlung und Abschluss
    # ------------------------------------------------------------------

    def show_error(self, action: str, exc: Exception) -> None:
        """Zeigt einen Fehler als verständlichen Dialog, ohne Traceback."""
        message = str(exc)
        details = getattr(exc, "details", None)
        if details:
            message = f"{message}\n\n{details}"
        messagebox.showerror("JobCockpit", f"{action}: {message}")

    def _on_close(self) -> None:
        """Schließt Presenter-Ressourcen und das Fenster."""
        if self._appearance_watch_id is not None:
            self.after_cancel(self._appearance_watch_id)
            self._appearance_watch_id = None
        try:
            self.presenter.close()
        except Exception:  # ein geschlossener Connection-Handle ist harmlos
            pass
        self.destroy()


def main(db_path: Path = DEFAULT_DB_PATH,
         pack_root: Path = DEFAULT_PACK_ROOT,
         profiles_root: Path = DEFAULT_PROFILES_ROOT) -> int:
    """Startet JobCockpit mit Anmeldung und danach dem Cockpit-Fenster.

    Args:
        db_path: Pfad der Alt-Datenbank; dient nur als Kopie-Quelle für den
            Altbestand und wird vom Programm nie verändert.
        pack_root: Zielwurzel für Bewerbungsordner des Altbestands (gleiche
            Rolle wie ``db_path``).
        profiles_root: Stammordner der Bewerbungsprofile (``profiles/``).

    Returns:
        0, wenn ohne Profil abgebrochen wurde oder das Cockpit normal
        geschlossen wird.

    Side effects:
        T45: Ab hier werden Warnungen und protokollierte UI-Fehler auf der
        Konsole sichtbar, damit ein abgefangener Fehler nachvollziehbar bleibt.
    """
    service = ProfileService(profiles_root, legacy_db_path=db_path)
    logging.basicConfig(
        level=logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        session = LoginWindow(service).run()
    finally:
        service.close()
    if session is None:
        return 0

    account_service = ProfileService(profiles_root, legacy_db_path=db_path)
    try:
        app = JobCockpitApp(
            db_path=session.workspace.db_path,
            pack_root=session.workspace.pack_root,
            profile_name=session.profile_name,
            tokens_dir=session.workspace.tokens_dir,
            profile_service=account_service,
            settings_path=session.workspace.settings_path,
        )
        app.mainloop()
    finally:
        account_service.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

