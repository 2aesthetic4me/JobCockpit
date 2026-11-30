"""KI-Portalsuche: Dialog "Nach Stellen suchen" für ein Portal der Linkliste.

T73: Der Dialog lässt ein manuelles Portal der Linkliste über den KI-Webleser
absuchen. Er zeigt nur Vorschläge - übernommen wird höchstens, was der Nutzer
einzeln anfasst. Der Nutzer wählt ein Suchprofil (das erste aktive ist
vorbelegt), darf die vorgeschlagenen Begriffe bearbeiten und sieht jeden Fund
mit Titel, Firma, Ort, Adresse, Kurztext und Beleg. Vor der Übernahme kann er
einen Fund einzeln genau lesen lassen; das zählt gegen das Lese-Limit, nicht
gegen das Such-Limit. Fundstellen außerhalb der Portaldomain verwirft schon
der Webleser; die Zahl der Verwürfe steht unter der Suche, und Adressen, die
schon in den Bewerbungen liegen, sind als Dublette markiert.

Die Suche läuft in einem Worker-Thread; er legt sein Ergebnis nur in eine
Warteschlange, und ein Poller im UI-Thread holt es ab und zeichnet die Karten.
Der Abbruchknopf verwirft ein später eintreffendes Ergebnis über eine
Zählermarke. Der Dialog legt nie von selbst Bewerbungen an und startet keine
Wiederholung.
"""
from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
import webbrowser
import customtkinter as ctk

from jobcockpit.domain.search_profile import SearchProfile
from jobcockpit.llm.web_reader import MAX_SEARCH_TERMS
from jobcockpit.ui.exceptions import UiError, UiValidationError
from jobcockpit.ui.presenter import (
    CockpitPresenter,
    JobLinkPreview,
    PortalSearchHit,
    PortalSearchOutcome,
)

LOGGER = logging.getLogger(__name__)

#: Überschrift über den Suchergebnissen; macht klar, dass nichts gesichert ist.
FOUND_HEADER = "von der KI gefunden – noch nicht geprüft"

#: Knopf, der die Suche startet; der Presenter prüft Limits erneut.
SEARCH_BUTTON_TEXT = "Suchen"

#: Knopftexte an einer Fundkarte.
OPEN_URL_BUTTON_TEXT = "Link im Browser öffnen"
READ_HIT_BUTTON_TEXT = "Genau lesen (KI)"
TAKE_BUTTON_TEXT = "Übernehmen"

#: Zustand des Übernahme-Knopfes, nachdem die Stelle eingetragen ist.
TAKEN_BUTTON_TEXT = "übernommen"

#: Knopf, der die Maske beendet. Übernehmen bleibt eine eigene, einzelne Aktion.
CLOSE_BUTTON_TEXT = "Schließen"

#: Millisekunden, die der UI-Thread auf Worker-Ergebnisse wartet.
_POLL_MS: int = 120

#: Hinweis, solange keine Suche gelaufen ist.
HINT_TEXT = (
    "Die KI durchsucht die Portaladresse nach deinen Suchbegriffen. Übernommen "
    "wird nichts von selbst – nur, was du einzeln anfasst."
)

#: Fehler, die der Dialog dem Nutzer als Text zeigt (Grenzadapter-Fehler loggt).
_USER_FACING_ERRORS = (UiError, UiValidationError)


def open_portal_search(
    master: tk.Misc,
    presenter: CockpitPresenter,
    *,
    source_id: int,
    portal_name: str,
    portal_url: str,
) -> "PortalSearchDialog":
    """Öffnet den Suchdialog zu einem Portal (Knopf in der Linkliste).

    Args:
        master: Fenster, das den Dialog trägt.
        presenter: der Presenter der App.
        source_id: Nummer der durchsuchten Quelle.
        portal_name: Name der Quelle, wie die Linkliste ihn zeigt.
        portal_url: Portaladresse, gegen die die Fundstellen geprüft werden.

    Returns:
        Der gebaute Dialog.
    """
    return PortalSearchDialog(
        master,
        presenter,
        source_id=source_id,
        portal_name=portal_name,
        portal_url=portal_url,
    )


class PortalSearchDialog(ctk.CTkToplevel):
    """KI-Portalsuche als Maske; Funde bleiben Vorschläge bis zur Übernahme."""

    def __init__(
        self,
        master: tk.Misc,
        presenter: CockpitPresenter,
        *,
        source_id: int,
        portal_name: str,
        portal_url: str,
    ) -> None:
        """Baut die Maske für ein Portal der Linkliste auf.

        Args:
            master: Fenster, das den Dialog trägt.
            presenter: der Presenter der App.
            source_id: Nummer der durchsuchten Quelle.
            portal_name: Name der durchsuchten Quelle.
            portal_url: Portaladresse für die Fundstellenprüfung.
        """
        super().__init__(master)
        self._presenter = presenter
        self.source_id = source_id
        self.portal_name = portal_name
        self.portal_url = portal_url
        self.title(f"Nach Stellen suchen – {portal_name}")
        self.geometry("860x640")
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(8, weight=1)
        self._closed = False
        self._searching = False
        self._search_token = 0
        self._profiles: list[SearchProfile] = []
        self._profile_label_to_id: dict[str, int] = {}
        #: Letzte Treffer; hit_frames, hit_texts, hits und hit_take_buttons
        #: sind indexgleich.
        self.hits: list[JobLinkPreview] = []
        self.hit_frames: list[ctk.CTkFrame] = []
        self.hit_texts: list[ctk.CTkLabel] = []
        self.hit_take_buttons: list[ctk.CTkButton] = []
        #: Ergebnisse der Worker-Threads; der UI-Thread holt sie per Poller ab.
        self._results: queue.Queue[
            tuple[str, int, JobLinkPreview | PortalSearchOutcome | None, Exception | None]
        ] = queue.Queue()
        self._poll_id: str = ""
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build()
        self._load_profiles()
        self._poll_id = self.after(_POLL_MS, self._drain_results)

    # ------------------------------------------------------------------
    # Aufbau
    # ------------------------------------------------------------------

    def _build(self) -> None:
        """Baut Kopf, Profilauswahl, Begriffe, Ort, Knöpfe und Ergebnisspalte."""
        self.portal_label = ctk.CTkLabel(
            self,
            text=f"Portal: {self.portal_name}",
            font=ctk.CTkFont(size=16, weight="bold"),
        )
        self.portal_label.grid(row=0, column=0, sticky="w", padx=16, pady=(14, 0))
        ctk.CTkLabel(
            self,
            text=self.portal_url,
            text_color=("gray35", "gray65"),
            wraplength=800,
        ).grid(row=1, column=0, sticky="w", padx=16, pady=(2, 6))

        profile_row = ctk.CTkFrame(self, fg_color="transparent")
        profile_row.grid(row=2, column=0, sticky="we", padx=16, pady=(6, 2))
        profile_row.grid_columnconfigure(2, weight=1)
        ctk.CTkLabel(
            profile_row,
            text="Suchprofil",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.profile_menu = ctk.CTkOptionMenu(
            profile_row, values=[], command=self._on_profile_choice, width=220
        )
        self.profile_menu.grid(row=0, column=1, sticky="w")
        ctk.CTkLabel(
            profile_row,
            text="setzt die Suchbegriffe; du kannst sie ändern",
            text_color=("gray35", "gray65"),
            font=ctk.CTkFont(size=11),
        ).grid(row=0, column=2, sticky="w", padx=(10, 0))

        terms_row = ctk.CTkFrame(self, fg_color="transparent")
        terms_row.grid(row=3, column=0, sticky="we", padx=16, pady=(4, 2))
        terms_row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            terms_row,
            text="Suchbegriffe (max. 5, mit Komma)",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.terms_text = ctk.CTkEntry(
            terms_row, placeholder_text="z. B. Backend, Python"
        )
        self.terms_text.grid(row=0, column=1, sticky="ew")

        location_row = ctk.CTkFrame(self, fg_color="transparent")
        location_row.grid(row=4, column=0, sticky="we", padx=16, pady=(4, 2))
        location_row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            location_row,
            text="Ort (optional)",
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.location_entry = ctk.CTkEntry(
            location_row, placeholder_text="z. B. München – leer lässt die KI wählen"
        )
        self.location_entry.grid(row=0, column=1, sticky="ew")

        action_row = ctk.CTkFrame(self, fg_color="transparent")
        action_row.grid(row=5, column=0, sticky="we", padx=16, pady=(8, 4))
        action_row.grid_columnconfigure(3, weight=1)
        self.search_button = ctk.CTkButton(
            action_row, text=SEARCH_BUTTON_TEXT, command=self.search
        )
        self.search_button.grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.cancel_button = ctk.CTkButton(
            action_row,
            text="Abbrechen",
            fg_color="transparent",
            border_width=1,
            text_color=("gray20", "gray80"),
            command=self.cancel_search,
            state="disabled",
        )
        self.cancel_button.grid(row=0, column=1, sticky="w")
        self.status_label = ctk.CTkLabel(
            action_row,
            text="",
            text_color="#c1440e",
            wraplength=520,
            justify="left",
            font=ctk.CTkFont(size=11),
        )
        self.status_label.grid(row=0, column=2, sticky="w", padx=(12, 0))
        self.close_button = ctk.CTkButton(
            action_row,
            text=CLOSE_BUTTON_TEXT,
            width=90,
            fg_color="transparent",
            border_width=1,
            text_color=("gray20", "gray80"),
            command=self._on_close,
        )
        self.close_button.grid(row=0, column=4, sticky="e", padx=(12, 0))

        self.hint_label = ctk.CTkLabel(
            self,
            text=HINT_TEXT,
            text_color=("gray35", "gray65"),
            wraplength=800,
            justify="left",
            font=ctk.CTkFont(size=11),
        )
        self.hint_label.grid(row=6, column=0, sticky="w", padx=16, pady=(10, 4))

        self.banner_label = ctk.CTkLabel(
            self,
            text=FOUND_HEADER,
            font=ctk.CTkFont(size=14, weight="bold"),
        )
        self.banner_label.grid(row=7, column=0, sticky="w", padx=16, pady=(4, 2))
        self.result_frame = ctk.CTkScrollableFrame(self)
        self.result_frame.grid(row=8, column=0, sticky="nsew", padx=16, pady=(2, 14))
        self.grid_rowconfigure(8, weight=1)
        self.after(100, self.terms_text.focus_set)

    def _load_profiles(self) -> None:
        """Füllt die Profilauswahl; das erste aktive Profil ist vorbelegt."""
        profiles = self._presenter.list_search_profiles()
        ordered = sorted(
            profiles,
            key=lambda profile: (not profile.active, profile.name.casefold()),
        )
        labels: list[str] = []
        for profile in ordered:
            if profile.id is None:
                continue
            self._profile_label_to_id[profile.name] = profile.id
            labels.append(profile.name)
        self.profile_menu.configure(values=labels)
        if labels:
            self.select_profile(ordered[0])

    def select_profile(self, profile: SearchProfile) -> None:
        """Wählt ein Profil aus und setzt seine Vorschläge in die Felder.

        Die Begriffe des Profils kommen in das Begriffsfeld, der erste Ort in
        das Ortfeld. Beides bleibt editierbar; gezählt werden höchstens die
        ersten fünf Begriffe, was die Suche beim Start ohnehin kürzt.

        Args:
            profile: das gewählte Suchprofil.
        """
        self.profile_menu.set(profile.name)
        if profile.id is None:
            return
        try:
            terms, locations = self._presenter.portal_search_suggestions(
                profile.id
            )
        except _USER_FACING_ERRORS:
            terms, locations = (), ()
        self.terms_text.delete(0, "end")
        self.terms_text.insert(0, ", ".join(terms[:MAX_SEARCH_TERMS]))
        self.location_entry.delete(0, "end")
        if locations:
            self.location_entry.insert(0, locations[0])

    def _on_profile_choice(self, label: str) -> None:
        """Übernimmt die Begriffe des neu gewählten Profils.

        Args:
            label: angezeigter Profilname.
        """
        profile_id = self._profile_label_to_id.get(str(label))
        if profile_id is None:
            return
        for profile in self._profiles_cache():
            if profile.id == profile_id:
                self.select_profile(profile)
                return

    def _profiles_cache(self) -> list[SearchProfile]:
        """Liefert die Profile dieser Maske (einmal geholt, dann gemerkt)."""
        if not self._profiles:
            self._profiles = self._presenter.list_search_profiles()
        return self._profiles

    # ------------------------------------------------------------------
    # Suche im Worker-Thread; UI-Änderungen nur über after
    # ------------------------------------------------------------------

    def _set_status(self, text: str, *, error: bool = False) -> None:
        """Setzt den Statustext neben den Knöpfen.

        Args:
            text: anzuzeigender Text.
            error: True für die Fehlerfarbe.
        """
        self.status_label.configure(
            text=text,
            text_color="#c1440e" if error else ("gray25", "gray70"),
        )

    def search(self) -> None:
        """Startet die Portalsuche; Limits prüft erneut der Presenter."""
        if self._searching:
            self._set_status("Die Suche läuft bereits.", error=True)
            return
        state = self._presenter.portal_search_state()
        if not state.ready:
            self._set_status(f"KI-Portalsuche nicht möglich: {state.reason}", error=True)
            return
        terms_text = str(self.terms_text.get()).strip()
        if not terms_text:
            self._set_status("Bitte mindestens einen Suchbegriff eingeben.", error=True)
            return
        location_text = str(self.location_entry.get()).strip()
        self._searching = True
        self._search_token += 1
        self.search_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.hint_label.grid_forget()
        self._clear_hits()
        self._set_status(
            f"Die KI sucht bei {self.portal_name}. Das kann bis zu einer Minute dauern."
        )
        threading.Thread(
            target=self._search_worker,
            args=(terms_text, location_text, self._search_token),
            daemon=True,
            name="ki-portal-suche",
        ).start()

    def _search_worker(self, terms_text: str, location_text: str, token: int) -> None:
        """Sucht im Worker-Thread und legt das Ergebnis in die Warteschlange.

        Args:
            terms_text: die Suchbegriffe aus dem Eingabefeld.
            location_text: der optional gesuchte Ort.
            token: Zählermarke des Laufs, dessen Ergebnis hier ankommt.
        """
        try:
            outcome = self._presenter.search_portal_source(
                self.source_id, terms_text, location_text
            )
        except _USER_FACING_ERRORS as exc:
            self._results.put(("search", token, None, exc))
            return
        except Exception as exc:  # Grenzadapter: Worker darf nicht verstummen
            LOGGER.exception("KI-Webleser: Portalsuche fehlgeschlagen")
            self._results.put(("search", token, None, exc))
            return
        self._results.put(("search", token, outcome, None))

    def _drain_results(self) -> None:
        """Holt Worker-Ergebnisse ab und zeigt sie im UI-Thread (Poller).

        Die Worker-Threads rühren keine Widgets an; sie legen ihre Ergebnisse
        nur in ``self._results``. Dieser Poller läuft im UI-Thread und plant
        sich selbst neu ein, bis die Maske geschlossen ist.
        """
        if self._closed:
            return
        while True:
            try:
                kind, number, payload, exc = self._results.get_nowait()
            except queue.Empty:
                break
            if kind == "search":
                outcome = payload if isinstance(payload, PortalSearchOutcome) else None
                if exc is not None:
                    self._search_failed(exc, number)
                elif outcome is not None:
                    self._search_finished(outcome, number)
            elif kind == "read":
                detailed = payload if isinstance(payload, JobLinkPreview) else None
                if exc is not None:
                    self._set_status(str(exc), error=True)
                elif detailed is not None:
                    self._apply_detailed_read(number, detailed)
        self._poll_id = self.after(_POLL_MS, self._drain_results)

    def _search_finished(self, outcome: PortalSearchOutcome, token: int) -> None:
        """Zeigt die Funde des Laufs; späte Ergebnisse nach Abbruch verwerfen.

        Args:
            outcome: Ergebnis des Laufs.
            token: Zählermarke des Laufs.
        """
        if self._closed or token != self._search_token:
            return
        self._searching = False
        self.search_button.configure(state="normal")
        self.cancel_button.configure(state="disabled")
        self._render_hits(outcome)

    def _search_failed(self, exc: Exception, token: int) -> None:
        """Hält den Suchfehler als Text fest; späte Läufe verwerfen.

        Args:
            exc: die Fehlermeldung des Presenters.
            token: Zählermarke des Laufs.
        """
        if self._closed or token != self._search_token:
            return
        self._searching = False
        self.search_button.configure(state="normal")
        self.cancel_button.configure(state="disabled")
        self._set_status(str(exc), error=True)

    def cancel_search(self) -> None:
        """Bricht die laufende Suche ab; ein spätes Ergebnis wird verworfen."""
        self._search_token += 1
        self._searching = False
        self.search_button.configure(state="normal")
        self.cancel_button.configure(state="disabled")
        self._set_status("Suche abgebrochen – nichts übernommen.")

    def _on_close(self) -> None:
        """Verwirft nachträgliche Ergebnisse und schließt die Maske."""
        self._closed = True
        self._search_token += 1
        self.destroy()

    # ------------------------------------------------------------------
    # Funde anzeigen
    # ------------------------------------------------------------------

    def _clear_hits(self) -> None:
        """Entfernt alle bisher gezeigten Fundkarten."""
        for frame in self.hit_frames:
            frame.destroy()
        self.hit_frames = []
        self.hit_texts = []
        self.hit_take_buttons = []
        self.hits = []

    def _render_hits(self, outcome: PortalSearchOutcome) -> None:
        """Baut die Fundkarten und die Zahl der verworfenen Fundstellen.

        Args:
            outcome: Ergebnis der abgeschlossenen Suche.
        """
        self._clear_hits()
        for index, hit in enumerate(outcome.hits):
            self._add_hit_card(index, hit)
        if not outcome.hits:
            self._set_status(
                f"Die Suche fand nichts Übernehmbares. "
                f"{outcome.discarded} Treffer verworfen."
            )
            return
        discarded_note = (
            f" {outcome.discarded} verworfen." if outcome.discarded else ""
        )
        self._set_status(
            f"{len(outcome.hits)} Treffer – noch nichts übernommen.{discarded_note}"
        )

    def _add_hit_card(self, index: int, hit: PortalSearchHit) -> None:
        """Baut eine Fundkarte mit Titel, Kurztext, Adresse, Beleg und Knöpfen.

        Args:
            index: Laufnummer der Karte (indexgleich mit ``self.hits``).
            hit: der Fund mit Vorschau und möglichem Dublettenhinweis.
        """
        preview = hit.preview
        self.hits.append(preview)
        card = ctk.CTkFrame(self.result_frame, corner_radius=6)
        card.grid(row=index, column=0, sticky="we", pady=(0, 6))
        self.result_frame.grid_columnconfigure(0, weight=1)
        card.grid_columnconfigure(0, weight=1)
        first = preview.company or preview.title
        second = " – ".join(part for part in (preview.title, preview.location) if part)
        ctk.CTkLabel(
            card,
            text=f"{first}\n{second}",
            font=ctk.CTkFont(size=13, weight="bold"),
            justify="left",
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=10, pady=(8, 2))
        text_label = ctk.CTkLabel(
            card,
            text=_preview_text(hit),
            wraplength=760,
            justify="left",
            anchor="w",
            font=ctk.CTkFont(size=11),
        )
        text_label.grid(row=1, column=0, sticky="w", padx=10, pady=(0, 4))
        if hit.duplicate_label:
            text_label.configure(text_color="#c1440e")
        button_row = ctk.CTkFrame(card, fg_color="transparent")
        button_row.grid(row=2, column=0, sticky="w", padx=10, pady=(0, 8))
        column = 0
        if _is_https(preview.url):
            ctk.CTkButton(
                button_row,
                text=OPEN_URL_BUTTON_TEXT,
                fg_color="transparent",
                border_width=1,
                text_color=("gray20", "gray80"),
                command=lambda i=index: self.open_hit_url(i),
            ).grid(row=0, column=column, sticky="w", padx=(0, 6))
            column += 1
        ctk.CTkButton(
            button_row,
            text=READ_HIT_BUTTON_TEXT,
            fg_color="transparent",
            border_width=1,
            text_color=("gray20", "gray80"),
            command=lambda i=index: self.read_hit(i),
        ).grid(row=0, column=column, sticky="w", padx=(0, 6))
        column += 1
        take_button = ctk.CTkButton(
            button_row,
            text=TAKE_BUTTON_TEXT,
            command=lambda i=index: self.adopt_hit(i),
        )
        take_button.grid(row=0, column=column, sticky="w")
        if hit.duplicate_label:
            # Eine Dublette legt der Presenter nie doppelt an; der Knopf spaert
            # die Anfrage, der Grund steht rot im Kartentext.
            take_button.configure(state="disabled")
        self.hit_frames.append(card)
        self.hit_texts.append(text_label)
        self.hit_take_buttons.append(take_button)

    # ------------------------------------------------------------------
    # Aktionen an einer Karte
    # ------------------------------------------------------------------

    def open_hit_url(self, index: int) -> str:
        """Öffnet die Adresse eines Funds im Browser (nur https).

        Args:
            index: Laufnummer der Karte.

        Returns:
            Meldung, was geschehen ist.
        """
        url = self.hits[index].url
        if not _is_https(url):
            self._set_status("Ohne https-Adresse öffne ich nichts.", error=True)
            return "keine https-Adresse"
        webbrowser.open(url)
        return "geöffnet"

    def read_hit(self, index: int) -> str:
        """Liest einen Fund einzeln genau (zählt gegen das Lese-Limit).

        Args:
            index: Laufnummer der Karte.

        Returns:
            Meldung, dass der Leselauf gestartet wurde oder warum nicht.
        """
        url = self.hits[index].url
        if not _is_https(url):
            self._set_status("Ohne https-Adresse kann die KI nicht lesen.", error=True)
            return "keine https-Adresse"
        self._set_status(f"Die KI liest {url} genau. Das zählt gegen das Lese-Limit.")

        def worker() -> None:
            """Holt die ausführliche Vorschau und legt sie in die Warteschlange."""
            try:
                detailed = self._presenter.read_job_from_link(url)
            except _USER_FACING_ERRORS as exc:
                self._results.put(("read", index, None, exc))
                return
            except Exception as exc:  # Grenzadapter: Worker darf nicht verstummen
                LOGGER.exception("KI-Webleser: Einzelnachlesen fehlgeschlagen")
                self._results.put(("read", index, None, exc))
                return
            self._results.put(("read", index, detailed, None))

        threading.Thread(
            target=worker, daemon=True, name="ki-einzeln-lesen"
        ).start()
        return "Leselauf gestartet"

    def _apply_detailed_read(self, index: int, detailed: JobLinkPreview) -> None:
        """Schreibt den gelesenen Text in die Karte zurück.

        Args:
            index: Laufnummer der Karte.
            detailed: die ausführliche Vorschau des Leselaufs.
        """
        if self._closed or index >= len(self.hit_texts):
            return
        self.hits[index] = detailed
        self.hit_texts[index].configure(text=_preview_text_from(detailed))
        self._set_status("Genau gelesen – bitte im Original prüfen.")

    def adopt_hit(self, index: int) -> str:
        """Übernimmt genau einen Fund als Bewerbung ('Neu gefunden').

        Args:
            index: Laufnummer der Karte.

        Returns:
            Meldung über die Übernahme oder den Ablehnungsgrund.
        """
        preview = self.hits[index]
        try:
            app_id = self._presenter.adopt_job_link_preview(preview)
        except _USER_FACING_ERRORS as exc:
            text = str(exc)
            self._set_status(text, error=True)
            return text
        self.hit_take_buttons[index].configure(
            state="disabled", text=TAKEN_BUTTON_TEXT
        )
        self._set_status(f"Stelle {app_id} übernommen – bitte im Original prüfen.")
        return "übernommen"


# ----------------------------------------------------------------------
# Helfer
# ----------------------------------------------------------------------


def _is_https(url: str | None) -> bool:
    """Prüft knapp, ob die Adresse sicher per https zu öffnen ist.

    Args:
        url: Adresse des Funds oder None.

    Returns:
        True nur bei https-Adressen.
    """
    return bool(url) and str(url).startswith("https://")


def _preview_text(hit: PortalSearchHit) -> str:
    """Formuliert die Karte eines Funds (Kurztext, Adresse, Beleg, Dublette).

    Args:
        hit: der Fund mit Vorschau.

    Returns:
        Der Kartentext mit einer Zeile je Information.
    """
    return _preview_text_from(hit.preview, duplicate=hit.duplicate_label)


def _preview_text_from(
    preview: JobLinkPreview, *, duplicate: str | None = None
) -> str:
    """Formuliert den Kartentext einer (auch nachgelesenen) Vorschau.

    Args:
        preview: die Vorschau des Leselaufs.
        duplicate: möglicher Dublettenhinweis; kommt unter den Text.

    Returns:
        Der Kartentext mit einer Zeile je Information.
    """
    parts: list[str] = []
    if preview.description:
        parts.append(_short(preview.description, 300))
    if preview.url:
        parts.append(f"Adresse: {preview.url}")
    if preview.evidence:
        parts.append(f"Beleg: {_short(preview.evidence, 160)}")
    if duplicate:
        parts.append(duplicate)
    return "\n".join(parts)


def _short(text: str, limit: int) -> str:
    """Kürzt Text an der Wortgrenze für die Karte.

    Args:
        text: Ausgangstext.
        limit: maximale Zeichenzahl.

    Returns:
        Der gekürzte Text mit Auslassungspunkt.
    """
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    if space > 20:
        cut = cut[:space]
    return cut.rstrip() + " …"
