"""Der Einstellungs-Bereich fuer die LLM-Anbindung (T56, T62).

Seit der Aufteilung in T62 stehen diese Klassen in einem eigenen Modul
(zuvor ``ui/app.py``). Der Bereich pflegt die Anbieterprofile ueber den
Presenter und prueft die Verbindung in einem Hintergrundthread, damit die
Oberflaeche bei einem langsamen Endpunkt nicht steht; Ergebnisse laufen
ueber ``after`` zurueck in den UI-Thread.
"""

from __future__ import annotations

import threading
from tkinter import messagebox

import customtkinter as ctk

from jobcockpit.llm.profile_settings import (
    KNOWN_TASKS,
    TASK_LABELS,
    TASK_OFF,
    ProviderKind,
    WebReaderSettings,
)
from jobcockpit.ui.common import LOGGER, SectionContainer, _USER_FACING_ERRORS
from jobcockpit.ui.presenter import (
    COST_CLASS_LABELS,
    PROVIDER_KIND_LABELS,
    LlmConnectionReport,
    LlmProviderDraft,
)


class LlmProviderEditDialog(ctk.CTkToplevel):
    """Dialog zum Anlegen oder Bearbeiten eines LLM-Anbieters (T56).

    Der Eintrag wird ueber den Presenter geprueft, bevor er uebernommen wird;
    eine ungueltige Angabe bleibt sichtbar und der Dialog offen, damit der
    Nutzer den Feldnamen sieht, statt dass das Speichern spaeter scheitert.
    """

    def __init__(
        self,
        master: ctk.CTkFrame,
        section: "LlmSettingsSection",
        draft: LlmProviderDraft | None,
        index: int,
    ) -> None:
        """Baut die Maske und setzt die Felder des vorhandenen Anbieters.

        Args:
            master: Rahmen, dem der Dialog untergeordnet wird.
            section: Einstellungsbereich, der den Eintrag uebernimmt.
            draft: vorhandener Anbieter, None fuer einen neuen.
            index: Position des Anbieters in der Liste des Bereichs.
        """
        super().__init__(master)
        self.section = section
        self.presenter = section.presenter
        self._draft = draft
        self._index = index
        self.name_entry: ctk.CTkEntry
        self.url_entry: ctk.CTkEntry
        self.model_entry: ctk.CTkEntry
        self.key_entry: ctk.CTkEntry
        self.kind_menu: ctk.CTkOptionMenu
        self.cost_menu: ctk.CTkOptionMenu
        self.title("LLM-Anbieter" if draft is None else f"Anbieter '{draft.name}'")
        self.transient(self.master)
        self._build()
        self._on_kind_change(self.kind_menu.get())
        self.after(60, self.name_entry.focus_set)

    def _build(self) -> None:
        """Erzeugt die Felder, die Kosten- und Art-Auswahl und die Knopfe."""
        draft = self._draft
        grid = ctk.CTkFrame(self, fg_color="transparent")
        grid.pack(padx=16, pady=(14, 6), fill="both", expand=True)
        rows: tuple[tuple[str, str], ...] = (
            ("Name", draft.name if draft else ""),
            ("Basis-URL", draft.base_url if draft else ""),
            ("Modell", draft.model if draft else ""),
            ("Schlüssel-Variable", draft.api_key_env if draft else ""),
        )
        entries = [
            self._entry_row(grid, position, label, value)
            for position, (label, value) in enumerate(rows)
        ]
        self.name_entry, self.url_entry, self.model_entry, self.key_entry = entries
        ctk.CTkLabel(grid, text="Art", anchor="w").grid(
            row=len(rows), column=0, sticky="w", padx=(0, 8), pady=4
        )
        self.kind_menu = ctk.CTkOptionMenu(
            grid,
            values=list(PROVIDER_KIND_LABELS),
            command=self._on_kind_change,
        )
        self.kind_menu.set(draft.kind if draft else PROVIDER_KIND_LABELS[0])
        self.kind_menu.grid(row=len(rows), column=1, sticky="ew", pady=4)
        ctk.CTkLabel(grid, text="Kostenklasse", anchor="w").grid(
            row=len(rows) + 1, column=0, sticky="w", padx=(0, 8), pady=4
        )
        self.cost_menu = ctk.CTkOptionMenu(grid, values=list(COST_CLASS_LABELS))
        self.cost_menu.set(draft.cost_class if draft else COST_CLASS_LABELS[-1])
        self.cost_menu.grid(row=len(rows) + 1, column=1, sticky="ew", pady=4)
        grid.grid_columnconfigure(1, weight=1)
        self.hint_label = ctk.CTkLabel(
            self,
            text=(
                "'openai_compatible' braucht Basis-URL und Modell, "
                "'opencode' spricht die lokale OpenCode-CLI an."
            ),
            justify="left",
            wraplength=460,
            text_color=("gray35", "gray65"),
        )
        self.hint_label.pack(padx=16, pady=(2, 4), anchor="w")
        self.error_label = ctk.CTkLabel(
            self,
            text="",
            text_color="#c0392b",
            justify="left",
            wraplength=460,
        )
        self.error_label.pack(padx=16, pady=(0, 4), anchor="w")
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.pack(padx=16, pady=(0, 14))
        ctk.CTkButton(actions, text="Übernehmen", command=self.apply).pack(
            side="left", padx=(0, 8)
        )
        ctk.CTkButton(actions, text="Abbrechen", command=self.destroy).pack(side="left")

    @staticmethod
    def _entry_row(grid: ctk.CTkFrame, row: int, label: str, value: str) -> ctk.CTkEntry:
        """Baut eine Beschriftung mit Eingabefeld in der gegebenen Zeile.

        Args:
            grid: Rahmen, in dem die Zeile liegt.
            row: Zeilenindex im Rahmen.
            label: Beschriftung links.
            value: Vorbelegung des Feldes.

        Returns:
            Das angelegte Eingabefeld.
        """
        ctk.CTkLabel(grid, text=label, anchor="w").grid(
            row=row, column=0, sticky="w", padx=(0, 8), pady=4
        )
        entry = ctk.CTkEntry(grid, width=320)
        entry.insert(0, value)
        entry.grid(row=row, column=1, sticky="ew", pady=4)
        return entry

    def _on_kind_change(self, kind: str) -> None:
        """Schaltet URL- und Schluesselfeld fuer die OpenCode-Art ab (T56).

        Args:
            kind: gewaehlte Anbieterart.
        """
        state = "disabled" if kind == ProviderKind.OPENCODE.value else "normal"
        self.url_entry.configure(state=state)
        self.key_entry.configure(state=state)

    def _draft_from_fields(self) -> LlmProviderDraft:
        """Liest die Maske als Anbieterentwurf (T56).

        Returns:
            Entwurf mit den Feldinhalten, ohne Pruefung.
        """
        return LlmProviderDraft(
            name=self.name_entry.get(),
            kind=self.kind_menu.get(),
            base_url=self.url_entry.get(),
            model=self.model_entry.get(),
            api_key_env=self.key_entry.get(),
            cost_class=self.cost_menu.get(),
        )

    def apply(self) -> None:
        """Prueft den Entwurf und uebergibt ihn an den Einstellungsbereich."""
        draft = self._draft_from_fields()
        if self.section.has_other_provider_named(draft.name, self._index):
            self.error_label.configure(
                text=f"Einen Anbieter namens '{draft.name}' gibt es schon."
            )
            return
        problem = self.presenter.llm_provider_check(draft)
        if problem:
            self.error_label.configure(text=problem)
            return
        self.section.accept_provider(draft, self._index)
        self.destroy()


class LlmSettingsSection(ctk.CTkFrame):
    """Bereich 'Einstellungen': LLM-Anbieter und ihre Aufgaben (T56).

    Der Bereich zeigt die Anbieter der Profildatei; fehlt dort jeder Anbieter,
    die Vorschläge aus der Umgebung. Je Aufgabe wird ein Anbieter oder 'aus'
    gewählt, und jeder Anbieter lässt sich in einem Hintergrundthread auf
    Erreichbarkeit prüfen. Der Bereich schreibt nichts, bis Speichern gedrückt
    wird.
    """

    def __init__(
        self, master: SectionContainer, parent: ctk.CTkFrame | None = None
    ) -> None:
        """Baut den Bereich auf und lädt die aktuellen Einstellungen.

        Args:
            master: Bereichsrahmen mit Presenter des Hauptfensters.
            parent: Optionaler Rahmen, in dem der Bereich tatsächlich liegt
                (T65: Reiter des Verwaltungsbereichs); None nimmt ``master``.
        """
        super().__init__(parent if parent is not None else master,
                         corner_radius=0)
        self.master_app = master.master_app
        self.presenter = master.presenter
        self._closed = False
        self._testing = False
        self._providers: list[LlmProviderDraft] = []
        self._provider_widgets: list[ctk.CTkFrame] = []
        self._task_menus: dict[str, ctk.CTkOptionMenu] = {}
        self._task_costs: dict[str, ctk.CTkLabel] = {}
        self._build()
        self.reload_settings()

    def _build(self) -> None:
        """Erzeugt Hinweis, Anbieterliste, Aufgabenzone und Aktionszeile."""
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.hint_label = ctk.CTkLabel(
            self,
            text=(
                "LLM-Anbieter anlegen und jeder Aufgabe zuweisen. Ein Anbieter "
                "wird erst mit 'Speichern' in die Profildatei geschrieben; "
                "steht eine Aufgabe auf 'aus', fragt diese Funktion kein LLM."
            ),
            justify="left",
            wraplength=700,
            text_color=("gray35", "gray65"),
        )
        self.hint_label.grid(row=0, column=0, sticky="w", padx=14, pady=(12, 4))
        self.provider_frame = ctk.CTkScrollableFrame(self, label_text="Anbieter")
        self.provider_frame.grid(row=1, column=0, sticky="nsew", padx=14, pady=4)
        self.provider_frame.grid_columnconfigure(0, weight=1)
        self.task_frame = ctk.CTkFrame(self)
        self.task_frame.grid(row=2, column=0, sticky="ew", padx=14, pady=4)
        self.task_frame.grid_columnconfigure(2, weight=1)
        self._build_web_reader()
        self.actions = ctk.CTkFrame(self, fg_color="transparent")
        self.actions.grid(row=4, column=0, sticky="ew", padx=10, pady=(4, 10))
        ctk.CTkButton(self.actions, text="Neuer Anbieter", command=self.add_provider).pack(
            side="left", padx=4
        )
        ctk.CTkButton(self.actions, text="Speichern", command=self.save).pack(
            side="left", padx=4
        )
        ctk.CTkButton(self.actions, text="Neu laden", command=self.reload_settings).pack(
            side="left", padx=4
        )
        self.status_label = ctk.CTkLabel(
            self.actions,
            text="",
            justify="left",
            text_color=("gray35", "gray65"),
        )
        self.status_label.pack(side="left", padx=12)

    def _build_web_reader(self) -> None:
        """Erzeugt die Abteilung 'KI-Webleser' (T71).

        Der Webleser holt Seiten, die der eigene Crawler nicht erreichen;
        darum erklaert der Hinweistext in normalem Deutsch, was passiert und
        was der Leser kostet. Standard ist aus.
        """
        self.web_reader_frame = ctk.CTkFrame(self)
        self.web_reader_frame.grid(row=3, column=0, sticky="ew", padx=14, pady=4)
        self.web_reader_frame.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            self.web_reader_frame,
            text="KI-Webleser (Seiten lesen, die der eigene Crawler nicht erreicht)",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 2))
        self.web_reader_enabled = ctk.CTkSwitch(
            self.web_reader_frame, text="aktiv"
        )
        self.web_reader_enabled.grid(row=1, column=0, sticky="w", padx=8, pady=4)
        ctk.CTkLabel(self.web_reader_frame, text="Pfad").grid(
            row=2, column=0, sticky="w", padx=8, pady=4
        )
        self.web_reader_command_entry = ctk.CTkEntry(
            self.web_reader_frame,
            width=320,
            placeholder_text="leer lassen: das Programm sucht selbst",
        )
        self.web_reader_command_entry.grid(row=2, column=1, sticky="ew", pady=4)
        ctk.CTkButton(
            self.web_reader_frame,
            text="Pfad prüfen",
            width=110,
            command=self.test_web_reader_path,
        ).grid(row=2, column=2, padx=8, pady=4)
        ctk.CTkLabel(self.web_reader_frame, text="Tageslimit").grid(
            row=3, column=0, sticky="w", padx=8, pady=4
        )
        self.web_reader_limit_entry = ctk.CTkEntry(
            self.web_reader_frame, width=70
        )
        self.web_reader_limit_entry.grid(row=3, column=1, sticky="w", pady=4)
        ctk.CTkLabel(self.web_reader_frame, text="Suchen pro Tag").grid(
            row=3, column=2, sticky="e", padx=8, pady=4
        )
        self.web_reader_search_limit_entry = ctk.CTkEntry(
            self.web_reader_frame, width=70
        )
        self.web_reader_search_limit_entry.grid(row=3, column=3, sticky="w", pady=4)
        ctk.CTkButton(
            self.web_reader_frame,
            text="Webleser speichern",
            width=150,
            command=self.save_web_reader,
        ).grid(row=3, column=4, padx=8, pady=4)
        ctk.CTkLabel(
            self.web_reader_frame,
            text=(
                "Der Webleser schickt nur die Adresse dieser einen Seite an "
                "Codex; die Seite selbst holt OpenAI auf dessen eigenen "
                "Servern ab. Das kostet Codex-Kontingent: rund 1 bis 2 "
                "Minuten und mehrere zehntausend Fensterzeichen pro Seite. "
                "Er ersetzt nicht die Nutzungsbedingungen der Portale und ist "
                "standardmäßig aus."
            ),
            justify="left",
            wraplength=640,
            text_color=("gray35", "gray65"),
        ).grid(row=4, column=0, columnspan=5, sticky="w", padx=8, pady=(4, 8))
        ctk.CTkLabel(
            self.web_reader_frame,
            text=(
                "Suchen pro Tag: so oft darf die Linkliste ein Portal nach "
                "Stellen durchsuchen lassen. Die Suche schickt nur "
                "Suchbegriffe, Suchort und die Portaladresse an Codex; "
                "Fundstellen sind ungeprüft und werden einzeln übernommen. "
                "Das Suchlimit zählt getrennt vom Leselimit."
            ),
            justify="left",
            wraplength=640,
            text_color=("gray35", "gray65"),
        ).grid(row=5, column=0, columnspan=5, sticky="w", padx=8, pady=(0, 8))

    # --- Laden und Anzeigen -------------------------------------------------

    def reload_settings(self) -> None:
        """Laedt Anbieter, Aufgaben und Webleser aus der Profildatei neu."""
        try:
            provider_rows = self.presenter.llm_provider_rows()
            task_rows = self.presenter.llm_task_rows()
            web_reader = self.presenter.web_reader_rows()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("LLM-Einstellungen laden", exc)
            return
        self._providers = [
            LlmProviderDraft(
                name=row.name,
                kind=row.kind,
                base_url=row.base_url,
                model=row.model,
                api_key_env=row.api_key_env,
                cost_class=row.cost_class,
            )
            for row in provider_rows
        ]
        self._show_status(f"Datei: {self.presenter.llm_settings_path}")
        self._rebuild_providers()
        self._rebuild_tasks({row.name: row.model for row in task_rows})
        self._show_web_reader(web_reader)

    def _show_web_reader(self, settings: WebReaderSettings) -> None:
        """Belegt die Webleser-Felder mit den gespeicherten Einstellungen."""
        if settings.enabled:
            self.web_reader_enabled.select()
        else:
            self.web_reader_enabled.deselect()
        self.web_reader_command_entry.delete(0, "end")
        self.web_reader_command_entry.insert(0, settings.command or "")
        self.web_reader_limit_entry.delete(0, "end")
        self.web_reader_limit_entry.insert(0, str(settings.daily_limit))
        self.web_reader_search_limit_entry.delete(0, "end")
        self.web_reader_search_limit_entry.insert(
            0, str(settings.search_daily_limit)
        )

    def _rebuild_providers(self) -> None:
        """Baut die Anbieterliste aus der Arbeitsliste neu auf (T56)."""
        for widget in self._provider_widgets:
            widget.destroy()
        self._provider_widgets.clear()
        if not self._providers:
            empty = ctk.CTkFrame(self.provider_frame, fg_color="transparent")
            empty.grid(row=0, column=0, sticky="ew", padx=6, pady=6)
            ctk.CTkLabel(
                empty,
                text="Noch kein Anbieter. 'Neuer Anbieter' legt einen an.",
                text_color=("gray35", "gray65"),
            ).pack(side="left")
            self._provider_widgets.append(empty)
            return
        for index, draft in enumerate(self._providers):
            row = ctk.CTkFrame(self.provider_frame)
            row.grid(row=index, column=0, sticky="ew", padx=4, pady=3)
            row.grid_columnconfigure(0, weight=1)
            detail = draft.model or "(kein Modell)"
            if draft.base_url:
                detail = f"{detail} @ {draft.base_url}"
            ctk.CTkLabel(
                row,
                text=(
                    f"{draft.name}  -  {draft.kind}  -  {detail}  -  "
                    f"{draft.cost_class}"
                ),
                anchor="w",
                justify="left",
            ).grid(row=0, column=0, sticky="ew", padx=8, pady=4)
            ctk.CTkButton(
                row,
                text="Testen",
                width=80,
                command=lambda name=draft.name: self.test_provider(name),
            ).grid(row=0, column=1, padx=4, pady=4)
            ctk.CTkButton(
                row,
                text="Bearbeiten",
                width=90,
                command=lambda position=index: self.edit_provider(position),
            ).grid(row=0, column=2, padx=4, pady=4)
            ctk.CTkButton(
                row,
                text="Entfernen",
                width=80,
                command=lambda position=index: self.remove_provider(position),
            ).grid(row=0, column=3, padx=4, pady=4)
            self._provider_widgets.append(row)

    def _rebuild_tasks(self, assignments: dict[str, str]) -> None:
        """Baut die Aufgabenzone mit einer Auswahl je Aufgabe (T56).

        Args:
            assignments: Aufgabe -> gewaehlter Anbieter oder 'aus'.
        """
        self._task_menus.clear()
        self._task_costs.clear()
        for child in self.task_frame.winfo_children():
            child.destroy()
        ctk.CTkLabel(
            self.task_frame,
            text="Aufgaben",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 2))
        names = list(self._providers_names())
        values = [TASK_OFF] + names
        for offset, task in enumerate(KNOWN_TASKS, start=1):
            ctk.CTkLabel(self.task_frame, text=TASK_LABELS.get(task, task)).grid(
                row=offset, column=0, sticky="w", padx=8, pady=4
            )
            menu = ctk.CTkOptionMenu(self.task_frame, values=values, width=180)
            wanted = assignments.get(task, TASK_OFF)
            menu.set(wanted if wanted in values else TASK_OFF)
            menu.grid(row=offset, column=1, sticky="w", padx=8, pady=4)
            cost = ctk.CTkLabel(
                self.task_frame,
                text="",
                text_color=("gray35", "gray65"),
            )
            cost.grid(row=offset, column=2, sticky="w", padx=8, pady=4)
            self._task_menus[task] = menu
            self._task_costs[task] = cost
            menu.configure(command=lambda name, t=task: self._show_task_cost(t))
            self._show_task_cost(task)

    def _show_task_cost(self, task: str) -> None:
        """Zeigt die Kostenklasse des zu einer Aufgabe gewaehlten Anbieters."""
        label = self._task_costs.get(task)
        if label is None:
            return
        chosen = self._task_menus[task].get()
        if chosen == TASK_OFF:
            label.configure(text="aus")
            return
        for draft in self._providers:
            if draft.name == chosen:
                label.configure(text=draft.cost_class)
                return
        label.configure(text="")

    def _providers_names(self) -> tuple[str, ...]:
        """Namen der Anbieter der Arbeitsliste, in Reihenfolge (T56)."""
        return tuple(draft.name for draft in self._providers)

    def has_other_provider_named(self, name: str, index: int) -> bool:
        """True, wenn ein anderer Anbieter schon so heisst (T56).

        Args:
            name: Name aus der Eingabemaske.
            index: Position des bearbeiteten Anbieters, -1 fuer einen neuen.

        Returns:
            True bei Namensdopplung.
        """
        cleaned = name.strip()
        return any(
            position != index and draft.name == cleaned
            for position, draft in enumerate(self._providers)
        )

    # --- Bearbeiten ---------------------------------------------------------

    def add_provider(self) -> None:
        """Oeffnet die Maske fuer einen neuen Anbieter."""
        LlmProviderEditDialog(self, self, None, -1)

    def edit_provider(self, index: int) -> None:
        """Oeffnet die Maske fuer den Anbieter an dieser Position.

        Args:
            index: Position in der Arbeitsliste.
        """
        if not 0 <= index < len(self._providers):
            return
        LlmProviderEditDialog(self, self, self._providers[index], index)

    def accept_provider(self, draft: LlmProviderDraft, index: int) -> None:
        """Uebernimmt einen geprueften Entwurf in die Arbeitsliste (T56).

        Args:
            draft: Anbieter aus der Eingabemaske.
            index: Position des ersetzten Anbieters, -1 fuer ein Anhaengen.
        """
        if 0 <= index < len(self._providers):
            self._providers[index] = draft
        else:
            self._providers.append(draft)
        self._show_status(f"'{draft.name}' eingetragen. Noch nicht gespeichert.")
        self._rebuild_providers()
        self._rebuild_tasks(self._current_assignments())

    def remove_provider(self, index: int) -> None:
        """Entfernt den Anbieter an dieser Position aus der Arbeitsliste.

        Args:
            index: Position in der Arbeitsliste.
        """
        if not 0 <= index < len(self._providers):
            return
        name = self._providers[index].name
        if not messagebox.askyesno(
            "Anbieter entfernen",
            f"Anbieter '{name}' aus der Liste entfernen?\n\n"
            "Gespeichert wird erst mit 'Speichern'. Aufgaben, die auf diesem "
            "Anbieter stehen, gehen dabei auf 'aus'.",
            parent=self.winfo_toplevel(),
        ):
            return
        del self._providers[index]
        self._show_status(f"'{name}' entfernt. Noch nicht gespeichert.")
        self._rebuild_providers()
        self._rebuild_tasks(self._current_assignments())

    def _current_assignments(self) -> dict[str, str]:
        """Aktuelle Auswahl je Aufgabe aus den Auswahlfeldern (T56)."""
        return {task: menu.get() for task, menu in self._task_menus.items()}

    # --- Speichern und Verbindungstest --------------------------------------

    def save(self) -> None:
        """Schreibt Anbieter und Aufgaben in die Profildatei (T56)."""
        try:
            text = self.presenter.save_llm_settings(
                self._providers, self._current_assignments()
            )
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("LLM-Einstellungen speichern", exc)
            return
        self.reload_settings()
        self._show_status(text)

    def save_web_reader(self) -> None:
        """Schreibt den KI-Webleser in die Profildatei (T71, T73)."""
        try:
            text = self.presenter.save_web_reader_settings(
                enabled=bool(self.web_reader_enabled.get()),
                command=self.web_reader_command_entry.get(),
                daily_limit=self.web_reader_limit_entry.get(),
                search_daily_limit=self.web_reader_search_limit_entry.get(),
            )
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("KI-Webleser speichern", exc)
            return
        self.reload_settings()
        self._show_status(text)

    def test_web_reader_path(self) -> None:
        """Prueft das Webleser-Pfadsfeld, ohne ein Programm zu starten (T71)."""
        try:
            result = self.presenter.test_web_reader_path(
                self.web_reader_command_entry.get()
            )
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Webleser-Pfad prüfen", exc)
            return
        self._show_status(f"Webleser-Pfad: {result.as_display_text()}")

    def test_provider(self, name: str) -> None:
        """Startet den Verbindungstest eines Anbieters im Hintergrundthread."""
        if self._testing:
            self._show_status("Der laufende Test ist noch nicht fertig.")
            return
        self._testing = True
        self._show_status(f"Prüfe Verbindung zu '{name}' ...")
        threading.Thread(
            target=self._test_worker, args=(name,), daemon=True
        ).start()

    def _test_worker(self, name: str) -> None:
        """Fragt den Anbieter im Worker-Thread und meldet sich im UI zurück."""
        try:
            report = self.presenter.test_llm_connection(name)
        except _USER_FACING_ERRORS as exc:
            self.master_app.after(0, lambda e=exc: self._test_failed(e))
            return
        except Exception as exc:  # Grenzadapter: Worker darf nicht verstummen
            LOGGER.exception("LLM-Verbindungstest '%s' fehlgeschlagen", name)
            self.master_app.after(0, lambda e=exc: self._test_failed(e))
            return
        self.master_app.after(0, lambda r=report: self._test_finished(r))

    def _test_failed(self, exc: Exception) -> None:
        """Zeigt den fehlgeschlagenen Test und gibt den Bereich frei."""
        self._testing = False
        if self._closed:
            return
        self._show_status(f"Test fehlgeschlagen: {exc}")

    def _test_finished(self, report: LlmConnectionReport) -> None:
        """Zeigt Erreichbarkeit, Dauer und Modelle des Tests an (T56).

        Args:
            report: Bericht des Verbindungstests.
        """
        self._testing = False
        if self._closed:
            return
        lines = [report.summary, report.message]
        if report.models:
            lines.append("Modelle: " + ", ".join(report.models[:8]))
        self._show_status("\n".join(lines))

    def _show_status(self, text: str) -> None:
        """Schreibt den Statustext; nach dem Schliessen des Bereichs nichts."""
        if self._closed:
            return
        self.status_label.configure(text=text)

    def _on_close(self) -> None:
        """Merkt das Schließen, damit späte Worker-Rückmeldungen verworfen werden."""
        self._closed = True
