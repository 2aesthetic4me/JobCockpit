"""Oeffentliche Grenze der Rueckmeldungs-Pipeline (Phase 3, T13).

Das Paket liest Rueckmeldungen aus einem Postfach, ordnet sie lokal bekannten
Bewerbungen zu, klassifiziert sie hinter dem Datenschutz-Gate und legt sie als
Vorschlaege ab. Nichts davon versendet Mails oder aendert einen Status ohne
ausdrueckliche Bestaetigung.
"""
from jobcockpit.feedback.classification import (
    MAIL_CLASSIFICATION_POLICY,
    MAIL_CLASSIFICATION_TASK,
    MailClassificationGateway,
    MailClassificationRequest,
    classify_locally,
    parse_classification_payload,
)
from jobcockpit.feedback.drafts import (
    DraftText,
    FakeDraftGateway,
    ReplyDraftComposer,
    build_reply_draft,
)
from jobcockpit.feedback.exceptions import (
    FeedbackError,
    MailAccessError,
    MailClassificationError,
    SuggestionError,
)
from jobcockpit.feedback.excerpt import build_excerpt
from jobcockpit.feedback.gmail import (
    GMAIL_COMPOSE_SCOPE,
    GMAIL_READONLY_SCOPE,
    FakeMailGateway,
    GoogleGmailGateway,
    MailGatewayProtocol,
    build_since_query,
)
from jobcockpit.feedback.llm_provider import OpenAiMailClassifier
from jobcockpit.feedback.models import (
    CATEGORY_STATUS_CODE,
    ClassificationResult,
    FeedbackReport,
    FeedbackReportEntry,
    MailCategory,
    MailCheckResult,
    MailFeedbackRecord,
    MailSuggestion,
    RawMail,
    SuggestionStatus,
    TimelineItem,
)
from jobcockpit.feedback.prefilter import (
    KnownApplication,
    company_domain_key,
    prefilter_mail,
)
from jobcockpit.feedback.service import MailFeedbackService
from jobcockpit.feedback.store import (
    STATE_LAST_CHECK,
    STATE_LAST_SEARCH_AFTER,
    MailFeedbackStore,
)

__all__ = [
    "CATEGORY_STATUS_CODE",
    "ClassificationResult",
    "DraftText",
    "FakeDraftGateway",
    "FakeMailGateway",
    "FeedbackError",
    "FeedbackReport",
    "FeedbackReportEntry",
    "GMAIL_COMPOSE_SCOPE",
    "GMAIL_READONLY_SCOPE",
    "GoogleGmailGateway",
    "KnownApplication",
    "MAIL_CLASSIFICATION_POLICY",
    "MAIL_CLASSIFICATION_TASK",
    "MailAccessError",
    "MailCategory",
    "MailCheckResult",
    "MailClassificationError",
    "MailClassificationGateway",
    "MailClassificationRequest",
    "MailFeedbackRecord",
    "MailFeedbackService",
    "MailFeedbackStore",
    "MailGatewayProtocol",
    "MailSuggestion",
    "OpenAiMailClassifier",
    "RawMail",
    "ReplyDraftComposer",
    "STATE_LAST_CHECK",
    "STATE_LAST_SEARCH_AFTER",
    "SuggestionError",
    "SuggestionStatus",
    "TimelineItem",
    "build_excerpt",
    "build_reply_draft",
    "build_since_query",
    "classify_locally",
    "company_domain_key",
    "parse_classification_payload",
    "prefilter_mail",
]
