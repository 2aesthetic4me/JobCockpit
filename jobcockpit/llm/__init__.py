"""Austauschbare, streng validierte LLM-Grenze (I04, Phase 3 Abschnitt 2).

Oeffentliche Typen des Pakets. Reale Provider sind der OpenAI-kompatible
HTTP-Provider (nur urllib, Standard: lokaler Strata-Server) und der
`opencode_cli`-Provider (OpenCode-CLI ohne Werkzeugzugriff). Tests verwenden
ausschliesslich Fake-Transport und Fake-Runner; echter Netzwerkzugriff und
echte Schluessel kommen in Tests nie vor. Jede Provider-Anfrage laeuft durch
das PrivacyGate.
"""
from jobcockpit.llm.cover_letter_gateway import (
    COVER_LETTER_POLICY,
    CoverLetterGateway,
    CoverLetterLlmRequest,
    CoverLetterLlmResult,
    detect_job_language,
)
from jobcockpit.llm.exceptions import (
    InvalidOutputError,
    InvalidRequestError,
    LLMError,
    LLMTimeoutError,
    PrivacyGateError,
    ProviderUnavailableError,
)
from jobcockpit.llm.fake_provider import FakeFitAnalysisProvider
from jobcockpit.llm.gateway import FitAnalysisGateway, LLMProviderProtocol
from jobcockpit.llm.models import (
    CandidateEvidence,
    FitAnalysisRequest,
    FitAnalysisResponse,
    FitClaim,
)
from jobcockpit.llm.opencode_cli import (
    CompletedRun,
    OpenCodeCliProvider,
    SubprocessRunner,
    SubprocessRunnerProtocol,
)
from jobcockpit.llm.privacy import (
    ALWAYS_FORBIDDEN_FIELDS,
    AuditEntry,
    PreparedPrivacyRequest,
    PrivacyGate,
    TaskPrivacyPolicy,
)
from jobcockpit.llm.profile_settings import (
    COVER_LETTER_TASK,
    WebReaderSettings,
    load_profile_web_reader_settings,
    save_profile_web_reader_settings,
)
from jobcockpit.llm.providers import (
    CostClass,
    HttpTransportProtocol,
    MonthlyTokenBudget,
    OpenAICompatibleProvider,
    OpenAIProviderConfig,
    TransportResult,
    UrllibTransport,
)
from jobcockpit.llm.web_reader import (
    WEB_READ_SCHEMA,
    CodexRunner,
    CodexWebReader,
    RunOutcome,
    SubprocessCodexRunner,
    WebReadResult,
)
from jobcockpit.llm.web_reader_service import (
    WEB_READER_TASK,
    WEB_READER_USAGE_FILENAME,
    WebReaderService,
    test_web_reader_command,
)

__all__ = [
    "ALWAYS_FORBIDDEN_FIELDS",
    "AuditEntry",
    "COVER_LETTER_POLICY",
    "COVER_LETTER_TASK",
    "CandidateEvidence",
    "CodexRunner",
    "CodexWebReader",
    "CompletedRun",
    "CostClass",
    "CoverLetterGateway",
    "CoverLetterLlmRequest",
    "CoverLetterLlmResult",
    "detect_job_language",
    "FakeFitAnalysisProvider",
    "FitAnalysisGateway",
    "FitAnalysisRequest",
    "FitAnalysisResponse",
    "FitClaim",
    "HttpTransportProtocol",
    "InvalidOutputError",
    "InvalidRequestError",
    "LLMError",
    "LLMProviderProtocol",
    "LLMTimeoutError",
    "MonthlyTokenBudget",
    "OpenAICompatibleProvider",
    "OpenAIProviderConfig",
    "OpenCodeCliProvider",
    "PreparedPrivacyRequest",
    "PrivacyGate",
    "PrivacyGateError",
    "ProviderUnavailableError",
    "RunOutcome",
    "SubprocessCodexRunner",
    "SubprocessRunner",
    "SubprocessRunnerProtocol",
    "TaskPrivacyPolicy",
    "TransportResult",
    "UrllibTransport",
    "WEB_READ_SCHEMA",
    "WEB_READER_TASK",
    "WEB_READER_USAGE_FILENAME",
    "WebReadResult",
    "WebReaderService",
    "WebReaderSettings",
    "load_profile_web_reader_settings",
    "save_profile_web_reader_settings",
    "test_web_reader_command",
]
