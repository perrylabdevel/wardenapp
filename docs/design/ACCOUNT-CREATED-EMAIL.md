# Future feature — account-created notification email

> **Implemented.** The Graph `Mail.Send` grant for `helpdesk@mvsu.edu` is in place, so the
> transport works. **On-demand dispatch is enabled**; the *automatic* create-time notice below is
> still off by operator choice — turn it on at **Settings → Account-created email**. See
> [Tenant prerequisites](#transport).

**Status:** implemented; transport granted. On-demand dispatch enabled, automatic notice off pending
an operator decision
**Related:** [`app/documents/student_sso.py`](../../app/documents/student_sso.py) (the attached PDF),
[`app/transform/source_parser.py`](../../app/transform/source_parser.py) (`communication_fields`),
[design/USER-CREATE.md](USER-CREATE.md), [FIELD-MAPPING.md](../FIELD-MAPPING.md)

## Problem

When Warden creates an account, the person it was created for is never told. The SSO
handout that explains their username, campus email, and password formula is generated
(`app/documents/student_sso.py`) and then sits in the job's artifact bundle waiting for an
operator to download it and deliver it out of band. Onboarding stalls at exactly the step
Warden already has all the data for.

The source export carries personal addresses for most students. `FINAID` and `WORK1` have
been parsed and carried end-to-end since PR #12 — `COMMUNICATION_FIELD_MAP`, `PlannedRow`,
the audit CSVs, the Jobs grid — but nothing reads them. `communication_fields()` describes
them in its own docstring as "future-dispatch fields." This is that dispatch.

## Goals

1. After a successful **live** account create, email the person at their personal address.
2. Attach the SSO PDF already generated for that row.
3. Send from `helpdesk@mvsu.edu`, so replies land in the Help Desk queue.
4. Record delivery outcome per row in the job, exported alongside existing audit columns.
5. Never turn a successful AD create into a failed one because mail failed.

## Non-goals (v1)

- ~~Bulk re-send / "resend to everyone in job X" (single-row retry only).~~ **Shipped since**, as a
  separate path rather than as part of this trigger — see
  [On-demand dispatch](#on-demand-dispatch-shipped-later).
- Staff notification — **the staff export has no personal-address column at all**
  (see [Staff coverage](#staff-coverage)).
- Rich HTML templating beyond one plain-text-plus-minimal-HTML body.
- Delivery-receipt tracking, bounce processing, or read receipts.
- Emailing on update / link / migrate / edit / rename. The PDF is generated for those
  operations; notification is create-only in v1.

---

## Source data — measured, not assumed

Measured against a real Fall 2026 student export, 1,116 rows:

| Column | Populated | Share |
|--------|-----------|-------|
| `FINAID` | 1,033 | 92.6% |
| `WORK1` | 22 | 2.0% |
| Both | 21 | 1.9% |
| **Neither** | 82 | **7.3%** |

Every non-empty value in both columns is a well-formed address — no malformed data to
defend against beyond a shape check. `FINAID` is overwhelmingly consumer mail
(gmail 802, yahoo 111, icloud 66) across 33 distinct domains.

### `WORK1` is not a safe destination

The original request was "FINAID or WORK1, whichever is available." The data does not
support treating them as interchangeable. Of the 22 rows carrying `WORK1`:

- **13 are `@mvsu.edu` institutional addresses** — employee-students whose `WORK1` is
  their staff mailbox. Mailing new-account credentials to a campus address defeats the
  purpose of the notification, which exists precisely because the recipient cannot yet
  reach campus mail.
- **~8 are a different person entirely** — a parent, guardian, or emergency contact.
  Verified by name against the row's own student:

  | Student (DOB) | `FINAID` | `WORK1` |
  |---|---|---|
  | Jalen Townsend (2003) | jtownsend.personal@… | **Parentcontact22@…** |
  | Maya Banks (2004) | mbanks.alt1988@… | **guardian72@…** |
  | Tiana Beard (1997) | tiannabeard21@… | **yolandaconrod89@…** |
  | Layla Brooks (2004) | lamyajnaebrooks@… | **tlneal77@…** |

Sending an SSO PDF containing a username, campus email, and password formula to a
student's parent is a disclosure Warden should not make automatically.

And `WORK1` buys **nothing**. Running the shipped resolver over all 1,116 rows reaches
**1,031 people either way** — enabling `allow_work1` adds zero recipients, because the one
row where `WORK1` is the only address on file is itself a campus mailbox. The fallback is
pure downside on this export, which is why it defaults off. (The 1,031 vs 1,033 gap is the
two `FINAID` values that are `@mvsu.edu`; 85 rows resolve to no address.)

**Decision: `FINAID` is the notification address. `WORK1` is used only when
`notifications.account_created.allow_work1` is explicitly enabled (default `false`), and
even then `@mvsu.edu` values are skipped.** The requested fallback exists, but an operator
has to turn it on knowing what it is.

### Address ownership cannot be verified

A name-match heuristic was evaluated and **rejected**. 18% of `FINAID` addresses (186 of
1,033) do not contain the student's first or last name — `musicpage.official@example.com`,
`nick.n4m3@example.com`, `1000001@k12district.example` — and these are legitimately the
students' own addresses. Filtering on name alignment would suppress roughly one valid
notification in five. Warden trusts the SIS value or does not send.

Two related consequences worth recording:

- **One address is shared by two student IDs** (`shared38930@example.net`, IDs 200255882 and
  201145883) — a family address. Per-address rate limiting must not treat this as abuse.
- **~24 addresses are K-12 district or high-school domains** (`hsdistrict.example` ×4,
  `tunicak12.org`, `nettleton.k12.ms.us`, `masd.k12.ms.us`, …). These often stop working
  after graduation and are frequently monitored by district staff. They are still the best
  address on file; noted so the Help Desk understands the bounce pattern.

### Staff coverage

The request covers "student/staff." Warden cannot deliver it for staff in v1.

`STAFF_REQUIRED_COLUMNS` is `("ID", "FIRST_NAME", "LAST_NAME", "UCID")`, and the staff
export's only address column is `EMAIL_ADDRESS`, which `docs/FIELD-MAPPING.md` documents as
institutional — personal values there are explicitly ignored by the importer.
`communication_fields()` is format-agnostic and will happily run on a staff row, but it
reads `FINAID` / `WORK1` out of `raw` and those columns do not exist in the staff layout,
so it returns empty strings for every staff record.

The SSO PDF is student-only for the same reason. Staff notification needs a personal-address
column added to the staff export upstream in Banner/Argos before there is anything to build.

---

## Trigger and eligibility

A row is notified when **all** of the following hold — mirroring the guard rails already
enforced for SSO documents in `document_operation()`:

1. `notifications.account_created.enabled` is true.
2. The run is **live**, not a dry run or preview.
3. The row is a student identity (`is_student_identity`) with status `CREATED`.
4. An SSO PDF was successfully generated for the row.
5. A usable destination address resolved (see below).

Dry runs never send. This is the single most important invariant in the feature and gets a
dedicated test.

### Address resolution

```
FINAID, if present and well-formed and not @mvsu.edu
  → else WORK1, only if allow_work1 and present and well-formed and not @mvsu.edu
    → else no address: row is skipped, status NO_PERSONAL_EMAIL
```

The `@mvsu.edu` exclusion applies to both columns — two `FINAID` values in the sample are
campus addresses, and a notification about a campus account routed to that same campus
account is useless. A skipped row is a normal outcome, not an error: on the sample export
82 rows (7.3%) have no address at all, and the Help Desk needs those surfaced as a
work list, not buried as failures.

---

## Transport

**Chosen: Microsoft Graph `sendMail`**, reusing the app-only MSAL client in
`app/azure/graph_client.py`. No new secrets, no relay to maintain, and it uses the tenant
auth Warden already holds.

```
POST https://graph.microsoft.com/v1.0/users/helpdesk@mvsu.edu/sendMail
```

**Tenant prerequisites — asks outside this repo. These gated *enabling* it, and are now
reported met:**

1. ~~**`Mail.Send` application permission** granted to the Warden app registration, with
   admin consent.~~ **Granted**, for `helpdesk@mvsu.edu`.
2. **An `ApplicationAccessPolicy` scoping that permission to the `helpdesk@mvsu.edu`
   mailbox only.** Ungated, `Mail.Send` lets Warden send as *any* mailbox in the tenant —
   so this is worth confirming separately from the grant itself, not assumed to have come
   with it:

   ```powershell
   New-ApplicationAccessPolicy -AppId <warden-app-id> `
     -PolicyScopeGroupId warden-mail-senders@mvsu.edu `
     -AccessRight RestrictAccess `
     -Description "Warden may send only as the Help Desk mailbox"
   ```

3. ~~Confirmation that `helpdesk@mvsu.edu` is a mailbox, not a distribution list.~~
   **Confirmed** — it is a real mailbox.

An SMTP-relay backend is the alternative if the permission request stalls. The sender is
defined behind a small interface (`NotificationSender.send(message) -> SendResult`) so a
relay implementation drops in without touching callers, but only the Graph backend is built
in v1.

---

## Message

**From:** `helpdesk@mvsu.edu` · **Reply-To:** `helpdesk@mvsu.edu` · **To:** resolved address
**Subject:** `Your MVSU account is ready`

Body contents:

- Display name, `sAMAccountName` / UPN, campus email address.
- **Password by formula only** — the same guidance the PDF carries. Actual passwords are
  never serialized into reports or artifacts today
  ([PR #12](https://github.com/perrylabdevel/warden/pull/12)); a message to an unverified
  external address is the last place to break that rule.
- Where to sign in, and the Help Desk contact for anyone who did not expect this mail.

**Attachment:** the two-page SSO PDF for that row, reusing the bytes already generated for
the job's artifact bundle rather than re-rendering. Attached as
`MVSU-Account-{sam_account_name}.pdf` via Graph `fileAttachment` with base64 `contentBytes`.

Because the attachment carries identity detail to an address Warden cannot verify, the body
opens by naming the institution and the reason for the mail, so a parent or district
administrator who receives one in error knows immediately what it is and whom to contact.

### The message may only claim what actually happened

Two sentences about next steps are conditional, because each is true only under a setting
applied elsewhere. Hardcoding them makes the notice lie to the recipient.

| Sentence | Condition |
|---|---|
| "You will be asked to change the temporary password when you first sign in." | `import.force_password_change` is on |
| "For your security, please change the temporary password after you sign in." | the fallback when it is off |
| "The attached guide walks through signing in and setting up your account." | a PDF was actually attached |

`import.force_password_change` is what sets `pwdLastSet=0` during the create
(`app/ad/client.py:727`), so it decides whether a change-password prompt appears at all. It
defaults to **`false`** — meaning unconditional wording promised a prompt that most installs
never produce. It is read per run, matching how `execute_import` applies it.

Not to be confused with `msNPAllowDialin`, set on the line immediately above it in
`ADClient.create_user`. That one is the dial-in network permission and has no bearing on
passwords or sign-in.

The attachment sentence keys off the composed message rather than the `attach_sso_pdf`
config, so it stays correct both when attaching is switched off and when a row's PDF is
missing for some other reason.

---

## Configuration

Following the `student_sso_documents.*` pattern in `app/config_store.py`:

```yaml
notifications:
  account_created:
    enabled: false            # off until the Graph permission is granted
    from_address: helpdesk@mvsu.edu
    reply_to: helpdesk@mvsu.edu
    subject: "Your MVSU account is ready"
    attach_sso_pdf: true
    allow_work1: false        # see "WORK1 is not a safe destination"
    max_per_run: 250          # circuit breaker
    stop_after_failures: 5    # mirrors ad_audit.cloud_alias.stop_after_failures
```

Ships **disabled**. Enabling it is a deliberate operator action taken after the mailbox and
permission are confirmed, matching how `security.auth.enabled` and `licensing.enabled` ship.

`max_per_run` matters more here than elsewhere: a 1,116-row import with notification on is
1,033 outbound messages carrying PDF attachments. That is a plausible way to get the tenant
throttled or the domain's reputation flagged. The breaker caps a single run; exceeding it
records the remaining rows as `NOT_SENT_CAP` rather than sending.

---

## Audit and reporting

Per-row notification status recorded on the job and exported:

| Status | Meaning |
|--------|---------|
| `SENT` | Graph accepted the message |
| `NO_PERSONAL_EMAIL` | No usable address — expected for ~7% of rows |
| `SKIPPED_DRY_RUN` | Live-only guard held |
| `SKIPPED_DISABLED` | Feature off |
| `NOT_SENT_CAP` | `max_per_run` reached |
| `FAILED` | Graph rejected or errored; message retained |

Two new CSV columns, `notification_status` and `notification_address`, alongside the
existing `FINAID` / `WORK1` columns in `app/audit/csv_report.py`.

**The recorded address is the delivery destination, and it is PII already present in the
export.** It belongs in the audit trail — a Help Desk ticket about a misdirected
notification is unanswerable without it — and existing report retention
(`reports.retention_max_jobs` / `retention_max_age_days`) ages it out.

Failures are logged as job issues exactly as PDF-generation failures are: **a failed send
never changes a successful AD create into a failure.** The account exists; the mail is a
follow-on. Same rule, same reasoning, same isolation.

---

## Implementation phases

### Phase 1 — Address resolution — **shipped**

`app/notifications/addresses.py`: shape validation, `@mvsu.edu` exclusion, `FINAID` →
`WORK1` precedence with the `allow_work1` gate. Pure functions, table-driven tests off the
real column shapes. Correct the placeholder fixtures — `finaid: "Y"` and
`work1: "Student Worker"` in `tests/test_source_parser.py`, `test_csv_report.py`, and
`test_planner.py` — to realistic addresses.

### Phase 2 — Sender — **shipped**

`NotificationSender` interface + `GraphMailSender` on the existing MSAL client. Message
composition and PDF attachment. Tests stub the transport; no live send in CI.

### Phase 3 — Pipeline wiring — **shipped**

Hook after successful live create where the SSO document is generated. Eligibility guard,
per-run cap, failure isolation, job-status recording, CSV columns, Jobs grid column.

## On-demand dispatch — shipped later

The trigger above fires once, at the end of a live create, and never again. Everything after that —
a student who deleted the mail, an account created before the notice was switched on, a list a dean
sends over — had no path at all: the PDF sat in the job's artifact bundle and the only way to
deliver it was to download and attach it by hand.

`app/services/sso_dispatch_service.py` is that path, `POST /api/notifications/sso-document`, offered
from the account card's Lifecycle tab, the Directory selection bar, and a job report's selection.

What it shares with the trigger above: the same PDF, the same Graph transport and Help Desk mailbox,
the same per-run cap and consecutive-failure breaker, the same `notification_summary` counts, and
the same refusal to put a password on the wire.

What differs, and why:

- **It takes accounts, not job rows,** and re-reads each DN from Active Directory. A report row
  records what an import planned; the handout has to name the username and campus address the
  account carries *today*.
- **Addressing is a choice** — `campus` (the account's own mailbox), `custom` (typed, one address
  for the run or one per row), or `personal`, which reuses `resolve_address` over the `finaid` /
  `work1` carried on a source row. `personal` is only offered from a job report, because that is the
  only place those values exist: AD has no personal-address attribute.
- **The wording is honest about time.** "The university has created your account" is true for
  minutes and false for a semester, so the default body says the existing password has *not* changed
  and mentions no formula. `new_account: true` restores the create wording for a genuine resend.
- **Its own switch.** `notifications.sso_document.enabled` is separate from
  `notifications.account_created.enabled` and does not fall back to it: arming an automatic notice
  for new accounts is not the same decision as arming a button that mails an arbitrary selection.
  The mailbox settings *do* fall back, since one mailbox holds the grant.
- **Its own permission and phrase** — `notification.send` (Operator and above) and a typed `SEND`,
  applied to the dry run too, because "rehearse" and "mail four hundred students" differ by one
  checkbox on that screen.
- **The notice adopted this layout too.** Shipped later than the rest of this section: for a while
  the on-demand handout was legible on a phone and the create-time notice — the one that goes to
  *every* new account — was not. `compose()` and `compose_sso_document()` are now wrappers over one
  builder, differing in exactly two paragraphs. The notice keeps the personal-address disclosure
  (this section's whole argument for why an unintended recipient must be able to identify the mail)
  and the `force_password_change` accuracy below; the handout carries neither, because an operator
  chose its address and it cannot know whether `pwdLastSet` was zeroed.
- **The body is the document, not a cover note.** The trigger's message points at an attachment;
  this one carries the handout itself. A US Letter page is 612pt wide and Quick Look fits page width
  to screen, so on ~2.6in of iPhone glass the whole document renders at about 31% — 11pt body copy
  lands near 3.4pt and the 8.4pt field labels near 2.6pt. Nothing you can do to a fixed page size
  changes that a PDF *scales* where HTML *reflows*, so the body was the fix rather than a second
  page geometry. Single column, 600px cap, 17px base, tables and inline styles only (Outlook renders
  with the Word engine); `color-scheme` declared with explicit dark rules, because iOS Mail's own
  inversion leaves the brand green muddy; and a `tel:` Help Desk link, which is the one thing the
  attachment cannot do. The PDF still goes along as the printable copy unless `attach_pdf` says
  otherwise.
- **It covers staff.** The PDF was only ever called student-only because the *trigger* is — the
  staff export has no personal-address column, so there is nobody to send a create-time notice to
  (see [Staff coverage](#staff-coverage)). That constraint is about the address, not the document:
  it says "University ID" throughout, and `extensionAttribute3` holds an employee ID exactly as it
  holds a student one. Dispatch is addressed by the operator, so the constraint does not apply, and
  eligibility here is only the four fields the document cannot be written without — campus ID,
  username, display name, campus email — reported by name when one is absent.

A dry run resolves every address and writes nothing — no PDF, no mail — and stays available while
the switch is off, so an operator can see who *would* be reached before asking for the grant. Each
run is an `sso_dispatch` job whose rows carry the address used and where it came from, with the
generated PDFs attached to that job.

### Phase 4 — Operator surface — **partly shipped**

Shipped: the phone layout, shared with the on-demand handout — one body for every account message;
Settings panel mirroring the `student_sso_documents` block; `notification_status`
and `notification_address` as grid columns and searchable row fields; clickable job-detail
chips that filter the grid to `SENT` / `NO_PERSONAL_EMAIL` / `FAILED`, so the "still needs
contacting" list is one click rather than a CSV export.

Shipped since, by the dispatch path above: **resend**, for a `FAILED` row or any other. It sidesteps
the artifact-retention bound that deferred it — the PDF is re-rendered from the account rather than
recovered from the old job's bundle — and it does write its own audit job.

## Testing strategy

- Dry run and preview never send — asserted at the service boundary, not just the helper.
- `FINAID` wins over `WORK1`; `WORK1` ignored unless `allow_work1`; `@mvsu.edu` excluded
  from both.
- No address → `NO_PERSONAL_EMAIL`, and the AD row still reports `CREATED`.
- Graph failure → row `FAILED`, job issue logged, AD status unchanged.
- Cap reached → remainder `NOT_SENT_CAP`, no further sends attempted.
- Attachment is the same bytes as the job artifact, and no plaintext password appears
  anywhere in the composed message — an explicit regression test, since the whole feature
  points user-identity detail at unverified external mailboxes.

## Open questions for operators

1. ~~**Is `helpdesk@mvsu.edu` a mailbox or a distribution list?**~~ Confirmed a real mailbox.
2. ~~**Will the tenant grant `Mail.Send`?**~~ **Granted** for `helpdesk@mvsu.edu`; the SMTP-relay
   fallback is not needed. Still worth confirming once: that the grant carries an
   **ApplicationAccessPolicy**, since without one those credentials can send as any mailbox in the
   tenant.
3. **Should *automatic* notification extend past `create`?** The PDF is generated for update, link,
   migrate, edit, and rename; the trigger deliberately fires only on create, and the on-demand
   dispatch now covers the rest by operator choice rather than by rule.
4. **Do K-12 district addresses get a different treatment** — send anyway, or route to the
   `NO_PERSONAL_EMAIL` work list for a phone call? v1 sends.
5. **Staff:** can a personal-email column be added to the staff export upstream? Nothing is
   buildable for staff until one exists.
