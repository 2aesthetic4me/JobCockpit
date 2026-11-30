"""Der Suchprofil-Bereich: Liste, Filtertest und Bearbeiten-Formular (T62).

Seit der Aufteilung in T62 stehen diese Klassen in einem eigenen Modul
(zuvor ``ui/app.py``). Profile werden ueber den Presenter gespeichert; die
Eingabefelder des Bearbeiten-Formulars stammen aus ``profile_form``, damit
die Feldregeln nicht zweimal gepflegt werden.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

import customtkinter as ctk

from jobcockpit.domain.search_profile import SearchProfile, TermGroup
from jobcockpit.ui.common import SectionContainer, _USER_FACING_ERRORS
from jobcockpit.ui.exceptions import UiError
from jobcockpit.ui.presenter import CockpitPresenter
from jobcockpit.ui.profile_form import (
    COMBINATION_LABELS,
    build_search_profile,
    combination_to_label,
    format_term_groups,
)


class SearchProfilesDialog(ctk.CTkFrame):
    """Phase-2-Bereich (T07): Suchprofile verwalten und Filtertest ausführen.

    Profile werden über den Presenter in der Tabelle search_profiles
    gespeichert. Der Filtertest prüft einen frei eingegebenen Probetext
    gegen das markierte Profil und zeigt die nachvollziehbare Begründung.
    """

    def __init__(
        self, master: SectionContainer, parent: ctk.CTkFrame | None = None
    ) -> None:
        """Baut den Bereich auf und verdrahtet ihn mit dem Presenter des Apps.

        Args:
            master: Bereichsrahmen mit Presenter des Hauptfensters.
            parent: Optionaler Rahmen, in dem der Dialog tatsächlich liegt
                (T65: Reiter des Verwaltungsbereichs); None nimmt ``master``.
        """
        super().__init__(parent if parent is not None else master,
                         corner_radius=0)
        self.master_app = master.master_app
        self.presenter = master.presenter
        self._build()
        self.refresh_profiles()

    def _build(self) -> None:
        """Erzeugt Profilliste, Aktionsleiste, Anlagezeile und Filtertest."""
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            self, text="SUCHPROFILE", font=ctk.CTkFont(size=14, weight="bold")
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(10, 4))

        frame = ctk.CTkFrame(self, fg_color="transparent")
        frame.grid(row=1, column=0, sticky="nsew", padx=12, pady=4)
        frame.grid_rowconfigure(0, weight=1)
        frame.grid_columnconfigure(0, weight=1)
        self.profiles_tree = ttk.Treeview(
            frame,
            columns=("name", "active", "groups"),
            show="headings",
            height=12,
        )
        for name, heading, width in (
            ("name", "Name", 260),
            ("active", "Aktiv", 80),
            ("groups", "Begriffsgruppen", 480),
        ):
            self.profiles_tree.heading(name, text=heading)
            self.profiles_tree.column(name, width=width, anchor="w")
        bar = ttk.Scrollbar(frame, orient="vertical", command=self.profiles_tree.yview)
        self.profiles_tree.configure(yscrollcommand=bar.set)
        self.profiles_tree.grid(row=0, column=0, sticky="nsew")
        bar.grid(row=0, column=1, sticky="ns")
        # T51: Doppelklick oeffnet dasselbe Bearbeitungsformular wie der Knopf.
        self.profiles_tree.bind("<Double-1>", lambda event: self.edit_profile())

        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.grid(row=2, column=0, sticky="ew", padx=8, pady=(2, 6))
        for text, command in (
            ("Presets laden", self.seed_presets),
            ("Bearbeiten", self.edit_profile),
            ("Aktiv/Inaktiv", self.toggle_active),
            ("Löschen", self.delete_profile),
            ("Aktualisieren", self.refresh_profiles),
        ):
            ctk.CTkButton(actions, text=text, command=command).pack(side="left", padx=3)

        new_row = ctk.CTkFrame(self, fg_color="transparent")
        new_row.grid(row=3, column=0, sticky="ew", padx=8, pady=(0, 6))
        self.new_name = ctk.CTkEntry(new_row, placeholder_text="Profilname")
        self.new_name.pack(side="left", padx=3, fill="x", expand=True)
        self.new_terms = ctk.CTkEntry(
            new_row, placeholder_text="Begriffe, kommagetrennt (z. B. CAD, Konstruktion)"
        )
        self.new_terms.pack(side="left", padx=3, fill="x", expand=True)
        ctk.CTkButton(
            new_row, text="Anlegen", width=90, command=self.create_profile
        ).pack(side="left", padx=3)

        test_frame = ctk.CTkFrame(self)
        test_frame.grid(row=4, column=0, sticky="ew", padx=8, pady=(4, 12))
        ctk.CTkLabel(
            test_frame, text="Filtertest (Profil markieren):"
        ).grid(row=0, column=0, padx=(10, 6), pady=(8, 4), sticky="w")
        self.test_text = ctk.CTkEntry(
            test_frame, placeholder_text="Probetitel und -beschreibung"
        )
        self.test_text.grid(row=1, column=0, padx=10, sticky="ew")
        self.test_location = ctk.CTkEntry(
            test_frame, placeholder_text="Testort (optional)"
        )
        self.test_location.grid(row=1, column=1, padx=(0, 6), sticky="ew")
        ctk.CTkButton(
            test_frame, text="Testen", width=90, command=self.test_profile
        ).grid(row=1, column=2, padx=(0, 10))
        self.test_result = ctk.CTkLabel(
            test_frame, text="—", justify="left", wraplength=820
        )
        self.test_result.grid(row=2, column=0, columnspan=3, padx=10, pady=(4, 8),
                              sticky="w")
        test_frame.grid_columnconfigure(0, weight=3)
        test_frame.grid_columnconfigure(1, weight=1)

    def refresh_profiles(self) -> None:
        """Lädt die Profilliste neu; iid trägt die Profil-ID."""
        self.profiles_tree.delete(*self.profiles_tree.get_children())
        for profile in self.presenter.list_search_profiles():
            groups = "; ".join(
                f"{group.label or 'Gruppe'}: {', '.join(group.terms)}"
                for group in profile.term_groups
            )
            self.profiles_tree.insert(
                "",
                "end",
                iid=str(profile.id),
                values=(profile.name, "ja" if profile.active else "nein", groups),
            )

    def _selected_profile_id(self) -> int | None:
        """Liefert die ID des markierten Profils oder None mit Hinweis."""
        selected = self.profiles_tree.selection()
        if not selected:
            messagebox.showinfo(
                "Suchprofile", "Bitte zuerst ein Profil markieren.", parent=self.winfo_toplevel()
            )
            return None
        return int(selected[0])

    def seed_presets(self) -> None:
        """Legt die drei Standardprofile idempotent an."""
        created = self.presenter.seed_search_profile_presets()
        self.refresh_profiles()
        messagebox.showinfo(
            "Suchprofile",
            f"{created} Preset(s) neu angelegt; alle sind aktiv.",
            parent=self.winfo_toplevel(),
        )

    def create_profile(self) -> None:
        """Legt ein einfaches Profil mit einer Begriffsgruppe an."""
        terms = tuple(
            term.strip()
            for term in self.new_terms.get().split(",")
            if term.strip()
        )
        profile = SearchProfile(
            name=self.new_name.get(),
            term_groups=(TermGroup(label="Beruf", terms=terms),) if terms else (),
        )
        try:
            self.presenter.create_search_profile(profile)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Suchprofil anlegen", exc)
            return
        self.new_name.delete(0, "end")
        self.new_terms.delete(0, "end")
        self.refresh_profiles()

    def edit_profile(self) -> None:
        """Oeffnet das Bearbeitungsformular fuer das markierte Profil (T51)."""
        profile_id = self._selected_profile_id()
        if profile_id is None:
            return
        profile = self.presenter.get_search_profile(profile_id)
        if profile is None:
            self.master_app.show_error(
                "Suchprofil bearbeiten",
                UiError(f"Suchprofil mit ID {profile_id} wurde nicht gefunden."),
            )
            self.refresh_profiles()
            return
        SearchProfileEditDialog(
            self.winfo_toplevel(),
            self.presenter,
            profile,
            on_saved=self.refresh_profiles,
        )

    def toggle_active(self) -> None:
        """Schaltet das markierte Profil zwischen aktiv und inaktiv um."""
        profile_id = self._selected_profile_id()
        if profile_id is None:
            return
        try:
            current = next(
                p for p in self.presenter.list_search_profiles()
                if p.id == profile_id
            )
            self.presenter.set_search_profile_active(profile_id, not current.active)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Suchprofil aktivieren", exc)
            return
        self.refresh_profiles()

    def delete_profile(self) -> None:
        """Löscht das markierte Profil nach Bestätigung."""
        profile_id = self._selected_profile_id()
        if profile_id is None:
            return
        if not messagebox.askyesno(
            "Suchprofil löschen",
            f"Suchprofil mit ID {profile_id} wirklich löschen?",
            parent=self.winfo_toplevel(),
        ):
            return
        try:
            self.presenter.delete_search_profile(profile_id)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Suchprofil löschen", exc)
            return
        self.refresh_profiles()

    def test_profile(self) -> None:
        """Führt den Filtertest des markierten Profils auf den Probetext aus."""
        profile_id = self._selected_profile_id()
        if profile_id is None:
            return
        try:
            result = self.presenter.test_search_profile(
                profile_id, self.test_text.get(), self.test_location.get().strip()
            )
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Filtertest", exc)
            return
        verdict = "TREFFER" if result.matched else "kein Treffer"
        self.test_result.configure(text=f"{verdict} — {result.reason}")


class SearchProfileEditDialog(ctk.CTkToplevel):
    """Bearbeitungsformular für ein bestehendes Suchprofil (T51).

    Zeigt dieselben Eingaben wie die Anlagezeile, aber vorbefüllt und
    zusätzlich die Kriterien, die Presets mitbringen: mehrere Begriffs-
    gruppen (eine Gruppe pro Zeile), UND/ODER-Verknüpfung, Ausschluss,
    Orte, Mindest- und Abfragebegriffe. Speichern ruft
    ``update_search_profile`` des Presenters auf; abgelehnte Eingaben
    (Doppelname, leere Kriterien) bleiben als Meldung im Dialog stehen,
    damit nichts verloren geht.

    Args:
        master: Elternfenster des Dialogs.
        presenter: Presenter für die Aktualisierung des Profils.
        profile: Das zu bearbeitende, gespeicherte Profil.
        on_saved: Wird nach erfolgreichem Speichern aufgerufen, meist die
            Aktualisierung der Profilliste.
    """

    def __init__(
        self,
        master: tk.Misc,
        presenter: CockpitPresenter,
        profile: SearchProfile,
        *,
        on_saved: Callable[[], None] | None = None,
    ) -> None:
        """Baut das Formular mit den aktuellen Werten des Profils auf."""
        super().__init__(master)
        self._presenter = presenter
        self._profile = profile
        self._on_saved = on_saved
        self.title(f"Suchprofil bearbeiten — {profile.name}")
        self.geometry("620x680")
        self.resizable(False, False)
        self.transient(master)
        self.grab_set()
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=14, pady=12)
        self._name = self._field(body, "Name", profile.name)

        ctk.CTkLabel(
            body,
            text=(
                "Begriffsgruppen — eine Gruppe pro Zeile, "
                "Begriffe durch Komma (z. B. Beruf: CAD, Konstruktion)"
            ),
        ).pack(anchor="w")
        self._groups = ctk.CTkTextbox(body, height=90)
        self._groups.insert("1.0", format_term_groups(profile.term_groups))
        self._groups.pack(fill="x", pady=(0, 6))

        combination_row = ctk.CTkFrame(body, fg_color="transparent")
        combination_row.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(combination_row, text="Gruppen verknüpfen mit").pack(
            side="left", padx=(0, 6)
        )
        self._combination = ctk.CTkOptionMenu(
            combination_row, values=[label for _, label in COMBINATION_LABELS], width=230
        )
        self._combination.set(combination_to_label(profile.group_combination))
        self._combination.pack(side="left")

        self._exclude = self._field(
            body, "Ausschlussbegriffe (Komma)", ", ".join(profile.exclude_terms)
        )
        self._locations = self._field(
            body, "Ortsliste (Komma, leer = überall)", ", ".join(profile.locations)
        )
        self._minimum = self._field(
            body, "Mindestbedingungen (Komma)", ", ".join(profile.minimum_conditions)
        )
        self._query = self._field(
            body,
            "Abfragebegriffe für API-Quellen (Komma, leer = Standardliste)",
            ", ".join(profile.query_terms),
        )

        self._active = ctk.CTkCheckBox(body, text="Profil ist aktiv")
        if profile.active:
            self._active.select()
        self._active.pack(anchor="w", pady=(4, 6))

        self._status = ctk.CTkLabel(
            body, text="", text_color="#c0392b", justify="left", wraplength=580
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
        entry = ctk.CTkEntry(parent, width=580)
        entry.insert(0, value)
        entry.pack(fill="x", pady=(0, 6))
        return entry

    def _save(self) -> None:
        """Speichert die Eingaben; Ablehnungen bleiben als Meldung im Dialog."""
        profile_id = self._profile.id
        if profile_id is None:
            self._status.configure(
                text="Dieses Profil ist nicht gespeichert — Speichern unmöglich."
            )
            return
        updated = build_search_profile(
            profile_id=profile_id,
            name=self._name.get(),
            groups_text=self._groups.get("1.0", "end-1c"),
            combination_label=self._combination.get(),
            exclude_text=self._exclude.get(),
            locations_text=self._locations.get(),
            minimum_text=self._minimum.get(),
            query_text=self._query.get(),
            active=bool(self._active.get()),
        )
        try:
            self._presenter.update_search_profile(updated)
        except _USER_FACING_ERRORS as exc:
            self._status.configure(text=str(exc))
            return
        if self._on_saved is not None:
            self._on_saved()
        self.destroy()
