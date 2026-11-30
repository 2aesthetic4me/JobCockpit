"""Lokale Bewerbungsordner mit Evidence Ledger (I04) und Dokumenterzeugung (T11).

Oeffentliche Typen des Pakets. Ordnererzeugung ist atomar und kollisionsfrei;
bestehende (manuell bearbeitete) Dateien werden nie still ueberschrieben.
Die Dokumenterzeugung rendert Anschreiben und Lebenslauf nur aus dem
Master-JSON mit strenger Schema- und Belegpflichtpruefung.
"""
from jobcockpit.application_pack.cover_letter import (
    CoverLetterDraft,
    CoverParagraph,
    parse_cover_letter_payload,
)
from jobcockpit.application_pack.cv_selection import (
    CvLanguage,
    CvSelection,
    build_cv_payload,
    default_selection,
    parse_cv_selection,
)
from jobcockpit.application_pack.documents import (
    ApplicationDocumentsResult,
    copy_certificates,
    generate_application_documents,
)
from jobcockpit.application_pack.evidence import (
    EvidenceEntry,
    EvidenceLedger,
    EvidenceSourceKind,
)
from jobcockpit.application_pack.evidence_rules import verify_cover_letter
from jobcockpit.application_pack.exceptions import (
    ApplicationPackError,
    ClaimVerificationError,
    CoverLetterSchemaError,
    CvSelectionError,
    EvidenceError,
    PackWriteError,
    RendererError,
)
from jobcockpit.application_pack.master_profile import (
    CvMasterProfile,
    load_master_profile,
    parse_master_profile,
)
from jobcockpit.application_pack.renderer import render_pdf
from jobcockpit.application_pack.service import (
    ApplicationPackResult,
    ApplicationPackService,
)

__all__ = [
    "ApplicationDocumentsResult",
    "ApplicationPackError",
    "ApplicationPackResult",
    "ApplicationPackService",
    "ClaimVerificationError",
    "CoverLetterDraft",
    "CoverLetterSchemaError",
    "CoverParagraph",
    "CvLanguage",
    "CvMasterProfile",
    "CvSelection",
    "CvSelectionError",
    "EvidenceEntry",
    "EvidenceError",
    "EvidenceLedger",
    "EvidenceSourceKind",
    "PackWriteError",
    "RendererError",
    "build_cv_payload",
    "copy_certificates",
    "default_selection",
    "generate_application_documents",
    "load_master_profile",
    "parse_cover_letter_payload",
    "parse_cv_selection",
    "parse_master_profile",
    "render_pdf",
    "verify_cover_letter",
]
