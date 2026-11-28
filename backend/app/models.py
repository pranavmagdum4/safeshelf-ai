from datetime import date, datetime
from enum import Enum
from typing import Optional

from sqlalchemy import JSON, Column, Text
from sqlmodel import Field, SQLModel


class Category(str, Enum):
    DAIRY = "DAIRY"
    BAKERY = "BAKERY"
    BEVERAGE = "BEVERAGE"
    PACKAGED = "PACKAGED"
    SNACK = "SNACK"
    PRODUCE = "PRODUCE"


class POStatus(str, Enum):
    OPEN = "OPEN"
    RECEIVED = "RECEIVED"
    DRAFT = "DRAFT"
    PARSE_FAILED = "PARSE_FAILED"


class POSource(str, Enum):
    SEED = "SEED"
    UPLOAD = "UPLOAD"
    EMAIL = "EMAIL"


class DocumentType(str, Enum):
    PO = "PO"
    INVOICE = "INVOICE"
    DELIVERY_CHALLAN = "DELIVERY_CHALLAN"
    ASN = "ASN"
    UNKNOWN = "UNKNOWN"


class ScanStatus(str, Enum):
    AUTO_APPROVED = "AUTO_APPROVED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    REJECTED = "REJECTED"
    APPROVED = "APPROVED"


class BatchStatus(str, Enum):
    ACTIVE = "ACTIVE"
    PULLED = "PULLED"
    EXPIRED = "EXPIRED"


class ComplaintType(str, Enum):
    EXPIRED_ON_DELIVERY = "EXPIRED_ON_DELIVERY"
    SPOILED = "SPOILED"
    PACKAGING = "PACKAGING"
    OTHER = "OTHER"


class Role(str, Enum):
    WORKER = "WORKER"
    SUPERVISOR = "SUPERVISOR"


class EntryMethod(str, Enum):
    VLM_LABEL = "VLM_LABEL"
    BARCODE_GS1 = "BARCODE_GS1"
    INNER_UNIT = "INNER_UNIT"
    MANUAL = "MANUAL"


class Store(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    code: str = Field(unique=True, index=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    # Phase 15: atomically incremented (UPDATE ... RETURNING) to allocate the
    # <seq> in a rejection memo's RM-<store_code>-<seq> number, so two
    # concurrent rejects can never collide on the same number.
    memo_seq_counter: int = 0


class User(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    username: str = Field(unique=True, index=True)
    password_hash: str
    role: Role
    store_id: int = Field(foreign_key="store.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)


class Supplier(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    code: str = Field(unique=True, index=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)


class Product(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    sku_code: str = Field(unique=True, index=True)
    name: str
    brand: str
    category: Category
    gs1_barcode: Optional[str] = None
    default_shelf_life_days: int
    created_at: datetime = Field(default_factory=datetime.utcnow)


class PurchaseOrder(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    # Nullable: a PARSE_FAILED document may not have a discoverable po_number.
    # Multiple NULLs don't violate the unique constraint (standard SQL/Postgres
    # semantics), so this is still safe against real duplicate po_numbers.
    po_number: Optional[str] = Field(default=None, unique=True, index=True)
    supplier_id: int = Field(foreign_key="supplier.id")
    store_id: int = Field(foreign_key="store.id")
    # Nullable for the same reason as po_number - POs state intent including
    # a delivery date per SPEC.md §0.1, but a failed parse may not find one.
    expected_delivery_date: Optional[date] = None
    status: POStatus = POStatus.OPEN
    source: POSource = POSource.SEED
    document_type: DocumentType = DocumentType.PO
    source_file_path: Optional[str] = None
    parse_confidence: Optional[float] = None
    # Named parse_raw_response (not parse_raw) - the latter shadows a
    # deprecated Pydantic/SQLModel method and triggers a warning.
    parse_raw_response: Optional[str] = Field(default=None, sa_column=Column(Text))
    created_at: datetime = Field(default_factory=datetime.utcnow)


class POLine(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    po_id: int = Field(foreign_key="purchaseorder.id")
    # Nullable: an uploaded line may not confidently match a known SKU.
    product_id: Optional[int] = Field(default=None, foreign_key="product.id")
    # What the source document literally said for this line, before matching.
    # Null for manually-seeded lines (Phase 1), which were never parsed from text.
    raw_product_text: Optional[str] = None
    match_confidence: Optional[float] = None
    expected_qty: int
    expected_batch: Optional[str] = None
    expected_mfg_date: Optional[date] = None
    expected_expiry_date: Optional[date] = None
    # Each entry is {"code", "severity", "detail"} - same shape as ScanEvent.flags.
    # Currently only carries UNMATCHED_PRODUCT (Phase 10).
    flags: list[dict] = Field(default_factory=list, sa_column=Column(JSON))
    # Phase 23: per-unit buying price, populated only when the source
    # document literally states one (invoices/challans more often than plain
    # POs) - absence is normal, never a parse failure. Used solely to
    # compute a disposition markdown floor.
    unit_cost: Optional[float] = None


class ScanEvent(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    store_id: int = Field(foreign_key="store.id")
    po_id: Optional[int] = Field(default=None, foreign_key="purchaseorder.id")
    matched_product_id: Optional[int] = Field(default=None, foreign_key="product.id")
    image_path: str
    vlm_raw: str = Field(sa_column=Column(Text))
    extracted_expiry: Optional[date] = None
    extracted_mfg: Optional[date] = None
    extracted_batch: Optional[str] = None
    extracted_sku_text: Optional[str] = None
    extracted_barcode: Optional[str] = None
    vlm_confidence: float
    # Each entry is {"code", "severity", "detail"} — the full instance-specific
    # flag, not just the code, so the audit trail keeps the actual computed
    # numbers (e.g. "differs by 34 days") for FSSAI defensibility.
    flags: list[dict] = Field(default_factory=list, sa_column=Column(JSON))
    status: ScanStatus
    reviewed_by: Optional[str] = None
    review_notes: Optional[str] = None
    # Phase 14: when the review decision was made (distinct from created_at,
    # which is scan-creation time) - the inspection pack's evidence pages
    # need the actual moment of decision, not just when the case was scanned.
    reviewed_at: Optional[datetime] = None
    final_expiry: Optional[date] = None
    final_batch: Optional[str] = None
    unit_count: Optional[int] = None
    # Phase 12: shared by every ScanEvent created from one multi-case photo.
    # Null for ordinary single-case scans.
    scan_group_id: Optional[str] = Field(default=None, index=True)
    case_position: Optional[str] = None
    # Phase 13: which rung of the no-label fallback ladder produced this scan.
    entry_method: EntryMethod = EntryMethod.VLM_LABEL
    # Fields the per-field confidence guard blanked ("expiry", "mfg",
    # "batch", "sku_text"). The reviewer must type these; the model's original
    # values are kept only in vlm_raw.
    unverified_fields: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    # Phase 15: set exactly once, the first time a scan is rejected - never
    # regenerated on a re-review, so re-downloading always returns the same memo.
    rejection_memo_path: Optional[str] = None


class Batch(SQLModel, table=True):
    # SEAM: per-unit tracking. v0 = one Batch row represents one received
    # case; unit_count units all inherit printed_expiry / remaining_life_days.
    # Individual units would be split into their own rows here later.
    id: Optional[int] = Field(default=None, primary_key=True)
    store_id: int = Field(foreign_key="store.id")
    product_id: int = Field(foreign_key="product.id")
    supplier_id: int = Field(foreign_key="supplier.id")
    batch_code: str
    mfg_date: Optional[date] = None
    printed_expiry: date
    received_date: date
    unit_count: int
    remaining_life_days: int
    status: BatchStatus = BatchStatus.ACTIVE
    # Human-set hold flag: lets a batch be pulled out of normal handling
    # pending a decision without deleting it or overloading `status`.
    # Added to an already-existing table, so it needs app/schema_patch.py -
    # create_all() cannot add a column to a table that already exists.
    quarantined: bool = False
    source_scan_id: int = Field(foreign_key="scanevent.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)


class Complaint(SQLModel, table=True):
    # SEAM: complaints are labeled failures that will train Engine 2. v0 only captures them.
    id: Optional[int] = Field(default=None, primary_key=True)
    store_id: int = Field(foreign_key="store.id")
    batch_id: int = Field(foreign_key="batch.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    complaint_type: ComplaintType
    notes: Optional[str] = None


class EmailIngestStatus(str, Enum):
    RECEIVED = "RECEIVED"
    PARSED = "PARSED"
    PARSE_FAILED = "PARSE_FAILED"
    NO_ATTACHMENT = "NO_ATTACHMENT"


class EmailIngest(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    received_at: datetime = Field(default_factory=datetime.utcnow)
    from_addr: str
    subject: str
    attachment_filename: Optional[str] = None
    attachment_path: Optional[str] = None
    status: EmailIngestStatus = EmailIngestStatus.RECEIVED
    po_id: Optional[int] = Field(default=None, foreign_key="purchaseorder.id")
    error: Optional[str] = None
    # Nullable: resolved by subject-code/DEFAULT_STORE_CODE routing: if even
    # the default store can't be found, this stays None (a config problem,
    # not a normal outcome).
    store_id: Optional[int] = Field(default=None, foreign_key="store.id")


class ActorType(str, Enum):
    HUMAN = "HUMAN"
    SYSTEM = "SYSTEM"


class AuditEntityType(str, Enum):
    SCAN = "SCAN"
    PO = "PO"
    BATCH = "BATCH"
    DISPOSITION = "DISPOSITION"
    SUPPLIER = "SUPPLIER"
    COMPLIANCE_QUERY = "COMPLIANCE_QUERY"


class AuditEvent(SQLModel, table=True):
    # Phase 22: the compliance spine. Every domain state change flows through
    # app/actions.py, which performs the mutation and writes exactly one of
    # these - no router mutates domain state directly after this phase.
    id: Optional[int] = Field(default=None, primary_key=True)
    store_id: int = Field(foreign_key="store.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    actor_type: ActorType
    actor_name: str
    action: str
    entity_type: AuditEntityType
    entity_id: int
    rationale: Optional[str] = Field(default=None, sa_column=Column(Text))
    # Snapshotted at write-time (image path, flags, product, etc.) - never
    # re-derived later from current entity state, which could have changed
    # since the decision was made. Refs only, per SPEC.md's data model.
    evidence: dict = Field(default_factory=dict, sa_column=Column(JSON))
    # Engine/agent name for SYSTEM actions; also marks one-time backfilled
    # rows (emitted_by="phase22_backfill") so they're distinguishable from
    # genuine live writes.
    emitted_by: Optional[str] = None


class DispositionAction(str, Enum):
    PRIORITIZE_PICKING = "PRIORITIZE_PICKING"
    RECOMMEND_MARKDOWN = "RECOMMEND_MARKDOWN"
    RECOMMEND_TRANSFER = "RECOMMEND_TRANSFER"
    RECOMMEND_WRITE_OFF = "RECOMMEND_WRITE_OFF"
    NO_ACTION = "NO_ACTION"


class DispositionStatus(str, Enum):
    RECOMMENDED = "RECOMMENDED"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    # Set when a batch's recommendation would change on recompute (e.g. its
    # underlying data changed) before a human decided the prior one - the
    # prior row is kept for history rather than overwritten in place.
    SUPERSEDED = "SUPERSEDED"


class Disposition(SQLModel, table=True):
    # Phase 23: recommendation only - never executes a transfer, markdown,
    # or write-off anywhere, and never reprices. A human accepts/rejects via
    # app.actions.decide_disposition, which is the only thing allowed to
    # change `status` after creation.
    id: Optional[int] = Field(default=None, primary_key=True)
    store_id: int = Field(foreign_key="store.id")
    batch_id: int = Field(foreign_key="batch.id")
    recommended_action: DispositionAction
    rationale: str = Field(sa_column=Column(Text))
    # Never below unit_cost when unit_cost is known; null (not a guessed
    # number) when unit_cost is unknown - see app/disposition.py.
    markdown_floor: Optional[float] = None
    status: DispositionStatus = DispositionStatus.RECOMMENDED
    decided_by: Optional[str] = None
    decided_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class FssaiChunk(SQLModel, table=True):
    # Phase 25: a small, hand-curated, clearly-sourced corpus (see the
    # one-off seed script) - not a bulk scrape. `embedding` is a plain JSON
    # float array, not a native pgvector column: this native Windows
    # Postgres 17 install doesn't have the `vector` extension available at
    # all (confirmed via pg_available_extensions, not just uninstalled),
    # and installing it would mean compiling/placing a native DLL against
    # this exact Postgres build - real risk to an install with 24 phases of
    # real data on it, for a corpus this deliberately kept small enough that
    # brute-force cosine similarity in Python (see app/compliance.py) is
    # just as correct as an ANN index would be. Swappable to real pgvector
    # later without changing the retrieval interface, if the corpus grows.
    id: Optional[int] = Field(default=None, primary_key=True)
    title: str
    # Exact regulation/act/rule name + section/regulation number + the URL
    # it was sourced from - never left blank, so every retrieved chunk is
    # traceable to a real, checkable source (never a fabricated citation).
    source_ref: str
    chunk_text: str = Field(sa_column=Column(Text))
    embedding: list[float] = Field(sa_column=Column(JSON))
    chunk_metadata: dict = Field(default_factory=dict, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=datetime.utcnow)


class ComplianceQuery(SQLModel, table=True):
    # Phase 25: a log of asked questions - advisory only, never auto-acted
    # on. Written only when a supervisor explicitly asks a question via
    # POST /api/compliance/ask; never written automatically.
    id: Optional[int] = Field(default=None, primary_key=True)
    store_id: int = Field(foreign_key="store.id")
    question: str = Field(sa_column=Column(Text))
    answer: str = Field(sa_column=Column(Text))
    cited_chunk_ids: list[int] = Field(default_factory=list, sa_column=Column(JSON))
    was_refused: bool = False
    asked_by: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
