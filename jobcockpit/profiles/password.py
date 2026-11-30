"""Passwort-Hashing und Staerkepruefung fuer Bewerbungsprofile (T09).

Es wird ausschliesslich die Standardbibliothek verwendet
(``hashlib.scrypt`` oder ``hashlib.pbkdf2_hmac`` mit HMAC-SHA256,
``secrets`` fuer Zufallssalze, ``hmac.compare_digest`` fuer den
zeitunabhaengigen Vergleich). Das Klartextpasswort wird niemals
gespeichert, zurueckgegeben oder in Fehlermeldungen uebernommen.

PBKDF2 verlangt mindestens ``PBKDF2_MIN_ITERATIONS`` Iterationen
(600000, tasks/PHASE3.md Abschnitt 1). Fuer scrypt sind die Parameter
``n`` (Potenz von 2), ``r`` und ``p`` im Datensatz gespeichert, damit
spaetere Anpassungen bestehende Hashes weiter pruefbar lassen. Beim Aufruf
von ``hashlib.scrypt`` wird ``maxmem`` immer explizit mitgegeben: OpenSSLs
eigenes 32-MiB-Limit wuerde die Produktions-Defaults (n=32768, r=8) sonst mit
einem rohen ``ValueError`` ablehnen.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

from jobcockpit.profiles.exceptions import ProfileValidationError

#: Mindestlaenge eines Profilpassworts (tasks/PHASE3.md: ab 10 Zeichen).
MIN_PASSWORD_LENGTH: Final[int] = 10

#: Erlaubte Schluesselableitungsfunktionen.
KDF_SCRYPT: Final[str] = "scrypt"
KDF_PBKDF2_SHA256: Final[str] = "pbkdf2_sha256"
SUPPORTED_KDFS: Final[frozenset[str]] = frozenset({KDF_SCRYPT, KDF_PBKDF2_SHA256})

#: PBKDF2-Defaults; Iterationen muessen >= PBKDF2_MIN_ITERATIONS sein.
PBKDF2_MIN_ITERATIONS: Final[int] = 600_000
PBKDF2_DEFAULT_ITERATIONS: Final[int] = 600_000

#: scrypt-Defaults (n als Potenz von 2, Arbeitsspeicher 128 * n * r Bytes).
SCRYPT_DEFAULT_N: Final[int] = 32_768
SCRYPT_MIN_N: Final[int] = 4_096
SCRYPT_DEFAULT_R: Final[int] = 8
SCRYPT_DEFAULT_P: Final[int] = 1

#: Obergrenze des von scrypt beanspruchten Arbeitsspeichers in Bytes. Ohne
#: diese Grenze lehnt OpenSSL Parameter oberhalb seines internen 32-MiB-Limits
#: mit einem rohen ``ValueError`` ab; die Grenze macht den Fall pruefbar.
SCRYPT_MAX_MEMORY_BYTES: Final[int] = 64 * 1024 * 1024

#: Puffer fuer die ``maxmem``-Angabe an OpenSSL, damit die knapp bemessene
#: Nenngroesse (128 * n * r * p) nicht am Bibliothekslimit scheitert.
SCRYPT_MAXMEM_HEADROOM_BYTES: Final[int] = 1024 * 1024

#: Salt- und Hashlaenge in Bytes (fuer beide KDFs gleich).
SALT_BYTES: Final[int] = 16
HASH_BYTES: Final[int] = 32


@dataclass(frozen=True)
class PasswordRecord:
    """Speicherbarer Passwortnachweis ohne jedes Klartextpasswort.

    Args:
        kdf: Name der Schluesselableitung (``scrypt`` oder
            ``pbkdf2_sha256``).
        salt_hex: Hex-codiertes Zufallssalt dieses Profils.
        hash_hex: Hex-codierter abgeleiteter Schluessel (der Hash).
        params: KDF-Parameter (z. B. ``iterations`` oder ``n``/``r``/``p``),
            wie im Datensatz gespeichert.
    """

    kdf: str
    salt_hex: str
    hash_hex: str
    params: Mapping[str, int] = field(default_factory=dict)


def password_strength_problems(password: str) -> list[str]:
    """Prueft die Passwortstaerke und nennt alle Probleme.

    Args:
        password: Das zu pruefende Klartextpasswort (wird nicht gespeichert).

    Returns:
        Liste verstaendlicher Mangeltexte; leer, wenn das Passwort
        mindestens ``MIN_PASSWORD_LENGTH`` Zeichen hat.
    """
    problems: list[str] = []
    if len(password) < MIN_PASSWORD_LENGTH:
        problems.append(
            f"Das Passwort muss mindestens {MIN_PASSWORD_LENGTH} Zeichen haben."
        )
    return problems


def validate_password(password: str) -> None:
    """Wirft bei zu schwachem Passwort einen Profilevalidierungsfehler.

    Args:
        password: Das zu pruefende Klartextpasswort.

    Raises:
        ProfileValidationError: Wenn eine Staerkepruefung fehlschlaegt;
            die Meldung enthaelt niemals das Passwort selbst.
    """
    problems = password_strength_problems(password)
    if problems:
        raise ProfileValidationError(" ".join(problems))


def scrypt_memory_bytes(scrypt_n: int, scrypt_r: int, scrypt_p: int) -> int:
    """Arbeitsspeicher, den scrypt mit diesen Parametern beansprucht.

    Args:
        scrypt_n: scrypt-Kostenparameter (Potenz von 2).
        scrypt_r: scrypt-Blockgroessenparameter.
        scrypt_p: scrypt-Parallelitaetsparameter.

    Returns:
        Benoetigte Bytes nach der scrypt-Formel ``128 * n * r * p``.
    """
    return 128 * scrypt_n * scrypt_r * scrypt_p


def _validate_kdf_params(
    kdf: str, iterations: int, scrypt_n: int, scrypt_r: int, scrypt_p: int
) -> None:
    """Prueft die KDF-Parameter gegen die Sicherheitsuntergrenzen.

    Args:
        kdf: Name der Schluesselableitung.
        iterations: PBKDF2-Iterationen (nur fuer pbkdf2_sha256 relevant).
        scrypt_n: scrypt-Kostenparameter (Potenz von 2).
        scrypt_r: scrypt-Blockgroessenparameter.
        scrypt_p: scrypt-Parallelitaetsparameter.

    Raises:
        ProfileValidationError: Bei unbekannter KDF, Parameter unter
            der Untergrenze (z. B. PBKDF2 mit weniger als 600000 Iterationen)
            oder scrypt-Parametern, die mehr als ``SCRYPT_MAX_MEMORY_BYTES``
            Arbeitsspeicher verlangen.
    """
    if kdf not in SUPPORTED_KDFS:
        raise ProfileValidationError(
            f"Unbekannte Schluesselableitung '{kdf}'. Erlaubt sind: "
            + ", ".join(sorted(SUPPORTED_KDFS))
            + "."
        )
    if kdf == KDF_PBKDF2_SHA256 and iterations < PBKDF2_MIN_ITERATIONS:
        raise ProfileValidationError(
            f"PBKDF2 erfordert mindestens {PBKDF2_MIN_ITERATIONS} Iterationen."
        )
    if kdf == KDF_SCRYPT:
        if scrypt_n < SCRYPT_MIN_N or (scrypt_n & (scrypt_n - 1)) != 0:
            raise ProfileValidationError(
                f"scrypt erfordert n als Potenz von 2 ab {SCRYPT_MIN_N}."
            )
        if scrypt_r < 1 or scrypt_p < 1:
            raise ProfileValidationError(
                "scrypt erfordert r und p als ganze Zahlen ab 1."
            )
        memory = scrypt_memory_bytes(scrypt_n, scrypt_r, scrypt_p)
        if memory > SCRYPT_MAX_MEMORY_BYTES:
            raise ProfileValidationError(
                "Die scrypt-Parameter waeren zu speicherhungrig: "
                f"{memory // (1024 * 1024)} MB noetig, erlaubt bis "
                f"{SCRYPT_MAX_MEMORY_BYTES // (1024 * 1024)} MB. "
                "Bitte n oder r kleiner waehlen."
            )


def _derive(
    password: str, salt: bytes, kdf: str, params: Mapping[str, int]
) -> bytes:
    """Leitet aus Passwort, Salt und gespeicherten Parametern den Hash ab.

    Args:
        password: Klartextpasswort (wird nicht gespeichert).
        salt: Salt-Bytes aus dem Datensatz.
        kdf: Name der Schluesselableitung.
        params: Gespeicherte KDF-Parameter.

    Returns:
        Der abgeleitete Schluessel als Bytes.

    Raises:
        ProfileValidationError: Bei unbekannter KDF, fehlenden oder
            unzulassigen Parametern oder wenn der Rechner den Hash nicht
            berechnen kann; das Passwort wird nicht Teil der Meldung.
    """
    if kdf == KDF_SCRYPT:
        try:
            n = int(params["n"])
            r = int(params["r"])
            p = int(params["p"])
        except KeyError as exc:
            raise ProfileValidationError(
                f"scrypt-Parameter fehlt im Datensatz: {exc.args[0]!r}."
            ) from exc
        _validate_kdf_params(kdf, 0, n, r, p)
        try:
            # OpenSSLs eigenes Limit (32 MiB) liegt genau auf der Nenngroesse
            # der Produktions-Defaults, deshalb wird maxmem explizit gesetzt.
            return hashlib.scrypt(
                password.encode("utf-8"),
                salt=salt,
                n=n,
                r=r,
                p=p,
                dklen=HASH_BYTES,
                maxmem=scrypt_memory_bytes(n, r, p) + SCRYPT_MAXMEM_HEADROOM_BYTES,
            )
        except (ValueError, MemoryError) as exc:
            raise ProfileValidationError(
                "Der Passwort-Hash konnte nicht berechnet werden: der Rechner "
                "hat zu wenig freien Arbeitsspeicher fuer die gewaehlten "
                "scrypt-Parameter. Bitte erneut versuchen oder ein kleineres "
                "n verwenden."
            ) from exc
    if kdf == KDF_PBKDF2_SHA256:
        try:
            iterations = int(params["iterations"])
        except KeyError as exc:
            raise ProfileValidationError(
                "PBKDF2-Parameter 'iterations' fehlt im Datensatz."
            ) from exc
        _validate_kdf_params(kdf, iterations, 0, 0, 0)
        return hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, iterations, dklen=HASH_BYTES
        )
    raise ProfileValidationError(f"Unbekannte Schluesselableitung '{kdf}'.")


def hash_password(
    password: str,
    *,
    kdf: str = KDF_SCRYPT,
    iterations: int = PBKDF2_DEFAULT_ITERATIONS,
    scrypt_n: int = SCRYPT_DEFAULT_N,
    scrypt_r: int = SCRYPT_DEFAULT_R,
    scrypt_p: int = SCRYPT_DEFAULT_P,
) -> PasswordRecord:
    """Erzeugt mit frischem Zufallssalt einen Passwortnachweis.

    Args:
        password: Das Klartextpasswort; es wird nicht gespeichert.
        kdf: ``scrypt`` (Standard) oder ``pbkdf2_sha256``.
        iterations: PBKDF2-Iterationen; mindestens 600000.
        scrypt_n: scrypt-Kostenparameter; Potenz von 2 ab ``SCRYPT_MIN_N``.
        scrypt_r: scrypt-Blockgroessenparameter.
        scrypt_p: scrypt-Parallelitaetsparameter.

    Returns:
        Ein ``PasswordRecord`` mit Salt, Hash und Parametern.

    Raises:
        ProfileValidationError: Wenn das Passwort zu schwach ist oder
            KDF-Parameter unter den Sicherheitsgrenzen liegen.
    """
    validate_password(password)
    _validate_kdf_params(kdf, iterations, scrypt_n, scrypt_r, scrypt_p)
    salt = secrets.token_bytes(SALT_BYTES)
    if kdf == KDF_SCRYPT:
        params: dict[str, int] = {"n": scrypt_n, "r": scrypt_r, "p": scrypt_p}
    else:
        params = {"iterations": iterations}
    digest = _derive(password, salt, kdf, params)
    return PasswordRecord(
        kdf=kdf,
        salt_hex=salt.hex(),
        hash_hex=digest.hex(),
        params=params,
    )


def verify_password(password: str, record: PasswordRecord) -> bool:
    """Vergleicht ein Passwort zeitunabhaengig mit einem gespeicherten Hash.

    Args:
        password: Das zu pruefende Klartextpasswort.
        record: Der im Datensatz gespeicherte Passwortnachweis.

    Returns:
        True bei Uebereinstimmung, sonst False.

    Raises:
        ProfileValidationError: Wenn der Datensatz eine unbekannte KDF oder
            ungueltige Parameter enthaelt (angegriffene Registerdatei).
    """
    try:
        salt = bytes.fromhex(record.salt_hex)
        expected = bytes.fromhex(record.hash_hex)
    except ValueError as exc:
        raise ProfileValidationError(
            "Gespeicherter Passwortnachweis ist beschaedigt (kein Hex-Wert)."
        ) from exc
    if len(salt) != SALT_BYTES or len(expected) != HASH_BYTES:
        raise ProfileValidationError(
            "Gespeicherter Passwortnachweis hat eine unerwartete Laenge."
        )
    derived = _derive(password, salt, record.kdf, record.params)
    return hmac.compare_digest(derived, expected)
