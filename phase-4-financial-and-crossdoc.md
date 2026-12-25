# Phase 4 — Financial Rules, Cross-Document Analysis, Risk & Findings
## Complete implementation guide (copy-paste ready)

> **Rewritten 2026-12-26.** Primary architecture source: workflow diagrams
> plate 07 — 9 deterministic rules → separate risk engine (normalize, **dedupe
> correlated evidence**, weight, **missing input = limitation not clean**) →
> historical risk scores (never overwritten) → findings (one per material
> failure, evidence-backed, `pending_review`).
>
> **Prerequisites:** Phases 1–3.

---

## 0. Folder structure

```
app/
├─ core/permissions.py                   # UPDATE (step 1)
├─ domains/
│  ├─ financial/                         # NEW
│  │  ├─ __init__.py                     # (empty)
│  │  ├─ enums.py                        # step 2
│  │  ├─ models.py                       # step 3
│  │  ├─ schemas.py                      # step 4
│  │  ├─ repository.py                   # step 5
│  │  ├─ rules/
│  │  │  ├─ __init__.py                  # (empty)
│  │  │  ├─ base.py                      # step 6
│  │  │  ├─ impl.py                      # step 7  (all 9 rules)
│  │  │  └─ registry.py                  # step 7
│  │  ├─ cross_document.py               # step 8
│  │  ├─ service.py                      # step 10
│  │  └─ router.py                       # step 11
│  └─ risk/
│     ├─ __init__.py                     # (empty)
│     └─ engine.py                       # step 9
├─ workers/tasks/
│  ├─ processing.py                      # UPDATE (step 12)
│  └─ analysis.py                        # NEW    (step 12)
alembic/versions/
├─ p4an0006_phase4_analysis_risk_findings.py     # step 13
└─ p4perm0007_phase4_permissions_and_rules.py    # step 14
```

## Step 1 — UPDATE `app/core/permissions.py`

Add after the `DOCUMENTS_*` block, append to `ALL_PERMISSIONS`, and extend
`SYSTEM_ROLES` as shown:

```python
ANALYSIS_RUN = PermissionDef("analysis", "run", "Start an analysis run")
ANALYSIS_READ = PermissionDef("analysis", "read", "View analysis results and risk scores")
FINDINGS_READ = PermissionDef("findings", "read", "View findings and evidence")
```

```python
# append inside ALL_PERMISSIONS:
    ANALYSIS_RUN, ANALYSIS_READ, FINDINGS_READ,
# SYSTEM_ROLES additions:
#   Manager  += (ANALYSIS_RUN, ANALYSIS_READ, FINDINGS_READ)
#   Reviewer += (ANALYSIS_READ, FINDINGS_READ)
#   Viewer   += (ANALYSIS_READ, FINDINGS_READ)
```

## Step 2 — NEW `app/domains/financial/enums.py`

```python
from enum import StrEnum


class RuleCategory(StrEnum):
    FINANCIAL = "financial"
    CROSS_DOCUMENT = "cross_document"
    CONSISTENCY = "consistency"


class AnalysisScope(StrEnum):
    DOCUMENT = "document"
    CASE = "case"


class AnalysisStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class RiskCategory(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class FindingSource(StrEnum):
    FORENSIC = "forensic"
    FINANCIAL = "financial"
    CROSS_DOCUMENT = "cross_document"
    EXTRACTION = "extraction"
    MANUAL = "manual"


class FindingStatus(StrEnum):
    PENDING_REVIEW = "pending_review"
    CONFIRMED = "confirmed"
    FALSE_POSITIVE = "false_positive"
    EXPLAINED = "explained"
    INCONCLUSIVE = "inconclusive"
```

## Step 3 — NEW `app/domains/financial/models.py`

```python
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer,
    Numeric, String, Text, UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base
from app.db.models.mixins import TimestampMixin
from app.domains.cases.enums import enum_column
from app.domains.financial.enums import (
    AnalysisScope, AnalysisStatus, FindingSource, FindingStatus,
    RiskCategory, RuleCategory,
)
from app.domains.forensics.enums import DetectorStatus, Severity


class AnalysisRule(TimestampMixin, Base):
    """Global, versioned rule catalog. Seeded by migration; thresholds live
    in default_config (documented), never hardcoded in rule code."""

    __tablename__ = "analysis_rules"

    __table_args__ = (
        UniqueConstraint("code", "version", name="uq_rules_code_version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(50), nullable=False)
    version: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[RuleCategory] = mapped_column(
        enum_column(RuleCategory, "rule_category"), nullable=False)
    default_config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=sa_true(), nullable=False)


def sa_true():
    from sqlalchemy import text
    return text("true")


class TenantRuleConfig(TimestampMixin, Base):
    """Per-tenant threshold overrides; defaults apply when absent."""

    __tablename__ = "tenant_rule_configs"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    code: Mapped[str] = mapped_column(String(50), primary_key=True)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False)


class AnalysisRun(TimestampMixin, Base):
    __tablename__ = "analysis_runs"

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "case_id"], ["cases.tenant_id", "cases.id"],
            ondelete="CASCADE", name="fk_analysis_runs_tenant_case"),
        ForeignKeyConstraint(
            ["tenant_id", "requested_by"], ["users.tenant_id", "users.id"],
            name="fk_analysis_runs_tenant_requested_by"),
        Index("ix_analysis_runs_case", "case_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    case_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    scope: Mapped[AnalysisScope] = mapped_column(
        enum_column(AnalysisScope, "analysis_scope"), nullable=False)
    status: Mapped[AnalysisStatus] = mapped_column(
        enum_column(AnalysisStatus, "analysis_status"),
        server_default=AnalysisStatus.PENDING.value, nullable=False)
    ruleset_version: Mapped[str] = mapped_column(String(50), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    requested_by: Mapped[uuid.UUID | None] = mapped_column(nullable=True)  # NULL = pipeline

    results: Mapped[list["AnalysisResult"]] = relationship(
        "AnalysisResult", back_populates="run", cascade="all, delete-orphan")


class AnalysisResult(TimestampMixin, Base):
    __tablename__ = "analysis_results"

    __table_args__ = (
        Index("ix_analysis_results_run", "run_id"),
        Index("ix_analysis_results_case_rule", "case_id", "rule_code"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=False)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    case_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    rule_code: Mapped[str] = mapped_column(String(50), nullable=False)
    rule_version: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[DetectorStatus] = mapped_column(
        enum_column(DetectorStatus, "detector_status"),
        server_default=DetectorStatus.OK.value, nullable=False)
    severity: Mapped[Severity] = mapped_column(
        enum_column(Severity, "severity"), nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)   # True = no issue
    result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    evidence_ref: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    expected: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    observed: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    run: Mapped["AnalysisRun"] = relationship("AnalysisRun", back_populates="results")


class RiskScore(Base):
    """Historical, append-only: recalculation inserts a NEW row."""

    __tablename__ = "risk_scores"

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "case_id"], ["cases.tenant_id", "cases.id"],
            ondelete="CASCADE", name="fk_risk_scores_tenant_case"),
        Index("ix_risk_scores_case_time", "case_id", "calculated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    case_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    analysis_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=False)
    score: Mapped[Decimal] = mapped_column(Numeric(6, 2), nullable=False)   # 0..100
    category: Mapped[RiskCategory] = mapped_column(
        enum_column(RiskCategory, "risk_category"), nullable=False)
    algorithm_version: Mapped[str] = mapped_column(String(20), nullable=False)
    contributions: Mapped[list] = mapped_column(JSONB, nullable=False)
    limitations: Mapped[list] = mapped_column(JSONB, nullable=False)
    calculated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)


class Finding(TimestampMixin, Base):
    __tablename__ = "findings"

    __table_args__ = (
        UniqueConstraint("analysis_run_id", "source_key",
                         name="uq_findings_run_source"),   # idempotent generation
        ForeignKeyConstraint(
            ["tenant_id", "case_id"], ["cases.tenant_id", "cases.id"],
            ondelete="CASCADE", name="fk_findings_tenant_case"),
        Index("ix_findings_case_status", "case_id", "status"),
        Index("ix_findings_case_severity", "case_id", "severity"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    case_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    source_type: Mapped[FindingSource] = mapped_column(
        enum_column(FindingSource, "finding_source"), nullable=False)
    source_key: Mapped[str] = mapped_column(String(200), nullable=False)
    rule_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    rule_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    analysis_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("analysis_runs.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(50), nullable=False)
    severity: Mapped[Severity] = mapped_column(
        enum_column(Severity, "severity"), nullable=False)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    expected: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    observed: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[FindingStatus] = mapped_column(
        enum_column(FindingStatus, "finding_status"),
        server_default=FindingStatus.PENDING_REVIEW.value, nullable=False)
    # Phase 5 adds last_reviewed_by / last_reviewed_at.

    evidence: Mapped[list["FindingEvidence"]] = relationship(
        "FindingEvidence", back_populates="finding", cascade="all, delete-orphan")


class FindingEvidence(TimestampMixin, Base):
    __tablename__ = "finding_evidence"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    finding_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("findings.id", ondelete="CASCADE"), nullable=False)
    evidence_type: Mapped[str] = mapped_column(String(50), nullable=False)
    # document | page | field | forensic_result | analysis_result | comparison | invoice | purchase_order
    ref_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    page_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bbox: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)

    finding: Mapped["Finding"] = relationship("Finding", back_populates="evidence")
```

> Fix the helper: delete the stray `def sa_true()` and instead write
> `server_default=sa.text("true")` inline — i.e. add `from sqlalchemy import text`
> and use `server_default=text("true")` on `AnalysisRule.enabled`.

Register all six models in `app/db/models/__init__.py`.

## Step 4 — NEW `app/domains/financial/schemas.py`

```python
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.domains.financial.enums import FindingStatus


class AnalysisRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    case_id: UUID
    document_id: UUID | None
    scope: str
    status: str
    ruleset_version: str
    started_at: datetime | None
    completed_at: datetime | None
    requested_by: UUID | None


class AnalysisResultRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    rule_code: str
    rule_version: str
    status: str
    severity: str
    passed: bool
    result: dict | None
    evidence_ref: dict | None
    expected: dict | None
    observed: dict | None


class AnalysisRunDetailRead(AnalysisRunRead):
    results: list[AnalysisResultRead] = []


class RiskScoreRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    score: Decimal
    category: str
    algorithm_version: str
    contributions: list
    limitations: list
    calculated_at: datetime


class FindingEvidenceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    evidence_type: str
    ref_id: UUID | None
    page_no: int | None
    bbox: list | None
    note: str | None


class FindingRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    case_id: UUID
    document_id: UUID | None
    source_type: str
    rule_code: str | None
    title: str
    description: str
    category: str
    severity: str
    confidence: Decimal | None
    expected: dict | None
    observed: dict | None
    status: FindingStatus
    created_at: datetime


class CaseAnalysisSummaryRead(BaseModel):
    latest_risk: RiskScoreRead | None
    findings_total: int
    findings_pending: int
    runs_total: int


class StartAnalysisAccepted(BaseModel):
    run_id: UUID
    status: str
```

## Step 5 — NEW `app/domains/financial/repository.py`

```python
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.domains.financial.enums import FindingStatus
from app.domains.financial.models import (
    AnalysisRule, AnalysisRun, Finding, RiskScore, TenantRuleConfig,
)


def create_run(db: Session, run: AnalysisRun) -> AnalysisRun:
    db.add(run)
    db.flush()
    return run


def get_run(db: Session, tenant_id: UUID, run_id: UUID) -> AnalysisRun | None:
    stmt = (
        select(AnalysisRun)
        .options(selectinload(AnalysisRun.results))
        .where(AnalysisRun.tenant_id == tenant_id, AnalysisRun.id == run_id)
    )
    return db.scalar(stmt)


def count_runs_for_case(db: Session, tenant_id: UUID, case_id: UUID) -> int:
    stmt = (select(func.count()).select_from(AnalysisRun)
            .where(AnalysisRun.tenant_id == tenant_id, AnalysisRun.case_id == case_id))
    return db.scalar(stmt)


def enabled_rules(db: Session) -> list[AnalysisRule]:
    return list(db.scalars(
        select(AnalysisRule).where(AnalysisRule.enabled.is_(True))).all())


def rule_config(db: Session, tenant_id: UUID, code: str,
                default: dict) -> dict:
    row = db.scalar(select(TenantRuleConfig).where(
        TenantRuleConfig.tenant_id == tenant_id, TenantRuleConfig.code == code))
    return {**default, **(row.config if row else {})}


def add_risk_score(db: Session, score: RiskScore) -> RiskScore:
    db.add(score)          # append-only: never update an existing row
    db.flush()
    return score


def latest_risk_for_case(db: Session, tenant_id: UUID,
                         case_id: UUID) -> RiskScore | None:
    stmt = (select(RiskScore)
            .where(RiskScore.tenant_id == tenant_id, RiskScore.case_id == case_id)
            .order_by(RiskScore.calculated_at.desc()))
    return db.scalars(stmt).first()


def risk_for_run(db: Session, tenant_id: UUID, run_id: UUID) -> RiskScore | None:
    stmt = select(RiskScore).where(
        RiskScore.tenant_id == tenant_id, RiskScore.analysis_run_id == run_id)
    return db.scalar(stmt)


def get_finding(db: Session, tenant_id: UUID, finding_id: UUID) -> Finding | None:
    stmt = (select(Finding).options(selectinload(Finding.evidence))
            .where(Finding.tenant_id == tenant_id, Finding.id == finding_id))
    return db.scalar(stmt)


def finding_exists(db: Session, run_id: UUID, source_key: str) -> bool:
    stmt = select(func.count()).select_from(Finding).where(
        Finding.analysis_run_id == run_id, Finding.source_key == source_key)
    return (db.scalar(stmt) or 0) > 0


def list_findings_for_case(
    db: Session, tenant_id: UUID, case_id: UUID, *,
    skip: int = 0, limit: int = 50,
    status: FindingStatus | None = None, severity: str | None = None,
) -> tuple[list[Finding], int]:
    base = select(Finding).where(Finding.tenant_id == tenant_id,
                                 Finding.case_id == case_id)
    if status is not None:
        base = base.where(Finding.status == status)
    if severity is not None:
        base = base.where(Finding.severity == severity)
    total = db.scalar(select(func.count()).select_from(base.subquery()))
    items = list(db.scalars(
        base.order_by(Finding.created_at.desc()).offset(skip).limit(limit)).all())
    return items, total


def count_findings(db: Session, tenant_id: UUID, case_id: UUID,
                   pending_only: bool = False) -> int:
    stmt = (select(func.count()).select_from(Finding)
            .where(Finding.tenant_id == tenant_id, Finding.case_id == case_id))
    if pending_only:
        stmt = stmt.where(Finding.status == FindingStatus.PENDING_REVIEW)
    return db.scalar(stmt)
```

## Step 6 — NEW `app/domains/financial/rules/base.py`

```python
"""Rule contract. Rules are deterministic: same inputs -> same result. All
thresholds come from ctx.config (defaults seeded in analysis_rules, overridable
per tenant) -- a literal threshold inside rule code is a review failure."""

from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

from sqlalchemy.orm import Session

from app.domains.documents.models import Document
from app.domains.extraction.models import Invoice, PurchaseOrder
from app.domains.forensics.models import ForensicResult


@dataclass
class RuleContext:
    db: Session
    tenant_id: object
    case_id: object
    document: Document | None
    invoice: Invoice | None
    purchase_orders: list[PurchaseOrder]
    prior_invoices: list[Invoice]          # same vendor, tenant-wide, excl. current
    forensic_results: list[ForensicResult]
    config: dict                            # merged defaults + tenant override
    run_date: date


@dataclass
class RuleOutcome:
    rule_code: str
    rule_version: str
    passed: bool
    severity: str = "info"
    status: str = "ok"                      # ok | skipped | not_applicable | error
    result: dict | None = None
    evidence_ref: dict | None = None
    expected: dict | None = None
    observed: dict | None = None
    title: str | None = None                # used for the generated finding
    description: str | None = None


class Rule(Protocol):
    code: str
    version: str
    category: str
    default_config: dict

    def applies_to(self, ctx: RuleContext) -> bool: ...
    def evaluate(self, ctx: RuleContext) -> RuleOutcome: ...
```

## Step 7 — NEW `app/domains/financial/rules/impl.py` + `registry.py`

**`impl.py`** (all 9 rules from diagram plate 07):

```python
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher
from statistics import mean, stdev

from app.domains.financial.rules.base import RuleContext, RuleOutcome


def _skip(code, version, reason) -> RuleOutcome:
    return RuleOutcome(rule_code=code, rule_version=version, passed=True,
                       status="skipped", result={"reason": reason})


class DupInvoiceRule:
    code, version, category = "DUP_INVOICE", "1.0", "financial"
    default_config = {"amount_tolerance": 0.01, "date_window_days": 45}

    def applies_to(self, ctx): return ctx.invoice is not None

    def evaluate(self, ctx: RuleContext) -> RuleOutcome:
        inv = ctx.invoice
        for prior in ctx.prior_invoices:
            exact = (inv.invoice_number and prior.invoice_number == inv.invoice_number)
            near = (
                inv.total is not None and prior.total is not None
                and abs(inv.total - prior.total)
                    <= Decimal(str(ctx.config["amount_tolerance"]))
                and inv.invoice_date and prior.invoice_date
                and abs((inv.invoice_date - prior.invoice_date).days)
                    <= ctx.config["date_window_days"]
            )
            if exact or near:
                kind = "exact number reuse" if exact else "near-duplicate (amount+date window)"
                return RuleOutcome(
                    rule_code=self.code, rule_version=self.version,
                    passed=False, severity="high" if exact else "medium",
                    title=f"Possible duplicate invoice ({kind})",
                    description=(
                        f"Invoice {inv.invoice_number or '?'} matches prior invoice "
                        f"{prior.invoice_number or '?'} from the same vendor: {kind}."),
                    expected={"invoice_number": "unique per vendor"},
                    observed={"current": inv.invoice_number,
                              "prior": prior.invoice_number,
                              "prior_total": str(prior.total)},
                    evidence_ref={"invoice_id": str(inv.id),
                                  "prior_invoice_id": str(prior.id)},
                )
        return RuleOutcome(rule_code=self.code, rule_version=self.version, passed=True)


class InvoicePoMismatchRule:
    code, version, category = "INVOICE_PO_MISMATCH", "1.0", "cross_document"
    default_config = {"amount_tolerance_pct": 1.0}

    def applies_to(self, ctx): return ctx.invoice is not None

    def evaluate(self, ctx: RuleContext) -> RuleOutcome:
        inv = ctx.invoice
        if not inv.po_number:
            return _skip(self.code, self.version, "invoice carries no PO reference")
        po = next((p for p in ctx.purchase_orders if p.po_number == inv.po_number), None)
        if po is None:
            return RuleOutcome(
                rule_code=self.code, rule_version=self.version, passed=False,
                severity="medium",
                title=f"Referenced purchase order {inv.po_number} not found in evidence",
                description=f"Invoice references PO {inv.po_number}, but no matching PO document exists in this tenant's processed evidence.",
                observed={"po_number": inv.po_number},
                evidence_ref={"invoice_id": str(inv.id)})
        if inv.total is None or po.total is None:
            return _skip(self.code, self.version, "totals unavailable on one side")
        if inv.currency and po.currency and inv.currency != po.currency:
            return _skip(self.code, self.version,
                         f"currency mismatch {inv.currency} vs {po.currency} — amounts not compared")
        tolerance = po.total * Decimal(str(ctx.config["amount_tolerance_pct"])) / 100
        if abs(inv.total - po.total) > tolerance:
            return RuleOutcome(
                rule_code=self.code, rule_version=self.version, passed=False,
                severity="high",
                title=f"Invoice total exceeds PO {po.po_number} beyond tolerance",
                description=(f"Invoice bills {inv.total} against PO total {po.total} "
                             f"(tolerance {ctx.config['amount_tolerance_pct']}%)."),
                expected={"po_total": str(po.total)},
                observed={"invoice_total": str(inv.total)},
                evidence_ref={"invoice_id": str(inv.id), "po_id": str(po.id)})
        return RuleOutcome(rule_code=self.code, rule_version=self.version, passed=True)


class TaxArithmeticRule:
    code, version, category = "TAX_ARITHMETIC", "1.0", "financial"
    default_config = {"rounding_tolerance": 0.05, "plausible_rates": [0, 5, 12, 18, 28]}

    def applies_to(self, ctx): return ctx.invoice is not None

    def evaluate(self, ctx: RuleContext) -> RuleOutcome:
        inv = ctx.invoice
        if inv.subtotal is None or inv.tax_total is None or inv.total is None:
            return _skip(self.code, self.version, "subtotal/tax/total not all extracted")
        gap = abs((inv.subtotal + inv.tax_total) - inv.total)
        if gap > Decimal(str(ctx.config["rounding_tolerance"])):
            return RuleOutcome(
                rule_code=self.code, rule_version=self.version, passed=False,
                severity="high",
                title="Stated total disagrees with subtotal + tax",
                description=f"{inv.subtotal} + {inv.tax_total} = {inv.subtotal + inv.tax_total}, but the document states {inv.total} (gap {gap}).",
                expected={"total": str(inv.subtotal + inv.tax_total)},
                observed={"stated_total": str(inv.total)},
                evidence_ref={"invoice_id": str(inv.id)})
        if inv.subtotal and inv.subtotal > 0:
            rate = float(inv.tax_total / inv.subtotal * 100)
            if not any(abs(rate - r) < 0.75 for r in ctx.config["plausible_rates"]):
                return RuleOutcome(
                    rule_code=self.code, rule_version=self.version, passed=False,
                    severity="medium",
                    title=f"Implausible tax rate ({rate:.1f}%)",
                    description=f"Effective tax rate {rate:.2f}% matches none of the configured plausible rates {ctx.config['plausible_rates']}.",
                    observed={"effective_rate_pct": round(rate, 2)},
                    evidence_ref={"invoice_id": str(inv.id)})
        return RuleOutcome(rule_code=self.code, rule_version=self.version, passed=True)


class VendorMismatchRule:
    code, version, category = "VENDOR_MISMATCH", "1.0", "cross_document"
    default_config = {"fuzzy_threshold": 0.85}

    def applies_to(self, ctx): return ctx.invoice is not None and bool(ctx.invoice.po_number)

    def evaluate(self, ctx: RuleContext) -> RuleOutcome:
        inv = ctx.invoice
        po = next((p for p in ctx.purchase_orders if p.po_number == inv.po_number), None)
        if po is None or not po.vendor_name or not inv.vendor_name:
            return _skip(self.code, self.version, "no PO vendor to compare against")
        ratio = SequenceMatcher(None, inv.vendor_name.lower().strip(),
                                po.vendor_name.lower().strip()).ratio()
        if ratio >= 0.999:
            return RuleOutcome(rule_code=self.code, rule_version=self.version, passed=True)
        # fuzzy: NEVER silently merged -- report with match_type semantics
        match_type = "probable" if ratio >= ctx.config["fuzzy_threshold"] else "uncertain"
        return RuleOutcome(
            rule_code=self.code, rule_version=self.version, passed=False,
            severity="medium" if match_type == "uncertain" else "low",
            title=f"Invoice vendor differs from PO vendor ({match_type} match, {ratio:.2f})",
            description=(f"Invoice vendor '{inv.vendor_name}' vs PO vendor "
                         f"'{po.vendor_name}' — similarity {ratio:.2f}; distinct "
                         f"entities are never silently merged."),
            expected={"vendor": po.vendor_name},
            observed={"vendor": inv.vendor_name, "similarity": round(ratio, 3),
                      "match_type": match_type},
            evidence_ref={"invoice_id": str(inv.id), "po_id": str(po.id)})


class DatePatternRule:
    code, version, category = "DATE_PATTERN", "1.0", "financial"
    default_config = {"flag_weekend": True}

    def applies_to(self, ctx): return ctx.invoice is not None

    def evaluate(self, ctx: RuleContext) -> RuleOutcome:
        inv = ctx.invoice
        issues = []
        if inv.invoice_date:
            if inv.invoice_date > ctx.run_date:
                issues.append(f"invoice date {inv.invoice_date} is in the future")
            if ctx.config["flag_weekend"] and inv.invoice_date.weekday() >= 5:
                issues.append(f"invoice dated on a weekend ({inv.invoice_date:%A})")
        if inv.invoice_date and inv.due_date and inv.due_date < inv.invoice_date:
            issues.append("due date precedes the invoice date")
        if not issues:
            return RuleOutcome(rule_code=self.code, rule_version=self.version, passed=True)
        return RuleOutcome(
            rule_code=self.code, rule_version=self.version, passed=False,
            severity="medium",
            title="Date anomaly on invoice",
            description="; ".join(issues) + ".",
            observed={"invoice_date": str(inv.invoice_date),
                      "due_date": str(inv.due_date)},
            evidence_ref={"invoice_id": str(inv.id)})


class UnusualAmountRule:
    code, version, category = "UNUSUAL_AMOUNT", "1.0", "financial"
    default_config = {"z_threshold": 3.0, "min_history": 4}

    def applies_to(self, ctx): return ctx.invoice is not None and ctx.invoice.total is not None

    def evaluate(self, ctx: RuleContext) -> RuleOutcome:
        history = [float(p.total) for p in ctx.prior_invoices if p.total is not None]
        if len(history) < ctx.config["min_history"]:
            return _skip(self.code, self.version,
                         f"vendor history too small ({len(history)} < {ctx.config['min_history']})")
        mu, sigma = mean(history), (stdev(history) if len(history) > 1 else 0.0)
        current = float(ctx.invoice.total)
        if sigma == 0:
            z = 0.0 if current == mu else 99.0
        else:
            z = abs(current - mu) / sigma
        if z < ctx.config["z_threshold"]:
            return RuleOutcome(rule_code=self.code, rule_version=self.version, passed=True)
        return RuleOutcome(
            rule_code=self.code, rule_version=self.version, passed=False,
            severity="high",
            title=f"Amount is an outlier vs vendor history (z≈{z:.1f})",
            description=(f"Total {current:,.2f} vs vendor mean {mu:,.2f} over "
                         f"{len(history)} prior invoices."),
            expected={"vendor_mean": round(mu, 2), "history_n": len(history)},
            observed={"total": current, "z_score": round(z, 2)},
            evidence_ref={"invoice_id": str(ctx.invoice.id)},
            result={"note": "history scope: same vendor within this tenant"})


class BankInconsistencyRule:
    code, version, category = "BANK_INCONSISTENCY", "1.0", "cross_document"
    default_config = {"min_history": 1}

    def applies_to(self, ctx): return ctx.invoice is not None and bool(ctx.invoice.bank_account)

    def evaluate(self, ctx: RuleContext) -> RuleOutcome:
        seen = {p.bank_account for p in ctx.prior_invoices if p.bank_account}
        if len(seen) < ctx.config["min_history"]:
            return _skip(self.code, self.version, "no prior beneficiary account on record for this vendor")
        if ctx.invoice.bank_account in seen:
            return RuleOutcome(rule_code=self.code, rule_version=self.version, passed=True)
        return RuleOutcome(
            rule_code=self.code, rule_version=self.version, passed=False,
            severity="high",
            title="Beneficiary account differs from this vendor's history",
            description=("The invoice requests payment to an account not seen on any "
                         "prior invoice from this vendor — a common redirection pattern. "
                         "A legitimately authorised banking change is the alternative explanation."),
            expected={"known_accounts": sorted(seen)},
            observed={"account": ctx.invoice.bank_account},
            evidence_ref={"invoice_id": str(ctx.invoice.id)})


class LineItemMismatchRule:
    code, version, category = "LINE_ITEM_MISMATCH", "1.0", "financial"
    default_config = {"tolerance": 0.05}

    def applies_to(self, ctx): return ctx.invoice is not None

    def evaluate(self, ctx: RuleContext) -> RuleOutcome:
        inv = ctx.invoice
        items = list(inv.line_items or [])
        if not items:
            return _skip(self.code, self.version, "no line items extracted for this invoice")
        tol = Decimal(str(ctx.config["tolerance"]))
        problems = []
        for item in items:
            if item.quantity is not None and item.unit_price is not None and item.amount is not None:
                if abs(item.quantity * item.unit_price - item.amount) > tol:
                    problems.append(f"line {item.line_no}: {item.quantity}×{item.unit_price} ≠ {item.amount}")
        line_sum = sum((i.amount for i in items if i.amount is not None), Decimal("0"))
        if inv.subtotal is not None and abs(line_sum - inv.subtotal) > tol:
            problems.append(f"lines sum to {line_sum} but subtotal states {inv.subtotal}")
        if not problems:
            return RuleOutcome(rule_code=self.code, rule_version=self.version, passed=True)
        return RuleOutcome(
            rule_code=self.code, rule_version=self.version, passed=False,
            severity="high",
            title="Line items do not reconcile",
            description="; ".join(problems) + ".",
            observed={"problems": problems},
            evidence_ref={"invoice_id": str(inv.id)})


class MissingFieldsRule:
    code, version, category = "MISSING_FIELDS", "1.0", "consistency"
    default_config = {"required": ["invoice_number", "vendor_name", "invoice_date", "total"]}

    def applies_to(self, ctx): return ctx.invoice is not None

    def evaluate(self, ctx: RuleContext) -> RuleOutcome:
        inv = ctx.invoice
        missing = [f for f in ctx.config["required"] if getattr(inv, f, None) in (None, "")]
        if not missing:
            return RuleOutcome(rule_code=self.code, rule_version=self.version, passed=True)
        return RuleOutcome(
            rule_code=self.code, rule_version=self.version, passed=False,
            severity="medium",
            title=f"Required fields missing: {', '.join(missing)}",
            description="Required invoice fields could not be extracted (or were below confidence). They are flagged, never silently treated as authoritative.",
            observed={"missing": missing},
            evidence_ref={"invoice_id": str(inv.id)})
```

**`registry.py`:**

```python
from app.domains.financial.rules.impl import (
    BankInconsistencyRule, DatePatternRule, DupInvoiceRule,
    InvoicePoMismatchRule, LineItemMismatchRule, MissingFieldsRule,
    TaxArithmeticRule, UnusualAmountRule, VendorMismatchRule,
)

RULES = [
    DupInvoiceRule(), InvoicePoMismatchRule(), TaxArithmeticRule(),
    VendorMismatchRule(), DatePatternRule(), UnusualAmountRule(),
    BankInconsistencyRule(), LineItemMismatchRule(), MissingFieldsRule(),
]

RULESET_VERSION = "ruleset-1.0"
```

## Step 8 — NEW `app/domains/financial/cross_document.py`

```python
"""Cross-document linking: Invoice -> PO within the tenant. Fuzzy vendor
matches are RECORDED with match_type, never silently merged (diagram plate 07)."""

from decimal import Decimal
from difflib import SequenceMatcher
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.domains.extraction import repository as extraction_repository
from app.domains.extraction.enums import MatchType
from app.domains.extraction.models import Invoice, InvoicePurchaseOrder


def link_invoice_to_pos(db: Session, tenant_id: UUID, invoice: Invoice) -> list[dict]:
    """Returns link descriptors; persists invoice_purchase_orders rows."""
    db.execute(delete(InvoicePurchaseOrder).where(
        InvoicePurchaseOrder.invoice_id == invoice.id))
    links: list[dict] = []

    if invoice.po_number:
        po = extraction_repository.get_po_by_number(db, tenant_id, invoice.po_number)
        if po is not None:
            similarity = 1.0
            match_type = MatchType.EXACT
            if invoice.vendor_name and po.vendor_name:
                similarity = SequenceMatcher(
                    None, invoice.vendor_name.lower(), po.vendor_name.lower()).ratio()
                if similarity < 0.999:
                    match_type = MatchType.PROBABLE if similarity >= 0.85 else MatchType.UNCERTAIN
            db.add(InvoicePurchaseOrder(
                invoice_id=invoice.id, purchase_order_id=po.id,
                tenant_id=tenant_id, match_type=match_type,
                confidence=Decimal(str(round(similarity, 4)))))
            links.append({"po_id": str(po.id), "po_number": po.po_number,
                          "match_type": match_type.value,
                          "confidence": round(similarity, 3)})
    db.flush()
    return links
```

## Step 9 — NEW `app/domains/risk/engine.py`

```python
"""Risk aggregation -- separate from detectors and rules (diagram plate 07).

Contract:
  1. normalize each signal to 0..1
  2. DEDUPLICATE correlated evidence (same correlation_key counted once, max value)
  3. weight per configurable table
  4. MISSING inputs lower nothing silently -- they are recorded as limitations
  5. map aggregate -> category via configurable thresholds
No blind summation. Deterministic: same signals -> same score.
"""

from dataclasses import dataclass

ALGORITHM_VERSION = "risk-agg-1.0"

# severity -> normalized signal value
SEVERITY_VALUE = {"info": 0.0, "low": 0.25, "medium": 0.55, "high": 0.9}

# source weights (sum does not need to be 1; score is normalized)
DEFAULT_WEIGHTS = {
    "forensic": 0.35,
    "financial": 0.30,
    "cross_document": 0.25,
    "extraction": 0.10,
}

CATEGORY_THRESHOLDS = [(75.0, "critical"), (55.0, "high"), (30.0, "medium"), (0.0, "low")]


@dataclass
class Signal:
    source: str              # forensic | financial | cross_document | extraction
    code: str                # detector or rule code
    severity: str            # info/low/medium/high
    correlation_key: str     # same root cause -> same key -> counted once
    detail: str = ""


@dataclass
class RiskComputation:
    score: float             # 0..100
    category: str
    contributions: list[dict]
    limitations: list[str]


def calculate(signals: list[Signal], limitations: list[str],
              weights: dict | None = None) -> RiskComputation:
    weights = weights or DEFAULT_WEIGHTS

    # 2. dedupe: keep the strongest signal per correlation_key
    strongest: dict[str, Signal] = {}
    collapsed = 0
    for s in signals:
        existing = strongest.get(s.correlation_key)
        if existing is None or SEVERITY_VALUE[s.severity] > SEVERITY_VALUE[existing.severity]:
            if existing is not None:
                collapsed += 1
            strongest[s.correlation_key] = s
        elif existing is not None:
            collapsed += 1
    if collapsed:
        limitations = limitations + [
            f"{collapsed} correlated signal(s) collapsed to avoid double-counting"]

    # 3. weight + 1. normalize
    contributions = []
    weighted_sum = 0.0
    weight_total = 0.0
    for s in strongest.values():
        value = SEVERITY_VALUE[s.severity]
        weight = weights.get(s.source, 0.1)
        points = round(value * weight * 100, 2)
        weighted_sum += value * weight
        weight_total += weight
        contributions.append({
            "signal": s.code, "source": s.source, "severity": s.severity,
            "weight": weight, "value": value, "contribution": points,
            "detail": s.detail[:200],
        })

    score = round((weighted_sum / weight_total) * 100, 2) if weight_total else 0.0
    category = next(cat for threshold, cat in CATEGORY_THRESHOLDS if score >= threshold)
    contributions.sort(key=lambda c: -c["contribution"])
    return RiskComputation(score=score, category=category,
                           contributions=contributions, limitations=limitations)
```

## Step 10 — NEW `app/domains/financial/service.py`

```python
"""Analysis orchestration: rules -> results -> risk -> findings. Called by the
worker (document scope, after forensics) and by the API (case scope)."""

from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.db.models.user import User
from app.dependencies.authorization import assert_case_access
from app.domains.audit import repository as audit_repository
from app.domains.cases.enums import CaseRole
from app.domains.documents import repository as documents_repository
from app.domains.extraction import repository as extraction_repository
from app.domains.financial import cross_document
from app.domains.financial import repository as financial_repository
from app.domains.financial.enums import (
    AnalysisScope, AnalysisStatus, FindingSource, FindingStatus,
)
from app.domains.financial.models import (
    AnalysisResult, AnalysisRun, Finding, FindingEvidence, RiskScore,
)
from app.domains.financial.rules.base import RuleContext
from app.domains.financial.rules.registry import RULES, RULESET_VERSION
from app.domains.financial.schemas import CaseAnalysisSummaryRead, RiskScoreRead
from app.domains.forensics import repository as forensics_repository
from app.domains.risk import engine as risk_engine


def run_analysis(db: Session, tenant_id: UUID, case_id: UUID,
                 document_id: UUID | None, requested_by: UUID | None) -> AnalysisRun:
    """One run = rules + risk + findings, committed together at the end."""
    run = AnalysisRun(
        tenant_id=tenant_id, case_id=case_id, document_id=document_id,
        scope=AnalysisScope.DOCUMENT if document_id else AnalysisScope.CASE,
        status=AnalysisStatus.RUNNING, ruleset_version=RULESET_VERSION,
        started_at=datetime.now(timezone.utc), requested_by=requested_by,
    )
    financial_repository.create_run(db, run)

    documents = ([documents_repository.get_by_id(db, tenant_id, document_id)]
                 if document_id else
                 documents_repository.list_for_case(db, tenant_id, case_id, limit=500))
    documents = [d for d in documents if d is not None]

    signals: list[risk_engine.Signal] = []
    limitations: list[str] = []
    any_error = False

    for doc in documents:
        if doc.current_version_id is None:
            limitations.append(f"{doc.original_filename}: no processed version — excluded")
            continue
        invoice = extraction_repository.get_invoice(db, tenant_id, doc.current_version_id)
        prior = []
        if invoice is not None and invoice.vendor_name:
            prior = [i for i in extraction_repository.list_invoices_for_vendor(
                        db, tenant_id, invoice.vendor_name) if i.id != invoice.id]
        forensic_run = forensics_repository.latest_run(db, tenant_id, doc.current_version_id)
        forensic_results = list(forensic_run.results) if forensic_run else []
        if forensic_run is None:
            limitations.append(
                f"{doc.original_filename}: forensic analysis has not run — "
                f"missing input recorded, NOT treated as clean")

        if invoice is not None:
            cross_document.link_invoice_to_pos(db, tenant_id, invoice)

        pos = []
        if invoice is not None and invoice.po_number:
            po = extraction_repository.get_po_by_number(db, tenant_id, invoice.po_number)
            pos = [po] if po else []

        ctx = RuleContext(
            db=db, tenant_id=tenant_id, case_id=case_id, document=doc,
            invoice=invoice, purchase_orders=pos, prior_invoices=prior,
            forensic_results=forensic_results, config={},
            run_date=datetime.now(timezone.utc).date(),
        )

        for rule in RULES:
            ctx.config = financial_repository.rule_config(
                db, tenant_id, rule.code, rule.default_config)
            try:
                if not rule.applies_to(ctx):
                    outcome = None
                else:
                    outcome = rule.evaluate(ctx)
            except Exception as exc:
                any_error = True
                db.add(AnalysisResult(
                    run_id=run.id, tenant_id=tenant_id, case_id=case_id,
                    rule_code=rule.code, rule_version=rule.version,
                    status="error", severity="info", passed=True,
                    result={"error": str(exc)[:300],
                            "document_id": str(doc.id)}))
                limitations.append(f"rule {rule.code} errored on {doc.original_filename}")
                continue
            if outcome is None:
                continue
            db.add(AnalysisResult(
                run_id=run.id, tenant_id=tenant_id, case_id=case_id,
                rule_code=outcome.rule_code, rule_version=outcome.rule_version,
                status=outcome.status, severity=outcome.severity,
                passed=outcome.passed, result=outcome.result,
                evidence_ref={**(outcome.evidence_ref or {}),
                              "document_id": str(doc.id)},
                expected=outcome.expected, observed=outcome.observed))
            if outcome.status == "skipped":
                limitations.append(
                    f"{rule.code} skipped on {doc.original_filename}: "
                    f"{(outcome.result or {}).get('reason', '')}")
            if not outcome.passed:
                signals.append(risk_engine.Signal(
                    source="cross_document" if rule.category == "cross_document" else "financial",
                    code=outcome.rule_code, severity=outcome.severity,
                    correlation_key=f"{outcome.rule_code}:{doc.id}",
                    detail=outcome.title or ""))
                _ensure_finding(db, tenant_id, case_id, doc.id, run, outcome)

        # forensic signals feed the same risk engine (correlated by detector+doc)
        for fr in forensic_results:
            if fr.severity.value in ("medium", "high"):
                signals.append(risk_engine.Signal(
                    source="forensic", code=fr.detector_code,
                    severity=fr.severity.value,
                    correlation_key=f"{fr.detector_code}:{doc.id}",
                    detail=fr.description[:120]))

    computation = risk_engine.calculate(signals, limitations)
    financial_repository.add_risk_score(db, RiskScore(
        tenant_id=tenant_id, case_id=case_id, document_id=document_id,
        analysis_run_id=run.id, score=Decimal(str(computation.score)),
        category=computation.category,
        algorithm_version=risk_engine.ALGORITHM_VERSION,
        contributions=computation.contributions,
        limitations=computation.limitations,
    ))

    run.status = AnalysisStatus.PARTIAL if any_error else AnalysisStatus.COMPLETED
    run.completed_at = datetime.now(timezone.utc)
    audit_repository.record(
        db, tenant_id=tenant_id, case_id=case_id, actor_user_id=requested_by,
        action="analysis.completed", entity_type="analysis_run", entity_id=run.id,
        metadata={"ruleset": RULESET_VERSION, "score": computation.score,
                  "category": computation.category})
    db.commit()
    db.refresh(run)
    return run


def _ensure_finding(db, tenant_id, case_id, document_id, run, outcome) -> None:
    """Idempotent per (run, source_key); only material failures become findings."""
    if outcome.severity not in ("medium", "high"):
        return
    source_key = f"{outcome.rule_code}:{document_id}"
    if financial_repository.finding_exists(db, run.id, source_key):
        return
    finding = Finding(
        tenant_id=tenant_id, case_id=case_id, document_id=document_id,
        source_type=(FindingSource.CROSS_DOCUMENT
                     if outcome.rule_code in ("INVOICE_PO_MISMATCH", "VENDOR_MISMATCH",
                                              "BANK_INCONSISTENCY")
                     else FindingSource.FINANCIAL),
        source_key=source_key,
        rule_code=outcome.rule_code, rule_version=outcome.rule_version,
        analysis_run_id=run.id,
        title=outcome.title or outcome.rule_code,
        description=outcome.description or "",
        category=outcome.rule_code.lower(),
        severity=outcome.severity,
        expected=outcome.expected, observed=outcome.observed,
        status=FindingStatus.PENDING_REVIEW,
    )
    finding.evidence = [FindingEvidence(
        tenant_id=tenant_id, evidence_type="document", ref_id=document_id,
        note=f"raised by {outcome.rule_code} v{outcome.rule_version}")]
    if outcome.evidence_ref:
        for key, value in outcome.evidence_ref.items():
            if key.endswith("_id") and key != "document_id":
                finding.evidence.append(FindingEvidence(
                    tenant_id=tenant_id, evidence_type=key[:-3],
                    ref_id=UUID(value) if isinstance(value, str) else None,
                    note=key))
    db.add(finding)
    db.flush()


# ------------------------------- API side ----------------------------------

def start_case_analysis(db: Session, current_user: User, case_id: UUID) -> AnalysisRun:
    assert_case_access(db, current_user, case_id, CaseRole.VIEWER)
    run = AnalysisRun(
        tenant_id=current_user.tenant_id, case_id=case_id, document_id=None,
        scope=AnalysisScope.CASE, status=AnalysisStatus.PENDING,
        ruleset_version=RULESET_VERSION, requested_by=current_user.id)
    financial_repository.create_run(db, run)
    audit_repository.record(
        db, tenant_id=current_user.tenant_id, case_id=case_id,
        actor_user_id=current_user.id, action="analysis.requested",
        entity_type="analysis_run", entity_id=run.id)
    db.commit()
    db.refresh(run)

    from app.workers.tasks.analysis import run_case_analysis
    run_case_analysis.delay(str(current_user.tenant_id), str(case_id),
                            str(run.id), str(current_user.id))
    return run


def get_run_authorized(db: Session, current_user: User, run_id: UUID) -> AnalysisRun:
    run = financial_repository.get_run(db, current_user.tenant_id, run_id)
    if run is None:
        raise NotFoundError("Analysis run not found")
    assert_case_access(db, current_user, run.case_id, CaseRole.VIEWER)
    return run


def get_run_risk(db: Session, current_user: User, run_id: UUID) -> RiskScoreRead:
    run = get_run_authorized(db, current_user, run_id)
    score = financial_repository.risk_for_run(db, current_user.tenant_id, run.id)
    if score is None:
        raise NotFoundError("No risk score for this run yet")
    return RiskScoreRead.model_validate(score)


def case_summary(db: Session, current_user: User, case_id: UUID) -> CaseAnalysisSummaryRead:
    assert_case_access(db, current_user, case_id, CaseRole.VIEWER)
    tenant_id = current_user.tenant_id
    latest = financial_repository.latest_risk_for_case(db, tenant_id, case_id)
    return CaseAnalysisSummaryRead(
        latest_risk=RiskScoreRead.model_validate(latest) if latest else None,
        findings_total=financial_repository.count_findings(db, tenant_id, case_id),
        findings_pending=financial_repository.count_findings(db, tenant_id, case_id,
                                                             pending_only=True),
        runs_total=financial_repository.count_runs_for_case(db, tenant_id, case_id),
    )
```

## Step 11 — NEW `app/domains/financial/router.py`

```python
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from app.core.permissions import ANALYSIS_READ, ANALYSIS_RUN, FINDINGS_READ
from app.db.models.user import User
from app.dependencies.auth import DbSession
from app.dependencies.authorization import require_case_access, require_permission
from app.domains.cases.enums import CaseRole
from app.domains.financial import repository as financial_repository
from app.domains.financial import service as analysis_service
from app.domains.financial.enums import FindingStatus
from app.domains.financial.schemas import (
    AnalysisRunDetailRead, CaseAnalysisSummaryRead, FindingRead,
    RiskScoreRead, StartAnalysisAccepted,
)
from app.schemas.common import Page
from app.schemas.errors import ErrorResponse

router = APIRouter(tags=["analysis"])

_ERR = {
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
}


@router.post("/cases/{case_id}/analysis", response_model=StartAnalysisAccepted,
             status_code=status.HTTP_202_ACCEPTED, responses=_ERR)
def start_analysis(
    case_id: UUID,
    db: DbSession,
    _perm: User = require_permission(ANALYSIS_RUN),
    current_user: User = Depends(require_case_access(CaseRole.VIEWER)),
) -> StartAnalysisAccepted:
    run = analysis_service.start_case_analysis(db, current_user, case_id)
    return StartAnalysisAccepted(run_id=run.id, status=run.status.value)


@router.get("/analysis/{run_id}", response_model=AnalysisRunDetailRead, responses=_ERR)
def get_analysis(
    run_id: UUID,
    db: DbSession,
    current_user: User = require_permission(ANALYSIS_READ),
) -> AnalysisRunDetailRead:
    return analysis_service.get_run_authorized(db, current_user, run_id)


@router.get("/analysis/{run_id}/risk", response_model=RiskScoreRead, responses=_ERR)
def get_analysis_risk(
    run_id: UUID,
    db: DbSession,
    current_user: User = require_permission(ANALYSIS_READ),
) -> RiskScoreRead:
    return analysis_service.get_run_risk(db, current_user, run_id)


@router.get("/cases/{case_id}/analysis/summary",
            response_model=CaseAnalysisSummaryRead, responses=_ERR)
def analysis_summary(
    case_id: UUID,
    db: DbSession,
    _perm: User = require_permission(ANALYSIS_READ),
    current_user: User = Depends(require_case_access(CaseRole.VIEWER)),
) -> CaseAnalysisSummaryRead:
    return analysis_service.case_summary(db, current_user, case_id)


@router.get("/cases/{case_id}/findings", response_model=Page[FindingRead], responses=_ERR)
def list_findings(
    case_id: UUID,
    db: DbSession,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    status_filter: FindingStatus | None = Query(None, alias="status"),
    severity: str | None = Query(None),
    _perm: User = require_permission(FINDINGS_READ),
    current_user: User = Depends(require_case_access(CaseRole.VIEWER)),
) -> Page[FindingRead]:
    items, total = financial_repository.list_findings_for_case(
        db, current_user.tenant_id, case_id,
        skip=skip, limit=limit, status=status_filter, severity=severity)
    return Page[FindingRead](
        items=[FindingRead.model_validate(f) for f in items],
        total=total, skip=skip, limit=limit)
```

Mount: `api_router.include_router(financial_router)` (import as usual).

## Step 12 — Worker wiring

**NEW `app/workers/tasks/analysis.py`:**

```python
import logging
from uuid import UUID

from app.db.database import SessionLocal
from app.domains.financial import service as analysis_service
from app.domains.financial.enums import AnalysisStatus
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(bind=True, max_retries=3, name="analysis.run_case_analysis")
def run_case_analysis(self, tenant_id: str, case_id: str,
                      run_id: str, requested_by: str) -> None:
    db = SessionLocal()
    try:
        # The pre-created PENDING run exists for immediate API feedback; the
        # orchestrator creates the definitive run, so mark the placeholder.
        from app.domains.financial import repository as financial_repository
        placeholder = financial_repository.get_run(db, UUID(tenant_id), UUID(run_id))
        analysis_service.run_analysis(
            db, UUID(tenant_id), UUID(case_id), None, UUID(requested_by))
        if placeholder is not None:
            placeholder.status = AnalysisStatus.COMPLETED
            db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("case analysis failed case=%s", case_id)
        raise self.retry(exc=exc, countdown=30)
    finally:
        db.close()
```

**UPDATE `app/workers/tasks/processing.py`** — replace the Phase-4 splice marker:

```python
        # --- Phase 4: business analysis + risk -------------------------------
        _set_status(db, t, d, DocumentStatus.BUSINESS_ANALYSIS)
        from app.domains.documents import repository as documents_repository_
        from app.domains.financial import service as analysis_service
        doc_row = documents_repository_.get_by_id(db, t, d)
        _set_status(db, t, d, DocumentStatus.RISK_CALCULATION)
        analysis_service.run_analysis(db, t, doc_row.case_id, d, None)
```

## Step 13 — NEW migration `p4an0006_phase4_analysis_risk_findings.py`

```python
"""phase4 analysis, risk, findings

Revision ID: p4an0006
Revises: p3for0005
Create Date: 2026-12-26
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "p4an0006"
down_revision: Union[str, Sequence[str], None] = "p3for0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

rule_category = sa.Enum("financial", "cross_document", "consistency", name="rule_category")
analysis_scope = sa.Enum("document", "case", name="analysis_scope")
analysis_status = sa.Enum("pending", "running", "completed", "partial", "failed",
                          name="analysis_status")
risk_category = sa.Enum("low", "medium", "high", "critical", name="risk_category")
finding_source = sa.Enum("forensic", "financial", "cross_document", "extraction",
                         "manual", name="finding_source")
finding_status = sa.Enum("pending_review", "confirmed", "false_positive",
                         "explained", "inconclusive", name="finding_status")
# reuse existing types created in phase 3:
severity = postgresql.ENUM(name="severity", create_type=False)
detector_status = postgresql.ENUM(name="detector_status", create_type=False)

_ts = lambda: [
    sa.Column("created_at", sa.DateTime(timezone=True),
              server_default=sa.text("now()"), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True),
              server_default=sa.text("now()"), nullable=False),
]


def upgrade() -> None:
    op.create_table(
        "analysis_rules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("code", sa.String(50), nullable=False),
        sa.Column("version", sa.String(20), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("category", rule_category, nullable=False),
        sa.Column("default_config", postgresql.JSONB(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        *_ts(),
        sa.UniqueConstraint("code", "version", name="uq_rules_code_version"),
    )

    op.create_table(
        "tenant_rule_configs",
        sa.Column("tenant_id", sa.Uuid(),
                  sa.ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("code", sa.String(50), primary_key=True),
        sa.Column("config", postgresql.JSONB(), nullable=False),
        *_ts(),
    )

    op.create_table(
        "analysis_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("scope", analysis_scope, nullable=False),
        sa.Column("status", analysis_status, server_default="pending", nullable=False),
        sa.Column("ruleset_version", sa.String(50), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        *_ts(),
        sa.ForeignKeyConstraint(["tenant_id", "case_id"],
                                ["cases.tenant_id", "cases.id"],
                                ondelete="CASCADE", name="fk_analysis_runs_tenant_case"),
        sa.ForeignKeyConstraint(["tenant_id", "requested_by"],
                                ["users.tenant_id", "users.id"],
                                name="fk_analysis_runs_tenant_requested_by"),
    )
    op.create_index("ix_analysis_runs_case", "analysis_runs", ["case_id"])

    op.create_table(
        "analysis_results",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(),
                  sa.ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("rule_code", sa.String(50), nullable=False),
        sa.Column("rule_version", sa.String(20), nullable=False),
        sa.Column("status", detector_status, server_default="ok", nullable=False),
        sa.Column("severity", severity, nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("evidence_ref", postgresql.JSONB(), nullable=True),
        sa.Column("expected", postgresql.JSONB(), nullable=True),
        sa.Column("observed", postgresql.JSONB(), nullable=True),
        *_ts(),
    )
    op.create_index("ix_analysis_results_run", "analysis_results", ["run_id"])
    op.create_index("ix_analysis_results_case_rule", "analysis_results",
                    ["case_id", "rule_code"])

    op.create_table(
        "risk_scores",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("analysis_run_id", sa.Uuid(),
                  sa.ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("score", sa.Numeric(6, 2), nullable=False),
        sa.Column("category", risk_category, nullable=False),
        sa.Column("algorithm_version", sa.String(20), nullable=False),
        sa.Column("contributions", postgresql.JSONB(), nullable=False),
        sa.Column("limitations", postgresql.JSONB(), nullable=False),
        sa.Column("calculated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id", "case_id"],
                                ["cases.tenant_id", "cases.id"],
                                ondelete="CASCADE", name="fk_risk_scores_tenant_case"),
    )
    op.create_index("ix_risk_scores_case_time", "risk_scores",
                    ["case_id", "calculated_at"])

    op.create_table(
        "findings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("source_type", finding_source, nullable=False),
        sa.Column("source_key", sa.String(200), nullable=False),
        sa.Column("rule_code", sa.String(50), nullable=True),
        sa.Column("rule_version", sa.String(20), nullable=True),
        sa.Column("analysis_run_id", sa.Uuid(),
                  sa.ForeignKey("analysis_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("category", sa.String(50), nullable=False),
        sa.Column("severity", severity, nullable=False),
        sa.Column("confidence", sa.Numeric(5, 4), nullable=True),
        sa.Column("expected", postgresql.JSONB(), nullable=True),
        sa.Column("observed", postgresql.JSONB(), nullable=True),
        sa.Column("status", finding_status, server_default="pending_review",
                  nullable=False),
        *_ts(),
        sa.UniqueConstraint("analysis_run_id", "source_key",
                            name="uq_findings_run_source"),
        sa.ForeignKeyConstraint(["tenant_id", "case_id"],
                                ["cases.tenant_id", "cases.id"],
                                ondelete="CASCADE", name="fk_findings_tenant_case"),
    )
    op.create_index("ix_findings_case_status", "findings", ["case_id", "status"])
    op.create_index("ix_findings_case_severity", "findings", ["case_id", "severity"])

    op.create_table(
        "finding_evidence",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("finding_id", sa.Uuid(),
                  sa.ForeignKey("findings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("evidence_type", sa.String(50), nullable=False),
        sa.Column("ref_id", sa.Uuid(), nullable=True),
        sa.Column("page_no", sa.Integer(), nullable=True),
        sa.Column("bbox", postgresql.JSONB(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        *_ts(),
    )


def downgrade() -> None:
    for t in ("finding_evidence", "findings", "risk_scores", "analysis_results",
              "analysis_runs", "tenant_rule_configs", "analysis_rules"):
        op.drop_table(t)
    for e in (finding_status, finding_source, risk_category, analysis_status,
              analysis_scope, rule_category):
        e.drop(op.get_bind(), checkfirst=True)
```

## Step 14 — NEW migration `p4perm0007_phase4_permissions_and_rules.py`

```python
"""phase4 permissions + rule catalog seed

Revision ID: p4perm0007
Revises: p4an0006
Create Date: 2026-12-26
"""

import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "p4perm0007"
down_revision: Union[str, Sequence[str], None] = "p4an0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PERMISSIONS = [
    ("analysis", "run", "Start an analysis run"),
    ("analysis", "read", "View analysis results and risk scores"),
    ("findings", "read", "View findings and evidence"),
]
GRANTS = {
    "Admin":    [("analysis", "run"), ("analysis", "read"), ("findings", "read")],
    "Manager":  [("analysis", "run"), ("analysis", "read"), ("findings", "read")],
    "Reviewer": [("analysis", "read"), ("findings", "read")],
    "Viewer":   [("analysis", "read"), ("findings", "read")],
}

RULES = [
    ("DUP_INVOICE", "1.0", "Duplicate invoice", "Same vendor + invoice number, or near-duplicate amount within a date window.", "financial", {"amount_tolerance": 0.01, "date_window_days": 45}),
    ("INVOICE_PO_MISMATCH", "1.0", "Invoice / PO mismatch", "Invoice total vs linked purchase order total.", "cross_document", {"amount_tolerance_pct": 1.0}),
    ("TAX_ARITHMETIC", "1.0", "Tax arithmetic", "subtotal + tax == total; tax rate plausibility.", "financial", {"rounding_tolerance": 0.05, "plausible_rates": [0, 5, 12, 18, 28]}),
    ("VENDOR_MISMATCH", "1.0", "Vendor mismatch", "Invoice vendor vs PO vendor (fuzzy, explainable, never silently merged).", "cross_document", {"fuzzy_threshold": 0.85}),
    ("DATE_PATTERN", "1.0", "Date pattern anomaly", "Weekend / future / inverted dates.", "financial", {"flag_weekend": True}),
    ("UNUSUAL_AMOUNT", "1.0", "Unusual amount", "Outlier vs vendor history (z-score).", "financial", {"z_threshold": 3.0, "min_history": 4}),
    ("BANK_INCONSISTENCY", "1.0", "Bank inconsistency", "Beneficiary account differs from the vendor's history.", "cross_document", {"min_history": 1}),
    ("LINE_ITEM_MISMATCH", "1.0", "Line item mismatch", "qty × price vs amount; lines vs subtotal.", "financial", {"tolerance": 0.05}),
    ("MISSING_FIELDS", "1.0", "Missing required fields", "Required fields absent or below confidence.", "consistency", {"required": ["invoice_number", "vendor_name", "invoice_date", "total"]}),
]


def upgrade() -> None:
    conn = op.get_bind()
    for resource, action, description in PERMISSIONS:
        conn.execute(sa.text(
            """INSERT INTO permissions (id, resource, action, description)
               VALUES (gen_random_uuid(), :r, :a, :d)
               ON CONFLICT (resource, action) DO NOTHING"""),
            {"r": resource, "a": action, "d": description})
    for role_name, pairs in GRANTS.items():
        for resource, action in pairs:
            conn.execute(sa.text(
                """INSERT INTO role_permissions (role_id, permission_id)
                   SELECT r.id, p.id FROM roles r
                   JOIN permissions p ON p.resource = :r AND p.action = :a
                   WHERE r.name = :n ON CONFLICT DO NOTHING"""),
                {"n": role_name, "r": resource, "a": action})
    for code, version, name, description, category, config in RULES:
        conn.execute(sa.text(
            """INSERT INTO analysis_rules
               (id, code, version, name, description, category, default_config, enabled,
                created_at, updated_at)
               VALUES (gen_random_uuid(), :c, :v, :n, :d, :cat, :cfg, true, now(), now())
               ON CONFLICT (code, version) DO NOTHING"""),
            {"c": code, "v": version, "n": name, "d": description,
             "cat": category, "cfg": json.dumps(config)})


def downgrade() -> None:
    conn = op.get_bind()
    for code, version, *_ in RULES:
        conn.execute(sa.text(
            "DELETE FROM analysis_rules WHERE code = :c AND version = :v"),
            {"c": code, "v": version})
    for resource, action, _ in PERMISSIONS:
        conn.execute(sa.text(
            "DELETE FROM permissions WHERE resource = :r AND action = :a"),
            {"r": resource, "a": action})
```

---

## 15. Validations

| Rule | Where | On failure |
|---|---|---|
| thresholds from config, never literals | every rule reads `ctx.config` | — |
| currency match before amount compare | `INVOICE_PO_MISMATCH` | skipped + reason |
| fuzzy vendor match → match_type, never merged | `VENDOR_MISMATCH`, `cross_document.py` | finding, not merge |
| missing input → limitation, not clean | `run_analysis` collects limitations | recorded on risk score |
| correlated signals not double-counted | `risk_engine.calculate` dedupe | collapsed count in limitations |
| findings idempotent per (run, source_key) | DB unique + `finding_exists` | no duplicates |
| risk scores append-only | `add_risk_score` (insert only) | history preserved |
| both gates on every route | router | 403 / 404 |

## 16. Tests & acceptance

- **Per rule (drive with the synthetic corpus):** `INV-1003` → `INVOICE_PO_MISMATCH`
  high; `INV-1004` → `TAX_ARITHMETIC`; `INV-dup-of-1001` → `DUP_INVOICE`;
  Globex `INV-2006` after the 5 history invoices → `UNUSUAL_AMOUNT`;
  `INV-1008` after `INV-1001` → `BANK_INCONSISTENCY`; within-tolerance
  `INV-1022` → **no** mismatch finding (false-positive control).
- **Risk engine:** same signals twice → identical score; two signals with the
  same `correlation_key` → counted once; empty signals → score 0 / low;
  missing forensic run → limitation string present.
- **Findings:** re-running the same analysis run → no duplicate findings
  (unique constraint); material (medium+) failures only.
- **Acceptance:** `POST /cases/{id}/analysis` → 202 with run_id; run completes →
  `GET /analysis/{run}/risk` shows score + visible contributions + limitations;
  `GET /cases/{id}/findings` lists pending findings with expected/observed.
```
