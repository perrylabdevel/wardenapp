# Test environment — isolated AD forest and cloud tenant

> Deploy the sign-in release from **`release/entra-signin`** when testing OIDC
> and RBAC. Tier 2 (OIDC against production Entra) is safe without a sandbox
> tenant — see below.

How to build somewhere to exercise Warden without risking production Active
Directory, the production tenant, or real student data.

Two things are worth separating before you spend money:

- **Cloud identity (Entra sign-in)** can be tested against the *production*
  tenant safely. An app registration plus three app roles is additive metadata —
  it modifies no user, no mailbox, no licence.
- **Cloud directory writes** — soft-delete, restore, licence assignment, EXO
  alias repair — are what actually need a sandbox tenant. Those are the
  destructive Graph paths.

So the expensive tier is only about the second. The on-prem forest is cheap and
retires most of the risk; build that first.

| Tier | Effort | Covers |
|------|--------|--------|
| 1. Test AD forest | Days | Import, reconcile, dedup, SAM collisions, live create, user editor, AD audit, compare, move/disable remediation, name lookup |
| 2. OIDC against production Entra | Hours | Sign-in, app roles, RBAC, session handling, audit attribution |
| 3. Sandbox tenant + Entra Connect | Weeks | Cloud audit, soft-delete/restore, licence assignment, EXO alias fix, staged create → sync → licence |

---

## Tier 1 — the test forest

### Three rules that matter more than the rest

1. **A separate forest, not a child domain, with no trust to production.** A
   trust or a shared forest means one wrong base DN can reach real objects.
   Isolation is the entire point.
2. **A domain name deliberately unlike production.** Use `wardenlab.local`, not
   `test.mvsu.edu`. If someone pastes a production config into the test install,
   you want it to fail loudly rather than quietly write to `mvsu.edu`.
3. **Never restore a production backup into it.** Seed synthetic data instead
   (below). A restored copy of production *is* production data — same PII, same
   handling obligations, same breach reporting.

### Build

One domain controller is enough. On a fresh Windows Server VM:

```powershell
Install-WindowsFeature AD-Domain-Services -IncludeManagementTools
Install-ADDSForest -DomainName 'wardenlab.local' -DomainNetbiosName 'WARDENLAB' `
    -InstallDns -Force
```

Warden needs LDAPS (port 636) to set `unicodePwd`, so the DC needs a certificate
with Server Authentication EKU. For a lab, an AD CS enterprise root issues one
automatically:

```powershell
Install-WindowsFeature AD-Certificate -IncludeManagementTools
Install-AdcsCertificationAuthority -CAType EnterpriseRootCA -Force
```

Verify LDAPS answers before pointing Warden at it — this is the single most
common lab blocker:

```powershell
Test-NetConnection wardenlab-dc1.wardenlab.local -Port 636
```

### Schema note

Production lacks `usageLocation` in its schema, which is why the app writes
`c=US` instead. A fresh forest lacks it too, so the behaviour matches naturally.
Confirm rather than assume:

```powershell
Get-ADObject -SearchBase (Get-ADRootDSE).schemaNamingContext `
    -Filter "name -eq 'usageLocation'"
```

Empty result means you match production. If you later install Entra Connect
(Tier 3) it may extend the schema — re-check afterwards, because that changes
which code path runs.

### OU structure

Mirror the shape `config.yaml` expects, not production's full tree:

```powershell
$base = 'DC=wardenlab,DC=local'
New-ADOrganizationalUnit -Name 'Students'  -Path $base
New-ADOrganizationalUnit -Name 'Employees' -Path $base
New-ADOrganizationalUnit -Name 'process'   -Path "OU=Students,$base"
New-ADOrganizationalUnit -Name 'process'   -Path "OU=Employees,$base"
New-ADOrganizationalUnit -Name 'DISABLED'  -Path $base
```

Giving them different names from production (`Students` vs `MVSU Students`) is
deliberate: a production DN pasted into the test config fails instead of
resolving to something plausible.

### Service account

Do not use Domain Admin, even in a lab — you want to prove the delegated rights
are sufficient *before* you rely on them in production:

```powershell
New-ADUser -Name 'svc-warden' -SamAccountName 'svc-warden' `
    -UserPrincipalName 'svc-warden@wardenlab.local' `
    -AccountPassword (Read-Host -AsSecureString 'Password') -Enabled $true
```

Then delegate, on the two `process` OUs and the `DISABLED` OU only: Create/Delete
User objects, Write all properties, and Reset Password. If import works with just
those, you have proven the production delegation.

---

## Test configuration

Build from `config.example.yaml`, never by trimming production's `config.yaml`.

**This matters more than it looks.** Every `mvsu.edu` in the application is a
*fallback default behind a config lookup* — for example
`config.get("domains", {}).get("student", "mvsu.edu")`. Retargeting is therefore
pure configuration with no code changes, but a **missing** key silently falls
back to the production domain. Set every domain, OU, and DN key explicitly.

```yaml
ad:
  domain: wardenlab.local
  base_dn: DC=wardenlab,DC=local
  servers:
  - host: wardenlab-dc1.wardenlab.local
  use_ssl: true
  port: 636
domains:
  student: wardenlab.local
  staff: wardenlab.local
ous:
  student: OU=process,OU=Students,DC=wardenlab,DC=local
  staff: OU=process,OU=Employees,DC=wardenlab,DC=local
ad_audit:
  search_base: DC=wardenlab,DC=local
  disabled_ou: OU=DISABLED,DC=wardenlab,DC=local
  exclude_ous:
  - OU=DISABLED,DC=wardenlab,DC=local
adsync:
  enabled: false          # until Tier 3
licensing:
  enabled: false          # until Tier 3
student_identity_pilot:
  enabled: false
server:
  host: 127.0.0.1
  port: 8080
security:
  auth:
    enabled: false        # switch on once the forest works
```

Sanity-check the config before importing anything:

```bash
python -c "
from app.config import load_yaml_config
c = load_yaml_config('config.yaml')
import json; print(json.dumps({'domains': c['domains'], 'ous': c['ous']}, indent=2))
assert 'mvsu' not in json.dumps(c).lower(), 'production values leaked into the test config'
print('clean')
"
```

---

## Seed data

Clean rows prove almost nothing. The reconcile logic earns its keep on
collisions, so the generator produces those deliberately:

```bash
PYTHONPATH=. python scripts/seed_test_data.py --out data/test-seed \
    --domain wardenlab.local \
    --student-ou 'OU=process,OU=Students,DC=wardenlab,DC=local'
```

Every name is synthetic. The generator **refuses to run** if `--domain` or
`--student-ou` mentions the production domain.

| File | What it exercises |
|------|-------------------|
| `students-clean.csv` | Baseline CREATE path, 40 rows |
| `students-collisions.csv` | Triple `marisol.calderon` SAM collision, a duplicate source ID, SAMs of 21/22/36 characters, apostrophes, accents, name particles, assigned institutional and external emails |
| `students-reimport.csv` | Re-importing already-imported rows — must skip, never duplicate |
| `students-issues.csv` | Rows the parser must reject: missing ID, missing name, whitespace-only |
| `staff-clean.csv` | Staff column format (`FIRST_NAME`/`LAST_NAME`/`EMAIL_ADDRESS`) |
| `Seed-TestAd.ps1` | Pre-loads the AD objects the collisions collide *with* |
| `README.md` | Per-row manifest of which scenario each row represents |

**Run `Seed-TestAd.ps1` before importing.** Without it every row is a clean
CREATE and the interesting paths — `DUPLICATE_ID`, `ID_MISMATCH`,
`MAIL_EXISTS_IN_AD`, `SAM_EXISTS_IN_AD` — never fire. The script refuses to run
against any domain whose name contains `mvsu`.

```powershell
cd data\test-seed
.\Seed-TestAd.ps1
```

Regenerate any time with the same `--seed` for identical data, or a new one for
fresh identifiers.

---

## What to test

Work down this list; each line maps to a reconcile rule in `AGENTS.md`.

**Parse and preview**
- [ ] `students-issues.csv` produces four issues and zero rows.
- [ ] `students-clean.csv` previews as 40 CREATE rows.
- [ ] Uploading `students-clean.csv` and `staff-clean.csv` together is rejected with `400 MIXED_BATCH`.
- [ ] Setting `import.allow_mixed_batch: true` routes each row by its own file format.

**Reconcile**
- [ ] `students-collisions.csv` suffixes the second and third `marisol.calderon` (`SAM_SUFFIXED`).
- [ ] The duplicate source ID appears once, not twice.
- [ ] The pre-seeded exact-ID account is `DUPLICATE_ID`, defaulted to SKIP.
- [ ] The mail-matches-different-ID account is `NEEDS_REVIEW` with `ID_MISMATCH`, defaulted to SKIP.
- [ ] The no-identifier account is `NEEDS_REVIEW` with `MAIL_EXISTS_IN_AD`, defaulted to SKIP.
- [ ] `Bartholomew Wolfeschlegelsteinhausen` produces a SAM of 20 characters or fewer.
- [ ] The external `@gmail.com` assigned email is ignored in favour of the derived address.

**Live import** — the reason the forest exists
- [ ] Accounts are created enabled, with no forced password change.
- [ ] `extensionAttribute3` holds the source ID; `extensionAttribute9` the UCID.
- [ ] `c=US` is set and no attempt is made to write `usageLocation`.
- [ ] `msNPAllowDialin` is `True`.
- [ ] The generated password matches `{ID}@{FInitial}{LInitial}` and the account can bind with it.
- [ ] No password appears in the API response or the audit JSON.
- [ ] Re-importing `students-reimport.csv` skips every row.

**User editor and audit**
- [ ] Search, detail, dry-run edit, then live edit.
- [ ] Rename, with proxy address healing.
- [ ] AD audit finds the seeded accounts; the non-person filter excludes `svc-warden`.
- [ ] Compare a CSV against the directory.
- [ ] Move/disable remediation lands accounts in the `DISABLED` OU.

**Security layer**
- [ ] With `security.auth.enabled: false`, jobs are attributed to `local-development`.
- [ ] With it enabled (Tier 2), jobs carry your real UPN and a correlation id.
- [ ] A Reader is refused import and settings.

---

## Tier 2 — OIDC against production Entra

You do not need a sandbox for sign-in. Follow Phase 5 of
[SETUP-GUIDE.md](SETUP-GUIDE.md), pointing `redirect_url` at the test host. The
app registration and its three app roles touch no user object.

The only production-side change is the app registration itself, plus role
assignments for the people testing. Both are reversible by deleting the
registration.

---

## Tier 3 — sandbox tenant

Worth it only if you will keep exercising cloud remediation and licensing. Know
two limitations before committing:

- **Education SKUs will not exist.** `Office A1 Students` and `Office A1 Faculty`
  are education licences; a developer tenant has whatever it has. You can test
  the licence-assignment *mechanism* by pointing `licensing.*.sku_name` at an
  available SKU, but the real SKU names and ids remain production-only.
- **The `onmicrosoft` domain differs**, so stale-alias logic is testable but the
  literal `mvsu.onmicrosoft.com` handling is not.

Check Microsoft 365 Developer Program eligibility before planning around it —
the terms tightened and it now commonly requires a Visual Studio subscription.

The high-fidelity version installs Entra Connect from the test forest into the
sandbox tenant. That is the only way to test the staged **create → sync →
licence** flow end to end, which is the most complex path in the application.

Use a **separate app registration** for the sandbox — never point the test
install at production Graph credentials. The Graph client's permissions
(`User.ReadWrite.All`, `LicenseAssignment.ReadWrite.All`) are exactly the ones
you do not want a test instance holding against the real tenant.

---

## Guardrails worth keeping

- The test install runs on its own port with its own `data/` tree. Nothing is
  shared with production but the machine.
- `Seed-TestAd.ps1` and `seed_test_data.py` both refuse anything named `mvsu`.
  Keep those guards if you adapt the scripts.
- Add the assertion from the config sanity-check above to whatever runbook you
  use, so a leaked production value fails before an import does.
- Treat the test forest's audit output as disposable, but the moment it has
  touched a real directory, it is production data — same handling, same
  retention.
