# Banner student email — direct Oracle write

Warden can post a student's institutional email address into Banner's `GOREMAL`
table, keyed on the Banner ID already carried on every Argos export row.

This supersedes the ORDS design in
[BANNER-STUDENT-EMAIL-API.md](BANNER-STUDENT-EMAIL-API.md), which stayed blocked
on the DBA implementing an adapter package. That path still works and is still
supported; it is simply no longer the one MVSU is waiting on.

## Where the connection properties go

**`.env`, in the repository root, on the server.** That file is listed in
`.gitignore` and has never been committed — it is where every other Warden
credential already lives (the AD bind password, the Azure client secret). Copy
the block from `.env.example` into it and fill in the real values:

```ini
BANNER_DB_DSN=banner-test.mvsu.edu:1521/BANTEST
BANNER_DB_USER=warden_int
BANNER_DB_PASSWORD=...
BANNER_DB_EMAIL_CODE=SCH
BANNER_DB_PREFERRED_IND=Y
BANNER_DB_DISP_WEB_IND=Y
BANNER_DB_DATA_ORIGIN=Banner
BANNER_DB_DEACTIVATE_OTHER_ROWS=true
```

Nothing else needs editing. `config.yaml` **is** committed, so do not put the
password there. The settings are declared in `app/config.py` (`banner_db_*`) and
read through `get_settings()`; no other file needs to know them.

`BANNER_DB_DSN` accepts either form:

| Form | Example | Notes |
|---|---|---|
| Easy Connect | `host.mvsu.edu:1521/BANTEST` | Nothing to install; use this first |
| TNS alias | `BANTEST` | Requires `TNS_ADMIN` pointed at `tnsnames.ora` |
| Full descriptor | `(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST=…)(PORT=1521))(CONNECT_DATA=(SID=…)))` | Use when the name you have is a **SID**, not a service |

The Easy Connect form after the `/` is a **service name**. If it is rejected with
`DPY-6001: Service "…" is not registered with the listener`, the listener was
reached and only that name is wrong — get the real one from `lsnrctl services` on
the database host, from a `tnsnames.ora` that already works, or from the DBA. A
name that turns out to be a SID needs the descriptor form above; thin mode cannot
infer one from the other.

The driver is `oracledb` in **thin mode** — no Oracle Instant Client, no
`ORACLE_HOME`. It is in `requirements.txt`; `pip install -r requirements.txt`
picks it up.

## Confirming it works

Before the server is involved at all, run the preflight from the repo root. It
connects, checks each grant separately, and writes nothing:

```bash
python scripts/check_banner_db.py
```

It prints the DSN, the database it reached, the Oracle user (which is what lands
in `GOREMAL_USER_ID`), and an OK/MISSING line per privilege. Give it a real
Banner ID to add a full dry-run — the same code path a live post takes, stopping
short of the DML — and read the plan before trusting anything:

```bash
python scripts/check_banner_db.py 200293426
python scripts/check_banner_db.py 200293426 celeste.brown@mvsu.edu
```

That reports the resolved PIDM, the action it would take (`INSERT`, `UPDATE` or
`NO_CHANGE`), the address currently on that email code, any row it would end,
and then every `GOREMAL` row the person has today with its status and preferred
indicators. Cross-check those rows against `GOAEMAL` on the same instance before the
first live post.

Exit codes: `0` fine, `1` a grant is missing or the ID failed, `2` not configured
or could not connect.

The INSERT and UPDATE checks run the real statements (every column Warden
writes) against no rows and roll back, so they work in thin mode and catch a
grant limited to some columns.

### ORA-01031 on a live post when the dry run worked

The account can insert into `GOREMAL` but not update it. A dry run only reads,
so it passes. A student with no address on the email code posts fine, because
that is a single INSERT. A student who already has one, such as every pilot
migration from `@mvsu.edu`, fails, because ending the old row is an UPDATE.
Warden's error names the refused statement and the grant. Nothing is written,
because the whole post is rolled back. The fix is the DBA's:

```sql
grant select, insert, update on general.goremal to warden_int;
```

Then re-run `scripts/check_banner_db.py` and re-post those students from the
job report.

With the server running, the same wiring is visible over HTTP:

```http
GET /api/banner/student-email/status
```

It reports `"backend": "oracle"` and echoes the DSN and email code. It never
returns the user or the password.

## The Oracle account

Ask the DBA for a dedicated, least-privilege account — **not** `BANINST1`. The
Banner owner schema can write every table in the product, so a mistake in this
code, or anyone who reads the password out of `.env`, reaches far past the one
column Warden maintains. It also makes the writes unattributable: Warden stamps
`GOREMAL_USER_ID` from Oracle's `USER`, so every row it posts would read
`BANINST1` — indistinguishable from any other Banner process — where a dedicated
name makes Warden's writes greppable in an audit.

The account needs exactly:

```sql
grant select on saturn.spriden to warden_int;
grant select on general.gobumap to warden_int;   -- UCID lookup; read-only
grant select, insert, update on general.goremal to warden_int;
```

No `DBA`, no `BANINST1`, no other table. Warden's writes are attributed in
Banner by `GOREMAL_USER_ID`, which is set from Oracle's `USER` — so this account
name is what appears on the row, and giving it a recognizable name is worth
doing. The operator who requested the change is recorded separately in Warden's
own job audit.

## What actually runs

The reference statement the DBA supplied is:

```sql
insert into goremal(GOREMAL_PIDM, GOREMAL_EMAL_CODE, GOREMAL_EMAIL_ADDRESS,
                    GOREMAL_STATUS_IND, GOREMAL_PREFERRED_IND,
                    GOREMAL_ACTIVITY_DATE, GOREMAL_USER_ID,
                    GOREMAL_DISP_WEB_IND, GOREMAL_DATA_ORIGIN)
select spriden_pidm, 'SCH', 'celeste.brown@mvsu.edu', 'A', 'Y', sysdate, USER, 'Y', 'Banner'
  from spriden
 where spriden_change_ind is NULL and spriden_ID = '200293426';
```

`app/banner/oracle.py` runs that, with three deliberate differences:

1. **Every value is a bind variable.** An address or ID pasted out of a
   spreadsheet must not be able to close a quote and become SQL.
2. **The PIDM is resolved first, in its own query.** The `select ... from
   spriden` form inserts zero rows for an unknown ID and reports success;
   Warden instead fails the row with *"No active Banner person has ID …"*. An ID
   that resolves to more than one PIDM is refused rather than guessed at.
3. **An address already on file under that code is updated, not re-inserted.**
   `GOREMAL` is uniquely indexed on (PIDM, code, address), so re-running the raw
   insert raises `ORA-00001` where an operator expects a no-op.

Beyond the reference statement, two housekeeping updates run in the same
transaction:

- Any **other active row under the same email code** is set to `'I'`, so `SCH`
  resolves to exactly one address. Turn this off with
  `BANNER_DB_DEACTIVATE_OTHER_ROWS=false`.
**The preferred flag is not Warden's to move.** Which address a person prefers is
their business and Banner's, not something a mail-address sync decides. Warden writes
`GOREMAL_PREFERRED_IND` in exactly two places: as `BANNER_DB_PREFERRED_IND` (`N` by
default) on a row it **inserts**, and as `N` on a row it is **ending** under its own
code, because an inactive address must not stay preferred. It never re-flags a row
already on file, and never touches a row under another code.

Setting `BANNER_DB_PREFERRED_IND=Y` therefore only works on a person with no preferred
address already: Banner allows one per person, and Warden will not take it off the row
that holds it.

Outcomes per row: `INSERT` (new address), `UPDATE` (address on file, being
reactivated), `NO_CHANGE` (already the active `SCH` address — nothing is sent).

### How many rows a post touches

Every statement is bounded to **one PIDM**, so a post can never reach another
person. Within that person, the count varies by statement:

| Statement | Rows | Bounded by |
|---|---|---|
| Insert the new address | exactly 1 | — |
| Update the address already on file | exactly 1 | pidm + code + address |
| End other active rows under that code | 0..N | pidm + code |

The last is *meant* to touch several rows — that is what "one active address per
code" requires. Nothing here reaches another email code: a student with an `FA` or
`CAMP` address keeps it, keeps it active, and keeps whatever preferred arrangement
they already had.

Each statement's row count is checked against what the dry-run's plan predicted,
and **a mismatch rolls the whole post back** rather than committing. Two things
make that worth doing rather than assuming:

- The target-row update matches on `upper(goremal_email_address)`, while
  `GOREMAL`'s unique index is on the raw column — so a person carrying both
  `A.Name@mvsu.edu` and `a.name@mvsu.edu` under one code has two rows where the
  plan assumed one.
- The plan comes from a read taken moments earlier with no lock held, so another
  session can change `GOREMAL` in between. A count that no longer matches means
  the plan no longer describes the database, which is when to stop rather than
  write anyway.

A driver that reports no row count at all is treated as unknown, not wrong, and
the post proceeds — an unknown count is not evidence of a problem.

## Dry-run

Dry-run is the default and is enforced the same way as every other live write in
Warden: `dry_run` comes from `DryRunnable`, and an account without
`write.execute` can rehearse a Banner post but not perform one. A dry-run does
the two reads, reports the exact action it would take against the row it found,
and rolls back without any DML.

Because Banner is the system of record and AD is downstream of it, a wrong write
here is heavier than a wrong write in AD. Point `BANNER_DB_DSN` at TEST and stay
in dry-run until a posted row looks right in `SOAIDEN`/`GOAEMAL`.

## Reading the UCID back into AD

The connection also answers the reverse question. Banner holds a UCID for every person
it knows, so an AD account missing `extensionAttribute9` can be filled from the system of
record instead of from a hand-assembled spreadsheet — Users → Directory,
**Fill UCID from Banner**. See
[USER-EDITOR.md](USER-EDITOR.md#filling-a-missing-ucid-from-banner).

That read is SELECT-only and aimed by three settings, because which table holds the UCID
is a local decision:

```ini
BANNER_DB_UCID_TABLE=GOBUMAP          # Ellucian's UDC identifier map
BANNER_DB_UCID_COLUMN=GOBUMAP_UDC_ID
BANNER_DB_UCID_PIDM_COLUMN=GOBUMAP_PIDM
```

Table and column names cannot be bind variables, so these three are pattern-checked as
Oracle identifiers before they reach a statement; every ID in the lookup is still bound.
`scripts/check_banner_db.py <id>` prints the UCID it resolves, which is how you confirm
the table is the right one before any account is written.

## Reading a student's personal address

The SSO handout's **personal address** mode asks Banner first. For each account it
reads the student's **active** `GOREMAL` rows (`goremal_status_ind = 'A'`) whose code is
in `banner.personal_email_codes` — `HOM1` then `HOM2` by default, in that order — and
sends to the first that is not a campus address. Within one code a preferred row comes
first, then the most recently changed. The whole selection is one query, every ID and
code a bind variable, and nothing is written.

Only where Banner has no such row — or cannot be read — does it fall back to the `FINAID`
recorded by the import that created the account. Each report row's
`notification_source` says which it used (`personal address from Banner HOM1`, or the
import job plus `Banner has no active HOM1/HOM2 address`), and an unreadable Banner is
recorded once on the job as `BANNER_PERSONAL_EMAIL_UNREAD`.

To see the codes this Banner actually uses:

```sql
select gtvemal_code, gtvemal_desc from gtvemal order by gtvemal_code;
```

## Endpoints

Unchanged from the ORDS design — the backend swap is invisible to callers:

Three places reach them:

| Screen | Scope |
|---|---|
| Account card → **Mail & proxies** | One student, address editable |
| Directory → selection bar | Any selection, each account posts its own `mail` |
| Jobs → any **live** identity job's report | The students an import, create, edit, rename or migration gave an address |
| Automatically, at the end of a **live import** | The students that import just created |

## Posting automatically after a live import

The import screen carries **Post student email to Banner after live import**, shown
only when this install can reach Banner. Ticking it posts the identities the import
created as the import finishes.

```yaml
banner:
  auto_post_after_import: false   # config.yaml — the checkbox's starting state
```

The checkbox is the operator's answer for that run and overrides the default in
either direction. A **dry run never posts**, whatever is asked or configured.

It runs **before** the AD Connect sync, deliberately: Banner needs nothing from
Entra, a sync cycle takes minutes and can fail, and the point of posting here is
that the addresses reach the system of record without depending on anything
downstream of them. In a staged live import it rides with step 1, where the
accounts are actually made.

Three things it will not do:

- **Fail the import.** By the time this runs the accounts are in AD. Every reason
  not to post — not configured, no student identities, a Banner error — is recorded
  on the job and reported in the activity pane, never raised. A successful import
  must not be reported as a failed request because the SIS was unreachable.
- **Post more than the batch cap.** Above 500 students the rest are left, and the
  job says how many and where to post them from.
- **Write for an operator who may not.** Import and `user.update` are separate
  grants; someone who may create accounts but not change them does not get to write
  the SIS as a side effect.

The outcome is stored on the import job as `banner`, beside `adsync` and
`licensing`, and the post itself is a normal `banner_email_update` job with its own
per-student report.

| Method | Path | Permission |
|---|---|---|
| `GET` | `/api/banner/student-email/status` | `server.view` |
| `POST` | `/api/banner/student-email` | `user.update` (+ `write.execute` to go live) |
| `POST` | `/api/banner/student-email/batch` | `user.update`, typed `CONFIRM`, 500 rows max |

Each call returns a normal Warden job: per-row status, before/after address, and
the usual CSV/JSON reports under `/api/jobs/{job_id}/report/...`.

## Still pending

Confirmed outstanding as of the last session. None of these blocks a dry run; each
blocks trusting a live one.

**From the DBA:**

- **A least-privilege Oracle account.** TEST currently connects as `BANINST1`, the
  Banner owner schema — see *The Oracle account* above for why that should not be
  what reaches production. Grants needed are listed there.
- **`SCH` as the email code** Warden may maintain.
- **The `GOREMAL_DATA_ORIGIN` value** to stamp. `Banner` is what the reference
  statement used; `Warden` would be more truthful about the origin, and either is a
  one-line change in `.env`.
- **The UCID source table.** `BANNER_DB_UCID_*` defaults to `GOBUMAP` on the strength
  of a GUID-shaped sample value, which is inference rather than knowledge of this
  instance. Confirm it before the first fill — `python scripts/check_banner_db.py <id>`
  prints the UCID it resolves, and the wrong table would write the wrong value onto
  every selected account at once.

**From us, once the above land:**

- **A first live run of each path.** Nothing here has written to Banner beyond dry
  runs: single post (account card), batch (Directory selection), post from a job
  report, the opt-in post at the end of a live import, and the UCID fill. A single
  test student on TEST first, then a small batch.
