# Phase 5 — Human Review
## Complete implementation guide (copy-paste ready)

> **Rewritten 2026-12-26.** Primary source: workflow diagram plate 08 — the
> reviewer's recorded decision (not the model, not the rule) is the
> investigative disposition. The status change + the append-only review row +
> the audit event are **one transaction**.
>
> **Prerequisites:** Phase 4 (`findings`, `finding_evidence`).

---

## 0. Folder structure

```
app/
├─ core/permissions.py                       # UPDATE (step 1)
├─ db/models/__init__.py                     # UPDATE (register FindingReview)
├─ domains/findings/                         # NEW
│  ├─ __init__.py                            # (empty)
│  ├─ models.py                              # step 2
│  ├─ schemas.py                             # step 3
│  ├─ repository.py                          # step 4
│  ├─ service.py                             # step 5
│  └─ router.py                              # step 6
alembic/versions/
├─ p5rev0008_phase5_finding_reviews.py       # step 7
└─ p5perm0009_phase5_review_permission.py    # step 8
```

> The `Finding` model itself stays in `app/domains/financial/models.py`
> (created in Phase 4); this phase ADDS two columns to it and builds the
> review workflow around it.

## Step 1 — UPDATE `app/core/permissions.py`

```python
FINDINGS_REVIEW = PermissionDef("findings", "review", "Record review decisions on findings")
```

Append `FINDINGS_REVIEW` to `ALL_PERMISSIONS`. `SYSTEM_ROLES`: add it to
**Admin** (already has all) and **Reviewer** — this is the Reviewer role's
distinguishing permission. Managers read findings; they review them only if a
tenant admin grants it explicitly.

## Step 2 — Models

**UPDATE `app/domains/financial/models.py`** — add to the `Finding` class
(below `status`):

```python
    last_reviewed_by: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
```

and to `Finding.__table_args__` add the actor composite FK:

```python
        ForeignKeyConstraint(
            ["tenant_id", "last_reviewed_by"], ["users.tenant_id", "users.id"],
            name="fk_findings_tenant_last_reviewed_by"),
```

**NEW `app/domains/findings/models.py`:**

```python
"""Append-only review trail. No update or delete code path exists -- a
decision, once recorded, is permanent history; corrections are NEW rows."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint, Index, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base
from app.domains.cases.enums import enum_column
from app.domains.financial.enums import FindingStatus


class FindingReview(Base):
    __tablename__ = "finding_reviews"

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "case_id"], ["cases.tenant_id", "cases.id"],
            ondelete="CASCADE", name="fk_finding_reviews_tenant_case"),
        ForeignKeyConstraint(
            ["tenant_id", "reviewer_id"], ["users.tenant_id", "users.id"],
            name="fk_finding_reviews_tenant_reviewer"),
        Index("ix_finding_reviews_finding_time", "finding_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    case_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    finding_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("findings.id", ondelete="CASCADE"), nullable=False)
    reviewer_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    prior_status: Mapped[FindingStatus] = mapped_column(
        enum_column(FindingStatus, "finding_status"), nullable=False)
    new_status: Mapped[FindingStatus] = mapped_column(
        enum_column(FindingStatus, "finding_status"), nullable=False)
    comment: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)
```

Register `FindingReview` in `app/db/models/__init__.py`.

## Step 3 — NEW `app/domains/findings/schemas.py`

```python
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domains.financial.enums import FindingStatus
from app.domains.financial.schemas import FindingEvidenceRead, FindingRead


class ReviewDecision(BaseModel):
    new_status: FindingStatus
    comment: str = Field(min_length=1, max_length=5000)

    @field_validator("comment")
    @classmethod
    def strip_comment(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("comment cannot be blank")
        return v


class FindingReviewRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    reviewer_id: UUID
    prior_status: FindingStatus
    new_status: FindingStatus
    comment: str
    created_at: datetime


class FindingDetailRead(FindingRead):
    evidence: list[FindingEvidenceRead] = []
    last_reviewed_by: UUID | None = None
    last_reviewed_at: datetime | None = None
```

## Step 4 — NEW `app/domains/findings/repository.py`

```python
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domains.findings.models import FindingReview


def create(db: Session, review: FindingReview) -> FindingReview:
    """Append-only: this module deliberately has NO update/delete."""
    db.add(review)
    db.flush()
    return review


def list_for_finding(db: Session, tenant_id: UUID,
                     finding_id: UUID) -> list[FindingReview]:
    stmt = (
        select(FindingReview)
        .where(FindingReview.tenant_id == tenant_id,
               FindingReview.finding_id == finding_id)
        .order_by(FindingReview.created_at)
    )
    return list(db.scalars(stmt).all())
```

## Step 5 — NEW `app/domains/findings/service.py`

```python
"""Review workflow. Legal transitions (diagram plate 08):

    pending_review -> confirmed | false_positive | explained | inconclusive
    any disposition -> pending_review            (explicit reopen)

Review row + finding status + audit event commit together."""

from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError
from app.db.models.user import User
from app.dependencies.authorization import assert_case_access
from app.domains.audit import repository as audit_repository
from app.domains.cases.enums import CaseRole
from app.domains.financial import repository as financial_repository
from app.domains.financial.enums import FindingStatus
from app.domains.financial.models import Finding
from app.domains.findings import repository as reviews_repository
from app.domains.findings.models import FindingReview
from app.domains.findings.schemas import ReviewDecision

_DISPOSITIONS = {
    FindingStatus.CONFIRMED, FindingStatus.FALSE_POSITIVE,
    FindingStatus.EXPLAINED, FindingStatus.INCONCLUSIVE,
}


def _assert_legal_transition(prior: FindingStatus, new: FindingStatus) -> None:
    if new == prior:
        raise ConflictError("Finding is already in that status")
    if prior == FindingStatus.PENDING_REVIEW and new in _DISPOSITIONS:
        return
    if prior in _DISPOSITIONS and new == FindingStatus.PENDING_REVIEW:
        return  # explicit reopen
    raise ConflictError(
        f"Illegal review transition: {prior.value} -> {new.value}")


def get_finding_authorized(db: Session, current_user: User,
                           finding_id: UUID,
                           min_role: CaseRole = CaseRole.VIEWER) -> Finding:
    finding = financial_repository.get_finding(
        db, current_user.tenant_id, finding_id)
    if finding is None:
        raise NotFoundError("Finding not found")
    assert_case_access(db, current_user, finding.case_id, min_role)
    return finding


def record_review(db: Session, current_user: User, finding_id: UUID,
                  decision: ReviewDecision) -> Finding:
    # Case gate: reviewing needs case role >= REVIEWER (plus the tenant
    # permission findings:review enforced at the router).
    finding = get_finding_authorized(db, current_user, finding_id,
                                     min_role=CaseRole.REVIEWER)
    _assert_legal_transition(finding.status, decision.new_status)

    try:
        reviews_repository.create(db, FindingReview(
            tenant_id=current_user.tenant_id,
            case_id=finding.case_id,
            finding_id=finding.id,
            reviewer_id=current_user.id,
            prior_status=finding.status,
            new_status=decision.new_status,
            comment=decision.comment,
        ))
        finding.status = decision.new_status
        finding.last_reviewed_by = current_user.id
        finding.last_reviewed_at = func.now()

        audit_repository.record(
            db, tenant_id=current_user.tenant_id, case_id=finding.case_id,
            actor_user_id=current_user.id, action="finding.reviewed",
            entity_type="finding", entity_id=finding.id,
            metadata={"from": finding.status.value
                      if isinstance(finding.status, FindingStatus) else str(finding.status),
                      "to": decision.new_status.value})
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(finding)
    return finding


def review_history(db: Session, current_user: User,
                   finding_id: UUID) -> list[FindingReview]:
    finding = get_finding_authorized(db, current_user, finding_id)
    return reviews_repository.list_for_finding(
        db, current_user.tenant_id, finding.id)
```

## Step 6 — NEW `app/domains/findings/router.py`

```python
from uuid import UUID

from fastapi import APIRouter, status

from app.core.permissions import FINDINGS_READ, FINDINGS_REVIEW
from app.db.models.user import User
from app.dependencies.auth import DbSession
from app.dependencies.authorization import require_permission
from app.domains.findings import service as review_service
from app.domains.findings.schemas import (
    FindingDetailRead, FindingReviewRead, ReviewDecision,
)
from app.schemas.errors import ErrorResponse

router = APIRouter(prefix="/findings", tags=["findings"])

_ERR = {
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
}
_CONFLICT = {status.HTTP_409_CONFLICT: {"model": ErrorResponse}}


@router.get("/{finding_id}", response_model=FindingDetailRead, responses=_ERR)
def get_finding(
    finding_id: UUID,
    db: DbSession,
    current_user: User = require_permission(FINDINGS_READ),
) -> FindingDetailRead:
    return review_service.get_finding_authorized(db, current_user, finding_id)


@router.post("/{finding_id}/review", response_model=FindingDetailRead,
             responses=_ERR | _CONFLICT)
def review_finding(
    finding_id: UUID,
    decision: ReviewDecision,
    db: DbSession,
    current_user: User = require_permission(FINDINGS_REVIEW),
) -> FindingDetailRead:
    return review_service.record_review(db, current_user, finding_id, decision)


@router.get("/{finding_id}/history", response_model=list[FindingReviewRead],
            responses=_ERR)
def finding_history(
    finding_id: UUID,
    db: DbSession,
    current_user: User = require_permission(FINDINGS_READ),
) -> list[FindingReviewRead]:
    return review_service.review_history(db, current_user, finding_id)
```

Mount: `api_router.include_router(findings_router)`.

## Step 7 — NEW migration `p5rev0008_phase5_finding_reviews.py`

```python
"""phase5 finding reviews + review columns on findings

Revision ID: p5rev0008
Revises: p4perm0007
Create Date: 2026-12-26
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "p5rev0008"
down_revision: Union[str, Sequence[str], None] = "p4perm0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

finding_status = postgresql.ENUM(name="finding_status", create_type=False)


def upgrade() -> None:
    op.add_column("findings", sa.Column("last_reviewed_by", sa.Uuid(), nullable=True))
    op.add_column("findings", sa.Column("last_reviewed_at",
                                        sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key(
        "fk_findings_tenant_last_reviewed_by", "findings", "users",
        ["tenant_id", "last_reviewed_by"], ["tenant_id", "id"])

    op.create_table(
        "finding_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("finding_id", sa.Uuid(),
                  sa.ForeignKey("findings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reviewer_id", sa.Uuid(), nullable=False),
        sa.Column("prior_status", finding_status, nullable=False),
        sa.Column("new_status", finding_status, nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id", "case_id"],
                                ["cases.tenant_id", "cases.id"],
                                ondelete="CASCADE",
                                name="fk_finding_reviews_tenant_case"),
        sa.ForeignKeyConstraint(["tenant_id", "reviewer_id"],
                                ["users.tenant_id", "users.id"],
                                name="fk_finding_reviews_tenant_reviewer"),
    )
    op.create_index("ix_finding_reviews_finding_time", "finding_reviews",
                    ["finding_id", "created_at"])


def downgrade() -> None:
    op.drop_table("finding_reviews")
    op.drop_constraint("fk_findings_tenant_last_reviewed_by", "findings",
                       type_="foreignkey")
    op.drop_column("findings", "last_reviewed_at")
    op.drop_column("findings", "last_reviewed_by")
```

## Step 8 — NEW migration `p5perm0009_phase5_review_permission.py`

```python
"""phase5 findings:review permission

Revision ID: p5perm0009
Revises: p5rev0008
Create Date: 2026-12-26
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "p5perm0009"
down_revision: Union[str, Sequence[str], None] = "p5rev0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text(
        """INSERT INTO permissions (id, resource, action, description)
           VALUES (gen_random_uuid(), 'findings', 'review',
                   'Record review decisions on findings')
           ON CONFLICT (resource, action) DO NOTHING"""))
    for role_name in ("Admin", "Reviewer"):
        conn.execute(sa.text(
            """INSERT INTO role_permissions (role_id, permission_id)
               SELECT r.id, p.id FROM roles r
               JOIN permissions p ON p.resource = 'findings' AND p.action = 'review'
               WHERE r.name = :n ON CONFLICT DO NOTHING"""), {"n": role_name})


def downgrade() -> None:
    op.get_bind().execute(sa.text(
        "DELETE FROM permissions WHERE resource = 'findings' AND action = 'review'"))
```

---

## 9. Validations

| Rule | Where | On failure |
|---|---|---|
| comment required, 1–5000 chars, non-blank | schema | 422 |
| transition legal (pending ↔ dispositions only) | service | 409 |
| tenant perm `findings:review` | router gate 1 | 403 |
| case role ≥ REVIEWER | `assert_case_access` gate 2 | 403 (member) / 404 (non-member) |
| review rows immutable | repository has no update/delete | — |
| review + status + audit atomic | one transaction in `record_review` | rollback on any failure |

## 10. Tests & acceptance

- **Unit:** every legal/illegal transition pair; blank comment → 422; same
  status → 409.
- **Integration:** review a pending finding → status changes, review row AND
  audit row exist in the same transaction (kill between → neither persists);
  reopen → back to `pending_review` with full trail; history ordered by time.
- **Security:** Viewer-level case member with `findings:review` tenant perm →
  403 (case rank too low); member without the tenant perm → 403; non-member →
  404; cross-tenant finding → 404.
- **Acceptance:** a Reviewer opens FND (sees evidence + expected/observed),
  records `confirmed` with a comment; `GET /findings/{id}/history` shows the
  decision with reviewer, prior → new, timestamp.
```
