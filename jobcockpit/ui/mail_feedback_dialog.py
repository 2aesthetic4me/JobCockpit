"""Dialog „Mail-Rückmeldungen“ (T13): Gmail nur mit Lesezugriff, gefundene
Rückmeldungen als Vorschlag mit Zuordnungsbegründung, Statusänderung erst
nach ausdrücklicher Bestätigung.

Das Modul besitzt keine Funktion, die eine Antwort versendet.
"""
from __future__ import annotations

import threading
import webbrowser
from pathlib import Path
from tkinter import (
    filedialog,
    messagebox,
)

import customtkinter as ctk

from jobcockpit.feedback.models import (
    FeedbackReport,
    MailCategory,
    MailCheckResult,
    MailSuggestion,
    TimelineItem,
)
from jobcockpit.feedback.gmail_setup import (
    GmailConnectionMode,
    GmailConnectionState,
    GmailConnectionStatus,
)
from jobcockpit.ui.common import (
    SectionContainer,
    _USER_FACING_ERRORS,
)
from jobcockpit.ui.exceptions import UiError

#: Fest erlaubte Google-Seiten (T69). Es wird ausschliesslich einer dieser
#: Konstanten im Browser geoeffnet, nie eine URL aus Benutzereingaben.
GOOGLE_PAGE_URLS: dict[str, str] = {
    "app_passwords": "https://myaccount.google.com/apppasswords",
    "two_step_verification": (
        "https://myaccount.google.com/signinoptions/two-step-verification"
    ),
    "permissions": "https://myaccount.google.com/permissions",
    "cloud_console": "https://console.cloud.google.com/",
}


def open_google_page(kind: str) -> str:
    """Öffnet eine der fest erlaubten Google-Seiten im Standardbrowser (T69).

    Args:
        kind: fester Seitenname aus ``GOOGLE_PAGE_URLS`` ('app_passwords',
            'two_step_verification', 'permissions', 'cloud_console').

    Returns:
        Die geöffnete URL.

    Raises:
        ValueError: Der Seitenname steht nicht auf der Allow-Liste.
        OSError: Der Standardbrowser konnte die Seite nicht öffnen.
    """
    url = GOOGLE_PAGE_URLS.get(kind)
    if url is None:
        raise ValueError(f"Diese Google-Seite ist nicht freigegeben: {kind!r}")
    if not webbrowser.open(url):
        raise OSError(f"Der Standardbrowser konnte die Seite nicht öffnen: {url}")
    return url


class MailFeedbackDialog(ctk.CTkFrame):
    """Phase-3-Bereich (T13, T38): Gmail-Rückmeldungen als Vorschlagsliste.

    Der Bereich prüft das Postfach nur auf ausdrücklichen Klick. Jede
    gefundene Rückmeldung erscheint zuerst als Vorschlag mit
    Zuordnungsbegründung; erst "Bestätigen" ändert den Bewerbungsstatus
    und schreibt den Verlauf-Eintrag mit Quelle 'gmail'. "Verwerfen" führt
    zu keiner Aenderung an Bewerbungen.

    T38 ergänzt den Kopf "Gmail-Verbindung": Er zeigt den Verbindungsstatus
    (nicht eingerichtet / Schluesseldatei fehlt / bereit zum Verbinden /
    verbunden als Adresse / Token abgelaufen) und bietet Schluesseldatei
    auswählen, Verbinden (OAuth im Hintergrundthread mit 3-Minuten-Limit),
    Trennen (löscht nur das Token) und eine Laien-Anleitung. Postfachprüfung
    und Verbindung laufen in Worker-Threads; das UI bleibt responsiv.

    T39 ergänzt die Verbindungsart-Auswahl: "Google-Konto (OAuth)" bleibt die
    T38-Schiene; "App-Passwort (IMAP)" blendet Felder für Gmail-Adresse und
    App-Passwort ein. Das Passwort liegt nur im Windows-Schlüsselbund, die
    Adresse in einer Datei ohne Geheimnis. "App-Passwort speichern" prüft die
    Anmeldung sofort in einem Worker-Thread; ein falsches Passwort wird
    verständlich gemeldet. Der IMAP-Lesezugriff ist streng nur lesend.

    T69 dreht den Standardweg um: Neue Profile starten bei "App-Passwort
    (IMAP) - empfohlen" (Profile mit OAuth-Schlüsseldatei oder Token bleiben
    bei OAuth), die IMAP-Zeile zeigt Knöpfe für die beiden Google-Seiten, im
    OAuth-Modus gibt es einen Knopf zur Google-Cloud-Konsole, und das
    Anleitungsfenster zeigt `docs/GMAIL_EINRICHTUNG.md` unverändert in
    gut lesbarer Schrift mit denselben Seitenknöpfen oben.

    Es gibt in dieser App keine Funktion, die eine Antwort versendet.
    Antwortentwürfe (Task T15) sind standardmäßig deaktiviert und
    landeten auch dann nur als Gmail-Entwurf.
    """

    #: Anzeigetexte der Verlaufsquellen inkl. "Alle" (Wert None).
    _SOURCE_CHOICES = (
        ("Alle Quellen", None),
        ("Manuell", "manuell"),
        ("Excel-Import", "excel"),
        ("Gmail-Rückmeldung", "gmail"),
    )

    #: Anzeigetexte der Verbindungsarten (T39, Beschriftung und Reihenfolge
    #: seit T69). Die Zuordnung laeuft ausschliesslich ueber den Enum, damit
    #: eine geaenderte Beschriftung keine Vergleichslogik bricht.
    _MODE_CHOICES = (
        ("App-Passwort (IMAP) - empfohlen", GmailConnectionMode.IMAP),
        ("Google-Konto (OAuth)", GmailConnectionMode.OAUTH),
    )

    #: Zeitlimit der OAuth-Freigabe beim Verbinden (Millisekunden).
    _CONNECT_TIMEOUT_MS = 180_000

    def __init__(self, master: SectionContainer) -> None:
        """Baut den Bereich auf und füllt ihn mit dem aktuellen Stand.

        Args:
            master: Bereichsrahmen mit Presenter des Hauptfensters.
        """
        super().__init__(master, corner_radius=0)
        self.master_app = master.master_app
        self.presenter = master.presenter
        self._closed = False
        self._connecting = False
        self._connect_timeout_id: object | None = None
        self._checking = False
        self._guide_window: ctk.CTkToplevel | None = None
        self._build()
        self.refresh()

    def _build(self) -> None:
        """Erzeugt Verbindungs-Kopf, IMAP-Felder, Aktionsknöpfe, Liste und Berichte."""
        self.grid_rowconfigure(4, weight=1)
        self.grid_rowconfigure(7, weight=1)
        self.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            self,
            text=(
                "Gmail wird nur mit Lesezugriff (gmail.readonly) gelesen. "
                "Nur zu bekannten Bewerbungen passende Mails werden lokal "
                "gespeichert, und zwar ein gekürzter Auszug ohne Anhange. "
                "Ohne dein Bestätigen ändert sich nichts, und es wird "
                "nichts versendet."
            ),
            justify="left",
            wraplength=800,
            text_color=("gray35", "gray65"),
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(12, 4))

        connection = ctk.CTkFrame(self, fg_color="transparent")
        connection.grid(row=1, column=0, sticky="ew", padx=10, pady=(8, 2))
        head = ctk.CTkFrame(connection, fg_color="transparent")
        head.pack(fill="x")
        ctk.CTkLabel(
            head, text="Gmail-Verbindung", font=ctk.CTkFont(weight="bold")
        ).pack(side="left", padx=4)
        self.mode_menu = ctk.CTkOptionMenu(
            head,
            values=[label for label, _ in self._MODE_CHOICES],
            command=self._on_mode_choice,
            width=250,
        )
        self.mode_menu.pack(side="left", padx=6)
        self.connection_status_label = ctk.CTkLabel(head, text="")
        self.connection_status_label.pack(side="left", padx=8)
        # T69: Die Aktionsknopfe stehen in einer eigenen Zeile. Vorher drueckte
        # die breite Kopfzeile bei 1280 px den "Verbinden"-Knopf auf 9 px zusammen
        # (Befund aus docs/UI_BEFUNDE.md).
        buttons = ctk.CTkFrame(connection, fg_color="transparent")
        buttons.pack(fill="x", pady=(2, 0))
        self.secret_button = ctk.CTkButton(
            buttons, text="Schlüsseldatei auswählen...", width=200,
            command=self.choose_client_secret,
        )
        self.secret_button.pack(side="right", padx=4)
        self.console_button = ctk.CTkButton(
            buttons, text="Google-Cloud-Konsole öffnen", width=205,
            command=lambda: self._open_google_page("cloud_console"),
        )
        self.console_button.pack(side="right", padx=4)
        self.guide_button = ctk.CTkButton(
            buttons, text="Anleitung", width=90, command=self.open_guide
        )
        self.guide_button.pack(side="left", padx=4)
        self.disconnect_button = ctk.CTkButton(
            buttons, text="Trennen", width=90, command=self.disconnect_gmail
        )
        self.disconnect_button.pack(side="left", padx=4)
        self.connect_button = ctk.CTkButton(
            buttons, text="Verbinden", width=95, command=self.connect_gmail
        )
        self.connect_button.pack(side="left", padx=4)

        self.imap_frame = ctk.CTkFrame(self, fg_color="transparent")
        imap_inputs = ctk.CTkFrame(self.imap_frame, fg_color="transparent")
        imap_inputs.pack(fill="x")
        self.imap_account_entry = ctk.CTkEntry(
            imap_inputs,
            placeholder_text="Gmail-Adresse für die IMAP-Variante",
            width=280,
        )
        self.imap_account_entry.pack(side="left", padx=(6, 4))
        self.imap_password_entry = ctk.CTkEntry(
            imap_inputs, placeholder_text="App-Passwort", show="*", width=200
        )
        self.imap_password_entry.pack(side="left", padx=4)
        self.imap_save_button = ctk.CTkButton(
            imap_inputs,
            text="App-Passwort speichern",
            command=self.save_imap_credentials,
        )
        self.imap_save_button.pack(side="left", padx=4)
        imap_pages = ctk.CTkFrame(self.imap_frame, fg_color="transparent")
        imap_pages.pack(fill="x", pady=(2, 0))
        ctk.CTkButton(
            imap_pages,
            text="Seite für App-Passwort öffnen",
            width=215,
            command=lambda: self._open_google_page("app_passwords"),
        ).pack(side="left", padx=(6, 4))
        ctk.CTkButton(
            imap_pages,
            text="Zwei-Schritt-Bestätigung öffnen",
            width=225,
            command=lambda: self._open_google_page("two_step_verification"),
        ).pack(side="left", padx=4)
        ctk.CTkLabel(
            self.imap_frame,
            text=(
                "Das App-Passwort erzeugst du auf der Google-Seite für "
                "App-Passwörter; nötig ist die Zwei-Schritt-Bestätigung. Es "
                "liegt nur im Schlüsselbund deines Windows-Kontos."
            ),
            text_color=("gray35", "gray65"),
            justify="left",
            wraplength=760,
        ).pack(side="left", padx=(6, 8), pady=(2, 0))

        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.grid(row=3, column=0, sticky="ew", padx=10, pady=4)
        self.check_button = ctk.CTkButton(
            actions, text="Postfach prüfen", command=self.check_mailbox
        )
        self.check_button.pack(side="left", padx=4)
        ctk.CTkButton(actions, text="Neu laden", command=self.refresh).pack(
            side="left", padx=4
        )
        self.status_label = ctk.CTkLabel(actions, text="")
        self.status_label.pack(side="left", padx=10)
        self.mode_label = ctk.CTkLabel(
            actions, text="", text_color=("gray35", "gray65")
        )
        self.mode_label.pack(side="right", padx=6)

        self.suggestions_frame = ctk.CTkScrollableFrame(self, label_text="Vorschläge")
        self.suggestions_frame.grid(row=4, column=0, sticky="nsew", padx=14, pady=6)

        self.report_label = ctk.CTkLabel(self, justify="left", text="")
        self.report_label.grid(row=5, column=0, sticky="w", padx=14, pady=(6, 2))

        timeline_head = ctk.CTkFrame(self, fg_color="transparent")
        timeline_head.grid(row=6, column=0, sticky="ew", padx=10, pady=(2, 0))
        ctk.CTkLabel(timeline_head, text="Verlauf / Zeitleiste").pack(
            side="left", padx=4
        )
        self.source_names = [name for name, _ in self._SOURCE_CHOICES]
        self.source_menu = ctk.CTkOptionMenu(
            timeline_head, values=self.source_names, command=lambda _name: self.refresh()
        )
        self.source_menu.set(self.source_names[0])
        self.source_menu.pack(side="left", padx=6)
        self.timeline_label = ctk.CTkLabel(self, justify="left", text="")
        self.timeline_label.grid(row=7, column=0, sticky="nw", padx=14, pady=(2, 12))

    def _on_close(self) -> None:
        """Markiert den Bereich als geschlossen; späte Worker verwerfen sich."""
        self._closed = True
        if self._connect_timeout_id is not None:
            self.master_app.after_cancel(self._connect_timeout_id)
            self._connect_timeout_id = None

    def selected_source(self) -> str | None:
        """Liefert den gewählten Verlaufsquellen-Code oder None für 'Alle'.

        Returns:
            Quellen-Code ('manuell', 'excel', 'gmail') oder None.
        """
        index = self.source_names.index(self.source_menu.get())
        return self._SOURCE_CHOICES[index][1]

    def refresh(self) -> None:
        """Lädt Verbindungsstatus, Vorschläge, Bericht und Verlauf neu."""
        self._refresh_connection()
        try:
            suggestions = self.presenter.mail_suggestions()
            report = self.presenter.feedback_report()
            timeline = self.presenter.feedback_timeline(source=self.selected_source())
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Mail-Rückmeldungen laden", exc)
            return
        self._render_suggestions(suggestions)
        self.report_label.configure(text=self._report_text(report))
        self.timeline_label.configure(text=self._timeline_text(timeline))

    def _refresh_connection(self) -> None:
        """Liest Status und Verbindungsart; regelt Knöpfe und IMAP-Felder frei."""
        # T44: "Verbinden" deaktiviert die Knöpfe, solange der Worker läuft.
        # Jeder Ausgang dieses Laufs (verbunden, Fehler, Timeout, Abbruch) ruft
        # diese Methode auf, deshalb ist die Schlüsseldatei danach wieder
        # wählbar. Die Zeile steht vor der Statusabfrage, damit ein Fehler beim
        # Lesen des Status den Knopf nicht dauerhaft gesperrt lässt.
        if not self._connecting:
            self.secret_button.configure(state="normal")
        try:
            status = self.presenter.gmail_connection_status()
            mode = self.presenter.gmail_connection_mode()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Gmail-Status lesen", exc)
            return
        self.connection_status_label.configure(text=status.label)
        for label, choice in self._MODE_CHOICES:
            if choice is mode:
                self.mode_menu.set(label)
        connectable = status.state in (
            GmailConnectionState.READY_TO_CONNECT,
            GmailConnectionState.TOKEN_EXPIRED,
        )
        disconnectable = status.state in (
            GmailConnectionState.CONNECTED,
            GmailConnectionState.TOKEN_EXPIRED,
        )
        if mode is GmailConnectionMode.IMAP:
            disconnectable = bool(status.account)
            if not self.imap_account_entry.get():
                self.imap_account_entry.insert(0, status.account)
            self.imap_frame.grid(row=2, column=0, sticky="ew", padx=10, pady=(2, 2))
            for oauth_button in (self.secret_button, self.console_button):
                if oauth_button.winfo_manager():
                    oauth_button.pack_forget()
        else:
            self.imap_frame.grid_remove()
            for oauth_button in (self.secret_button, self.console_button):
                if not oauth_button.winfo_manager():
                    oauth_button.pack(side="right", padx=4)
        self.connect_button.configure(
            state="normal" if connectable else "disabled"
        )
        self.disconnect_button.configure(
            state="normal" if disconnectable else "disabled"
        )
        if not self._connecting:
            self.imap_save_button.configure(state="normal")
        self.mode_label.configure(text=self.presenter.mail_classification_mode())

    def choose_client_secret(self) -> None:
        """Lässt die OAuth-Schluesseldatei wählen und übernimmt sie geprüft."""
        path = filedialog.askopenfilename(
            title="Schlüsseldatei auswählen (JSON aus der Google Cloud Console)",
            parent=self.winfo_toplevel(),
            filetypes=[("JSON-Datei", "*.json"), ("Alle Dateien", "*.*")],
        )
        if not path:
            return
        try:
            self.presenter.set_gmail_client_secret(path)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Schlüsseldatei übernehmen", exc)
            return
        self.connection_status_label.configure(text="Schlüsseldatei übernommen.")
        self._refresh_connection()

    def _on_mode_choice(self, label: str) -> None:
        """Wechselt die Verbindungsart und schaltet die Postfachprüfung um.

        Die Beschriftung wird über ``_MODE_CHOICES`` dem Enum zugeordnet;
        der Text selbst vergleicht nirgends.
        """
        mode = next(
            (choice for name, choice in self._MODE_CHOICES if name == label),
            GmailConnectionMode.IMAP,
        )
        try:
            self.presenter.set_gmail_connection_mode(mode)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Verbindungsart wechseln", exc)
        self._refresh_connection()

    def _open_google_page(self, kind: str) -> None:
        """Öffnet eine der fest erlaubten Google-Seiten (T69) und meldet Fehler.

        Args:
            kind: Seitenname aus ``GOOGLE_PAGE_URLS``; die Knöpfe übergeben
                ausschließlich diese festen Namen, nie Nutzereingaben.
        """
        try:
            open_google_page(kind)
        except (ValueError, OSError) as exc:
            self.master_app.show_error(
                "Google-Seite öffnen",
                UiError(
                    "Die Google-Seite konnte nicht geöffnet werden.",
                    details=str(exc),
                ),
            )

    def save_imap_credentials(self) -> None:
        """Speichert Adresse und App-Passwort und prüft die Anmeldung im Worker.

        Das Passwort wird nach dem Speichern sofort aus dem Eingabefeld
        gelöscht; es lebt nur noch im Schlüsselbund des Windows-Kontos.
        """
        if self._connecting:
            return
        account = self.imap_account_entry.get().strip()
        password = self.imap_password_entry.get()
        self.imap_password_entry.delete(0, "end")
        self._connecting = True
        for button in (
            self.connect_button,
            self.disconnect_button,
            self.imap_save_button,
        ):
            button.configure(state="disabled")
        self.connection_status_label.configure(
            text="Anmeldung am Postfach wird geprüft…"
        )
        threading.Thread(
            target=self._imap_save_worker, args=(account, password), daemon=True
        ).start()

    def _imap_save_worker(self, account: str, password: str) -> None:
        """Speichert und prüft die IMAP-Zugangsdaten; meldet ins UI zurück."""
        try:
            status = self.presenter.set_gmail_imap_credentials(account, password)
        except Exception as exc:  # Grenzadapter: Threadfehler sichtbar machen
            self.master_app.after(0, lambda e=exc: self._gmail_connect_failed(e))
        else:
            self.master_app.after(0, lambda s=status: self._gmail_connect_done(s))

    def connect_gmail(self) -> None:
        """Startet die Verbindung im Worker-Thread (OAuth oder IMAP).

        OAuth wartet auf die Freigabe im Browser und meldet nach drei
        Minuten das Ende der Wartezeit. Die IMAP-Variante (T39) braucht
        keinen Browser: sie prüft das gespeicherte App-Passwort direkt am
        Postfach und braucht deshalb kein Zeitlimit.
        """
        if self._connecting:
            return
        self._connecting = True
        for button in (
            self.connect_button,
            self.secret_button,
            self.disconnect_button,
        ):
            button.configure(state="disabled")
        if self.presenter.gmail_connection_mode() is GmailConnectionMode.IMAP:
            self.connection_status_label.configure(
                text="App-Passwort wird am Postfach geprüft…"
            )
            threading.Thread(target=self._gmail_connect_worker, daemon=True).start()
            return
        self.connection_status_label.configure(
            text="Verbindung läuft – bitte die Freigabe im Browser bestätigen…"
        )
        self._connect_timeout_id = self.master_app.after(
            self._CONNECT_TIMEOUT_MS, self._connect_timed_out
        )
        threading.Thread(target=self._gmail_connect_worker, daemon=True).start()

    def _gmail_connect_worker(self) -> None:
        """Führt die Gmail-Verbindung aus; meldet das Ergebnis ins UI."""
        try:
            status = self.presenter.connect_gmail()
        except Exception as exc:  # Grenzadapter: Threadfehler sichtbar machen
            self.master_app.after(0, lambda e=exc: self._gmail_connect_failed(e))
        else:
            self.master_app.after(0, lambda s=status: self._gmail_connect_done(s))

    def _gmail_connect_done(self, status: GmailConnectionStatus) -> None:
        """Zeigt das Ergebnis der Verbindung (nur im UI-Thread)."""
        if self._closed:
            return
        self._connecting = False
        if self._connect_timeout_id is not None:
            self.master_app.after_cancel(self._connect_timeout_id)
            self._connect_timeout_id = None
        self._refresh_connection()
        if status.detail:
            self.connection_status_label.configure(text=status.detail)

    def _gmail_connect_failed(self, exc: Exception) -> None:
        """Zeigt den Verbindungsfehler und gibt die Knöpfe frei."""
        if self._closed:
            return
        self._connecting = False
        if self._connect_timeout_id is not None:
            self.master_app.after_cancel(self._connect_timeout_id)
            self._connect_timeout_id = None
        self.master_app.show_error("Gmail verbinden", exc)
        self._refresh_connection()

    def _connect_timed_out(self) -> None:
        """Meldet nach drei Minuten das Ende der Wartezeit auf die Freigabe."""
        self._connect_timeout_id = None
        if self._closed or not self._connecting:
            return
        self._connecting = False
        self.connection_status_label.configure(
            text=(
                "Warten auf die Browser-Freigabe wurde nach 3 Minuten beendet. "
                "Falls du sie trotzdem noch bestätigst, klicke 'Neu laden'."
            )
        )
        self._refresh_connection()

    def disconnect_gmail(self) -> None:
        """Trennt Gmail nach Rückfrage (OAuth: Token, IMAP: App-Passwort)."""
        if self.presenter.gmail_connection_mode() is GmailConnectionMode.IMAP:
            # Ohne Google-Cloud ist das gemerkte App-Passwort die Anmeldung;
            # Trennen entfernt deshalb Adresse und Passwort.
            question = (
                "Trennt den IMAP-Zugang dieses Profils.\n\n"
                "Die gespeicherte Kontoadresse und das App-Passwort werden "
                "von diesem Rechner entfernt. Für eine neue Prüfung gibst du "
                "beide wieder neu ein.\n\n"
                "Bewerbungs-Entwürfe und Feedback bleiben erhalten."
            )
        else:
            question = (
                "Trennt den Gmail-Zugang dieses Profils.\n\n"
                "Es werden nur das Zugriffstoken und die gespeicherte "
                "Kontoadresse gelöscht. Die Schlüsseldatei bleibt erhalten; "
                "du kannst jederzeit wieder verbinden."
            )
        confirmed = messagebox.askyesno(
            "Gmail trennen",
            question,
            parent=self.winfo_toplevel(),
        )
        if not confirmed:
            return
        try:
            status = self.presenter.disconnect_gmail()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Gmail trennen", exc)
            return
        self.connection_status_label.configure(text=status.label)
        self._refresh_connection()

    def open_guide(self) -> None:
        """Zeigt die Laien-Anleitung 'Gmail einrichten' in einem Fenster.

        T69: Der Text aus ``docs/GMAIL_EINRICHTUNG.md`` wird unverändert in
        einer gut lesbaren Standardchrift mit Zeilenumbruch gezeigt; über dem
        Fenster sitzen dieselben zwei Seitenknöpfe wie in der IMAP-Zeile.
        """
        guide_path = (
            Path(__file__).resolve().parents[2] / "docs" / "GMAIL_EINRICHTUNG.md"
        )
        try:
            text = guide_path.read_text(encoding="utf-8")
        except OSError as exc:
            self.master_app.show_error(
                "Anleitung öffnen",
                UiError(
                    "Die Anleitung wurde nicht gefunden.",
                    details=f"{guide_path}: {exc}",
                ),
            )
            return
        window = ctk.CTkToplevel(self.winfo_toplevel())
        window.title("Gmail einrichten - Schritt für Schritt")
        window.geometry("900x700")
        self._guide_window = window
        pages = ctk.CTkFrame(window, fg_color="transparent")
        pages.pack(fill="x", padx=10, pady=(8, 0))
        ctk.CTkButton(
            pages,
            text="Seite für App-Passwort öffnen",
            width=215,
            command=lambda: self._open_google_page("app_passwords"),
        ).pack(side="left", padx=4)
        ctk.CTkButton(
            pages,
            text="Zwei-Schritt-Bestätigung öffnen",
            width=225,
            command=lambda: self._open_google_page("two_step_verification"),
        ).pack(side="left", padx=4)
        box = ctk.CTkTextbox(window, wrap="word")
        box.pack(fill="both", expand=True, padx=10, pady=10)
        box.insert("end", text)
        box.configure(state="disabled")

    def check_mailbox(self) -> None:
        """Prüft das Postfach im Worker-Thread und zeigt die Trefferzahl."""
        if self._checking:
            return
        self._checking = True
        self.check_button.configure(state="disabled")
        self.status_label.configure(text="Postfachprüfung läuft…")
        threading.Thread(target=self._mail_check_worker, daemon=True).start()

    def _mail_check_worker(self) -> None:
        """Führt die Presenter-Prüfung aus; meldet alles zurück ins UI."""
        try:
            result = self.presenter.run_mail_check()
        except Exception as exc:  # Grenzadapter: Threadfehler sichtbar machen
            self.master_app.after(0, lambda e=exc: self._mail_check_failed(e))
        else:
            self.master_app.after(0, lambda r=result: self._mail_check_finished(r))

    def _mail_check_finished(self, result: MailCheckResult) -> None:
        """Zeigt das Prüfergebnis und gibt den Knopf frei (UI-Thread)."""
        if self._closed:
            return
        self._checking = False
        self.check_button.configure(state="normal")
        self.status_label.configure(text=self._check_text(result))
        self.refresh()

    def _mail_check_failed(self, exc: Exception) -> None:
        """Zeigt einen Prüffehler und gibt den Knopf frei (UI-Thread)."""
        if self._closed:
            return
        self._checking = False
        self.check_button.configure(state="normal")
        self.status_label.configure(text="")
        self.master_app.show_error("Postfach prüfen", exc)

    def confirm(self, feedback_id: int) -> None:
        """Bestätigt einen Vorschlag und ändert erst jetzt den Status."""
        confirmed = messagebox.askyesno(
            "Rückmeldung übernehmen",
            "Nur bestätigen, wenn die Zuordnung zu deiner Bewerbung stimmt.\n\n"
            "Der Status wird gesetzt und im Verlauf mit Quelle 'gmail' "
            "festgehalten. Es wird nichts versendet.",
            parent=self.winfo_toplevel(),
        )
        if not confirmed:
            return
        try:
            self.presenter.confirm_mail_suggestion(feedback_id)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Rückmeldung übernehmen", exc)
            return
        self.refresh()
        self.master_app.refresh_applications()

    def discard(self, feedback_id: int) -> None:
        """Verwirft einen Vorschlag ohne jede Aenderung an Bewerbungen."""
        try:
            self.presenter.discard_mail_suggestion(feedback_id)
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Vorschlag verwerfen", exc)
            return
        self.refresh()

    def _check_text(self, result: MailCheckResult) -> str:
        """Formuliert das Ergebnis eines Postfachlaufs als eine Zeile.

        Args:
            result: Zählen aus dem Presenter.

        Returns:
            Text für den Statuslabel.
        """
        text = result.summary
        if result.classified_by_llm:
            text += f" · {result.classified_by_llm} per LLM klassifiziert"
        if result.messages:
            text += f" · {result.messages[-1]}"
        return text

    def _render_suggestions(self, suggestions: list[MailSuggestion]) -> None:
        """Baut die Vorschlagsreihe neu auf.

        Args:
            suggestions: Vorschläge aus dem Presenter.
        """
        for child in self.suggestions_frame.winfo_children():
            child.destroy()
        if not suggestions:
            ctk.CTkLabel(
                self.suggestions_frame,
                text="Keine offenen Vorschläge.",
                text_color=("gray35", "gray65"),
            ).grid(row=0, column=0, sticky="w", padx=6, pady=6)
            return
        for row, suggestion in enumerate(suggestions):
            record = suggestion.record
            details = " · ".join(
                part
                for part in (
                    f"Termin {record.extracted_date}" if record.extracted_date else "",
                    f"{record.extracted_time}" if record.extracted_time else "",
                    f"Ort {record.extracted_location}" if record.extracted_location else "",
                    f"Frist {record.extracted_deadline}"
                    if record.extracted_deadline
                    else "",
                )
                if part
            )
            ctk.CTkLabel(
                self.suggestions_frame,
                text=(
                    f"{suggestion.description}\n"
                    f"Zuordnung: {record.match_reason or '—'} · "
                    f"Konfidenz {record.confidence:.2f} · {record.received_at}"
                    + (f"\n{details}" if details else "")
                ),
                justify="left",
                wraplength=700,
            ).grid(row=row, column=0, sticky="w", padx=6, pady=(6, 0))
            buttons = ctk.CTkFrame(self.suggestions_frame, fg_color="transparent")
            buttons.grid(row=row, column=1, sticky="n", padx=6, pady=6)
            ctk.CTkButton(
                buttons,
                text="Bestätigen",
                command=lambda fid=record.id: self.confirm(fid),
            ).pack(side="left", padx=2)
            ctk.CTkButton(
                buttons,
                text="Verwerfen",
                command=lambda fid=record.id: self.discard(fid),
            ).pack(side="left", padx=2)

    def _report_text(self, report: FeedbackReport) -> str:
        """Formuliert den Bericht 'Rückmeldungen' als eine Zeile.

        Args:
            report: Bericht aus dem Presenter.

        Returns:
            Text für die Berichtszeile.
        """
        counts = " · ".join(
            f"{MailCategory.parse(category).label}: {count}"
            for category, count in sorted(report.category_counts.items())
        )
        return (
            f"Rückmeldungen: {report.total_feedback}"
            + (f" ({counts})" if counts else "")
            + f" · Bewerbungen ohne Antwort: {len(report.unanswered)}"
        )

    def _timeline_text(self, timeline: list[TimelineItem]) -> str:
        """Formuliert die Zeitleiste als mehrzeiligen Text.

        Args:
            timeline: Einträge aus dem Presenter.

        Returns:
            Text mit je einer Zeile pro Eintrag.
        """
        if not timeline:
            return "Verlauf: noch keine Einträge."
        lines = ["Verlauf:"]
        for item in timeline[:15]:
            detail = f" · {item.detail}" if item.detail else ""
            lines.append(
                f"{item.occurred_at} · {item.source} · {item.title}{detail}"
                + ("" if item.confirmed else " · unbestätigt")
            )
        return "\n".join(lines)
