"""Der Import-Bereich: Datei-Import, Excel-Import und Reiter (T62).

Seit der Aufteilung in T62 stehen diese Bereiche in einem eigenen Modul
(zuvor ``ui/app.py``). Der Datei-Dialog prueft eine HTML/JSON-Datei ueber
den Presenter und zeigt das Ergebnis im offenen Bereich; der Excel-Dialog
waehlt Blatt und Spaltenzuordnung und uebergibt die Zeilen erst nach
Bestaetigung. Der Reiter 'Quellenkatalog' kommt aus ``sources_dialog``.
"""

from __future__ import annotations

from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import customtkinter as ctk

from jobcockpit.ingestion.excel.mapping import SHEET_SYNONYMS, SheetKind
from jobcockpit.ingestion.excel.service import ExcelImportPreview
from jobcockpit.ui.common import SectionContainer, _USER_FACING_ERRORS
from jobcockpit.ui.sources_dialog import SourceCatalogImportPanel


class ImportFileDialog(ctk.CTkFrame):
    """Bereich für den bestätigten lokalen Dateiimport (HTML/JSON)."""

    def __init__(
        self, master: SectionContainer, parent: ctk.CTkFrame | None = None
    ) -> None:
        """Erzeugt den Importbereich mit Dateiauswahl, URL und Anbieter.

        Args:
            master: Bereichsrahmen mit Zugriff auf das Hauptfenster.
            parent: Optionaler Rahmen, in dem der Dialog tatsächlich liegt
                (T37: Reiter im Importbereich). ``master`` stellt weiterhin
                ``master_app`` bereit.
        """
        super().__init__(parent if parent is not None else master,
                         corner_radius=0)
        self.master_app = master.master_app

        self.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(self, text="Datei *").grid(
            row=0, column=0, padx=(20, 10), pady=10, sticky="w"
        )
        self.path_entry = ctk.CTkEntry(self)
        self.path_entry.grid(row=0, column=1, padx=(0, 10), pady=10, sticky="ew")
        ctk.CTkButton(
            self, text="Durchsuchen…", width=110, command=self.pick_file
        ).grid(row=0, column=2, padx=(0, 20), pady=10)

        self.url = self._add_entry(1, "URL der Seite")
        self.provider = self._add_entry(2, "Quelle/Anbieter")
        self.provider.insert(0, "Dateiimport")

        ctk.CTkLabel(
            self,
            text=(
                "Es wird nur eine lokal gespeicherte Datei gelesen.\n"
                "Das Programm ruft keine Webseiten auf."
            ),
            justify="left",
            text_color=("gray35", "gray65"),
        ).grid(row=3, column=0, columnspan=3, padx=20, pady=(6, 0), sticky="w")

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=4, column=0, columnspan=3, padx=20, pady=20, sticky="e")
        ctk.CTkButton(
            buttons, text="Abbrechen", width=110, command=self.master_app.close_section
        ).pack(side="left", padx=(0, 10))
        ctk.CTkButton(
            buttons, text="Import starten", width=130, command=self.start_import
        ).pack(side="left")

        # T46: Duplikat- und Fehlermeldungen bleiben im Bereich lesbar, weil
        # der Bereich in diesen Fällen offen bleibt.
        self.status_label = ctk.CTkLabel(
            self,
            text="",
            justify="left",
            wraplength=620,
            text_color=("#c0392b", "#e07a5f"),
        )
        self.status_label.grid(
            row=5, column=0, columnspan=3, padx=20, pady=(0, 12), sticky="w"
        )

    def _add_entry(self, row: int, label: str) -> ctk.CTkEntry:
        """Setzt eine Label/Eingabe-Zeile im Raster."""
        ctk.CTkLabel(self, text=label).grid(
            row=row, column=0, padx=(20, 10), pady=10, sticky="w"
        )
        entry = ctk.CTkEntry(self)
        entry.grid(row=row, column=1, columnspan=2, padx=(0, 20), pady=10,
                   sticky="ew")
        return entry

    def pick_file(self) -> None:
        """Oeffnet die lokale Dateiauswahl (kein Netzwerkzugriff)."""
        chosen = filedialog.askopenfilename(
            parent=self.winfo_toplevel(),
            title="Gespeicherte Jobseite wählen",
            filetypes=[
                ("HTML-Dateien", "*.html *.htm"),
                ("JSON-Dateien", "*.json"),
                ("Alle Dateien", "*.*"),
            ],
        )
        if chosen:
            self.path_entry.delete(0, "end")
            self.path_entry.insert(0, chosen)

    def start_import(self) -> None:
        """Lässt den Import bestätigen und führt ihn im Presenter aus.

        T46: Der Bereich schliesst nur nach erfolgreichem Import. Bei
        Duplikat oder Fehler bleibt er offen und die Meldung steht im
        Bereich, damit der Benutzer sie lesen und korrigieren kann.
        """
        path = Path(self.path_entry.get().strip())
        if not path.name:
            messagebox.showerror(
                "Dateiimport", "Bitte zuerst eine Datei auswählen.", parent=self.winfo_toplevel()
            )
            return
        confirmed = messagebox.askyesno(
            "Dateiimport bestätigen",
            f"Folgende Datei importieren?\n\nDatei: {path}\n"
            f"URL: {self.url.get().strip() or '—'}\n"
            f"Quelle: {self.provider.get().strip() or '—'}",
            parent=self.winfo_toplevel(),
        )
        if not confirmed:
            return
        decision = self.master_app.run_file_import(
            path, self.url.get().strip(), self.provider.get().strip()
            or "Dateiimport",
        )
        if decision.close_section:
            self.master_app.close_section()
            return
        self.status_label.configure(text=decision.message)


class ExcelImportDialog(ctk.CTkFrame):
    """Phase-2-Bereich (T07): Excel-Import mit Vorschau und getrenntem Commit.

    Der Trockenlauf (Vorschau) schreibt nichts; importiert wird erst nach
    ausdrücklicher Bestätigung und nur der in der Vorschau als neu
    klassifizierte Anteil. Ueber die Mapping-Zeile kann der Nutzer die
    automatische Spaltenzuordnung je Blatt korrigieren; die Vorschau wird
    dann mit den Overrides neu berechnet.
    """

    def __init__(
        self, master: SectionContainer, parent: ctk.CTkFrame | None = None
    ) -> None:
        """Baut den Bereich auf und verdrahtet ihn mit dem Presenter des Apps.

        Args:
            master: Bereichsrahmen mit Presenter des Hauptfensters.
            parent: Optionaler Rahmen, in dem der Dialog tatsächlich liegt
                (T37: Reiter "Excel-Tabelle" im Importbereich).
        """
        super().__init__(parent if parent is not None else master,
                         corner_radius=0)
        self.master_app = master.master_app
        self.presenter = master.presenter
        self._preview: ExcelImportPreview | None = None
        self._overrides: dict[str, dict[str, str]] = {}
        self._build()

    def _build(self) -> None:
        """Erzeugt Dateizeile, Mapping-Korrektur, Vorschau-Tabelle und Importknopf."""
        self.grid_rowconfigure(3, weight=1)
        self.grid_columnconfigure(0, weight=1)

        path_row = ctk.CTkFrame(self, fg_color="transparent")
        path_row.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 4))
        path_row.grid_columnconfigure(0, weight=1)
        self.path_entry = ctk.CTkEntry(
            path_row, placeholder_text="Pfad zur .xlsx-Datei"
        )
        self.path_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ctk.CTkButton(
            path_row, text="Durchsuchen…", width=110, command=self.pick_file
        ).grid(row=0, column=1, padx=(0, 6))
        ctk.CTkButton(
            path_row, text="Vorschau", width=100, command=self.show_preview
        ).grid(row=0, column=2)

        mapping_row = ctk.CTkFrame(self, fg_color="transparent")
        mapping_row.grid(row=1, column=0, sticky="ew", padx=12, pady=(2, 4))
        ctk.CTkLabel(mapping_row, text="Mapping korrigieren:").grid(
            row=0, column=0, padx=(0, 6)
        )
        self.blatt_combo = ctk.CTkComboBox(
            mapping_row,
            values=[kind.value for kind in SheetKind],
            width=130,
            command=self._on_blatt_selected,
        )
        self.blatt_combo.set(SheetKind.BEWERBUNGEN.value)
        self.blatt_combo.grid(row=0, column=1, padx=(0, 6))
        self.feld_combo = ctk.CTkComboBox(
            mapping_row,
            values=list(SHEET_SYNONYMS[SheetKind.BEWERBUNGEN]),
            width=140,
        )
        self.feld_combo.set(next(iter(SHEET_SYNONYMS[SheetKind.BEWERBUNGEN])))
        self.feld_combo.grid(row=0, column=2, padx=(0, 6))
        self.header_entry = ctk.CTkEntry(
            mapping_row,
            width=200,
            placeholder_text="Kopfzeilentext in der Datei",
        )
        self.header_entry.grid(row=0, column=3, padx=(0, 6))
        ctk.CTkButton(
            mapping_row,
            text="Zuordnung korrigieren",
            width=160,
            command=self.apply_mapping_override,
        ).grid(row=0, column=4, padx=(0, 6))
        ctk.CTkButton(
            mapping_row,
            text="Overrides zurücksetzen",
            width=150,
            command=self.reset_mapping_overrides,
        ).grid(row=0, column=5)

        self.counts_label = ctk.CTkLabel(
            self, text="Noch keine Vorschau erstellt.", justify="left"
        )
        self.counts_label.grid(row=2, column=0, sticky="w", padx=12, pady=(2, 4))

        frame = ctk.CTkFrame(self, fg_color="transparent")
        frame.grid(row=3, column=0, sticky="nsew", padx=12, pady=4)
        frame.grid_rowconfigure(0, weight=1)
        frame.grid_columnconfigure(0, weight=1)
        self.rows_tree = ttk.Treeview(
            frame,
            columns=("sheet", "row", "decision", "reason"),
            show="headings",
            height=14,
        )
        for name, heading, width in (
            ("sheet", "Blatt", 130),
            ("row", "Zeile", 70),
            ("decision", "Entscheidung", 120),
            ("reason", "Begründung / Kurzbeschreibung", 560),
        ):
            self.rows_tree.heading(name, text=heading)
            self.rows_tree.column(name, width=width, anchor="w")
        bar = ttk.Scrollbar(frame, orient="vertical", command=self.rows_tree.yview)
        self.rows_tree.configure(yscrollcommand=bar.set)
        self.rows_tree.grid(row=0, column=0, sticky="nsew")
        bar.grid(row=0, column=1, sticky="ns")

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=4, column=0, sticky="e", padx=12, pady=(2, 12))
        ctk.CTkButton(
            buttons, text="Schließen", width=110, command=self.master_app.close_section
        ).pack(side="left", padx=(0, 8))
        self.commit_button = ctk.CTkButton(
            buttons,
            text="Import ausführen",
            width=150,
            state="disabled",
            command=self.commit_import,
        )
        self.commit_button.pack(side="left")

    def pick_file(self) -> None:
        """Oeffnet die lokale Dateiauswahl für .xlsx-Dateien."""
        chosen = filedialog.askopenfilename(
            parent=self.winfo_toplevel(),
            title="Excel-Tabelle wählen",
            filetypes=[("Excel-Dateien", "*.xlsx"), ("Alle Dateien", "*.*")],
        )
        if chosen:
            self.path_entry.delete(0, "end")
            self.path_entry.insert(0, chosen)

    def _on_blatt_selected(self, _choice: str) -> None:
        """Aktualisiert die Feld-Auswahl auf die kanonischen Felder des Blatts."""
        kind = SheetKind(self.blatt_combo.get().strip())
        self.feld_combo.configure(values=list(SHEET_SYNONYMS[kind]))
        self.feld_combo.set(next(iter(SHEET_SYNONYMS[kind])))

    def apply_mapping_override(self) -> None:
        """Uebernimmt eine manuelle Feld->Kopfzeile-Zuordnung und zeigt neu vor.

        Unbekannte Blätter, Felder oder leere Kopfzeilen werden als Meldung
        abgefangen; ein gültiger Override wird gespeichert und führt bei
        bekannter Datei sofort zu einer neuen Vorschau.
        """
        try:
            kind = SheetKind(self.blatt_combo.get().strip())
        except ValueError:
            messagebox.showerror(
                "Mapping korrigieren",
                f"Unbekanntes Blatt: {self.blatt_combo.get()!r}",
                parent=self.winfo_toplevel(),
            )
            return
        field = self.feld_combo.get().strip()
        if field not in SHEET_SYNONYMS[kind]:
            messagebox.showerror(
                "Mapping korrigieren",
                f"Unbekanntes Feld für Blatt '{kind.value}': {field!r}",
                parent=self.winfo_toplevel(),
            )
            return
        header = self.header_entry.get().strip()
        if not header:
            messagebox.showerror(
                "Mapping korrigieren",
                "Bitte den genauen Kopfzeilentext der Spalte eingeben.",
                parent=self.winfo_toplevel(),
            )
            return
        self._overrides.setdefault(kind.value, {})[field] = header
        if self.path_entry.get().strip():
            self.show_preview()
        else:
            messagebox.showinfo(
                "Mapping korrigieren",
                f"Override gespeichert: {kind.value}.{field} -> {header!r}. "
                "Er wirkt bei der nächsten Vorschau.",
                parent=self.winfo_toplevel(),
            )

    def reset_mapping_overrides(self) -> None:
        """Löscht alle manuellen Mapping-Overrides und zeigt neu vor."""
        self._overrides.clear()
        if self.path_entry.get().strip():
            self.show_preview()
        else:
            self.counts_label.configure(text="Overrides zurückgesetzt.")

    def show_preview(self) -> None:
        """Erstellt die Trockenlauf-Vorschau und füllt die Tabelle.

        Setzt dabei die aktuell gespeicherten Mapping-Overrides ein und
        zeigt die erkannte Spaltenzuordnung je Blatt an.
        """
        raw = self.path_entry.get().strip()
        if not raw:
            messagebox.showerror(
                "Excel-Import", "Bitte zuerst eine Datei auswählen.", parent=self.winfo_toplevel()
            )
            return
        try:
            preview = self.presenter.preview_excel_import(
                Path(raw), dict(self._overrides) or None
            )
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Excel-Vorschau", exc)
            return
        self._preview = preview
        self.rows_tree.delete(*self.rows_tree.get_children())
        for sheet in preview.sheets:
            for row in sheet.rows:
                self.rows_tree.insert(
                    "",
                    "end",
                    values=(
                        sheet.sheet.value,
                        row.row_number,
                        row.decision.value,
                        row.reason or row.summary,
                    ),
                )
        text = (
            f"Vorschau: {preview.new_count} neu, {preview.duplicate_count} "
            f"Dublette(n), {preview.error_count} Fehler."
        )
        for sheet in preview.sheets:
            pairs = ", ".join(
                f"{field} -> '{header}'"
                for field, header in sorted(sheet.mapping.field_to_header.items())
            )
            if pairs:
                text += f"\nMapping {sheet.sheet.value}: {pairs}"
        if preview.warnings:
            text += "\nWarnungen: " + " | ".join(preview.warnings)
        self.counts_label.configure(text=text)
        self.commit_button.configure(
            state="normal" if preview.new_count or preview.seen_rows
            or preview.verlauf_rows else "disabled"
        )

    def commit_import(self) -> None:
        """Schreibt den Vorschau-Anteil nach Bestätigung in die Datenbank."""
        if self._preview is None:
            return
        if not messagebox.askyesno(
            "Excel-Import bestätigen",
            f"Wirklich importieren?\n\nDatei: {self._preview.file_name}\n"
            f"Neue Bewerbungen: {self._preview.new_count}",
            parent=self.winfo_toplevel(),
        ):
            return
        try:
            result = self.presenter.commit_excel_import(self._preview)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Excel-Import", exc)
            return
        message = (
            f"Import fertig: {result.applications_created} Bewerbungen, "
            f"{result.events_created} Ereignisse, "
            f"{result.seen_created + result.seen_updated} Stellenhistorie."
        )
        if result.errors:
            message += "\nFehler:\n- " + "\n- ".join(result.errors)
        messagebox.showinfo("Excel-Import", message, parent=self.winfo_toplevel())
        self.master_app.refresh_applications()


class ImportSection(ctk.CTkFrame):
    """T37: ein Bereich 'Importieren' mit drei Reitern.

    Er ersetzt die beiden dauerhaften Sidebar-Knöpfe "Lokale Datei
    importieren" und "Excel-Import". Die Reiter betten die bestehenden
    Dialogklassen unveraendert ein (ExcelImportDialog, ImportFileDialog)
    und zeigen zusaetzlich die Katalogaktionen aus T36. Nach Abschluss
    schliessen die Dialoge den Bereich wie bisher ueber
    ``master_app.close_section``.
    """

    def __init__(
        self, master: SectionContainer, parent: ctk.CTkFrame | None = None
    ) -> None:
        """Erzeugt den Reiterbereich mit den drei Importangeboten.

        Args:
            master: Bereichsrahmen mit Presenter des Hauptfensters.
            parent: Optionaler Rahmen, in dem der Bereich tatsächlich liegt
                (T65: Reiter des Verwaltungsbereichs); None nimmt ``master``.
        """
        super().__init__(parent if parent is not None else master,
                         corner_radius=0)
        self.master_app = master.master_app
        self._build(master)

    def _build(self, container: SectionContainer) -> None:
        """Erzeugt das ``CTkTabview`` und bettet die Dialoge in die Reiter."""
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.tabs = ctk.CTkTabview(self)
        self.tabs.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        excel_tab = self.tabs.add("Excel-Tabelle")
        file_tab = self.tabs.add("Gespeicherte Stellenanzeige")
        catalog_tab = self.tabs.add("Quellenkatalog")

        ExcelImportDialog(container, parent=excel_tab).grid(
            row=0, column=0, sticky="nsew"
        )

        file_tab.grid_columnconfigure(0, weight=1)
        file_tab.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(
            file_tab,
            text=(
                "Eine im Browser mit Strg+S gespeicherte Stellenanzeige "
                "(.html) oder JSON-Datei als Stelle übernehmen, z. B. wenn "
                "ein Portal nicht automatisch durchsucht werden kann."
            ),
            justify="left",
            wraplength=640,
            text_color=("gray35", "gray65"),
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(12, 4))
        ImportFileDialog(container, parent=file_tab).grid(
            row=1, column=0, sticky="nsew"
        )

        catalog_tab.grid_columnconfigure(0, weight=1)
        SourceCatalogImportPanel(container, parent=catalog_tab).grid(
            row=0, column=0, sticky="nsew"
        )
