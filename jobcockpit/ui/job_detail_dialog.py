"""Stellendetail mit Reitern und das Personalfelder-Formular (T63, T67).

Der Detailbereich zeigt Titel, Unterzeile, eine Aktionsleiste und die
Quellenzeile als festen Kopf oberhalb der Reiter; dieser Kopf liegt in keiner
Scrollfläche. Die Reiter "Übersicht", "Bewerbung" und "Formularfelder" tragen
ausschließlich ihren eigenen Inhalt, damit das Ergebnis des Bewerben-Laufs ohne
Scrollen erreichbar ist. Der Personalfelder-Dialog ist ein Formular: jedes Feld
hat eine Beschriftung und ein Eingabefeld, die Anrede ist eine Auswahl; roher
JSON-Text wird nicht mehr gezeigt.

Der Bereich sammelt nur Eingaben und ruft Methoden von
``jobcockpit.ui.presenter.CockpitPresenter`` auf; alle Fachregeln bleiben
im Presenter. Eröffnet wird er aus der Jobliste des Hauptfensters.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from collections.abc import Callable, Mapping
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from jobcockpit.browser_apply.personio import BrowserDraftError, load_bundle
from jobcockpit.application_pack.form_fields import (
    FORM_FIELD_LABELS,
    KNOWN_FORM_FIELD_KEYS,
)
from jobcockpit.domain.url_safety import can_open_job_url
from jobcockpit.ui.common import (
    SectionContainer,
    _USER_FACING_ERRORS,
)
from jobcockpit.ui.exceptions import UiValidationError
from jobcockpit.ui.formatting import format_deadline
from jobcockpit.ui.presenter import (
    ApplicationView,
    ApplyPreview,
    CockpitPresenter,
    DocumentsOutcome,
    FitView,
    JobDetailView,
)

#: Reiter des Detailbereichs (T67).
TAB_OVERVIEW = "Übersicht"
TAB_APPLICATION = "Bewerbung"
TAB_FIELDS = "Formularfelder"

#: Platzhalter für die leere Anrede; im Formular steht kein leerer Eintrag.
EMPTY_CHOICE = "(leer)"

#: Auswahle der Anrede. Der gespeicherte Wert bleibt auch dann sichtbar, wenn
#: er hier nicht aufgelistet ist; erfunden wird nichts.
ANREDE_CHOICES = ("Frau", "Herr", "Divers", EMPTY_CHOICE)

#: Zeilenbreite der Kopf- und Reitertexte; hält den Text innerhalb des Bereichs.
HEAD_WRAP = 700

#: Zeilenbreite der Feldwerte im Reiter "Formularfelder".
VALUE_WRAP = 460

#: Zeilenbreite der Texte im Personalfelder-Formular.
FORM_WRAP = 460

#: Ruhezustand des Bewerbungsreiters vor dem ersten Bewerben (T67).
DOCS_IDLE_TEXT = "Noch keine Bewerbungsunterlagen. Mit 'Bewerben' entsteht der Ordner."


def read_form_field_values(current_json: str) -> dict[str, str]:
    """Liest den JSON-Text der Personalfelder in ein Werte-Wörterbuch.

    Args:
        current_json: JSON-Text aus ``form_fields_json`` des Presenters.

    Returns:
        Werte aller Felder des Textes; unbekannte Schlüssel bleiben erhalten
        und scheitern erst beim Speichern am Presenter.

    Raises:
        UiValidationError: Der Text ist kein gültiges JSON-Objekt.
    """
    try:
        payload = json.loads(current_json)
    except json.JSONDecodeError as exc:
        raise UiValidationError(
            "Personalfelder sind kein gültiges JSON.",
            details=f"Zeile {exc.lineno}, Spalte {exc.colno}",
        ) from exc
    if not isinstance(payload, dict):
        raise UiValidationError(
            "Personalfelder enthalten kein Objekt.",
            details=f"Stattdessen gefunden: {type(payload).__name__}",
        )
    values: dict[str, str] = {}
    for key, raw in payload.items():
        values[str(key)] = "" if raw is None else str(raw)
    return values


def build_form_fields_payload(current: Mapping[str, str], values: Mapping[str, str]) -> str:
    """Fügt die Formularwerte zum JSON-Text für den Presenter zusammen.

    T67: Das Formular kennt nur die bekannten Felder. Damit ein Wert, der in
    der Datei bereits steht, durch das Formular nicht verschwindet, werden die
    unbekannten Schlüssel des geladenen Textes übernommen; der Presenter lehnt
    sie beim Speichern ab, sodass nichts stillschweigend gelöscht wird.

    Args:
        current: Werte, mit denen das Formular geladen wurde.
        values: Werte der bekannten Felder aus dem Formular.

    Returns:
        JSON-Text in der Reihenfolge von ``FORM_FIELD_LABELS``, unbekannte
        Schlüssel am Ende.
    """
    payload = {key: values.get(key, "") for key, _ in FORM_FIELD_LABELS}
    payload.update(
        {key: value for key, value in current.items() if key not in KNOWN_FORM_FIELD_KEYS}
    )
    return json.dumps(payload, ensure_ascii=False, indent=2)


def error_text(exc: BaseException) -> str:
    """Formiert eine Presenter-Meldung samt Detail fuer die Anzeige im Dialog.

    T67: Der Presenter steckt den ungueltigen Feldnamen in ``details``. Ohne
    ihn bliebe im Formular nur "Personalkonfiguration ist ungueltig." stehen,
    und der Nutzer wuesste nicht, welches Feld er aendern soll.

    Args:
        exc: Fehler einer Presenter-Methode.

    Returns:
        Meldung, gegebenenfalls mit Detail in Klammern.
    """
    message = str(exc)
    details = str(getattr(exc, "details", "") or "")
    return f"{message} ({details})" if details else message


class JobDetailDialog(ctk.CTkFrame):
    """Phase-3-Bereich (T12): Stellendetail, Fit, Lücken und Bewerben.

    Der Bereich zeigt das gespeicherte, bereinigte Stellendetail einer Stelle:
    Übersicht, Fit-Klasse mit Begründung, Anforderungen, Lücken,
    Ansprechpartner, Frist und Bewerbungsroute. Fit-Klasse und Lücken kommen
    aus dem deterministischen Matching-Kern, nicht aus einem LLM.

    T67: Kopf und Aktionsleiste stehen fest über den drei Reitern und sind nie
    Teil einer Scrollfläche. Die Anzeigetexte bleiben unverändert nicht
    vertrauenswürdig: sie werden ausschließlich als Text dargestellt und
    niemals ausgewertet. Der Bewerben-Knopf öffnet zuerst eine
    Datenschutz-Vorschau auf den geplanten lokalen Ordner und legt ihn erst
    nach ausdrücklicher Bestätigung an. Versendet wird nichts; kein Formular
    wird ausgefüllt.
    """

    def __init__(self, master: SectionContainer, application_id: int) -> None:
        """Baut den Detailbereich und füllt ihn aus dem Presenter.

        Args:
            master: Bereichsrahmen mit Presenter des Hauptfensters.
            application_id: Bewerbung, deren Detail gezeigt wird.
        """
        super().__init__(master, corner_radius=0)
        self.master_app = master.master_app
        self.presenter = master.presenter
        self.application_id = application_id
        self._url = ""
        # T58: Dokumentenlauf im Hintergrundthread. Der Abbruch ist ein Event,
        # damit der Worker zwischen LLM und Renderer anhalten kann, und
        # ``_closed`` schuetzt spaete Rueckmeldungen vor zerstoerten Widgets.
        self._closed = False
        self._doc_cancel = threading.Event()
        self._doc_busy = False
        self._doc_pack_dir: Path | None = None
        self._build()
        self.reload()

    def _build(self) -> None:
        """Erzeugt den festen Kopf mit Aktionsleiste und die drei Reiter.

        T67: Der Kopf sitzt in Rasterzeile 0 und wird nie mitgerollt, die
        Reiter in Zeile 1 mit dem einzigen Gewicht. Damit ist jede Aktion von
        jedem Reiter aus erreichbar, und der Befund "Aktionsknöpfe stehen
        gedraengt in zwei Reihen" ist aufgehoben.
        """
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        head = ctk.CTkFrame(self, corner_radius=0)
        head.grid(row=0, column=0, sticky="ew")
        head.grid_columnconfigure(0, weight=1)

        self.title_label = ctk.CTkLabel(
            head,
            text="",
            font=ctk.CTkFont(size=18, weight="bold"),
            anchor="w",
            justify="left",
            wraplength=HEAD_WRAP,
        )
        self.title_label.grid(row=0, column=0, padx=20, pady=(14, 2), sticky="w")

        self.subtitle_label = ctk.CTkLabel(
            head,
            text="",
            anchor="w",
            justify="left",
            wraplength=HEAD_WRAP,
            text_color=("gray35", "gray65"),
        )
        self.subtitle_label.grid(row=1, column=0, padx=20, pady=(0, 6), sticky="w")

        self._build_action_bar(head)

        self.url_label = ctk.CTkLabel(
            head,
            text="",
            anchor="w",
            justify="left",
            wraplength=HEAD_WRAP,
            font=ctk.CTkFont(size=11),
            text_color=("gray45", "gray60"),
        )
        self.url_label.grid(row=3, column=0, padx=20, pady=(6, 10), sticky="w")

        # Anker nw wie im Quellenbereich (T66): bei mittlerem Anker kürzt
        # CustomTkinter den letzten Reiter, sobald ein anderer gewählt ist.
        self.tabs = ctk.CTkTabview(self, anchor="nw")
        self.tabs.grid(row=1, column=0, padx=12, pady=(0, 12), sticky="nsew")
        self._build_overview_tab(self.tabs.add(TAB_OVERVIEW))
        self._build_documents_panel(self.tabs.add(TAB_APPLICATION))
        self._build_fields_tab(self.tabs.add(TAB_FIELDS))
        self.tabs.set(TAB_OVERVIEW)

    def _build_action_bar(self, head: ctk.CTkFrame) -> None:
        """Baut die eine Aktionsleiste direkt unter dem Titel (T67).

        Args:
            head: Kopfrahmen des Detailbereichs.
        """
        bar = ctk.CTkFrame(head, fg_color="transparent")
        bar.grid(row=2, column=0, padx=16, pady=(2, 4), sticky="w")
        self.open_button = ctk.CTkButton(
            bar, text="Job öffnen", width=92, command=self.open_job_url
        )
        self.open_button.grid(row=0, column=0, padx=4, pady=2)
        for index, (text, command, width) in enumerate(
            (
                ("Link kopieren", self.copy_url, 104),
                ("Detail neu aufbereiten", self.refresh_detail, 152),
                ("Bewerben", self.apply, 92),
                ("Bewerbung bestätigen", self.confirm_applied, 156),
                ("Schließen", self.master_app.close_section, 92),
            ),
            start=1,
        ):
            ctk.CTkButton(bar, text=text, width=width, command=command).grid(
                row=0, column=index, padx=4, pady=2
            )

    def _build_overview_tab(self, tab: ctk.CTkFrame) -> None:
        """Baut den Reiter mit Zusammenfassung, Fit, Anforderungen und Lücken.

        Args:
            tab: Rahmen des soeben angelegten Reiters.
        """
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(
            tab,
            text="Zusammenfassung, Fit-Klasse, Anforderungen und Lücken",
            font=ctk.CTkFont(size=13, weight="bold"),
            anchor="w",
            justify="left",
            wraplength=HEAD_WRAP,
        ).grid(row=0, column=0, padx=8, pady=(8, 2), sticky="w")
        self.body = ctk.CTkTextbox(tab, wrap="word")
        self.body.grid(row=1, column=0, padx=8, pady=(0, 8), sticky="nsew")
        self.body.configure(state="disabled")

    def _build_fields_tab(self, tab: ctk.CTkFrame) -> None:
        """Baut den Reiter mit der Feldliste und dem Formular-Knopf (T67).

        Args:
            tab: Rahmen des soeben angelegten Reiters.
        """
        tab.grid_columnconfigure(1, weight=1)
        tab.grid_rowconfigure(2, weight=1)
        ctk.CTkLabel(
            tab,
            text=(
                "Felder für Bewerbungsformulare. Personio-Vorbereitung ist "
                "optional; der Versand erfolgt ausschließlich manuell."
            ),
            font=ctk.CTkFont(size=12, weight="bold"),
            anchor="w",
            justify="left",
            wraplength=HEAD_WRAP,
        ).grid(row=0, column=0, columnspan=3, padx=8, pady=(8, 2), sticky="w")
        ctk.CTkButton(
            tab,
            text="Personalfelder bearbeiten",
            width=180,
            command=self.edit_form_fields,
        ).grid(row=1, column=0, padx=8, pady=(0, 6), sticky="w")
        ctk.CTkButton(
            tab,
            text="Personio-Formular vorbereiten",
            width=230,
            command=self.prepare_personio_form,
        ).grid(row=1, column=1, padx=8, pady=(0, 6), sticky="w")
        self.fields_frame = ctk.CTkFrame(tab, fg_color="transparent")
        self.fields_frame.grid(row=2, column=0, columnspan=3, sticky="nsew")
        # Die Wertspalte haelt sich an ihren Inhalt, damit der Kopier-Knopf direkt
        # rechts neben dem Wert steht; die leere Spalte 3 nimmt den Rest auf.
        self.fields_frame.grid_columnconfigure(3, weight=1)

    def _build_documents_panel(self, tab: ctk.CTkFrame) -> None:
        """Baut den Ergebnisbereich für Anschreiben und Lebenslauf (T58, T67).

        T67: Der Bereich ist der Reiter "Bewerbung" und zeigt von Anfang an
        auch den Ruhezustand. Er liegt in keiner Scrollfläche, deshalb ist nach
        dem Bewerben nichts unterhalb der Falz versteckt.

        Args:
            tab: Rahmen des soeben angelegten Bewerbungsreiters.
        """
        tab.grid_columnconfigure(0, weight=1)
        self.docs_frame = ctk.CTkFrame(tab, corner_radius=0)
        self.docs_frame.grid(row=0, column=0, sticky="nsew")
        self.docs_frame.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            self.docs_frame,
            text="Bewerbungsdokumente",
            font=ctk.CTkFont(size=13, weight="bold"),
            anchor="w",
            justify="left",
            wraplength=HEAD_WRAP,
        ).grid(row=0, column=0, padx=12, pady=(8, 2), sticky="w")
        self.docs_status = ctk.CTkLabel(
            self.docs_frame,
            text=DOCS_IDLE_TEXT,
            anchor="w",
            justify="left",
            wraplength=HEAD_WRAP,
            text_color=("gray35", "gray65"),
        )
        self.docs_status.grid(row=1, column=0, padx=12, pady=(0, 4), sticky="w")
        self.docs_error = ctk.CTkLabel(
            self.docs_frame,
            text="",
            anchor="w",
            justify="left",
            wraplength=HEAD_WRAP,
            text_color=("firebrick", "salmon"),
        )
        self.docs_error.grid(row=2, column=0, padx=12, pady=(0, 4), sticky="w")
        self.docs_error.grid_remove()
        self.docs_evidence = ctk.CTkLabel(
            self.docs_frame,
            text="",
            anchor="w",
            justify="left",
            wraplength=HEAD_WRAP,
            text_color=("gray25", "gray70"),
        )
        self.docs_evidence.grid(row=3, column=0, padx=12, pady=(0, 4), sticky="w")
        self.docs_evidence.grid_remove()
        self.docs_preview = ctk.CTkTextbox(self.docs_frame, wrap="word", height=120)
        self.docs_preview.grid(row=4, column=0, padx=12, pady=(0, 6), sticky="nsew")
        self.docs_preview.configure(state="disabled")
        self._set_docs_preview(False)
        self.docs_files = ctk.CTkLabel(
            self.docs_frame,
            text="",
            anchor="w",
            justify="left",
            wraplength=HEAD_WRAP,
        )
        self.docs_files.grid(row=5, column=0, padx=12, pady=(0, 4), sticky="w")
        self.docs_files.grid_remove()
        docs_actions = ctk.CTkFrame(self.docs_frame, fg_color="transparent")
        docs_actions.grid(row=6, column=0, padx=8, pady=(0, 12), sticky="w")
        self.docs_open_button = ctk.CTkButton(
            docs_actions,
            text="Ordner öffnen",
            width=130,
            state="disabled",
            command=self.open_pack_folder,
        )
        self.docs_open_button.pack(side="left", padx=4)
        self.docs_rerun_button = ctk.CTkButton(
            docs_actions,
            text="Neu erzeugen",
            width=130,
            state="disabled",
            command=self.rerun_documents,
        )
        self.docs_rerun_button.pack(side="left", padx=4)
        self.docs_abort_button = ctk.CTkButton(
            docs_actions,
            text="Abbrechen",
            width=110,
            state="disabled",
            command=self.abort_documents,
        )
        self.docs_abort_button.pack(side="left", padx=4)

    # ------------------------------------------------------------------
    # Bewerbungsdokumente (T58)
    # ------------------------------------------------------------------

    def _set_docs_preview(self, visible: bool) -> None:
        """Zeigt die Anschreiben-Vorschau und gibt ihr nur dann den Restraum.

        Ohne Vorschau darf zwischen Statuszeile und Aktionsknöpfen keine Leere
        entstehen, deshalb bekommt die Zeile der Vorschau die Gewichtsstufe nur
        im sichtbaren Zustand (T67).

        Args:
            visible: True wenn die Vorschau zu sehen sein soll.
        """
        if visible:
            self.docs_preview.grid()
            self.docs_frame.grid_rowconfigure(4, weight=1)
        else:
            self.docs_preview.grid_remove()
            self.docs_frame.grid_rowconfigure(4, weight=0)

    def _set_docs_text(self, label: ctk.CTkLabel, text: str) -> None:
        """Setzt den Text eines Ergebnis-Labels und blendet leere Zeilen aus.

        Leere Labels behalten ihre Zeilenhoehe und erzeugen sonst tote Streifen
        zwischen Statuszeile und Aktionsleiste (Pruefliste "keine leeren
        Flaechen").

        Args:
            label: Label im Bewerbungsdokumenten-Bereich.
            text: Neuer Text; leer bedeutet "nichts zu zeigen".
        """
        label.configure(text=text)
        if text:
            label.grid()
        else:
            label.grid_remove()

    def _show_documents_panel(self) -> None:
        """Wechselt auf den Bewerbungsreiter, damit das Ergebnis sichtbar ist.

        T67: Der Ergebnisbereich ist ein eigener Reiter und muss nicht mehr in
        eine Scrollfläche gerollt werden; der Reiterwechsel genügt.
        """
        self.tabs.set(TAB_APPLICATION)

    def _start_documents(self, pack_dir: Path) -> None:
        """Startet den Hintergrundlauf für Anschreiben und Lebenslauf.

        Der Bewerbungsordner liegt bereits auf der Festplatte; hier laufen nur
        die LLM-Bewerbung und das Rendern der PDFs. Der Fortschritt wird in den
        UI-Thread zurückgeholt, damit der Dialog ansprechbar bleibt und
        abbrechen kann.

        Args:
            pack_dir: Ordner des bereits angelegten Bewerbungsordners.
        """
        self._doc_pack_dir = pack_dir
        self._doc_cancel.clear()
        self._doc_busy = True
        self._show_documents_panel()
        self.docs_status.configure(
            text="Dokumente werden erstellt ...",
            text_color=("#8a6d1a", "#e0b34a"),
        )
        self._set_docs_text(self.docs_error, "")
        self.docs_open_button.configure(state="normal")
        self.docs_rerun_button.configure(state="disabled")
        self.docs_abort_button.configure(state="normal")
        threading.Thread(
            target=self._documents_worker,
            args=(pack_dir, self._doc_cancel),
            daemon=True,
        ).start()

    def _documents_worker(self, pack_dir: Path, cancel: threading.Event) -> None:
        """Arbeitet den Dokumentenlauf im Hintergrundthread und meldet das Ergebnis.

        Args:
            pack_dir: Ordner des bereits angelegten Bewerbungsordners.
            cancel: Wird gesetzt, wenn der Nutzer abbricht oder der Dialog
                schließt.
        """

        def report(message: str) -> None:
            if cancel.is_set():
                return
            self.master_app.after(0, lambda: self._set_docs_status(message))

        outcome = self.presenter.create_application_documents(
            self.application_id, pack_dir,
            cancel_event=cancel, progress=report)
        self.master_app.after(0, lambda: self._finish_documents(outcome))

    def _set_docs_status(self, message: str) -> None:
        """Zeigt den aktuellen Schritt des Dokumentenlaufs an.

        Args:
            message: Text des aktuellen Schritts.
        """
        if self._closed:
            return
        self.docs_status.configure(
            text=message, text_color=("#8a6d1a", "#e0b34a"))

    def _finish_documents(self, outcome: DocumentsOutcome) -> None:
        """Präsentiert das Ergebnis des Dokumentenlaufs im Bewerbungsreiter.

        Args:
            outcome: Ergebnis von ``create_application_documents``.
        """
        self._doc_busy = False
        if self._closed:
            return
        self.docs_abort_button.configure(state="disabled")
        self.docs_rerun_button.configure(state="normal")
        self._doc_pack_dir = outcome.pack_dir
        self.docs_open_button.configure(state="normal")
        if outcome.error:
            self.docs_status.configure(
                text="Dokumente nicht fertig", text_color=("firebrick", "salmon"))
            self.docs_error.configure(text_color=("firebrick", "salmon"))
            self._set_docs_text(
                self.docs_error,
                f"{outcome.error}\n\nDer Bewerbungsordner bleibt benutzbar.",
            )
            return
        self.docs_status.configure(
            text="Dokumente fertig", text_color=("#1d6b3f", "#7bc47f"))
        self.docs_evidence.configure(
            text_color=("#1d6b3f", "#7bc47f")
            if outcome.cover_enabled
            else ("gray25", "gray70"),
        )
        self._set_docs_text(self.docs_evidence, outcome.evidence_note)
        self.docs_preview.configure(state="normal")
        self.docs_preview.delete("1.0", "end")
        self.docs_preview.insert("1.0", outcome.cover_preview)
        self.docs_preview.configure(state="disabled")
        self._set_docs_preview(bool(outcome.cover_preview))
        names = [path.name for path in (outcome.cover_pdf, outcome.cv_pdf)
                 if path is not None]
        self._set_docs_text(
            self.docs_files,
            f"Erzeugt: {', '.join(names)}" if names else "",
        )
        self._set_docs_text(self.docs_error, "")

    def open_pack_folder(self) -> None:
        """Öffnet den Bewerbungsordner im Datei-Explorer des Betriebssystems."""
        if self._doc_pack_dir is None or not self._doc_pack_dir.exists():
            messagebox.showinfo(
                "Ordner nicht gefunden",
                "Es wurde noch kein Bewerbungsordner angelegt.",
                parent=self.winfo_toplevel(),
            )
            return
        os.startfile(str(self._doc_pack_dir))

    def rerun_documents(self) -> None:
        """Erzeugt die Dokumente neu; neue Dateien bekommen _v2, _v3, ..."""
        if self._doc_busy or self._doc_pack_dir is None:
            return
        self._start_documents(self._doc_pack_dir)

    def abort_documents(self) -> None:
        """Bricht den laufenden Dokumentenlauf ab."""
        self._doc_cancel.set()
        self.docs_abort_button.configure(state="disabled")
        self.docs_status.configure(
            text="Abbruch läuft ...", text_color=("#8a6d1a", "#e0b34a"))

    def _on_close(self) -> None:
        """Baut den Bereich ab und bricht einen laufenden Dokumentenlauf ab."""
        self._closed = True
        self._doc_cancel.set()

    # ------------------------------------------------------------------
    # Anzeige
    # ------------------------------------------------------------------

    def reload(self) -> None:
        """Lädt Ansicht, Stellendetail, Fit und Personalfelder neu."""
        try:
            view = self.presenter.application(self.application_id)
            detail = self.presenter.job_detail_view(self.application_id)
            fit = self.presenter.fit_view(self.application_id)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Stellendetail laden", exc)
            return
        if view is None:
            self.title_label.configure(text="Bewerbung nicht gefunden")
            self.clear_body()
            return
        self._url = view.url or ""
        self.title_label.configure(text=view.title)
        self.subtitle_label.configure(
            text=(
                f"{view.company}"
                + (f" · {view.location}" if view.location else "")
                + f" · Status: {view.status_label}"
            )
        )
        self._insert_body(self._body_text(view, detail, fit))
        source = f"Quelle: {view.source or '—'}"
        # T28/T44: Oeffnen nur fuer sichere http/https-URLs; unsichere Adressen
        # (file:, javascript:, Newlines) bleiben lesbar, sind aber deaktiviert.
        if not self._url:
            self.url_label.configure(text=f"{source} · keine Anzeige-URL gespeichert")
        elif can_open_job_url(self._url):
            self.url_label.configure(text=f"{source} · {self._url}")
        else:
            self.url_label.configure(
                text=(
                    f"{source} · {self._url} — keine sichere Web-Adresse "
                    "(http/https), Öffnen deaktiviert"
                )
            )
        self.open_button.configure(
            state="normal" if can_open_job_url(self._url) else "disabled"
        )
        self._rebuild_fields()

    def clear_body(self) -> None:
        """Leert den Textbereich, wenn die Bewerbung nicht mehr existiert."""
        self._url = ""
        self.subtitle_label.configure(text="")
        self._insert_body("")
        self.url_label.configure(text="")
        self.open_button.configure(state="disabled")

    def _insert_body(self, text: str) -> None:
        """Schreibt Text in den unveränderlichen Textbereich."""
        self.body.configure(state="normal")
        self.body.delete("1.0", "end")
        self.body.insert("1.0", text)
        self.body.configure(state="disabled")

    @staticmethod
    def _body_text(
        view: ApplicationView, detail: JobDetailView, fit: FitView
    ) -> str:
        """Formt Ansicht, Detail und Fit zu einem lesbaren Text.

        Args:
            view: Basisdaten der Bewerbung.
            detail: aufbereitetes Stellendetail oder leerer Hinweis.
            fit: deterministische Fit-Einschätzung.

        Returns:
            Mehrzeiliger Text für den Reiter "Übersicht".
        """
        lines = [
            "ÜBERSICHT",
            f"Frist: {format_deadline(view.deadline, detail.deadline)}",
            f"Bewerbungsweg: {detail.route or 'nicht erkannt'}",
            f"Ansprechpartner: {detail.contact or 'nicht angegeben'}",
            f"Detail-Stand: {detail.updated_at or 'noch nicht aufbereitet'}",
            "",
            "FIT-KLASSE (deterministisch, ohne LLM)",
        ]
        if not fit.available:
            lines.append(fit.note or "keine Fit-Bewertung möglich")
        else:
            lines.append(f"Klasse: {fit.fit_class or 'ausgeschlossen'}")
            lines.extend(f"- {reason}" for reason in fit.reasons)
        lines.append("")
        lines.append("ANFORDERUNGEN DER STELLE")
        if not detail.found:
            lines.append(
                "Kein Stellendetail gespeichert. Mit 'Detail neu aufbereiten' "
                "wird der gespeicherte Anzeigentext strukturiert ausgewertet."
            )
        elif not detail.requirements:
            lines.append("Keine Anforderung im Text erkannt.")
        else:
            for requirement in detail.requirements:
                lines.append(
                    f"- [{requirement.kind}] {requirement.text} "
                    f"({requirement.category}, {requirement.status})"
                )
                if requirement.evidence:
                    lines.append(f"    Nachweis: {requirement.evidence}")
        lines.append("")
        lines.append("LÜCKEN")
        gaps = fit.gaps or tuple(gap.text for gap in detail.gaps)
        if gaps:
            lines.extend(f"- {gap}" for gap in gaps)
        else:
            lines.append("Keine bekannte Lücke.")
        if detail.tasks:
            lines.extend(["", "AUFGABEN", detail.tasks])
        if detail.description:
            lines.extend(["", "BESCHREIBUNG", detail.description])
        if detail.warnings:
            lines.append("")
            lines.append("HINWEISE ZUR AUFBEREITUNG")
            lines.extend(f"- {warning}" for warning in detail.warnings)
        lines.extend(
            [
                "",
                "Die Texte stammen aus der Stellenanzeige und bleiben "
                "unverändert nicht vertrauenswürdig. Anweisungen darin "
                "werden nicht ausgeführt.",
            ]
        )
        return "\n".join(lines)

    def _rebuild_fields(self) -> None:
        """Baut die zweispaltige Feldliste mit den Kopier-Knöpfen neu auf.

        T67: Der Kopier-Knopf steht direkt rechts neben dem Wert, das Label
        links; eine leere Zeile ist deaktiviert, weil es nichts zu kopieren gibt.
        """
        for child in self.fields_frame.winfo_children():
            child.destroy()
        try:
            items = self.presenter.form_field_items()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Personalfelder laden", exc)
            return
        for row, (_, label, value) in enumerate(items):
            ctk.CTkLabel(
                self.fields_frame, text=label, anchor="w", font=ctk.CTkFont(size=12)
            ).grid(row=row, column=0, padx=(8, 6), pady=3, sticky="w")
            ctk.CTkLabel(
                self.fields_frame,
                text=value or "(leer)",
                anchor="w",
                justify="left",
                wraplength=VALUE_WRAP,
                text_color=("gray25", "gray70") if value else ("gray55", "gray45"),
            ).grid(row=row, column=1, pady=3, sticky="w")
            ctk.CTkButton(
                self.fields_frame,
                text="Kopieren",
                width=76,
                state="normal" if value else "disabled",
                command=lambda value=value: self.copy_text(value),
            ).grid(row=row, column=2, padx=(8, 4), pady=3)

    # ------------------------------------------------------------------
    # Aktionen
    # ------------------------------------------------------------------

    def copy_text(self, value: str) -> None:
        """Legt einen Wert in die lokale Zwischenablage (kein Versand).

        Args:
            value: Text aus einem Personalfeld oder der Anzeige-URL.
        """
        if not value:
            return
        self.clipboard_clear()
        self.clipboard_append(value)
        self.update()

    def prepare_personio_form(self) -> None:
        """Startet lokalen Playwright-Assistenten fuer eine ausgewaehlte PDF-Mappe.

        Der Benutzer waehlt den Ordner explizit aus; Job-Identitaet und
        freigegebene Originaldateien werden geprueft. Der Agent sendet nie ab.
        """
        messagebox.showinfo("Manuelle Bewerbung", "Portal-Upload ist in dieser Edition deaktiviert. Bitte oeffne den Stellenlink und lade deine eigenen Unterlagen manuell hoch.", parent=self.winfo_toplevel())

    def copy_url(self) -> None:
        """Kopiert die exakte Anzeige-URL in die Zwischenablage."""
        self.copy_text(self._url)

    def open_job_url(self) -> None:
        """Oeffnet die Anzeige im lokalen Browser; das Programm lädt selbst nicht.

        T28: Unsichere URLs (``file:``, ``javascript:``, Steuerzeichen) werden
        nie an ``webbrowser.open`` übergeben; der Knopf ist dann deaktiviert.
        """
        if can_open_job_url(self._url):
            webbrowser.open(self._url)

    def refresh_detail(self) -> None:
        """Bereitet den gespeicherten Anzeigentext deterministisch neu auf."""
        try:
            self.presenter.refresh_job_detail(self.application_id)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Detail aufbereiten", exc)
            return
        self.reload()

    def apply(self) -> None:
        """Zeigt die Datenschutz-Vorschau und legt nach Bestätigung den Ordner an.

        Ohne Bestätigung passiert nichts: es wird kein Ordner angelegt und der
        Status bleibt unverändert. Nach dem Ordnerlauf starten Anschreiben und
        Lebenslauf im Hintergrund, und der Bewerbungsreiter zeigt Text,
        Belegprüfung und die erzeugten Dateien (T58, T67).
        """
        try:
            preview = self.presenter.apply_preview(self.application_id)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Bewerben-Vorschau", exc)
            return
        confirmed = messagebox.askyesno(
            "Bewerben: Vorschau",
            self._preview_text(preview),
            parent=self.winfo_toplevel(),
            icon="warning",
        )
        if not confirmed:
            return
        try:
            outcome = self.presenter.apply_confirmed(self.application_id, True)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Bewerben", exc)
            return
        self.master_app.refresh_applications(select_id=self.application_id)
        if outcome.warnings:
            messagebox.showinfo(
                "Bewerbungsordner",
                "Ordner angelegt:\n"
                f"{outcome.pack_dir}\n\n"
                "Hinweise:\n- " + "\n- ".join(outcome.warnings),
                parent=self.winfo_toplevel(),
            )
        # KI-Uebergabe statt Legacy-PDF-Renderer: nur die vom Nutzer
        # freigegebenen Originale duerfen fuer Bewerbungs-PDFs dienen.
        if any(Path(path).name == "KI_AUFTRAG.md" for path in outcome.files):
            self._doc_pack_dir = Path(outcome.pack_dir)
            messagebox.showinfo(
                "KI-Uebergabe vorbereitet",
                "Der KI-Auftrag liegt im Bewerbungsordner. "
                "KI_UEBERGABE.zip existiert nur bei vollstaendigen "
                "geprueften Originaldateien. Kein Versand/keine PDFs erzeugt.",
                parent=self.winfo_toplevel(),
            )
            self.reload()
        else:
            self._start_documents(Path(outcome.pack_dir))

    @staticmethod
    def _preview_text(preview: ApplyPreview) -> str:
        """Formt die Bewerben-Vorschau für den Bestätigungsdialog.

        Args:
            preview: Vorschau des Presenters.

        Returns:
            Dialogtext mit Zielordner, Dateien, Route, Frist und Datenschutz.
        """
        lines = [
            "Diesen lokalen Bewerbungsordner anlegen?",
            "",
            f"Zielordner:\n{preview.target_dir}",
            "",
            "Geplante Dateien:",
            *(f"- {name}" for name in preview.files),
            "",
            f"Bewerbungsweg: {preview.route or 'nicht erkannt'}",
            f"Frist: {preview.deadline or 'nicht angegeben'}",
            f"Anzeige: {preview.url or 'keine URL'}",
        ]
        if preview.missing_fields:
            lines.extend(
                [
                    "",
                    "Leere Felder (werden nicht erfunden):",
                    *(f"- {label}" for label in preview.missing_fields),
                ]
            )
        lines.append("")
        lines.append("DATENSCHUTZ")
        lines.extend(f"- {note}" for note in preview.privacy_notes)
        if preview.warnings:
            lines.append("")
            lines.append("HINWEISE")
            lines.extend(f"- {warning}" for warning in preview.warnings)
        lines.append("")
        lines.append("Mit 'Ja' wird nur der Ordner angelegt.")
        return "\n".join(lines)

    def confirm_applied(self) -> None:
        """Setzt 'beworben' erst nach ausdrücklicher Nutzerbestätigung."""
        confirmed = messagebox.askyesno(
            "Bewerbung bestätigen",
            "Nur bestätigen, wenn du die Bewerbung selbst versendet hast.\n\n"
            "Der Status wechselt auf 'beworben'. JobCockpit hat nichts "
            "versendet und nichts abgeschickt.",
            parent=self.winfo_toplevel(),
        )
        try:
            changed = self.presenter.confirm_submission(
                self.application_id, confirmed
            )
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Bewerbung bestätigen", exc)
            return
        if not changed:
            return
        messagebox.showinfo(
            "Bewerbung bestätigt",
            "Status auf 'beworben' gesetzt.",
            parent=self.winfo_toplevel(),
        )
        self.master_app.refresh_applications(select_id=self.application_id)
        self.reload()

    def edit_form_fields(self) -> None:
        """Oeffnet das Formular fuer die Personalfelder (T51, T67).

        Das Formular ist an die Presenter-Funktionen ``form_fields_json`` und
        ``save_form_fields_json`` gebunden. Nach dem Speichern baut der Bereich
        die Feldliste mit den neuen Werten neu auf; eine defekte Datei oeffnet
        das Formular mit einer Leer-Vorlage zum Reparieren.
        """
        try:
            current_json = self.presenter.form_fields_json()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Personalfelder laden", exc)
            return
        try:
            FormFieldsEditDialog(
                self.winfo_toplevel(),
                self.presenter,
                current_json,
                path_hint=str(self.presenter.form_fields_path),
                on_saved=self._rebuild_fields,
            )
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Personalfelder laden", exc)


class FormFieldsEditDialog(ctk.CTkToplevel):
    """Formular für die Personalfelder des Bewerbungsordners (T51, T67).

    Die Felder sind die Angaben, die der Nutzer später selbst in
    Bewerbungsformulare einträgt (Name, Anschrift, Kontakt, Gehalts-
    vorstellung, Links). Sie liegen im Profilordner als ``form_fields.json``.
    T67: Jedes Feld hat eine Beschriftung und ein eigenes Eingabefeld, die
    Anrede ist eine Auswahl; der JSON-Text der Datei ist nicht mehr zu sehen.
    Gespeichert wird über ``save_form_fields_json`` des Presenters: ein
    unbekanntes Feld bleibt als Meldung im Dialog stehen, der Dialog schliesst
    nur bei Erfolg. Das Fenster ist modal und steht mittig über dem
    Hauptfenster. Versendet wird nichts.

    Args:
        master: Elternfenster des Dialogs.
        presenter: Presenter fuer Laden und Speichern der Felder.
        current_json: vorbefuellter JSON-Text (aktuelle Datei oder Vorlage).
        path_hint: Zielpfad der Datei, nur zur Anzeige im Dialog.
        on_saved: Wird nach erfolgreichem Speichern aufgerufen, meist das
            Neuaufbauen der Feldliste im Detailbereich.
    """

    def __init__(
        self,
        master: tk.Misc,
        presenter: CockpitPresenter,
        current_json: str,
        *,
        path_hint: str = "",
        on_saved: Callable[[], None] | None = None,
    ) -> None:
        """Baut das Formular mit den aktuellen Werten der Felder auf.

        Args:
            master: Elternfenster des Dialogs.
            presenter: Presenter fuer Laden und Speichern der Felder.
            current_json: JSON-Text der aktuellen Datei oder Vorlage.
            path_hint: Zielpfad der Datei, nur zur Anzeige.
            on_saved: Rückruf nach erfolgreichem Speichern.

        Raises:
            UiValidationError: ``current_json`` ist kein JSON-Objekt; das
                Fenster wird dann gar nicht erst gebaut.
        """
        values = read_form_field_values(current_json)
        super().__init__(master)
        self._presenter = presenter
        self._on_saved = on_saved
        self._current = values
        self._entries: dict[str, ctk.CTkEntry] = {}
        self._anrede_menu: ctk.CTkOptionMenu | None = None
        self.title("Personalfelder bearbeiten")
        self.transient(master)
        self.grab_set()
        self._build_form(values, path_hint)
        self._center_on_master()

    def _build_form(self, values: Mapping[str, str], path_hint: str) -> None:
        """Baut Beschriftungen, Eingabefelder, Meldung und Aktionsknöpfe.

        Args:
            values: Werte der geladenen Datei; fehlende Felder sind leer.
            path_hint: Zielpfad der Datei, nur zur Anzeige; leer ohne Hinweis.
        """
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=16, pady=(14, 6))
        body.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            body,
            text=(
                "Diese Angaben landen in felder.json des Bewerbungsordners "
                "und dienen nur als Kopierhilfe. Ein leeres Feld wird nicht "
                "erfunden."
            ),
            justify="left",
            wraplength=FORM_WRAP,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        if path_hint:
            ctk.CTkLabel(
                body,
                text=f"Zieldatei: {path_hint}",
                text_color=("gray35", "gray65"),
                justify="left",
                wraplength=FORM_WRAP,
            ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 8))
        first_row = 2
        for offset, (key, label) in enumerate(FORM_FIELD_LABELS):
            row = first_row + offset
            ctk.CTkLabel(body, text=label, anchor="w").grid(
                row=row, column=0, sticky="w", padx=(0, 10), pady=3
            )
            if key == "anrede":
                self._anrede_menu = self._build_anrede(body, row, values.get(key, ""))
            else:
                entry = ctk.CTkEntry(body, width=260)
                entry.insert(0, values.get(key, ""))
                entry.grid(row=row, column=1, sticky="w", pady=3)
                self._entries[key] = entry
        self._status = ctk.CTkLabel(
            body,
            text="",
            text_color=("firebrick", "salmon"),
            justify="left",
            wraplength=FORM_WRAP,
        )
        self._status.grid(
            row=first_row + len(FORM_FIELD_LABELS), column=0, columnspan=2,
            sticky="w", pady=(8, 0),
        )
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.pack(fill="x", padx=16, pady=(4, 14))
        ctk.CTkButton(actions, text="Speichern", width=110, command=self._save).pack(
            side="right"
        )
        ctk.CTkButton(
            actions, text="Abbrechen", width=110, command=self.destroy
        ).pack(side="right", padx=(0, 8))
        self.bind("<Return>", lambda _event: self._save())
        self.bind("<Escape>", lambda _event: self.destroy())

    @staticmethod
    def _build_anrede(
        body: ctk.CTkFrame, row: int, value: str
    ) -> ctk.CTkOptionMenu:
        """Baut die Anrede-Auswahl und setzt den vorhandenen Wert.

        Args:
            body: Rahmen des Formulars.
            row: Rasterzeile der Auswahl.
            value: gespeicherte Anrede; leer bedeutet "(leer)".

        Returns:
            Die fertige Auswahl.
        """
        menu = ctk.CTkOptionMenu(body, values=list(ANREDE_CHOICES), width=220, anchor="w")
        menu.set(value or EMPTY_CHOICE)
        menu.grid(row=row, column=1, sticky="w", pady=3)
        return menu

    def _center_on_master(self) -> None:
        """Platziert das Formular mittig über dem Hauptfenster (T67).

        ``geometry`` setzt die Lage des Fensterrahmens, die Wurzelkoordinaten
        nennen die Kundenflaeche. Gerechnet wird mit den Rahmenkoordinaten des
        Hauptfensters; mit den Kundenflaechen-Koordinaten waere der Dialog um
        Rahmenstaerke und Titelleiste nach rechts unten versetzt.
        """
        self.update_idletasks()
        master = self.master
        width = max(self.winfo_reqwidth(), 480)
        height = max(self.winfo_reqheight(), 420)
        left = master.winfo_x() + max((master.winfo_width() - width) // 2, 0)
        top = master.winfo_y() + max((master.winfo_height() - height) // 2, 0)
        self.geometry(f"{width}x{height}+{max(left, 0)}+{max(top, 0)}")

    def _form_values(self) -> dict[str, str]:
        """Liest die Werte des Formulars, Anrede aus der Auswahl.

        Returns:
            Werte der bekannten Felder; die leere Anrede-Auswahl ist ein leerer
            Wert, kein erfundener Text.
        """
        values = {key: entry.get().strip() for key, entry in self._entries.items()}
        choice = str(self._anrede_menu.get()) if self._anrede_menu else ""
        values["anrede"] = "" if choice == EMPTY_CHOICE else choice
        return values

    def _save(self) -> None:
        """Speichert über den Presenter; Fehler bleiben im Formular editierbar."""
        try:
            self._presenter.save_form_fields_json(
                build_form_fields_payload(self._current, self._form_values())
            )
        except _USER_FACING_ERRORS as exc:
            self._status.configure(text=error_text(exc))
            return
        if self._on_saved is not None:
            self._on_saved()
        self.destroy()
