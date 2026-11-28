from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    DATABASE_URL: str

    # Model provider (app/llm_provider.py is the only place these are read).
    # "gemini" (default) uses the google-genai SDK: an AI Studio key for dev,
    # or Vertex AI with Application Default Credentials when
    # GOOGLE_GENAI_USE_VERTEXAI is true. "anthropic" keeps the original
    # Claude path available as an option.
    LLM_PROVIDER: Literal["gemini", "anthropic"] = "gemini"
    GEMINI_API_KEY: str = ""
    GOOGLE_GENAI_USE_VERTEXAI: bool = False
    GOOGLE_CLOUD_PROJECT: str = ""
    GOOGLE_CLOUD_LOCATION: str = "global"
    ANTHROPIC_API_KEY: str = ""
    # Model IDs are configuration, never hard-coded in feature modules. The
    # defaults are the current stable Gemini Flash; set both explicitly when
    # LLM_PROVIDER=anthropic.
    VLM_MODEL: str = "gemini-3.8-flash"
    # Gemini 3.x controls reasoning with thinking_level (not a token
    # budget). Extraction is transcription, not reasoning - keep it at the
    # lowest level gemini-3.8-flash accepts.
    GEMINI_THINKING_LEVEL: str = "low"
    # Per-request timeout, and bounded retries with exponential backoff +
    # jitter on 429/503 only. After the last retry the call fails safely
    # (vlm_call_failed -> LOW_CONFIDENCE -> human review), as before.
    GEMINI_TIMEOUT_SECONDS: float = 30.0
    GEMINI_MAX_RETRIES: int = 3
    GEMINI_RETRY_BASE_SECONDS: float = 2.0

    FRONTEND_ORIGIN: str = "http://localhost:5173"

    # Auth (Phase 9). Required like DATABASE_URL - no safe default to fall
    # back to for something that signs access tokens.
    JWT_SECRET: str
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRY_HOURS: int = 12

    # Reconciliation thresholds — named here, never inlined as magic numbers.
    VLM_CONFIDENCE_THRESHOLD: float = 0.85
    # Per-field guard (applied in app/vlm.py): a model-read field whose own
    # confidence is below this is stored as null and marked "unverified", so
    # the reviewer types it instead of confirming a pre-filled guess. The
    # model's original value survives only in the raw response.
    FIELD_CONFIDENCE_MIN: float = 0.80
    FSSAI_MIN_REMAINING_PCT: float = 0.30
    EXPIRY_TOLERANCE_DAYS: int = 2
    SHELF_LIFE_INCONSISTENCY_PCT: float = 0.10
    # SPEC.md §6 says SUPPLIER_ANOMALY fires when remaining_pct is "far below"
    # the supplier's historical mean but doesn't name a number; 0.25 (25
    # percentage points below the mean) is our chosen default for that gap.
    SUPPLIER_ANOMALY_GAP: float = 0.25

    # FEFO worklist bucketing (SPEC.md §7): WATCH is remaining_pct in
    # [FSSAI_MIN_REMAINING_PCT, WORKLIST_WATCH_THRESHOLD_PCT), OK is at or above it.
    WORKLIST_WATCH_THRESHOLD_PCT: float = 0.50

    # Phase 10: minimum fuzzy-match similarity for a parsed PO line's
    # product_text to count as matched to a SKU master product.
    PO_MATCH_THRESHOLD: float = 0.6

    # Phase 11: email-forwarding PO ingestion. Poller is OFF unless
    # explicitly enabled - dev/tests must never hang or attempt a real IMAP
    # connection with no env vars set.
    EMAIL_POLL_ENABLED: bool = False
    EMAIL_POLL_SECONDS: int = 60
    IMAP_HOST: str = "imap.gmail.com"
    IMAP_USER: str = ""
    IMAP_PASSWORD: str = ""
    DEFAULT_STORE_CODE: str = "BLR-HSR-01"

    # Phase 12: multi-case extraction returns a JSON array (one object per
    # case in the photo), which can run much longer than a single-case
    # extraction's notes field - a pallet with several cases needs real
    # headroom so the array doesn't truncate mid-object.
    VLM_MULTI_MAX_TOKENS: int = 8192

    # Phase 14: printed on the inspection pack's cover page. Placeholder
    # only - v1 has no real FSSAI licence integration.
    FSSAI_LICENSE_NO: str = "FSSAI-LICENCE-PLACEHOLDER"

    # Phase 23: disposition engine thresholds. markdown_floor = unit_cost *
    # (1 + this margin), so the floor is always strictly above cost. Above
    # DISPOSITION_TRANSFER_MIN_UNITS in the PULL_NOW bucket (but not yet
    # expired), recommend TRANSFER over local MARKDOWN.
    DISPOSITION_MARKDOWN_MIN_MARGIN_PCT: float = 0.10
    DISPOSITION_TRANSFER_MIN_UNITS: int = 20

    # Phase 24: Supplier Root-Cause Agent. A "cluster" needs both a minimum
    # rejected count (so a single early rejection isn't a "cluster") and a
    # minimum rate.
    ROOT_CAUSE_MIN_REJECTIONS_FOR_CLUSTER: int = 3
    ROOT_CAUSE_REJECTION_RATE_THRESHOLD: float = 0.3

    # Phase 24: optional LLM narration via the thin provider layer
    # (app/llm_provider.py). The deterministic root_cause.py core never
    # depends on this. Off by default so the test suite never makes a live
    # call.
    ROOT_CAUSE_NARRATION_ENABLED: bool = False

    # Phase 25: RAG-grounded FSSAI compliance layer. Embeddings run locally
    # via sentence-transformers (zero API cost, no rate limit) - only
    # generation goes through the provider layer, and only on an explicit
    # supervisor action (never automatically). Grounding over a handful of
    # retrieved chunks doesn't need a top-tier model; a Flash-Lite ID is a
    # reasonable override via env.
    EMBEDDING_MODEL_NAME: str = "all-MiniLM-L6-v2"
    RAG_MODEL: str = "gemini-3.8-flash"
    RAG_TOP_K: int = 3
    # Below this best-match cosine similarity, the corpus doesn't support
    # the question - refuse/defer rather than let the model answer from its
    # own general knowledge (which would not be grounded, and could
    # fabricate a regulation).
    RAG_MIN_SIMILARITY: float = 0.35


settings = Settings()
