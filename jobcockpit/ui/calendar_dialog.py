"""Kalender-Dialog und Termin-Editor (T14): Termine, Fristen und
Terminvorschläge aus Mails mit Übernahme erst nach Bestätigung sowie der
ICS-Export.

Der Kalender versendet nichts und bewerben kann er auch nicht.
"""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from datetime import (
    date,
    datetime,
    timedelta,
)
from tkinter import (
    filedialog,
    messagebox,
)
from dataclasses import replace

import customtkinter as ctk

from jobcockpit.calendar.models import CalendarEvent
from jobcockpit.ui.presenter import CockpitPresenter
from jobcockpit.calendar.suggestions import EventSuggestion
from jobcockpit.ui.common import (
    SectionContainer,
    _USER_FACING_ERRORS,
    call_guarded,
)
from jobcockpit.calendar.service import mail_provenance_note


# ---------------------------------------------------------------------------
# Kalender (T14/T16): Termin-Editor, Monats-, Wochen- und Agenda-Ansicht
# ---------------------------------------------------------------------------


class CalendarEventEditor(ctk.CTkToplevel):
    """Editor für einen einzelnen Kalendertermin.

    Prüft Datum (JJJJ-MM-TT) und Zeit (HH:MM) formal, lehnt ein Ende vor
    dem Start ab und zeigt Terminkonflikte als Warnung - gespeichert wird
    der Termin trotzdem, denn der Kalenderdienst führt Konflikte nur
    nachweisbar, er verhindert sie nicht. Der Editor kennt drei Modi:
    neuen Termin anlegen, bestehenden Termin ändern und einen
    Mail-Terminvorschlag mit korrigierten Werten übernehmen.

    Args:
        master: Elternfenster des Dialogs.
        presenter: Presenter für Speichern und Löschen.
        event: Bestehender Termin oder None für einen neuen Termin.
        default_start: Vorausgewählter Beginn für neue Termine.
        suggestion: Terminvorschlag aus einer Mail im Übernahmemodus.
    """

    def __init__(
        self,
        master: tk.Misc,
        presenter: CockpitPresenter,
        *,
        event: CalendarEvent | None = None,
        default_start: datetime | None = None,
        suggestion: EventSuggestion | None = None,
    ) -> None:
        """Baut das Eingabeformular mit den Ausgangswerten auf."""
        super().__init__(master)
        self._presenter = presenter
        self._event = event
        self._suggestion = suggestion
        self._saved = False
        if suggestion is not None:
            self.title("Terminvorschlag übernehmen")
        elif event is not None:
            self.title("Termin bearbeiten")
        else:
            self.title("Neuer Termin")
        self.geometry("520x470")
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()
        base = (
            event.start_local
            if event is not None
            else (
                (suggestion.start_local if suggestion is not None else None)
                or default_start
                or datetime.now().replace(
                    hour=9, minute=0, second=0, microsecond=0
                )
            )
        )
        end = (
            event.end_local
            if event is not None
            else (
                (suggestion.end_local if suggestion is not None else None)
                or base + timedelta(hours=1)
            )
        )
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14, pady=12)
        self._title = self._field(
            body,
            "Titel",
            event.title if event is not None else (
                suggestion.title if suggestion is not None else ""
            ),
        )
        self._location = self._field(
            body,
            "Ort",
            event.location if event is not None else (
                suggestion.location if suggestion is not None else ""
            ),
        )
        self._start_date = self._field(
            body, "Start-Datum (JJJJ-MM-TT)", base.date().isoformat()
        )
        self._start_time = self._field(
            body, "Start-Zeit (HH:MM)", base.strftime("%H:%M")
        )
        self._end_date = self._field(
            body, "End-Datum (JJJJ-MM-TT)", end.date().isoformat()
        )
        self._end_time = self._field(
            body, "End-Zeit (HH:MM)", end.strftime("%H:%M")
        )
        self._note = self._field(
            body,
            "Notiz",
            event.note
            if event is not None
            else (
                mail_provenance_note(suggestion.feedback_id)
                if suggestion is not None
                else ""
            ),
        )
        self._status = ctk.CTkLabel(
            body, text="", text_color="#c0392b", justify="left", wraplength=460
        )
        self._status.pack(anchor="w", pady=(6, 0))
        actions = ctk.CTkFrame(body, fg_color="transparent")
        actions.pack(fill="x", pady=(10, 0))
        ctk.CTkButton(actions, text="Speichern", command=self._save).pack(
            side="left"
        )
        ctk.CTkButton(actions, text="Abbrechen", command=self.destroy).pack(
            side="left", padx=8
        )
        if event is not None:
            ctk.CTkButton(actions, text="Löschen", command=self._delete).pack(
                side="right"
            )

    @property
    def saved(self) -> bool:
        """True, wenn der Termin gespeichert oder gelöscht wurde."""
        return self._saved

    @staticmethod
    def _field(parent: ctk.CTkFrame, label: str, value: str) -> ctk.CTkEntry:
        """Beschriftetes Eingabefeld.

        Args:
            parent: Rahmen für das Feld.
            label: Beschriftung.
            value: Anfangswert.

        Returns:
            Das Eingabefeld.
        """
        ctk.CTkLabel(parent, text=label).pack(anchor="w")
        entry = ctk.CTkEntry(parent, width=460)
        entry.insert(0, value)
        entry.pack(fill="x", pady=(0, 6))
        return entry

    def _read(self) -> tuple[datetime, datetime] | None:
        """Liest und prüft die Eingaben.

        Returns:
            ``(start_local, end_local)`` als naive Berliner Wandzeit oder
            ``None`` bei Formelfehlern; die Meldung erscheint im Statusfeld.
        """
        if not self._title.get().strip():
            self._status.configure(text="Titel fehlt.")
            return None
        try:
            start = datetime.fromisoformat(
                f"{self._start_date.get().strip()} "
                f"{self._start_time.get().strip()}"
            )
            end = datetime.fromisoformat(
                f"{self._end_date.get().strip()} "
                f"{self._end_time.get().strip()}"
            )
        except ValueError:
            self._status.configure(
                text="Datum/Zeit ungültig: JJJJ-MM-TT und HH:MM erwartet."
            )
            return None
        if end <= start:
            self._status.configure(
                text="Das Ende muss nach dem Start liegen."
            )
            return None
        return start, end

    def _save(self) -> None:
        """Speichert den Termin (bzw. übernimmt den Vorschlag).

        Im Übernahmemodus werden auch die bearbeiteten Felder Titel, Ort
        und Notiz übergeben, sonst gingen die Eingaben des Nutzers verloren
        (T46). Konflikte werden als Warnung gezeigt, blockieren das
        Speichern nicht; der Kalender ist ein reines Planungswerkzeug.
        Scheitert die Konfliktprüfung selbst, wird das nur gemeldet (T45) -
        der gespeicherte Termin geht nicht verloren.
        """
        read = self._read()
        if read is None:
            return
        start, end = read
        try:
            if self._suggestion is not None:
                event = self._presenter.adopt_suggestion(
                    self._suggestion,
                    start_local=start,
                    end_local=end,
                    title=self._title.get().strip(),
                    location=self._location.get().strip(),
                    note=self._note.get().strip(),
                )
            elif self._event is None:
                event = self._presenter.create_event(
                    title=self._title.get().strip(),
                    start_local=start,
                    end_local=end,
                    location=self._location.get().strip(),
                    note=self._note.get().strip(),
                )
            else:
                event = self._presenter.update_event(
                    replace(
                        self._event,
                        title=self._title.get().strip(),
                        start_local=start,
                        end_local=end,
                        location=self._location.get().strip(),
                        note=self._note.get().strip(),
                    )
                )
        except _USER_FACING_ERRORS as exc:
            self._status.configure(text=str(exc))
            return
        self._saved = True

        def warn_failed_conflict_check(exc: Exception) -> None:
            messagebox.showwarning(
                "Terminkonflikt",
                f"Die Konfliktprüfung ist fehlgeschlagen: {exc}\n"
                "Der Termin ist gespeichert.",
                parent=self.winfo_toplevel(),
            )

        conflicts = call_guarded(
            "Terminkonflikte prüfen",
            lambda: self._presenter.event_conflicts(event.id),
            warn_failed_conflict_check,
        )
        if conflicts:
            names = ", ".join(other.title for other in conflicts)
            messagebox.showwarning(
                "Terminkonflikt",
                f"Der Termin überschneidet sich mit: {names}",
                parent=self.winfo_toplevel(),
            )
        self.destroy()

    def _delete(self) -> None:
        """Löscht den Termin nach ausdrücklicher Bestätigung."""
        if self._event is None:
            return
        if not messagebox.askyesno(
            "Termin löschen",
            f"‚{self._event.title}' wirklich löschen?",
            parent=self.winfo_toplevel(),
        ):
            return
        try:
            self._presenter.delete_event(self._event.id)
        except _USER_FACING_ERRORS as exc:
            self._status.configure(text=str(exc))
            return
        self._saved = True
        self.destroy()


class CalendarDialog(ctk.CTkFrame):
    """Kalenderbereich mit Monats-, Wochen- und Agenda-Ansicht.

    Der Bereich zeigt Termine des Kalenderdienstes, erlaubt Anlegen,
    Bearbeiten und Löschen, übernimmt Terminvorschläge aus
    Mail-Rückmeldungen erst nach ausdrücklicher Bestätigung im Editor
    und exportiert bestätigte Termine als ICS-Datei. Kein Termin löst
    eine Bewerbung oder Mailaktion aus; versendet wird nichts.

    Args:
        master: Bereichsrahmen mit Presenter und Fehleranzeige.
    """

    _WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")

    def __init__(self, master: SectionContainer) -> None:
        """Baut Kopf, Umschalter und Inhalt auf und füllt ihn."""
        super().__init__(master, corner_radius=0)
        self.master_app = master.master_app
        self.presenter = master.presenter
        self._view = "Monat"
        self._month = datetime.now().replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
        self._week = _week_start(datetime.now())
        self._build()
        self._refresh()

    def _build(self) -> None:
        """Erzeugt Hinweis, Umschalter, Navigation und Inhaltsrahmen."""
        ctk.CTkLabel(
            self,
            text=(
                "Nur Planung: Der Kalender versendet nichts und bewirbt "
                "niemanden. Termine aus Mails bleiben Vorschläge, bis du "
                "sie im Editor bestätigst."
            ),
            justify="left",
            wraplength=900,
            text_color=("gray35", "gray65"),
        ).pack(fill="x", padx=14, pady=(12, 4))
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=10, pady=4)
        for name in ("Monat", "Woche", "Agenda"):
            ctk.CTkButton(bar, text=name, width=80, command=lambda n=name: self._set_view(n)).pack(
                side="left", padx=(0, 6)
            )
        ctk.CTkButton(bar, text="◀", width=34, command=self._back).pack(
            side="left", padx=(10, 0)
        )
        self._period = ctk.CTkLabel(bar, text="", font=ctk.CTkFont(size=14, weight="bold"))
        self._period.pack(side="left", padx=8)
        ctk.CTkButton(bar, text="▶", width=34, command=self._forward).pack(
            side="left"
        )
        ctk.CTkButton(bar, text="Heute", width=70, command=self._today).pack(
            side="left", padx=6
        )
        ctk.CTkButton(
            bar, text="Neuer Termin", command=lambda: self._edit(None)
        ).pack(side="right")
        ctk.CTkButton(
            bar, text="ICS exportieren", command=self._export_ics
        ).pack(side="right", padx=6)
        self._status = ctk.CTkLabel(self, text="", text_color=("gray35", "gray65"))
        self._status.pack(fill="x", padx=14)
        self._body = ctk.CTkFrame(self, fg_color="transparent")
        self._body.pack(fill="both", expand=True, padx=12, pady=(4, 12))

    # --- Navigation ------------------------------------------------------

    def _set_view(self, name: str) -> None:
        """Wechselt die Ansicht.

        Args:
            name: ``Monat``, ``Woche`` oder ``Agenda``.
        """
        self._view = name
        self._refresh()

    def _back(self) -> None:
        """Einen Monat zurück (Monat) bzw. eine Woche (Woche)."""
        if self._view == "Woche":
            self._week -= timedelta(days=7)
        else:
            self._month = _month_shift(self._month, -1)
        self._refresh()

    def _forward(self) -> None:
        """Einen Monat bzw. eine Woche vorwärts."""
        if self._view == "Woche":
            self._week += timedelta(days=7)
        else:
            self._month = _month_shift(self._month, 1)
        self._refresh()

    def _today(self) -> None:
        """Springt zum aktuellen Monat bzw. zur aktuellen Woche."""
        self._month = datetime.now().replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
        self._week = _week_start(datetime.now())
        self._refresh()

    # --- Inhalt ----------------------------------------------------------

    def _refresh(self) -> None:
        """Baut die gewählte Ansicht neu auf und meldet Fehler im UI (T45).

        Die Ansichten lesen Termine und Vorschläge über den Presenter; ein
        Fehler dabei darf das Programm nicht beenden, sondern erscheint als
        Fehlerdialog über dem weiterhin bedienbaren Kalender.
        """
        for child in self._body.winfo_children():
            child.destroy()
        if self._view == "Monat":
            self._period.configure(text=_month_name(self._month))
            build = self._build_month
        elif self._view == "Woche":
            self._period.configure(text=f"Woche ab {self._week.isoformat()}")
            build = self._build_week
        else:
            self._period.configure(text="Kommende Termine")
            build = self._build_agenda
        call_guarded(
            f"Kalenderansicht '{self._view}'",
            build,
            lambda exc: self.master_app.show_error("Kalender anzeigen", exc),
        )

    def _build_month(self) -> None:
        """Monatsraster: Tag anklicken = neuer Termin, Termin = bearbeiten."""
        grid = ctk.CTkFrame(self._body, fg_color="transparent")
        grid.pack(fill="both", expand=True)
        for index, name in enumerate(self._WEEKDAYS):
            ctk.CTkLabel(
                grid, text=name, font=ctk.CTkFont(size=12, weight="bold")
            ).grid(row=0, column=index, sticky="w", padx=4, pady=(0, 4))
        first = self._month.replace(day=1)
        grid_start = first - timedelta(days=first.weekday())
        today = datetime.now().date()
        events = self.presenter.events_between(
            grid_start, grid_start + timedelta(days=42)
        )
        by_day: dict[date, list[CalendarEvent]] = {}
        for event in events:
            by_day.setdefault(event.start_local.date(), []).append(event)
        for offset in range(42):
            day = (grid_start + timedelta(days=offset)).date()
            cell = ctk.CTkFrame(
                grid,
                fg_color=("gray85", "gray25")
                if day == today and day.month == first.month
                else "transparent",
                corner_radius=6,
            )
            cell.grid(
                row=1 + offset // 7,
                column=offset % 7,
                sticky="nsew",
                padx=2,
                pady=2,
            )
            grid.grid_rowconfigure(1 + offset // 7, weight=1)
            grid.grid_columnconfigure(offset % 7, weight=1)
            day_events = sorted(by_day.get(day, []), key=lambda e: e.start_local)
            label = ctk.CTkLabel(
                cell,
                text=str(day.day),
                font=ctk.CTkFont(size=11, weight="bold"),
                anchor="nw",
            )
            label.pack(fill="x", padx=4, pady=(2, 0))
            label.bind(
                "<Button-1>", lambda _e, d=day: self._edit(None, d)
            )
            for event in day_events[:3]:
                event_label = ctk.CTkLabel(
                    cell,
                    text=f"{event.start_local:%H:%M} {event.title}"[:26],
                    anchor="w",
                    text_color=("gray20", "gray80"),
                )
                event_label.pack(fill="x", padx=4)
                event_label.bind("<Button-1>", lambda _e, ev=event: self._edit(ev))
            if len(day_events) > 3:
                ctk.CTkLabel(
                    cell,
                    text=f"+{len(day_events) - 3} weitere",
                    anchor="w",
                    text_color=("gray45", "gray60"),
                ).pack(fill="x", padx=4)

    def _build_week(self) -> None:
        """Sieben-Tage-Liste mit Terminen und Aktionsbuttons."""
        frame = ctk.CTkScrollableFrame(self._body)
        frame.pack(fill="both", expand=True)
        for offset in range(7):
            day = self._week + timedelta(days=offset)
            day_events = self.presenter.events_between(
                datetime.combine(day, datetime.min.time()),
                datetime.combine(day, datetime.min.time()) + timedelta(days=1),
            )
            ctk.CTkLabel(
                frame,
                text=f"{self._WEEKDAYS[day.weekday()]} {day.isoformat()}",
                font=ctk.CTkFont(size=13, weight="bold"),
            ).grid(row=offset * 2, column=0, sticky="w", pady=(8, 2))
            row_box = ctk.CTkFrame(frame, fg_color="transparent")
            row_box.grid(row=offset * 2 + 1, column=0, sticky="ew")
            if not day_events:
                ctk.CTkLabel(
                    row_box, text="keine Termine",
                    text_color=("gray45", "gray60"),
                ).pack(side="left", padx=8)
            for event in day_events:
                entry = ctk.CTkFrame(row_box, fg_color="transparent")
                entry.pack(side="left", padx=4)
                ctk.CTkLabel(
                    entry,
                    text=f"{event.start_local:%H:%M}-{event.end_local:%H:%M}  "
                    f"{event.title}",
                ).pack(side="left")
                ctk.CTkButton(
                    entry,
                    text="Bearbeiten",
                    width=80,
                    command=lambda e=event: self._edit(e),
                ).pack(side="left", padx=(6, 0))
                ctk.CTkButton(
                    entry,
                    text="Löschen",
                    width=70,
                    command=lambda e=event: self._delete_event(e),
                ).pack(side="left", padx=(4, 0))

    def _build_agenda(self) -> None:
        """Agenda der kommenden Termine inklusive Terminvorschläge."""
        frame = ctk.CTkScrollableFrame(self._body)
        frame.pack(fill="both", expand=True)
        events = self.presenter.upcoming_events(days=60)
        if not events:
            ctk.CTkLabel(
                frame,
                text=(
                    "Keine anstehenden Termine. Lege einen Termin an oder "
                    "übernimm einen Terminvorschlag aus dem Mail-Postfach."
                ),
                text_color=("gray45", "gray60"),
            ).grid(row=0, column=0, sticky="w", pady=12)
        for index, event in enumerate(events):
            card = ctk.CTkFrame(frame)
            card.grid(row=index + 1, column=0, sticky="ew", pady=4)
            ctk.CTkLabel(
                card,
                text=(
                    f"{event.start_local:%a, %d.%m.%Y %H:%M} - "
                    f"{event.end_local:%H:%M} Uhr"
                ),
                font=ctk.CTkFont(size=13, weight="bold"),
            ).pack(anchor="w", padx=12, pady=(8, 0))
            ctk.CTkLabel(card, text=event.title, anchor="w").pack(
                anchor="w", padx=12
            )
            if event.location:
                ctk.CTkLabel(
                    card, text=f"Ort: {event.location}",
                    text_color=("gray45", "gray60"),
                ).pack(anchor="w", padx=12)
            if event.note:
                ctk.CTkLabel(
                    card, text=event.note, text_color=("gray45", "gray60")
                ).pack(anchor="w", padx=12)
            row = ctk.CTkFrame(card, fg_color="transparent")
            row.pack(fill="x", padx=12, pady=(2, 8))
            ctk.CTkLabel(
                row,
                text=f"Quelle: {event.origin.value}",
                text_color=("gray45", "gray60"),
            ).pack(side="left")
            ctk.CTkButton(
                row, text="Löschen", width=70,
                command=lambda e=event: self._delete_event(e),
            ).pack(side="right")
            ctk.CTkButton(
                row, text="Bearbeiten", width=80,
                command=lambda e=event: self._edit(e),
            ).pack(side="right", padx=4)
        suggestions = self.presenter.calendar_suggestions()
        if suggestions:
            head_row = len(events) + 1
            ctk.CTkLabel(
                frame,
                text=f"Terminvorschläge aus Mails ({len(suggestions)})",
                font=ctk.CTkFont(size=14, weight="bold"),
            ).grid(row=head_row, column=0, sticky="w", pady=(16, 4))
            for index, suggestion in enumerate(suggestions):
                card = ctk.CTkFrame(frame)
                card.grid(row=head_row + 1 + index, column=0, sticky="ew", pady=4)
                when = (
                    f"{suggestion.start_local:%d.%m.%Y %H:%M} Uhr"
                    if suggestion.start_local is not None
                    else "Zeit noch unklar"
                )
                ctk.CTkLabel(
                    card,
                    text=f"Vorschlag: {suggestion.title}  ({when})",
                    font=ctk.CTkFont(size=13, weight="bold"),
                ).pack(anchor="w", padx=12, pady=(8, 0))
                if suggestion.location:
                    ctk.CTkLabel(
                        card, text=f"Ort: {suggestion.location}",
                        text_color=("gray45", "gray60"),
                    ).pack(anchor="w", padx=12)
                for question in suggestion.questions:
                    ctk.CTkLabel(
                        card, text=f"Offene Frage: {question}",
                        text_color=("gray45", "gray60"),
                    ).pack(anchor="w", padx=12)
                ctk.CTkLabel(
                    card,
                    text=(
                        "Aus einer Mail erkannt - erst nach deiner "
                        "Bestätigung im Kalender."
                    ),
                    text_color=("gray45", "gray60"),
                ).pack(anchor="w", padx=12)
                ctk.CTkButton(
                    card,
                    text="Uebernehmen",
                    command=lambda s=suggestion: self._adopt(s),
                ).pack(anchor="e", padx=12, pady=(2, 8))

    # --- Aktionen --------------------------------------------------------

    def _edit(
        self,
        event: CalendarEvent | None,
        default_day: date | None = None,
    ) -> None:
        """Oeffnet den Termineditor und aktualisiert die Ansicht.

        Args:
            event: Bestehender Termin oder None für einen neuen.
            default_day: Datum-Vorauswahl für neue Termine.
        """
        default_start = (
            datetime.combine(default_day, datetime.min.time()) + timedelta(hours=9)
            if default_day is not None
            else None
        )
        editor = CalendarEventEditor(
            self.winfo_toplevel(),
            self.presenter,
            event=event,
            default_start=default_start,
        )
        self.wait_window(editor)
        if editor.saved:
            self._refresh()

    def _adopt(self, suggestion: EventSuggestion) -> None:
        """Oeffnet den Editor im Übernahmemodus für einen Vorschlag.

        Args:
            suggestion: Der Terminvorschlag aus einer Mail.
        """
        editor = CalendarEventEditor(
            self.winfo_toplevel(), self.presenter, suggestion=suggestion
        )
        self.wait_window(editor)
        if editor.saved:
            self._status.configure(
                text="Vorschlag übernommen - nichts wurde versendet."
            )
            self._refresh()

    def _delete_event(self, event: CalendarEvent) -> None:
        """Löscht einen Termin nach ausdrücklicher Bestätigung.

        Args:
            event: Der Termin.
        """
        if not messagebox.askyesno(
            "Termin löschen",
            f"‚{event.title}' wirklich löschen?",
            parent=self.winfo_toplevel(),
        ):
            return
        try:
            self.presenter.delete_event(event.id)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Termin löschen", exc)
            return
        self._refresh()

    def _export_ics(self) -> None:
        """Exportiert bestätigte Termine als ICS-Datei (lokal, kein Versand)."""
        path = filedialog.asksaveasfilename(
            parent=self.winfo_toplevel(),
            title="ICS-Datei speichern",
            defaultextension=".ics",
            filetypes=[("ICS-Kalender", "*.ics")],
        )
        if not path:
            return
        try:
            count = self.presenter.export_ics(Path(path))
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("ICS exportieren", exc)
            return
        self._status.configure(
            text=f"{count} Termine exportiert nach {path}. Nichts wurde versendet."
        )


def _week_start(moment: datetime) -> date:
    """Montag der Woche zu einem Zeitpunkt.

    Args:
        moment: Beliebiger Zeitpunkt.

    Returns:
        Das Datum des Wochenmontags.
    """
    return (moment - timedelta(days=moment.weekday())).date()


def _month_shift(moment: datetime, months: int) -> datetime:
    """Verschiebt ein Datum um Monate (Tag bleibt 1).

    Args:
        moment: Ausgangspunkt (Tag wird ignoriert).
        months: Monate vorwärts (positiv) oder rückwärts (negativ).

    Returns:
        Neuer Monatserster als Zeitpunkt.
    """
    index = moment.year * 12 + (moment.month - 1) + months
    return datetime(index // 12, index % 12 + 1, 1)


def _month_name(moment: datetime) -> str:
    """Deutschsprachiger Monatsname mit Jahr.

    Args:
        moment: Beliebiger Zeitpunkt im Monat.

    Returns:
        Name wie ``Oktober 2026``.
    """
    names = (
        "Januar",
        "Februar",
        "März",
        "April",
        "Mai",
        "Juni",
        "Juli",
        "August",
        "September",
        "Oktober",
        "November",
        "Dezember",
    )
    return f"{names[moment.month - 1]} {moment.year}"
