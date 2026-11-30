"""Bereich "Quellen & Crawl" der Oberflaeche (T07, T36, T61, T66).

Vier zusammengehörige Widget-Klassen: der Bereich selbst mit den Reitern
"Automatische Quellen", "Linkliste" und "Vorgeschlagen" samt
nutzerausgeloestem Crawl-Lauf (``SourcesCrawlDialog``), die Maske fuer eine
neue Quelle (``NewSourceDialog``), der Bearbeiten-Dialog einer einzelnen
Quelle (``SourceEditDialog``) und der Reiter "Quellenkatalog" im
Importbereich (``SourceCatalogImportPanel``). Wie uebrigens in der ganzen
Oberflaeche gilt: Die Klassen besitzen keine Fachlogik, sie sammeln Eingaben,
rufen ``CockpitPresenter`` auf und zeigen dessen Ergebnisse an.

``jobcockpit.ui.app`` importiert die Klassen zurueck, damit
``from jobcockpit.ui.app import ...`` unveraendert funktioniert. Das Modul
importiert customtkinter auf Modulebene und ist daher nur mit installierter
Oberflaeche (install_ui.bat) lauffaehig.
"""
from __future__ import annotations

import threading
import webbrowser
import tkinter as tk
from functools import partial
from tkinter import messagebox, ttk
from typing import Callable

import customtkinter as ctk

from jobcockpit.domain.models import (
    KNOWN_SOURCE_TYPES,
    JobSource,
    SourceApproval,
)
from jobcockpit.ingestion.crawl_adoption import (
    BUCKET_CREATED,
    BUCKET_EXCLUDED,
    BUCKET_KNOWN,
    BUCKET_UNMATCHED,
)
from jobcockpit.ingestion.crawler.engine import CrawlRunReport
from jobcockpit.matching.job_type import DEFAULT_EXCLUDED_JOB_TYPES
from jobcockpit.ui.common import (
    _USER_FACING_ERRORS,
    SectionContainer,
    call_guarded,
)
from jobcockpit.ui.formatting import format_datetime
from jobcockpit.ui.portal_search_dialog import open_portal_search
from jobcockpit.ui.presenter import CockpitPresenter, PortalSearchState

# T66/T73: Spaltenbreiten der Linkliste, nachgemessen am 1280er-Fenster. Der
# scrollbare Innenbereich der Linkliste ist dort nur 422 px breit; ragt die
# Rasterspalte darueber hinaus, ist der rechteste Knopf nicht zu sehen. Name
# (108 px, "AcademicTransfer" passt), Karriereseite (116 px in Groesse 11,
# "euraxess.ec.europa.eu" bricht nicht mitten im Wort), Zeitstempel (70 px,
# Kopf und Wert brechen in zwei Zeilen) und eine Aktionspalte (96 px) mit
# Oeffnen- und KI-Suchknopf untereinander brauchen zusammen 414 px.
LINK_NAME_SPALTE: int = 108
LINK_URL_SPALTE: int = 116
LINK_DATUM_SPALTE: int = 70
#: Breite der Aktionspalte mit Oeffnen- und KI-Suchknopf (T73).
LINK_AKTION_SPALTE: int = 96


def _kurzer_text(wert: object, laenge: int) -> str:
    """Kuerzt einen Anzeigetext auf eine feste Zeichenzahl.

    Args:
        wert: Beliebiger Anzeigewert; None wird zu leerem Text.
        laenge: Maximale Zeichenzahl inklusive Auslassungspunkt.

    Returns:
        Der gekuerzte Text fuer eine schmale Tabellenzelle.
    """
    text = str(wert or "").strip()
    if len(text) <= laenge:
        return text
    return text[: max(0, laenge - 1)].rstrip() + "…"


def _kurze_kategorie(quelle: JobSource, laenge: int = 44) -> str:
    """Liefert die Kategorie einer Quelle als gekuerzten Zelltext.

    Katalogkategorien sind teils ganze Absatztexte; ohne Kuerzung wuerde die
    erste Spalte der Vorschlagsliste alles andere verdrangen.

    Args:
        quelle: Quelle mit moeglicherweise sehr langer Kategorie.
        laenge: Maximale Zeichenzahl der Anzeige.

    Returns:
        Die gekuerzte Kategorie, oder 'ohne Kategorie' wenn keine gesetzt ist.
    """
    if not (quelle.kategorie or "").strip():
        return "ohne Kategorie"
    return _kurzer_text(quelle.kategorie, laenge)


def _kategorie_gruppe(quelle: JobSource) -> str:
    """Liefert den vollen Kategorienamen als Gruppenueberschrift.

    Die Linkliste laeuft ueber vier Spalten und hat damit Platz, die Katalog-
    kategorie in zwei Zeilen auszuschreiben. Anders als in der schmalen
    Vorschlagsliste wird hier nichts gekuerzt.

    Args:
        quelle: Quelle mit moeglicherweise langer Kategorie.

    Returns:
        Der volle Kategoriename, oder 'ohne Kategorie' wenn keine gesetzt ist.
    """
    kategorie = (quelle.kategorie or "").strip()
    if not kategorie:
        return "ohne Kategorie"
    return kategorie


def _kurze_url(quelle_url: str | None, laenge: int) -> str:
    """Liefert eine URL ohne Protokollpraefix als gekuerzten Zelltext.

    T66: Die Spalten in Vorschlagsliste und Linkliste sind schmal. Ohne
    'https://' und 'www.' passt der aussagekraeftige Teil der Adresse in die
    Zelle, statt nach wenigen Zeichen abgeschnitten zu werden.

    Args:
        quelle_url: Basis-URL der Quelle oder None.
        laenge: Maximale Zeichenzahl inklusive Auslassungspunkt.

    Returns:
        Die gekuerzte Adresse ohne Protokollpraefix; ohne URL ein Gedankenstrich.
    """
    text = (quelle_url or "").strip()
    if not text:
        return "—"
    for vorsilbe in ("https://", "http://", "www."):
        if text.casefold().startswith(vorsilbe):
            text = text[len(vorsilbe) :]
    return _kurzer_text(text, laenge)


class SourcesCrawlDialog(ctk.CTkFrame):
    """Phase-2-Bereich (T07): Quellenverwaltung und nutzerausgelöster Crawl.

    Links liegen drei Reiter (T66): 'Automatische Quellen' mit den crawlbaren
    Quellen, ihren Aktionen (anlegen, aktivieren, bearbeiten, löschen) und den
    Katalogknöpfen, 'Linkliste' mit den manuellen Portalen inklusive
    Öffnen-Knopf je Quelle, 'Vorgeschlagen' mit allen noch nicht freigegebenen
    Quellen zum Freigeben und Ablehnen. Rechts der Crawl-Bereich mit Start,
    Fortschritt, Abbruch, Stellenarten und zwei Ergebnislisten. Der Crawl läuft
    in einem Worker-Thread des Presenters; Widgets werden nur über ``after`` im
    UI-Thread geändert. Neu gefundene Stellen werden nach dem Lauf als
    Bewerbungen mit Status 'Neu gefunden' übernommen (T35); der Schalter
    'Nur Profil-Treffer übernehmen' steuert, ob auch Profil-Fehltreffer
    entstehen.
    """

    #: Reiter mit den crawlbaren Quellen (T66).
    QUELLEN_TAB: str = "Automatische Quellen"
    #: Reiter mit den manuellen Portalen (T66).
    LINK_TAB: str = "Linkliste"
    #: Reiter mit den noch nicht freigegebenen Quellen (T66).
    VORSCHLAG_TAB: str = "Vorgeschlagen"

    def __init__(self, master: SectionContainer) -> None:
        """Baut den Bereich auf und verdrahtet ihn mit dem Presenter des Apps.

        Args:
            master: Bereichsrahmen mit Presenter des Hauptfensters.
        """
        super().__init__(master, corner_radius=0)
        self.master_app = master.master_app
        self.presenter = master.presenter
        self._crawling: bool = False
        self._closed: bool = False
        self._build()
        self.refresh_sources()

    # ------------------------------------------------------------------
    # Aufbau
    # ------------------------------------------------------------------

    def _build(self) -> None:
        """Erzeugt Quellenbereich (links) und Crawlbereich (rechts).

        T66: Der linke Bereich traegt drei Reiter, die von je einer eigenen
        Methode gebaut werden; rechts steht die Crawl-Spalte. Beide Seiten
        bekommen eine gewichtete Rasterspalte, damit nichts aus dem Fenster
        laeuft oder abgeschnitten wird.
        """
        # T66: Ohne Mindestbreite drueckt die breite Ergebnisliste rechts die
        # Quellenspalte auf unter 360 px zusammen; Reiterleiste, Tabellen und
        # Aktionsknopfe waeren dann abgeschnitten und nicht mehr erreichbar.
        # Die Quellenspalte bekommt das groessere Gewicht: ihr Baum braucht mit
        # Name, Typ, Aktiv, Letzter Lauf und Ertrag rund 450 px, damit kein
        # Spaltentitel und kein Zeitstempel abgeschnitten wird.
        self.grid_columnconfigure(0, weight=6, minsize=440)
        self.grid_columnconfigure(1, weight=5, minsize=500)
        self.grid_rowconfigure(0, weight=1)

        left = ctk.CTkFrame(self, corner_radius=0)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 1))
        left.grid_columnconfigure(0, weight=1)
        left.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(
            left, text="QUELLEN", font=ctk.CTkFont(size=14, weight="bold")
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 4))

        # T66: 'Automatische Quellen' verwaltet die crawlbaren Quellen,
        # 'Linkliste' ist die manuelle Startseite fuer Portale ohne Crawl,
        # 'Vorgeschlagen' sammelt alles, das noch auf seine Freigabe wartet.
        # Anker nw: bei mittlerem Anker kuerzt CustomTkinter den letzten Reiter
        # ("Vorgeschlagen"), sobald ein anderer Reiter gewaehlt ist.
        self.tabs = ctk.CTkTabview(left, anchor="nw")
        self.tabs.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 2))
        self._build_quellen_reiter(self.tabs.add(self.QUELLEN_TAB))
        self._build_link_reiter(self.tabs.add(self.LINK_TAB))
        self._build_vorschlag_reiter(self.tabs.add(self.VORSCHLAG_TAB))
        self._build_crawl_spalte()

    def _build_quellen_reiter(self, sources_tab: ctk.CTkFrame) -> None:
        """Baut den Reiter mit den crawlbaren Quellen und ihren Aktionen.

        Args:
            sources_tab: Rahmen des soeben angelegten Reiters.
        """
        sources_tab.grid_columnconfigure(0, weight=1)
        sources_tab.grid_rowconfigure(1, weight=1)
        self.source_count = ctk.CTkLabel(
            sources_tab, text="", text_color=("gray35", "gray65")
        )
        self.source_count.grid(row=0, column=0, sticky="w", padx=6, pady=(4, 0))

        # T26: _make_tree liefert Rahmen und Treeview; nur der gerahmte
        # Rahmen darf platziert werden, sonst haengt der Treeview an einem
        # nie platzierten Elternrahmen und ist unsichtbar.
        # T66: Die Spalte 'Status' fehlt hier bewusst. Der Reiter zeigt nur
        # Quellen mit entschiedenem Freigabestatus; alles Vorgeschlagene steht
        # im eigenen Reiter. Die Typ-Spalte traegt den laengsten Typnamen
        # ('successfactors_rss'), damit er bei 1280 px Breite nicht anfaengt.
        sources_frame, self.sources_tree = self._make_tree(
            sources_tab,
            columns=(
                "name", "type", "enabled", "last_run", "found",
            ),
            headings=(
                "Quelle", "Typ", "Aktiv", "Letzter Lauf", "Ertrag",
            ),
            widths=(146, 108, 42, 100, 46),
            horizontal=True,
        )
        sources_frame.grid(row=1, column=0, sticky="nsew", padx=4, pady=4)
        # T36: Doppelklick öffnet dasselbe Formular wie der Aktionsknopf.
        self.sources_tree.bind("<Double-1>", lambda _event: self.edit_source())

        # T26/T66: Aktionsknopfe als Raster in drei Zeilen zu zwei Spalten; eine
        # einzige pack-Zeile lief bei schmaler Breite ueber den Rand hinaus, und
        # drei Spalten haetten 'Katalog importieren' abgeschnitten.
        actions = ctk.CTkFrame(sources_tab, fg_color="transparent")
        actions.grid(row=2, column=0, sticky="ew", padx=4, pady=(0, 2))
        for column in range(2):
            actions.grid_columnconfigure(column, weight=1,
                                         uniform="source_actions")
        for index, (text, command) in enumerate((
            ("Neue Quelle", self.create_source),
            ("Bearbeiten", self.edit_source),
            ("Aktiv/Inaktiv", self.toggle_source),
            ("Löschen", self.delete_source),
            ("Katalog importieren", self.import_catalog),
            ("Aktualisieren", self.refresh_sources),
        )):
            ctk.CTkButton(actions, text=text, command=command).grid(
                row=index // 2, column=index % 2, padx=3, pady=2, sticky="ew"
            )

        ctk.CTkLabel(
            sources_tab,
            text=self.presenter.source_tos_general_hint(),
            justify="left",
            wraplength=300,
            text_color=("gray35", "gray65"),
        ).grid(row=3, column=0, sticky="w", padx=6, pady=(0, 6))

    def _build_link_reiter(self, link_tab: ctk.CTkFrame) -> None:
        """Baut den Reiter mit den manuellen Portalen und dem Öffnen-Knopf.

        Args:
            link_tab: Rahmen des soeben angelegten Reiters.
        """
        link_tab.grid_columnconfigure(0, weight=1)
        link_tab.grid_rowconfigure(2, weight=1)

        term_row = ctk.CTkFrame(link_tab, fg_color="transparent")
        term_row.grid(row=0, column=0, sticky="w", padx=4, pady=(4, 0))
        ctk.CTkLabel(term_row, text="Suchbegriff:").pack(side="left", padx=(2, 4))
        self.link_term = ctk.CTkEntry(term_row, width=170)
        self.link_term.pack(side="left")
        catalog_terms = list(self._catalog_terms_or_empty())
        if catalog_terms:
            self.link_term.insert(0, catalog_terms[0])
        self.link_term_menu = ctk.CTkOptionMenu(
            link_tab,
            values=catalog_terms or ["—"],
            command=self._choose_link_term,
            width=190,
        )
        self.link_term_menu.grid(row=1, column=0, sticky="w", padx=4, pady=(2, 0))
        self.link_status = ctk.CTkLabel(
            link_tab, text="", justify="left", wraplength=380,
            text_color=("gray35", "gray65"),
        )
        self.link_status.grid(row=3, column=0, sticky="w", padx=6, pady=(2, 4))
        self.link_frame = ctk.CTkScrollableFrame(
            link_tab, label_text="Manuelle Quellen und Portale"
        )
        self.link_frame.grid(row=2, column=0, sticky="nsew", padx=4, pady=4)

    def _build_vorschlag_reiter(self, proposed_tab: ctk.CTkFrame) -> None:
        """Baut den Reiter mit den noch nicht freigegebenen Quellen (T66).

        Args:
            proposed_tab: Rahmen des soeben angelegten Reiters.
        """
        proposed_tab.grid_columnconfigure(0, weight=1)
        proposed_tab.grid_rowconfigure(1, weight=1)
        self.proposed_count = ctk.CTkLabel(
            proposed_tab, text="", text_color=("gray35", "gray65")
        )
        self.proposed_count.grid(row=0, column=0, sticky="w", padx=6, pady=(4, 0))

        proposed_frame, self.proposed_tree = self._make_tree(
            proposed_tab,
            columns=("name", "type", "kategorie", "url"),
            headings=("Quelle", "Typ", "Kategorie", "URL"),
            widths=(110, 52, 100, 85),
            horizontal=True,
        )
        proposed_frame.grid(row=1, column=0, sticky="nsew", padx=4, pady=4)
        self.proposed_tree.bind("<Double-1>", lambda _event: self.edit_source())

        actions = ctk.CTkFrame(proposed_tab, fg_color="transparent")
        actions.grid(row=2, column=0, sticky="ew", padx=4, pady=(0, 2))
        for column in range(3):
            actions.grid_columnconfigure(column, weight=1,
                                         uniform="proposed_actions")
        for index, (text, command) in enumerate((
            ("Freigeben", self.approve_source),
            ("Ablehnen", self.reject_source),
            ("Bearbeiten", self.edit_source),
        )):
            ctk.CTkButton(actions, text=text, command=command).grid(
                row=index // 3, column=index % 3, padx=3, pady=2, sticky="ew"
            )
        # T36: Der Quellenkatalog wird hier eingespielt und seine automatischen
        # Quellen in einem Schritt freigegeben; neue Quellen bleiben bis dahin
        # in dieser Liste stehen.
        ctk.CTkButton(
            actions,
            text="Alle automatischen Quellen freigeben",
            command=self.approve_auto_sources,
        ).grid(row=1, column=0, columnspan=3, padx=3, pady=2, sticky="ew")

        self.catalog_status = ctk.CTkLabel(
            proposed_tab, text="", justify="left", wraplength=380,
            text_color=("gray35", "gray65"),
        )
        self.catalog_status.grid(row=3, column=0, sticky="w", padx=6, pady=(0, 6))

    def _build_crawl_spalte(self) -> None:
        """Baut die rechte Spalte: Start, Optionen, Hinweis, Ergebnislisten.

        T66: Die Spalte traegt eine gewichtete Rasterspalte und jede Zeile eine
        eigene Rasterzeile; Einleitung und Fortschrittstext bekommen eine
        Zeilenumbruchbreite, damit kein Text ueber den Rand läuft. Variable
        Zeilen sind die beiden Tabellen.
        """
        right = ctk.CTkFrame(self, corner_radius=0)
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(6, weight=1)
        right.grid_rowconfigure(7, weight=2)
        ctk.CTkLabel(
            right, text="CRAWL-LAUF", font=ctk.CTkFont(size=14, weight="bold")
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 2))
        ctk.CTkLabel(
            right,
            text=(
                "Crawls starten nur nach Klick; robots.txt, Pause und "
                "Freigabe werden beachtet. Bewerbungen entstehen dadurch "
                "nicht."
            ),
            justify="left",
            wraplength=420,
            text_color=("gray35", "gray65"),
        ).grid(row=1, column=0, sticky="w", padx=12)

        crawl_bar = ctk.CTkFrame(right, fg_color="transparent")
        crawl_bar.grid(row=2, column=0, sticky="w", padx=8, pady=(6, 0))
        self.start_button = ctk.CTkButton(
            crawl_bar, text="Crawl starten", width=140, command=self.start_crawl
        )
        self.start_button.pack(side="left", padx=4)
        self.abort_button = ctk.CTkButton(
            crawl_bar,
            text="Abbruch",
            width=100,
            fg_color="#a33",
            state="disabled",
            command=self.abort_crawl,
        )
        self.abort_button.pack(side="left", padx=4)
        # T35: Steuert die Uebernahme; Standard 'an' aus der Einstellungsdatei.
        # T45: Eine beschaedigte Einstellungsdatei darf den Bereich nicht
        # abstuerzen lassen, sondern nur den Standardwert plus einen Hinweis.
        # T66: Der Hinweis steht in einer eigenen Zeile, weil die Knopfzeile
        # fuer den langen Text zu schmal ist.
        self.progress_label = ctk.CTkLabel(
            right, text="Bereit.", justify="left", wraplength=420
        )
        adopt_only = call_guarded(
            "Crawl-Einstellung lesen",
            self.presenter.crawl_adopt_only_matched,
            lambda exc: self.progress_label.configure(
                text=f"Crawl-Einstellung nicht lesbar: {exc}"
            ),
        )
        adopt_default = True if adopt_only is None else adopt_only
        self.adopt_only_var = ctk.BooleanVar(value=adopt_default)
        ctk.CTkCheckBox(
            crawl_bar,
            text="Nur Profil-Treffer übernehmen",
            variable=self.adopt_only_var,
            command=self._toggle_adopt_only,
        ).pack(side="left", padx=10)
        self.progress_label.grid(row=3, column=0, sticky="w", padx=12, pady=(2, 0))

        # T55: Stellenarten, die der Crawl nicht uebernimmt, direkt unter der
        # Uebernahme-Einstellung. Wieder gilt: eine beschaedigte
        # Einstellungsdatei liefert Standardwerte plus Hinweis, kein Absturz.
        # Alle Kaestchen in einer Zeile sprengen die Spalte, deshalb grid mit
        # drei Kaestchen pro Zeile und der Überschrift darueber.
        type_bar = ctk.CTkFrame(right, fg_color="transparent")
        type_bar.grid(row=4, column=0, sticky="w", padx=10, pady=(2, 4))
        ctk.CTkLabel(type_bar, text="Nicht übernehmen:").grid(
            row=0, column=0, columnspan=3, sticky="w", padx=(2, 0)
        )
        excluded_names = call_guarded(
            "Crawl-Einstellung lesen",
            self.presenter.crawl_excluded_job_types,
            lambda exc: self.progress_label.configure(
                text=f"Crawl-Einstellung nicht lesbar: {exc}"
            ),
        )
        excluded_current = (
            DEFAULT_EXCLUDED_JOB_TYPES if excluded_names is None else excluded_names
        )
        self.job_type_vars: dict[str, ctk.BooleanVar] = {}
        for index, (type_name, type_label) in enumerate(
            self.presenter.crawl_job_type_choices()
        ):
            var = ctk.BooleanVar(value=type_name in excluded_current)
            self.job_type_vars[type_name] = var
            ctk.CTkCheckBox(
                type_bar,
                text=type_label,
                variable=var,
                command=self._toggle_job_types,
            ).grid(
                row=1 + index // 3,
                column=index % 3,
                sticky="w",
                padx=(2, 12),
                pady=(2, 0),
            )

        # T52: Gut sichtbarer, mehrzeiliger Hinweisbereich direkt unter den
        # Crawl-Optionen. Die kleine progress_label-Zeile war dem Nutzer zu
        # unauffaellig; hier stehen Uebernahme-Bilanz und handlungsfaehige
        # Hinweise nach jedem Lauf (und sofort bei einem Start ohne Quellen).
        self.crawl_notice = ctk.CTkTextbox(
            right, height=92, wrap="word", activate_scrollbars=False
        )
        self.crawl_notice.grid(row=5, column=0, sticky="ew", padx=12, pady=(0, 4))
        self.crawl_notice.insert("1.0", "Bereit. Nach dem Lauf steht hier die Zusammenfassung.")
        self.crawl_notice.configure(state="disabled")

        # T33: eine Zeile pro Quelle, damit auch uebersprungene Quellen mit
        # ihrem Grund sichtbar bleiben. T66: Der Grund ist die breiteste Spalte;
        # seine Zelle wird gekuerzt, damit der Text nie mitten im Wort endet.
        summary_frame, self.summary_tree = self._make_tree(
            right,
            columns=("source", "status", "found", "new", "reason"),
            headings=("Quelle", "Status", "Gefunden", "Neu", "Grund"),
            widths=(108, 80, 62, 42, 200),
            height=5,
            horizontal=True,
        )
        summary_frame.grid(row=6, column=0, sticky="nsew", padx=12, pady=(0, 4))

        # T66: Die Ergebnisliste ist breiter als die Spalte; ihre Spalten
        # bleiben lesbar und der Rahmen laeuft waagerecht mit.
        results_frame, self.results_tree = self._make_tree(
            right,
            columns=("title", "company", "location", "hit", "reason", "flag"),
            headings=("Stelle", "Firma", "Ort", "Treffer", "Erklärung", "Markierung"),
            widths=(124, 92, 60, 42, 112, 66),
            height=8,
            horizontal=True,
        )
        results_frame.grid(row=7, column=0, sticky="nsew", padx=12, pady=(0, 12))

    def _make_tree(
        self,
        parent: ctk.CTkFrame,
        columns: tuple[str, ...],
        headings: tuple[str, ...],
        widths: tuple[int, ...],
        height: int = 12,
        horizontal: bool = False,
    ) -> tuple[ctk.CTkFrame, ttk.Treeview]:
        """Erzeugt einen Treeview mit Scrollbalken und festen Spaltenbreiten.

        Args:
            parent: umgebender Rahmen, an den der Tabellenrahmen hängt.
            columns: interne Spalten-IDs.
            headings: sichtbare Spaltentitel.
            widths: Spaltenbreiten in Pixeln.
            height: sichtbare Zeilenanzahl des Treeviews (T33: die
                Quellen-Zusammenfassung ist bewusst flacher).
            horizontal: True bei Tabellen, die breiter als ihre Spalte sein
                koennen (T66). Die Spalten brechen ohnehin mit, aber erst ab
                ihrer Mindestbreite; die Mindestbreite ist so gewaehlt, dass der
                Spaltentitel immer ganz zu lesen ist, und der waagerechte
                Scrollbalken holt den Rest herein, wenn selbst diese
                Mindestbreiten nicht mehr in die Spalte passen.

        Returns:
            ``(frame, tree)``: der Rahmen muss vom Aufrufer platziert werden;
            der Treeview ist bereits innerhalb des Rahmens gerastert. Wird nur
            der Treeview platziert, bleibt die Tabelle unsichtbar (T26).
        """
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        frame.grid_rowconfigure(0, weight=1)
        frame.grid_columnconfigure(0, weight=1)
        tree = ttk.Treeview(frame, columns=columns, show="headings", height=height)
        for name, heading, width in zip(columns, headings, widths):
            tree.heading(name, text=heading)
            tree.column(
                name,
                width=width,
                minwidth=max(45, int(width * 0.6), len(heading) * 7 + 6),
                anchor="w",
                stretch=True,
            )
        bar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        tree.grid(row=0, column=0, sticky="nsew")
        bar.grid(row=0, column=1, sticky="ns")
        if horizontal:
            side_bar = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
            tree.configure(xscrollcommand=side_bar.set)
            side_bar.grid(row=1, column=0, sticky="ew")
        return frame, tree

    # ------------------------------------------------------------------
    # Quellenaktionen (alle ueber den Presenter)
    # ------------------------------------------------------------------

    def refresh_sources(self) -> None:
        """Lädt Quellenliste, Vorschlagsliste und Linkliste neu.

        Die iid der Treeview-Zeile trägt die Quellen-ID, damit die Aktionen
        die markierte Quelle eindeutig finden. 'Ertrag' ist die Zahl der von
        dieser Quelle bisher gefundenen Stellen, 'Letzter Lauf' der Abschluss
        des letzten Quellenlaufs. Eine vorher markierte Quelle bleibt
        markiert und sichtbar, solange sie nach dem Neuaufbau noch in der
        Liste ist (T60). T66: Der Reiter 'Automatische Quellen' zeigt die
        crawlbaren Quellen mit entschiedenem Freigabestatus, 'Vorgeschlagen'
        alles, was noch auf die Freigabe wartet.
        """
        selected = self.sources_tree.selection()
        previous_iid = selected[0] if selected else None
        self.sources_tree.delete(*self.sources_tree.get_children())
        automatic = [
            source
            for source in self.presenter.list_sources(automatic=True)
            if source.approval_status is not SourceApproval.VORGESCHLAGEN
        ]
        for source in automatic:
            self.sources_tree.insert(
                "",
                "end",
                iid=str(source.id),
                values=(
                    source.name,
                    source.source_type,
                    "ja" if source.enabled else "nein",
                    format_datetime(source.last_run_at),
                    source.found_total,
                ),
            )
        if previous_iid is not None and self.sources_tree.exists(previous_iid):
            self.sources_tree.selection_set(previous_iid)
            self.sources_tree.see(previous_iid)
        self.source_count.configure(
            text=f"{len(automatic)} crawlbare Quellen in der Liste."
        )
        self._refresh_vorschlaege()
        self.refresh_link_list()

    def _refresh_vorschlaege(self) -> None:
        """Füllt den Reiter 'Vorgeschlagen' mit allen nicht freigegebenen Quellen.

        Auch manuelle Portale stehen hier, solange ihr Freigabestatus
        'vorgeschlagen' ist; die Typspalte zeigt, ob die Quelle crawlt oder nur
        als Leseseite gedacht ist.
        """
        selected = self.proposed_tree.selection()
        previous_iid = selected[0] if selected else None
        self.proposed_tree.delete(*self.proposed_tree.get_children())
        proposed = [
            source
            for source in self.presenter.list_sources()
            if source.approval_status is SourceApproval.VORGESCHLAGEN
        ]
        for source in proposed:
            self.proposed_tree.insert(
                "",
                "end",
                iid=str(source.id),
                values=(
                    source.name,
                    source.source_type,
                    _kurze_kategorie(source, 18),
                    _kurze_url(source.base_url, 16),
                ),
            )
        if previous_iid is not None and self.proposed_tree.exists(previous_iid):
            self.proposed_tree.selection_set(previous_iid)
            self.proposed_tree.see(previous_iid)
        self.proposed_count.configure(
            text=f"{len(proposed)} Quellen warten auf deine Freigabe."
        )

    def _active_tree(self) -> ttk.Treeview:
        """Liefert die Quellenliste des aktuell sichtbaren Reiters (T66).

        Returns:
            Der Treeview, dessen markierte Quelle die Aktionsknöpfe meinen.
        """
        if self.tabs.get() == self.VORSCHLAG_TAB:
            return self.proposed_tree
        return self.sources_tree

    def _selected_source_id(self) -> int | None:
        """Liefert die ID der markierten Quelle oder None mit Hinweis."""
        selected = self._active_tree().selection()
        if not selected:
            messagebox.showinfo(
                "Quellen", "Bitte zuerst eine Quelle in der Liste markieren.",
                parent=self.winfo_toplevel(),
            )
            return None
        return int(selected[0])

    def create_source(self) -> None:
        """Öffnet die kleine Maske zum Anlegen einer Quelle (T66).

        Die Maske beschriftet Name und URL, legt die Quelle aber erst nach dem
        Klick auf 'Anlegen' über den Presenter an. Bei bekannten Jobportalen
        mit Nutzungsbedingungen-Vorbehalt warnt der Bereich zusätzlich
        (PHASE2.md: Nutzer muss Bedingungen selbst prüfen).
        """
        NewSourceDialog(
            self.winfo_toplevel(),
            self.presenter,
            on_created=self._source_created,
        )

    def _source_created(self, url: str) -> None:
        """Lädt die Listen neu und warnt vor Nutzungsbedingungen der neuen Quelle.

        Args:
            url: Basis-URL der soeben angelegten Quelle.
        """
        self.refresh_sources()
        warning = self.presenter.source_tos_hint(url)
        if warning is not None:
            messagebox.showwarning(
                "Nutzungsbedingungen", warning, parent=self.winfo_toplevel()
            )

    def approve_source(self) -> None:
        """Gibt die markierte Quelle frei."""
        source_id = self._selected_source_id()
        if source_id is None:
            return
        try:
            self.presenter.approve_source(source_id)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Quelle freigeben", exc)
            return
        self.refresh_sources()

    def reject_source(self) -> None:
        """Lehnt die markierte Quelle ab und sperrt damit den Crawl."""
        source_id = self._selected_source_id()
        if source_id is None:
            return
        try:
            self.presenter.reject_source(source_id)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Quelle ablehnen", exc)
            return
        self.refresh_sources()

    def toggle_source(self) -> None:
        """Schaltet die markierte Quelle zwischen aktiv und inaktiv um."""
        source_id = self._selected_source_id()
        if source_id is None:
            return
        try:
            current: JobSource = next(
                s for s in self.presenter.list_sources() if s.id == source_id
            )
            self.presenter.set_source_enabled(source_id, not current.enabled)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Quelle aktivieren", exc)
            return
        self.refresh_sources()

    def delete_source(self) -> None:
        """Löscht die markierte Quelle nach ausdrücklicher Bestätigung."""
        source_id = self._selected_source_id()
        if source_id is None:
            return
        if not messagebox.askyesno(
            "Quelle löschen",
            f"Quelle mit ID {source_id} wirklich löschen?",
            parent=self.winfo_toplevel(),
        ):
            return
        try:
            self.presenter.delete_source(source_id)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Quelle löschen", exc)
            return
        self.refresh_sources()

    def edit_source(self) -> None:
        """Öffnet das Bearbeitungsformular für die markierte Quelle.

        Der Knopf 'Bearbeiten' und ein Doppelklick in die Liste rufen genau
        diesen Weg auf. Existiert die Quelle nicht mehr (etwa nach einem
        Katalogimport in einem anderen Bereich), wird nur neu geladen.
        """
        source_id = self._selected_source_id()
        if source_id is None:
            return
        source = next(
            (
                item
                for item in self.presenter.list_sources()
                if item.id == source_id
            ),
            None,
        )
        if source is None:
            messagebox.showinfo(
                "Quelle bearbeiten",
                "Diese Quelle existiert nicht mehr — die Liste wurde neu geladen.",
                parent=self.winfo_toplevel(),
            )
            self.refresh_sources()
            return
        SourceEditDialog(
            self.winfo_toplevel(),
            self.presenter,
            source,
            on_saved=self.refresh_sources,
        )

    # ------------------------------------------------------------------
    # Quellenkatalog einspielen und automatische Quellen freigeben (T36)
    # ------------------------------------------------------------------

    def import_catalog(self) -> None:
        """Zeigt die Vorschau des Quellenkatalogs und importiert nach Bestätigung.

        Die Vorschau liest nur und ändert nichts; geschrieben wird erst nach
        dem Bestätigen. Neue Quellen bleiben 'vorgeschlagen' und werden erst
        nach der Freigabe gecrawlt, nutzer gepflegte Felder werden nie
        überschrieben.
        """
        try:
            preview = self.presenter.preview_source_catalog()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Quellenkatalog lesen", exc)
            return
        confirmed = messagebox.askyesno(
            "Quellenkatalog importieren",
            (
                f"Katalog: {self.presenter.source_catalog_path}\n\n"
                f"Neu angelegt: {len(preview.new_names)}\n"
                f"Nachgezogen: {len(preview.changed_names)}\n"
                f"Unverändert: {len(preview.unchanged_names)}\n"
                f"Davon automatisch crawlbbar: {len(preview.automatic_names)}\n\n"
                "Neue Quellen stehen auf 'vorgeschlagen' und werden erst nach "
                "der Freigabe gecrawlt. Von dir geänderte Felder wie Name, "
                "URL, Notiz oder Freigabe bleiben erhalten."
            ),
            parent=self.winfo_toplevel(),
        )
        if not confirmed:
            return
        try:
            result = self.presenter.import_source_catalog()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Quellenkatalog importieren", exc)
            return
        self.catalog_status.configure(
            text=(
                f"Katalog: {len(result.created)} neu, "
                f"{len(result.updated)} nachgezogen, "
                f"{len(result.unchanged)} unverändert."
            )
        )
        self.refresh_sources()

    def approve_auto_sources(self) -> None:
        """Gibt nach einer Sicherheitsabfrage alle automatischen Quellen frei.

        Freigegeben werden nur Bestandquellen, die einem Katalogeintrag mit
        'automatisch' zugeordnet sind. Manuelle Portale der Linkliste bleiben
        unberührt, denn sie sind als Leseseite gedacht, nicht als Crawlziel.
        """
        try:
            preview = self.presenter.preview_source_catalog()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Quellenkatalog lesen", exc)
            return
        if not messagebox.askyesno(
            "Automatische Quellen freigeben",
            (
                f"{len(preview.automatic_names)} Katalogquellen sind als "
                "automatisch markiert.\n\n"
                "Nach der Freigabe dürfen sie gecrawlt werden; robots.txt, "
                "Pause und die Nutzungsbedingungen der Seite sind dabei weiter "
                "zu beachten. Manuelle Quellen bleiben unverändert."
            ),
            parent=self.winfo_toplevel(),
        ):
            return
        try:
            count = self.presenter.approve_all_auto_sources()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Automatische Quellen freigeben", exc)
            return
        self.catalog_status.configure(
            text=f"{count} automatische Quellen freigegeben."
        )
        self.refresh_sources()

    # ------------------------------------------------------------------
    # Linkliste: manuelle Portale im Browser öffnen (T36)
    # ------------------------------------------------------------------

    def _catalog_terms_or_empty(self) -> tuple[str, ...]:
        """Liefert die Katalogbegriffe für die Auswahl, notfalls als leere Liste.

        Der Aufbau des Bereichs darf nicht an einem fehlenden oder beschädigten
        Katalog scheitern: dann bleibt die Begriffsauswahl einfach leer, und
        der Nutzer tippt den Begriff selbst in das Eingabefeld.
        """
        try:
            return self.presenter.catalog_query_term_suggestions()
        except _USER_FACING_ERRORS:
            return ()

    def _choose_link_term(self, term: str) -> None:
        """Übernimmt den gewählten Katalogbegriff in das Eingabefeld.

        Ohne Katalog steht in der Auswahl nur ein Gedankenstrich; der soll
        das Feld leeren statt ihn als Suchbegriff einzutragen.
        """
        self.link_term.delete(0, "end")
        if term != "—":
            self.link_term.insert(0, term)

    def refresh_link_list(self) -> None:
        """Baut die Linkliste neu auf: manuelle Quellen, nach Kategorie gruppiert.

        Automatische Quellen fehlen bewusst — sie werden gecrawlt und nicht von
        Hand geöffnet. Jede Zeile zeigt Name, Karriereseite, den Zeitpunkt der
        letzten Öffnung und rechts darunter zwei Knöpfe: 'Öffnen' und seit T73
        'Mit KI suchen'; ist der Webleser aus oder das Suchlimit erreicht, ist
        der Suchknopf gesperrt und der Grund steht unter der Liste. Was noch auf
        eine Freigabe wartet, steht im Reiter "Vorgeschlagen".
        """
        for child in self.link_frame.winfo_children():
            child.destroy()
        manual = [
            source
            for source in self.presenter.list_sources(automatic=False)
            if source.approval_status is not SourceApproval.VORGESCHLAGEN
        ]
        self.link_search_buttons: list[tuple[int, ctk.CTkButton]] = []
        if not manual:
            ctk.CTkLabel(
                self.link_frame,
                text=(
                    "Noch keine freigegebene manuelle Quelle. Portale, die noch "
                    "auf ihre Freigabe warten, stehen im Reiter 'Vorgeschlagen'. "
                    "'Katalog importieren' holt die kuratierten Portale; "
                    "alternativ eine Quelle vom Typ 'manuell' anlegen."
                ),
                justify="left",
                wraplength=330,
            ).grid(row=0, column=0, columnspan=4, sticky="w", padx=6, pady=6)
            self._show_link_search_hint(self.presenter.portal_search_state(), 1)
            return
        grouped: dict[str, list[JobSource]] = {}
        for source in manual:
            grouped.setdefault(_kategorie_gruppe(source), []).append(source)
        search_state = self.presenter.portal_search_state()
        row = 0
        # T73: Die Aktionspalte (Spalte 3) traegt Oeffnen- und KI-Suchknopf
        # untereinander und bekommt keinen Kopf: beide Knepfe nennen ihre
        # Aktion selbst, und ein breiter Suchkopf wuerde die Liste ueber die
        # sichtbare Breite der 1280er-Linkliste schieben.
        for column, titel, breite in (
            (0, "Name", LINK_NAME_SPALTE),
            (1, "Karriereseite", LINK_URL_SPALTE),
            (2, "Zuletzt geöffnet", LINK_DATUM_SPALTE),
        ):
            ctk.CTkLabel(
                self.link_frame,
                text=titel,
                font=ctk.CTkFont(size=11, weight="bold"),
                anchor="w",
                width=breite,
                wraplength=breite,
                justify="left",
                text_color=("gray35", "gray65"),
            ).grid(row=row, column=column, sticky="w",
                   padx=(10, 2) if column == 0 else 2)
        row += 1
        for category in sorted(grouped):
            ctk.CTkLabel(
                self.link_frame,
                text=category,
                font=ctk.CTkFont(size=12, weight="bold"),
                anchor="w",
                wraplength=400,
                justify="left",
            ).grid(row=row, column=0, columnspan=4, sticky="w", padx=6, pady=(8, 0))
            row += 1
            for source in sorted(
                grouped[category], key=lambda item: item.name.lower()
            ):
                if source.id is None:
                    # Eine nicht gespeicherte Quelle koennte weder geoeffnet
                    # noch in der Offnungszeit aktualisiert werden.
                    continue
                ctk.CTkLabel(
                    self.link_frame,
                    text=_kurzer_text(source.name, 26),
                    width=LINK_NAME_SPALTE,
                    anchor="w",
                    wraplength=LINK_NAME_SPALTE,
                    justify="left",
                ).grid(row=row, column=0, sticky="w", padx=(10, 2), pady=(4, 0))
                ctk.CTkLabel(
                    self.link_frame,
                    text=_kurze_url(source.base_url, 26),
                    width=LINK_URL_SPALTE,
                    anchor="w",
                    wraplength=LINK_URL_SPALTE,
                    justify="left",
                    font=ctk.CTkFont(size=11),
                    text_color=("gray35", "gray65"),
                ).grid(row=row, column=1, rowspan=2, sticky="nw", padx=2,
                       pady=(4, 0))
                ctk.CTkLabel(
                    self.link_frame,
                    text=format_datetime(source.last_opened_at),
                    text_color=("gray35", "gray65"),
                    font=ctk.CTkFont(size=11),
                    width=LINK_DATUM_SPALTE,
                    anchor="w",
                    wraplength=LINK_DATUM_SPALTE,
                    justify="left",
                ).grid(row=row, column=2, rowspan=2, sticky="nw", padx=2,
                       pady=(4, 0))
                ctk.CTkButton(
                    self.link_frame,
                    text="Öffnen",
                    width=LINK_AKTION_SPALTE - 44,
                    command=partial(self._open_source_link, source.id),
                ).grid(row=row, column=3, sticky="e", padx=(2, 6), pady=(4, 0))
                search_button = ctk.CTkButton(
                    self.link_frame,
                    text="Mit KI suchen",
                    width=LINK_AKTION_SPALTE,
                    fg_color="transparent",
                    border_width=1,
                    text_color=("gray20", "gray80"),
                    command=partial(self._open_portal_search, source.id),
                )
                if not search_state.ready:
                    search_button.configure(state="disabled")
                search_button.grid(row=row + 1, column=3, sticky="e",
                                   padx=(2, 6), pady=(0, 4))
                self.link_search_buttons.append((source.id, search_button))
                row += 2
        self._show_link_search_hint(search_state, row)

    def _show_link_search_hint(
        self, state: PortalSearchState, row: int = 1
    ) -> None:
        """Erklärt unter der Linkliste den Stand der KI-Portalsuche (T73).

        Args:
            state: die vor den Zeilen ermittelte Bereitschaft der Suche.
            row: Zeile direkt unter der letzten Quellenzeile.
        """
        if state.ready:
            text = (
                f"KI-Portalsuche: {state.used} von {state.limit} Suchen heute "
                "schon genutzt. Die Ergebnisse bleiben Vorschläge."
            )
        else:
            text = f"KI-Portalsuche: {state.reason}"
        self.link_search_hint = ctk.CTkLabel(
            self.link_frame,
            text=text,
            text_color=("gray35", "gray65"),
            font=ctk.CTkFont(size=11),
            justify="left",
            wraplength=420,
        )
        self.link_search_hint.grid(
            row=row, column=0, columnspan=4,
            sticky="w", padx=6, pady=(8, 2),
        )

    def _open_portal_search(self, source_id: int) -> None:
        """Öffnet den KI-Suchdialog zu einer Quelle der Linkliste (T73).

        Der Presenter prüft die Portaladresse über dieselbe Sicherheitsgrenze
        wie die Öffnen-Knöpfe; ohne sichere URL öffnet sich kein Dialog.
        """
        try:
            url = self.presenter.link_for_source(source_id, "")
            name = next(
                (
                    source.name
                    for source in self.presenter.list_sources(automatic=False)
                    if source.id == source_id
                ),
                "",
            )
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("KI-Suche öffnen", exc)
            return
        if url is None:
            self.link_status.configure(
                text=(
                    "Diese Quelle hat keine sichere http/https-URL – "
                    "die KI-Suche öffnet sich nicht."
                )
            )
            return
        open_portal_search(
            self.master_app, self.presenter,
            source_id=source_id, portal_name=name, portal_url=url,
        )

    def _open_source_link(self, source_id: int) -> None:
        """Öffnet die Such-URL einer Quelle und merkt den Zeitpunkt.

        Der Presenter prüft die URL über dieselbe Sicherheitsgrenze wie die
        Stellenlinks (T28); ohne sichere URL passiert nichts. Der Browseraufruf
        ist die einzige Stelle dieses Bereichs, die ``webbrowser.open`` nutzt.
        """
        term = self.link_term.get().strip()
        try:
            url = self.presenter.link_for_source(source_id, term)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Link öffnen", exc)
            return
        if url is None:
            self.link_status.configure(
                text=(
                    "Diese Quelle hat keine sichere http/https-URL — "
                    "es wurde nichts geöffnet."
                )
            )
            return
        if not webbrowser.open(url):
            self.link_status.configure(
                text=f"Der Browser hat '{url}' nicht angenommen."
            )
            return
        try:
            source = self.presenter.mark_source_opened(source_id)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Öffnungszeit merken", exc)
            return
        self.link_status.configure(
            text=(
                f"{source.name} geöffnet am "
                f"{format_datetime(source.last_opened_at)}."
            )
        )
        self.refresh_link_list()


    # ------------------------------------------------------------------
    # Crawl-Lauf: Start, Fortschritt, Abbruch, Ergebnisliste
    # ------------------------------------------------------------------

    def start_crawl(self) -> None:
        """Startet den Crawl im Worker-Thread über die markierten Quellen.

        Ohne Markierung crawlt der Presenter alle crawlbaren Quellen. Gibt es
        keine einzige davon, startet kein leerer Lauf: Die handlungsfaehigen
        Hinweise aus ``crawl_preflight_guidance`` erscheinen sofort im
        Hinweisbereich und im Dialog (T52).
        """
        if self._crawling:
            return
        selected = self.sources_tree.selection()
        source_ids: list[int] | None = [int(iid) for iid in selected] or None
        total = 0
        if source_ids is None:
            crawlable = self.presenter.crawlable_sources()
            if not crawlable:
                guidance = self.presenter.crawl_preflight_guidance()
                self._show_crawl_notice(guidance)
                messagebox.showinfo(
                    "Crawl starten",
                    "Es gibt keine Quelle, die gecrawlt werden darf.\n\n"
                    + "\n\n".join(guidance),
                )
                return
            total = len(crawlable)
        else:
            total = len(source_ids)
        self._crawling = True
        self.start_button.configure(state="disabled")
        self.abort_button.configure(state="normal")
        self._set_progress(f"Crawl läuft… (0 Quellen von {total} fertig)")
        threading.Thread(
            target=self._crawl_worker, args=(source_ids, total), daemon=True
        ).start()

    def _crawl_worker(self, source_ids: list[int] | None, total: int) -> None:
        """Führt den Presenter-Crawl aus; meldet alles zurück ins UI.

        Die ``after``-Aufrufe laufen über das Hauptfenster: ein geschlossener
        Bereichsrahmen besitzt kein eigenes Tk-Kommando mehr, die Callbacks
        prüfen ``self._closed`` und verwurfen sich dann selbst.
        """
        try:
            report = self.presenter.start_crawl(
                source_ids,
                on_progress=lambda name, done: self.master_app.after(
                    0, lambda n=name, d=done: self._set_progress(
                        f"Quelle {d} von {total}: {n}"
                    )
                ),
            )
        except Exception as exc:  # Grenzadapter: Threadfehler sichtbar machen
            self.master_app.after(0, lambda e=exc: self._crawl_failed(e))
        else:
            self.master_app.after(0, lambda r=report: self._crawl_finished(r))

    def _show_crawl_notice(self, lines: list[str]) -> None:
        """Schreibt Hinweiszeilen in den gut sichtbaren Hinweisbereich (T52).

        Args:
            lines: Anzuzeigende Zeilen, z. B. aus ``crawl_result_notice``.
        """
        if self._closed:
            return
        self.crawl_notice.configure(state="normal")
        self.crawl_notice.delete("1.0", "end")
        self.crawl_notice.insert("1.0", "\n".join(lines))
        self.crawl_notice.configure(state="disabled")

    def _set_progress(self, text: str) -> None:
        """Aktualisiert den Fortschrittstext (nur im UI-Thread)."""
        if not self._closed:
            self.progress_label.configure(text=text)

    def _crawl_failed(self, exc: Exception) -> None:
        """Zeigt einen Crawl-Fehler und gibt die Knöpfe frei."""
        if self._closed:
            return
        self._crawling = False
        self.start_button.configure(state="normal")
        self.abort_button.configure(state="disabled")
        self.progress_label.configure(text="Fehler.")
        self.master_app.show_error("Crawl", exc)

    def _crawl_finished(self, report: CrawlRunReport) -> None:
        """Füllt Quellen-Zusammenfassung und Ergebnisliste mit den Zaehlungen."""
        if self._closed:
            return
        self._crawling = False
        self.start_button.configure(state="normal")
        self.abort_button.configure(state="disabled")
        # T33: jede Quelle bekommt eine eigene Zeile — uebersprungene
        # Quellen bleiben mit ihrem Grund sichtbar.
        self.summary_tree.delete(*self.summary_tree.get_children())
        for quelle, status, gefunden, neu, grund in self.presenter.crawl_summary_rows(
            report
        ):
            # T66: Skip-Gruende enthalten oft ganze URLs und waeren in der
            # Zelle mitten im Wort abgeschnitten; die Kuerzung endet sichtbar.
            self.summary_tree.insert(
                "",
                "end",
                values=(quelle, status, gefunden, neu, _kurzer_text(grund, 34)),
            )
        self.results_tree.delete(*self.results_tree.get_children())
        # T35: Die Uebernahme-Bilanz des Presenters fuehrt je Stelle ihren
        # Eimer in genau der Reihenfolge, die hier abgelaufen wird.
        adoption = self.presenter.last_crawl_adoption()
        buckets = adoption.buckets if adoption is not None else ()
        bucket_index = 0
        for source_report in report.reports:
            for job in source_report.jobs:
                bucket = buckets[bucket_index] if bucket_index < len(buckets) else ""
                bucket_index += 1
                if bucket == BUCKET_CREATED:
                    flag = "übernommen"
                elif bucket == BUCKET_KNOWN:
                    flag = "bereits beworben" if job.applied else "schon bekannt"
                elif bucket == BUCKET_UNMATCHED:
                    flag = "nicht übernommen (kein Treffer)"
                elif bucket == BUCKET_EXCLUDED:
                    flag = "nicht übernommen (Stellenart)"
                else:
                    flag = "bereits beworben" if job.applied else "—"
                self.results_tree.insert(
                    "",
                    "end",
                    values=(
                        job.normalized.title,
                        job.normalized.company or "—",
                        job.normalized.location or "—",
                        "TREFFER" if job.matched else "—",
                        job.match_reason,
                        flag,
                    ),
                )
        status = "Abgebrochen." if report.aborted else "Fertig."
        sources_ok, sources_skipped = self.presenter.crawl_summary_counts(report)
        foreign_notice = self.presenter.crawl_foreign_notice(report)
        adoption_notice = f" {adoption.summary_text()}." if adoption is not None else ""
        self.progress_label.configure(
            text=(
                f"{status} {sources_ok} Quellen ok, {sources_skipped} übersprungen, "
                f"{report.found_total} gefunden, "
                f"{report.interesting_total} Profil-Treffer, "
                f"{report.new_total} neue."
                + (f" {foreign_notice}." if foreign_notice else "")
                + adoption_notice
            )
        )
        # T52: Die mehrzeilige Zusammenfassung mit Uebernahme-Bilanz und
        # handlungsfaehigen Hinweisen steht im gut sichtbaren Hinweisbereich,
        # damit die kleine Fortschrittszeile nicht die einzige Rueckmeldung ist.
        guidance = self.presenter.crawl_guidance(
            report, self.presenter.list_sources()
        )
        self._show_crawl_notice(
            self.presenter.crawl_result_notice(report, adoption, guidance)
        )
        self.refresh_sources()
        # T35: Die Jobliste enthaelt die neu uebernommenen Stellen sofort.
        self.master_app.refresh_applications()

    def abort_crawl(self) -> None:
        """Fordert den Abbruch des laufenden Crawls an (thread-sicher)."""
        self.presenter.abort_crawl()
        self._set_progress("Abbruch angefordert…")

    def _toggle_adopt_only(self) -> None:
        """Schreibt den Checkbox-Schalter in die Presenter-Einstellung (T35)."""
        try:
            self.presenter.set_crawl_adopt_only_matched(
                bool(self.adopt_only_var.get())
            )
        except Exception as exc:  # Grenzadapter: Einstellungsfehler sichtbar
            self.master_app.show_error("Crawl-Einstellung", exc)
            self.adopt_only_var.set(self.presenter.crawl_adopt_only_matched())

    def _toggle_job_types(self) -> None:
        """Schreibt die Stellenart-Häkchen in die Presenter-Einstellung (T55).

        Fehlgeschlagene Schreibversuche werden gemeldet und die Häkchen auf
        die zuletzt gespeicherte Einstellung zurückgesetzt, damit die Anzeige
        nie eine andere Übernahme verspricht als die Datei enthält.
        """
        selected = tuple(
            name for name, var in self.job_type_vars.items() if bool(var.get())
        )
        try:
            self.presenter.set_crawl_excluded_job_types(selected)
        except Exception as exc:  # Grenzadapter: Einstellungsfehler sichtbar
            self.master_app.show_error("Crawl-Einstellung Stellenarten", exc)
            try:
                stored = self.presenter.crawl_excluded_job_types()
            except Exception:  # Grenzadapter: Datei weiterhin unlesbar
                stored = DEFAULT_EXCLUDED_JOB_TYPES
            for name, var in self.job_type_vars.items():
                var.set(name in stored)

    def _on_close(self) -> None:
        """Markiert den Bereich als geschlossen; ein laufender Crawl bricht ab."""
        self._closed = True
        if self._crawling:
            self.presenter.abort_crawl()
        self.destroy()

class NewSourceDialog(ctk.CTkToplevel):
    """Kleine Maske fuer eine neue Quelle mit beschrifteten Feldern (T66).

    Name und URL stehen je in einem eigenen, beschrifteten Feld mit
    Platzhalter, der Quellentyp ist eine beschriftete Auswahl aus den
    bekannten Typen. Die Quelle entsteht erst durch den Klick auf
    'Anlegen'; Fehler erscheinen als Text in der Maske statt als zusätzlicher
    Dialog.

    Args:
        master: Elternfenster der Maske.
        presenter: Presenter fuer das Anlegen der Quelle.
        on_created: Wird nach dem Anlegen mit der URL der Quelle gerufen.
    """

    def __init__(
        self,
        master: tk.Misc,
        presenter: CockpitPresenter,
        *,
        on_created: Callable[[str], None],
    ) -> None:
        """Baut die Maske mit leeren Feldern und Platzhaltern auf."""
        super().__init__(master)
        self._presenter = presenter
        self._on_created = on_created
        self.title("Neue Quelle")
        self.geometry("440x260")
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=16, pady=(14, 8))
        body.grid_columnconfigure(1, weight=1)

        self._name = self._feld(
            body, 0, "Name", "z. B. Greenhouse – Acme Corp"
        )
        self._url = self._feld(
            body, 1, "URL", "https://karriere.beispiel.de/stellen"
        )

        ctk.CTkLabel(
            body,
            text="Typ",
            font=ctk.CTkFont(size=12),
            anchor="w",
        ).grid(row=2, column=0, sticky="w", padx=(0, 10), pady=(0, 8))
        typ_zeile = ctk.CTkFrame(body, fg_color="transparent")
        typ_zeile.grid(row=2, column=1, sticky="w", pady=(0, 8))
        self._type = ctk.CTkOptionMenu(
            typ_zeile, values=sorted(KNOWN_SOURCE_TYPES), width=160
        )
        self._type.set("html_list" if "html_list" in KNOWN_SOURCE_TYPES else
                       sorted(KNOWN_SOURCE_TYPES)[0])
        self._type.pack(side="left")
        ctk.CTkLabel(
            typ_zeile,
            text="bestimmt, wie die Seite gelesen wird",
            text_color=("gray35", "gray65"),
            font=ctk.CTkFont(size=11),
        ).pack(side="left", padx=(8, 0))

        self._status = ctk.CTkLabel(
            body,
            text="",
            text_color="#c1440e",
            anchor="w",
            justify="left",
            wraplength=360,
            font=ctk.CTkFont(size=11),
        )
        self._status.grid(row=3, column=0, columnspan=2, sticky="w", pady=(2, 0))

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(fill="x", padx=16, pady=(0, 14))
        buttons.grid_columnconfigure(0, weight=1)
        ctk.CTkButton(
            buttons,
            text="Abbrechen",
            width=110,
            fg_color="#39414d",
            hover_color="#45505e",
            command=self.destroy,
        ).grid(row=0, column=1, padx=(0, 8))
        ctk.CTkButton(
            buttons, text="Anlegen", width=120, command=self._anlegen
        ).grid(row=0, column=2)

    def _feld(
        self,
        parent: ctk.CTkFrame,
        zeile: int,
        beschriftung: str,
        platzhalter: str,
    ) -> ctk.CTkEntry:
        """Setzt eine Beschriftung und ein Eingabefeld in eine Tabellenzeile.

        Args:
            parent: Rahmen, in den die Zeile gesetzt wird.
            zeile: Tabellenzeile von Beschriftung und Feld.
            beschriftung: Text links neben dem Feld.
            platzhalter: Hinweis im noch leeren Feld.

        Returns:
            Das angelegte Eingabefeld.
        """
        ctk.CTkLabel(
            parent,
            text=beschriftung,
            font=ctk.CTkFont(size=12),
            anchor="w",
        ).grid(row=zeile, column=0, sticky="w", padx=(0, 10), pady=(0, 8))
        feld = ctk.CTkEntry(
            parent,
            width=250,
            placeholder_text=platzhalter,
            font=ctk.CTkFont(size=12),
        )
        feld.grid(row=zeile, column=1, sticky="ew", pady=(0, 8))
        return feld

    def _anlegen(self) -> None:
        """Legt die Quelle an und meldet Fehler als Text in der Maske."""
        name = self._name.get().strip()
        url = self._url.get().strip()
        if not name or not url:
            self._status.configure(text="Bitte Name und URL ausfüllen.")
            return
        quelle = call_guarded(
            "Quelle anlegen",
            lambda: self._presenter.create_source(name, url, self._type.get()),
            lambda exc: self._status.configure(text=f"Quelle anlegen: {exc}"),
        )
        if quelle is None:
            return
        self.destroy()
        self._on_created(url)


class SourceEditDialog(ctk.CTkToplevel):
    """Bearbeitungsformular für eine bestehende Quelle (T36).

    Speichert Name, Karriereseite, Typ, technischen Endpunkt, Notiz, Pause
    und die Aktiv-Schaltfläche über den Presenter. Kategorie, Hinweis und die
    Such-URL-Vorlage sind Katalogfelder und werden hier nur angezeigt, damit
    ein späterer Katalogimport sie nicht verliert oder überschreibt.

    Args:
        master: Elternfenster des Dialogs.
        presenter: Presenter für die Aktualisierung der Quelle.
        source: Die zu bearbeitende Quelle.
        on_saved: Wird nach erfolgreichem Speichern aufgerufen, meist die
            Aktualisierung der Quellenliste.
    """

    def __init__(
        self,
        master: tk.Misc,
        presenter: CockpitPresenter,
        source: JobSource,
        *,
        on_saved: Callable[[], None] | None = None,
    ) -> None:
        """Baut das Formular mit den aktuellen Werten der Quelle auf."""
        super().__init__(master)
        self._presenter = presenter
        self._source = source
        self._on_saved = on_saved
        self.title(f"Quelle bearbeiten — {source.name}")
        self.geometry("580x520")
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14, pady=12)
        self._name = self._field(body, "Name", source.name)
        self._url = self._field(
            body, "Karriereseite (Basis-URL)", source.base_url or ""
        )
        self._endpoint = self._field(
            body, "Endpunkt (technische Abfrage-URL)", source.endpoint or ""
        )
        self._notes = self._field(body, "Notiz", source.notes or "")

        type_row = ctk.CTkFrame(body, fg_color="transparent")
        type_row.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(type_row, text="Typ").pack(side="left", padx=(0, 6))
        self._type = ctk.CTkOptionMenu(
            type_row, values=sorted(KNOWN_SOURCE_TYPES), width=150
        )
        self._type.set(source.source_type)
        self._type.pack(side="left")
        ctk.CTkLabel(type_row, text="Pause pro Host (Sekunden, min. 2)").pack(
            side="left", padx=(16, 6)
        )
        self._pause = ctk.CTkEntry(type_row, width=70)
        self._pause.insert(0, str(source.request_pause_seconds))
        self._pause.pack(side="left")

        self._enabled = ctk.CTkCheckBox(body, text="Quelle ist aktiv")
        if source.enabled:
            self._enabled.select()
        self._enabled.pack(anchor="w", pady=(4, 6))
        ctk.CTkLabel(
            body,
            text=(
                f"Kategorie: {source.kategorie or '—'}\n"
                f"Hinweis: {source.hinweis or '—'}\n"
                f"Such-URL-Vorlage: {source.search_url_template or '—'}\n"
                "Diese drei Felder pflegt der Quellenkatalog."
            ),
            justify="left",
            wraplength=540,
            text_color=("gray35", "gray65"),
        ).pack(anchor="w", pady=(0, 6))
        self._status = ctk.CTkLabel(
            body, text="", text_color="#c0392b", justify="left", wraplength=540
        )
        self._status.pack(anchor="w", pady=(4, 0))
        actions = ctk.CTkFrame(body, fg_color="transparent")
        actions.pack(fill="x", pady=(10, 0))
        ctk.CTkButton(actions, text="Speichern", command=self._save).pack(
            side="left"
        )
        ctk.CTkButton(actions, text="Abbrechen", command=self.destroy).pack(
            side="left", padx=8
        )

    @staticmethod
    def _field(parent: ctk.CTkFrame, label: str, value: str) -> ctk.CTkEntry:
        """Beschriftetes Eingabefeld mit Vorbelegung.

        Args:
            parent: Rahmen für das Feld.
            label: Beschriftung.
            value: Anfangswert.

        Returns:
            Das Eingabefeld.
        """
        ctk.CTkLabel(parent, text=label).pack(anchor="w")
        entry = ctk.CTkEntry(parent, width=540)
        entry.insert(0, value)
        entry.pack(fill="x", pady=(0, 6))
        return entry

    def _save(self) -> None:
        """Speichert die Eingaben; Formelfehler bleiben als Meldung im Dialog."""
        source_id = self._source.id
        if source_id is None:
            self._status.configure(
                text="Diese Quelle ist nicht gespeichert — Speichern unmöglich."
            )
            return
        try:
            pause = float(self._pause.get().strip().replace(",", "."))
        except ValueError:
            self._status.configure(
                text="Pause muss eine Zahl in Sekunden sein, mindestens 2."
            )
            return
        try:
            self._presenter.update_source(
                source_id,
                name=self._name.get().strip(),
                base_url=self._url.get().strip(),
                source_type=self._type.get(),
                request_pause_seconds=pause,
                endpoint=self._endpoint.get().strip(),
                notes=self._notes.get().strip(),
            )
            self._presenter.set_source_enabled(
                source_id, bool(self._enabled.get())
            )
        except _USER_FACING_ERRORS as exc:
            self._status.configure(text=str(exc))
            return
        if self._on_saved is not None:
            self._on_saved()
        self.destroy()

class SourceCatalogImportPanel(ctk.CTkFrame):
    """T37-Reiter 'Quellenkatalog': Katalog einspielen und frei geben.

    Bietet dieselben beiden Aktionen wie der Quellenbereich (T36): den
    Quellenkatalog erst nach Vorschau und Bestätigung einspielen und alle
    automatischen Katalogquellen auf einmal freigeben. Geschrieben wird
    ausschliesslich ueber den Presenter; neue Quellen bleiben bis zur
    Freigabe 'vorgeschlagen' und nutzer gepflegte Felder unveraendert.
    """

    def __init__(
        self, master: SectionContainer, parent: ctk.CTkFrame | None = None
    ) -> None:
        """Baut den Reiter mit den zwei Katalogaktionen.

        Args:
            master: Bereichsrahmen mit Presenter des Hauptfensters.
            parent: Optionaler Rahmen, in dem das Panel tatsaechlich liegt
                (T37: Reiter im Importbereich). ``master`` stellt weiterhin
                ``master_app`` und den Presenter bereit.
        """
        super().__init__(parent if parent is not None else master,
                         corner_radius=0)
        self.master_app = master.master_app
        self.presenter = master.presenter

        self.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            self,
            text=(
                "Der Quellenkatalog ergänzt die Quellenliste um alle "
                "portablen Karriereportale. Automatische Quellen stehen "
                "danach auf 'vorgeschlagen' und werden erst nach der "
                "Freigabe gecrawlt."
            ),
            justify="left",
            wraplength=640,
            text_color=("gray35", "gray65"),
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(12, 6))
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.grid(row=1, column=0, sticky="w", padx=12, pady=(2, 6))
        ctk.CTkButton(
            actions, text="Katalog importieren", command=self.import_catalog
        ).pack(side="left", padx=(0, 8))
        ctk.CTkButton(
            actions,
            text="Alle automatischen Quellen freigeben",
            command=self.approve_auto_sources,
        ).pack(side="left")
        self.catalog_status = ctk.CTkLabel(
            self, text="", justify="left", wraplength=640,
            text_color=("gray35", "gray65"),
        )
        self.catalog_status.grid(row=2, column=0, sticky="w", padx=12,
                                 pady=(2, 12))

    def import_catalog(self) -> None:
        """Zeigt die Vorschau des Quellenkatalogs und importiert nach Bestätigung.

        Die Vorschau liest nur und ändert nichts; geschrieben wird erst nach
        dem Bestätigen. Reihenfolge und Presenter-Aufrufe entsprechen dem
        Quellenbereich (T36).
        """
        try:
            preview = self.presenter.preview_source_catalog()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Quellenkatalog lesen", exc)
            return
        confirmed = messagebox.askyesno(
            "Quellenkatalog importieren",
            (
                f"Katalog: {self.presenter.source_catalog_path}\n\n"
                f"Neu angelegt: {len(preview.new_names)}\n"
                f"Nachgezogen: {len(preview.changed_names)}\n"
                f"Unverändert: {len(preview.unchanged_names)}\n"
                f"Davon automatisch crawlbbar: {len(preview.automatic_names)}\n\n"
                "Neue Quellen stehen auf 'vorgeschlagen' und werden erst nach "
                "der Freigabe gecrawlt. Von dir geänderte Felder wie Name, "
                "URL, Notiz oder Freigabe bleiben erhalten."
            ),
            parent=self.winfo_toplevel(),
        )
        if not confirmed:
            return
        try:
            result = self.presenter.import_source_catalog()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Quellenkatalog importieren", exc)
            return
        self.catalog_status.configure(
            text=(
                f"Katalog: {len(result.created)} neu, "
                f"{len(result.updated)} nachgezogen, "
                f"{len(result.unchanged)} unverändert."
            )
        )

    def approve_auto_sources(self) -> None:
        """Gibt nach einer Sicherheitsabfrage alle automatischen Quellen frei.

        Freigegeben werden nur Bestandquellen, die einem Katalogeintrag mit
        'automatisch' zugeordnet sind; manuelle Portale bleiben unberührt.
        """
        try:
            preview = self.presenter.preview_source_catalog()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Quellenkatalog lesen", exc)
            return
        if not messagebox.askyesno(
            "Automatische Quellen freigeben",
            (
                f"{len(preview.automatic_names)} Katalogquellen sind als "
                "automatisch markiert.\n\n"
                "Nach der Freigabe dürfen sie gecrawlt werden; robots.txt, "
                "Pause und die Nutzungsbedingungen der Seite sind dabei weiter "
                "zu beachten. Manuelle Quellen bleiben unverändert."
            ),
            parent=self.winfo_toplevel(),
        ):
            return
        try:
            count = self.presenter.approve_all_auto_sources()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Automatische Quellen freigeben", exc)
            return
        self.catalog_status.configure(
            text=f"{count} automatische Quellen freigegeben."
        )
