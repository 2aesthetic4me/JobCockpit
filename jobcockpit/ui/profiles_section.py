"""Die Konten-Bereiche: Profilverwaltung und Kandidatenprofil (T62).

Seit der Aufteilung in T62 stehen diese Bereiche in einem eigenen Modul
(zuvor ``ui/app.py``). Der Verwaltungsdialog ruft ausschliesslich die
Profilfunktionen des Presenters auf und sperrt das gerade angemeldete
Konto; das Kandidatenprofil liest und schreibt das Profil-JSON ueber den
Presenter.
"""

from __future__ import annotations

from datetime import datetime
from tkinter import messagebox, ttk

import customtkinter as ctk

from jobcockpit.profiles.exceptions import ProfileError
from jobcockpit.profiles.registry import ProfileRecord
from jobcockpit.ui.common import SectionContainer, _USER_FACING_ERRORS


def _format_registry_timestamp(value: str | None) -> str:
    """Formatiert einen Register-Zeitstempel lesbar für die Kontenliste.

    Args:
        value: ISO-Zeitstempel aus dem Profilregister oder None.

    Returns:
        Lokale Anzeige ``JJJJ-MM-TT HH:MM``; bei unlesbarem Wert der
        Originaltext, damit nichts verschwindet.
    """
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M")


class ProfilesDialog(ctk.CTkFrame):
    """Kontenübersicht: alle Bewerbungsprofile und ihr Löschen.

    Die Tabelle zeigt jedes Konto mit Profilordner, Anlagezeitpunkt,
    Fehlversuchen und Anmeldestatus im Stil der übrigen Listen. Gelöscht
    wird erst nach ausdrücklicher Bestätigung, weil dabei auch der
    Profilordner mit Datenbank, Dokumenten und Bewerbungsordnern verschwindet.
    Das gerade angemeldete Konto ist gesperrt; sein Ordner ist geöffnet und
    würde sonst mitten in der Arbeit entfernt.
    """

    def __init__(
        self, master: SectionContainer, parent: ctk.CTkFrame | None = None
    ) -> None:
        """Baut die Kontentabelle auf und füllt sie mit dem Profilregister.

        Args:
            master: Bereichsrahmen; liefert ``profile_service`` und den Namen
                des angemeldeten Profils.
            parent: Optionaler Rahmen, in dem der Dialog tatsächlich liegt
                (T65: Reiter des Verwaltungsbereichs); None nimmt ``master``.
        """
        super().__init__(parent if parent is not None else master,
                         corner_radius=0)
        self.master_app = master.master_app
        self.service = master.profile_service
        self._closed = False
        self._build()
        self.refresh_profiles()

    # ------------------------------------------------------------------
    # Aufbau
    # ------------------------------------------------------------------

    def _build(self) -> None:
        """Erzeugt Kopfzeile, Tabelle und Aktionsknöpfe."""
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(self, corner_radius=0)
        header.grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(
            header,
            text="KONTEN",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).pack(side="left", padx=16, pady=12)
        ctk.CTkButton(
            header, text="Aktualisieren", width=130, command=self.refresh_profiles
        ).pack(side="right", padx=16, pady=12)
        ctk.CTkButton(
            header,
            text="Konto löschen",
            width=130,
            fg_color="#8b2e2e",
            hover_color="#a13a3a",
            command=self.delete_profile,
        ).pack(side="right", padx=(8, 0), pady=12)

        table_frame = ctk.CTkFrame(self, corner_radius=0)
        table_frame.grid(row=1, column=0, sticky="nsew", padx=8)
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(0, weight=1)

        columns = ("name", "folder", "created", "failures", "status")
        self.tree = ttk.Treeview(
            table_frame, columns=columns, show="headings", height=16
        )
        for column, title, width in (
            ("name", "Konto", 220),
            ("folder", "Profilordner", 220),
            ("created", "angelegt am", 170),
            ("failures", "Fehlversuche", 100),
            ("status", "Status", 130),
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
                "Ein Konto enthält seine eigene Datenbank, Dokumente und "
                "Bewerbungsordner. Das Löschen ist endgültig und lässt sich "
                "nicht rückgängig machen."
            ),
            wraplength=820,
            justify="left",
        )
        self.hint.grid(row=2, column=0, sticky="w", padx=16, pady=(6, 12))

    # ------------------------------------------------------------------
    # Daten
    # ------------------------------------------------------------------

    def refresh_profiles(self) -> None:
        """Lädt die Kontenliste neu in die Tabelle."""
        self.tree.delete(*self.tree.get_children())
        if self.service is None:
            self.hint.configure(
                text="Die Kontenliste ist in diesem Start nicht verfügbar."
            )
            return
        try:
            records = self.service.list_profiles()
        except ProfileError as exc:
            self._show_profile_error("Konten laden", exc)
            return
        active = self.master_app.profile_name
        for record in records:
            status = "angemeldet" if record.name == active else ""
            self.tree.insert(
                "",
                "end",
                iid=str(record.id),
                values=(
                    record.name,
                    record.folder,
                    _format_registry_timestamp(record.created_at),
                    record.failed_attempts,
                    status,
                ),
            )

    def _selected_name(self) -> str | None:
        """Name des markierten Kontos oder None ohne Auswahl."""
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo(
                "JobCockpit", "Bitte zuerst ein Konto in der Liste auswählen."
            )
            return None
        record = self._record_for_iid(selection[0])
        if record is None:
            messagebox.showinfo(
                "JobCockpit",
                "Dieses Konto ist nicht mehr im Register; die Liste wurde erneuert.",
            )
            self.refresh_profiles()
            return None
        return record.name

    def _record_for_iid(self, iid: str) -> ProfileRecord | None:
        """Holt die Registerzeile zu einer Tabellenzeile (iid = Profil-ID).

        Args:
            iid: Zeilenkennung der Tabelle.

        Returns:
            Die ``ProfileRecord``-Zeile oder None, wenn das Konto nicht mehr
            im Register ist (zum Beispiel durch einen anderen Lauf gelöscht).
        """
        if self.service is None:
            return None
        try:
            wanted = int(iid)
        except ValueError:
            return None
        for record in self.service.list_profiles():
            if record.id == wanted:
                return record
        return None

    # ------------------------------------------------------------------
    # Aktionen
    # ------------------------------------------------------------------

    def delete_profile(self) -> None:
        """Löscht das markierte Konto nach Bestätigung inkl. Profilordner."""
        if self.service is None:
            messagebox.showinfo(
                "JobCockpit", "Die Kontenverwaltung ist in diesem Start nicht verfügbar."
            )
            return
        name = self._selected_name()
        if name is None:
            return
        if name == self.master_app.profile_name:
            messagebox.showwarning(
                "JobCockpit",
                f"Das angemeldete Konto '{name}' kann nicht gelöscht werden.\n\n"
                "Bitte zuerst beenden und ohne dieses Konto neu anmelden.",
            )
            return
        confirmed = messagebox.askyesno(
            "Konto löschen",
            f"Soll das Konto '{name}' wirklich gelöscht werden?\n\n"
            "Damit verschwinden auch der Profilordner mit Datenbank, "
            "Dokumenten und Bewerbungsordnern. Dieser Schritt ist endgültig.",
            icon="warning",
            parent=self.winfo_toplevel(),
        )
        if not confirmed:
            return
        try:
            removed_folder = self.service.delete_profile(name)
        except ProfileError as exc:
            self._show_profile_error("Konto löschen", exc)
            self.refresh_profiles()
            return
        self.refresh_profiles()
        detail = (
            "Der Profilordner wurde entfernt."
            if removed_folder
            else "Der Profilordner existierte bereits nicht."
        )
        messagebox.showinfo("JobCockpit", f"Konto '{name}' wurde gelöscht.\n{detail}")

    def _show_profile_error(self, action: str, exc: ProfileError) -> None:
        """Zeigt eine Profilfehlermeldung inkl. Detailtext.

        Args:
            action: Benannte Aktion für die Überschrift.
            exc: Der ProfileError mit Meldung und optionalem Detail.
        """
        messagebox.showerror(f"JobCockpit — {action}", exc.full_message)

    def _on_close(self) -> None:
        """Schließt das Fenster und merkt das Schließen für Callbacks vor."""
        self._closed = True
        self.destroy()


class CandidateProfileDialog(ctk.CTkFrame):
    """Phase-2-Bereich (T08): Editor für das lokale Kandidatenprofil.

    Das Profil liegt als JSON neben der Profildatenbank (``profile.json``
    im Ordner des angemeldeten Profils, gitignoriert, personenbezogen);
    der Presenter nennt den Pfad über ``candidate_profile_path``. Der
    Bereich zeigt den JSON-Text, prüft beim Speichern
    Format und Schlüssel über den Presenter und schreibt nur bei
    Fehlerfreiheit zurück. Es findet kein Netzwerkzugriff statt.
    """

    def __init__(
        self, master: SectionContainer, parent: ctk.CTkFrame | None = None
    ) -> None:
        """Baut den Editor auf und lädt den aktuellen Profiltext.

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
        self.reload_profile()

    def _build(self) -> None:
        """Erzeugt Hinweistext, JSON-Textfeld und Aktionsknöpfe."""
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            self,
            text=(
                "Das Profil steuert Eignungs-Gate und Fit-Klassen. "
                "Schlüssel: name, degrees, credentials, tools, skills, "
                "target_roles, regions, excluded_employers, "
                "experience_years, notes. Die Datei bleibt lokal."
            ),
            justify="left",
            wraplength=680,
            text_color=("gray35", "gray65"),
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(12, 4))
        self.editor = ctk.CTkTextbox(self, wrap="word")
        self.editor.grid(row=1, column=0, sticky="nsew", padx=14, pady=4)
        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.grid(row=2, column=0, sticky="ew", padx=10, pady=(4, 12))
        for text, command in (
            ("Speichern", self.save_profile),
            ("Neu laden", self.reload_profile),
        ):
            ctk.CTkButton(actions, text=text, command=command).pack(
                side="left", padx=4
            )
        self.path_label = ctk.CTkLabel(actions, text="")
        self.path_label.pack(side="left", padx=10)

    def reload_profile(self) -> None:
        """Lädt den Profiltext in das Editorfeld und zeigt den Pfad."""
        try:
            text = self.presenter.candidate_profile_json()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Kandidatenprofil laden", exc)
            return
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", text)
        self.path_label.configure(text=str(self.presenter.candidate_profile_path))

    def save_profile(self) -> None:
        """Validiert und speichert den Editorinhalt über den Presenter."""
        text = self.editor.get("1.0", "end").strip()
        try:
            path = self.presenter.save_candidate_profile_json(text)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Kandidatenprofil speichern", exc)
            return
        messagebox.showinfo(
            "Kandidatenprofil",
            f"Profil gespeichert unter:\n{path}",
            parent=self.winfo_toplevel(),
        )
