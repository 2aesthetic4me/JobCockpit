"""Der Aktivitaets-Bereich: Protokoll der letzten Vorgaenge (T62).

Seit der Aufteilung in T62 steht dieser Bereich in einem eigenen Modul
(zuvor ``ui/app.py``). Die Eintraege kommen fertig vom Presenter; die
Zeitangabe liest ``parse_activity_timestamp`` aus dem Storage-Layer, damit
die Toleranz gegenueber Zeitzone und Sekunden nicht erneut definiert wird.
"""
from __future__ import annotations

from tkinter import ttk

import customtkinter as ctk

from jobcockpit.storage.activity import parse_activity_timestamp
from jobcockpit.ui.common import SectionContainer, _USER_FACING_ERRORS


def _format_activity_time(raw: str) -> str:
    """Formatiert einen Aktivitäts-Zeitstempel lesbar für die Log-Tabelle.

    Args:
        raw: ISO-Text oder SQLite-Zeitstempel, möglichst leer.

    Returns:
        Lokale Anzeige ``JJJJ-MM-TT HH:MM:SS``; bei unlesbarem Wert der
        Originaltext, damit kein Nachweis verschwindet.
    """
    parsed = parse_activity_timestamp(raw)
    if parsed is None:
        return raw or "—"
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S")


class ActivitySection(ctk.CTkFrame):
    """Aktivitäts-Log: wann im Cockpit etwas passiert ist.

    Die Ansicht führt die vorhandenen Nachweise zusammen - Statuswechsel,
    Crawl-Läufe und LLM-Anfragen - und zeigt sie neueste zuerst. Sie
    erfindet nichts: ohne Eintrag in den Ursprungstabellen bleibt die Liste
    leer, und Aktionen ohne eigene Tabelle (Anmeldung, Konto gelöscht)
    können hier noch nicht erscheinen.

    Args:
        master: Bereichsrahmen mit Presenter des Hauptfensters.
    """

    #: Deutsche Kurzlabels fuer die Kategorien des Aktivitaets-Stores.
    _CATEGORY_LABELS = {"status": "Status", "crawl": "Crawl", "llm": "LLM"}

    def __init__(
        self, master: SectionContainer, parent: ctk.CTkFrame | None = None
    ) -> None:
        """Baut die Log-Tabelle auf und füllt sie mit dem aktuellen Stand.

        Args:
            master: Bereichsrahmen mit Presenter des Hauptfensters.
            parent: Optionaler Rahmen, in dem der Bereich tatsächlich liegt
                (T65: Reiter des Verwaltungsbereichs); None nimmt ``master``.
        """
        super().__init__(parent if parent is not None else master,
                         corner_radius=0)
        self.master_app = master.master_app
        self.presenter = master.presenter
        self._build()
        self.refresh_activity()

    def _build(self) -> None:
        """Erzeugt Kopfzeile, Tabelle und Hinweistext."""
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(self, corner_radius=0)
        header.grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(
            header,
            text="AKTIVITÄTS-LOG",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).pack(side="left", padx=16, pady=12)
        ctk.CTkButton(
            header, text="Aktualisieren", width=130, command=self.refresh_activity
        ).pack(side="right", padx=16, pady=12)

        table_frame = ctk.CTkFrame(self, corner_radius=0)
        table_frame.grid(row=1, column=0, sticky="nsew", padx=8)
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(0, weight=1)

        columns = ("when", "category", "action", "reference", "detail")
        self.tree = ttk.Treeview(
            table_frame, columns=columns, show="headings", height=18
        )
        for column, title, width in (
            ("when", "Zeitpunkt", 180),
            ("category", "Art", 90),
            ("action", "Aktion", 150),
            ("reference", "Bezug", 280),
            ("detail", "Einzelheiten", 420),
        ):
            self.tree.heading(column, text=title)
            self.tree.column(column, width=width, anchor="w")
        self.tree.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        bar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=bar.set)

        self.hint = ctk.CTkLabel(
            self,
            text=(
                "Aufgezeichnet werden Statuswechsel, Crawl-Läufe und "
                "LLM-Anfragen aus den vorhandenen Nachweisen. Aktionen ohne "
                "eigene Tabelle (etwa Anmeldung oder gelöschte Konten) "
                "können hier noch nicht erscheinen."
            ),
            wraplength=820,
            justify="left",
        )
        self.hint.grid(row=2, column=0, sticky="w", padx=16, pady=(6, 12))

    def refresh_activity(self) -> None:
        """Lädt die neuesten Aktivitäten neu in die Tabelle."""
        try:
            entries = self.presenter.activity_entries(limit=200)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Aktivitäts-Log", exc)
            return
        self.tree.delete(*self.tree.get_children())
        for entry in entries:
            self.tree.insert(
                "",
                "end",
                values=(
                    _format_activity_time(entry.occurred_at),
                    self._CATEGORY_LABELS.get(entry.category, entry.category),
                    entry.action,
                    entry.reference,
                    entry.detail,
                ),
            )
        if not entries:
            self.hint.configure(
                text=(
                    "Bisher ist nichts aufgezeichnet: Statuswechsel, "
                    "Crawl-Läufe und LLM-Anfragen erscheinen hier, sobald "
                    "sie passiert sind."
                )
            )
