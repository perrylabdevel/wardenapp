# Banner Student Email API — DBA Handoff

> **Superseded for MVSU.** This ORDS design stayed blocked on the adapter stub below being
> implemented. The DBA granted direct `GOREMAL` access instead, and that is now the path
> Warden uses — see **[BANNER-DIRECT-DB.md](BANNER-DIRECT-DB.md)**.
>
> This document is still accurate and the ORDS client is still in the tree and still
> selected when `BANNER_DB_*` is unset. Keep it for an institution that prefers the REST
> boundary, and for the design rationale behind the questions in *DBA decisions required*,
> most of which apply to the direct path too.

## Goal

Allow the Argos AD Importer to preview or update a student's institutional email address in Banner without an operator editing each student manually in Banner.

The design is intentionally narrow:

```text
Argos AD Importer
    -> OAuth 2.0 client credentials
    -> ORDS POST /banner/student-email
    -> MVSU-owned PL/SQL wrapper
    -> Ellucian-supported Banner email API/BPAPI/package
```

The Argos application never receives Oracle credentials and never performs direct Banner table DML.

## Files in this change

| File | Audience | Purpose |
|---|---|---|
| `docs/banner-student-email-ords.sql` | Oracle/Banner DBA | Tables, adapter contract, validation/audit wrapper, ORDS module, role and privilege |
| `docs/banner-student-email-openapi.yaml` | DBA and application team | HTTP contract |
| `app/banner/client.py` | Argos application | OAuth client-credentials client for the ORDS endpoint |
| `app/services/banner_email_service.py` | Argos application | Validation, batch processing, dry-run/live mode and job auditing |
| `app/api/banner_routes.py` | Argos application | Single and batch proxy endpoints |

## Critical DBA decision

Before implementing the adapter, confirm which delivered interface MVSU's Banner version supports for maintaining person email addresses.

Ellucian's Banner Integration API/BPAPI object library includes email-address resources associated with Banner email data. Prefer that delivered interface, or another Ellucian-supported local package, over direct updates to `GOREMAL`.

The supplied `MVSU_BANNER_EMAIL_IMPL` package is a **fail-closed adapter stub**. It raises an error until the DBA implements these two procedures:

```sql
procedure lookup_current_email(
    p_student_id      in  varchar2,
    p_email_type_code in  varchar2,
    o_pidm            out number,
    o_current_email   out varchar2
);

procedure apply_student_email(
    p_pidm            in number,
    p_student_id      in varchar2,
    p_email_type_code in varchar2,
    p_email_address   in varchar2,
    p_requested_by    in varchar2
);
```

This boundary lets the HTTP and Argos sides remain stable even if the institution changes the Banner implementation package later.

## DBA decisions required

1. **Integration schema and ORDS alias** — use a dedicated, least-privilege REST schema rather than `BANINST1`.
2. **Supported Banner write interface** — delivered Integration API/BPAPI or an institution-approved package.
3. **Student ID resolution** — exact rule for resolving the supplied Banner ID to the active person's PIDM.
4. **Email type code** — the active Banner email type that this API is allowed to maintain. The sample value `CAMP` is only a placeholder and must not be assumed.
5. **Allowed domains** — expected values are likely `mvsu.edu` and `students.mvsu.edu`, but the DBA must explicitly whitelist them in `MVSU_BANNER_EMAIL_CFG`.
6. **Preferred/primary behavior** — whether the maintained email type becomes preferred and how existing active rows are ended or replaced.
7. **Banner audit fields** — activity date, user ID, data origin and any local trigger/package requirements.
8. **Transaction behavior** — verify whether the delivered Banner API commits internally. The wrapper assumes the adapter does not commit.

## HTTP contract

### Endpoint

```http
POST /ords/<schema-alias>/banner/student-email
Authorization: Bearer <OAuth access token>
Idempotency-Key: 8e221a2d-d369-4f39-bae1-7fd20ad119a8
Content-Type: application/json
```

### Request

```json
{
  "student_id": "V00123456",
  "email_address": "jsmith1@students.mvsu.edu",
  "email_type": "<DBA-CONFIRMED-TYPE>",
  "dry_run": true,
  "requested_by": "svc-warden@mvsu.edu",
  "request_id": "8e221a2d-d369-4f39-bae1-7fd20ad119a8",
  "source": "argos-ad-importer"
}
```

The `Idempotency-Key` header must equal `request_id`.

### Successful dry-run response

```json
{
  "status": "DRY_RUN",
  "student_id": "V00123456",
  "pidm": 123456,
  "old_email": "jsmith@mvsu.edu",
  "new_email": "jsmith1@students.mvsu.edu",
  "email_address": "jsmith1@students.mvsu.edu",
  "email_type": "<DBA-CONFIRMED-TYPE>",
  "changed": true,
  "request_id": "8e221a2d-d369-4f39-bae1-7fd20ad119a8",
  "message": "Validation succeeded; no Banner data was changed."
}
```

Possible success statuses are `DRY_RUN`, `UPDATED`, and `NO_CHANGE`.

### HTTP statuses

| Status | Meaning |
|---|---|
| `200` | Dry-run, successful update, no-change, or exact idempotent replay |
| `400` | Invalid request, ID, email, email type, or non-whitelisted domain |
| `401` | Missing or invalid OAuth token |
| `403` | OAuth client lacks the ORDS role |
| `404` | Active Banner person not found |
| `409` | Reused request ID with different input, or request already processing |
| `503` | Banner adapter has not yet been implemented |
| `500` | Banner validation/update or unexpected database failure |

## Safety controls

- OAuth 2.0 client credentials; no human Banner password in Argos.
- ORDS privilege limited to one module and one role.
- Dedicated integration schema with only the package grants required by the adapter.
- Email type/domain whitelist in `MVSU_BANNER_EMAIL_CFG`.
- Dry-run is the default in both Argos and ORDS.
- One student per database request; Argos handles bounded batches and records each result.
- Idempotency prevents duplicate writes when a request is retried.
- `MVSU_BANNER_EMAIL_REQ` records client identity, operator, before/after values, result and timestamps.
- No secrets or Banner email data are committed to GitHub.

## Database deployment sequence

1. Create or select the dedicated REST integration schema in **TEST**.
2. Grant only the minimum read/execute privileges needed to resolve Banner ID/PIDM and call the approved email API.
3. Run `docs/banner-student-email-ords.sql`.
4. Implement `MVSU_BANNER_EMAIL_IMPL` using the approved Banner interface.
5. Confirm the Banner email type and insert enabled whitelist rows, for example:

   ```sql
   insert into mvsu_banner_email_cfg(email_type_code, allowed_domain)
   values ('<TYPE>', 'mvsu.edu');

   insert into mvsu_banner_email_cfg(email_type_code, allowed_domain)
   values ('<TYPE>', 'students.mvsu.edu');

   commit;
   ```

6. Register an ORDS `client_credentials` OAuth client and grant `MVSU Banner Email Writer`.
7. Send the application owner the endpoint URL, token URL, client ID, client secret and confirmed email type through an approved secret channel.
8. Run the test matrix below.
9. Repeat the reviewed deployment in PROD with separate credentials.

## Argos configuration

Add these values to the server's `.env` file; never commit the real values:

```env
BANNER_EMAIL_API_URL=https://<host>/ords/<schema-alias>/banner/student-email
BANNER_EMAIL_TOKEN_URL=https://<host>/ords/<schema-alias>/oauth/token
BANNER_EMAIL_CLIENT_ID=
BANNER_EMAIL_CLIENT_SECRET=
BANNER_EMAIL_TYPE_CODE=<DBA-CONFIRMED-TYPE>
BANNER_EMAIL_TIMEOUT_SECONDS=30
BANNER_EMAIL_VERIFY_TLS=true
```

Argos exposes:

```text
GET  /api/banner/student-email/status
POST /api/banner/student-email
POST /api/banner/student-email/batch
```

The batch endpoint accepts at most 500 rows and still calls the database API once per student, preserving individual idempotency and audit results.

## Test matrix in Banner TEST

Use non-production test people selected by the Registrar/DBA.

| Test | Expected result |
|---|---|
| Valid student + new institutional email + `dry_run=true` | `DRY_RUN`; no Banner change |
| Same request changed to `dry_run=false` with a **new request ID** | `UPDATED`; Banner UI and supported API show new value |
| Repeat identical live request with the same request ID | Same saved `200` response; no second write |
| Reuse request ID with a different email | `409` |
| Email already current | `NO_CHANGE` |
| Unknown Banner ID | `404` |
| Invalid external domain | `400` |
| Invalid email type | `400` |
| Client without ORDS role | `403` |
| Adapter still stubbed | `503` |
| Banner API rejects update | `500`; transaction rolled back and failure audited |

After an `UPDATED` test, verify all locally required Banner behavior: active row, email type, preferred indicator, activity date, user ID/data origin, downstream extracts and any Ethos/Integration API representation.

## Rollback approach

The API does not automatically restore an old email. The audit row retains `old_email`; a correction is made by submitting a new, explicitly approved request whose `email_address` is that prior value. This keeps rollback visible and audited rather than silently reversing data.

## Production acceptance criteria

- DBA confirms the adapter uses an Ellucian-supported interface.
- Registrar/data owner approves the email type and preferred-email behavior.
- TEST dry-run and live test matrix passes.
- OAuth secret is stored only in the Argos server environment/secret store.
- TLS certificate validation remains enabled.
- ORDS logs and `MVSU_BANNER_EMAIL_REQ` are included in operational monitoring and retention policy.
