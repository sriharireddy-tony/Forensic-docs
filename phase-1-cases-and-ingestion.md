# Phase 1 — Cases finish-up, Audit, Documents & Ingestion
## Complete implementation guide (copy-paste ready)

> **Updated 2026-12-26.** This document contains the **full code for every file**
> Phase 1 touches, in implementation order, written to match the repo's real
> conventions (`CurrentUser`/`DbSession` aliases, domain errors instead of
> `HTTPException`, module-function repositories/services, `*Read` schemas,
> `Page[T]` + `skip/limit`, composite actor FKs, append-only audit).
> Work top-to-bottom; each step compiles against the steps before it.
> Architecture context: `00-conventions.md` + `forensic-dip-workflow-diagrams.html`
> (plates 02–04). Gap rationale: `IMPLEMENTATION-STATUS.md` (P1–P14).

---

## 0. Target folder structure

```
app/
├─ core/
│  ├─ config.py                      # UPDATE  (step 13)
│  ├─ exceptions.py                  # UPDATE  (step 3)
│  ├─ error_handlers.py              # UPDATE  (step 3)
│  ├─ permissions.py                 # REPLACE (step 2)
│  └─ storage/                       # NEW     (step 14)
│     ├─ __init__.py
│     ├─ base.py
│     └─ azure_blob.py
├─ dependencies/
│  └─ authorization.py               # REPLACE (step 4)
├─ db/models/
│  ├─ __init__.py                    # UPDATE  (step 5)
│  └─ case_member.py                 # REPLACE (step 5)
├─ domains/
│  ├─ cases/
│  │  ├─ enums.py                    # NEW     (step 1)
│  │  ├─ models.py                   # REPLACE (step 5)
│  │  ├─ schemas.py                  # REPLACE (step 6)
│  │  ├─ repository.py               # REPLACE (step 7)
│  │  ├─ service.py                  # REPLACE (step 9)
│  │  └─ router.py                   # REPLACE (step 10)
│  ├─ audit/                         # NEW     (step 8)
│  │  ├─ __init__.py                 #   (empty file)
│  │  ├─ models.py
│  │  ├─ schemas.py
│  │  └─ repository.py
│  └─ documents/                     # NEW     (steps 15–19)
│     ├─ __init__.py                 #   (empty file)
│     ├─ enums.py
│     ├─ utils.py
│     ├─ tasks.py
│     ├─ models.py
│     ├─ schemas.py
│     ├─ repository.py
│     ├─ service.py
│     └─ router.py
├─ api/v1/__init__.py                # UPDATE  (step 11)
└─ main.py                           # UPDATE  (step 11)
alembic/versions/
├─ a1p1audit0001_phase1_audit_events.py          # NEW (step 12)
├─ d0p1docs0002_phase1_documents_versions.py     # NEW (step 20)
└─ 5eedp1perm0003_phase1_documents_permissions.py# NEW (step 21)
pyproject.toml                       # UPDATE  (step 22)
.env                                 # UPDATE  (step 22)
```

---

# PART A — Cases finish-up (fixes P1–P14)

## Step 1 — NEW `app/domains/cases/enums.py`

Single home for the case enums (fixes the duplicate `CaseRole`, P10) plus the
role ranking and legal status transitions.

```python
"""Case enums, role ranking, and status transitions.

Single source of truth: models, authorization, schemas and services all import
from here. Defining CaseRole twice (as the codebase briefly did) means two
enums that can silently drift -- one home, imported everywhere.
"""

from enum import StrEnum

from sqlalchemy import Enum as SQLEnum


class CasePriority(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class CaseStatus(StrEnum):
    OPEN = "open"
    IN_REVIEW = "in_review"
    CLOSED = "closed"
    ARCHIVED = "archived"


class CaseRole(StrEnum):
    OWNER = "owner"
    MANAGER = "manager"
    REVIEWER = "reviewer"
    VIEWER = "viewer"


# Higher rank = more authority inside a case. Used by require_case_access.
ROLE_RANK: dict[CaseRole, int] = {
    CaseRole.VIEWER: 1,
    CaseRole.REVIEWER: 2,
    CaseRole.MANAGER: 3,
    CaseRole.OWNER: 4,
}

# Legal case-status transitions, enforced by the service (illegal -> 409).
# ARCHIVED is terminal for everyone except holders of cases:access_all,
# who may reopen it to OPEN (checked in the service).
ALLOWED_STATUS_TRANSITIONS: dict[CaseStatus, set[CaseStatus]] = {
    CaseStatus.OPEN: {CaseStatus.IN_REVIEW, CaseStatus.CLOSED, CaseStatus.ARCHIVED},
    CaseStatus.IN_REVIEW: {CaseStatus.OPEN, CaseStatus.CLOSED},
    CaseStatus.CLOSED: {CaseStatus.ARCHIVED, CaseStatus.OPEN},
    CaseStatus.ARCHIVED: set(),
}


def enum_column(enum_class, name: str) -> SQLEnum:
    """SQLEnum that persists the lowercase member VALUE, not the member name.

    Same convention as UserStatus / TenantStatus.
    """
    return SQLEnum(
        enum_class,
        name=name,
        values_callable=lambda enum: [item.value for item in enum],
    )
```

## Step 2 — REPLACE `app/core/permissions.py`

Adds `documents:*`, corrects `SYSTEM_ROLES` (P2): only **Admin** holds
`cases:access_all`; Reviewer is a reader (its distinguishing
`findings:review` arrives in Phase 5).

```python
"""The permission catalog: every action this codebase can perform.

Single source of truth. The seed data migrations read this list, and
require_permission() references these constants -- so a typo is an
ImportError at startup rather than a silent 403 in production.
"""

from typing import NamedTuple


class PermissionDef(NamedTuple):
    resource: str
    action: str
    description: str

    @property
    def code(self) -> str:
        return f"{self.resource}:{self.action}"


USERS_CREATE = PermissionDef("users", "create", "Create users in the tenant")
USERS_READ = PermissionDef("users", "read", "View users in the tenant")
USERS_UPDATE = PermissionDef("users", "update", "Modify users in the tenant")
USERS_DELETE = PermissionDef("users", "delete", "Remove users from the tenant")

ROLES_CREATE = PermissionDef("roles", "create", "Create roles")
ROLES_READ = PermissionDef("roles", "read", "View roles")
ROLES_UPDATE = PermissionDef("roles", "update", "Modify roles and their permissions")
ROLES_DELETE = PermissionDef("roles", "delete", "Delete roles")

PERMISSIONS_READ = PermissionDef("permissions", "read", "View the permission catalog")

TENANTS_READ = PermissionDef("tenants", "read", "View the current tenant")
TENANTS_UPDATE = PermissionDef("tenants", "update", "Modify the current tenant")

CASES_CREATE = PermissionDef("cases", "create", "Create investigation cases")
CASES_READ = PermissionDef("cases", "read", "View cases the user is a member of")
CASES_UPDATE = PermissionDef("cases", "update", "Modify case details")
CASES_DELETE = PermissionDef("cases", "delete", "Archive/soft-delete a case")
CASES_MANAGE_MEMBERS = PermissionDef("cases", "manage_members", "Add/remove case members")
CASES_ACCESS_ALL = PermissionDef("cases", "access_all", "Access every case in the tenant (admin)")

DOCUMENTS_CREATE = PermissionDef("documents", "create", "Upload documents to a case")
DOCUMENTS_READ = PermissionDef("documents", "read", "View documents and extracted data")
DOCUMENTS_UPDATE = PermissionDef("documents", "update", "Retry processing / update metadata")
DOCUMENTS_DELETE = PermissionDef("documents", "delete", "Soft-delete a document")

ALL_PERMISSIONS: tuple[PermissionDef, ...] = (
    USERS_CREATE, USERS_READ, USERS_UPDATE, USERS_DELETE,
    ROLES_CREATE, ROLES_READ, ROLES_UPDATE, ROLES_DELETE,
    PERMISSIONS_READ,
    TENANTS_READ, TENANTS_UPDATE,
    CASES_CREATE, CASES_READ, CASES_UPDATE, CASES_DELETE,
    CASES_MANAGE_MEMBERS, CASES_ACCESS_ALL,
    DOCUMENTS_CREATE, DOCUMENTS_READ, DOCUMENTS_UPDATE, DOCUMENTS_DELETE,
)

# Roles created automatically for every new tenant at registration.
#
# Need-to-know: cases:access_all belongs to Admin ONLY. A Manager works the
# cases they are a member of; a Reviewer reads and (from Phase 5) records
# review decisions; a Viewer only reads. Granting access_all more widely
# silently turns case membership into decoration.
SYSTEM_ROLES: dict[str, tuple[PermissionDef, ...]] = {
    "Admin": ALL_PERMISSIONS,
    "Manager": (
        USERS_CREATE, USERS_READ, USERS_UPDATE, ROLES_READ, TENANTS_READ,
        CASES_CREATE, CASES_READ, CASES_UPDATE, CASES_DELETE, CASES_MANAGE_MEMBERS,
        DOCUMENTS_CREATE, DOCUMENTS_READ, DOCUMENTS_UPDATE, DOCUMENTS_DELETE,
    ),
    "Reviewer": (
        USERS_READ, ROLES_READ, TENANTS_READ,
        CASES_READ, DOCUMENTS_READ,
        # Phase 5 adds FINDINGS_READ + FINDINGS_REVIEW here.
    ),
    "Viewer": (
        USERS_READ, ROLES_READ, TENANTS_READ,
        CASES_READ, DOCUMENTS_READ,
    ),
}

ADMIN_ROLE_NAME = "Admin"
```

## Step 3 — UPDATE `app/core/exceptions.py` and `app/core/error_handlers.py`

**Append to the bottom of `app/core/exceptions.py`:**

```python
class InvalidUploadError(AppError):
    """An uploaded file failed validation (type, content, malware scan)."""

    code = "invalid_upload"


class FileTooLargeError(AppError):
    """An uploaded file exceeds the configured size limit."""

    code = "file_too_large"
```

**In `app/core/error_handlers.py`** — add `FileTooLargeError` to the import
from `app.core.exceptions`, and add one entry to `STATUS_BY_ERROR`:

```python
STATUS_BY_ERROR: dict[type[AppError], int] = {
    NotFoundError: status.HTTP_404_NOT_FOUND,
    ConflictError: status.HTTP_409_CONFLICT,
    UnauthorizedError: status.HTTP_401_UNAUTHORIZED,
    PermissionDeniedError: status.HTTP_403_FORBIDDEN,
    FileTooLargeError: status.HTTP_413_CONTENT_TOO_LARGE,   # NEW
}
```

(`InvalidUploadError` needs no entry: the MRO fallback already maps unknown
`AppError`s to 400.)

## Step 4 — REPLACE `app/dependencies/authorization.py`

Fixes: duplicate imports removed (P12), **404 anti-enumeration** (P4 — a
non-member cannot tell an existing case from a nonexistent one), domain errors
instead of `HTTPException`, shared `assert_case_access` helper for routes keyed
by `document_id`/`finding_id` (used from Part C onward).

```python
"""Authorization: is this caller allowed to do this?

Two independent gates protect every case-scoped route:

  gate 1  require_permission(CASES_READ)        -- may this ROLE act at all?
  gate 2  require_case_access(case_id, role)    -- may this USER touch THIS case?

``require_permission`` is a dependency FACTORY -- calling it returns a
dependency closed over the permission code, used as a parameter default:

    current_user: User = require_permission(USERS_DELETE)

``require_case_access`` reads ``case_id`` from the path and is wrapped at the
call site:

    current_user: User = Depends(require_case_access(CaseRole.MANAGER))

Routes keyed by something else (document_id, finding_id, ...) resolve the
owning case in the service and call ``assert_case_access`` directly.
"""

from collections.abc import Callable
from uuid import UUID

from fastapi import Depends, Path
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, PermissionDeniedError
from app.core.permissions import CASES_ACCESS_ALL, PermissionDef
from app.db.database import get_db
from app.db.models.case_member import CaseMember
from app.db.models.user import User
from app.dependencies.auth import get_current_user
from app.domains.cases.enums import ROLE_RANK, CaseRole
from app.domains.cases.models import Case
from app.services import rbac_service


def require_permission(permission: PermissionDef | str) -> Depends:
    """Build a dependency that denies the request without `permission`."""
    code = permission.code if isinstance(permission, PermissionDef) else permission

    def dependency(
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        if not rbac_service.user_has_permission(db, current_user.id, code):
            raise PermissionDeniedError(f"Missing required permission: {code}")
        return current_user

    return Depends(dependency)


def require_any_permission(*permissions: PermissionDef | str) -> Depends:
    """Allow the request if the caller holds ANY of the listed permissions."""
    codes = {p.code if isinstance(p, PermissionDef) else p for p in permissions}

    def dependency(
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        held = rbac_service.get_user_permission_codes(db, current_user.id)
        if not (held & codes):
            raise PermissionDeniedError(
                f"Missing any of the required permissions: {', '.join(sorted(codes))}"
            )
        return current_user

    return Depends(dependency)


def assert_case_access(
    db: Session,
    user: User,
    case_id: UUID,
    min_role: CaseRole = CaseRole.VIEWER,
) -> Case:
    """The case gate as a plain function, callable from services.

    Anti-enumeration: a nonexistent case and an existing case the caller is
    not a member of raise the SAME NotFoundError, so case IDs cannot be
    probed. 403 is reserved for members whose case role is too low.
    Returns the Case so callers don't have to load it twice.
    """
    case = (
        db.query(Case)
        .filter(
            Case.id == case_id,
            Case.tenant_id == user.tenant_id,
            Case.deleted_at.is_(None),
        )
        .first()
    )
    if case is None:
        raise NotFoundError("Case not found")

    # Tenant-wide override (Admin).
    held = rbac_service.get_user_permission_codes(db, user.id)
    if CASES_ACCESS_ALL.code in held:
        return case

    membership = (
        db.query(CaseMember)
        .filter(
            CaseMember.tenant_id == user.tenant_id,
            CaseMember.case_id == case_id,
            CaseMember.user_id == user.id,
        )
        .first()
    )
    if membership is None:
        # Deliberately identical to the nonexistent-case message.
        raise NotFoundError("Case not found")

    if ROLE_RANK[membership.case_role] < ROLE_RANK[min_role]:
        raise PermissionDeniedError("Insufficient case permissions")

    return case


def require_case_access(
    min_role: CaseRole = CaseRole.VIEWER,
) -> Callable[..., User]:
    """Dependency factory for routes with ``case_id`` in the path."""

    def dependency(
        case_id: UUID = Path(...),
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        assert_case_access(db, current_user, case_id, min_role)
        return current_user

    return dependency
```

## Step 5 — Models: REPLACE `app/domains/cases/models.py`, `app/db/models/case_member.py`, UPDATE `app/db/models/__init__.py`

**`app/domains/cases/models.py`** (same table as today — only the enum
definitions move out; no migration needed):

```python
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base
from app.db.models.mixins import SoftDeleteMixin, TimestampMixin
from app.domains.cases.enums import CasePriority, CaseStatus, enum_column

if TYPE_CHECKING:
    from app.db.models.case_member import CaseMember


class Case(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "cases"

    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_cases_tenant_id_id"),
        # Prevent duplicate active case numbers per tenant.
        Index(
            "uq_cases_tenant_case_number_active",
            "tenant_id",
            "case_number",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_cases_tenant_status", "tenant_id", "status"),
        # Actor columns use composite FKs: a cross-tenant creator/manager is
        # rejected by the database, not just by application discipline.
        ForeignKeyConstraint(
            ["tenant_id", "created_by"],
            ["users.tenant_id", "users.id"],
            name="fk_cases_tenant_created_by",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assigned_manager_id"],
            ["users.tenant_id", "users.id"],
            name="fk_cases_tenant_assigned_manager",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    case_number: Mapped[str] = mapped_column(String(50), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    case_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    priority: Mapped[CasePriority] = mapped_column(
        enum_column(CasePriority, "case_priority"),
        nullable=False,
        server_default=CasePriority.MEDIUM.value,
    )
    status: Mapped[CaseStatus] = mapped_column(
        enum_column(CaseStatus, "case_status"),
        nullable=False,
        server_default=CaseStatus.OPEN.value,
    )
    created_by: Mapped[uuid.UUID] = mapped_column(nullable=False)
    assigned_manager_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)

    members: Mapped[list["CaseMember"]] = relationship(
        "CaseMember",
        back_populates="case",
    )
```

**`app/db/models/case_member.py`** (duplicate enum removed — P10):

```python
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKeyConstraint, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base
from app.db.models.mixins import TimestampMixin
from app.domains.cases.enums import CaseRole, enum_column

if TYPE_CHECKING:
    from app.domains.cases.models import Case


class CaseMember(TimestampMixin, Base):
    __tablename__ = "case_members"

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "case_id"],
            ["cases.tenant_id", "cases.id"],
            ondelete="CASCADE",
            name="fk_case_members_tenant_case",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_case_members_tenant_user",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "added_by"],
            ["users.tenant_id", "users.id"],
            name="fk_case_members_tenant_added_by",
        ),
        Index("ix_case_members_tenant_user", "tenant_id", "user_id"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, nullable=False)
    case_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, nullable=False)
    case_role: Mapped[CaseRole] = mapped_column(
        enum_column(CaseRole, "case_role"),
        server_default=CaseRole.VIEWER.value,
        nullable=False,
    )
    added_by: Mapped[uuid.UUID | None] = mapped_column(nullable=True)

    case: Mapped["Case"] = relationship("Case", back_populates="members")
```

**`app/db/models/__init__.py`** (final version for the end of Phase 1 — the
`AuditEvent`/`Document` imports become valid in steps 8 and 17; add them when
you reach those steps):

```python
"""Import every model here so it registers itself on Base.metadata.

Alembic's autogenerate only sees tables whose modules have been imported.
A model missing from this list is silently absent from migrations.
"""

from app.db.models.associations import role_permissions, user_roles
from app.db.models.case_member import CaseMember
from app.db.models.permission import Permission
from app.db.models.refresh_token import RefreshToken
from app.db.models.role import Role
from app.db.models.tenant import Tenant, TenantStatus
from app.db.models.user import User, UserStatus
from app.domains.audit.models import AuditEvent
from app.domains.cases.models import Case
from app.domains.documents.models import Document, DocumentVersion

__all__ = [
    "AuditEvent",
    "Case",
    "CaseMember",
    "Document",
    "DocumentVersion",
    "Permission",
    "RefreshToken",
    "Role",
    "Tenant",
    "TenantStatus",
    "User",
    "UserStatus",
    "role_permissions",
    "user_roles",
]
```

## Step 6 — REPLACE `app/domains/cases/schemas.py`

`CaseResponse` → `CaseRead` (repo convention), `title` max 255 (matches the
column), `status` added to `CaseUpdate`, timestamps added, member schemas.

```python
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domains.cases.enums import CasePriority, CaseRole, CaseStatus


class CaseCreate(BaseModel):
    case_number: str = Field(min_length=1, max_length=50)
    title: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=10_000)
    case_type: str | None = Field(default=None, max_length=50)
    priority: CasePriority = CasePriority.MEDIUM
    assigned_manager_id: UUID | None = None

    @field_validator("case_number")
    @classmethod
    def strip_case_number(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("case_number cannot be blank")
        return v


class CaseUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=10_000)
    case_type: str | None = Field(default=None, max_length=50)
    priority: CasePriority | None = None
    status: CaseStatus | None = None
    assigned_manager_id: UUID | None = None


class CaseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    case_number: str
    title: str
    description: str | None
    case_type: str | None
    priority: CasePriority
    status: CaseStatus
    created_by: UUID
    assigned_manager_id: UUID | None
    created_at: datetime
    updated_at: datetime


class CaseMemberAdd(BaseModel):
    user_id: UUID
    case_role: CaseRole = CaseRole.VIEWER


class CaseMemberRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: UUID
    case_role: CaseRole
    added_by: UUID | None
    created_at: datetime
```

## Step 7 — REPLACE `app/domains/cases/repository.py`

Module functions (P13), `_active()` helper, member-scoped listing (P3),
membership helpers. Repositories stage only — **no commit here**.

```python
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.db.models.case_member import CaseMember
from app.domains.cases.enums import CaseRole, CaseStatus
from app.domains.cases.models import Case


def _active(stmt):
    """Every read excludes soft-deleted cases."""
    return stmt.where(Case.deleted_at.is_(None))


# ---------------------------------------------------------------- cases ----

def create(db: Session, case: Case) -> Case:
    """Stage the INSERT only. The service owns the transaction."""
    db.add(case)
    db.flush()
    return case


def get_by_id(db: Session, tenant_id: UUID, case_id: UUID) -> Case | None:
    stmt = _active(
        select(Case).where(Case.tenant_id == tenant_id, Case.id == case_id)
    )
    return db.scalar(stmt)


def get_by_case_number(db: Session, tenant_id: UUID, case_number: str) -> Case | None:
    stmt = _active(
        select(Case).where(
            Case.tenant_id == tenant_id,
            Case.case_number == case_number,
        )
    )
    return db.scalar(stmt)


def _member_join(stmt, tenant_id: UUID, user_id: UUID):
    return stmt.join(
        CaseMember,
        and_(
            CaseMember.tenant_id == Case.tenant_id,
            CaseMember.case_id == Case.id,
        ),
    ).where(CaseMember.user_id == user_id, Case.tenant_id == tenant_id)


def list_for_member(
    db: Session,
    tenant_id: UUID,
    user_id: UUID,
    *,
    skip: int = 0,
    limit: int = 50,
    status: CaseStatus | None = None,
) -> list[Case]:
    stmt = _active(_member_join(select(Case), tenant_id, user_id))
    if status is not None:
        stmt = stmt.where(Case.status == status)
    stmt = stmt.order_by(Case.created_at.desc(), Case.id).offset(skip).limit(limit)
    return list(db.scalars(stmt).all())


def count_for_member(
    db: Session, tenant_id: UUID, user_id: UUID, *, status: CaseStatus | None = None
) -> int:
    stmt = _active(
        _member_join(select(func.count()).select_from(Case), tenant_id, user_id)
    )
    if status is not None:
        stmt = stmt.where(Case.status == status)
    return db.scalar(stmt)


def list_all(
    db: Session,
    tenant_id: UUID,
    *,
    skip: int = 0,
    limit: int = 50,
    status: CaseStatus | None = None,
) -> list[Case]:
    """Tenant-wide listing -- for callers holding cases:access_all only."""
    stmt = _active(select(Case).where(Case.tenant_id == tenant_id))
    if status is not None:
        stmt = stmt.where(Case.status == status)
    stmt = stmt.order_by(Case.created_at.desc(), Case.id).offset(skip).limit(limit)
    return list(db.scalars(stmt).all())


def count_all(
    db: Session, tenant_id: UUID, *, status: CaseStatus | None = None
) -> int:
    stmt = _active(
        select(func.count()).select_from(Case).where(Case.tenant_id == tenant_id)
    )
    if status is not None:
        stmt = stmt.where(Case.status == status)
    return db.scalar(stmt)


def soft_delete(db: Session, case: Case) -> None:
    case.deleted_at = func.now()
    db.flush()


# ----------------------------------------------------------- membership ----

def add_member(db: Session, member: CaseMember) -> CaseMember:
    db.add(member)
    db.flush()
    return member


def get_membership(
    db: Session, tenant_id: UUID, case_id: UUID, user_id: UUID
) -> CaseMember | None:
    stmt = select(CaseMember).where(
        CaseMember.tenant_id == tenant_id,
        CaseMember.case_id == case_id,
        CaseMember.user_id == user_id,
    )
    return db.scalar(stmt)


def list_members(db: Session, tenant_id: UUID, case_id: UUID) -> list[CaseMember]:
    stmt = (
        select(CaseMember)
        .where(CaseMember.tenant_id == tenant_id, CaseMember.case_id == case_id)
        .order_by(CaseMember.created_at)
    )
    return list(db.scalars(stmt).all())


def count_owners(db: Session, tenant_id: UUID, case_id: UUID) -> int:
    stmt = (
        select(func.count())
        .select_from(CaseMember)
        .where(
            CaseMember.tenant_id == tenant_id,
            CaseMember.case_id == case_id,
            CaseMember.case_role == CaseRole.OWNER,
        )
    )
    return db.scalar(stmt)


def remove_member(db: Session, member: CaseMember) -> None:
    db.delete(member)
    db.flush()
```

---

# PART B — Audit domain (new)

## Step 8 — NEW `app/domains/audit/` (`__init__.py` empty + 3 files)

**`app/domains/audit/models.py`:**

```python
"""Append-only audit log. No update or delete exists anywhere in the app.

tenant-level events leave case_id NULL. Worker/system events leave
actor_user_id NULL. ``metadata`` holds small, NON-sensitive context only
(ids, counts, hashes) -- never document content or credentials.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, ForeignKeyConstraint, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base


class AuditEvent(Base):
    __tablename__ = "audit_events"

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "case_id"],
            ["cases.tenant_id", "cases.id"],
            ondelete="CASCADE",
            name="fk_audit_events_tenant_case",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "actor_user_id"],
            ["users.tenant_id", "users.id"],
            name="fk_audit_events_tenant_actor",
        ),
        Index("ix_audit_events_tenant_case_created", "tenant_id", "case_id", "created_at"),
        Index("ix_audit_events_entity", "entity_type", "entity_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    case_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(50), nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    # Attribute is metadata_ because Base reserves .metadata; column stays "metadata".
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
```

**`app/domains/audit/schemas.py`:**

```python
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class AuditEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    case_id: UUID | None
    actor_user_id: UUID | None
    action: str
    entity_type: str
    entity_id: UUID | None
    metadata: dict | None = Field(default=None, validation_alias="metadata_")
    created_at: datetime
```

**`app/domains/audit/repository.py`:**

```python
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domains.audit.models import AuditEvent


def record(
    db: Session,
    *,
    tenant_id: UUID,
    action: str,
    entity_type: str,
    entity_id: UUID | None = None,
    case_id: UUID | None = None,
    actor_user_id: UUID | None = None,
    metadata: dict | None = None,
) -> None:
    """Stage one audit row. Lives in the caller's transaction so the action
    and its audit record commit (or roll back) together."""
    db.add(
        AuditEvent(
            tenant_id=tenant_id,
            case_id=case_id,
            actor_user_id=actor_user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            metadata_=metadata,
        )
    )
    db.flush()


def list_for_case(
    db: Session, tenant_id: UUID, case_id: UUID, *, skip: int = 0, limit: int = 50
) -> list[AuditEvent]:
    stmt = (
        select(AuditEvent)
        .where(AuditEvent.tenant_id == tenant_id, AuditEvent.case_id == case_id)
        .order_by(AuditEvent.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


def count_for_case(db: Session, tenant_id: UUID, case_id: UUID) -> int:
    stmt = (
        select(func.count())
        .select_from(AuditEvent)
        .where(AuditEvent.tenant_id == tenant_id, AuditEvent.case_id == case_id)
    )
    return db.scalar(stmt)
```

## Step 9 — REPLACE `app/domains/cases/service.py`

Module functions, domain errors (no `HTTPException`), correct
`IntegrityError` import (P11), the assigned-manager check actually executed
(P12), audit on every mutation, status transitions, last-owner guard.

```python
"""Case business logic. Services own the transaction: repositories stage,
this module commits. Every mutation writes its audit row in the SAME
transaction, so an action without a trail is impossible."""

from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError, PermissionDeniedError
from app.core.permissions import CASES_ACCESS_ALL
from app.db.models.case_member import CaseMember
from app.db.models.user import User
from app.domains.audit import repository as audit_repository
from app.domains.cases import repository as cases_repository
from app.domains.cases.enums import (
    ALLOWED_STATUS_TRANSITIONS,
    CaseRole,
    CaseStatus,
)
from app.domains.cases.models import Case
from app.domains.cases.schemas import CaseCreate, CaseMemberAdd, CaseUpdate
from app.repositories import user_repository
from app.services import rbac_service


def _assert_manager_in_tenant(db: Session, tenant_id: UUID, manager_id: UUID) -> None:
    if user_repository.get_by_id(db, tenant_id, manager_id) is None:
        raise NotFoundError("Assigned manager not found in this tenant")


def create_case(db: Session, current_user: User, payload: CaseCreate) -> Case:
    tenant_id = current_user.tenant_id

    if cases_repository.get_by_case_number(db, tenant_id, payload.case_number):
        raise ConflictError("Case number already exists")

    if payload.assigned_manager_id is not None:
        _assert_manager_in_tenant(db, tenant_id, payload.assigned_manager_id)

    case = Case(
        tenant_id=tenant_id,
        case_number=payload.case_number,
        title=payload.title,
        description=payload.description,
        case_type=payload.case_type,
        priority=payload.priority,
        created_by=current_user.id,
        assigned_manager_id=payload.assigned_manager_id,
    )

    try:
        cases_repository.create(db, case)
        cases_repository.add_member(
            db,
            CaseMember(
                tenant_id=tenant_id,
                case_id=case.id,
                user_id=current_user.id,
                case_role=CaseRole.OWNER,
                added_by=current_user.id,
            ),
        )
        audit_repository.record(
            db,
            tenant_id=tenant_id,
            case_id=case.id,
            actor_user_id=current_user.id,
            action="case.created",
            entity_type="case",
            entity_id=case.id,
            metadata={"case_number": payload.case_number},
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError("Case could not be created due to a database constraint")
    except Exception:
        db.rollback()
        raise

    db.refresh(case)
    return case


def get_case(db: Session, tenant_id: UUID, case_id: UUID) -> Case:
    case = cases_repository.get_by_id(db, tenant_id, case_id)
    if case is None:
        raise NotFoundError("Case not found")
    return case


def list_cases(
    db: Session,
    current_user: User,
    *,
    skip: int = 0,
    limit: int = 50,
    status: CaseStatus | None = None,
) -> tuple[list[Case], int]:
    """Member-scoped unless the caller holds cases:access_all."""
    tenant_id = current_user.tenant_id
    held = rbac_service.get_user_permission_codes(db, current_user.id)

    if CASES_ACCESS_ALL.code in held:
        items = cases_repository.list_all(db, tenant_id, skip=skip, limit=limit, status=status)
        total = cases_repository.count_all(db, tenant_id, status=status)
    else:
        items = cases_repository.list_for_member(
            db, tenant_id, current_user.id, skip=skip, limit=limit, status=status
        )
        total = cases_repository.count_for_member(
            db, tenant_id, current_user.id, status=status
        )
    return items, total


def _assert_legal_transition(
    db: Session, current_user: User, case: Case, new_status: CaseStatus
) -> None:
    if new_status == case.status:
        return
    if case.status == CaseStatus.ARCHIVED:
        # Reopening an archived case is an access_all-only action.
        held = rbac_service.get_user_permission_codes(db, current_user.id)
        if new_status == CaseStatus.OPEN and CASES_ACCESS_ALL.code in held:
            return
        raise PermissionDeniedError("Only an administrator can reopen an archived case")
    if new_status not in ALLOWED_STATUS_TRANSITIONS[case.status]:
        raise ConflictError(
            f"Illegal status transition: {case.status.value} -> {new_status.value}"
        )


def update_case(
    db: Session, current_user: User, case_id: UUID, payload: CaseUpdate
) -> Case:
    tenant_id = current_user.tenant_id
    case = get_case(db, tenant_id, case_id)
    data = payload.model_dump(exclude_unset=True)

    if data.get("assigned_manager_id") is not None:
        _assert_manager_in_tenant(db, tenant_id, data["assigned_manager_id"])

    prior_status = case.status
    if "status" in data and data["status"] is not None:
        _assert_legal_transition(db, current_user, case, data["status"])

    try:
        for field, value in data.items():
            setattr(case, field, value)
        db.flush()

        action = (
            "case.status_changed"
            if case.status != prior_status
            else "case.updated"
        )
        audit_repository.record(
            db,
            tenant_id=tenant_id,
            case_id=case.id,
            actor_user_id=current_user.id,
            action=action,
            entity_type="case",
            entity_id=case.id,
            metadata={
                "fields": sorted(data.keys()),
                **(
                    {"from": prior_status.value, "to": case.status.value}
                    if case.status != prior_status
                    else {}
                ),
            },
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(case)
    return case


def delete_case(db: Session, current_user: User, case_id: UUID) -> None:
    tenant_id = current_user.tenant_id
    case = get_case(db, tenant_id, case_id)
    try:
        cases_repository.soft_delete(db, case)
        audit_repository.record(
            db,
            tenant_id=tenant_id,
            case_id=case.id,
            actor_user_id=current_user.id,
            action="case.deleted",
            entity_type="case",
            entity_id=case.id,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise


# ----------------------------------------------------------- membership ----

def list_members(db: Session, tenant_id: UUID, case_id: UUID) -> list[CaseMember]:
    get_case(db, tenant_id, case_id)  # 404 if missing
    return cases_repository.list_members(db, tenant_id, case_id)


def add_member(
    db: Session, current_user: User, case_id: UUID, payload: CaseMemberAdd
) -> CaseMember:
    tenant_id = current_user.tenant_id
    get_case(db, tenant_id, case_id)

    if user_repository.get_by_id(db, tenant_id, payload.user_id) is None:
        raise NotFoundError("User not found in this tenant")
    if cases_repository.get_membership(db, tenant_id, case_id, payload.user_id):
        raise ConflictError("User is already a member of this case")

    member = CaseMember(
        tenant_id=tenant_id,
        case_id=case_id,
        user_id=payload.user_id,
        case_role=payload.case_role,
        added_by=current_user.id,
    )
    try:
        cases_repository.add_member(db, member)
        audit_repository.record(
            db,
            tenant_id=tenant_id,
            case_id=case_id,
            actor_user_id=current_user.id,
            action="case.member_added",
            entity_type="case_member",
            entity_id=payload.user_id,
            metadata={"case_role": payload.case_role.value},
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError("Membership could not be created")
    except Exception:
        db.rollback()
        raise

    db.refresh(member)
    return member


def remove_member(
    db: Session, current_user: User, case_id: UUID, user_id: UUID
) -> None:
    tenant_id = current_user.tenant_id
    get_case(db, tenant_id, case_id)

    member = cases_repository.get_membership(db, tenant_id, case_id, user_id)
    if member is None:
        raise NotFoundError("Case member not found")

    if (
        member.case_role == CaseRole.OWNER
        and cases_repository.count_owners(db, tenant_id, case_id) <= 1
    ):
        raise ConflictError("A case must retain at least one owner")

    try:
        cases_repository.remove_member(db, member)
        audit_repository.record(
            db,
            tenant_id=tenant_id,
            case_id=case_id,
            actor_user_id=current_user.id,
            action="case.member_removed",
            entity_type="case_member",
            entity_id=user_id,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
```

## Step 10 — REPLACE `app/domains/cases/router.py`

All 9 routes with **both gates** (P1), `Page[T]` (P8).

```python
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from app.core.permissions import (
    CASES_CREATE,
    CASES_DELETE,
    CASES_MANAGE_MEMBERS,
    CASES_READ,
    CASES_UPDATE,
)
from app.db.models.user import User
from app.dependencies.auth import DbSession
from app.dependencies.authorization import require_case_access, require_permission
from app.domains.audit import repository as audit_repository
from app.domains.audit.schemas import AuditEventRead
from app.domains.cases import service as case_service
from app.domains.cases.enums import CaseRole, CaseStatus
from app.domains.cases.schemas import (
    CaseCreate,
    CaseMemberAdd,
    CaseMemberRead,
    CaseRead,
    CaseUpdate,
)
from app.schemas.common import Page
from app.schemas.errors import ErrorResponse

router = APIRouter(prefix="/cases", tags=["cases"])

_FORBIDDEN = {status.HTTP_403_FORBIDDEN: {"model": ErrorResponse}}
_NOT_FOUND = {status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}}
_CONFLICT = {status.HTTP_409_CONFLICT: {"model": ErrorResponse}}


@router.post(
    "",
    response_model=CaseRead,
    status_code=status.HTTP_201_CREATED,
    responses=_FORBIDDEN | _CONFLICT,
)
def create_case(
    payload: CaseCreate,
    db: DbSession,
    current_user: User = require_permission(CASES_CREATE),
) -> CaseRead:
    return case_service.create_case(db, current_user, payload)


@router.get("", response_model=Page[CaseRead], responses=_FORBIDDEN)
def list_cases(
    db: DbSession,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    status_filter: CaseStatus | None = Query(None, alias="status"),
    current_user: User = require_permission(CASES_READ),
) -> Page[CaseRead]:
    items, total = case_service.list_cases(
        db, current_user, skip=skip, limit=limit, status=status_filter
    )
    return Page[CaseRead](
        items=[CaseRead.model_validate(c) for c in items],
        total=total,
        skip=skip,
        limit=limit,
    )


@router.get(
    "/{case_id}",
    response_model=CaseRead,
    responses=_FORBIDDEN | _NOT_FOUND,
)
def get_case(
    case_id: UUID,
    db: DbSession,
    _perm: User = require_permission(CASES_READ),                           # gate 1
    current_user: User = Depends(require_case_access(CaseRole.VIEWER)),     # gate 2
) -> CaseRead:
    return case_service.get_case(db, current_user.tenant_id, case_id)


@router.patch(
    "/{case_id}",
    response_model=CaseRead,
    responses=_FORBIDDEN | _NOT_FOUND | _CONFLICT,
)
def update_case(
    case_id: UUID,
    payload: CaseUpdate,
    db: DbSession,
    _perm: User = require_permission(CASES_UPDATE),
    current_user: User = Depends(require_case_access(CaseRole.MANAGER)),
) -> CaseRead:
    return case_service.update_case(db, current_user, case_id, payload)


@router.delete(
    "/{case_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_FORBIDDEN | _NOT_FOUND,
)
def delete_case(
    case_id: UUID,
    db: DbSession,
    _perm: User = require_permission(CASES_DELETE),
    current_user: User = Depends(require_case_access(CaseRole.OWNER)),
) -> None:
    case_service.delete_case(db, current_user, case_id)


@router.get(
    "/{case_id}/members",
    response_model=list[CaseMemberRead],
    responses=_FORBIDDEN | _NOT_FOUND,
)
def list_members(
    case_id: UUID,
    db: DbSession,
    _perm: User = require_permission(CASES_READ),
    current_user: User = Depends(require_case_access(CaseRole.VIEWER)),
) -> list[CaseMemberRead]:
    return case_service.list_members(db, current_user.tenant_id, case_id)


@router.post(
    "/{case_id}/members",
    response_model=CaseMemberRead,
    status_code=status.HTTP_201_CREATED,
    responses=_FORBIDDEN | _NOT_FOUND | _CONFLICT,
)
def add_member(
    case_id: UUID,
    payload: CaseMemberAdd,
    db: DbSession,
    _perm: User = require_permission(CASES_MANAGE_MEMBERS),
    current_user: User = Depends(require_case_access(CaseRole.MANAGER)),
) -> CaseMemberRead:
    return case_service.add_member(db, current_user, case_id, payload)


@router.delete(
    "/{case_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_FORBIDDEN | _NOT_FOUND | _CONFLICT,
)
def remove_member(
    case_id: UUID,
    user_id: UUID,
    db: DbSession,
    _perm: User = require_permission(CASES_MANAGE_MEMBERS),
    current_user: User = Depends(require_case_access(CaseRole.MANAGER)),
) -> None:
    case_service.remove_member(db, current_user, case_id, user_id)


@router.get(
    "/{case_id}/audit",
    response_model=Page[AuditEventRead],
    responses=_FORBIDDEN | _NOT_FOUND,
)
def case_audit(
    case_id: UUID,
    db: DbSession,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    _perm: User = require_permission(CASES_READ),
    current_user: User = Depends(require_case_access(CaseRole.VIEWER)),
) -> Page[AuditEventRead]:
    items = audit_repository.list_for_case(
        db, current_user.tenant_id, case_id, skip=skip, limit=limit
    )
    total = audit_repository.count_for_case(db, current_user.tenant_id, case_id)
    return Page[AuditEventRead](
        items=[AuditEventRead.model_validate(e) for e in items],
        total=total,
        skip=skip,
        limit=limit,
    )
```

## Step 11 — UPDATE `app/api/v1/__init__.py` and `app/main.py`

**`app/api/v1/__init__.py`** (P9 — one mounting point; the documents import
becomes valid at step 19):

```python
from fastapi import APIRouter

from app.api.v1 import auth, roles, tenants, users
from app.domains.cases.router import router as cases_router
from app.domains.documents.router import router as documents_router

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(roles.router)
api_router.include_router(tenants.router)
api_router.include_router(cases_router)
api_router.include_router(documents_router)
```

**`app/main.py`** (remove the direct cases include):

```python
from fastapi import FastAPI

from app.api.v1 import api_router
from app.core.config import settings
from app.core.error_handlers import register_exception_handlers
from app.core.middleware import register_middleware

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
)

register_middleware(app)
register_exception_handlers(app)

app.include_router(api_router, prefix="/api/v1")


@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok"}
```

## Step 12 — NEW migration `alembic/versions/a1p1audit0001_phase1_audit_events.py`

```python
"""phase1 audit_events

Revision ID: a1p1audit0001
Revises: 7201fd2ce6ad
Create Date: 2026-12-26

Append-only audit log. No application code may UPDATE or DELETE these rows.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a1p1audit0001"
down_revision: Union[str, Sequence[str], None] = "7201fd2ce6ad"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("case_id", sa.Uuid(), nullable=True),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("entity_type", sa.String(50), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=True),
        sa.Column("metadata", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "case_id"],
            ["cases.tenant_id", "cases.id"],
            ondelete="CASCADE",
            name="fk_audit_events_tenant_case",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "actor_user_id"],
            ["users.tenant_id", "users.id"],
            name="fk_audit_events_tenant_actor",
        ),
    )
    op.create_index(
        "ix_audit_events_tenant_case_created",
        "audit_events",
        ["tenant_id", "case_id", "created_at"],
    )
    op.create_index(
        "ix_audit_events_entity", "audit_events", ["entity_type", "entity_id"]
    )


def downgrade() -> None:
    op.drop_table("audit_events")
```

---

# PART C — Documents & ingestion (new)

## Step 13 — REPLACE `app/core/config.py`

```python
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "SaaS RBAC API"
    app_version: str = "0.1.0"
    environment: str = "development"
    debug: bool = True

    database_url: str

    # --- authentication -------------------------------------------------
    # secret_key has no default on purpose: a default would inevitably ship
    # to production, and anyone holding it can mint valid tokens.
    secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 6000   # dev value; prod: 15 (Phase 8)
    refresh_token_expire_days: int = 5        # dev value; prod: 30 (Phase 8)

    # --- object storage (Azure Blob) -------------------------------------
    # Optional so the app still boots for devs without Azure; the storage
    # factory raises a clear error the first time an upload is attempted
    # while unconfigured.
    azure_storage_connection_string: str | None = None
    azure_blob_container_originals: str = "evidence-originals"
    azure_blob_container_derived: str = "evidence-derived"

    # --- upload limits ----------------------------------------------------
    max_upload_bytes: int = 50 * 1024 * 1024  # 50 MB
    allowed_mime_types: list[str] = [
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/tiff",
    ]

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )


settings = Settings()
```

## Step 14 — NEW `app/core/storage/`

**`app/core/storage/base.py`:**

```python
"""Object-store interface. Domain code depends on this Protocol only, so the
vendor can change without touching services."""

from typing import Protocol


class ObjectStore(Protocol):
    def put(self, container: str, key: str, data: bytes, content_type: str) -> str:
        """Store bytes and return the key. MUST refuse to overwrite an
        existing key -- originals are immutable."""
        ...

    def get(self, container: str, key: str) -> bytes: ...

    def exists(self, container: str, key: str) -> bool: ...

    def read_reference(self, container: str, key: str, ttl_seconds: int = 300) -> str:
        """Short-lived read-only URL (SAS) for an authorized download."""
        ...
```

**`app/core/storage/azure_blob.py`:**

```python
"""Azure Blob implementation of ObjectStore.

Originals are immutable: put() uses overwrite=False, and a key collision is a
ConflictError, never a silent replacement.
"""

from datetime import datetime, timedelta, timezone

from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
from azure.storage.blob import (
    BlobSasPermissions,
    BlobServiceClient,
    ContentSettings,
    generate_blob_sas,
)

from app.core.exceptions import ConflictError, NotFoundError


class AzureBlobStore:
    def __init__(self, connection_string: str) -> None:
        self._service = BlobServiceClient.from_connection_string(connection_string)

    def _blob(self, container: str, key: str):
        return self._service.get_blob_client(container=container, blob=key)

    def put(self, container: str, key: str, data: bytes, content_type: str) -> str:
        try:
            self._blob(container, key).upload_blob(
                data,
                overwrite=False,
                content_settings=ContentSettings(content_type=content_type),
            )
        except ResourceExistsError:
            raise ConflictError(
                "An object with this key already exists; originals are immutable"
            )
        return key

    def get(self, container: str, key: str) -> bytes:
        try:
            return self._blob(container, key).download_blob().readall()
        except ResourceNotFoundError:
            raise NotFoundError("Stored object not found")

    def exists(self, container: str, key: str) -> bool:
        return self._blob(container, key).exists()

    def read_reference(self, container: str, key: str, ttl_seconds: int = 300) -> str:
        sas = generate_blob_sas(
            account_name=self._service.account_name,
            container_name=container,
            blob_name=key,
            account_key=self._service.credential.account_key,
            permission=BlobSasPermissions(read=True),
            expiry=datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds),
        )
        return f"{self._service.url}{container}/{key}?{sas}"
```

**`app/core/storage/__init__.py`:**

```python
from functools import lru_cache

from app.core.config import settings
from app.core.exceptions import AppError
from app.core.storage.base import ObjectStore


@lru_cache(maxsize=1)
def get_object_store() -> ObjectStore:
    """Singleton store, created on first use so the app can boot without
    Azure configured (uploads then fail with a clear message)."""
    if not settings.azure_storage_connection_string:
        raise AppError(
            "Object storage is not configured "
            "(set AZURE_STORAGE_CONNECTION_STRING)",
            code="storage_not_configured",
        )
    from app.core.storage.azure_blob import AzureBlobStore

    return AzureBlobStore(settings.azure_storage_connection_string)
```

## Step 15 — NEW `app/domains/documents/enums.py` (+ empty `__init__.py`)

```python
from enum import StrEnum


class DocumentStatus(StrEnum):
    UPLOADED = "uploaded"
    VALIDATING = "validating"
    QUEUED = "queued"
    OCR_PROCESSING = "ocr_processing"
    EXTRACTING = "extracting"
    FORENSIC_ANALYSIS = "forensic_analysis"
    BUSINESS_ANALYSIS = "business_analysis"
    RISK_CALCULATION = "risk_calculation"
    INDEXING = "indexing"
    COMPLETED = "completed"
    FAILED_RETRYABLE = "failed_retryable"
    FAILED_TERMINAL = "failed_terminal"


class DocumentType(StrEnum):
    INVOICE = "invoice"
    PURCHASE_ORDER = "purchase_order"
    CONTRACT = "contract"
    DELIVERY_NOTE = "delivery_note"
    BANK_STATEMENT = "bank_statement"
    OTHER = "other"
```

## Step 16 — NEW `app/domains/documents/utils.py` and `tasks.py`

**`app/domains/documents/utils.py`:**

```python
"""Upload validation helpers. Everything here distrusts the client:
the MIME type is sniffed from the bytes, the filename is sanitized, and the
malware-scan hook exists from day one (stub detection of the EICAR test
signature until a real AV engine is wired in)."""

import re

from app.core.exceptions import InvalidUploadError

_FILENAME_SAFE = re.compile(r"[^A-Za-z0-9._ \-()]")

EXTENSION_FOR_MIME: dict[str, str] = {
    "application/pdf": "pdf",
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/tiff": "tiff",
}

# EICAR: the industry-standard harmless antivirus test pattern.
_EICAR_MARKER = b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE"


def sanitize_filename(filename: str | None) -> str:
    """Strip any path components and unsafe characters; cap the length."""
    name = (filename or "upload").replace("\\", "/").split("/")[-1].strip()
    name = _FILENAME_SAFE.sub("_", name)
    if not name or name in {".", ".."}:
        name = "upload"
    return name[:200]


def sniff_mime(data: bytes) -> str:
    """Determine the MIME type from the BYTES, never the client header.

    Uses python-magic when available; falls back to signature checks for the
    four allowed types so dev machines without libmagic still work.
    """
    try:
        import magic  # python-magic / python-magic-bin

        return magic.from_buffer(data[:4096], mime=True)
    except Exception:
        head = data[:12]
        if head.startswith(b"%PDF"):
            return "application/pdf"
        if head.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if head.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if head.startswith(b"II*\x00") or head.startswith(b"MM\x00*"):
            return "image/tiff"
        return "application/octet-stream"


def extension_for(mime: str) -> str:
    return EXTENSION_FOR_MIME.get(mime, "bin")


def scan_file_or_raise(data: bytes) -> None:
    """Malware-scan hook. STUB: detects only the EICAR test signature, which
    is exactly what the synthetic test corpus uses. Replace with a real AV
    engine before production (Phase 8 hardening)."""
    if _EICAR_MARKER in data[:1024]:
        raise InvalidUploadError("Malware scan rejected the file")
```

**`app/domains/documents/tasks.py`:**

```python
"""Processing enqueue point. Phase 1 stub -- Phase 2 replaces the body with
celery's process_document.delay(). The call site contract already holds:
the service calls this AFTER commit, so a rolled-back upload never
schedules work."""

import logging
from uuid import UUID

logger = logging.getLogger(__name__)


def enqueue_processing(document_id: UUID, version_id: UUID) -> None:
    logger.info(
        "processing queued (phase-2 worker not yet wired): document=%s version=%s",
        document_id,
        version_id,
    )
```

## Step 17 — NEW `app/domains/documents/models.py`

```python
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base
from app.db.models.mixins import SoftDeleteMixin, TimestampMixin
from app.domains.cases.enums import enum_column
from app.domains.documents.enums import DocumentStatus, DocumentType

if TYPE_CHECKING:
    pass


class Document(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "documents"

    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_documents_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "case_id"],
            ["cases.tenant_id", "cases.id"],
            ondelete="CASCADE",
            name="fk_documents_tenant_case",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "uploaded_by"],
            ["users.tenant_id", "users.id"],
            name="fk_documents_tenant_uploaded_by",
        ),
        Index("ix_documents_case_status", "case_id", "status"),
        Index("ix_documents_tenant_sha", "tenant_id", "sha256"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    case_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    uploaded_by: Mapped[uuid.UUID] = mapped_column(nullable=False)
    original_filename: Mapped[str] = mapped_column(String(500), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    doc_type: Mapped[DocumentType] = mapped_column(
        enum_column(DocumentType, "document_type"),
        server_default=DocumentType.OTHER.value,
        nullable=False,
    )
    source: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[DocumentStatus] = mapped_column(
        enum_column(DocumentStatus, "document_status"),
        server_default=DocumentStatus.UPLOADED.value,
        nullable=False,
    )
    status_detail: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # Plain UUID on purpose: an FK to document_versions would be circular
    # (versions FK back to documents). The service keeps it consistent.
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)

    versions: Mapped[list["DocumentVersion"]] = relationship(
        "DocumentVersion",
        back_populates="document",
        order_by="DocumentVersion.version_no",
    )


class DocumentVersion(TimestampMixin, Base):
    """Immutable history -- deliberately NO SoftDeleteMixin. A version row,
    once written, is never modified or hidden."""

    __tablename__ = "document_versions"

    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_docversions_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            ondelete="CASCADE",
            name="fk_docversions_tenant_document",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "uploaded_by"],
            ["users.tenant_id", "users.id"],
            name="fk_docversions_tenant_uploaded_by",
        ),
        UniqueConstraint("document_id", "version_no", name="uq_docversions_doc_version"),
        UniqueConstraint("document_id", "sha256", name="uq_docversions_doc_sha"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    version_no: Mapped[int] = mapped_column(nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    storage_container: Mapped[str] = mapped_column(String(100), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(1000), nullable=False)
    uploaded_by: Mapped[uuid.UUID] = mapped_column(nullable=False)

    document: Mapped["Document"] = relationship("Document", back_populates="versions")
```

## Step 18 — NEW `app/domains/documents/schemas.py` and `repository.py`

**`schemas.py`:**

```python
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.domains.documents.enums import DocumentStatus, DocumentType


class DocumentUploadMeta(BaseModel):
    """Multipart form fields that accompany the file."""

    doc_type: DocumentType = DocumentType.OTHER
    source: str | None = Field(default=None, max_length=100)
    # Set -> this upload is a new VERSION of an existing document.
    supersedes_document_id: UUID | None = None


class DocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    case_id: UUID
    original_filename: str
    mime_type: str
    size_bytes: int
    sha256: str
    doc_type: DocumentType
    status: DocumentStatus
    status_detail: str | None
    current_version_id: UUID | None
    created_at: datetime


class DocumentVersionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    version_no: int
    sha256: str
    size_bytes: int
    created_at: datetime


class UploadAccepted(BaseModel):
    document_id: UUID
    version_id: UUID | None
    status: DocumentStatus
    duplicate_of: UUID | None = None   # set when the sha already existed in the case


class DownloadReference(BaseModel):
    url: str
    expires_in: int
```

**`repository.py`:**

```python
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.domains.documents.enums import DocumentStatus
from app.domains.documents.models import Document, DocumentVersion


def _active(stmt):
    return stmt.where(Document.deleted_at.is_(None))


def create_document(db: Session, doc: Document) -> Document:
    db.add(doc)
    db.flush()
    return doc


def create_version(db: Session, version: DocumentVersion) -> DocumentVersion:
    db.add(version)
    db.flush()
    return version


def get_by_id(db: Session, tenant_id: UUID, document_id: UUID) -> Document | None:
    stmt = _active(
        select(Document).where(
            Document.tenant_id == tenant_id, Document.id == document_id
        )
    )
    return db.scalar(stmt)


def get_by_sha_in_case(
    db: Session, tenant_id: UUID, case_id: UUID, sha256: str
) -> Document | None:
    stmt = _active(
        select(Document).where(
            Document.tenant_id == tenant_id,
            Document.case_id == case_id,
            Document.sha256 == sha256,
        )
    )
    return db.scalar(stmt)


def list_for_case(
    db: Session,
    tenant_id: UUID,
    case_id: UUID,
    *,
    skip: int = 0,
    limit: int = 50,
    status: DocumentStatus | None = None,
) -> list[Document]:
    stmt = _active(
        select(Document).where(
            Document.tenant_id == tenant_id, Document.case_id == case_id
        )
    )
    if status is not None:
        stmt = stmt.where(Document.status == status)
    stmt = stmt.order_by(Document.created_at.desc(), Document.id).offset(skip).limit(limit)
    return list(db.scalars(stmt).all())


def count_for_case(
    db: Session,
    tenant_id: UUID,
    case_id: UUID,
    *,
    status: DocumentStatus | None = None,
) -> int:
    stmt = _active(
        select(func.count())
        .select_from(Document)
        .where(Document.tenant_id == tenant_id, Document.case_id == case_id)
    )
    if status is not None:
        stmt = stmt.where(Document.status == status)
    return db.scalar(stmt)


def next_version_no(db: Session, tenant_id: UUID, document_id: UUID) -> int:
    stmt = select(func.coalesce(func.max(DocumentVersion.version_no), 0)).where(
        DocumentVersion.tenant_id == tenant_id,
        DocumentVersion.document_id == document_id,
    )
    return (db.scalar(stmt) or 0) + 1


def list_versions(
    db: Session, tenant_id: UUID, document_id: UUID
) -> list[DocumentVersion]:
    stmt = (
        select(DocumentVersion)
        .where(
            DocumentVersion.tenant_id == tenant_id,
            DocumentVersion.document_id == document_id,
        )
        .order_by(DocumentVersion.version_no)
    )
    return list(db.scalars(stmt).all())


def get_version(
    db: Session, tenant_id: UUID, version_id: UUID
) -> DocumentVersion | None:
    stmt = select(DocumentVersion).where(
        DocumentVersion.tenant_id == tenant_id, DocumentVersion.id == version_id
    )
    return db.scalar(stmt)


def set_status(
    db: Session, doc: Document, status: DocumentStatus, detail: str | None = None
) -> None:
    doc.status = status
    doc.status_detail = detail
    db.flush()
```

## Step 19 — NEW `app/domains/documents/service.py` and `router.py`

**`service.py`:**

```python
"""Document ingestion and access.

The ingest transaction boundary: ONE commit covers the document row, the
version row, the status change and the audit event. The processing job is
enqueued strictly AFTER the commit -- a rolled-back upload must never
schedule work. (If the process dies between commit and enqueue, the document
sits in QUEUED and the Phase-2 retry endpoint re-enqueues it.)
"""

import hashlib
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import (
    ConflictError,
    FileTooLargeError,
    InvalidUploadError,
    NotFoundError,
)
from app.core.storage import get_object_store
from app.db.models.user import User
from app.dependencies.authorization import assert_case_access
from app.domains.audit import repository as audit_repository
from app.domains.cases.enums import CaseRole
from app.domains.documents import repository as documents_repository
from app.domains.documents.enums import DocumentStatus
from app.domains.documents.models import Document, DocumentVersion
from app.domains.documents.schemas import (
    DocumentUploadMeta,
    DownloadReference,
    UploadAccepted,
)
from app.domains.documents.tasks import enqueue_processing
from app.domains.documents.utils import (
    extension_for,
    sanitize_filename,
    scan_file_or_raise,
    sniff_mime,
)

_DOWNLOAD_TTL_SECONDS = 300


def ingest_document(
    db: Session,
    current_user: User,
    case_id: UUID,
    file_bytes: bytes,
    filename: str | None,
    meta: DocumentUploadMeta,
) -> UploadAccepted:
    tenant_id = current_user.tenant_id

    # 1. VALIDATE ---------------------------------------------------------
    size = len(file_bytes)
    if size == 0:
        raise InvalidUploadError("Empty file")
    if size > settings.max_upload_bytes:
        raise FileTooLargeError(
            f"File exceeds the maximum size of {settings.max_upload_bytes} bytes"
        )
    mime = sniff_mime(file_bytes)  # from bytes, never the client header
    if mime not in settings.allowed_mime_types:
        raise InvalidUploadError(f"Unsupported file type: {mime}")
    safe_name = sanitize_filename(filename)

    # 2. HASH -------------------------------------------------------------
    sha = hashlib.sha256(file_bytes).hexdigest()

    # 3. MALWARE SCAN hook --------------------------------------------------
    scan_file_or_raise(file_bytes)

    # 4. NEW DOCUMENT vs NEW VERSION vs EXACT DUPLICATE --------------------
    if meta.supersedes_document_id is not None:
        doc = documents_repository.get_by_id(db, tenant_id, meta.supersedes_document_id)
        if doc is None or doc.case_id != case_id:
            raise NotFoundError("Document to supersede not found in this case")
        version_no = documents_repository.next_version_no(db, tenant_id, doc.id)
        is_new_document = False
    else:
        duplicate = documents_repository.get_by_sha_in_case(db, tenant_id, case_id, sha)
        if duplicate is not None:
            # Exact duplicate: acknowledge the existing record, store nothing.
            return UploadAccepted(
                document_id=duplicate.id,
                version_id=duplicate.current_version_id,
                status=duplicate.status,
                duplicate_of=duplicate.id,
            )
        doc = Document(
            tenant_id=tenant_id,
            case_id=case_id,
            uploaded_by=current_user.id,
            original_filename=safe_name,
            mime_type=mime,
            size_bytes=size,
            sha256=sha,
            doc_type=meta.doc_type,
            source=meta.source,
            status=DocumentStatus.VALIDATING,
        )
        documents_repository.create_document(db, doc)
        version_no = 1
        is_new_document = True

    # 5. STORE THE ORIGINAL (immutable, overwrite=False) --------------------
    key = f"{tenant_id}/{case_id}/{doc.id}/{version_no}/{sha}.{extension_for(mime)}"
    store = get_object_store()
    store.put(settings.azure_blob_container_originals, key, file_bytes, mime)
    # Note: if the DB transaction below fails, this blob is orphaned. That is
    # the safe failure direction (an unused object, never a dangling DB row).
    # Phase 8 adds a reconciliation sweep.

    # 6. PERSIST (one transaction) ------------------------------------------
    try:
        version = DocumentVersion(
            tenant_id=tenant_id,
            document_id=doc.id,
            version_no=version_no,
            sha256=sha,
            size_bytes=size,
            uploaded_by=current_user.id,
            storage_container=settings.azure_blob_container_originals,
            storage_key=key,
        )
        documents_repository.create_version(db, version)
        doc.current_version_id = version.id
        doc.sha256 = sha
        doc.original_filename = safe_name if is_new_document else doc.original_filename
        documents_repository.set_status(db, doc, DocumentStatus.QUEUED)
        audit_repository.record(
            db,
            tenant_id=tenant_id,
            case_id=case_id,
            actor_user_id=current_user.id,
            action="document.uploaded",
            entity_type="document",
            entity_id=doc.id,
            metadata={"version_no": version_no, "sha256": sha, "mime": mime},
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        # uq_docversions_doc_sha: these exact bytes already exist as a version.
        raise ConflictError("Identical content already exists as a version of this document")
    except Exception:
        db.rollback()
        raise

    db.refresh(doc)
    db.refresh(version)

    # 7. ENQUEUE -- strictly after commit -----------------------------------
    enqueue_processing(doc.id, version.id)

    return UploadAccepted(
        document_id=doc.id, version_id=version.id, status=DocumentStatus.QUEUED
    )


def _get_authorized_document(
    db: Session, current_user: User, document_id: UUID, min_role: CaseRole
) -> Document:
    """Document-keyed access: load, derive the case, run the case gate."""
    doc = documents_repository.get_by_id(db, current_user.tenant_id, document_id)
    if doc is None:
        raise NotFoundError("Document not found")
    assert_case_access(db, current_user, doc.case_id, min_role)
    return doc


def get_document(db: Session, current_user: User, document_id: UUID) -> Document:
    return _get_authorized_document(db, current_user, document_id, CaseRole.VIEWER)


def list_documents(
    db: Session,
    current_user: User,
    case_id: UUID,
    *,
    skip: int = 0,
    limit: int = 50,
    status: DocumentStatus | None = None,
):
    items = documents_repository.list_for_case(
        db, current_user.tenant_id, case_id, skip=skip, limit=limit, status=status
    )
    total = documents_repository.count_for_case(
        db, current_user.tenant_id, case_id, status=status
    )
    return items, total


def list_versions(db: Session, current_user: User, document_id: UUID):
    doc = _get_authorized_document(db, current_user, document_id, CaseRole.VIEWER)
    return documents_repository.list_versions(db, current_user.tenant_id, doc.id)


def get_download_reference(
    db: Session,
    current_user: User,
    document_id: UUID,
    version_id: UUID | None = None,
) -> DownloadReference:
    doc = _get_authorized_document(db, current_user, document_id, CaseRole.VIEWER)

    if version_id is not None:
        version = documents_repository.get_version(db, current_user.tenant_id, version_id)
        if version is None or version.document_id != doc.id:
            raise NotFoundError("Document version not found")
    else:
        versions = documents_repository.list_versions(db, current_user.tenant_id, doc.id)
        if not versions:
            raise NotFoundError("Document has no stored versions")
        version = versions[-1]

    url = get_object_store().read_reference(
        version.storage_container, version.storage_key, _DOWNLOAD_TTL_SECONDS
    )
    try:
        audit_repository.record(
            db,
            tenant_id=current_user.tenant_id,
            case_id=doc.case_id,
            actor_user_id=current_user.id,
            action="document.downloaded",
            entity_type="document",
            entity_id=doc.id,
            metadata={"version_no": version.version_no},
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return DownloadReference(url=url, expires_in=_DOWNLOAD_TTL_SECONDS)
```

**`router.py`:**

```python
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status

from app.core.permissions import DOCUMENTS_CREATE, DOCUMENTS_READ
from app.db.models.user import User
from app.dependencies.auth import DbSession
from app.dependencies.authorization import require_case_access, require_permission
from app.domains.cases.enums import CaseRole
from app.domains.documents import service as document_service
from app.domains.documents.enums import DocumentStatus, DocumentType
from app.domains.documents.schemas import (
    DocumentRead,
    DocumentUploadMeta,
    DocumentVersionRead,
    DownloadReference,
    UploadAccepted,
)
from app.schemas.common import Page
from app.schemas.errors import ErrorResponse

router = APIRouter(tags=["documents"])

_FORBIDDEN = {status.HTTP_403_FORBIDDEN: {"model": ErrorResponse}}
_NOT_FOUND = {status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}}
_UPLOAD_ERRORS = {
    status.HTTP_400_BAD_REQUEST: {"model": ErrorResponse},
    status.HTTP_413_CONTENT_TOO_LARGE: {"model": ErrorResponse},
    status.HTTP_409_CONFLICT: {"model": ErrorResponse},
}


@router.post(
    "/cases/{case_id}/documents",
    response_model=UploadAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses=_FORBIDDEN | _NOT_FOUND | _UPLOAD_ERRORS,
)
async def upload_document(
    case_id: UUID,
    db: DbSession,
    file: UploadFile = File(...),
    doc_type: DocumentType = Form(DocumentType.OTHER),
    source: str | None = Form(None),
    supersedes_document_id: UUID | None = Form(None),
    _perm: User = require_permission(DOCUMENTS_CREATE),
    current_user: User = Depends(require_case_access(CaseRole.VIEWER)),
) -> UploadAccepted:
    data = await file.read()
    meta = DocumentUploadMeta(
        doc_type=doc_type,
        source=source,
        supersedes_document_id=supersedes_document_id,
    )
    return document_service.ingest_document(
        db, current_user, case_id, data, file.filename, meta
    )


@router.get(
    "/cases/{case_id}/documents",
    response_model=Page[DocumentRead],
    responses=_FORBIDDEN | _NOT_FOUND,
)
def list_case_documents(
    case_id: UUID,
    db: DbSession,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    status_filter: DocumentStatus | None = Query(None, alias="status"),
    _perm: User = require_permission(DOCUMENTS_READ),
    current_user: User = Depends(require_case_access(CaseRole.VIEWER)),
) -> Page[DocumentRead]:
    items, total = document_service.list_documents(
        db, current_user, case_id, skip=skip, limit=limit, status=status_filter
    )
    return Page[DocumentRead](
        items=[DocumentRead.model_validate(d) for d in items],
        total=total,
        skip=skip,
        limit=limit,
    )


# Document-keyed routes: no case_id in the path, so the service derives the
# case and runs assert_case_access itself.

@router.get(
    "/documents/{document_id}",
    response_model=DocumentRead,
    responses=_FORBIDDEN | _NOT_FOUND,
)
def get_document(
    document_id: UUID,
    db: DbSession,
    current_user: User = require_permission(DOCUMENTS_READ),
) -> DocumentRead:
    return document_service.get_document(db, current_user, document_id)


@router.get(
    "/documents/{document_id}/status",
    responses=_FORBIDDEN | _NOT_FOUND,
)
def get_document_status(
    document_id: UUID,
    db: DbSession,
    current_user: User = require_permission(DOCUMENTS_READ),
) -> dict:
    doc = document_service.get_document(db, current_user, document_id)
    return {"status": doc.status, "status_detail": doc.status_detail}


@router.get(
    "/documents/{document_id}/versions",
    response_model=list[DocumentVersionRead],
    responses=_FORBIDDEN | _NOT_FOUND,
)
def list_document_versions(
    document_id: UUID,
    db: DbSession,
    current_user: User = require_permission(DOCUMENTS_READ),
) -> list[DocumentVersionRead]:
    return document_service.list_versions(db, current_user, document_id)


@router.get(
    "/documents/{document_id}/download",
    response_model=DownloadReference,
    responses=_FORBIDDEN | _NOT_FOUND,
)
def download_document(
    document_id: UUID,
    db: DbSession,
    version_id: UUID | None = Query(None),
    current_user: User = require_permission(DOCUMENTS_READ),
) -> DownloadReference:
    return document_service.get_download_reference(
        db, current_user, document_id, version_id
    )
```

## Step 20 — NEW migration `alembic/versions/d0p1docs0002_phase1_documents_versions.py`

```python
"""phase1 documents + document_versions

Revision ID: d0p1docs0002
Revises: a1p1audit0001
Create Date: 2026-12-26
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d0p1docs0002"
down_revision: Union[str, Sequence[str], None] = "a1p1audit0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

document_type = sa.Enum(
    "invoice", "purchase_order", "contract", "delivery_note", "bank_statement",
    "other",
    name="document_type",
)
document_status = sa.Enum(
    "uploaded", "validating", "queued", "ocr_processing", "extracting",
    "forensic_analysis", "business_analysis", "risk_calculation", "indexing",
    "completed", "failed_retryable", "failed_terminal",
    name="document_status",
)


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("uploaded_by", sa.Uuid(), nullable=False),
        sa.Column("original_filename", sa.String(500), nullable=False),
        sa.Column("mime_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("doc_type", document_type, server_default="other", nullable=False),
        sa.Column("source", sa.String(100), nullable=True),
        sa.Column("status", document_status, server_default="uploaded", nullable=False),
        sa.Column("status_detail", sa.String(1000), nullable=True),
        sa.Column("current_version_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "id", name="uq_documents_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "case_id"],
            ["cases.tenant_id", "cases.id"],
            ondelete="CASCADE",
            name="fk_documents_tenant_case",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "uploaded_by"],
            ["users.tenant_id", "users.id"],
            name="fk_documents_tenant_uploaded_by",
        ),
    )
    op.create_index("ix_documents_case_status", "documents", ["case_id", "status"])
    op.create_index("ix_documents_tenant_sha", "documents", ["tenant_id", "sha256"])
    op.create_index("ix_documents_deleted_at", "documents", ["deleted_at"])

    op.create_table(
        "document_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("storage_container", sa.String(100), nullable=False),
        sa.Column("storage_key", sa.String(1000), nullable=False),
        sa.Column("uploaded_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("tenant_id", "id", name="uq_docversions_tenant_id_id"),
        sa.UniqueConstraint("document_id", "version_no", name="uq_docversions_doc_version"),
        sa.UniqueConstraint("document_id", "sha256", name="uq_docversions_doc_sha"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            ondelete="CASCADE",
            name="fk_docversions_tenant_document",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "uploaded_by"],
            ["users.tenant_id", "users.id"],
            name="fk_docversions_tenant_uploaded_by",
        ),
    )


def downgrade() -> None:
    op.drop_table("document_versions")
    op.drop_table("documents")
    document_status.drop(op.get_bind(), checkfirst=True)
    document_type.drop(op.get_bind(), checkfirst=True)
```

## Step 21 — NEW migration `alembic/versions/5eedp1perm0003_phase1_documents_permissions.py`

Seeds `documents:*`, grants them per role, and **fixes the existing grants
(P2)** for every tenant already registered. Same literal-values style as
`0454d4d27ffc` — migrations are history and must not import application code.

```python
"""phase1 documents permissions + role-grant corrections

Revision ID: 5eedp1perm0003
Revises: d0p1docs0002
Create Date: 2026-12-26

Idempotent data migration:
1. seed documents:* permissions;
2. grant them to existing Admin/Manager/Reviewer/Viewer roles;
3. P2 corrections -- revoke cases:access_all from Manager and Reviewer,
   revoke Reviewer's case-management grants, and ensure Reviewer/Viewer hold
   the baseline read permissions.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "5eedp1perm0003"
down_revision: Union[str, Sequence[str], None] = "d0p1docs0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


PERMISSIONS: list[tuple[str, str, str]] = [
    ("documents", "create", "Upload documents to a case"),
    ("documents", "read", "View documents and extracted data"),
    ("documents", "update", "Retry processing / update metadata"),
    ("documents", "delete", "Soft-delete a document"),
]

# role name -> (resource, action) pairs the role must HOLD after this migration
GRANTS: dict[str, list[tuple[str, str]]] = {
    "Admin": [
        ("documents", "create"), ("documents", "read"),
        ("documents", "update"), ("documents", "delete"),
    ],
    "Manager": [
        ("documents", "create"), ("documents", "read"),
        ("documents", "update"), ("documents", "delete"),
    ],
    "Reviewer": [
        ("documents", "read"),
        ("users", "read"), ("roles", "read"), ("tenants", "read"),
        ("cases", "read"),
    ],
    "Viewer": [
        ("documents", "read"),
        ("users", "read"), ("roles", "read"), ("tenants", "read"),
        ("cases", "read"),
    ],
}

# role name -> (resource, action) pairs the role must NOT hold (P2 fix)
REVOKES: dict[str, list[tuple[str, str]]] = {
    "Manager": [("cases", "access_all")],
    "Reviewer": [
        ("cases", "access_all"), ("cases", "create"), ("cases", "update"),
        ("cases", "delete"), ("cases", "manage_members"),
    ],
}

_GRANT_SQL = sa.text(
    """
    INSERT INTO role_permissions (role_id, permission_id)
    SELECT r.id, p.id
    FROM roles r
    JOIN permissions p ON p.resource = :resource AND p.action = :action
    WHERE r.name = :role_name
    ON CONFLICT DO NOTHING
    """
)

_REVOKE_SQL = sa.text(
    """
    DELETE FROM role_permissions rp
    USING roles r, permissions p
    WHERE rp.role_id = r.id
      AND rp.permission_id = p.id
      AND r.name = :role_name
      AND p.resource = :resource
      AND p.action = :action
    """
)


def upgrade() -> None:
    connection = op.get_bind()

    for resource, action, description in PERMISSIONS:
        connection.execute(
            sa.text(
                """
                INSERT INTO permissions (id, resource, action, description)
                VALUES (gen_random_uuid(), :resource, :action, :description)
                ON CONFLICT (resource, action) DO NOTHING
                """
            ),
            {"resource": resource, "action": action, "description": description},
        )

    for role_name, pairs in GRANTS.items():
        for resource, action in pairs:
            connection.execute(
                _GRANT_SQL,
                {"role_name": role_name, "resource": resource, "action": action},
            )

    for role_name, pairs in REVOKES.items():
        for resource, action in pairs:
            connection.execute(
                _REVOKE_SQL,
                {"role_name": role_name, "resource": resource, "action": action},
            )


def downgrade() -> None:
    connection = op.get_bind()
    for resource, action, _ in PERMISSIONS:
        connection.execute(
            sa.text(
                "DELETE FROM permissions WHERE resource = :resource AND action = :action"
            ),
            {"resource": resource, "action": action},
        )
    # The P2 revocations are corrections; downgrade does not restore them.
```

## Step 22 — `pyproject.toml` and `.env`

**Add to `[project] dependencies` in `pyproject.toml`:**

```toml
    "azure-storage-blob",
    "azure-identity",
    "python-magic-bin; sys_platform == 'win32'",
    "python-magic; sys_platform != 'win32'",
    "python-multipart",
```

(`python-multipart` is required by FastAPI for `File(...)`/`Form(...)` routes.)

**Add to `.env`:**

```ini
# Azure Blob (leave unset to boot without storage; uploads will 400 clearly)
AZURE_STORAGE_CONNECTION_STRING=
```

---

## 23. Validations (consolidated reference)

| Rule | Where | On failure |
|---|---|---|
| `tenant_id` from token only | router/service | body value ignored |
| `case_number` stripped, non-blank, unique per tenant (active) | schema + service + partial index | 422 / 409 |
| status transition legal (ARCHIVED reopen = access_all only) | service | 409 / 403 |
| assigned manager exists in tenant | service (+ composite FK backstop) | 404 |
| last OWNER cannot be removed | service | 409 |
| non-member or nonexistent case | `assert_case_access` | **404 (identical)** |
| member but case role too low | `assert_case_access` | 403 |
| file non-empty / ≤ 50 MB | service | 400 / 413 |
| MIME sniffed from bytes, in allow-list | `sniff_mime` | 400 |
| filename sanitized | `sanitize_filename` | silent |
| malware scan (EICAR stub) | `scan_file_or_raise` | 400 |
| duplicate sha in case → return existing | service | 202 + `duplicate_of` |
| identical bytes as new version | DB `uq_docversions_doc_sha` | 409 |
| original immutable in storage | `put(overwrite=False)` | 409 |
| every mutation audited in-transaction | services | — |

## 24. Test checklist (+ key snippets)

Extend `tests/` following the existing style. Must-have cases:

```python
def test_non_member_gets_same_404_as_missing_case(client, case_in_other_membership):
    """Anti-enumeration: both responses are byte-identical 404s."""
    r1 = client.get(f"/api/v1/cases/{case_in_other_membership}", headers=member_less_user)
    r2 = client.get(f"/api/v1/cases/{uuid4()}", headers=member_less_user)
    assert r1.status_code == r2.status_code == 404
    assert r1.json()["detail"] == r2.json()["detail"]


def test_list_cases_is_member_scoped(client, two_cases_one_membership):
    r = client.get("/api/v1/cases", headers=plain_manager)
    ids = [c["id"] for c in r.json()["items"]]
    assert my_case_id in ids and other_case_id not in ids


def test_last_owner_cannot_be_removed(client, case_with_single_owner):
    r = client.delete(f"/api/v1/cases/{case_id}/members/{owner_id}", headers=manager)
    assert r.status_code == 409


def test_duplicate_upload_returns_existing(client, uploaded_pdf):
    r = client.post(f"/api/v1/cases/{case_id}/documents",
                    files={"file": ("same.pdf", pdf_bytes, "application/pdf")},
                    headers=analyst)
    assert r.status_code == 202
    assert r.json()["duplicate_of"] == first_document_id


def test_illegal_status_transition(client, archived_case):
    r = client.patch(f"/api/v1/cases/{case_id}", json={"status": "in_review"},
                     headers=manager)
    assert r.status_code in (403, 409)
```

Also cover: both gates independently (missing tenant perm → 403 even for a
member; member without perm → 403); spoofed `.pdf` (text bytes) → 400; EICAR
bytes → 400; oversized → 413; `supersedes` increments `version_no` and updates
`current_version_id`; every mutation produced its audit row; cross-tenant
access impossible (mirror `test_tenant_isolation.py`).

## 25. Done when

- [ ] All steps 1–22 applied; `alembic upgrade head` succeeds on a fresh DB **and** on the existing dev DB
- [ ] `pytest` green, including the new security tests
- [ ] Manual flow: register tenant → create case → add Reviewer member → upload invoice PDF → status `queued` → list documents → download via SAS link → `GET /cases/{id}/audit` shows `case.created`, `case.member_added`, `document.uploaded`, `document.downloaded`
- [ ] A second tenant's user sees none of it (404s everywhere)
- [ ] Phase 2 can start: the worker will pick up from `enqueue_processing`
