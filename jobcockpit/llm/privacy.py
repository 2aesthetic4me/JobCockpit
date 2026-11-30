"""Datenschutz-Schicht `PrivacyGate` zwischen Programm und LLM-Provider.

Phase 3, Abschnitt 2: Je Aufgabe gibt es eine Allow-Liste der erlaubten
Felder. Name, Adresse, Telefon, E-Mail, Geburtsdatum und Foto/Unterschrift
gehen grundsaetzlich nie an das LLM - auch dann nicht, wenn eine Allow-Liste
sie versehentlich enthaelt; sie werden erst lokal beim Rendern eingesetzt.
Namen von Ansprechpartnern duerfen nur in Aufgaben, die sie fuer die Anrede
benoetigen (explizit in der Allow-Liste).

Vor jedem Aufruf erzeugt das Gate die Vorschau "Das wird gesendet". Jede
LLM-Funktion ist standardmaessig aus und muss im Profil aktiviert werden.
Jede freigegebene Sendung wird in ein lokales Audit-Log geschrieben
(Zeit, Aufgabe, Modell, Token, Kosten, gesendeter Inhalt).
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from jobcockpit.llm.exceptions import PrivacyGateError

# Felder, die in KEINER Aufgabe und KEINER Konfiguration an ein LLM gehen.
# Ergaenzungen (z. B. 'anschrift') werden normalisiert geprueft.
ALWAYS_FORBIDDEN_FIELDS: frozenset[str] = frozenset(
    {
        "name",
        "full_name",
        "vorname",
        "nachname",
        "address",
        "anschrift",
        "strasse",
        "plz",
        "ort",
        "phone",
        "telefon",
        "email",
        "e_mail",
        "mail",
        "birth_date",
        "geburtsdatum",
        "photo",
        "foto",
        "picture",
        "signature",
        "unterschrift",
    }
)

AUDIT_FILENAME = "llm_audit.jsonl"


@dataclass(frozen=True)
class TaskPrivacyPolicy:
    """Datenschutz-Policy einer einzelnen LLM-Aufgabe.

    Attribute:
        task: Aufgabenname, z. B. 'fit_analysis'.
        allowed_fields: Allow-Liste der uebermittelbaren Feldnamen.
        enabled: Feature-Schalter; Standard False (aus).
        preview_required: True zeigt die Vorschau vor dem Aufruf.
    """

    task: str
    allowed_fields: frozenset[str]
    enabled: bool = False
    preview_required: bool = True


@dataclass(frozen=True)
class PreparedPrivacyRequest:
    """Vorbereitete, gefilterte Sendung inklusive Vorschautext.

    Attribute:
        task: Aufgabenname.
        fields: nur die erlaubten, gefilterten Felder.
        preview: menschenlesbarer Text 'Das wird gesendet'.
        preview_required: ob die Vorschau vor dem Versand bestaetigt werden
            muss.
    """

    task: str
    fields: Mapping[str, Any]
    preview: str
    preview_required: bool


@dataclass(frozen=True)
class AuditEntry:
    """Ein Audit-Nachweis einer gesendeten LLM-Anfrage.

    Attribute:
        timestamp: Sendezeitpunkt (UTC, ISO-8601).
        task: Aufgabenname.
        model: Modellname des Providers.
        tokens: geschaetzte oder gezaehlte Tokenzahl (0 wenn unbekannt).
        cost_note: Kostenhinweis ('kostenfrei', 'kostenpflichtig',
            'unbekannt') ohne Preisangabe.
        content: gesendeter, bereits gefilterter Inhalt als JSON-Text.
    """

    timestamp: str
    task: str
    model: str
    tokens: int
    cost_note: str
    content: str


@dataclass
class PrivacyGate:
    """Zentrale Datenschutz-Grenze vor jedem Provider-Aufruf.

    Attribute (internal):
        _policies: registrierte Aufgaben-Policies.
        _audit_dir: Zielverzeichnis des Audit-Logs (gitignoriert ueber
            profiles/); None deaktiviert das Mitschreiben nicht still,
            sondern ist ein Konfigurationsfehler beim record_call.
    """

    audit_dir: Path | None = None
    _policies: dict[str, TaskPrivacyPolicy] = field(default_factory=dict, repr=False)

    def register_policy(self, policy: TaskPrivacyPolicy) -> None:
        """Registriert oder ersetzt die Policy einer Aufgabe.

        Args:
            policy: zu registrierende Aufgaben-Policy.
        """
        self._policies[policy.task] = policy

    def has_policy(self, task: str) -> bool:
        """True, wenn fuer die Aufgabe bereits eine Policy registriert ist.

        Gate-Teilnehmer (Gateway, Presenter) fragen das ab, bevor sie ihre
        Standard-Policy eintragen. Wuerde eine bestehende Registrierung
        ueberschrieben, ginge die freigegebene `enabled`-Einstellung verloren,
        weil diese in der Policy selbst steht.

        Args:
            task: Aufgabenname.

        Returns:
            True bei bereits registrierter Policy.
        """
        return task in self._policies

    def set_feature_enabled(self, task: str, enabled: bool) -> None:
        """Schaltet eine LLM-Funktion im Profil ein oder aus.

        Args:
            task: Aufgabenname.

        Raises:
            PrivacyGateError: Aufgabe ist nicht registriert.
        """
        policy = self._policies.get(task)
        if policy is None:
            raise PrivacyGateError(
                "LLM-Funktion ist nicht konfiguriert", details=task
            )
        self._policies[task] = TaskPrivacyPolicy(
            task=policy.task,
            allowed_fields=policy.allowed_fields,
            enabled=enabled,
            preview_required=policy.preview_required,
        )

    def is_enabled(self, task: str) -> bool:
        """True, wenn die Aufgabe registriert und aktiviert ist."""
        policy = self._policies.get(task)
        return policy is not None and policy.enabled

    def prepare(
        self, task: str, fields: Mapping[str, Any]
    ) -> PreparedPrivacyRequest:
        """Filtert Felder streng und erzeugt die Sende-Vorschau.

        Args:
            task: Aufgabenname.
            fields: vorgesehene Felder der Anfrage.

        Returns:
            PreparedPrivacyRequest mit nur erlaubten Feldern und Vorschau.

        Raises:
            PrivacyGateError: Funktion aus, Aufgabe unbekannt, Feld
                grundsaetzlich verboten oder nicht auf der Allow-Liste.
        """
        policy = self._policies.get(task)
        if policy is None:
            raise PrivacyGateError(
                "keine Datenschutz-Policy fuer Aufgabe registriert", details=task
            )
        if not policy.enabled:
            raise PrivacyGateError(
                "LLM-Funktion ist standardmaessig aus und muss im Profil "
                "aktiviert werden",
                details=task,
            )
        forbidden = sorted(
            name for name in fields if _normalize(name) in ALWAYS_FORBIDDEN_FIELDS
        )
        if forbidden:
            raise PrivacyGateError(
                "Feld geht grundsaetzlich nie an das LLM",
                details=", ".join(forbidden),
            )
        not_allowed = sorted(
            name for name in fields if _normalize(name) not in policy.allowed_fields
        )
        if not_allowed:
            raise PrivacyGateError(
                "Feld nicht auf der Allow-Liste der Aufgabe",
                details=", ".join(not_allowed),
            )
        preview_lines = "\n".join(
            f"- {name}: {_preview_value(fields[name])}"
            for name in sorted(fields)
        )
        preview = f"Das wird gesendet ({task}):\n{preview_lines or '- keine Felder'}"
        return PreparedPrivacyRequest(
            task=task,
            fields=dict(fields),
            preview=preview,
            preview_required=policy.preview_required,
        )

    def record_call(
        self,
        prepared: PreparedPrivacyRequest,
        model: str,
        tokens: int = 0,
        cost_note: str = "unbekannt",
    ) -> Path:
        """Schreibt den Audit-Nachweis einer freigegebenen Sendung.

        Args:
            prepared: zuvor preparete Sendung.
            model: Modellname des Providers.
            tokens: Tokenzahl der Sendung (0 wenn unbekannt).
            cost_note: Kostenklasse ohne Preisangabe.

        Returns:
            Pfad der Audit-Datei.

        Raises:
            PrivacyGateError: Kein Audit-Verzeichnis konfiguriert oder
                Schreiben fehlgeschlagen.
        """
        if self.audit_dir is None:
            raise PrivacyGateError(
                "Audit-Verzeichnis nicht konfiguriert; Sendung wurde nicht "
                "protokolliert"
            )
        entry = AuditEntry(
            timestamp=datetime.now(timezone.utc).isoformat(),
            task=prepared.task,
            model=model,
            tokens=max(0, tokens),
            cost_note=cost_note,
            content=json.dumps(prepared.fields, ensure_ascii=False, sort_keys=True,
                               default=str),
        )
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        path = self.audit_dir / AUDIT_FILENAME
        line = json.dumps(asdict(entry), ensure_ascii=False, sort_keys=True)
        try:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError as exc:
            raise PrivacyGateError(
                "Audit-Log konnte nicht geschrieben werden", details=str(exc)
            ) from exc
        return path

    def read_audit(self, limit: int = 50) -> tuple[AuditEntry, ...]:
        """Liest die letzten Audit-Eintraege fuer die UI-Anzeige.

        Args:
            limit: maximal zurueckzugebende, neueste Eintraege.

        Returns:
            Tuple von AuditEntry, neueste zuerst; leer ohne Audit-Datei.

        Raises:
            PrivacyGateError: Audit-Datei unlesbar oder Zeile beschaedigt.
        """
        if self.audit_dir is None:
            return ()
        path = self.audit_dir / AUDIT_FILENAME
        if not path.exists():
            return ()
        entries: list[AuditEntry] = []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise PrivacyGateError(
                "Audit-Log konnte nicht gelesen werden", details=str(exc)
            ) from exc
        for line in lines:
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
                entries.append(
                    AuditEntry(
                        timestamp=str(raw["timestamp"]),
                        task=str(raw["task"]),
                        model=str(raw["model"]),
                        tokens=int(raw["tokens"]),
                        cost_note=str(raw["cost_note"]),
                        content=str(raw["content"]),
                    )
                )
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                raise PrivacyGateError(
                    "Audit-Log enthaelt eine beschaedigte Zeile",
                    details=line[:80],
                ) from exc
        return tuple(reversed(entries[-limit:]))


def _normalize(field_name: str) -> str:
    """Normalisiert einen Feldnamen fuer die Allow/Block-Pruefung.

    Args:
        field_name: Feldname aus der Anfrage.

    Returns:
        kleingeschriebener Name mit Unterstrichen statt Bindestrichen.
    """
    return field_name.strip().lower().replace("-", "_")


def _preview_value(value: Any) -> str:
    """Kiurzt einen Feldwert fuer die Vorschau auf eine Zeile.

    Args:
        value: beliebiger Feldwert.

    Returns:
        einzeilige Darstellung mit hoechstens 120 Zeichen.
    """
    text = " ".join(str(value).split())
    return text if len(text) <= 120 else text[:117] + "..."
