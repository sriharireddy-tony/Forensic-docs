# Implementation Status & Gap Report

**Reviewed:** 2026-12-26 · against `sriharireddy-tony/Python-RBAC@master` (commit `15671ed "Cases created"`)
**Verdict:** RBAC foundation solid. Cases + case membership are **implemented and better than the spec in places** (extra composite FKs). A focused punch list remains before Phase 1 ingestion work starts.

---

## 1. What is DONE (verified in code)

| Item | Where | Notes |
|---|---|---|
| Multi-tenant RBAC foundation | whole repo | users/roles/permissions/tenants + JWT + Argon2, DB-enforced isolation |
| `cases` table + model | `app/domains/cases/models.py`, migration `6e5c58a2714f` | Matches spec §1.1. **Stronger than spec:** composite FKs `(tenant_id, created_by)` and `(tenant_id, assigned_manager_id)` → `users(tenant_id, id)` |
| `case_members` table + model | `app/db/models/case_member.py`, migration `7201fd2ce6ad` | PK `(tenant_id, case_id, user_id)`; composite FKs for case, user **and added_by** |
| Case permission codes | `app/core/permissions.py` | `cases:create/read/update/delete/manage_members/access_all` all present |
| `Reviewer` system role | `app/core/permissions.py` | Added — but mapping needs correction (see P2) |
| `require_case_access(min_role)` | `app/dependencies/authorization.py` | Rank map viewer(1)<reviewer(2)<manager(3)<owner(4); `cases:access_all` override works |
| `require_any_permission(...)` | same | Bonus helper not in original spec — now documented in `00-conventions.md` |
| Case APIs: create / list / get / update | `app/domains/cases/{router,service,repository}.py` | Create: 409 on duplicate number, creator auto-OWNER, single commit ✓ |
| Router mounted | `app/main.py` | Works (see P9 for placement) |

## 2. Spec deviations ADOPTED (the code wins — docs updated to match)

1. **Actor columns get composite FKs.** `created_by`, `assigned_manager_id`, `added_by`, and all future actor columns (`uploaded_by`, `reviewer_id`, …) reference `users(tenant_id, id)` so a cross-tenant actor is impossible at the DB level. The original spec used plain FKs to `users.id`.
2. **`case_members` PK is `(tenant_id, case_id, user_id)`** (spec said `(case_id, user_id)`). Fine — keep it.
3. **Membership index is `(tenant_id, user_id)`** (`ix_case_members_tenant_user`) instead of `(user_id)`. Fine — keep it.
4. **`require_case_access` returns the raw dependency function** and is used as `Depends(require_case_access(CaseRole.X))` in routes. Fine — keep it (documented in `00-conventions.md §4`).

## 3. Punch list — gaps to close (in this order)

### Correctness / security

- [ ] **P1 — Add the tenant-permission gate to every case route.** Routes currently use only `get_current_user` / `require_case_access`. The two-gate model requires both. Per route:
  - `POST /cases` → `require_permission(CASES_CREATE)`
  - `GET /cases` → `require_permission(CASES_READ)`
  - `GET /cases/{id}` → `require_permission(CASES_READ)` **and** `Depends(require_case_access(VIEWER))`
  - `PATCH /cases/{id}` → `require_permission(CASES_UPDATE)` **and** `Depends(require_case_access(MANAGER))`
- [ ] **P2 — Fix `SYSTEM_ROLES` mapping.** Today: Manager has `cases:access_all` (every manager sees every case — breaks need-to-know) and Reviewer has create/update/delete/manage_members/access_all (that is a super-manager, not a reviewer). Target mapping is in `00-conventions.md §3.2`; only **Admin** keeps `cases:access_all`.
- [ ] **P3 — Make `GET /cases` member-scoped.** `list_by_tenant` returns every case in the tenant to any caller. Required: list only cases where the caller has a `case_members` row, unless they hold `cases:access_all`. Signatures in `phase-1 §4`.
- [ ] **P4 — Anti-enumeration choice in `require_case_access`.** Current order returns 404 (no such case) vs 403 (exists, not a member) — a non-member can probe which case IDs exist inside the tenant. Decision (documented): return **404 in both cases** for non-members. Keep 403 only for "member but insufficient case role".

### Missing Phase-1 pieces

- [ ] **P5 — Member management endpoints:** `GET/POST /cases/{id}/members`, `DELETE /cases/{id}/members/{user_id}` (spec in `phase-1 §6`). Guard: last OWNER cannot be removed.
- [ ] **P6 — `DELETE /cases/{id}`** (soft delete, OWNER + `cases:delete`), sets `deleted_at`.
- [ ] **P7 — `audit_events` table + repository.** Cases exist with no audit trail. Add the table (spec `phase-1 §1.5`) and write `case.created`, `case.updated`, `case.member_added`, `case.member_removed`, `case.deleted` from the service.
- [ ] **P8 — Pagination + status transitions.** `GET /cases` must return `Page[CaseRead]` with `skip/limit` (the repo-wide convention — `Page` already exists in `app/schemas/common.py`); add `status` to `CaseUpdate` with legal transitions (`phase-1 §8`).

### Consistency / hygiene

- [ ] **P9 — Mount the cases router inside `app/api/v1/__init__.py`** with the other routers instead of directly in `main.py` (works today, but keep one mounting point).
- [ ] **P10 — Deduplicate `CaseRole`.** It is defined in BOTH `app/domains/cases/models.py` and `app/db/models/case_member.py` (two Python enums → two places to drift; they also both define `_enum()`). Keep ONE definition in `app/domains/cases/enums.py` (new file, per `00-conventions.md §9`) and import it everywhere.
- [ ] **P11 — Bug: `from sqlite3 import IntegrityError`** in `cases/service.py`. That exception is never raised by SQLAlchemy/psycopg, so the 409 fallback is dead code. Use `from sqlalchemy.exc import IntegrityError`.
- [ ] **P12 — Dead/debug code in `cases/service.py`:** the `manager_statement` built in `create_case` is **never executed** (assigned-manager validation silently skipped — the composite FK backstops it with a raw 500 instead of a clean 400); remove the `print()`/`inspect` debug lines; remove duplicate imports in `authorization.py` (`Callable` twice, `User` twice).
- [ ] **P13 — Align cases code with repo conventions** (decision recorded in `00-conventions.md §1`): schemas `CaseResponse` → `CaseRead` (`*Read` is the convention everywhere else); `CasesRepository`/`CaseService` classes → module-level functions like the other 5 repositories / 4 services; `page` query param → `skip`.
- [ ] **P14 — Schema nits:** `CaseCreate.title` max_length **100** vs model `String(255)` (make both 255); `CaseRead` should include `created_at`/`updated_at`; strip + reject blank `case_number`.

### Deferred (not bugs, note for later)

- `access_token_expire_minutes = 6000` and refresh 5 days are dev values — restore 15 min / 30 d before any shared deployment (Phase 8 hardening).
- No forensic settings/deps yet (storage, Celery, OCR…) — that is correct; they arrive with `00-conventions.md §2/§5` when ingestion starts.

## 4. Suggested implementation order

```
P11 → P12 → P10 → P13   (hygiene: ~1 sitting, no behavior change)
P1  → P2  → P3  → P4    (security: the two-gate model done right)
P8  → P5  → P6  → P7    (complete the case workflow + audit)
→ then phase-1 §§ documents/ingestion (the rest of Phase 1)
```
