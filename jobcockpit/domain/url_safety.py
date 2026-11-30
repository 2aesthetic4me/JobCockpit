"""Sichere Pruefung von Job-URLs (T28).

Stellenanzeigen kommen aus nicht vertrauenswuerdigen Quellen (Excel-Import,
Webseiten, manuelle Eingabe). Eine reine Teilstringpruefung wie
``"http://" in text`` laesst gefaehrliche Konstrukte wie
``file:///C:/Windows/...?http://x`` oder ``javascript:...`` durch, die das UI
spaeter an ``webbrowser.open`` uebergibt. Dieses Modul prueft stattdessen
mit ``urllib.parse`` Schema, Host und Steuerzeichen.
"""
from __future__ import annotations

from urllib.parse import urlparse

#: Erlaubte Schemata fuer Anzeigen-URLs, die im Browser geoeffnet werden.
SAFE_URL_SCHEMES: frozenset[str] = frozenset({"http", "https"})


def is_safe_http_url(text: str) -> bool:
    """Prueft, ob ``text`` eine im Browser oeffnbare http/https-URL ist.

    Die Pruefung ist konservativ: fuehrende/abschliessende Leerraumzeichen
    werden toleriert (Excel-Zellen), danach darf die URL weder innere
    Leerraum- noch Steuerzeichen enthalten, sie muss ein http/https-Schema
    und einen Host besitzen. Damit scheitern ``file:``, ``javascript:``,
    ``data:``-URLs, eingebettete Newlines und Text wie "siehe https://…".

    Args:
        text: Zu pruefender Text (mutmassliche URL).

    Returns:
        True nur fuer wohlgeformte http/https-URLs mit Host; sonst False.
    """
    candidate = text.strip()
    if not candidate:
        return False
    for character in candidate:
        # Steuerzeichen (einschliesslich \n, \t) und alle Leerzeichen nach
        # dem Strippen sind tabu: sie ermoeglichen Einschleusung zweiter
        # Adressen oder Header und machen die URL mehrdeutig.
        if character.isspace() or ord(character) < 0x20 or ord(character) == 0x7F:
            return False
    parsed = urlparse(candidate)
    if parsed.scheme not in SAFE_URL_SCHEMES:
        return False
    if not parsed.netloc or not parsed.hostname:
        return False
    return True


def can_open_job_url(url: str | None) -> bool:
    """Entscheidet, ob das UI eine Job-URL im Browser oeffnen darf (T44).

    Das UI fragt diese Funktion, bevor es einen "Job oeffnen"-Knopf aktiviert.
    Sie ist bewusst die einzige Entscheidungsstelle, damit ein Knopf nie
    klickbar ist und beim Klick trotzdem nichts passiert.

    Args:
        url: hinterlegte Anzeige-URL oder None, wenn keine gespeichert ist.

    Returns:
        True nur fuer oeffnbare http/https-URLs; fuer None, leeren Text,
        ``file:``, ``javascript:`` und alles andere False.
    """
    if not url:
        return False
    return is_safe_http_url(url)
