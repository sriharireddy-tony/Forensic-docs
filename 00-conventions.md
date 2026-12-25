# 00 — Foundation & Conventions (shared by all phases)

> **Updated 2026-12-26** against the real code (`Python-RBAC@15671ed`). Where this
> file and a phase doc disagree, **this file wins**. Deviations the code already
> made and we adopted are marked ✦. Open fixes are tracked in
> `IMPLEMENTATION-STATUS.md` (P1–P14).

---

## 1. Layering & naming decisions (locked)

These were ambiguous before; they are now decided by what the majority of the
codebase already does. New code follows these; the cases domain gets a small
refactor to match (punch item P13).

| Concern | Decision | Why |
|---|---|---|
| Repositories | **Module-level functions** (`def get_by_id(db, tenant_id, …)`) with an `_active()` soft-delete helper at the top | All 5 existing repositories work this way |
| Services | **Module-level functions**; the service owns `db.commit()`, repositories only `add/flush` | All 4 existing services work this way |
| Response schemas | **`<Entity>Read`** (e.g. `CaseRead`), requests `<Entity>Create` / `<Entity>Update` | `UserRead`, `RoleRead`, `TenantRead`, `PermissionRead` |
| List endpoints | Return **`Page[T]`** (`items/total/skip/limit`) with `skip`/`limit` query params | `users` and `roles` routes already do |
| Permission gate in routes | `current_user: User = require_permission(CASES_CREATE)` as a parameter default | `users.py` / `roles.py` pattern |
| Case gate in routes | `current_user: User = Depends(require_case_access(CaseRole.X))` ✦ | factory returns the raw function; wrap at call site |
| Routers | Declared in `domains/<x>/router.py`, **mounted in `app/api/v1/__init__.py`** with the others | one mounting point (P9) |
| Enum columns | `SQLEnum(PyEnum, name=…, values_callable=lambda e: [m.value for m in e])` via the shared `_enum()` helper | persists lowercase values; existing pattern |
| Python enums | `StrEnum`, defined **once** per concept in `domains/<x>/enums.py`, imported everywhere else | `CaseRole` is currently defined twice (P10) |

### Project layout (target)

```
app/
├─ core/
│  ├─ config.py            # EXTEND when ingestion starts (§5)
│  ├─ permissions.py       # permission catalog + SYSTEM_ROLES (§3)
│  └─ storage/             # NEW with Phase 1 ingestion (§6)
├─ dependencies/
│  └─ authorization.py     # require_permission · require_any_permission · require_case_access (§4)
├─ domains/                # one package per forensic concern
│  └─ cases/               # enums.py · models.py · schemas.py · repository.py · service.py · router.py
│     documents/  extraction/  forensics/  financial/  risk/
│     findings/  rag/  copilot/  agent/  reports/  audit/
├─ providers/              # NEW: ocr/ llm/ embeddings/ vectorstore/ (interfaces)
├─ schemas/common.py       # Page[T] (exists) · Provenance, AuditStamp (add in Phase 2)
└─ workers/                # NEW with Phase 2: celery_app.py + tasks/
```

> `CaseMember` currently lives in `app/db/models/case_member.py`. Acceptable —
> but when touching it next, prefer moving it beside `Case` in
> `domains/cases/models.py` so a domain owns all its tables. Either way, every
> model must stay imported from `app/db/models/__init__.py` (Alembic only sees
> imported models).

---

## 2. New dependencies (add only when the phase needs them)

Phase 1 ingestion adds to `pyproject.toml`:

```toml
"azure-storage-blob", "azure-identity",
"python-magic-bin; sys_platform == 'win32'",   # MIME sniffing
```

Phase 2 adds: `"celery[redis]", "redis", "pypdf", "pdf2image", "pytesseract", "pillow"`.
Phase 6/7 adds: `"pinecone-client", "httpx"`.
External binaries (document, don't pip): **Tesseract OCR**, **Poppler**.

---

## 3. Roles & permissions

### 3.1 Permission codes

Already in `app/core/permissions.py` ✅:
`users:*`, `roles:*`, `permissions:read`, `tenants:read|update`,
`cases:create|read|update|delete|manage_members|access_all`.

Add **later, with their phases** (same `PermissionDef` pattern, append to `ALL_PERMISSIONS`, new seed migration each time):

```python
# Phase 1 ingestion
DOCUMENTS_CREATE = PermissionDef("documents", "create", "Upload documents to a case")
DOCUMENTS_READ   = PermissionDef("documents", "read", "View documents and extracted data")
DOCUMENTS_UPDATE = PermissionDef("documents", "update", "Retry processing / update metadata")
DOCUMENTS_DELETE = PermissionDef("documents", "delete", "Soft-delete a document")
# Phase 4+
ANALYSIS_RUN = PermissionDef("analysis", "run", "Start an analysis run")
ANALYSIS_READ = PermissionDef("analysis", "read", "View analysis results and risk scores")
FINDINGS_READ = PermissionDef("findings", "read", "View findings and evidence")
FINDINGS_REVIEW = PermissionDef("findings", "review", "Record review decisions on findings")
# Phase 6–8
RAG_INDEX = PermissionDef("rag", "index", "Index case documents for search")
RAG_QUERY = PermissionDef("rag", "query", "Search and ask questions about case evidence")
REPORTS_CREATE = PermissionDef("reports", "create", "Generate investigation reports")
REPORTS_READ = PermissionDef("reports", "read", "Download investigation reports")
AGENT_RUN = PermissionDef("agent", "run", "Run the read-only investigation agent")
```

### 3.2 `SYSTEM_ROLES` — target mapping (fixes P2)

The current code gives Manager `cases:access_all` and makes Reviewer a
super-manager. Correct to:

```python
SYSTEM_ROLES: dict[str, tuple[PermissionDef, ...]] = {
    "Admin": ALL_PERMISSIONS,                       # the ONLY role with cases:access_all
    "Manager": (
        USERS_CREATE, USERS_READ, USERS_UPDATE, ROLES_READ, TENANTS_READ,
        CASES_CREATE, CASES_READ, CASES_UPDATE, CASES_DELETE, CASES_MANAGE_MEMBERS,
        # + DOCUMENTS_*, ANALYSIS_*, FINDINGS_READ, RAG_*, REPORTS_*, AGENT_RUN as phases land
    ),
    "Reviewer": (
        USERS_READ, ROLES_READ, TENANTS_READ, CASES_READ,
        # + DOCUMENTS_READ, ANALYSIS_READ, FINDINGS_READ, FINDINGS_REVIEW (the
        #   distinguishing permission), RAG_QUERY, REPORTS_READ, AGENT_RUN
    ),
    "Viewer": (
        USERS_READ, ROLES_READ, TENANTS_READ, CASES_READ,
        # + DOCUMENTS_READ, ANALYSIS_READ, FINDINGS_READ, RAG_QUERY, REPORTS_READ
    ),
}
```

Rules: `cases:access_all` = Admin only (need-to-know for everyone else).
Reviewer ≠ Manager: Reviewer reads and (from Phase 5) records review decisions;
it never creates/deletes cases or manages members. Changing an existing
tenant's roles needs an **idempotent data migration** (see §10).

### 3.3 Two-level authorization — both gates on every case-scoped route

| Level | Question | Mechanism |
|---|---|---|
| Tenant | May this role do this action at all? | `require_permission(DOCUMENTS_READ)` |
| Case | May this user touch THIS case? | `Depends(require_case_access(case_id-from-path, min_role))` |

Case role ranking (as in code): `viewer 1 < reviewer 2 < manager 3 < owner 4`.

---

## 4. `require_case_access` — as implemented ✦ + one fix

The implemented dependency (in `app/dependencies/authorization.py`) does, in order:
1. load the case by `(id, tenant_id, deleted_at IS NULL)` → else **404**;
2. allow if caller holds `cases:access_all`;
3. require a `case_members` row → else deny;
4. require `ROLE_RANK[membership.case_role] >= ROLE_RANK[min_role]` → else **403**.

Keep this structure. **One change (P4, anti-enumeration):** step 3 must raise
**404 "Case not found"** — identical to step 1 — so a non-member cannot learn
that a case ID exists. Reserve **403** for step 4 only (member, insufficient
case role).

Usage pattern (route carries BOTH gates):

```python
@router.patch("/{case_id}", response_model=CaseRead)
def update_case(
    case_id: UUID,
    payload: CaseUpdate,
    db: Session = Depends(get_db),
    _perm: User = require_permission(CASES_UPDATE),                      # gate 1
    current_user: User = Depends(require_case_access(CaseRole.MANAGER)), # gate 2
): ...
```

Routes keyed by `document_id`/`finding_id` (no `case_id` in path) cannot use
this dependency — their **service** loads the parent, derives `case_id`, and
calls a helper `assert_case_access(db, user, case_id, min_role)` that applies
the same four steps. Build that helper once in Phase 1 ingestion.

`require_any_permission(*perms)` also exists — use it where either of two
permissions suffices; don't reinvent it.

---

## 5. Config — extend `app/core/config.py` (when ingestion starts)

```python
class Settings(BaseSettings):
    # ... existing fields ...

    # --- object storage (Azure Blob) — Phase 1 ingestion ---------------
    azure_storage_connection_string: str
    azure_blob_container_originals: str = "evidence-originals"
    azure_blob_container_derived: str = "evidence-derived"

    # --- upload limits ---------------------------------------------------
    max_upload_bytes: int = 50 * 1024 * 1024          # 50 MB
    allowed_mime_types: list[str] = [
        "application/pdf", "image/png", "image/jpeg", "image/tiff",
    ]

    # --- celery / redis — Phase 2 ---------------------------------------
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"

    # --- OCR — Phase 2 ----------------------------------------------------
    ocr_provider: str = "tesseract"
    tesseract_cmd: str | None = None
    poppler_path: str | None = None
    field_review_threshold: float = 0.80

    # --- self-hosted LLM / embeddings — Phase 2/6 ------------------------
    llm_base_url: str | None = None          # OpenAI-compatible, on-network only
    llm_model: str | None = None
    embeddings_base_url: str | None = None
    embeddings_model: str | None = None
    embeddings_dim: int = 1024

    # --- pinecone — Phase 6 ----------------------------------------------
    pinecone_api_key: str | None = None
    pinecone_index: str = "forensic-evidence"
```

> Hardening note (Phase 8, not now): `access_token_expire_minutes` is 6000 in
> dev; restore 15 and refresh 30 d before any shared deployment.

---

## 6. Object storage — `app/core/storage/`

```python
# base.py
from typing import Protocol

class ObjectStore(Protocol):
    def put(self, container: str, key: str, data: bytes, content_type: str) -> str:
        """Store bytes. MUST NOT silently overwrite (originals are immutable)."""
    def get(self, container: str, key: str) -> bytes: ...
    def exists(self, container: str, key: str) -> bool: ...
    def read_reference(self, container: str, key: str, ttl_seconds: int = 300) -> str:
        """Short-lived read URL (Azure SAS) for authorized download."""
```

Azure implementation (`azure_blob.py`): `BlobServiceClient.from_connection_string(...)`;
`put` with `overwrite=False` (collision on an original = error);
key convention `{tenant_id}/{case_id}/{document_id}/{version_no}/{sha256}.{ext}`;
`read_reference` = read-only SAS with TTL; originals and derived live in
separate containers; enable account-level immutability on originals where possible.

---

## 7. Celery — `app/workers/celery_app.py` (Phase 2)

```python
celery_app = Celery("forensic", broker=settings.celery_broker_url,
                    backend=settings.celery_result_backend)
celery_app.conf.update(
    task_acks_late=True, task_reject_on_worker_lost=True,
    task_track_started=True, worker_prefetch_multiplier=1,
    task_time_limit=15 * 60, task_soft_time_limit=13 * 60,
)
```

Workers open their own session from the existing `SessionLocal`. **Every task
idempotent** on a stable key; bounded retries with exponential backoff;
retryable vs terminal errors distinguished. **The service commits, then
enqueues** — a rolled-back request must never schedule work.

---

## 8. Shared schema conventions

Exists and reused as-is: `Page[T]` (`items/total/skip/limit`), `ErrorResponse`,
`ValidationErrorResponse`.

Add to `app/schemas/common.py` in Phase 2:

```python
class Provenance(BaseModel):
    """Where an extracted value came from. Attached to every extracted field."""
    document_id: UUID
    version_id: UUID
    page_no: int | None = None
    bbox: list[float] | None = None        # [x0, y0, x1, y1]
    confidence: float | None = None         # 0..1
    method: str                              # "regex" | "llm" | "rule" | "ocr"
    extractor_version: str

class AuditStamp(BaseModel):
    created_at: datetime
    created_by: UUID | None = None
```

---

## 9. Shared enums

- `CaseRole`, `CasePriority`, `CaseStatus` → **single home** `app/domains/cases/enums.py`
  (fixes the current duplicate `CaseRole`, P10). `models.py`, `case_member.py`,
  `authorization.py`, routers all import from there. `ROLE_RANK` lives beside
  `CaseRole`.
- Phase 1 ingestion adds `app/domains/documents/enums.py`:

```python
class DocumentStatus(StrEnum):
    UPLOADED = "uploaded"; VALIDATING = "validating"; QUEUED = "queued"
    OCR_PROCESSING = "ocr_processing"; EXTRACTING = "extracting"
    FORENSIC_ANALYSIS = "forensic_analysis"; BUSINESS_ANALYSIS = "business_analysis"
    RISK_CALCULATION = "risk_calculation"; INDEXING = "indexing"
    COMPLETED = "completed"; FAILED_RETRYABLE = "failed_retryable"
    FAILED_TERMINAL = "failed_terminal"

class DocumentType(StrEnum):
    INVOICE = "invoice"; PURCHASE_ORDER = "purchase_order"; CONTRACT = "contract"
    DELIVERY_NOTE = "delivery_note"; BANK_STATEMENT = "bank_statement"; OTHER = "other"
```

---

## 10. Migration & modelling rules

Current chain: `c29d02d15eac` (tenants) → `c561ce30c917` (users/roles/perms) →
`392f7baf1ecb` (tenant status enum) → `0454d4d27ffc` (permission seed) →
`6e5c58a2714f` (cases) → `7201fd2ce6ad` (case_members).

- One revision per logical table group, clearly named (`phase1_documents_versions`).
- Every tenant-scoped table: `tenant_id uuid NOT NULL` + `UNIQUE(tenant_id, id)`
  when it will be a composite-FK parent.
- Children reference parents with composite FKs `(tenant_id, parent_id)`.
- ✦ **Actor-column rule (adopted from the cases code):** every "who did it"
  column (`created_by`, `uploaded_by`, `added_by`, `reviewer_id`, `requested_by`, …)
  gets a composite FK `(tenant_id, <col>) → users(tenant_id, id)` — cross-tenant
  actors become impossible, not just filtered.
- Timestamps via `TimestampMixin` (DB clock); soft delete via `SoftDeleteMixin`;
  partial unique indexes for "unique while active" (`WHERE deleted_at IS NULL`).
- Permission/role seed changes = separate **idempotent** data migration
  (`INSERT ... ON CONFLICT DO NOTHING`; per-tenant role grants re-runnable).
- Never destructive. Add → backfill → deprecate.
- `audit_events` (Phase 1) is **append-only**: no update/delete code paths, ever.

## 11. Ground rules (unchanged)

- `tenant_id` comes from the JWT, never from the request body.
- Services own `commit()`; repositories stage only.
- Original evidence is immutable: hash on ingest, store read-only, analyze copies.
- The LLM never authorizes, never invents evidence, never declares fraud.
