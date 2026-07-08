# User editor — operator guide

Single-user lookup, attribute edit, on-prem proxy heal, rename, Entra cloud check, and Exchange Online onmicrosoft alias fix. Sidebar tab: **User editor**.

**Why the onmicrosoft alias matters at MVSU:** downstream services (e.g. **Canvas**) key on the `@mvsu.onmicrosoft.com` alias spelling. A stale alias after a rename is a real login problem — it must be fixed in **Exchange Online**, not via LDAP.

## Prerequisites

| Item | Where |
|------|--------|
| AD bind credentials | `.env` — `AD_BIND_USER`, `AD_BIND_PASSWORD` |
| Graph (cloud check) | `.env` — `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` + `User.Read.All`, `Directory.Read.All` |
| EXO alias fix (unattended) | `config.yaml` → `user_editor.exo` + certificate on MVSU-AZURE — see [DEPLOYMENT.md](DEPLOYMENT.md#exchange-online-app-only-certificate-auth) |
| Deleted-object purge | `user_editor.allow_deleted_object_removal: true` + `User.ReadWrite.All` + typed PURGE in UI |

## Find user

Search by student ID (`extensionAttribute3`), SAM, mail/UPN, display name, or proxy address.

**Limitation:** search is **on-prem LDAP only**. Cloud-only or AD-deleted accounts (still in Entra) appear in batch cloud scans but **not** in Find user. Example: `Wynn, A'Tasha` — exists in Entra, AD object deleted.

Apostrophes in names work when the account exists in AD (e.g. `alyssa.smith@mvsu.edu`).

## Workflows

### Edit attributes

Load user → change fields → **Dry-run save** → **Apply changes**. Allowed fields are in `config.yaml` → `user_editor.editable_attributes`. Audit: `run_type: user_edit`.

### On-prem proxy heal

Checks **on-prem** `proxyAddresses` against expected `SMTP:{mail}` (+ `smtp:{upn}` when UPN ≠ mail).

- Does **not** require `smtp:...@mvsu.onmicrosoft.com` on-prem — MOERA is cloud-owned; Entra discards on-prem `*.onmicrosoft.com` values.
- Preserves `x500:`, `sip:`, and other Exchange system entries.
- Optional: keep stale `smtp:` aliases (checkbox) for mail continuity.

Audit: `run_type: user_heal`. Optional delta sync after live heal.

### Rename account

Updates identity attributes, heals on-prem proxies, renames CN. Derives SAM/UPN/mail from `names.py`. Audit: `run_type: user_rename`.

### Cloud check (Entra ID)

Read-only Graph comparison plus optional **Exchange Online mailbox verification** (when EXO WinRM is configured). EXO is authoritative for routing; Graph `proxyAddresses` may lag after a fix.

**Check cloud** button in the detail card. No audit job (read-only).

### Fix cloud alias (Exchange Online)

For stale `@mvsu.onmicrosoft.com` aliases only (rename misspellings, Canvas routing).

1. **Check cloud** — confirms drift on the cloud side.
2. **Dry-run cloud fix** — shows add/remove plan and PowerShell script.
3. **Fix cloud alias** — runs via WinRM on MVSU-AZURE when `user_editor.exo.execution: winrm`.

Uses `IsExchangeCloudManaged` → `Set-Mailbox -EmailAddresses` → hand authority back to on-prem in a `finally` block.

Audit: `run_type: user_cloud_fix`.

**Verified live (2026-07-08):** A'Kayla Smith — dry-run job `f896d280`, live fix `df5a26dc` / `eba5fd64` — plan `+ smtp:alyssa.smith@mvsu.onmicrosoft.com`, `− smtp:alyssa.smtih@mvsu.onmicrosoft.com`, status `FIXED` via WinRM.

### Purge deleted Entra object

When cloud check finds a deleted object holding a conflicting address. Gated by `allow_deleted_object_removal` and typed **PURGE** confirmation. Audit: `run_type: deleted_object_removal`.

## API

```
GET  /api/ad/users/search?q=...
GET  /api/ad/users/detail?dn=...
PUT  /api/ad/users/edit
POST /api/ad/users/heal-proxies
POST /api/ad/users/rename
POST /api/ad/users/cloud-check
POST /api/ad/users/fix-cloud-alias
POST /api/ad/users/remove-deleted-object
```

## Config (`config.yaml`)

```yaml
user_editor:
  enabled: true
  onmicrosoft_domain: mvsu.onmicrosoft.com
  allow_rename: true
  allow_proxy_heal: true
  cloud_check_enabled: true
  allow_deleted_object_removal: false
  exo:
    enabled: true
    execution: winrm          # manual | winrm | local
    winrm_host: MVSU-AZURE.mvsu.edu
    app_id: "<app-registration-client-id>"
    certificate_thumbprint: "<cert-thumbprint-on-MVSU-AZURE>"
    organization: mvsu.onmicrosoft.com
```

## Hybrid address ownership (quick reference)

| Address | Owner | Fix via |
|---------|-------|---------|
| `SMTP:user@mvsu.edu` | On-prem AD | User editor heal / rename → sync |
| `smtp:user@mvsu.onmicrosoft.com` (MOERA) | Exchange Online | Fix cloud alias |
| `x500:...` | Exchange internal | Leave alone (preserved on heal) |

## Related

- [FUTURE-CLOUD-ALIAS-AUDIT.md](FUTURE-CLOUD-ALIAS-AUDIT.md) — planned batch scan/remediation for ~383 stale aliases
- [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — common errors
- `app/transform/proxy.py`, `app/transform/exo_script.py` — core logic
