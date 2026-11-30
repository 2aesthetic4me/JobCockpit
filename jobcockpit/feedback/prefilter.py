"""Lokaler Vorfilter: nur Mails zu bekannten Bewerbungen werden genauer
angesehen (Phase 3, Abschnitt 5).

Der Vorfilter laeuft ausschliesslich lokal. Alles, was hier nicht einen Bezug
zu einer bekannten Bewerbung erkennt, verlaesst den Rechner nie: die Mail wird
nicht gespeichert und nicht an das Datenschutz-Gate oder einen LLM-Provider
gegeben. Als Signale dienen Absenderdomain, Firmenname (vollstaendig oder als
inhaltliches Einzelwort), Stellentitel und Betreffmuster; die Begruendung
jedes Treffers wird mitgespeichert.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from jobcockpit.feedback.models import MailMatch, RawMail
from jobcockpit.matching.profile_filter import contains_term, normalize_text

#: Rechtsform-Zusaetze, die bei der Domainbildung entfernt werden.
_LEGAL_SUFFIXES: tuple[str, ...] = (
    "gmbh",
    "co",
    "kg",
    "ag",
    "se",
    "e g",
    "ohg",
    "ug",
    "e v",
    "inc",
    "llc",
    "s a r l",
)

#: Betreffworter, die auf eine Rueckmeldung zu einer Bewerbung hindeuten.
_SUBJECT_CUES: tuple[str, ...] = (
    "bewerbung",
    "vorstellungsgespraech",
    "interview",
    "absage",
    "zusage",
    "angebot",
    "einstellungstest",
    "assessment",
    "termin",
    "bewerbungsunterlagen",
    "ihre bewerbung",
    "application",
    "interviewtermin",
)

#: Minimale Laenge eines Firmen-Schluesselworts fuer den Domainvergleich.
_MIN_DOMAIN_KEY_CHARS = 4


@dataclass(frozen=True)
class KnownApplication:
    """Dafuer noetige Sicht auf eine bestehende Bewerbung.

    Attribute:
        application_id: ID der Bewerbung.
        title: Stellentitel.
        company_name: Name der Firma.
        status_code: aktueller Statuscode.
        applied_at: Bewerbungsdatum als ISO-Text oder leer.
    """

    application_id: int
    title: str
    company_name: str
    status_code: str = ""
    applied_at: str = ""


def company_domain_key(company_name: str) -> str:
    """Bildet den Schluesselwort-Kern eines Firmennamens.

    Args:
        company_name: Firmenname, z. B. 'Acme Industries GmbH'.

    Returns:
        normalisiertes Kernwort ohne Rechtsformzusaetze und ohne
        Leerzeichen, z. B. 'acmeindustries'; leer, wenn nichts uebrig bleibt.
    """
    text = normalize_text(company_name)
    for suffix in _LEGAL_SUFFIXES:
        text = text.replace(f" {suffix} ", " ")
        text = text.replace(f" {suffix}", "")
        text = text.replace(f"{suffix} ", "")
    key = "".join(part for part in text.split() if part)
    return key


def company_search_terms(company_name: str) -> tuple[str, ...]:
    """Liefert die Suchbegriffe, mit denen ein Firmenname wiederzufinden ist.

    Args:
        company_name: Firmenname, z. B. 'Acme Industries GmbH'.

    Returns:
        Tuple aus vollstaendigem Namen und den inhaltlichen Einzelwoertern
        ohne Rechtsformzusaetze; Kurzformen unter 4 Zeichen entfallen.
    """
    full = company_name.strip()
    terms = [full] if full else []
    for word in normalize_text(company_name).split():
        if word in _LEGAL_SUFFIXES or len(word) < 4:
            continue
        if word not in terms:
            terms.append(word)
    return tuple(terms)


def _domain_matches(mail: RawMail, company_name: str) -> bool:
    """Prueft, ob die Absenderdomain zum Firmennamen passt.

    Args:
        mail: abgerufene Mail.
        company_name: Firmenname der Bewerbung.

    Returns:
        True, wenn das Firmen-Kernwort in der Absenderdomain vorkommt.
    """
    domain = normalize_text(mail.sender_domain).replace(".", "").replace("-", "")
    key = company_domain_key(company_name)
    if len(key) < _MIN_DOMAIN_KEY_CHARS or not domain:
        return False
    return key in domain


def subject_has_feedback_cue(mail: RawMail) -> bool:
    """True, wenn der Betreff ein uebliches Rueckmeldungsmuster enthaelt.

    Args:
        mail: abgerufene Mail.

    Returns:
        True bei einem bekannten Betreffsignal; das Signal allein reicht
        nicht fuer eine Zuordnung, es unterstuetzt nur die Suche.
    """
    subject = normalize_text(mail.subject)
    return any(cue in subject for cue in _SUBJECT_CUES)


def prefilter_mail(
    mail: RawMail, known: Sequence[KnownApplication]
) -> MailMatch | None:
    """Prueft eine Mail gegen den lokalen Bestand bekannter Bewerbungen.

    Die Reihenfolge der Signale ist Absenderdomain, Firmenname im Text,
    Stellentitel im Text. Der erste Treffer zaehlt; seine Begruendung wird
    persistiert, damit der Nutzer die Zuordnung nachvollziehen kann.

    Args:
        mail: abgerufene Mail (untrusted content).
        known: bekannte Bewerbungen mit Firma und Titel.

    Returns:
        MailMatch mit Begruendung oder None, wenn kein Bezug erkennbar ist.
    """
    haystack = f"{mail.subject}\n{mail.body_text}"
    for app in known:
        if app.company_name and _domain_matches(mail, app.company_name):
            return MailMatch(
                application_id=app.application_id,
                reason=f"Absenderdomain passt zu '{app.company_name}'",
            )
    for app in known:
        term = _first_company_term(haystack, app.company_name)
        if term is not None:
            return MailMatch(
                application_id=app.application_id,
                reason=f"Firmenname '{term}' in Betreff oder Text "
                f"(Bewerbung '{app.title}')",
            )
    for app in known:
        if app.title and contains_term(haystack, app.title):
            return MailMatch(
                application_id=app.application_id,
                reason=f"Stellentitel '{app.title}' in Betreff oder Text",
            )
    return None


def _first_company_term(haystack: str, company_name: str) -> str | None:
    """Findet den ersten Firmen-Suchbegriff, der im Text als Wort vorkommt.

    Args:
        haystack: Betreff plus Rohtext der Mail.
        company_name: Firmenname der Bewerbung.

    Returns:
        Der getroffene Suchbegriff oder None, wenn keiner im Text steht.
    """
    for term in company_search_terms(company_name):
        if contains_term(haystack, term):
            return term
    return None
