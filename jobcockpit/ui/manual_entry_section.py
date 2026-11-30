"""Bereich zur Erfassung einer Stelle (T62, T72; zuvor ``ui/app.py``).

Der Dialog sammelt die Eingaben und uebergibt sie als ``ManualEntry`` an
den Presenter; Pruefung, Persistenz und Meldung liegen im Presenter, die
Fehlergrenze bleibt beim ``SectionContainer``. ``jobcockpit.ui.app``
importiert die Klasse zurueck, damit ``from jobcockpit.ui.app import ...``
unveraendert funktioniert.

Seit T72 steht zusaetzlich der KI-Webleser bereit: Oben zeigt das Feld
"Link der Stellenanzeige" mit dem Knopf "Aus Link lesen (KI)" eine
Leseeingabe. Der Lesevorgang laeuft in einem Hintergrundthread; sein
Ergebnis fuellt die Felder des Dialogs vor und zeigt den Beleg der KI.
Gearbeitet werden kann erst nach dem Lesen, Abbrechen verwirft das
Ergebnis, und gespeichert wird ausschliesslich mit "Uebernehmen".
"""

from __future__ import annotations

import threading

import customtkinter as ctk

from jobcockpit.ui.common import LOGGER, SectionContainer, _USER_FACING_ERRORS
from jobcockpit.ui.presenter import (
    KI_WEB_READER_SOURCE,
    JobLinkPreview,
    ManualEntry,
)

#: Hinweis unter dem Leseknopf, solange der KI-Webleser deaktiviert ist (T72).
READER_OFF_HINT = "In den Einstellungen einschalten"

#: Fortschrittstext des laufenden Lesevorgangs (T72).
READ_PROGRESS_TEXT = "Seite wird gelesen, das dauert bis zu zwei Minuten ..."

#: Text des Speicherknopfs ohne KI-Vorschau (T72).
SAVE_BUTTON_TEXT = "Speichern"

#: Text des Speicherknopfs, wenn eine KI-Vorschau uebernommen wird (T72).
ADOPT_BUTTON_TEXT = "Übernehmen"


class AddApplicationDialog(ctk.CTkFrame):
    """Bereich zur manuellen und KI-unterstuetzten Erfassung einer Stelle."""

    def __init__(self, master: SectionContainer) -> None:
        """Erzeugt den Erfassungsbereich mit Presenter-Anbindung.

        Args:
            master: Bereichsrahmen mit Zugriff auf das Hauptfenster.
        """
        super().__init__(master, corner_radius=0)
        self.master_app = master.master_app
        self.presenter = master.presenter
        self._preview: JobLinkPreview | None = None
        self._read_token = 0
        self._reading = False
        self._closed = False

        self.grid_columnconfigure(1, weight=1)
        # Beschreibung und Notizen wachsen mit dem Fenster; dadurch bleibt am
        # unteren Rand kein leerer Bereich und die Knopfreihe bleibt sichtbar.
        self.grid_rowconfigure(7, weight=1)
        self.grid_rowconfigure(10, weight=1)

        self.link_entry = self._add_entry(0, "Link der Stellenanzeige")

        read_row = ctk.CTkFrame(self, fg_color="transparent")
        read_row.grid(row=1, column=1, padx=(0, 20), pady=(0, 8), sticky="w")
        button_row = ctk.CTkFrame(read_row, fg_color="transparent")
        button_row.pack(side="top", anchor="w")
        self.read_button = ctk.CTkButton(
            button_row, text="Aus Link lesen (KI)", width=170,
            command=self.read_from_link,
        )
        self.read_button.pack(side="left")
        self.cancel_read_button = ctk.CTkButton(
            button_row, text="Abbrechen", width=110,
            fg_color="gray46", hover_color="gray36",
            command=self.cancel_read,
        )
        self.hint_label = ctk.CTkLabel(
            read_row, text=READER_OFF_HINT, text_color="orange"
        )
        self.status_label = ctk.CTkLabel(self, text="", justify="left",
                                         anchor="w", wraplength=640)
        self.status_label.grid(row=2, column=0, columnspan=2, padx=(20, 20),
                               pady=(0, 4), sticky="ew")
        self.banner_label = ctk.CTkLabel(self, text="", justify="left",
                                         anchor="w", wraplength=640)

        self.company = self._add_entry(4, "Firma *")
        self.title_entry = self._add_entry(5, "Stelle *")
        self.location = self._add_entry(6, "Ort")

        self.description_label = ctk.CTkLabel(self, text="Beschreibung")
        self.description_label.grid(row=7, column=0, padx=(20, 10), pady=8,
                                    sticky="nw")
        self.description = ctk.CTkTextbox(self, height=100)
        self.description.grid(row=7, column=1, padx=(0, 20), pady=8,
                              sticky="nsew")
        self.description_label.grid_remove()
        self.description.grid_remove()

        self.source = self._add_entry(8, "Quelle")
        self.source.insert(0, "Manuell")

        ctk.CTkLabel(self, text="Status").grid(
            row=9, column=0, padx=(20, 10), pady=8, sticky="w"
        )
        self.status_label_to_code = {
            status.label: status.code for status in master.presenter.statuses()
        }
        status_labels = list(self.status_label_to_code)
        self.status_menu = ctk.CTkOptionMenu(self, values=status_labels)
        self.status_menu.grid(row=9, column=1, padx=(0, 20), pady=8, sticky="ew")
        if status_labels:
            self.status_menu.set(status_labels[0])

        ctk.CTkLabel(self, text="Notizen").grid(
            row=10, column=0, padx=(20, 10), pady=8, sticky="nw"
        )
        self.notes = ctk.CTkTextbox(self, height=70)
        self.notes.grid(row=10, column=1, padx=(0, 20), pady=8, sticky="nsew")

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=11, column=0, columnspan=2, padx=20, pady=(8, 16),
                     sticky="e")

        ctk.CTkButton(
            buttons, text="Abbrechen", width=110, command=self._cancel_section
        ).pack(side="left", padx=(0, 10))
        self.discard_button = ctk.CTkButton(
            buttons, text="Verwerfen", width=110, command=self.discard_preview
        )
        self.save_button = ctk.CTkButton(
            buttons, text=SAVE_BUTTON_TEXT, width=110, command=self.save
        )
        self.save_button.pack(side="left")

        self._sync_reader_button()
        self.after(100, self.link_entry.focus_set)

    # --- Aufbauhilfen ---------------------------------------------------------

    def _add_entry(self, row: int, label: str) -> ctk.CTkEntry:
        """Setzt eine Label/Eingabe-Zeile im Raster."""
        ctk.CTkLabel(self, text=label).grid(
            row=row, column=0, padx=(20, 10), pady=8, sticky="w"
        )
        entry = ctk.CTkEntry(self)
        entry.grid(row=row, column=1, padx=(0, 20), pady=8, sticky="ew")
        return entry

    def _sync_reader_button(self) -> None:
        """Schaltet den Leseknopf nach dem Webleser-Status der Einstellungen."""
        if self.presenter.web_reader_ready():
            self.read_button.configure(state="normal")
            self.hint_label.pack_forget()
        else:
            self.read_button.configure(state="disabled")
            self.hint_label.pack(side="top", anchor="w")

    def _set_fields_editable(self, editable: bool) -> None:
        """Sperrt oder gibt die Felder des Dialogs frei (T72).

        Waehrend des Lesens und bis die Vorschau steht, wird nicht in den
        Felden gearbeitet; danach fuellt die Vorschau sie vor.

        Args:
            editable: True gibt die Felder frei, False sperrt sie.
        """
        state = "normal" if editable else "disabled"
        for widget in (
            self.link_entry,
            self.company,
            self.title_entry,
            self.location,
            self.source,
            self.status_menu,
            self.notes,
        ):
            widget.configure(state=state)
        if not editable:
            self.description.configure(state="disabled")
        else:
            self.description.configure(state="normal")

    # --- KI-Webleser (T72) ----------------------------------------------------

    def read_from_link(self) -> None:
        """Startet das Lesen der Adresse im Hintergrundthread."""
        if self._reading:
            self._show_status("Die letzte Seite wird noch gelesen.")
            return
        if not self.link_entry.get().strip():
            self._show_status(
                "Bitte zuerst den Link der Stellenanzeige eintragen."
            )
            return
        if not self.presenter.web_reader_ready():
            self._show_status(
                "Der KI-Webleser ist ausgeschaltet. " + READER_OFF_HINT
            )
            self._sync_reader_button()
            return
        self._reading = True
        self._read_token += 1
        self.read_button.configure(state="disabled")
        self.cancel_read_button.pack(side="left", padx=(10, 0))
        self.hint_label.pack_forget()
        self._set_fields_editable(False)
        self._show_status(READ_PROGRESS_TEXT)
        threading.Thread(
            target=self._read_worker,
            args=(self.link_entry.get().strip(), self._read_token),
            daemon=True,
        ).start()

    def _read_worker(self, url: str, token: int) -> None:
        """Liest die Seite im Worker-Thread und meldet sich im UI zurueck."""
        try:
            preview = self.presenter.read_job_from_link(url)
        except _USER_FACING_ERRORS as exc:
            self.master_app.after(
                0, lambda e=exc, t=token: self._read_failed(e, t)
            )
            return
        except Exception as exc:  # Grenzadapter: Worker darf nicht verstummen
            LOGGER.exception("KI-Webleser: Lesen fehlgeschlagen")
            self.master_app.after(
                0, lambda e=exc, t=token: self._read_failed(e, t)
            )
            return
        self.master_app.after(
            0, lambda p=preview, t=token: self._read_finished(p, t)
        )

    def _read_finished(self, preview: JobLinkPreview, token: int) -> None:
        """Fuent die Felder mit der Vorschau; spaete Ergebnisse verwerfen."""
        if self._closed or token != self._read_token:
            return
        self._reading = False
        self.read_button.configure(state="normal")
        self.cancel_read_button.pack_forget()
        self._preview = preview
        self._set_fields_editable(True)
        self.link_entry.delete(0, "end")
        self.link_entry.insert(0, preview.url)
        self.company.delete(0, "end")
        self.company.insert(0, preview.company)
        self.title_entry.delete(0, "end")
        self.title_entry.insert(0, preview.title)
        self.location.delete(0, "end")
        self.location.insert(0, preview.location)
        self.description.delete("1.0", "end")
        self.description.insert("1.0", preview.description)
        self.description_label.grid()
        self.description.grid()
        lines = [f"Von der KI gelesen. Beleg: {preview.evidence}"]
        lines.extend(preview.warnings)
        self.banner_label.configure(text="\n".join(lines))
        self.banner_label.grid(
            row=3, column=0, columnspan=2, padx=(20, 20), pady=(0, 6), sticky="ew"
        )
        self.source.delete(0, "end")
        self.source.insert(0, KI_WEB_READER_SOURCE)
        if "Neu gefunden" in self.status_label_to_code:
            self.status_menu.set("Neu gefunden")
        self.status_menu.configure(state="disabled")
        self.source.configure(state="disabled")
        self.discard_button.pack(side="left", padx=(0, 10), before=self.save_button)
        self.save_button.configure(text=ADOPT_BUTTON_TEXT)
        self._show_status("")
    def _read_failed(self, exc: Exception, token: int) -> None:
        """Hielt den Lesefehler im Dialog; spaete Ergebnisse verwerfen."""
        if self._closed or token != self._read_token:
            return
        self._reading = False
        self.read_button.configure(state="normal")
        self.cancel_read_button.pack_forget()
        self._set_fields_editable(True)
        self.banner_label.configure(text="")
        self.banner_label.grid_remove()
        text = f"Lesen fehlgeschlagen: {exc}"
        details = getattr(exc, "details", None)
        if details:
            text = f"{text}\n{details}"
        self._show_status(text)
        self._sync_reader_button()

    def cancel_read(self) -> None:
        """Bricht das Lesen ab; ein spaetes Ergebnis wird verworfen."""
        self._read_token += 1
        self._reading = False
        self.read_button.configure(state="normal")
        self.cancel_read_button.pack_forget()
        self._set_fields_editable(True)
        self._show_status(
            "Lesen abgebrochen. Das Ergebnis dieses Laufs wird verworfen."
        )
        self._sync_reader_button()

    def discard_preview(self) -> None:
        """Verwirft die Vorschau; die Felder bleiben zum Weiterarbeiten stehen."""
        self._preview = None
        self.banner_label.configure(text="")
        self.banner_label.grid_remove()
        self.description_label.grid_remove()
        self.description.grid_remove()
        self._set_fields_editable(True)
        self.discard_button.pack_forget()
        self.save_button.configure(text=SAVE_BUTTON_TEXT)
        self._show_status(
            "Vorschau verworfen. Die Felder bleiben stehen; ein Speichern "
            "gilt als manuelle Eingabe."
        )

    # --- Speichern ------------------------------------------------------------

    def save(self) -> None:
        """Uebernimmt die Eingaben - als KI-Vorschau oder als manuelle Stelle."""
        try:
            if self._preview is not None:
                new_id = self.master_app.presenter.adopt_job_link_preview(
                    self._edited_preview()
                )
            else:
                new_id = self.master_app.presenter.add_manual_application(
                    ManualEntry(
                        company=self.company.get(),
                        title=self.title_entry.get(),
                        location=self.location.get(),
                        url=self.link_entry.get(),
                        source=self.source.get(),
                        status_code=self.status_label_to_code[
                            self.status_menu.get()
                        ],
                        notes=self.notes.get("1.0", "end").strip(),
                    )
                )
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Stelle speichern", exc)
            return
        except Exception as exc:  # Grenzadapter: UI darf nicht abstuerzen.
            self.master_app.show_error("Stelle speichern", exc)
            return

        self._closed = True
        self.master_app.close_section()
        self.master_app.refresh_applications(select_id=new_id)

    def _edited_preview(self) -> JobLinkPreview:
        """Baut die Vorschau aus den ggf. geaenderten Feldwerten neu (T72).

        Returns:
            Vorschau mit den aktuellen Feldwerten und der unveraenderten
            Provenienz (Beleg, Abrufzeit, Leser, validierte KI-Antwort).
        """
        base = self._preview
        assert base is not None
        return JobLinkPreview(
            title=self.title_entry.get(),
            company=self.company.get(),
            location=self.location.get(),
            description=self.description.get("1.0", "end").strip(),
            url=self.link_entry.get(),
            evidence=base.evidence,
            read_at=base.read_at,
            reader=base.reader,
            reader_answer=base.reader_answer,
            notes=self.notes.get("1.0", "end").strip(),
            duplicate_of=base.duplicate_of,
            warnings=base.warnings,
        )

    # --- Abschluss -------------------------------------------------------------

    def _cancel_section(self) -> None:
        """Schliesst den Bereich und entwertet einen laufenden Lesevorgang."""
        self._closed = True
        self._read_token += 1
        self.master_app.close_section()

    def _show_status(self, text: str) -> None:
        """Schreibt den Statustext; nach dem Schliessen des Bereichs nichts."""
        if self._closed:
            return
        self.status_label.grid()
        self.status_label.configure(text=text)

    def _on_close(self) -> None:
        """Merkt das Schliessen, damit spaete Antworten des Arbeitsthemens verworfen werden."""
        self._closed = True
        self._read_token += 1
