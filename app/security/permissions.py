"""Permission catalog, role mappings, and the route authorization table.

Authorization lives in one place. Routes are classified here — not with scattered
``if user.is_admin`` checks — so an endpoint that nobody classified is denied by
default instead of being silently public.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# ---------------------------------------------------------------------------
# Permission catalog
# ---------------------------------------------------------------------------

# Read-only
JOB_VIEW = "job.view"
REPORT_VIEW = "report.view"
AUDIT_RUN = "audit.run"
SETTINGS_VIEW = "settings.view"
SERVER_VIEW = "server.view"
SYNC_VIEW = "sync.view"
USER_VIEW = "user.view"
# Browsing the whole directory exposes far more PII than looking one person up,
# so it is separable from USER_VIEW even though both are reader-tier by default.
USER_BROWSE = "user.browse"
# Batch name resolution. Read-only like USER_VIEW, but it resolves a whole roster
# in one call, so it stays separable — and it no longer rides on AUDIT_RUN now
# that the paste list lives in the Users workspace rather than its own.
USER_LOOKUP_BATCH = "user.lookup_batch"
# Searching the on-prem AD Recycle Bin. Read-only like USER_VIEW, but it surfaces
# deleted objects — separable so an install can withhold tombstone reads.
AD_RECYCLE_VIEW = "ad.recycle.view"

# Operator
IMPORT_PREVIEW = "import.preview"
IMPORT_EXECUTE = "import.execute"
USER_UNLOCK = "user.unlock"
USER_PASSWORD_RESET = "user.password_reset"
USER_UPDATE = "user.update"
USER_DISABLE = "user.disable"
# Putting an account back into service. Separate from USER_DISABLE on purpose:
# taking access away and handing it back are different trusts, and an install
# that wants operators to retire accounts may still want a smaller set of people
# deciding which ones come back.
USER_ENABLE = "user.enable"
USER_RENAME = "user.rename"
# Mailing the SSO handout to a chosen set of accounts. Separate from every other
# permission because it is the only one that reaches a person rather than the
# directory: a mis-aimed batch cannot be undone by a second click, and the
# recipients are students, not objects.
NOTIFICATION_SEND = "notification.send"
CLOUD_REMEDIATE = "cloud.remediate"
SYNC_TRIGGER = "sync.trigger"
# Repairing the sync engine itself. Deliberately not SYNC_TRIGGER: starting a
# cycle asks AD Connect to do its ordinary job, while a heal restarts its
# service, rewrites a connector's schema, or flushes an export backlog — one
# engine serving every account in the tenant, with no per-account blast radius
# to limit the damage. Admin-tier for that reason.
SYNC_HEAL = "sync.heal"
AUDIT_EXPORT = "audit.export"
# Downloading the directory as a file. Separate from USER_BROWSE, on the same
# reasoning that separated USER_BROWSE from USER_VIEW: paging a grid and walking
# every account out of the building as a spreadsheet are different disclosures,
# and an install may well want the first without the second.
USER_EXPORT = "user.export"

# "May turn a plan into a change." Unlike every other entry in this catalog it
# gates no route of its own — for almost every mutating feature the dry run and
# the live write are the same endpoint, distinguished by a `dry_run` field the
# client picks, so route-level permission cannot tell the two apart. This one is
# checked once, where the request asks for `dry_run: false`, by the DryRunnable
# base model in app/security/dry_run.py. It is what makes a preview-only account
# possible without splitting seventeen endpoints into preview and live verbs.
WRITE_EXECUTE = "write.execute"

# Downloading a job artifact. Separate from IMPORT_EXECUTE because the two stopped
# meaning the same thing once a role existed that may dry-run an import without
# committing it: student SSO packets carry initial passwords, and "may preview a
# create" must not imply "may read the credentials a real create produced".
ARTIFACT_DOWNLOAD = "artifact.download"

# Administrator
ENTRA_RESTORE = "entra.restore"
# Switching a cloud account back on. Not ENTRA_RESTORE: that pulls an object out
# of the deleted-users recycle bin, which is a heavier thing to be trusted with
# than flipping accountEnabled on an account that is still there.
ENTRA_ENABLE = "entra.enable"
ENTRA_DELETE = "entra.delete"
# Writing an Entra user's on-prem source anchor (hard match). Admin-tier and
# separate from ENTRA_ENABLE: enabling flips a switch on one object, while
# linking decides which AD object owns a cloud identity — aimed at the wrong
# pair it merges two people's accounts, and AD Connect then keeps it that way.
ENTRA_LINK = "entra.link"
# Deleting an on-prem account outright. Admin-tier, and deliberately not
# USER_DISABLE: disable-and-move is reversible and this is not.
AD_DELETE = "ad.delete"
# Restoring a tombstoned on-prem account. Admin-tier — undoing a delete is heavier
# than disabling and brings the object back into sync scope.
AD_RESTORE = "ad.restore"
LICENSE_MANAGE = "license.manage"
SETTINGS_MANAGE = "settings.manage"
ROLE_MANAGE = "role.manage"
SERVER_RESTART = "server.restart"
# Pulling new code from the remote and restarting into it. Deliberately not
# SERVER_RESTART: a restart re-runs the code that is already on disk, and this
# decides *which code that is*. It is the one endpoint in the app that can change
# what every other endpoint does, so it gets its own permission, sits behind a
# typed confirmation, and is Admin-only — the difference between "turn it off and
# on again" and "deploy".
SERVER_UPDATE = "server.update"
JOB_DELETE = "job.delete"

ALL_PERMISSIONS: frozenset[str] = frozenset(
    {
        JOB_VIEW,
        REPORT_VIEW,
        AUDIT_RUN,
        SETTINGS_VIEW,
        SERVER_VIEW,
        SYNC_VIEW,
        USER_VIEW,
        USER_BROWSE,
        USER_LOOKUP_BATCH,
        AD_RECYCLE_VIEW,
        IMPORT_PREVIEW,
        IMPORT_EXECUTE,
        USER_UNLOCK,
        USER_PASSWORD_RESET,
        USER_UPDATE,
        USER_DISABLE,
        USER_ENABLE,
        USER_RENAME,
        NOTIFICATION_SEND,
        CLOUD_REMEDIATE,
        SYNC_TRIGGER,
        SYNC_HEAL,
        AUDIT_EXPORT,
        USER_EXPORT,
        WRITE_EXECUTE,
        ARTIFACT_DOWNLOAD,
        ENTRA_RESTORE,
        ENTRA_ENABLE,
        ENTRA_DELETE,
        ENTRA_LINK,
        AD_DELETE,
        AD_RESTORE,
        LICENSE_MANAGE,
        SETTINGS_MANAGE,
        ROLE_MANAGE,
        SERVER_RESTART,
        SERVER_UPDATE,
        JOB_DELETE,
    }
)

# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------

ROLE_READER = "Warden.Reader"
ROLE_OBSERVER = "Warden.Observer"
ROLE_OPERATOR = "Warden.Operator"
ROLE_ADMIN = "Warden.Admin"

_READER_PERMISSIONS = frozenset(
    {
        JOB_VIEW,
        REPORT_VIEW,
        AUDIT_RUN,
        SETTINGS_VIEW,
        SERVER_VIEW,
        SYNC_VIEW,
        USER_VIEW,
        USER_BROWSE,
        USER_LOOKUP_BATCH,
        AD_RECYCLE_VIEW,
    }
)

# Training mode, as a role. Someone learning Warden opens every workspace an
# Operator does, selects real accounts, builds a real batch and runs it against
# the real directory — and it can only ever be a rehearsal, because WRITE_EXECUTE
# is what turns a plan into a change and this role does not have it.
#
# The point is fidelity: everything short of the write should behave exactly as
# it does for an Operator, because a rehearsal you cannot learn from is not worth
# having. So this role is generous on purpose, and the exclusions below are the
# short list of things that either cannot be rehearsed or would expose somebody
# else's data.
#
# * SYNC_TRIGGER — an AD Connect cycle is a real write with no preview mode at
#   all, so there is nothing here to rehearse.
# * ARTIFACT_DOWNLOAD — worth stating precisely, because the obvious reading is
#   that this blocks a teaching moment. It does not. `document_operation` in
#   app/documents/student_sso.py returns "" for any dry run, so a rehearsal
#   never produces an artifact and there is nothing of *their own* to withhold.
#   What the permission actually guards is other people's *live* jobs, which are
#   visible in shared history at reader tier and whose SSO packets carry real
#   initial passwords. Granting it would teach nothing and expose exactly that.
# * AUDIT_EXPORT — the per-job CSV reports are REPORT_VIEW and stay available, so
#   a learner sees the full output of their own rehearsal. This permission is the
#   bulk index export, which walks everyone's history out of the building.
# * USER_UNLOCK — carries no route today, so granting it would grant nothing
#   now; the objection is what happens later. It has no preview mode to build,
#   so the route that eventually carries it will be a live write with no dry
#   run, and it would arrive already in this role.
# * USER_PASSWORD_RESET — this one does have a route now, and the route does
#   have a dry run, so the original objection no longer applies to it. It stays
#   out anyway, and for a different reason: a rehearsal of a reset shows the
#   operator only what they already chose, so there is nothing here to learn
#   from, while the grant itself is the one in this catalog that stands between
#   a training account and somebody's credentials.
_OBSERVER_PERMISSIONS = _READER_PERMISSIONS | {
    IMPORT_PREVIEW,
    IMPORT_EXECUTE,
    USER_UPDATE,
    USER_DISABLE,
    USER_ENABLE,
    USER_RENAME,
    NOTIFICATION_SEND,
    CLOUD_REMEDIATE,
    ENTRA_ENABLE,
}

_OPERATOR_PERMISSIONS = _OBSERVER_PERMISSIONS | {
    USER_UNLOCK,
    USER_PASSWORD_RESET,
    # The permission the Observer exists to lack: everything above is reachable
    # in dry mode without it, and nothing is reachable in live mode with it
    # missing.
    WRITE_EXECUTE,
    ARTIFACT_DOWNLOAD,
    # Staged live import runs create → sync → license from the browser, so an
    # operator who may import must also be able to trigger the sync it needs.
    SYNC_TRIGGER,
    AUDIT_EXPORT,
    USER_EXPORT,
}

DEFAULT_ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    ROLE_READER: _READER_PERMISSIONS,
    ROLE_OBSERVER: frozenset(_OBSERVER_PERMISSIONS),
    ROLE_OPERATOR: frozenset(_OPERATOR_PERMISSIONS),
    ROLE_ADMIN: ALL_PERMISSIONS,
}

# Short aliases accepted in config and in Entra app-role values.
#
# The argosimporter.* entries are the pre-rename role values. They stay accepted
# so an Entra app registration created before the Warden rename keeps working:
# renaming an app role in Entra does not update role assignments already granted
# to users, so dropping these would lock out every existing operator.
ROLE_ALIASES: dict[str, str] = {
    "reader": ROLE_READER,
    "observer": ROLE_OBSERVER,
    "operator": ROLE_OPERATOR,
    "admin": ROLE_ADMIN,
    "warden.reader": ROLE_READER,
    "warden.observer": ROLE_OBSERVER,
    "warden.operator": ROLE_OPERATOR,
    "warden.admin": ROLE_ADMIN,
    "argosimporter.reader": ROLE_READER,
    "argosimporter.operator": ROLE_OPERATOR,
    "argosimporter.admin": ROLE_ADMIN,
}


def normalize_role(value: str) -> str:
    """Map an Entra role claim value onto a known Warden role, or "" if unknown."""
    return ROLE_ALIASES.get(str(value or "").strip().lower(), "")


def permissions_for_roles(
    roles: Iterable[str],
    *,
    overrides: dict[str, Any] | None = None,
) -> frozenset[str]:
    """Resolve the effective permission set for a set of normalized roles."""
    table: dict[str, frozenset[str]] = dict(DEFAULT_ROLE_PERMISSIONS)
    for role, names in (overrides or {}).items():
        normalized = normalize_role(role) or str(role)
        if isinstance(names, str):
            names = [names]
        granted = {str(name).strip() for name in (names or []) if str(name).strip()}
        unknown = granted - ALL_PERMISSIONS
        if unknown:
            raise ValueError(
                f"Unknown permissions for role {normalized}: {', '.join(sorted(unknown))}"
            )
        table[normalized] = frozenset(granted)

    effective: set[str] = set()
    for role in roles:
        effective |= table.get(role, frozenset())
    return frozenset(effective)


# ---------------------------------------------------------------------------
# Route classification
# ---------------------------------------------------------------------------

#: No session required. Only a minimal liveness probe and the login endpoints.
ANONYMOUS = "@anonymous"

#: A valid session is required, but no specific permission.
AUTHENTICATED = "@authenticated"

#: (method, path template) -> permission / sentinel.
ROUTE_PERMISSIONS: dict[tuple[str, str], str] = {
    # --- unauthenticated surface (deliberately tiny) ---
    ("GET", "/api/livez"): ANONYMOUS,
    ("GET", "/favicon.ico"): ANONYMOUS,
    ("GET", "/auth/login"): ANONYMOUS,
    ("GET", "/auth/callback"): ANONYMOUS,
    ("GET", "/auth/logout"): ANONYMOUS,
    ("POST", "/auth/logout"): ANONYMOUS,
    # The app shell (CSS/JS/theme files) carries no application data and must
    # load before sign-in so the login redirect can render.
    ("GET", "/static"): ANONYMOUS,
    # --- authenticated, no specific permission ---
    ("GET", "/"): AUTHENTICATED,
    ("GET", "/docs"): AUTHENTICATED,
    ("GET", "/api/health"): AUTHENTICATED,
    ("GET", "/api/auth/me"): AUTHENTICATED,
    # Reading and writing your *own* preferences needs no permission beyond
    # being signed in — there is nothing here to be trusted with. The endpoints
    # take no subject, so there is deliberately no way to read anyone else's.
    ("GET", "/api/preferences/me"): AUTHENTICATED,
    ("PUT", "/api/preferences/me"): AUTHENTICATED,
    # --- server / configuration ---
    ("GET", "/api/health/dependencies"): SERVER_VIEW,
    ("GET", "/api/server/status"): SERVER_VIEW,
    ("POST", "/api/server/restart"): SERVER_RESTART,
    ("GET", "/api/server/update"): SERVER_VIEW,
    ("POST", "/api/server/update"): SERVER_UPDATE,
    ("GET", "/api/server/supervision"): SERVER_VIEW,
    ("GET", "/api/config"): SETTINGS_VIEW,
    # Reader-tier, and therefore readable by every pilot account: the whole
    # install configuration, including SKU ids, OU paths and the AD Connect host.
    # No secrets — those are read from the environment and never enter config.yaml
    # — but it is a real disclosure of how the directory is laid out, and it is a
    # decision rather than an oversight. Move it to SETTINGS_MANAGE if an install
    # wants operators who cannot read the install's shape; the console degrades
    # rather than breaks, since it falls back to defaults for anything it cannot
    # read.
    ("GET", "/api/config/settings"): SETTINGS_VIEW,
    ("PUT", "/api/config/settings"): SETTINGS_MANAGE,
    ("GET", "/api/auth/roles"): ROLE_MANAGE,
    ("POST", "/api/auth/sessions/revoke-all"): ROLE_MANAGE,
    # --- directory reads ---
    ("GET", "/api/ad/users/directory"): USER_BROWSE,
    ("GET", "/api/ad/users/directory/export"): USER_EXPORT,
    # Same shape as a directory browse: a read over the shared scan, grouped.
    ("GET", "/api/ad/users/duplicate-ids"): USER_BROWSE,
    ("GET", "/api/snapshot"): USER_BROWSE,
    # Refreshing is a read of both directories, but an expensive one that
    # every other operator then inherits — so it sits with audit runs.
    ("POST", "/api/snapshot/refresh"): AUDIT_RUN,
    # Moved off AUDIT_RUN when the paste list folded into the Users workspace —
    # it is a batch directory read, not an audit run.
    ("POST", "/api/ad/name-lookup"): USER_LOOKUP_BATCH,
    ("GET", "/api/ad/recycle-bin/status"): AUDIT_RUN,
    ("POST", "/api/ad/recycle-bin/search"): AD_RECYCLE_VIEW,
    ("POST", "/api/ad/recycle-bin/restore"): AD_RESTORE,
    ("GET", "/api/ad/users/search"): USER_VIEW,
    # Quick search. The same capability as the live lookup above — one person,
    # by name or ID — so it carries the same permission rather than a new one.
    # It reads the snapshot instead of the directory, which changes the cost,
    # not who should be allowed to ask.
    ("GET", "/api/directory/find"): USER_VIEW,
    ("GET", "/api/ad/users/detail"): USER_VIEW,
    ("POST", "/api/ad/users/cloud-check"): USER_VIEW,
    ("GET", "/api/ad/users/auth-phone"): USER_VIEW,
    ("POST", "/api/ad/users/auth-phone"): USER_UPDATE,
    ("GET", "/api/ad/test-connection"): SERVER_VIEW,
    ("GET", "/api/ad/discover"): AUDIT_RUN,
    # --- user mutations ---
    ("PUT", "/api/ad/users/edit"): USER_UPDATE,
    ("POST", "/api/ad/users/heal-proxies"): USER_UPDATE,
    ("POST", "/api/ad/users/fill-ucid"): USER_UPDATE,
    ("POST", "/api/ad/users/bulk-heal-proxies"): USER_UPDATE,
    ("POST", "/api/ad/users/rename"): USER_RENAME,
    ("POST", "/api/ad/users/reset-password"): USER_PASSWORD_RESET,
    ("POST", "/api/ad/users/fix-cloud-alias"): USER_UPDATE,
    ("POST", "/api/ad/users/migrate-student-pilot"): USER_UPDATE,
    ("POST", "/api/ad/users/migrate-student-pilot/batch"): USER_UPDATE,
    # Reads Entra and annotates the job; offered to whoever may migrate.
    ("POST", "/api/jobs/{job_id}/verify-pilot-migration"): USER_UPDATE,
    # Add-only EXO alias write, same grant as the cloud alias batch fix it runs through.
    ("POST", "/api/jobs/{job_id}/fix-pilot-aliases"): CLOUD_REMEDIATE,
    ("POST", "/api/ad/users/remove-deleted-object"): ENTRA_DELETE,
    # --- Banner (SIS) student email ---
    # These write to the system of record, not just to AD. Operator-level for
    # consistency with the other user mutations; raise them if the Registrar
    # wants SIS writes held to a higher bar. Both carry a dry run, so an
    # Observer reaches the rehearsal and WRITE_EXECUTE gates the commit.
    ("GET", "/api/banner/student-email/status"): SERVER_VIEW,
    ("POST", "/api/banner/student-email"): USER_UPDATE,
    ("POST", "/api/banner/student-email/batch"): USER_UPDATE,
    ("POST", "/api/ad/users/link-sync-anchor"): ENTRA_LINK,
    # Read-only connector-space query on the sync host — the same trust as
    # reading sync status, not the trust to start a cycle.
    ("POST", "/api/ad/users/diagnose-sync"): SYNC_VIEW,
    # --- outbound mail ---
    ("POST", "/api/notifications/sso-document"): NOTIFICATION_SEND,
    ("POST", "/api/notifications/pilot-migration-notice"): NOTIFICATION_SEND,
    ("GET", "/api/ad/users/create-template"): IMPORT_PREVIEW,
    ("POST", "/api/ad/users/plan-create"): IMPORT_PREVIEW,
    ("POST", "/api/ad/users/create"): IMPORT_EXECUTE,
    # --- sync ---
    ("GET", "/api/ad/sync/status"): SYNC_VIEW,
    ("POST", "/api/ad/sync/wait"): SYNC_VIEW,
    ("POST", "/api/ad/sync"): SYNC_TRIGGER,
    # Reading the engine's state and Entra's provisioning errors — the same
    # trust as the per-account connector-space query, over the whole tenant.
    ("POST", "/api/ad/sync/health"): SYNC_VIEW,
    ("GET", "/api/ad/sync/heal-actions"): SYNC_VIEW,
    # Repairing it is not. A heal restarts the sync service, refreshes a
    # connector schema or writes proxyAddresses on real accounts, so it carries
    # the permission that already means "may act on the sync engine".
    ("POST", "/api/ad/sync/heal"): SYNC_HEAL,
    ("POST", "/api/ad/sync/remediation/analyze"): SYNC_VIEW,
    ("POST", "/api/ad/sync/remediation/plan"): SYNC_VIEW,
    ("POST", "/api/ad/sync/remediation/execute"): SYNC_HEAL,
    # --- audits ---
    ("POST", "/api/ad/audit"): AUDIT_RUN,
    ("POST", "/api/ad/audit/cloud"): AUDIT_RUN,
    ("POST", "/api/ad/audit/cloud-alias"): AUDIT_RUN,
    ("POST", "/api/ad/audit/recycle-bin"): AUDIT_RUN,
    ("POST", "/api/ad/compare"): AUDIT_RUN,
    # --- remediation ---
    ("POST", "/api/ad/remediate"): USER_DISABLE,
    ("POST", "/api/ad/users/delete"): AD_DELETE,
    ("POST", "/api/ad/users/enable"): USER_ENABLE,
    ("POST", "/api/ad/users/enable-cloud"): ENTRA_ENABLE,
    ("POST", "/api/ad/remediate/cloud-alias"): CLOUD_REMEDIATE,
    ("POST", "/api/ad/remediate/cloud"): ENTRA_DELETE,
    ("GET", "/api/ad/remediate/cloud/status"): JOB_VIEW,
    # --- import pipeline ---
    ("POST", "/api/upload"): IMPORT_PREVIEW,
    ("POST", "/api/preview"): IMPORT_PREVIEW,
    ("POST", "/api/preview/paste-list"): IMPORT_PREVIEW,
    ("POST", "/api/import"): IMPORT_EXECUTE,
    # --- jobs ---
    ("GET", "/api/jobs"): JOB_VIEW,
    ("GET", "/api/jobs/stats"): JOB_VIEW,
    ("GET", "/api/jobs/{job_id}"): JOB_VIEW,
    ("GET", "/api/jobs/{job_id}/rows"): JOB_VIEW,
    ("GET", "/api/jobs/{job_id}/banner-candidates"): JOB_VIEW,
    ("GET", "/api/jobs/export"): AUDIT_EXPORT,
    ("GET", "/api/jobs/{job_id}/export"): AUDIT_EXPORT,
    ("GET", "/api/jobs/{job_id}/report/{report_type}"): REPORT_VIEW,
    # Student SSO packets carry initial credentials — not a reader-level download,
    # and no longer an IMPORT_EXECUTE one either: an Observer holds that so it can
    # dry-run a create, and must not inherit the credentials of a real one.
    ("GET", "/api/jobs/{job_id}/artifacts/{artifact_id}"): ARTIFACT_DOWNLOAD,
    ("DELETE", "/api/jobs/{job_id}"): JOB_DELETE,
    ("POST", "/api/jobs/{job_id}/assign-licenses"): LICENSE_MANAGE,
    # Records the outcome of a sync the operator has already been allowed to
    # run, onto the import job it belongs to. SYNC_TRIGGER rather than JOB_VIEW:
    # nobody who could not have caused this sync should be able to write that it
    # happened.
    ("POST", "/api/jobs/{job_id}/adsync"): SYNC_TRIGGER,
    # --- roster licensing ---
    # Reading the tenant's subscriptions exposes what the institution buys and
    # how many seats are left, which is licensing information rather than
    # directory information — so it sits with the permission that spends them.
    ("GET", "/api/licensing/skus"): LICENSE_MANAGE,
    # Reads group membership rules, which is how a licence is actually granted
    # in a group-licensed tenant - the same disclosure class as the SKU list.
    ("GET", "/api/licensing/dynamic-groups"): LICENSE_MANAGE,
    # The preview writes nothing, but it resolves a roster of campus IDs to
    # named accounts and reads their current licenses. That is the same
    # disclosure the assignment makes, minus the seats.
    ("POST", "/api/licensing/roster/preview"): LICENSE_MANAGE,
    ("POST", "/api/licensing/assign"): LICENSE_MANAGE,
    # Writes an on-prem attribute rather than a licence, but what it changes is
    # which licence group an account falls into - so it carries the licensing
    # permission rather than USER_UPDATE, which would let anyone who may edit an
    # account move it between subscriptions.
    ("POST", "/api/licensing/group-move"): LICENSE_MANAGE,
}

#: Routes that additionally require a typed confirmation from the operator.
#: The UI collects the phrase; the API refuses without it regardless of the UI.
DESTRUCTIVE_ROUTES: dict[tuple[str, str], str] = {
    # One endpoint covers both soft-delete and restore, so the phrase is generic.
    ("POST", "/api/ad/remediate/cloud"): "CONFIRM",
    ("POST", "/api/ad/users/remove-deleted-object"): "PURGE",
    ("POST", "/api/ad/users/delete"): "DELETE",
    # Not destructive to the object, destructive to the person's access: the
    # old password is gone the moment this runs, and whoever is mid-session
    # somewhere finds out at the next sign-in. Same gate as the rest.
    ("POST", "/api/ad/users/reset-password"): "RESET",
    ("POST", "/api/ad/recycle-bin/restore"): "RESTORE",
    # Not destructive to the directory — destructive to inboxes. A batch of mail
    # cannot be recalled, so the same typed gate applies, dry run included.
    ("POST", "/api/notifications/sso-document"): "SEND",
    ("POST", "/api/notifications/pilot-migration-notice"): "SEND",
    # Changes the sign-in name, mail and username of every selected student.
    ("POST", "/api/ad/users/migrate-student-pilot/batch"): "MIGRATE",
    ("DELETE", "/api/jobs/{job_id}"): "DELETE",
    # A heal reaches the sync engine every account depends on — a schema
    # refresh, a service restart, an export flush. The phrase is typed for the
    # dry run too: the rehearsal is what the operator reads before agreeing to
    # the real one, and it must name the same action.
    ("POST", "/api/ad/sync/heal"): "HEAL",
    # Not destructive to an account, but it spends seats the institution pays
    # for, across a list nobody reads twice. Same gate as every other batch.
    ("POST", "/api/licensing/assign"): "ASSIGN",
    ("POST", "/api/licensing/group-move"): "ASSIGN",
    ("POST", "/api/ad/sync/remediation/execute"): "HEAL",
    ("POST", "/api/server/restart"): "RESTART",
    ("POST", "/api/server/update"): "UPDATE",
    ("POST", "/api/auth/sessions/revoke-all"): "REVOKE",
    # A batch SIS write is not reversible from inside the app.
    ("POST", "/api/banner/student-email/batch"): "CONFIRM",
}

#: Routes that change something and have no preview mode to offer.
#:
#: WRITE_EXECUTE cannot protect these — there is no `dry_run: false` to catch,
#: because there is no dry run. The only way a preview-only role stays
#: preview-only is by not holding the permissions that gate them, so this table
#: exists to be asserted against ``Warden.Observer`` rather than to be consulted
#: at request time. A new endpoint that writes without a preview belongs here,
#: and the test will say so if its permission is one an Observer holds.
COMMITTING_ROUTES: dict[tuple[str, str], str] = {
    ("POST", "/api/ad/sync"): "Starts a real AD Connect cycle",
    ("POST", "/api/jobs/{job_id}/assign-licenses"): "Consumes tenant licences",
    ("DELETE", "/api/jobs/{job_id}"): "Destroys audit history",
    ("PUT", "/api/config/settings"): "Rewrites config.yaml for everyone",
    ("POST", "/api/server/restart"): "Signs every session out",
    ("POST", "/api/server/update"): "Replaces the running code; no preview exists",
    ("POST", "/api/auth/sessions/revoke-all"): "Signs every session out",
    ("GET", "/api/jobs/export"): "Walks audit history out of the building",
    ("GET", "/api/jobs/{job_id}/export"): "Walks audit history out of the building",
    (
        "GET",
        "/api/jobs/{job_id}/artifacts/{artifact_id}",
    ): "SSO packets carry initial passwords",
    (
        "GET",
        "/api/ad/users/directory/export",
    ): "Walks the whole directory out of the building",
}

#: Path prefixes served as static assets: the app shell, not application data.
ANONYMOUS_PATH_PREFIXES: tuple[str, ...] = ("/static/",)

#: Mounted sub-applications, matched by prefix rather than by exact path.
MOUNT_PREFIXES: tuple[str, ...] = ("/static", "/docs")


def route_permission(method: str, path: str) -> str | None:
    """Return the classification for a route, or None when unclassified (deny)."""
    return ROUTE_PERMISSIONS.get((method.upper(), path))


def confirmation_phrase(method: str, path: str) -> str | None:
    return DESTRUCTIVE_ROUTES.get((method.upper(), path))


# ---------------------------------------------------------------------------
# Request path -> classified route template
# ---------------------------------------------------------------------------


def _template_regex(template: str) -> re.Pattern[str]:
    parts = []
    for segment in template.split("/"):
        if segment.startswith("{") and segment.endswith("}"):
            parts.append(r"[^/]+")
        else:
            parts.append(re.escape(segment))
    return re.compile("^" + "/".join(parts) + "$")


def _build_matchers() -> list[tuple[re.Pattern[str], str]]:
    templates = {path for _, path in ROUTE_PERMISSIONS}
    # Literal paths must win over parameterized ones of the same shape
    # (/api/jobs/export is not a job id).
    ordered = sorted(templates, key=lambda t: (t.count("{"), -len(t)))
    return [(_template_regex(template), template) for template in ordered]


_MATCHERS: list[tuple[re.Pattern[str], str]] | None = None


def match_route_template(path: str) -> str | None:
    """Map a concrete request path onto a classified route template.

    Matching is done against this table rather than the web framework's route
    tree so that authorization never depends on framework internals.
    """
    global _MATCHERS
    if _MATCHERS is None:
        _MATCHERS = _build_matchers()
    for prefix in MOUNT_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return prefix
    for pattern, template in _MATCHERS:
        if pattern.match(path):
            return template
    return None


def unclassified_routes(routes: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Registered (method, path) pairs that carry no authorization decision."""
    return [
        (method, path)
        for method, path in routes
        if (method.upper(), path) not in ROUTE_PERMISSIONS
    ]
