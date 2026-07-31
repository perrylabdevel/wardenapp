# Manual AD user creation (Users workspace)

> **Implemented** (phases 1–4). Operator guide: **Users → Create user** at bottom of tab. This file is the original design spec.

**Status:** implemented (phases 1–4)  
**Related:** [USER-EDITOR.md](../USER-EDITOR.md) (rename to **Users** tab), `app/services/import_service.py` (batch roster create), `app/ad/client.py`

## Problem

Operators sometimes need a **single AD account** outside the source CSV import flow — guest student, one-off staff, test account, or re-create after a bad delete. Today creation only happens via **Import** (batch) or manually in ADUC.

The **Users** workspace already covers edit/heal/rename/cloud for existing accounts. Adding **Create user** there keeps one mental model: find → inspect → fix, or create → license → sync.

## Goals

1. **Guided create form** in the Users tab (student vs staff preset).
2. **Same business rules** as source import (password formula, `c=US`, `msNPAllowDialin`, OU, extension attributes).
3. **Preview → live create** with audit job (`run_type: user_create`).
4. Optional **AD sync + M365 license** in the same flow as import.
5. **Collision checks** before create (ID, mail, SAM) using existing reconcile lookups.

## Non-goals (v1)

- Bulk non-source CSV upload (stay on Import).
- Creating cloud-only Entra users without AD (hybrid tenant assumes on-prem anchor).
- Automatic Canvas provisioning beyond license + alias correctness.

---

## Proposed UX (Users tab)

```
[ Find user ]     [ + Create user ]

Create user (panel)
  User type: ( ) Student  ( ) Staff
  Given name / Surname / Student ID / UCID (optional)
  Mail: (auto) firstname.lastname@mvsu.edu  [ ] Use school email from field
  Target OU: [readonly from config]
  [ Preview create ]  [ Create in AD ]
  □ Run AD sync after create
  □ Assign M365 license (Office A1 …)
```

Preview shows planned SAM, UPN, mail, OU, flags — same columns as import preview.

After live create, auto-load the new user in the detail panel (heal proxies if needed, cloud check, license status).

## Backend

### API

```
POST /api/ad/users/plan-create   → { user_type, given_name, surname, student_id, ucid?, mail_override? }
POST /api/ad/users/create        → { planned_row, dry_run, run_adsync?, assign_license? }
```

Reuse `plan_user_reconcile`-style collision logic with a synthetic `SourceRow`, or a slim `plan_manual_create()` in `app/transform/`.

### Service (`UserEditorService` or `UserCreateService`)

1. Validate fields + resolve OU/domain from `config.yaml`.
2. `build_password(student_id, given, surname)` server-side.
3. `ADClient.create_user()` — same path as import.
4. Optional `ImportService.run_adsync()` + `assign_licenses_for_job()` for one row.

### Safety

- Dry-run default on first click.
- Live create requires confirm dialog.
- Never accept password from client.
- Audit every create with full planned attributes (password excluded from JSON).

## Phases

| Phase | Deliverable |
|-------|-------------|
| **1** | Plan-create API + form preview (no live write) |
| **2** | Live create + audit job + reload user in UI |
| **3** | Post-create sync + license + cloud check shortcut |
| **4** | “Create from template” (copy fields from selected similar user) |

## Open questions

1. Should staff use a different ID field label (employee ID vs student ID)?
2. Allow create into non-default OU override per operation?
3. After create, auto-run on-prem proxy heal or rely on import defaults only?

## References

- `app/ad/client.py` — `create_user()`
- `app/transform/names.py` — SAM/mail/password rules
- `app/services/import_service.py` — `execute_import`, licensing hook
- `config.yaml` — `ous`, `licensing`, `defaults`
