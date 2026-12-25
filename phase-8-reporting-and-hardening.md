# Phase 8 — Investigation Reporting & Production Hardening
## Complete implementation guide (copy-paste ready)

> **Rewritten 2026-12-26.** Primary source: workflow diagram plate 11 — reports
> are assembled **strictly from authoritative Postgres data + evidence
> references** (never free-form LLM invention), hashed, stored immutably,
> downloaded via re-validated short-lived SAS links, and clearly label
> auto-generated content vs the reviewer-authored conclusion.
>
> **Prerequisites:** Phases 1–7.

---

## 0. Folder structure

```
app/
├─ core/permissions.py                       # UPDATE (step 1)
├─ domains/
│  ├─ cases/service.py                       # UPDATE (legal hold, step 6)
│  └─ reports/                               # NEW
│     ├─ __init__.py                         # (empty)
│     ├─ models.py                           # step 2
│     ├─ schemas.py                          # step 3
│     ├─ builder.py                          # step 4
│     ├─ service.py                          # step 5
│     └─ router.py                           # step 7
└─ workers/tasks/reports.py                  # NEW (step 8)
alembic/versions/
├─ p8rep0014_phase8_reports_legal_hold.py    # step 9
└─ p8perm0015_phase8_report_permissions.py   # step 10
pyproject.toml                               # add "python-docx"
```

> **Rendering decision:** DOCX via `python-docx` (pure Python, works everywhere)
> is the default. PDF uses WeasyPrint **if installed** (needs GTK on Windows);
> otherwise requesting `pdf` returns a clear configuration error. The report
> content snapshot is stored in the DB either way, so the artifact format is
> presentation only.

## Step 1 — UPDATE `app/core/permissions.py`

```python
REPORTS_CREATE = PermissionDef("reports", "create", "Generate investigation reports")
REPORTS_READ = PermissionDef("reports", "read", "Download investigation reports")
```

Append to `ALL_PERMISSIONS`. `SYSTEM_ROLES`: Manager += both;
Reviewer/Viewer += `REPORTS_READ`.

## Step 2 — NEW `app/domains/reports/models.py`

```python
import uuid
from enum import StrEnum

from sqlalchemy import Boolean, ForeignKeyConstraint, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base
from app.db.models.mixins import TimestampMixin
from app.domains.cases.enums import enum_column


class ReportFormat(StrEnum):
    PDF = "pdf"
    DOCX = "docx"


class ReportStatus(StrEnum):
    PENDING = "pending"
    GENERATING = "generating"
    COMPLETED = "completed"
    FAILED = "failed"


class InvestigationReport(TimestampMixin, Base):
    """Immutable once completed — regeneration is a NEW row."""

    __tablename__ = "investigation_reports"

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "case_id"],
                             ["cases.tenant_id", "cases.id"],
                             ondelete="CASCADE", name="fk_reports_tenant_case"),
        ForeignKeyConstraint(["tenant_id", "generated_by"],
                             ["users.tenant_id", "users.id"],
                             name="fk_reports_tenant_generated_by"),
        Index("ix_reports_case_time", "case_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    case_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    generated_by: Mapped[uuid.UUID] = mapped_column(nullable=False)
    format: Mapped[ReportFormat] = mapped_column(
        enum_column(ReportFormat, "report_format"), nullable=False)
    status: Mapped[ReportStatus] = mapped_column(
        enum_column(ReportStatus, "report_status"),
        server_default=ReportStatus.PENDING.value, nullable=False)
    storage_container: Mapped[str | None] = mapped_column(String(100), nullable=True)
    storage_key: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    sections: Mapped[dict | None] = mapped_column(JSONB, nullable=True)   # content snapshot
    source_versions: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    includes_reviewer_conclusion: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), nullable=False)
    reviewer_conclusion: Mapped[str | None] = mapped_column(Text, nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
```

Register in `app/db/models/__init__.py`. Also add to `Case` and `Document`
models (one line each):

```python
    legal_hold: Mapped[bool] = mapped_column(Boolean, server_default=text("false"),
                                             nullable=False)
```

(`Boolean` and `text` imports already exist in both files or add them.)

## Step 3 — NEW `app/domains/reports/schemas.py`

```python
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.domains.reports.models import ReportFormat


class ReportCreate(BaseModel):
    format: ReportFormat = ReportFormat.DOCX
    # The reviewer-authored conclusion. When present, the report is marked
    # reviewer-concluded; when absent, the conclusion section is explicitly
    # labeled provisional.
    reviewer_conclusion: str | None = Field(default=None, max_length=20_000)


class ReportRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    case_id: UUID
    generated_by: UUID
    format: str
    status: str
    includes_reviewer_conclusion: bool
    source_versions: dict | None
    sha256: str | None
    error_detail: str | None
    created_at: datetime


class ReportDownloadRead(BaseModel):
    url: str
    expires_in: int
    sha256: str
```

## Step 4 — NEW `app/domains/reports/builder.py`

```python
"""Assembles report SECTIONS strictly from authoritative records, then renders
DOCX (always available) or PDF (WeasyPrint when installed). Section content is
snapshotted onto the report row, so the artifact is reproducible and auditable.

Narrative text here is TEMPLATED from data, not LLM-generated. If an LLM-draft
summary section is ever added, it must carry the 'AI-drafted' label and the
reviewer conclusion must remain a separate, human-authored field."""

import io
from uuid import UUID

from sqlalchemy.orm import Session

from app.domains.cases import repository as cases_repository
from app.domains.documents import repository as documents_repository
from app.domains.extraction.service import mask_account
from app.domains.financial import repository as financial_repository
from app.domains.findings import repository as reviews_repository
from app.domains.forensics import repository as forensics_repository


def build_sections(db: Session, tenant_id: UUID, case_id: UUID,
                   reviewer_conclusion: str | None) -> tuple[dict, dict]:
    """Returns (sections, source_versions)."""
    case = cases_repository.get_by_id(db, tenant_id, case_id)
    documents = documents_repository.list_for_case(db, tenant_id, case_id, limit=500)
    findings, _ = financial_repository.list_findings_for_case(
        db, tenant_id, case_id, skip=0, limit=200)
    risk = financial_repository.latest_risk_for_case(db, tenant_id, case_id)

    engine_versions: set[str] = set()
    forensic_lines: list[str] = []
    for doc in documents:
        if not doc.current_version_id:
            continue
        run = forensics_repository.latest_run(db, tenant_id, doc.current_version_id)
        if run is None:
            forensic_lines.append(
                f"{doc.original_filename}: no forensic run — recorded as a "
                f"limitation, not as clean.")
            continue
        engine_versions.add(run.engine_version)
        for r in run.results:
            if r.severity.value in ("medium", "high"):
                forensic_lines.append(
                    f"{doc.original_filename} · {r.detector_code} "
                    f"[{r.severity.value}]: {r.description} "
                    f"LIMITATION: {r.limitations}")

    review_lines: list[str] = []
    for f in findings:
        for review in reviews_repository.list_for_finding(db, tenant_id, f.id):
            review_lines.append(
                f"{f.title}: {review.prior_status.value} → {review.new_status.value} "
                f"({review.created_at:%Y-%m-%d}) — “{review.comment}”")

    sections = {
        "1. Case details & scope": (
            f"{case.case_number} — {case.title}. Type: {case.case_type or '—'}. "
            f"Priority: {case.priority.value}. Status: {case.status.value}. "
            f"Opened {case.created_at:%d %b %Y}.\n{case.description or ''}"),
        "2. Executive summary": (
            "[AUTO-GENERATED FROM RECORDS — not a reviewer conclusion] "
            f"{len(documents)} evidence item(s) processed; "
            f"{len(findings)} finding(s), of which "
            f"{sum(1 for f in findings if f.status.value == 'pending_review')} pending review. "
            + (f"Current risk score {risk.score} ({risk.category.value})."
               if risk else "No risk score calculated yet.")),
        "3. Documents reviewed": "\n".join(
            f"- {d.original_filename} · {d.id} · SHA-256 {d.sha256} · "
            f"{d.status.value} · source: {d.source or '—'}"
            for d in documents) or "No documents.",
        "4. Processing & extraction limitations": "\n".join(
            f"- {d.original_filename}: {d.status_detail}"
            for d in documents if d.status_detail) or "None recorded.",
        "5. Document forensic observations (with limitations)":
            "\n".join(f"- {line}" for line in forensic_lines) or
            "No medium/high forensic indicators.",
        "6. Financial & cross-document findings": "\n".join(
            f"- [{f.severity.value}] {f.title} (rule {f.rule_code or '—'}, "
            f"status {f.status.value}) — expected {f.expected}, observed {f.observed}"
            for f in findings) or "No findings.",
        "7. Risk assessment & contributing signals": (
            (f"Score {risk.score} ({risk.category.value}), algorithm "
             f"{risk.algorithm_version}.\nContributions: "
             + "; ".join(f"{c['signal']} +{c['contribution']}"
                         for c in (risk.contributions or [])[:8])
             + ".\nLimitations: " + "; ".join(risk.limitations or []))
            if risk else "No risk calculation on record."),
        "8. Reviewer decisions & comments":
            "\n".join(f"- {line}" for line in review_lines) or
            "No review decisions recorded yet.",
        "9. Outstanding questions": "\n".join(
            f"- {f.title} (pending review)"
            for f in findings if f.status.value == "pending_review") or "None.",
        "10. Conclusion": (
            reviewer_conclusion
            if reviewer_conclusion else
            "[PROVISIONAL — no reviewer-authored conclusion was provided. "
            "This report records indicators and review states; it does not "
            "assert a determination of fraud.]"),
    }
    source_versions = {
        "forensic_engines": sorted(engine_versions),
        "ruleset": "ruleset-1.0",
        "risk_algorithm": risk.algorithm_version if risk else None,
    }
    return sections, source_versions


def render_docx(title: str, sections: dict) -> bytes:
    from docx import Document as DocxDocument

    doc = DocxDocument()
    doc.add_heading(title, level=0)
    for heading, body in sections.items():
        doc.add_heading(heading, level=1)
        for paragraph in str(body).split("\n"):
            doc.add_paragraph(paragraph)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def render_pdf(title: str, sections: dict) -> bytes:
    try:
        from weasyprint import HTML
    except Exception as exc:
        from app.core.exceptions import AppError
        raise AppError(
            "PDF rendering requires WeasyPrint (GTK). Use format=docx, or "
            "install WeasyPrint.", code="pdf_renderer_unavailable") from exc

    def esc(s: str) -> str:
        return (str(s).replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;").replace("\n", "<br>"))

    html = (
        "<style>body{font-family:sans-serif;font-size:11px}"
        "h1{font-size:18px}h2{font-size:13px;margin-top:14px}</style>"
        f"<h1>{esc(title)}</h1>"
        + "".join(f"<h2>{esc(h)}</h2><p>{esc(b)}</p>" for h, b in sections.items())
    )
    return HTML(string=html).write_pdf()
```

## Step 5 — NEW `app/domains/reports/service.py`

```python
"""Report lifecycle: request (202) -> worker builds sections from authoritative
data -> renders -> stores in the DERIVED container -> hashes -> completes.
Download re-validates access and is audited."""

import hashlib
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import NotFoundError
from app.core.storage import get_object_store
from app.db.models.user import User
from app.dependencies.authorization import assert_case_access
from app.domains.audit import repository as audit_repository
from app.domains.cases.enums import CaseRole
from app.domains.cases import repository as cases_repository
from app.domains.reports.builder import build_sections, render_docx, render_pdf
from app.domains.reports.models import (
    InvestigationReport, ReportFormat, ReportStatus,
)
from app.domains.reports.schemas import ReportCreate, ReportDownloadRead

_DOWNLOAD_TTL = 300


def request_report(db: Session, user: User, case_id: UUID,
                   payload: ReportCreate) -> InvestigationReport:
    assert_case_access(db, user, case_id, CaseRole.VIEWER)
    report = InvestigationReport(
        tenant_id=user.tenant_id, case_id=case_id, generated_by=user.id,
        format=payload.format, status=ReportStatus.PENDING,
        includes_reviewer_conclusion=bool(payload.reviewer_conclusion),
        reviewer_conclusion=payload.reviewer_conclusion)
    db.add(report)
    audit_repository.record(
        db, tenant_id=user.tenant_id, case_id=case_id, actor_user_id=user.id,
        action="report.requested", entity_type="report", entity_id=report.id,
        metadata={"format": payload.format.value})
    db.commit()
    db.refresh(report)

    from app.workers.tasks.reports import generate_report_task
    generate_report_task.delay(str(user.tenant_id), str(report.id))
    return report


def generate(db: Session, tenant_id: UUID, report_id: UUID) -> None:
    """Worker body. Immutable output: completed reports are never regenerated
    in place."""
    report = db.get(InvestigationReport, report_id)
    if report is None or report.tenant_id != tenant_id:
        return
    report.status = ReportStatus.GENERATING
    db.commit()
    try:
        case = cases_repository.get_by_id(db, tenant_id, report.case_id)
        sections, source_versions = build_sections(
            db, tenant_id, report.case_id, report.reviewer_conclusion)
        title = f"Investigation Report — {case.case_number} · {case.title}"

        if report.format == ReportFormat.DOCX:
            artifact = render_docx(title, sections)
            ext, mime = "docx", ("application/vnd.openxmlformats-officedocument"
                                 ".wordprocessingml.document")
        else:
            artifact = render_pdf(title, sections)
            ext, mime = "pdf", "application/pdf"

        sha = hashlib.sha256(artifact).hexdigest()
        key = f"{tenant_id}/{report.case_id}/reports/{report.id}.{ext}"
        get_object_store().put(settings.azure_blob_container_derived,
                               key, artifact, mime)

        report.sections = sections
        report.source_versions = source_versions
        report.storage_container = settings.azure_blob_container_derived
        report.storage_key = key
        report.sha256 = sha
        report.status = ReportStatus.COMPLETED
        audit_repository.record(
            db, tenant_id=tenant_id, case_id=report.case_id,
            actor_user_id=report.generated_by, action="report.generated",
            entity_type="report", entity_id=report.id,
            metadata={"sha256": sha, "format": report.format.value,
                      "reviewer_conclusion": report.includes_reviewer_conclusion})
        db.commit()
    except Exception as exc:
        db.rollback()
        report.status = ReportStatus.FAILED
        report.error_detail = str(exc)[:900]
        db.commit()


def _get_authorized(db: Session, user: User, report_id: UUID) -> InvestigationReport:
    report = db.get(InvestigationReport, report_id)
    if report is None or report.tenant_id != user.tenant_id:
        raise NotFoundError("Report not found")
    assert_case_access(db, user, report.case_id, CaseRole.VIEWER)
    return report


def list_for_case(db: Session, user: User, case_id: UUID) -> list[InvestigationReport]:
    assert_case_access(db, user, case_id, CaseRole.VIEWER)
    from sqlalchemy import select
    stmt = (select(InvestigationReport)
            .where(InvestigationReport.tenant_id == user.tenant_id,
                   InvestigationReport.case_id == case_id)
            .order_by(InvestigationReport.created_at.desc()))
    return list(db.scalars(stmt).all())


def get_report(db: Session, user: User, report_id: UUID) -> InvestigationReport:
    return _get_authorized(db, user, report_id)


def download(db: Session, user: User, report_id: UUID) -> ReportDownloadRead:
    report = _get_authorized(db, user, report_id)   # access re-validated at fetch
    if report.status != "completed" or not report.storage_key:
        raise NotFoundError("Report artifact is not available")
    url = get_object_store().read_reference(
        report.storage_container, report.storage_key, _DOWNLOAD_TTL)
    audit_repository.record(
        db, tenant_id=user.tenant_id, case_id=report.case_id,
        actor_user_id=user.id, action="report.downloaded",
        entity_type="report", entity_id=report.id)
    db.commit()
    return ReportDownloadRead(url=url, expires_in=_DOWNLOAD_TTL,
                              sha256=report.sha256)
```

## Step 6 — UPDATE `app/domains/cases/service.py` (legal hold)

In `delete_case`, before the soft delete:

```python
    if case.legal_hold:
        raise ConflictError("Case is under legal hold and cannot be deleted")
```

Same guard in any future document-delete path. Toggling `legal_hold` is a
`PATCH /cases/{id}` field reserved for `cases:access_all` holders — add to
`CaseUpdate`:

```python
    legal_hold: bool | None = None
```

and in `update_case`, before applying fields:

```python
    if "legal_hold" in data:
        held = rbac_service.get_user_permission_codes(db, current_user.id)
        if CASES_ACCESS_ALL.code not in held:
            raise PermissionDeniedError("Only an administrator can change legal hold")
```

## Step 7 — NEW `app/domains/reports/router.py`

```python
from uuid import UUID

from fastapi import APIRouter, Depends, status

from app.core.permissions import REPORTS_CREATE, REPORTS_READ
from app.db.models.user import User
from app.dependencies.auth import DbSession
from app.dependencies.authorization import require_case_access, require_permission
from app.domains.cases.enums import CaseRole
from app.domains.reports import service as report_service
from app.domains.reports.schemas import ReportCreate, ReportDownloadRead, ReportRead
from app.schemas.errors import ErrorResponse

router = APIRouter(tags=["reports"])

_ERR = {
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
}


@router.post("/cases/{case_id}/reports", response_model=ReportRead,
             status_code=status.HTTP_202_ACCEPTED, responses=_ERR)
def create_report(
    case_id: UUID,
    payload: ReportCreate,
    db: DbSession,
    _perm: User = require_permission(REPORTS_CREATE),
    current_user: User = Depends(require_case_access(CaseRole.VIEWER)),
) -> ReportRead:
    return report_service.request_report(db, current_user, case_id, payload)


@router.get("/cases/{case_id}/reports", response_model=list[ReportRead],
            responses=_ERR)
def list_reports(
    case_id: UUID,
    db: DbSession,
    _perm: User = require_permission(REPORTS_READ),
    current_user: User = Depends(require_case_access(CaseRole.VIEWER)),
) -> list[ReportRead]:
    return report_service.list_for_case(db, current_user, case_id)


@router.get("/reports/{report_id}", response_model=ReportRead, responses=_ERR)
def get_report(
    report_id: UUID,
    db: DbSession,
    current_user: User = require_permission(REPORTS_READ),
) -> ReportRead:
    return report_service.get_report(db, current_user, report_id)


@router.get("/reports/{report_id}/download", response_model=ReportDownloadRead,
            responses=_ERR)
def download_report(
    report_id: UUID,
    db: DbSession,
    current_user: User = require_permission(REPORTS_READ),
) -> ReportDownloadRead:
    return report_service.download(db, current_user, report_id)
```

Mount: `api_router.include_router(reports_router)`.

## Step 8 — NEW `app/workers/tasks/reports.py`

```python
import logging
from uuid import UUID

from app.db.database import SessionLocal
from app.domains.reports import service as report_service
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(name="reports.generate", time_limit=300)
def generate_report_task(tenant_id: str, report_id: str) -> None:
    db = SessionLocal()
    try:
        report_service.generate(db, UUID(tenant_id), UUID(report_id))
    finally:
        db.close()
```

## Step 9 — NEW migration `p8rep0014_phase8_reports_legal_hold.py`

```python
"""phase8 investigation_reports + legal_hold flags

Revision ID: p8rep0014
Revises: p7perm0013
Create Date: 2026-12-26
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "p8rep0014"
down_revision: Union[str, Sequence[str], None] = "p7perm0013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

report_format = sa.Enum("pdf", "docx", name="report_format")
report_status = sa.Enum("pending", "generating", "completed", "failed",
                        name="report_status")


def upgrade() -> None:
    op.create_table(
        "investigation_reports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("generated_by", sa.Uuid(), nullable=False),
        sa.Column("format", report_format, nullable=False),
        sa.Column("status", report_status, server_default="pending", nullable=False),
        sa.Column("storage_container", sa.String(100), nullable=True),
        sa.Column("storage_key", sa.String(1000), nullable=True),
        sa.Column("sections", postgresql.JSONB(), nullable=True),
        sa.Column("source_versions", postgresql.JSONB(), nullable=True),
        sa.Column("includes_reviewer_conclusion", sa.Boolean(),
                  server_default=sa.text("false"), nullable=False),
        sa.Column("reviewer_conclusion", sa.Text(), nullable=True),
        sa.Column("sha256", sa.String(64), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id", "case_id"],
                                ["cases.tenant_id", "cases.id"],
                                ondelete="CASCADE", name="fk_reports_tenant_case"),
        sa.ForeignKeyConstraint(["tenant_id", "generated_by"],
                                ["users.tenant_id", "users.id"],
                                name="fk_reports_tenant_generated_by"),
    )
    op.create_index("ix_reports_case_time", "investigation_reports",
                    ["case_id", "created_at"])

    op.add_column("cases", sa.Column("legal_hold", sa.Boolean(),
                  server_default=sa.text("false"), nullable=False))
    op.add_column("documents", sa.Column("legal_hold", sa.Boolean(),
                  server_default=sa.text("false"), nullable=False))


def downgrade() -> None:
    op.drop_column("documents", "legal_hold")
    op.drop_column("cases", "legal_hold")
    op.drop_table("investigation_reports")
    report_status.drop(op.get_bind(), checkfirst=True)
    report_format.drop(op.get_bind(), checkfirst=True)
```

## Step 10 — NEW migration `p8perm0015_phase8_report_permissions.py`

```python
"""phase8 report permissions

Revision ID: p8perm0015
Revises: p8rep0014
Create Date: 2026-12-26
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "p8perm0015"
down_revision: Union[str, Sequence[str], None] = "p8rep0014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PERMISSIONS = [
    ("reports", "create", "Generate investigation reports"),
    ("reports", "read", "Download investigation reports"),
]
GRANTS = {
    "Admin": [("reports", "create"), ("reports", "read")],
    "Manager": [("reports", "create"), ("reports", "read")],
    "Reviewer": [("reports", "read")],
    "Viewer": [("reports", "read")],
}


def upgrade() -> None:
    conn = op.get_bind()
    for r, a, d in PERMISSIONS:
        conn.execute(sa.text(
            """INSERT INTO permissions (id, resource, action, description)
               VALUES (gen_random_uuid(), :r, :a, :d)
               ON CONFLICT (resource, action) DO NOTHING"""),
            {"r": r, "a": a, "d": d})
    for name, pairs in GRANTS.items():
        for r, a in pairs:
            conn.execute(sa.text(
                """INSERT INTO role_permissions (role_id, permission_id)
                   SELECT ro.id, p.id FROM roles ro
                   JOIN permissions p ON p.resource = :r AND p.action = :a
                   WHERE ro.name = :n ON CONFLICT DO NOTHING"""),
                {"n": name, "r": r, "a": a})


def downgrade() -> None:
    conn = op.get_bind()
    for r, a, _ in PERMISSIONS:
        conn.execute(sa.text(
            "DELETE FROM permissions WHERE resource = :r AND action = :a"),
            {"r": r, "a": a})
```

---

## 11. Production hardening checklist (actionable, per area)

### Security
- [ ] `access_token_expire_minutes: 15`, `refresh_token_expire_days: 30` in prod `.env`
- [ ] Secrets to **Azure Key Vault** (secret_key, storage connection string, Pinecone key, LLM endpoints) — env vars only reference vault-injected values
- [ ] Replace the EICAR-stub `scan_file_or_raise` with a real AV engine (e.g. ClamAV sidecar); keep the stub's reject-and-audit contract
- [ ] Audit the full route surface: every case-scoped route has BOTH gates (grep for routes missing `require_permission`)
- [ ] Rate limiting on auth + upload endpoints (reverse proxy level)
- [ ] TLS everywhere; Azure Blob SSE on; Postgres encrypted storage
- [ ] No document content or credentials in logs (grep the log calls; chunk text is never logged)

### Observability
- [ ] Structured logs keyed by `document_id` / `job_id` / `analysis_run_id` (the worker logs already carry them — forward to your aggregator)
- [ ] Metrics: processing duration & failure rate, OCR confidence distribution, queue depth, LLM/Pinecone failures, token usage, review turnaround
- [ ] The existing `request_id` middleware ties API logs to audit rows

### Reliability
- [ ] Jobs idempotent (keyed per phase — verify by double-running each task)
- [ ] `acks_late` + bounded retries already configured; classify new exceptions as retryable/terminal as they appear
- [ ] Commit-then-enqueue everywhere (grep `enqueue` calls: all after `db.commit()`)
- [ ] Orphan-blob reconciliation sweep: list originals/derived objects without a matching DB row, report weekly (storage cost + hygiene)
- [ ] Consider a transactional outbox for commit+enqueue if at-least-once enqueue must survive process death

### Retention & legal hold
- [ ] `legal_hold` guards on case delete (step 6) and any document delete path
- [ ] Retention policy documented: originals = case lifetime + 7y; derived regenerable 18m; AI conversations 12m
- [ ] Timestamps: store UTC (already `timezone=True` everywhere), render local in the client

### Forensic evaluation
- [ ] Run the labeled corpus (`Downloads/forensic-test-docs`, manifest.csv) end-to-end; record precision/recall/false-positive rate **per detector and per rule**
- [ ] Feed thresholds back into `analysis_rules.default_config` / `tenant_rule_configs`
- [ ] Document unsupported file types and "no reliable conclusion" cases in the user-facing docs

## 12. Tests & acceptance

- **Report:** generated DOCX contains only authoritative data + hashes;
  `sections` snapshot persisted; `source_versions` lists engine/ruleset/algorithm;
  provisional conclusion labeled when no reviewer text; artifact sha matches
  download; download re-validates access + audits.
- **Legal hold:** held case → delete returns 409; only access_all can toggle.
- **End-to-end acceptance (the full diagram, plate 11):** create case → upload
  invoice + supporting docs → processed → fields with provenance → forensic +
  financial + risk → findings → reviewer disposition → indexed → grounded Q&A
  with citations → read-only agent summary → report generated and downloaded.
  Tenant isolation, evidence immutability, audit completeness and retry
  behavior verified; graceful behavior when OCR fails, fields are missing, only
  one version exists, detectors are inconclusive, or indexing is delayed.
```
