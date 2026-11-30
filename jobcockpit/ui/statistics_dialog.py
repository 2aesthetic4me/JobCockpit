"""Statistik-Dialog und Sankey-Fenster (T15): Kennzahlen, Balken- und
Liniendiagramm, Sankey-Fluss und SVG-Export über den Presenter.

Die Diagramme zeichnet ``jobcockpit.statistics.canvas``; dieses Modul
sammelt die Eingaben und zeigt die Ergebnisse des Presenters.
"""
from __future__ import annotations

import tkinter as tk
from pathlib import Path
from typing import cast
from datetime import (
    date,
    timedelta,
)
from tkinter import filedialog

import customtkinter as ctk

from jobcockpit.statistics.sankey import (
    ApplicationJourney,
    SankeyFlow,
    SankeyLayout,
    SankeyNode,
    build_funnel,
    layout_sankey,
)
from jobcockpit.statistics.models import (
    ApplicationRecord,
    Ratio,
)
from jobcockpit.ui.presenter import CockpitPresenter
from jobcockpit.statistics.canvas import (
    DrawCanvas,
    draw_bar_chart,
    draw_line_chart,
    draw_sankey,
)
from jobcockpit.ui.common import (
    SectionContainer,
    _USER_FACING_ERRORS,
    call_guarded,
)
from jobcockpit.statistics.metrics import (
    applications_in_period,
    count_by,
    interview_ratio,
    rejection_ratio,
    response_ratio,
    response_time_stats,
    weekly_application_series,
)
from jobcockpit.statistics.svg import render_sankey_svg


# ---------------------------------------------------------------------------
# Statistik (T15/T16): Kennzahlen, Diagramme, Sankey-Fluss
# ---------------------------------------------------------------------------


def _canvas_background() -> str:
    """Hintergrundfarbe für tk-Canvas passend zum Erscheinungsbild.

    Returns:
        Hex-Farbe für dunkles oder helles Appearance.
    """
    return "#2b2b2b" if ctk.get_appearance_mode() == "Dark" else "#fbfbfb"


def _chart_text_color() -> str:
    """Textfarbe für Diagrammbeschriftungen auf tk-Canvas (T29).

    Der tk-Canvas färbt nicht mit customtkinter; die Standardfarbe
    ``#202020`` ware auf dem dunklen ``_canvas_background`` unsichtbar.
    Dieselbe Modusquelle wie ``_canvas_background`` gehalten, damit Text
    und Hintergrund immer zusammenpassen.

    Returns:
        Helle Hex-Farbe im Dunkelmodus, sonst die dunkle Standardfarbe.
    """
    return "#e6e6e6" if ctk.get_appearance_mode() == "Dark" else "#202020"


class SankeyWindow(ctk.CTkToplevel):
    """Sankey-Fenster: Fluss der Bewerbungen durch die Bewerbungsstufen.

    Der Fluss nutzt die echten Statuswechsel aus ``status_history`` plus
    bestätigte Eingangsbestätigungen aus dem Mail-Feedback. Die Stufe
    'keine Antwort' ist die größte Lücke und wird bewusst ausgewiesen.
    Der Export schreibt eine SVG-Datei lokal; versendet wird nichts.

    Args:
        master: Elternfenster.
        presenter: Presenter für die Journey-Daten.
    """

    def __init__(self, master: tk.Misc, presenter: CockpitPresenter) -> None:
        """Liest die Verläufe, baut den Funnel und zeichnet ihn.

        T45: Fehler beim Lesen oder beim Funnel-Aufbau erscheinen als
        Statustext in diesem Fenster; das Fenster bleibt offen und bedienbar.
        """
        super().__init__(master)
        self._presenter = presenter
        self.title("Sankey - Fluss der Bewerbungen")
        self.geometry("1000x640")
        self.minsize(800, 500)
        self.transient(master)
        self._journeys: list[ApplicationJourney] = []
        self._nodes: list[SankeyNode] = []
        self._flows: list[SankeyFlow] = []
        self._layout: SankeyLayout | None = None
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=12, pady=10)
        self._summary = ctk.CTkLabel(bar, text="", text_color=("gray35", "gray65"))
        self._summary.pack(side="left")
        ctk.CTkButton(
            bar, text="Als SVG exportieren", command=self._export_svg
        ).pack(side="right")
        self._status = ctk.CTkLabel(self, text="", text_color=("gray35", "gray65"))
        self._status.pack(fill="x", padx=12)
        loaded = call_guarded(
            "Sankey-Daten laden",
            self._load_funnel,
            lambda exc: self._status.configure(
                text=f"Sankey-Daten konnten nicht gelesen werden: {exc}"
            ),
        )
        if loaded is not None:
            self._journeys, self._nodes, self._flows = loaded
        self._summary.configure(
            text=(
                f"{len(self._journeys)} Bewerbungen im Fluss · "
                f"bestätigte Eingangsbestätigungen: "
                f"{sum(1 for journey in self._journeys if journey.acknowledged)}"
            )
        )
        if not self._nodes:
            ctk.CTkLabel(
                self,
                text=(
                    "Noch keine Bewerbungen mit Statusverlauf. Der Fluss "
                    "zeigt sich, sobald Bewerbungen versendet und Status "
                    "gepflegt sind."
                ),
                text_color=("gray45", "gray60"),
            ).pack(pady=40)
            return
        canvas = tk.Canvas(self, bg=_canvas_background(), highlightthickness=0)
        canvas.pack(fill="both", expand=True, padx=12, pady=(4, 12))
        canvas.bind("<Configure>", lambda _e: self._draw(canvas))

    def _load_funnel(self) -> tuple[
        list[ApplicationJourney], list[SankeyNode], list[SankeyFlow]
    ]:
        """Liest die Verläufe und baut Knoten und Flüsse des Funnels.

        Returns:
            Verläufe, Knoten und Flüsse des aktuellen Datenstands.
        """
        journeys = self._presenter.statistics_journeys()
        nodes, flows = build_funnel(journeys)
        return journeys, nodes, flows

    def _draw(self, canvas: tk.Canvas) -> None:
        """Zeichnet den Sankey neu (bei Größenänderung).

        T45: Das Neuladen passiert bei jeder Größenänderung; ein Zeichenfehler
        darf das Programm nicht beenden, er erscheint als Statustext.
        """
        def paint() -> None:
            width = max(canvas.winfo_width(), 600)
            height = max(canvas.winfo_height(), 380)
            canvas.delete("all")
            self._layout = layout_sankey(
                self._nodes, self._flows, width=width, height=height
            )
            draw_sankey(
                cast(DrawCanvas, canvas),
                self._layout,
                text_color=_chart_text_color(),
            )

        call_guarded(
            "Sankey zeichnen",
            paint,
            lambda exc: self._status.configure(
                text=f"Sankey konnte nicht gezeichnet werden: {exc}"
            ),
        )

    def _export_svg(self) -> None:
        """Speichert den Sankey als lokal lesbare SVG-Datei.

        T45: Ein Schreib- oder Layoutfehler wird im Statustext gezeigt, statt
        das Fenster mit einem Traceback zu verlassen.
        """
        if not self._nodes:
            self._status.configure(text="Nichts zu exportieren: kein Fluss.")
            return
        path = filedialog.asksaveasfilename(
            parent=self.winfo_toplevel(),
            title="SVG-Datei speichern",
            defaultextension=".svg",
            filetypes=[("SVG-Grafik", "*.svg")],
        )
        if not path:
            return

        def write_svg() -> str:
            layout = self._layout or layout_sankey(self._nodes, self._flows)
            Path(path).write_text(render_sankey_svg(layout), encoding="utf-8")
            return path

        saved = call_guarded(
            "SVG-Export",
            write_svg,
            lambda exc: self._status.configure(
                text=f"SVG-Export fehlgeschlagen: {exc}"
            ),
        )
        if saved is None:
            return
        self._status.configure(
            text=f"SVG gespeichert: {saved}. Nichts wurde versendet."
        )


class StatisticsDialog(ctk.CTkFrame):
    """Statistikbereich mit Kennzahlen, Balken- und Liniendiagramm.

    Kennzahlen kommen aus den echten Tabellen (Bewerbungen,
    Statuswechsel, gesehene Stellen, Mail-Feedback); der Zeitraum ist
    wählbar. Die area-Kennzahl bleibt leer, weil Branchen nie erfunden
    werden - ausgewiesen werden Stattdessen die Fundquellen. Der
    Sankey-Fluss öffnet ein eigenes Fenster.

    Args:
        master: Bereichsrahmen mit Presenter und Fehleranzeige.
    """

    _RANGES = (("30 Tage", 30), ("90 Tage", 90), ("1 Jahr", 365), ("Alles", None))

    def __init__(self, master: SectionContainer) -> None:
        """Baut Kopf, Zeitraumwahl, Kennzahlen und Diagramme auf."""
        super().__init__(master, corner_radius=0)
        self.master_app = master.master_app
        self.presenter = master.presenter
        self._days: int | None = None
        self._records: list[ApplicationRecord] = []
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(
            header,
            text="Statistik",
            font=ctk.CTkFont(size=18, weight="bold"),
        ).pack(side="left")
        ctk.CTkLabel(
            header,
            text="Auswertung lokaler Daten - ohne erfundene Werte.",
            text_color=("gray35", "gray65"),
        ).pack(side="left", padx=14)
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=10, pady=4)
        ctk.CTkLabel(bar, text="Zeitraum:").pack(side="left")
        for label, days in self._RANGES:
            ctk.CTkButton(
                bar, text=label, width=80, command=lambda d=days: self._set_range(d)
            ).pack(side="left", padx=(8, 0))
        ctk.CTkButton(
            bar, text="Sankey-Fluss öffnen", command=self._open_sankey
        ).pack(side="right")
        self._metrics = ctk.CTkLabel(self, justify="left", anchor="w")
        self._metrics.pack(fill="x", padx=14, pady=(6, 0))
        ctk.CTkLabel(
            self,
            text=(
                "Hinweis: Branchen-/area-Kennzahlen bleiben leer, weil die "
                "Branchen nicht erfunden werden; ausgewiesen werden die "
                "Fundquellen der Bewerbungen."
            ),
            justify="left",
            wraplength=980,
            text_color=("gray45", "gray60"),
        ).pack(fill="x", padx=14, pady=(4, 0))
        charts = ctk.CTkFrame(self, fg_color="transparent")
        charts.pack(fill="both", expand=True, padx=12, pady=(8, 12))
        charts.grid_rowconfigure(0, weight=1)
        charts.grid_columnconfigure(0, weight=1)
        charts.grid_columnconfigure(1, weight=1)
        self._bar_canvas = tk.Canvas(charts, bg=_canvas_background(), highlightthickness=0)
        self._bar_canvas.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self._line_canvas = tk.Canvas(charts, bg=_canvas_background(), highlightthickness=0)
        self._line_canvas.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self._bar_canvas.bind("<Configure>", lambda _e: self._draw_charts())
        self._line_canvas.bind("<Configure>", lambda _e: self._draw_charts())
        self._refresh()

    def _set_range(self, days: int | None) -> None:
        """Setzt den Auswertezeitraum und aktualisiert alles.

        Args:
            days: Tage zurück oder ``None`` für den Gesamtzeitraum.
        """
        self._days = days
        self._refresh()

    def _refresh(self) -> None:
        """Berechnet Kennzahlen aus den echten Daten und zeichnet neu."""
        try:
            records = self.presenter.statistics_records()
        except _USER_FACING_ERRORS as exc:
            self.master_app.show_error("Statistik laden", exc)
            return
        if self._days is not None:
            records = applications_in_period(
                records, date.today() - timedelta(days=self._days), None
            )
        self._records = records
        total = len(records)
        answered = response_ratio(records)
        rejected = rejection_ratio(records)
        interviews = interview_ratio(records)
        times = response_time_stats(records)
        lines = [f"Bewerbungen im Zeitraum: {total}"]
        lines.append(self._ratio_line("Rückmeldungen", answered))
        lines.append(self._ratio_line("Absagen", rejected))
        lines.append(self._ratio_line("Gespräche", interviews))
        if times.mean_days is not None:
            lines.append(
                f"Durchschnitt bis zur ersten Antwort: {times.mean_days:.0f} Tage "
                f"({times.sample_size} Bewerbungen mit Antwort)"
            )
        else:
            lines.append("Durchschnitt bis zur ersten Antwort: keine Daten")
        if times.invalid_count:
            lines.append(
                f"Achtung: {times.invalid_count} Datensätze mit Antwort vor "
                "der Bewerbung (zählen nicht in den Durchschnitt)."
            )
        self._metrics.configure(text="\n".join(lines))
        self._draw_charts()

    @staticmethod
    def _ratio_line(label: str, ratio: Ratio) -> str:
        """Formuliert einen Anteil; ohne Grundgesamtheit 'keine Daten'.

        Args:
            label: Deutsch lesbarer Name des Anteils.
            ratio: Zähler/Nenner-Paar aus den Kennzahlen.

        Returns:
            Eine Zeile für den Kennzahlen-Label.
        """
        if ratio.value is None:
            return f"{label}: keine Daten"
        return (
            f"{label}: {ratio.numerator}/{ratio.denominator} "
            f"= {ratio.value * 100:.1f} %"
        )

    def _draw_charts(self) -> None:
        """Zeichnet Balken- (Fundquellen) und Liniendiagramm (Wochen)."""
        width = max(self._bar_canvas.winfo_width(), 380)
        height = max(self._bar_canvas.winfo_height(), 260)
        self._bar_canvas.delete("all")
        counts = count_by(self._records, "source")
        draw_bar_chart(
            cast(DrawCanvas, self._bar_canvas),
            list(counts.items())[:8],
            width=width,
            height=height,
            text_color=_chart_text_color(),
        )
        lwidth = max(self._line_canvas.winfo_width(), 380)
        lheight = max(self._line_canvas.winfo_height(), 260)
        self._line_canvas.delete("all")
        dated = [r for r in self._records if r.applied_at is not None]
        if not dated:
            self._line_canvas.create_text(
                lwidth / 2,
                lheight / 2,
                text="Bewerbungen pro Woche: keine Daten mit Bewerbungsdatum",
                fill=_chart_text_color(),
            )
            return
        days = sorted(
            applied.date()
            for record in dated
            if (applied := record.applied_at) is not None
        )
        points = weekly_application_series(self._records, days[0], days[-1])
        draw_line_chart(
            cast(DrawCanvas, self._line_canvas),
            [(point.label, point.count) for point in points],
            width=lwidth,
            height=lheight,
            text_color=_chart_text_color(),
        )

    def _open_sankey(self) -> None:
        """Oeffnet das Sankey-Fenster (weiteres Fenster, wie bisher).

        T45: Scheitert das Fenster beim Start, erscheint die Ursache als
        Fehlerdialog; das Statistikfenster bleibt dabei offen.
        """
        call_guarded(
            "Sankey-Fenster öffnen",
            lambda: SankeyWindow(self.winfo_toplevel(), self.presenter),
            lambda exc: self.master_app.show_error("Sankey-Fenster öffnen", exc),
        )
