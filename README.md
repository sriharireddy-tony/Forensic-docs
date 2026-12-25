# Forensic Document Intelligence Platform — Build Docs

Code-ready, phase-wise **copy-paste implementation guides** for extending the
**Python-RBAC** FastAPI app (`sriharireddy-tony/Python-RBAC`) into a forensic
document intelligence platform.

Read **`IMPLEMENTATION-STATUS.md` first** (what the code already has, the P1–P14
punch list), then **`00-conventions.md`** (the locked conventions every phase
reuses), then work through the phase files in order. The workflow diagrams
(`Downloads/forensic-dip-workflow-diagrams.html`) are the **primary architecture
source** — every phase doc follows them.

## Current status (2026-12-26)

| Area | Status |
|---|---|
| RBAC foundation (tenants/users/roles/permissions/JWT) | ✅ implemented |
| `cases` + `case_members` + `require_case_access` | ✅ implemented (finish-up list: P1–P14) |
| Audit events | ⬜ next (phase-1 Part B) |
| Documents & ingestion | ⬜ next (phase-1 Part C) |
| OCR/extraction → reports (Phases 2–8) | ⬜ code-complete guides ready, not implemented |

## Locked decisions

| Area | Decision |
|---|---|
| Roles | `Admin / Manager / Reviewer / Viewer` — implemented; mapping correction pending (P2): `cases:access_all` is Admin-only |
| Case access | Explicit membership + `cases:access_all` override — implemented; non-member responses harden to 404 (P4) |
| Layering | Module-function repositories/services, `*Read` schemas, `Page[T]` + `skip/limit` — per the existing codebase (`00-conventions §1`) |
| Actor columns | Composite FK `(tenant_id, actor) → users(tenant_id, id)` — adopted from the cases implementation |
| Object storage | **Azure Blob** (originals immutable, `overwrite=False`) |
| Celery broker | **Redis** (dev fallback: `CELERY_TASK_ALWAYS_EAGER=true`) |
| OCR | Provider interface, default **local Tesseract** |
| LLM + embeddings | **Self-hosted only** — document text never leaves the network |
| Vector DB | Pinecone (namespace = tenant; Postgres stays the source of truth) |
| Frontend | Prototype exists (`Downloads/sentinel-forensic-platform`); real client wired later |

## Files

| File | Phase | Status |
|---|---|---|
| `IMPLEMENTATION-STATUS.md` | Code review vs spec · punch list P1–P14 | ✅ current |
| `00-conventions.md` | Foundation (shared) | ✅ updated to match code |
| `phase-1-cases-and-ingestion.md` | 1 — cases finish-up, audit, documents & ingestion | ✅ code-complete |
| `phase-2-ocr-and-extraction.md` | 2 — Celery, OCR/LLM providers, extraction domain | ✅ code-complete |
| `phase-3-document-forensics.md` | 3 — detector framework + 5 detectors + version compare | ✅ code-complete |
| `phase-4-financial-and-crossdoc.md` | 4 — 9 rules + risk engine + findings | ✅ code-complete |
| `phase-5-human-review.md` | 5 — review workflow (append-only trail) | ✅ code-complete |
| `phase-6-rag-pinecone.md` | 6 — chunks, embeddings, Pinecone, grounded answers | ✅ code-complete |
| `phase-7-copilot-and-agent.md` | 7 — copilot + bounded read-only agent | ✅ code-complete |
| `phase-8-reporting-and-hardening.md` | 8 — reports + production hardening checklist | ✅ code-complete |

Every phase doc contains: target folder structure → full source for every file
(enums, models, schemas, repositories, services, routers, providers, workers) →
complete Alembic migrations → validations table → tests & acceptance.

**Migration chain (continuous):** `7201fd2ce6ad` (your last) → `a1p1audit0001`
→ `d0p1docs0002` → `5eedp1perm0003` → `p2ext0004` → `p3for0005` → `p4an0006` →
`p4perm0007` → `p5rev0008` → `p5perm0009` → `p6chunks0010` → `p6perm0011` →
`p7agent0012` → `p7perm0013` → `p8rep0014` → `p8perm0015`.

## Ground rules (all phases)

- `tenant_id` always comes from the JWT, **never** the request body.
- Every new tenant-scoped table carries `tenant_id` + composite `UNIQUE(tenant_id, id)`.
- Child tables reference parents with **composite foreign keys** `(tenant_id, parent_id)`.
- Every actor column gets a composite FK to `users(tenant_id, id)`.
- Both auth gates on every case-scoped route; non-member → **404** (anti-enumeration).
- Services own the `commit()`; repositories only query/stage. Enqueue **after** commit.
- Services raise domain errors (`NotFoundError`, `ConflictError`, …), never `HTTPException`.
- Soft delete (`deleted_at`) for anything that needs history; versions, audit and reviews are append-only.
- No destructive migrations. Additive and backward-compatible; seeds idempotent.
- Original evidence is immutable: hash on ingest, store read-only, analyze copies.
- Forensic results are indicators with required `limitations` — never verdicts.
- The LLM never authorizes, never invents evidence or citations, never declares fraud.

## Changelog

- **2026-12-26 (c)** — Phases 2–8 completely rewritten as copy-paste
  implementation guides (same style as phase-1): folder structures + full
  source for every file, plus 12 further Alembic migrations continuing the
  chain to `p8perm0015`. Architecture verified against
  `forensic-dip-workflow-diagrams.html` (plates 05–11).
- **2026-12-26 (b)** — Verified all docs against the workflow diagrams. Rewrote
  `phase-1` as the first complete copy-paste guide (22 build steps, 3 migrations,
  corrected SYSTEM_ROLES, 404 anti-enumeration, Azure storage, ingestion).
- **2026-12-26** — Reviewed actual repo (`@15671ed`). Added
  `IMPLEMENTATION-STATUS.md` (P1–P14). Rewrote `00-conventions.md` to match the
  real codebase and adopted the actor-column composite-FK rule.
- **2026-10-12** — Initial 8-phase specification + Phase 0 assessment.
