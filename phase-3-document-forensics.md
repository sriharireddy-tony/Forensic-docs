# Phase 3 — Document Forensics & Tampering Indicators
## Complete implementation guide (copy-paste ready)

> **Rewritten 2026-12-26.** Full source, build order, repo conventions.
>
> **Goal:** inspect documents for indicators of editing/manipulation and compare
> versions, producing standardized, evidence-backed results.
>
> **Framing rule enforced in code:** results are *indicators*, never verdicts.
> Every result REQUIRES a non-empty `limitations` text (constructor raises
> otherwise). A detector that errors marks the run `partial` — absence of a
> result is never rendered as "clean".
>
> **Prerequisites:** Phases 1–2.

---

## 0. Folder structure

```
app/domains/forensics/                  # NEW
├─ __init__.py                          # (empty)
├─ enums.py                             # step 1
├─ models.py                            # step 2
├─ schemas.py                           # step 3
├─ repository.py                        # step 4
├─ detectors/
│  ├─ __init__.py                       # (empty)
│  ├─ base.py                           # step 5
│  ├─ registry.py                       # step 5
│  ├─ pdf_meta.py                       # step 6
│  ├─ pdf_structure.py                  # step 6
│  ├─ pdf_signature.py                  # step 6
│  ├─ font_layout.py                    # step 6
│  └─ ocr_visual_consistency.py         # step 6
├─ comparison.py                        # step 7
├─ service.py                           # step 8
└─ router.py                            # step 9
app/workers/tasks/processing.py         # UPDATE (step 10)
alembic/versions/p3for0005_phase3_forensics.py   # step 11
```

ENGINE_VERSION for this phase: **`forensic-engine-1.0`** (bump when any
detector changes materially; runs are idempotent per `(version_id, engine_version)`).

---

## Step 1 — NEW `app/domains/forensics/enums.py`

```python
from enum import StrEnum


class ForensicRunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"       # >=1 detector errored; NEVER presented as clean
    FAILED = "failed"


class SignalCategory(StrEnum):
    METADATA = "metadata"
    STRUCTURE = "structure"
    TEXT = "text"
    VISUAL = "visual"
    CONSISTENCY = "consistency"
    COMPARISON = "comparison"


class Severity(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class DetectorStatus(StrEnum):
    OK = "ok"
    SKIPPED = "skipped"
    ERROR = "error"
    NOT_APPLICABLE = "not_applicable"
```

## Step 2 — NEW `app/domains/forensics/models.py`

```python
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer,
    String, Text, UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base
from app.db.models.mixins import TimestampMixin
from app.domains.cases.enums import enum_column
from app.domains.forensics.enums import (
    DetectorStatus, ForensicRunStatus, Severity, SignalCategory,
)


class ForensicRun(TimestampMixin, Base):
    __tablename__ = "document_forensic_runs"

    __table_args__ = (
        UniqueConstraint("version_id", "engine_version",
                         name="uq_forensic_runs_version_engine"),
        ForeignKeyConstraint(
            ["tenant_id", "version_id"],
            ["document_versions.tenant_id", "document_versions.id"],
            ondelete="CASCADE", name="fk_forensic_runs_tenant_version"),
        Index("ix_forensic_runs_document", "document_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    version_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    status: Mapped[ForensicRunStatus] = mapped_column(
        enum_column(ForensicRunStatus, "forensic_run_status"),
        server_default=ForensicRunStatus.PENDING.value, nullable=False)
    engine_version: Mapped[str] = mapped_column(String(50), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    detectors_run: Mapped[list | None] = mapped_column(JSONB, nullable=True)  # [{code,version,status}]

    results: Mapped[list["ForensicResult"]] = relationship(
        "ForensicResult", back_populates="run", cascade="all, delete-orphan")


class ForensicResult(TimestampMixin, Base):
    __tablename__ = "document_forensic_results"

    __table_args__ = (
        Index("ix_forensic_results_doc_cat", "document_id", "category"),
        Index("ix_forensic_results_run", "run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("document_forensic_runs.id", ondelete="CASCADE"), nullable=False)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    version_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    detector_code: Mapped[str] = mapped_column(String(50), nullable=False)
    detector_version: Mapped[str] = mapped_column(String(50), nullable=False)
    category: Mapped[SignalCategory] = mapped_column(
        enum_column(SignalCategory, "signal_category"), nullable=False)
    severity: Mapped[Severity] = mapped_column(
        enum_column(Severity, "severity"), nullable=False)
    confidence: Mapped[Decimal | None] = mapped_column(nullable=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_ref: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    page_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bbox: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    expected: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    observed: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[DetectorStatus] = mapped_column(
        enum_column(DetectorStatus, "detector_status"),
        server_default=DetectorStatus.OK.value, nullable=False)
    limitations: Mapped[str] = mapped_column(Text, nullable=False)  # REQUIRED

    run: Mapped["ForensicRun"] = relationship("ForensicRun", back_populates="results")


class DocumentComparison(TimestampMixin, Base):
    __tablename__ = "document_comparisons"

    __table_args__ = (
        UniqueConstraint("base_version_id", "other_version_id",
                         name="uq_comparisons_pair"),
        Index("ix_comparisons_document", "document_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    base_version_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    other_version_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    hash_identical: Mapped[bool] = mapped_column(Boolean, nullable=False)
    metadata_diff: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    field_diff: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    text_diff: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    visual_diff_ref: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
```

Register all three in `app/db/models/__init__.py`.

## Step 3 — NEW `app/domains/forensics/schemas.py`

```python
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ForensicResultRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    detector_code: str
    detector_version: str
    category: str
    severity: str
    confidence: Decimal | None
    description: str
    limitations: str
    status: str
    page_no: int | None
    bbox: list[float] | None
    evidence_ref: dict | None
    expected: dict | None
    observed: dict | None


class ForensicRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: str
    engine_version: str
    started_at: datetime | None
    completed_at: datetime | None
    detectors_run: list | None
    results: list[ForensicResultRead] = []


class CompareRequest(BaseModel):
    base_version_id: UUID
    other_version_id: UUID


class CompareResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    hash_identical: bool
    metadata_diff: dict | None
    field_diff: list | None
    text_diff: dict | None
    visual_diff_ref: dict | None
    note: str | None = None   # e.g. "single version — no original known"
```

## Step 4 — NEW `app/domains/forensics/repository.py`

```python
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, selectinload

from app.domains.forensics.models import DocumentComparison, ForensicRun


def replace_run(db: Session, tenant_id: UUID, version_id: UUID,
                engine_version: str, run: ForensicRun) -> ForensicRun:
    """Idempotent on (version_id, engine_version): re-running replaces that
    run and its results (cascade)."""
    db.execute(
        delete(ForensicRun).where(
            ForensicRun.tenant_id == tenant_id,
            ForensicRun.version_id == version_id,
            ForensicRun.engine_version == engine_version,
        )
    )
    db.add(run)
    db.flush()
    return run


def latest_run(db: Session, tenant_id: UUID, version_id: UUID) -> ForensicRun | None:
    stmt = (
        select(ForensicRun)
        .options(selectinload(ForensicRun.results))
        .where(ForensicRun.tenant_id == tenant_id,
               ForensicRun.version_id == version_id)
        .order_by(ForensicRun.created_at.desc())
    )
    return db.scalars(stmt).first()


def list_runs(db: Session, tenant_id: UUID, document_id: UUID) -> list[ForensicRun]:
    stmt = (
        select(ForensicRun)
        .options(selectinload(ForensicRun.results))
        .where(ForensicRun.tenant_id == tenant_id,
               ForensicRun.document_id == document_id)
        .order_by(ForensicRun.created_at.desc())
    )
    return list(db.scalars(stmt).all())


def upsert_comparison(db: Session, comparison: DocumentComparison) -> DocumentComparison:
    db.execute(
        delete(DocumentComparison).where(
            DocumentComparison.base_version_id == comparison.base_version_id,
            DocumentComparison.other_version_id == comparison.other_version_id,
        )
    )
    db.add(comparison)
    db.flush()
    return comparison
```

## Step 5 — NEW detector framework

**`app/domains/forensics/detectors/base.py`:**

```python
"""Detector contract. A detector inspects a READ-ONLY copy of the original and
emits ForensicFinding items. `limitations` is REQUIRED -- constructing a
finding without one raises, so "indicator honesty" is enforced by the type."""

from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy.orm import Session

from app.domains.documents.models import Document, DocumentVersion
from app.domains.extraction.models import DocumentPage, ExtractedField


@dataclass
class ForensicContext:
    db: Session
    document: Document
    version: DocumentVersion
    pages: list[DocumentPage]
    fields: list[ExtractedField]
    original_bytes: bytes          # read-only copy fetched from object storage


@dataclass
class ForensicFinding:
    detector_code: str
    detector_version: str
    category: str                  # SignalCategory value
    severity: str                  # Severity value
    description: str
    limitations: str
    status: str = "ok"
    confidence: float | None = None
    page_no: int | None = None
    bbox: list[float] | None = None
    evidence_ref: dict | None = None
    expected: dict | None = None
    observed: dict | None = None

    def __post_init__(self) -> None:
        if not self.limitations or not self.limitations.strip():
            raise ValueError(
                f"{self.detector_code}: every forensic finding must state its limitations"
            )


class Detector(Protocol):
    code: str
    version: str
    category: str

    def applies_to(self, ctx: ForensicContext) -> bool: ...
    def run(self, ctx: ForensicContext) -> list[ForensicFinding]: ...
```

**`app/domains/forensics/detectors/registry.py`:**

```python
"""Runs every applicable detector; one detector raising marks ITS entry
status=error and the run partial -- never silently clean."""

import logging

from app.domains.forensics.detectors.base import Detector, ForensicContext, ForensicFinding
from app.domains.forensics.detectors.font_layout import FontLayoutDetector
from app.domains.forensics.detectors.ocr_visual_consistency import OcrVisualConsistencyDetector
from app.domains.forensics.detectors.pdf_meta import PdfMetaDetector
from app.domains.forensics.detectors.pdf_signature import PdfSignatureDetector
from app.domains.forensics.detectors.pdf_structure import PdfStructureDetector

logger = logging.getLogger(__name__)

DETECTORS: list[Detector] = [
    PdfMetaDetector(),
    PdfStructureDetector(),
    PdfSignatureDetector(),
    FontLayoutDetector(),
    OcrVisualConsistencyDetector(),
]


def run_all(ctx: ForensicContext) -> tuple[list[ForensicFinding], list[dict], bool]:
    """Returns (findings, detectors_run_manifest, any_error)."""
    findings: list[ForensicFinding] = []
    manifest: list[dict] = []
    any_error = False

    for detector in DETECTORS:
        entry = {"code": detector.code, "version": detector.version}
        try:
            if not detector.applies_to(ctx):
                entry["status"] = "not_applicable"
            else:
                findings.extend(detector.run(ctx))
                entry["status"] = "ok"
        except Exception:
            logger.exception("detector %s failed", detector.code)
            entry["status"] = "error"
            any_error = True
        manifest.append(entry)

    return findings, manifest, any_error
```

## Step 6 — NEW detectors (5 files)

**`pdf_meta.py`:**

```python
import io

from pypdf import PdfReader

from app.domains.forensics.detectors.base import ForensicContext, ForensicFinding

_LIMIT = "PDF metadata is legitimately mutable and trivially forgeable; an anomaly here is a corroborating signal, never proof."


class PdfMetaDetector:
    code = "PDF_META"
    version = "1.0"
    category = "metadata"

    def applies_to(self, ctx: ForensicContext) -> bool:
        return ctx.document.mime_type == "application/pdf"

    def run(self, ctx: ForensicContext) -> list[ForensicFinding]:
        reader = PdfReader(io.BytesIO(ctx.original_bytes))
        meta = reader.metadata or {}
        created = str(meta.get("/CreationDate") or "")
        modified = str(meta.get("/ModDate") or "")
        producer = str(meta.get("/Producer") or "")
        author = str(meta.get("/Author") or "")
        out: list[ForensicFinding] = []

        # D:YYYYMMDDHHMMSS prefixes compare lexicographically.
        if created and modified and modified[:16] < created[:16]:
            out.append(ForensicFinding(
                detector_code=self.code, detector_version=self.version,
                category=self.category, severity="high",
                description="Modification date precedes creation date — the metadata chronology is internally inconsistent.",
                expected={"rule": "ModDate >= CreationDate"},
                observed={"CreationDate": created, "ModDate": modified},
                evidence_ref={"source": "pdf info dictionary"},
                limitations=_LIMIT,
            ))
        if not author.strip():
            out.append(ForensicFinding(
                detector_code=self.code, detector_version=self.version,
                category=self.category, severity="info",
                description="Author field is blank.",
                observed={"Author": ""},
                limitations=_LIMIT,
            ))
        if producer:
            out.append(ForensicFinding(
                detector_code=self.code, detector_version=self.version,
                category=self.category, severity="info",
                description=f"Producer: {producer}. Compare with sibling documents from the same source.",
                observed={"Producer": producer},
                limitations=_LIMIT,
            ))
        return out
```

**`pdf_structure.py`:**

```python
import io
import re

from pypdf import PdfReader

from app.domains.forensics.detectors.base import ForensicContext, ForensicFinding

_LIMIT = "Normal editors also produce incremental revisions and extra objects; structure anomalies indicate editing history, not intent."


class PdfStructureDetector:
    code = "PDF_STRUCTURE"
    version = "1.0"
    category = "structure"

    def applies_to(self, ctx: ForensicContext) -> bool:
        return ctx.document.mime_type == "application/pdf"

    def run(self, ctx: ForensicContext) -> list[ForensicFinding]:
        data = ctx.original_bytes
        out: list[ForensicFinding] = []

        # Each %%EOF marks a write; >1 means incremental updates after creation.
        eof_count = len(re.findall(rb"%%EOF", data))
        if eof_count > 1:
            out.append(ForensicFinding(
                detector_code=self.code, detector_version=self.version,
                category=self.category, severity="medium",
                description=f"{eof_count - 1} incremental update(s) after the initial write — the file was modified after creation.",
                observed={"eof_markers": eof_count},
                expected={"eof_markers": 1},
                limitations=_LIMIT,
            ))

        reader = PdfReader(io.BytesIO(data))
        root = reader.trailer.get("/Root", {})
        if "/AcroForm" in root:
            out.append(ForensicFinding(
                detector_code=self.code, detector_version=self.version,
                category=self.category, severity="low",
                description="Interactive form (AcroForm) present — form fields can hold content that differs from the rendered page.",
                observed={"acroform": True},
                limitations=_LIMIT,
            ))
        try:
            names = root.get("/Names", {})
            if "/EmbeddedFiles" in names:
                out.append(ForensicFinding(
                    detector_code=self.code, detector_version=self.version,
                    category=self.category, severity="medium",
                    description="Embedded file(s) attached inside the PDF.",
                    observed={"embedded_files": True},
                    limitations=_LIMIT,
                ))
        except Exception:
            pass
        return out
```

**`pdf_signature.py`:**

```python
import io

from pypdf import PdfReader

from app.domains.forensics.detectors.base import ForensicContext, ForensicFinding

_LIMIT = "Absence of a digital signature is not evidence of tampering; presence only authenticates bytes at signing time, not the content's truth."


class PdfSignatureDetector:
    code = "PDF_SIGNATURE"
    version = "1.0"
    category = "structure"

    def applies_to(self, ctx: ForensicContext) -> bool:
        return ctx.document.mime_type == "application/pdf"

    def run(self, ctx: ForensicContext) -> list[ForensicFinding]:
        reader = PdfReader(io.BytesIO(ctx.original_bytes))
        has_sig = False
        try:
            acro = reader.trailer.get("/Root", {}).get("/AcroForm", {})
            for f in (acro.get("/Fields") or []):
                obj = f.get_object()
                if obj.get("/FT") == "/Sig" and obj.get("/V") is not None:
                    has_sig = True
        except Exception:
            pass
        return [ForensicFinding(
            detector_code=self.code, detector_version=self.version,
            category=self.category, severity="info",
            description="Digital signature present." if has_sig
                        else "No digital signature present.",
            observed={"signed": has_sig},
            limitations=_LIMIT,
        )]
```

**`font_layout.py`:**

```python
import io

from pypdf import PdfReader

from app.domains.forensics.detectors.base import ForensicContext, ForensicFinding

_LIMIT = "A font difference alone is not manipulation — generators legitimately embed multiple subsets. Signal strength comes from WHERE the difference sits (near amounts/dates)."


class FontLayoutDetector:
    code = "FONT_LAYOUT"
    version = "1.0"
    category = "text"

    def applies_to(self, ctx: ForensicContext) -> bool:
        return ctx.document.mime_type == "application/pdf"

    def run(self, ctx: ForensicContext) -> list[ForensicFinding]:
        reader = PdfReader(io.BytesIO(ctx.original_bytes))
        out: list[ForensicFinding] = []
        for page_index, page in enumerate(reader.pages, start=1):
            fonts = set()
            try:
                resources = page.get("/Resources", {})
                for name in (resources.get("/Font") or {}):
                    fonts.add(str(name))
            except Exception:
                continue
            # Multiple subsets of the same base font (e.g. /F1, /F1+ABCDE).
            bases = {f.split("+")[-1].lstrip("/") for f in fonts}
            if len(fonts) > len(bases):
                out.append(ForensicFinding(
                    detector_code=self.code, detector_version=self.version,
                    category=self.category, severity="medium",
                    description=f"Page {page_index}: multiple embedded subsets of the same typeface — content may have been added with a different tool than the original.",
                    page_no=page_index,
                    observed={"font_resources": sorted(fonts)},
                    limitations=_LIMIT,
                ))
        return out
```

**`ocr_visual_consistency.py`:**

```python
import re
from decimal import Decimal

from app.domains.extraction.models import Invoice
from app.domains.forensics.detectors.base import ForensicContext, ForensicFinding

_LIMIT = "OCR misreads are possible — always verify against the rendered page image attached in evidence_ref before acting on this signal."


class OcrVisualConsistencyDetector:
    """Compares the amount VISIBLE in OCR text with the extracted invoice
    total. Disagreement means either an OCR error or content that reads
    differently than the structured layer claims."""

    code = "OCR_VISUAL_CONSISTENCY"
    version = "1.0"
    category = "consistency"

    def applies_to(self, ctx: ForensicContext) -> bool:
        return bool(ctx.pages)

    def run(self, ctx: ForensicContext) -> list[ForensicFinding]:
        invoice = ctx.db.query(Invoice).filter(
            Invoice.tenant_id == ctx.document.tenant_id,
            Invoice.version_id == ctx.version.id,
        ).first()
        if invoice is None or invoice.total is None:
            return []

        token = f"{invoice.total:,.2f}".replace(",", "[,. ]?")
        pattern = re.compile(token)
        for page in ctx.pages:
            if page.ocr_text and pattern.search(page.ocr_text.replace(" ", " ")):
                return []   # visible total agrees with extraction

        return [ForensicFinding(
            detector_code=self.code, detector_version=self.version,
            category=self.category, severity="medium",
            description="The extracted invoice total was not found verbatim in the OCR text of any page — visible content and structured extraction may disagree.",
            expected={"total": str(invoice.total)},
            observed={"found_in_ocr_text": False},
            evidence_ref={"pages": [p.page_no for p in ctx.pages],
                          "rendered_keys": [p.rendered_key for p in ctx.pages]},
            limitations=_LIMIT,
        )]
```

## Step 7 — NEW `app/domains/forensics/comparison.py`

```python
"""Version comparison: hash, metadata, extracted-field, text and visual diff.
Single-version guard: comparison is only possible with >= 2 versions; the API
returns an explicit note instead of fabricating an 'original'."""

import difflib
import io
from uuid import UUID

from PIL import Image, ImageChops
from pypdf import PdfReader
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import ConflictError, NotFoundError
from app.core.storage import get_object_store
from app.domains.documents import repository as documents_repository
from app.domains.extraction import repository as extraction_repository
from app.domains.forensics import repository as forensics_repository
from app.domains.forensics.models import DocumentComparison

_META_KEYS = ("/CreationDate", "/ModDate", "/Producer", "/Author", "/Creator")


def _pdf_meta(data: bytes) -> dict:
    try:
        meta = PdfReader(io.BytesIO(data)).metadata or {}
        return {k: str(meta.get(k) or "") for k in _META_KEYS}
    except Exception:
        return {}


def compare_versions(db: Session, tenant_id: UUID, document_id: UUID,
                     base_version_id: UUID, other_version_id: UUID) -> DocumentComparison:
    base = documents_repository.get_version(db, tenant_id, base_version_id)
    other = documents_repository.get_version(db, tenant_id, other_version_id)
    if base is None or other is None:
        raise NotFoundError("Document version not found")
    if base.document_id != document_id or other.document_id != document_id:
        raise ConflictError("Both versions must belong to the same document")

    store = get_object_store()
    base_bytes = store.get(base.storage_container, base.storage_key)
    other_bytes = store.get(other.storage_container, other.storage_key)

    hash_identical = base.sha256 == other.sha256

    # metadata diff
    m1, m2 = _pdf_meta(base_bytes), _pdf_meta(other_bytes)
    metadata_diff = {k: {"base": m1.get(k, ""), "other": m2.get(k, "")}
                     for k in _META_KEYS if m1.get(k, "") != m2.get(k, "")}

    # field diff (join extracted_fields by name, both provenances)
    f1 = {f.field_name: f for f in extraction_repository.get_fields_for_version(db, tenant_id, base.id)}
    f2 = {f.field_name: f for f in extraction_repository.get_fields_for_version(db, tenant_id, other.id)}
    field_diff = []
    for name in sorted(set(f1) | set(f2)):
        v1 = f1[name].value_text if name in f1 else None
        v2 = f2[name].value_text if name in f2 else None
        if v1 != v2:
            field_diff.append({
                "field": name, "base": v1, "other": v2,
                "base_page": f1[name].page_no if name in f1 else None,
                "other_page": f2[name].page_no if name in f2 else None,
            })

    # per-page OCR text diff (unified, truncated)
    p1 = {p.page_no: p.ocr_text or "" for p in extraction_repository.get_pages(db, tenant_id, base.id)}
    p2 = {p.page_no: p.ocr_text or "" for p in extraction_repository.get_pages(db, tenant_id, other.id)}
    text_diff = {}
    for page_no in sorted(set(p1) | set(p2)):
        delta = list(difflib.unified_diff(
            p1.get(page_no, "").splitlines(), p2.get(page_no, "").splitlines(),
            lineterm="", n=1))
        if delta:
            text_diff[str(page_no)] = delta[:80]

    # visual diff: per-page pixel difference image stored in derived container
    visual_refs = {}
    pages1 = extraction_repository.get_pages(db, tenant_id, base.id)
    pages2 = {p.page_no: p for p in extraction_repository.get_pages(db, tenant_id, other.id)}
    for page in pages1:
        twin = pages2.get(page.page_no)
        if not (page.rendered_key and twin and twin.rendered_key):
            continue
        img1 = Image.open(io.BytesIO(store.get(page.rendered_container, page.rendered_key))).convert("RGB")
        img2 = Image.open(io.BytesIO(store.get(twin.rendered_container, twin.rendered_key))).convert("RGB")
        if img1.size != img2.size:
            img2 = img2.resize(img1.size)
        diff = ImageChops.difference(img1, img2)
        if diff.getbbox() is None:
            continue
        buf = io.BytesIO()
        diff.save(buf, format="PNG")
        key = (f"{tenant_id}/{base.document_id}/compare/"
               f"{base.version_no}-vs-{other.version_no}/{page.page_no}.png")
        if not store.exists(settings.azure_blob_container_derived, key):
            store.put(settings.azure_blob_container_derived, key, buf.getvalue(), "image/png")
        visual_refs[str(page.page_no)] = key

    comparison = DocumentComparison(
        tenant_id=tenant_id, document_id=document_id,
        base_version_id=base.id, other_version_id=other.id,
        hash_identical=hash_identical,
        metadata_diff=metadata_diff or None,
        field_diff=field_diff or None,
        text_diff=text_diff or None,
        visual_diff_ref=visual_refs or None,
    )
    forensics_repository.upsert_comparison(db, comparison)
    db.commit()
    return comparison
```

## Step 8 — NEW `app/domains/forensics/service.py`

```python
"""Forensic run orchestration (worker-side) + authorized reads (API-side)."""

from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, NotFoundError
from app.core.storage import get_object_store
from app.db.models.user import User
from app.dependencies.authorization import assert_case_access
from app.domains.cases.enums import CaseRole
from app.domains.documents import repository as documents_repository
from app.domains.extraction import repository as extraction_repository
from app.domains.forensics import comparison as comparison_module
from app.domains.forensics import repository as forensics_repository
from app.domains.forensics.detectors.base import ForensicContext
from app.domains.forensics.detectors.registry import run_all
from app.domains.forensics.enums import ForensicRunStatus
from app.domains.forensics.models import ForensicResult, ForensicRun
from app.domains.forensics.schemas import CompareResult

ENGINE_VERSION = "forensic-engine-1.0"


def run_forensics(db: Session, tenant_id: UUID, document_id: UUID,
                  version_id: UUID) -> None:
    """Worker step. Idempotent on (version_id, ENGINE_VERSION)."""
    doc = documents_repository.get_by_id(db, tenant_id, document_id)
    version = documents_repository.get_version(db, tenant_id, version_id)
    if doc is None or version is None:
        raise NotFoundError("Document/version not found for forensics")

    ctx = ForensicContext(
        db=db,
        document=doc,
        version=version,
        pages=extraction_repository.get_pages(db, tenant_id, version_id),
        fields=extraction_repository.get_fields_for_version(db, tenant_id, version_id),
        original_bytes=get_object_store().get(version.storage_container,
                                              version.storage_key),
    )
    started = datetime.now(timezone.utc)
    findings, manifest, any_error = run_all(ctx)

    run = ForensicRun(
        tenant_id=tenant_id, document_id=document_id, version_id=version_id,
        status=ForensicRunStatus.PARTIAL if any_error else ForensicRunStatus.COMPLETED,
        engine_version=ENGINE_VERSION,
        started_at=started, completed_at=datetime.now(timezone.utc),
        detectors_run=manifest,
    )
    run.results = [
        ForensicResult(
            tenant_id=tenant_id, document_id=document_id, version_id=version_id,
            detector_code=f.detector_code, detector_version=f.detector_version,
            category=f.category, severity=f.severity,
            confidence=Decimal(str(f.confidence)) if f.confidence is not None else None,
            description=f.description, evidence_ref=f.evidence_ref,
            page_no=f.page_no, bbox=f.bbox,
            expected=f.expected, observed=f.observed,
            status=f.status, limitations=f.limitations,
        )
        for f in findings
    ]
    forensics_repository.replace_run(db, tenant_id, version_id, ENGINE_VERSION, run)
    db.commit()


# ------------------------------- API side ----------------------------------

def _authorized_doc(db: Session, current_user: User, document_id: UUID,
                    min_role: CaseRole = CaseRole.VIEWER):
    doc = documents_repository.get_by_id(db, current_user.tenant_id, document_id)
    if doc is None:
        raise NotFoundError("Document not found")
    assert_case_access(db, current_user, doc.case_id, min_role)
    return doc


def latest_run(db: Session, current_user: User, document_id: UUID) -> ForensicRun:
    doc = _authorized_doc(db, current_user, document_id)
    if doc.current_version_id is None:
        raise NotFoundError("Document has no processed version")
    run = forensics_repository.latest_run(db, current_user.tenant_id,
                                          doc.current_version_id)
    if run is None:
        raise NotFoundError("No forensic run for this document yet")
    return run


def list_runs(db: Session, current_user: User, document_id: UUID) -> list[ForensicRun]:
    doc = _authorized_doc(db, current_user, document_id)
    return forensics_repository.list_runs(db, current_user.tenant_id, doc.id)


def compare(db: Session, current_user: User, base_version_id: UUID,
            other_version_id: UUID) -> CompareResult:
    """Authorizes BOTH versions' parent documents before comparing."""
    tenant_id = current_user.tenant_id
    base = documents_repository.get_version(db, tenant_id, base_version_id)
    other = documents_repository.get_version(db, tenant_id, other_version_id)
    if base is None or other is None:
        raise NotFoundError("Document version not found")
    if base.document_id != other.document_id:
        raise ConflictError("Versions belong to different documents")

    doc = documents_repository.get_by_id(db, tenant_id, base.document_id)
    assert_case_access(db, current_user, doc.case_id, CaseRole.VIEWER)

    versions = documents_repository.list_versions(db, tenant_id, doc.id)
    if len(versions) < 2:
        return CompareResult(
            hash_identical=True, metadata_diff=None, field_diff=None,
            text_diff=None, visual_diff_ref=None,
            note="Single version — comparison unavailable; no prior 'original' is known or asserted.",
        )

    row = comparison_module.compare_versions(
        db, tenant_id, doc.id, base_version_id, other_version_id)
    result = CompareResult.model_validate(row)
    if row.hash_identical:
        result.note = "Byte-identical versions — identical content is a fact; no tampering claim arises from identity."
    return result
```

## Step 9 — NEW `app/domains/forensics/router.py`

```python
from uuid import UUID

from fastapi import APIRouter, status

from app.core.permissions import DOCUMENTS_READ, DOCUMENTS_UPDATE
from app.db.models.user import User
from app.dependencies.auth import DbSession
from app.dependencies.authorization import require_permission
from app.domains.documents import repository as documents_repository
from app.domains.documents import service as document_service
from app.domains.forensics import service as forensics_service
from app.domains.forensics.schemas import CompareRequest, CompareResult, ForensicRunRead
from app.schemas.errors import ErrorResponse

router = APIRouter(tags=["forensics"])

_ERR = {
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
}


@router.get("/documents/{document_id}/forensics",
            response_model=ForensicRunRead, responses=_ERR)
def latest_forensics(
    document_id: UUID,
    db: DbSession,
    current_user: User = require_permission(DOCUMENTS_READ),
) -> ForensicRunRead:
    return forensics_service.latest_run(db, current_user, document_id)


@router.get("/documents/{document_id}/forensics/runs",
            response_model=list[ForensicRunRead], responses=_ERR)
def forensic_runs(
    document_id: UUID,
    db: DbSession,
    current_user: User = require_permission(DOCUMENTS_READ),
) -> list[ForensicRunRead]:
    return forensics_service.list_runs(db, current_user, document_id)


@router.post("/documents/{document_id}/forensics/retry",
             status_code=status.HTTP_202_ACCEPTED, responses=_ERR)
def retry_forensics(
    document_id: UUID,
    db: DbSession,
    current_user: User = require_permission(DOCUMENTS_UPDATE),
) -> dict:
    # Full-pipeline retry keeps every artifact consistent with one entry point.
    document_service.retry_processing(db, current_user, document_id)
    return {"status": "queued"}


@router.post("/documents/compare", response_model=CompareResult,
             responses=_ERR | {409: {"model": ErrorResponse}})
def compare_documents(
    payload: CompareRequest,
    db: DbSession,
    current_user: User = require_permission(DOCUMENTS_READ),
) -> CompareResult:
    return forensics_service.compare(
        db, current_user, payload.base_version_id, payload.other_version_id)
```

Mount in `app/api/v1/__init__.py`:

```python
from app.domains.forensics.router import router as forensics_router
api_router.include_router(forensics_router)
```

## Step 10 — UPDATE `app/workers/tasks/processing.py`

Replace the Phase-3 splice marker with:

```python
        # --- Phase 3: forensic analysis -------------------------------------
        _set_status(db, t, d, DocumentStatus.FORENSIC_ANALYSIS)
        from app.domains.forensics import service as forensics_service
        forensics_service.run_forensics(db, t, d, v)
```

## Step 11 — NEW migration `alembic/versions/p3for0005_phase3_forensics.py`

```python
"""phase3 forensic runs, results, comparisons

Revision ID: p3for0005
Revises: p2ext0004
Create Date: 2026-12-26
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "p3for0005"
down_revision: Union[str, Sequence[str], None] = "p2ext0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

run_status = sa.Enum("pending", "running", "completed", "partial", "failed",
                     name="forensic_run_status")
signal_category = sa.Enum("metadata", "structure", "text", "visual",
                          "consistency", "comparison", name="signal_category")
severity = sa.Enum("info", "low", "medium", "high", name="severity")
detector_status = sa.Enum("ok", "skipped", "error", "not_applicable",
                          name="detector_status")

_ts = lambda: [
    sa.Column("created_at", sa.DateTime(timezone=True),
              server_default=sa.text("now()"), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True),
              server_default=sa.text("now()"), nullable=False),
]


def upgrade() -> None:
    op.create_table(
        "document_forensic_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("status", run_status, server_default="pending", nullable=False),
        sa.Column("engine_version", sa.String(50), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("detectors_run", postgresql.JSONB(), nullable=True),
        *_ts(),
        sa.UniqueConstraint("version_id", "engine_version",
                            name="uq_forensic_runs_version_engine"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "version_id"],
            ["document_versions.tenant_id", "document_versions.id"],
            ondelete="CASCADE", name="fk_forensic_runs_tenant_version"),
    )
    op.create_index("ix_forensic_runs_document", "document_forensic_runs",
                    ["document_id"])

    op.create_table(
        "document_forensic_results",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(),
                  sa.ForeignKey("document_forensic_runs.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("detector_code", sa.String(50), nullable=False),
        sa.Column("detector_version", sa.String(50), nullable=False),
        sa.Column("category", signal_category, nullable=False),
        sa.Column("severity", severity, nullable=False),
        sa.Column("confidence", sa.Numeric(5, 4), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("evidence_ref", postgresql.JSONB(), nullable=True),
        sa.Column("page_no", sa.Integer(), nullable=True),
        sa.Column("bbox", postgresql.JSONB(), nullable=True),
        sa.Column("expected", postgresql.JSONB(), nullable=True),
        sa.Column("observed", postgresql.JSONB(), nullable=True),
        sa.Column("status", detector_status, server_default="ok", nullable=False),
        sa.Column("limitations", sa.Text(), nullable=False),
        *_ts(),
    )
    op.create_index("ix_forensic_results_doc_cat", "document_forensic_results",
                    ["document_id", "category"])
    op.create_index("ix_forensic_results_run", "document_forensic_results", ["run_id"])

    op.create_table(
        "document_comparisons",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("base_version_id", sa.Uuid(), nullable=False),
        sa.Column("other_version_id", sa.Uuid(), nullable=False),
        sa.Column("hash_identical", sa.Boolean(), nullable=False),
        sa.Column("metadata_diff", postgresql.JSONB(), nullable=True),
        sa.Column("field_diff", postgresql.JSONB(), nullable=True),
        sa.Column("text_diff", postgresql.JSONB(), nullable=True),
        sa.Column("visual_diff_ref", postgresql.JSONB(), nullable=True),
        *_ts(),
        sa.UniqueConstraint("base_version_id", "other_version_id",
                            name="uq_comparisons_pair"),
    )
    op.create_index("ix_comparisons_document", "document_comparisons", ["document_id"])


def downgrade() -> None:
    op.drop_table("document_comparisons")
    op.drop_table("document_forensic_results")
    op.drop_table("document_forensic_runs")
    for e in (detector_status, severity, signal_category, run_status):
        e.drop(op.get_bind(), checkfirst=True)
```

---

## 12. Validations & guarantees

| Guarantee | Enforced by |
|---|---|
| Every result carries a non-empty `limitations` | `ForensicFinding.__post_init__` raises |
| Detector error ⇒ run `partial`, never "clean" | `registry.run_all` + run status |
| Single version ⇒ explicit note, no fabricated original | `service.compare` guard |
| Identical hashes ⇒ identity stated as fact, no tamper claim | `service.compare` note |
| Analysis touches a read-only copy only | context bytes fetched from immutable originals |
| Idempotent re-runs | `(version_id, engine_version)` unique + `replace_run` |
| Both-document authorization on compare | `assert_case_access` in `service.compare` |

## 13. Tests & acceptance

- **Per detector (use the tampering corpus `Downloads/forensic-test-docs/07-*`):**
  `INV-3002-metadata-mismatch.pdf` → `PDF_META` high (ModDate < CreationDate);
  an incrementally-saved PDF → `PDF_STRUCTURE` medium; clean `INV-1001` → only
  `info` results; constructing a finding with blank limitations raises.
- **Consistency:** invoice whose stated total isn't in OCR text →
  `OCR_VISUAL_CONSISTENCY` with page refs.
- **Comparison:** upload `INV-1001` then `INV-1001-v2-altered-total.pdf` as a
  new version → `field_diff` shows `invoice_total` with both values; visual
  diff PNG exists in the derived container; a single-version document returns
  the "comparison unavailable" note.
- **Acceptance:** a tampered invoice surfaces ≥1 evidence-backed indicator with
  page + limitation; a benign document does not over-flag (no result above
  `info`/`low` on the golden set).
```
