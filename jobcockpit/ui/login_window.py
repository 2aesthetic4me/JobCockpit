"""Anmeldebildschirm (T09): Profil wählen, Passwort und neues Profil mit
Passwort-Wiederholung und Stärkeprüfung über den GUI-freien ProfileService.

Wichtig: Die Passwortsperre ist nur eine App-Sperre, die Dateien in
profiles/ sind nicht verschlüsselt.
"""
from __future__ import annotations

import customtkinter as ctk

from jobcockpit.profiles.service import (
    LoginSession,
    ProfileService,
)
from jobcockpit.profiles.exceptions import ProfileError
from jobcockpit.ui.common import install_tcl_bgerror_filter


class LoginWindow(ctk.CTk):
    """Anmeldebildschirm: Profil wählen oder neues Profil anlegen (T09).

    Sammelt nur Eingaben und zeigt Ergebnisse; samtliche Regeln
    (Passwortstärke, Backoff, Profilordner, Kopie-Migration) leben im
    GUI-freien ProfileService. Das Passwort erscheint in keiner Meldung.
    """

    def __init__(self, service: ProfileService) -> None:
        """Baut das Anmeldefenster über dem gegebenen Dienst auf.

        Args:
            service: GUI-freier ProfileService mit Register und Ordnern.
        """
        super().__init__()
        self._service = service
        self._session: LoginSession | None = None
        install_tcl_bgerror_filter(self)

        self.title("JobCockpit - Anmeldung")
        self.geometry("560x720")
        self.resizable(False, False)

        body = ctk.CTkFrame(self, corner_radius=0)
        body.pack(fill="both", expand=True, padx=24, pady=20)

        ctk.CTkLabel(
            body,
            text="JobCockpit",
            font=ctk.CTkFont(size=26, weight="bold"),
        ).pack(pady=(16, 4))
        ctk.CTkLabel(
            body,
            text="Bitte melden Sie sich mit Ihrem Bewerbungsprofil an.",
        ).pack(pady=(0, 12))

        self.profile_combo = ctk.CTkComboBox(body, values=self._profile_names())
        # CTkComboBox zeigt sonst seinen Klassennamen als Platzhaltertext;
        # ohne ausgewähltes Profil bleibt das Feld leer.
        self.profile_combo.set("")
        self.profile_combo.pack(pady=(4, 6), fill="x")
        self.password_entry = ctk.CTkEntry(
            body, placeholder_text="Passwort", show="*"
        )
        self.password_entry.pack(pady=(0, 8), fill="x")
        ctk.CTkButton(body, text="Anmelden", command=self._do_login).pack(
            pady=(0, 6), fill="x"
        )

        self.message_label = ctk.CTkLabel(body, text="", wraplength=480)
        self.message_label.pack(pady=(4, 10))

        # T43: Der Login zeigte nur den Kurztext. War die Profildatenbank zu
        # alt, fehlte damit die entscheidende Information: welche Tabellen oder
        # Spalten fehlen. Der Detailbereich ist deshalb ein eigener, nur bei
        # Bedarf sichtbarer Kasten unter der Meldung.
        self.details_frame = ctk.CTkFrame(body, corner_radius=6)
        ctk.CTkLabel(
            self.details_frame,
            text="Details zur Meldung",
            font=ctk.CTkFont(size=11, weight="bold"),
        ).pack(anchor="w", padx=8, pady=(6, 0))
        self.details_box = ctk.CTkTextbox(
            self.details_frame, height=96, wrap="word", state="disabled"
        )
        self.details_box.pack(fill="x", padx=8, pady=(4, 8))

        ctk.CTkLabel(
            body,
            text="--- Neues Profil anlegen ---",
            font=ctk.CTkFont(size=12, weight="bold"),
        ).pack(pady=(8, 4))
        self.new_name_entry = ctk.CTkEntry(body, placeholder_text="Profilname")
        self.new_name_entry.pack(pady=(0, 6), fill="x")
        self.new_password_entry = ctk.CTkEntry(
            body, placeholder_text="Passwort (min. 10 Zeichen)", show="*"
        )
        self.new_password_entry.pack(pady=(0, 6), fill="x")
        self.confirm_password_entry = ctk.CTkEntry(
            body, placeholder_text="Passwort wiederholen", show="*"
        )
        self.confirm_password_entry.pack(pady=(0, 6), fill="x")
        self.import_legacy_check = ctk.CTkCheckBox(
            body, text="Altbestand importieren (data/jobcockpit.db wird kopiert)"
        )
        self.import_legacy_check.pack(pady=(2, 8), anchor="w")
        ctk.CTkButton(body, text="Profil anlegen", command=self._do_create).pack(
            pady=(0, 10), fill="x"
        )

        ctk.CTkLabel(
            body,
            text=(
                "Hinweis: Das Passwort ist nur eine App-Sperre. Die Dateien "
                "in profiles/ sind nicht verschlüsselt; wer Dateizugriff "
                "hat, umgeht die Sperre."
            ),
            font=ctk.CTkFont(size=11),
            text_color="#b45309",
            wraplength=480,
            justify="left",
        ).pack(side="bottom", pady=(8, 4))

        self.password_entry.bind("<Return>", lambda _event: self._do_login())

    def run(self) -> LoginSession | None:
        """Zeigt das Fenster bis zur Anmeldung und liefert die Sitzung.

        Returns:
            Die ``LoginSession`` des angemeldeten Profils; None, wenn das
            Fenster ohne Anmeldung geschlossen wurde.
        """
        self.mainloop()
        return self._session

    def _profile_names(self) -> list[str]:
        """Aktuelle Profilnamen für die Auswahl."""
        return [record.name for record in self._service.list_profiles()]

    def _show_message(self, text: str, details: str = "") -> None:
        """Setzt Meldung und Detailbereich unter dem Anmeldebereich.

        Args:
            text: Kurze, verstaendliche Meldung (ohne Passwort).
            details: Technischer Zusatz, z. B. fehlende Spalten der
                Profildatenbank; leer verbirgt den Detailbereich.
        """
        self.message_label.configure(text=text)
        self._show_details(details)

    def _show_details(self, details: str) -> None:
        """Blendet den Detailkasten ein und fuellt ihn, oder verbirgt ihn.

        Args:
            details: Anzuzeigender Detailtext; leer bedeutet verbergen.
        """
        if not details:
            self.details_frame.pack_forget()
            return
        self.details_box.configure(state="normal")
        self.details_box.delete("1.0", "end")
        self.details_box.insert("1.0", details)
        self.details_box.configure(state="disabled")
        if not self.details_frame.winfo_manager():
            # 'after' haelt die Anzeigereihenfolge auch dann, wenn die
            # Meldung mehrmals gesetzt wird.
            self.details_frame.pack(
                after=self.message_label, fill="x", pady=(0, 8)
            )

    def _do_login(self) -> None:
        """Prüft die Anmeldung über den ProfileService."""
        name = self.profile_combo.get()
        password = self.password_entry.get()
        self.password_entry.delete(0, "end")
        try:
            attempt = self._service.login(name, password)
        except ProfileError as exc:
            self._show_message(exc.message, exc.details or "")
            return
        if attempt.ok and attempt.session is not None:
            self._session = attempt.session
            self.destroy()
            return
        self._show_message(attempt.message)

    def _do_create(self) -> None:
        """Legt ein neues Profil an; der Nutzer meldet sich danach an."""
        details = ""
        try:
            self._service.create_profile(
                self.new_name_entry.get(),
                self.new_password_entry.get(),
                self.confirm_password_entry.get(),
                import_legacy=bool(self.import_legacy_check.get()),
            )
        except ProfileError as exc:
            message = exc.message
            details = exc.details or ""
        else:
            message = "Profil angelegt. Bitte jetzt anmelden."
        finally:
            self.new_password_entry.delete(0, "end")
            self.confirm_password_entry.delete(0, "end")
        self.profile_combo.configure(values=self._profile_names())
        self._show_message(message, details)
