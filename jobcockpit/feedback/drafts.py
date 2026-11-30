"""Antwortentwuerfe fuer Rueckmeldungen (Phase 3, Abschnitt 5).

Diese Funktion ist eine **optionale Zusatzfunktion** und standardmaessig aus:
Sie legt einen Entwurf im Postfach ab (`gmail.compose`), versendet aber
niemals etwas. Es gibt in diesem Modul keine Sende-Funktion, und der
Postfach-Gateway bietet nur `create_draft` an.

Der Entwurfstext entsteht deterministisch aus lokalen Vorlagen. Es werden
keine Kandidatenaussagen erfunden: Namen und Zusagen uebernimmt nur, was der
Nutzer dem Composer ausdruecklich mitgibt.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from jobcockpit.feedback.exceptions import MailAccessError
from jobcockpit.feedback.models import MailCategory, MailFeedbackRecord

#: Vorlagentext je Kategorie; bewusst kurz und ohne erfundene Zusagen.
_DRAFT_TEMPLATES: dict[str, str] = {
    MailCategory.EINGANGSBESTAETIGUNG.value: (
        "vielen Dank fuer die Bestaetigung. Falls Sie weitere Unterlagen "
        "benoetigen, reiche ich diese gerne nach."
    ),
    MailCategory.ABSAGE.value: (
        "vielen Dank fuer Ihre Rueckmeldung. Ich bitte hoeflich um eine "
        "kurze Rueckmeldung, falls eine spaetere Bewerbung moeglich ist."
    ),
    MailCategory.EINLADUNG.value: (
        "vielen Dank fuer die Einladung. Den vorgeschlagenen Termin nehme "
        "ich gerne wahr; bitte bestaetigen Sie mir die Uhrzeit."
    ),
    MailCategory.TERMINVORSCHLAG.value: (
        "vielen Dank fuer die Terminvorschlaege. Einen der vorgeschlagenen "
        "Termine kann ich wahrnehmen; bitte bestaetigen Sie den Termin."
    ),
    MailCategory.RUECKFRAGE.value: (
        "vielen Dank fuer Ihre Frage. Ich kläre die angefragten Punkte und "
        "melde mich zuegig mit den benoetigten Angaben."
    ),
    MailCategory.ANGEBOT.value: (
        "vielen Dank fuer das Angebot. Ich moechte mich die Unterlagen in "
        "Ruhe ansehen und melde mich mit meiner Rueckmeldung."
    ),
    MailCategory.SONSTIGES.value: (
        "vielen Dank fuer Ihre Nachricht. Ich melde mich zeitnah bei Ihnen."
    ),
}

#: Betreffpraefix eines Antwortentwurfs.
DRAFT_SUBJECT_PREFIX = "Re: "


@dataclass(frozen=True)
class DraftText:
    """Ein lokaler Antwortentwurf vor dem Ablegen im Postfach.

    Attribute:
        subject: Betreff des Entwurfs inkl. 'Re:'.
        body: Rumpftext in Klartext.
        in_reply_to: Message-ID der Bezugsmail.
        thread_id: Thread der Bezugsmail.
    """

    subject: str
    body: str
    in_reply_to: str
    thread_id: str


class DraftGatewayProtocol(Protocol):
    """Grenze zu einem Postfach, das Entwuerfe anlegen kann (kein Versand)."""

    @property
    def compose_enabled(self) -> bool:
        """True, wenn der Nutzer die Entwurf-Freigabe erteilt hat."""
        ...

    def create_draft(
        self,
        subject: str,
        body: str,
        thread_id: str = "",
        in_reply_to: str = "",
    ) -> str:
        """Legt einen Entwurf ab und liefert dessen ID; versendet nichts.

        Args:
            subject: Betreff des Entwurfs.
            body: Rumpftext in Klartext.
            thread_id: optionaler Gmail-Thread des Entwurfs.
            in_reply_to: optionale Referenz-Message-ID.

        Returns:
            ID des angelegten Entwurfs.

        Raises:
            MailAccessError: Freigabe fehlt oder API-Fehler.
        """
        ...


class FakeDraftGateway:
    """Deterministischer Entwurf-Zugang fuer Tests (ohne jedes Netz).

    Attribute (oeffentlich):
        drafts: abgelegte Entwuerfe als Tuple `(subject, body, thread_id,
            in_reply_to)`.
    """

    def __init__(self, compose_enabled: bool = True) -> None:
        """Initialisiert das Fake-Postfach.

        Args:
            compose_enabled: nachgestellte Entwurf-Freigabe.
        """
        self._compose_enabled = bool(compose_enabled)
        self.drafts: list[tuple[str, str, str, str]] = []

    @property
    def compose_enabled(self) -> bool:
        """True, wenn Entwuerfe im Fake-Postfach erlaubt sind."""
        return self._compose_enabled

    def create_draft(
        self,
        subject: str,
        body: str,
        thread_id: str = "",
        in_reply_to: str = "",
    ) -> str:
        """Speichert den Entwurf in der Liste und liefert eine Fake-ID.

        Args:
            subject: Betreff des Entwurfs.
            body: Rumpftext in Klartext.
            thread_id: Thread des Entwurfs.
            in_reply_to: Referenz-Message-ID.

        Returns:
            Fake-Entwurf-ID wie 'draft-1'.

        Raises:
            MailAccessError: Freigabe fehlt.
        """
        if not self._compose_enabled:
            raise MailAccessError(
                "Antwortentwuerfe sind deaktiviert",
                details="gmail.compose ist nur nach ausdruecklicher Freigabe aktiv",
            )
        self.drafts.append((subject, body, thread_id, in_reply_to))
        return f"draft-{len(self.drafts)}"


def build_reply_draft(
    record: MailFeedbackRecord,
    company_name: str = "",
    contact_name: str = "",
    candidate_name: str = "",
) -> DraftText:
    """Erzeugt deterministisch den Text eines Antwortentwurfs.

    Args:
        record: Rueckmeldung, auf die geantwortet werden soll.
        company_name: Firmenname der Bewerbung (leer = keine Anredezeile).
        contact_name: Ansprechperson aus der Mail (leer = generische Anrede).
        candidate_name: Name des Nutzers fuer die Grussformel; leer laesst
            die Grussformel ohne Namen, damit nichts erfunden wird.

    Returns:
        Entwurfstext inkl. Betreff und Bezugsmail.
    """
    template = _DRAFT_TEMPLATES.get(record.category, _DRAFT_TEMPLATES["sonstiges"])
    salutation = (
        f"Sehr geehrte Frau/Herr {contact_name},"
        if contact_name
        else "Sehr geehrte Damen und Herren,"
    )
    closing_name = f" {candidate_name}" if candidate_name else ""
    body_lines = [
        salutation,
        "",
        template,
        "",
        f"Mit freundlichen Gruessen{closing_name}",
    ]
    subject = record.subject
    if not subject.lower().startswith("re:"):
        subject = DRAFT_SUBJECT_PREFIX + subject
    return DraftText(
        subject=subject,
        body="\n".join(body_lines),
        in_reply_to=record.message_id,
        thread_id=record.thread_id,
    )


class ReplyDraftComposer:
    """Legt lokale Entwuerfe im Postfach ab - niemals einen Versand.

    Der Composer prueft zuerst die ausdrueckliche Freigabe des Nutzers. Ohne
    Freigabe scheitert jeder Versuch mit einer klaren Meldung.
    """

    def __init__(self, gateway: DraftGatewayProtocol) -> None:
        """Initialisiert den Composer mit einem entwurfshaehigen Postfach.

        Args:
            gateway: Postfach-Gateway mit `create_draft`.
        """
        self._gateway = gateway

    @property
    def is_available(self) -> bool:
        """True, wenn der Nutzer die Entwurf-Freigabe erteilt hat."""
        return bool(self._gateway.compose_enabled)

    def compose(
        self,
        record: MailFeedbackRecord,
        company_name: str = "",
        contact_name: str = "",
        candidate_name: str = "",
    ) -> str:
        """Legt den Entwurf an und liefert die Entwurfs-ID.

        Args:
            record: Rueckmeldung auf die geantwortet werden soll.
            company_name: Firmenname der Bewerbung.
            contact_name: Ansprechperson aus der Mail.
            candidate_name: Name des Nutzers; leer ohne Namenszeile.

        Returns:
            ID des angelegten Entwurfs.

        Raises:
            MailAccessError: Freigabe fehlt oder Ablegen schlug fehl.
        """
        if not self.is_available:
            raise MailAccessError(
                "Antwortentwuerfe sind deaktiviert",
                details="gmail.compose ist nur nach ausdruecklicher Freigabe aktiv",
            )
        draft = build_reply_draft(
            record,
            company_name=company_name,
            contact_name=contact_name,
            candidate_name=candidate_name,
        )
        return self._gateway.create_draft(
            subject=draft.subject,
            body=draft.body,
            thread_id=draft.thread_id,
            in_reply_to=draft.in_reply_to,
        )
