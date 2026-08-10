"""Every sync error the hybrid pipeline can report, in one vocabulary.

Two directories fail in two different places and neither one tells the whole
story. Entra reports **per-object** failures on the user itself
(`onPremisesProvisioningErrors`) — the duplicate proxy address, the UPN that
belongs to somebody else — and knows nothing about why an import crashed. AD
Connect reports **connector-wide** failures on the sync host — a schema mismatch,
a stalled scheduler, unconfirmed exports — and cannot name the accounts sitting
behind them. The tenant alert email ("4 sync errors at the time of last export")
is a count taken from the first while the cause usually lives in the second.

This module turns both into one row shape, each row carrying the reason in
prose and the heal actions that apply to it. Nothing here talks to a directory:
`app.ad.sync.collect_sync_health` and the Graph user list supply the facts, and
`app.services.sync_health_service` applies whatever the operator picks.

The ordering rule that matters: a connector-wide blocker outranks every account
finding underneath it. While an import cannot run, the account errors are a
stale snapshot of the last cycle that did — healing them one by one changes
nothing until the connector is back.
"""

from __future__ import annotations

import re
from typing import Any

# The one piece of shared knowledge between the per-account diagnostic and this
# tenant-wide scan: which errors mean "the ADSyncManagement pipe did not answer".
# Both hit that endpoint, and both used to answer it differently.
from app.transform.sync_diagnose import PIPE_ENDPOINT_MARKERS

SEVERITY_BLOCKER = "blocker"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

SCOPE_CONNECTOR = "connector"
SCOPE_ACCOUNT = "account"

# --- heal action ids -------------------------------------------------------

ACTION_REFRESH_SCHEMA = "refresh_connector_schema"
ACTION_RESTART_SERVICE = "restart_sync_service"
ACTION_ENABLE_SCHEDULER = "enable_sync_scheduler"
ACTION_CONFIRM_EXPORTS = "confirm_pending_exports"
ACTION_FULL_SYNC = "full_sync_cycle"
ACTION_HEAL_PROXIES = "heal_proxies"

#: What each action does, why it is the fix, and what it costs to be wrong.
#:
#: The UI renders this rather than hard-coding button labels, so an action
#: cannot exist on screen without an explanation of what it will run. `scope`
#: decides where it is applied: a connector action runs once on the sync host no
#: matter how many rows are selected, while an account action is applied per row.
#:
#: `delegates_to` names the service that owns the write. Warden already has a
#: reviewed, job-logged proxy heal; a second implementation of it here would be
#: a second thing to keep correct.
HEAL_ACTIONS: dict[str, dict[str, Any]] = {
    ACTION_REFRESH_SCHEMA: {
        "id": ACTION_REFRESH_SCHEMA,
        "label": "Refresh connector schema",
        "scope": SCOPE_CONNECTOR,
        "risk": "medium",
        "summary": (
            "Add the attribute the connector binary is asking for to its inclusion list and "
            "reload the schema from the far end."
        ),
        "detail": (
            "A connector update can ship import code that reads an attribute the stored schema "
            "does not list; every import then dies at the same object count with "
            "stopped-extension-dll-exception. Adding the attribute and refreshing the schema is "
            "the documented repair, and it changes no directory data on either side."
        ),
    },
    ACTION_RESTART_SERVICE: {
        "id": ACTION_RESTART_SERVICE,
        "label": "Restart the ADSync service",
        "scope": SCOPE_CONNECTOR,
        "risk": "medium",
        "summary": "Restart 'Microsoft Azure AD Sync' on the sync host.",
        "detail": (
            "Clears a scheduler whose next run time has drifted into the past and a management "
            "endpoint that has stopped listening. A cycle in flight is aborted — it re-runs on "
            "the next tick — and no directory data is written."
        ),
    },
    ACTION_ENABLE_SCHEDULER: {
        "id": ACTION_ENABLE_SCHEDULER,
        "label": "Re-enable the sync scheduler",
        "scope": SCOPE_CONNECTOR,
        "risk": "medium",
        "summary": "Set-ADSyncScheduler -SyncCycleEnabled $true.",
        "detail": (
            "Scheduled cycles resume. Confirm first that the scheduler was not disabled "
            "deliberately — it is switched off during upgrades and during a staged cutover, and "
            "turning it back on mid-cutover exports whatever the metaverse currently holds."
        ),
    },
    ACTION_CONFIRM_EXPORTS: {
        "id": ACTION_CONFIRM_EXPORTS,
        "label": "Confirm pending exports",
        "scope": SCOPE_CONNECTOR,
        "risk": "medium",
        "summary": "Run Export, then Delta Import, on the connector holding unconfirmed changes.",
        "detail": (
            "Staged changes that were never imported back block provisioning to that connector "
            "entirely: the sync step refuses with 'the target object contains an unconfirmed "
            "change' while the cycle still reports success. The export applies what is already "
            "staged — it stages nothing new — and the delta import confirms it."
        ),
    },
    ACTION_FULL_SYNC: {
        "id": ACTION_FULL_SYNC,
        "label": "Run a full (Initial) sync cycle",
        "scope": SCOPE_CONNECTOR,
        "risk": "medium",
        "summary": "Start-ADSyncSyncCycle -PolicyType Initial.",
        "detail": (
            "Re-evaluates every object rather than only the ones that changed on-prem. This is "
            "what picks up a repair made on the cloud side, which a delta cycle never will. It "
            "is the slow cycle — expect it to run for a while on a directory this size."
        ),
    },
    ACTION_HEAL_PROXIES: {
        "id": ACTION_HEAL_PROXIES,
        "label": "Heal proxy addresses on-prem",
        "scope": SCOPE_ACCOUNT,
        "risk": "medium",
        "summary": "Rewrite proxyAddresses on the on-prem account so the duplicate is gone.",
        "detail": (
            "Runs Warden's existing proxy heal against the AD object named on the row, "
            "preserving x500, SIP and every other non-SMTP entry. Fixing the on-prem value is "
            "the only durable fix for a duplicate-attribute error: edit the cloud object and the "
            "next export writes the conflict straight back."
        ),
        "delegates_to": "user_editor.bulk_heal_proxies",
    },
}

CONNECTOR_ACTIONS = frozenset(
    action_id
    for action_id, action in HEAL_ACTIONS.items()
    if action["scope"] == SCOPE_CONNECTOR
)
ACCOUNT_ACTIONS = frozenset(
    action_id for action_id, action in HEAL_ACTIONS.items() if action["scope"] == SCOPE_ACCOUNT
)

# --- categories ------------------------------------------------------------

CATEGORY_SERVICE_STOPPED = "SERVICE_STOPPED"
CATEGORY_STAGING_MODE = "STAGING_MODE"
CATEGORY_SCHEDULER_DISABLED = "SCHEDULER_DISABLED"
CATEGORY_SCHEDULER_STALLED = "SCHEDULER_STALLED"
CATEGORY_CONNECTOR_DOWN = "CONNECTOR_DOWN"
CATEGORY_SCHEMA_ATTRIBUTE = "SCHEMA_ATTRIBUTE_MISSING"
CATEGORY_RUN_ERRORS = "RUN_ERRORS"
CATEGORY_PENDING_EXPORTS = "PENDING_EXPORTS"
CATEGORY_DUPLICATE_PROXY = "DUPLICATE_PROXY_ADDRESS"
CATEGORY_DUPLICATE_UPN = "DUPLICATE_UPN"
CATEGORY_DUPLICATE_ATTRIBUTE = "DUPLICATE_ATTRIBUTE"
CATEGORY_INVALID_VALUE = "INVALID_ATTRIBUTE_VALUE"
CATEGORY_LARGE_OBJECT = "LARGE_ATTRIBUTE"
CATEGORY_FEDERATED_DOMAIN = "FEDERATED_DOMAIN_CHANGE"
CATEGORY_SOFT_MATCH = "INVALID_SOFT_MATCH"
CATEGORY_DELETION_ACCESS_VIOLATION = "DELETION_ACCESS_VIOLATION"
CATEGORY_OBJECT_ERROR = "OBJECT_SYNC_ERROR"
CATEGORY_READ_ERROR = "CHECK_DID_NOT_RUN"

#: How each section of the sync-host read is named when it could not answer.
_READ_SECTIONS = {
    "RunHistory": (
        "run history",
        "Connector run results are how a failing export is seen at all. Without them the "
        "scan cannot tell a healthy connector from one ending every cycle in "
        "completed-export-errors, and it will report the engine as clean.",
        "Run Get-ADSyncRunProfileResult locally in an elevated PowerShell on the sync host to "
        "see the error in full.",
    ),
    "ConnectorStatistics": (
        "connector statistics",
        "Staged-but-unconfirmed changes are read from here. Without them an export backlog "
        "blocking provisioning to this connector is invisible.",
        "Run Get-ADSyncConnectorStatistics locally in an elevated PowerShell to see the error "
        "in full.",
    ),
    "EventLog": (
        "the Application event log",
        "The run result names the failure class; only the event names the cause. Without the "
        "log a crashed import cannot say which attribute the connector schema is missing, so "
        "the schema repair cannot be pre-filled.",
        "Confirm the bind account may read the Application log on the sync host (membership in "
        "Event Log Readers), then re-run the scan.",
    ),
}

# Run results meaning the connector could not run at all — the same set
# `app.transform.sync_diagnose` treats as decisive for a single object, and for
# the same reason: while one is true, nothing syncs for anyone.
_CONNECTOR_DOWN_RESULTS = {
    "stopped-server-down",
    "stopped-extension-dll-exception",
    "stopped-extension-dll-load",
    "stopped-extension-dll-timeout",
    "stopped-connectivity",
    "stopped-authentication",
    "stopped-connection-failure",
}

_CLEAN_RUN_RESULTS = {"success", "completed-no-objects"}

#: Event 109 and friends name the attribute in the message. Pulling it out is
#: what turns "refresh the schema" into an action that can be run unattended —
#: `Add-ADSyncConnectorAttributeInclusion` needs the attribute by name.
_SCHEMA_ATTRIBUTE_PATTERN = re.compile(
    r"schema could not get attribute\s+['\"]?([A-Za-z0-9_-]+)", re.IGNORECASE
)


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return bool(value)


def _row(
    *,
    category: str,
    scope: str,
    severity: str,
    details: str,
    reason: str,
    heal_actions: list[str],
    manual_steps: list[str] | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """One finding, in the shape the audit grid and the CSV report already read.

    `details` is the one-line answer the grid shows; `reason` is the paragraph
    the inspector shows. They are separate fields rather than one truncated
    string because the grid column and the export both want the short form and
    the operator deciding whether to run a heal wants the long one.
    """
    row: dict[str, Any] = {
        "category": category,
        "scope": scope,
        "severity": severity,
        "details": details,
        "reason": reason,
        "heal_actions": heal_actions,
        "recommended_action": heal_actions[0] if heal_actions else "",
        "manual_steps": manual_steps or [],
        # The tray only offers a heal for rows that have one; everything else is
        # a finding to read, not a row to act on.
        "actionable": bool(heal_actions),
    }
    row.update({key: value for key, value in fields.items() if value not in (None, "")})
    row.setdefault("audit_row_key", f"{category}:{row.get('distinguished_name') or row.get('cloud_id') or row.get('connector') or category}")
    return row


# ---------------------------------------------------------------------------
# Connector-side findings (AD Connect, read on the sync host)
# ---------------------------------------------------------------------------


def schema_attribute_from_events(events: list[dict[str, Any]]) -> tuple[str, str]:
    """The attribute a crashed connector is asking for, and the message proving it.

    Returns ("", "") when no event names one — in which case the schema refresh
    is still offered, it just cannot pre-fill the attribute and the operator has
    to name it.
    """
    for event in events:
        message = str((event or {}).get("Message") or "")
        match = _SCHEMA_ATTRIBUTE_PATTERN.search(message)
        if match:
            return match.group(1), message.strip()
    return "", ""


def _scheduler_findings(payload: dict[str, Any]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    service = str(payload.get("AdSyncServiceStatus") or "").strip()
    if service and service.lower() not in {"running", ""}:
        findings.append(
            _row(
                category=CATEGORY_SERVICE_STOPPED,
                scope=SCOPE_CONNECTOR,
                severity=SEVERITY_BLOCKER,
                details=f"ADSync service reports '{service}'",
                reason=(
                    f"The 'Microsoft Azure AD Sync' service on {payload.get('RunHost') or 'the sync host'} "
                    f"is '{service}'. Nothing imports, synchronizes or exports while it is down, and "
                    "the per-object management endpoint it hosts stops answering too — so account-level "
                    "diagnosis is unavailable until it is back."
                ),
                heal_actions=[ACTION_RESTART_SERVICE],
                connector="",
                display_name=f"ADSync service on {payload.get('RunHost') or 'sync host'}",
            )
        )

    if _truthy(payload.get("StagingModeEnabled")):
        findings.append(
            _row(
                category=CATEGORY_STAGING_MODE,
                scope=SCOPE_CONNECTOR,
                severity=SEVERITY_BLOCKER,
                details="Staging mode is on — this server never exports",
                reason=(
                    "This server imports and synchronizes but exports nothing, so no change "
                    "reaches Entra however many cycles run. Warden will not switch staging mode "
                    "off: on a pair of sync servers, exactly one is meant to be staged, and "
                    "turning the wrong one live exports a second copy of the whole directory."
                ),
                heal_actions=[],
                manual_steps=[
                    "Confirm which server is the active one for this tenant.",
                    "If this is the active server, clear staging mode in the AD Connect wizard "
                    "(Configure → Configure staging mode) and re-run the scan.",
                    "If it is the standby, run the sync from the active server instead.",
                ],
                display_name="AD Connect staging mode",
            )
        )

    if "SyncCycleEnabled" in payload and not _truthy(payload.get("SyncCycleEnabled")):
        findings.append(
            _row(
                category=CATEGORY_SCHEDULER_DISABLED,
                scope=SCOPE_CONNECTOR,
                severity=SEVERITY_BLOCKER,
                details="Scheduled sync cycles are disabled",
                reason=(
                    "Set-ADSyncScheduler reports SyncCycleEnabled = False. Manual cycles still "
                    "run, so a hand-triggered sync looks fine while nothing happens between "
                    "them — which is exactly how an export backlog builds up unnoticed."
                ),
                heal_actions=[ACTION_ENABLE_SCHEDULER],
                display_name="AD Connect scheduler",
            )
        )
    elif _truthy(payload.get("SchedulerOverdue")):
        overdue = str(payload.get("NextSyncCycleStartTimeInUTC") or "unknown")
        findings.append(
            _row(
                category=CATEGORY_SCHEDULER_STALLED,
                scope=SCOPE_CONNECTOR,
                severity=SEVERITY_WARNING,
                details=f"Next cycle was due at {overdue} and has not run",
                reason=(
                    f"The scheduler's next run time ({overdue} UTC) is in the past. The timer has "
                    "stopped advancing rather than the cycle being slow — a state a failed import "
                    "leaves behind, and one a service restart resets."
                ),
                heal_actions=[ACTION_RESTART_SERVICE],
                display_name="AD Connect scheduler",
            )
        )
    return findings


def _step_counters(connector: dict[str, Any], profile: str) -> str:
    """Whatever the run's step results say about how many objects failed.

    Collected by property-name pattern on the sync host rather than from a fixed
    list, because the counter names differ by AD Connect version — and a wrong
    guess reports zero rather than failing, which is the mistake this whole
    correction is about.
    """
    parts: list[str] = []
    for step in connector.get("RunSteps") or []:
        if not isinstance(step, dict) or str(step.get("RunProfile") or "") != profile:
            continue
        counters = step.get("Counters")
        if isinstance(counters, dict):
            parts.extend(f"{key} {value}" for key, value in counters.items() if value)
    return ", ".join(dict.fromkeys(parts))


def _connectors_with_read_error(payload: dict[str, Any], section: str) -> set[str]:
    return {
        str(item.get("Connector") or "")
        for item in (payload.get("ReadErrors") or [])
        if isinstance(item, dict) and str(item.get("Section") or "") == section
    }


def _connector_findings(payload: dict[str, Any]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    events = [item for item in (payload.get("Events") or []) if isinstance(item, dict)]
    attribute, event_message = schema_attribute_from_events(events)
    unread = _connectors_with_read_error(payload, "RunHistory")

    for connector in payload.get("Connectors") or []:
        if not isinstance(connector, dict):
            continue
        name = str(connector.get("Name") or "?")

        runs = [item for item in (connector.get("Runs") or []) if isinstance(item, dict)]

        # An empty run list with no error behind it is not "this connector has
        # never run" — AD Connect keeps run history for every connector it has,
        # and a cycle fires every 30 minutes. It means the read returned nothing
        # *quietly*, which a remote session can do: the cmdlet reaches the engine
        # through a local named pipe, and a WinRM network logon can be given an
        # empty answer rather than an error. Silence here would restore the exact
        # false-clean this whole feature was corrected for, one level further in.
        if not runs and name not in unread:
            findings.append(
                _row(
                    category=CATEGORY_READ_ERROR,
                    scope=SCOPE_CONNECTOR,
                    severity=SEVERITY_WARNING,
                    details=f"No run history returned for '{name}'",
                    reason=(
                        f"AD Connect returned an empty run history for '{name}' and reported no "
                        "error doing it. A connector that exists has run history — a scheduled "
                        "cycle writes to it every 30 minutes — so an empty answer means the read "
                        "was refused silently rather than that nothing has run. The usual cause "
                        "is the session: these results come from a local named pipe on the sync "
                        "host, and a WinRM network logon can be handed nothing instead of a "
                        "refusal. Whatever a failing export is doing on this connector is "
                        "invisible while this is true."
                    ),
                    heal_actions=[],
                    manual_steps=[
                        "Run Get-ADSyncRunProfileResult on the sync host itself, in an elevated "
                        "PowerShell, and compare: if it answers there and not here, the "
                        "difference is the remote session, not permissions.",
                        "Set adsync.execution: local and run Warden on the sync host, or try "
                        "adsync.winrm_authentication: CredSSP — CredSSP gives the target a full "
                        "logon rather than a network one, which is what this endpoint wants. "
                        "CredSSP must be enabled on both ends and delegates reusable credentials "
                        "to the sync host, so weigh that before turning it on.",
                    ],
                    audit_row_key=f"{CATEGORY_READ_ERROR}:EmptyRunHistory:{name}",
                    connector=name,
                    display_name=f"Check skipped: run history for '{name}'",
                )
            )

        seen: set[str] = set()
        for run in runs:
            if not isinstance(run, dict):
                continue
            result = str(run.get("Result") or "").strip()
            if not result or result.lower() in _CLEAN_RUN_RESULTS or result in seen:
                continue
            seen.add(result)
            profile = str(run.get("RunProfile") or "?")
            started = str(run.get("StartDate") or "unknown time")

            if result.lower() in _CONNECTOR_DOWN_RESULTS:
                if result.lower() == "stopped-extension-dll-exception" and (attribute or event_message):
                    named = f"'{attribute}'" if attribute else "an attribute"
                    findings.append(
                        _row(
                            category=CATEGORY_SCHEMA_ATTRIBUTE,
                            scope=SCOPE_CONNECTOR,
                            severity=SEVERITY_BLOCKER,
                            details=f"'{name}' import crashes — schema is missing {named}",
                            reason=(
                                f"{profile} on '{name}' ended {result} at {started}, and the "
                                f"Application log names the cause: the connector's import code "
                                f"asks for {named}, which is not in the connector's stored schema. "
                                "Every import dies at the same object count until the schema "
                                "lists it. This is what an Agent Updater connector update leaves "
                                "behind when the schema is not refreshed with it."
                                + (f" Event text: {event_message[:400]}" if event_message else "")
                            ),
                            heal_actions=[ACTION_REFRESH_SCHEMA, ACTION_RESTART_SERVICE],
                            connector=name,
                            schema_attribute=attribute,
                            display_name=name,
                            run_profile=profile,
                            run_result=result,
                            occurred_at=started,
                        )
                    )
                    continue
                findings.append(
                    _row(
                        category=CATEGORY_CONNECTOR_DOWN,
                        scope=SCOPE_CONNECTOR,
                        severity=SEVERITY_BLOCKER,
                        details=f"'{name}' cannot run ({result})",
                        reason=(
                            f"{profile} on '{name}' ended {result} at {started} — the run did not "
                            "start, or could not reach the far end. While this is true nothing "
                            "syncs for anyone, and the account errors below are a snapshot of the "
                            "last cycle that did run. Error Code 78 with a tracking ID is "
                            "service-side and belongs in a support case; a connectivity or "
                            "authentication result is local."
                        ),
                        heal_actions=[ACTION_RESTART_SERVICE],
                        manual_steps=[
                            "Read the Application event log on the sync host (source ADSync) for "
                            "the failure behind this result.",
                            "Confirm outbound TLS to login.microsoftonline.com and the sync "
                            "service account's credentials are still valid.",
                        ],
                        connector=name,
                        display_name=name,
                        run_profile=profile,
                        run_result=result,
                        occurred_at=started,
                    )
                )
                continue

            is_export = "export" in profile.lower() or "export" in result.lower()
            # How many of the runs read carry this same result, and how many of
            # those runs there were. "Every export in the last 10 cycles" is a
            # different problem from "one export last Tuesday", and the run list
            # is the only place that distinction exists.
            same_result = sum(
                1
                for other in runs
                if isinstance(other, dict) and str(other.get("Result") or "").strip() == result
            )
            same_profile = sum(
                1
                for other in runs
                if isinstance(other, dict)
                and str(other.get("RunProfile") or "").strip() == profile
            )
            recurrence = (
                f" This is not a one-off: {same_result} of the last {same_profile} "
                f"{profile} run(s) read ended the same way."
                if same_result > 1
                else ""
            )
            counters = _step_counters(connector, profile)
            counted = (
                f" The run step reports {counters}."
                if counters
                else ""
            )
            findings.append(
                _row(
                    category=CATEGORY_RUN_ERRORS,
                    scope=SCOPE_CONNECTOR,
                    severity=SEVERITY_BLOCKER if is_export else SEVERITY_WARNING,
                    details=(
                        f"{profile} on '{name}' ended {result}"
                        + (f" ({same_result}× in the last {same_profile})" if same_result > 1 else "")
                    ),
                    reason=(
                        f"{profile} on '{name}' finished {result} at {started}. A "
                        "'completed-*-errors' result means the run itself worked and individual "
                        "objects failed — those per-object failures are the sync errors the "
                        "tenant alert counts, and this row is the connector-side half of them."
                        + (
                            " An export error is what a change that cannot be applied looks like: "
                            "the object stays as it was and the cycle still reports success."
                            if is_export
                            else ""
                        )
                        + counted
                        + recurrence
                        + " The account rows in this report name the objects Entra is refusing, "
                        "when Entra has recorded them against the object; a count here larger than "
                        "the account rows below usually means the failing objects are groups or "
                        "contacts, or that the error is recorded only in the connector space."
                    ),
                    heal_actions=[],
                    manual_steps=[
                        f"Open Synchronization Service Manager on the sync host, select the "
                        f"'{name}' run, and read the per-object errors.",
                    ],
                    # One connector can end several distinct run profiles badly,
                    # and the grid keys its selection on this — a key of
                    # category+connector would tick both rows as one.
                    audit_row_key=f"{CATEGORY_RUN_ERRORS}:{name}:{profile}:{result}",
                    connector=name,
                    display_name=name,
                    run_profile=profile,
                    run_result=result,
                    occurred_at=started,
                )
            )

        try:
            pending = int(connector.get("PendingExports", -1))
        except (TypeError, ValueError):
            pending = -1
        if pending > 0:
            findings.append(
                _row(
                    category=CATEGORY_PENDING_EXPORTS,
                    scope=SCOPE_CONNECTOR,
                    severity=SEVERITY_WARNING,
                    details=f"'{name}' holds {pending} unconfirmed change(s)",
                    reason=(
                        f"{pending} change(s) are staged on '{name}' and have not been imported "
                        "back to confirm them. Until they are, the sync step cannot persist "
                        "anything new to that connector — provisioning fails with 'the target "
                        "object contains an unconfirmed change' while the cycle still reports "
                        "success. A backlog that clears itself on the next cycle is normal; one "
                        "that survives several is not."
                    ),
                    heal_actions=[ACTION_CONFIRM_EXPORTS, ACTION_FULL_SYNC],
                    connector=name,
                    display_name=name,
                    pending_exports=pending,
                )
            )
    return findings


def _pipe_endpoint_steps(payload: dict[str, Any]) -> tuple[str, list[str]]:
    """Why the ADSyncManagement pipe refused *this* session, and what fixes it.

    Several ADSync cmdlets — `Get-ADSyncRunProfileResult` and
    `Get-ADSyncCSObject` among them — reach the sync engine through a local WCF
    named pipe, while `Get-ADSyncScheduler` and `Get-ADSyncConnector` read the
    sync database directly. So the scan can list connectors and still be refused
    their run history, and the difference is the endpoint, not permissions.

    ADSyncAdmins membership does not fix it, which `sync_diagnose` has said since
    it was written and this module said the opposite of on its first outing. The
    causes are: the service is not running, the session is not elevated, or a
    pending AD Connect upgrade has left the endpoint down until a restart.
    """
    elevated = payload.get("Elevated")
    service = str(payload.get("AdSyncServiceStatus") or "").strip()
    run_as = str(payload.get("RunAs") or "the bind account")
    host = str(payload.get("RunHost") or "the sync host")

    if service and service.lower() not in {"running", ""}:
        return (
            f"The ADSync service on {host} reports '{service}', so the management endpoint it "
            "hosts is not listening.",
            [f"Start the 'Microsoft Azure AD Sync' service on {host}, then re-run the scan."],
        )
    if elevated is False:
        return (
            f"This session ({run_as} on {host}) is not elevated, and the endpoint refuses an "
            "unelevated caller. Over WinRM a session is elevated only when the connecting "
            "account is a local administrator on the sync host — which is why the same cmdlet "
            "works when you run it there by hand and fails from here. This is not an "
            "ADSyncAdmins problem: that group governs the cmdlets reading the sync database, "
            "which are the ones that did answer.",
            [
                f"Make Warden's bind account a local administrator on {host}, or run Warden on "
                "the sync host with adsync.execution: local.",
                "Repairs that drive the sync engine (run profiles, sync cycles, schema refresh) "
                "go through this same endpoint, so expect them to fail the same way until it "
                "answers for this session.",
            ],
        )
    # Elevated and still refused. Elevation was the obvious explanation and the
    # session's own token has ruled it out, so what is left between "answers on
    # the host" and "fails from here" is the *kind* of logon: WinRM authenticates
    # as a network logon, and this endpoint wants a full one.
    return (
        f"The sync database answered on {host} and this session ({run_as}) is elevated, so "
        "neither the account nor its rights are the problem — only the ADSyncManagement pipe "
        "refused the call. What is left is the kind of logon: WinRM authenticates as a network "
        "logon and this endpoint wants a full one, which is why the same cmdlet answers when it "
        "is run on the host by hand. ADSyncAdmins does not govern it either — those cmdlets read "
        "the sync database, and they are the ones that did answer.",
        [
            f"Best for a remote Warden: register a RunAs session configuration on {host} —"
            " Register-PSSessionConfiguration -Name WardenSync -RunAsCredential MVSU\\svc-warden"
            " -ShowSecurityDescriptorUI — then set adsync.winrm_configuration_name:"
            " WardenSync. Commands run under that stored account with a full logon, which is"
            " what this endpoint wants, and no credential is delegated from here.",
            f"Or run Warden on {host} with adsync.execution: local. Nothing crosses WinRM then.",
            "Or set adsync.winrm_authentication: CredSSP, which also gives the target a full "
            "logon. It has to be enabled on both ends (Enable-WSManCredSSP -Role Client "
            f"-DelegateComputer {host} on this machine, -Role Server on {host}) and it delegates "
            "reusable credentials to the sync host — the weakest of the three for that reason.",
            f"If Get-ADSyncRunProfileResult also fails locally on {host} in an elevated "
            "PowerShell, the session is not the cause at all: restart the 'Microsoft Azure AD "
            "Sync' service, which a pending AD Connect upgrade leaves the endpoint down until.",
            "Until one of those, the repairs that drive the sync engine — run profiles, sync "
            "cycles, schema refresh — go through this same endpoint and will fail the same way. "
            "Synchronization Service Manager on the host runs them in the meantime.",
        ],
    )


def _read_error_findings(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Checks that did not run, reported as findings rather than as silence.

    This is the correction to the bug that shipped first: each section of the
    sync-host script caught its own failure and moved on, so a run-history call
    the bind account was not allowed to make produced an empty list, no finding,
    and a green "0 engine finding(s)" at an install whose every export was
    failing. A check that could not run is not a check that passed, and the
    difference has to be on screen.
    """
    findings: list[dict[str, Any]] = []
    # Grouped by (section, error) rather than deduplicated by it: two connectors
    # refused by the same endpoint are one problem, but a row that named only
    # whichever failed first read as though the other one had been checked.
    grouped: dict[tuple[str, str], list[str]] = {}
    for item in payload.get("ReadErrors") or []:
        if not isinstance(item, dict):
            continue
        key = (str(item.get("Section") or "").strip(), str(item.get("Error") or "").strip())
        connector = str(item.get("Connector") or "").strip()
        names = grouped.setdefault(key, [])
        if connector and connector not in names:
            names.append(connector)

    for (section, error), connectors in grouped.items():
        connector = connectors[0] if connectors else ""
        label, why, action = _READ_SECTIONS.get(
            section,
            (
                section or "a sync-host check",
                "This check could not run, so anything it would have found is missing from "
                "these results.",
                "Re-run the scan; if it persists, run the equivalent cmdlet on the sync host to "
                "see the error in full.",
            ),
        )
        if len(connectors) > 1:
            where = " on " + ", ".join(f"'{item}'" for item in connectors)
        elif connector:
            where = f" on '{connector}'"
        else:
            where = ""

        # The named-pipe failure has three causes with three different fixes, and
        # "check ADSyncAdmins" is none of them — the generic advice above was
        # wrong for exactly the error this install hit.
        steps = [action]
        cause = ""
        if any(marker in error.lower() for marker in PIPE_ENDPOINT_MARKERS):
            cause, steps = _pipe_endpoint_steps(payload)

        findings.append(
            _row(
                category=CATEGORY_READ_ERROR,
                scope=SCOPE_CONNECTOR,
                severity=SEVERITY_WARNING,
                details=f"Could not read {label}{where}",
                reason=(
                    f"Reading {label}{where} failed: {error} {cause} {why} Treat the findings "
                    "below as incomplete — this is not a clean result."
                ),
                heal_actions=[],
                manual_steps=steps,
                audit_row_key=f"{CATEGORY_READ_ERROR}:{section}:{'|'.join(connectors)}",
                connector=", ".join(connectors),
                display_name=f"Check skipped: {label}",
            )
        )
    return findings


def connector_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Every connector-wide finding the sync host's state supports."""
    return [
        *_read_error_findings(payload),
        *_scheduler_findings(payload),
        *_connector_findings(payload),
    ]


# ---------------------------------------------------------------------------
# Account-side findings (Entra's own onPremisesProvisioningErrors)
# ---------------------------------------------------------------------------


def _normalize(value: Any) -> str:
    return str(value or "").strip().lower().replace(" ", "").replace("_", "")


def classify_provisioning_error(error: dict[str, Any]) -> dict[str, Any]:
    """Name one Entra provisioning error, in the terms an operator can act on.

    Entra's own wording ("PropertyConflict", "AttributeValueMustBeUnique") names
    the rule that was broken, not what to do about it, and the property it blames
    is the one it was writing rather than the one that is wrong. This maps the
    documented pairs onto a reason and the heal that actually clears them.
    """
    category = _normalize(error.get("category"))
    prop = _normalize(error.get("propertyCausingError"))
    value = str(error.get("value") or "").strip()
    quoted = f" ('{value}')" if value else ""

    if prop == "proxyaddresses":
        return {
            "category": CATEGORY_DUPLICATE_PROXY,
            "severity": SEVERITY_BLOCKER,
            "details": f"Duplicate proxy address{quoted}",
            "reason": (
                f"Entra refused this account's proxyAddresses because {value or 'one of the addresses'} "
                "is already held by another object in the tenant — often a leftover mailbox, a "
                "contact, or an account that was deleted on-prem but is still in the recycle bin. "
                "The export fails on the whole attribute, so none of the account's addresses are "
                "updated, and every cycle retries and fails the same way. Fix it on-prem: the "
                "cloud object is a copy, and editing it there is overwritten on the next export."
            ),
            "heal_actions": [ACTION_HEAL_PROXIES, ACTION_FULL_SYNC],
            "manual_steps": [
                "Find the other holder of the address (Users → search the address; check the "
                "Entra recycle bin for a soft-deleted match).",
                "Remove the address from whichever object should not have it, then re-run the heal.",
            ],
        }

    if prop in {"userprincipalname", "onpremisesuserprincipalname"}:
        return {
            "category": CATEGORY_DUPLICATE_UPN,
            "severity": SEVERITY_BLOCKER,
            "details": f"UPN already in use{quoted}",
            "reason": (
                f"The userPrincipalName {value or 'on this account'} is already held by a different "
                "Entra object, so the export cannot apply it. Entra keeps the account on its "
                "previous UPN — commonly the @onmicrosoft.com fallback — which is why sign-in and "
                "mail routing look wrong for exactly the people in this list. Warden will not "
                "rewrite a UPN automatically: which of the two accounts should keep it is a "
                "decision about people, not attributes."
            ),
            "heal_actions": [],
            "manual_steps": [
                "Look the value up in Users to see which two accounts claim it.",
                "If the other holder is stale, remove or rename it, then run a full sync cycle.",
                "If this account's UPN is the wrong one, correct it on-prem with Users → Rename.",
            ],
        }

    if category in {"largeobject", "objecttoolarge"} or prop == "objectsize":
        return {
            "category": CATEGORY_LARGE_OBJECT,
            "severity": SEVERITY_WARNING,
            "details": "Object exceeds the export size limit",
            "reason": (
                "The object carries more attribute data than Entra accepts in one export — "
                "usually hundreds of accumulated proxyAddresses, or a very large group "
                "membership. Trim the on-prem object; nothing about it will export until it fits."
            ),
            "heal_actions": [ACTION_HEAL_PROXIES],
            "manual_steps": [
                "Review proxyAddresses on the on-prem account and remove addresses that are no "
                "longer routed.",
            ],
        }

    if category in {"federateddomainchange", "federateddomainchangeerror"}:
        return {
            "category": CATEGORY_FEDERATED_DOMAIN,
            "severity": SEVERITY_WARNING,
            "details": "UPN suffix moved between a federated and a managed domain",
            "reason": (
                "The account's UPN suffix changed from a federated domain to a managed one (or "
                "back). Entra blocks the change on export because the authentication method for "
                "the account would change with it. It clears once the account is updated through "
                "the supported path rather than by a straight attribute write."
            ),
            "heal_actions": [],
            "manual_steps": [
                "Confirm the intended domain and its federation state.",
                "Update the UPN with Set-MsolUserPrincipalName / Update-MgUser against the cloud "
                "object, then re-run a full sync cycle.",
            ],
        }

    if category in {"invalidsoftmatch", "softmatch"}:
        return {
            "category": CATEGORY_SOFT_MATCH,
            "severity": SEVERITY_BLOCKER,
            "details": "Soft match refused — anchor belongs to another object",
            "reason": (
                "AD Connect tried to match this on-prem object to an existing cloud account by "
                "mail or proxy address, and Entra refused because that cloud account already "
                "carries a different source anchor. The result is a second, unsynced cloud "
                "account for the same person. Hard-matching the right pair (Users → Cloud → Link "
                "to AD) is the repair; a delta cycle will not re-try the match on its own."
            ),
            "heal_actions": [ACTION_FULL_SYNC],
            "manual_steps": [
                "Open the account in Users → Cloud and read the sync link state.",
                "If the anchors disagree, use Link to AD to write the anchor AD Connect exports, "
                "then run a full (Initial) cycle.",
            ],
        }

    error_blob = " ".join(
        str(error.get(key) or "")
        for key in ("category", "propertyCausingError", "value", "errorDetail", "error_detail")
    ).lower()
    if any(
        marker in error_blob
        for marker in (
            "deletion access violation",
            "recovered from the recycle bin",
            "recovered from recycle bin",
            "object has been recovered",
        )
    ):
        return {
            "category": CATEGORY_DELETION_ACCESS_VIOLATION,
            "severity": SEVERITY_BLOCKER,
            "details": "Deletion access violation — Entra object recovered too early",
            "reason": (
                "AD Connect staged a deletion export, but the Entra object was restored from the "
                "recycle bin before the export could confirm. Entra blocks the deletion until the "
                "cloud object is removed again and sync completes — restoring from the recycle bin "
                "a second time repeats the failure. Use Sync health → Guide repair to choose whether "
                "the account should exist and whether on-prem should stay disabled for license "
                "retention."
            ),
            "heal_actions": [],
            "manual_steps": [
                "Open Sync health, select this row, and use Guide repair.",
                "Do not restore from the Entra recycle bin until AD Connect confirms the deletion.",
            ],
        }

    if category in {"propertyconflict", "duplicateattributes", "attributevaluemustbeunique"}:
        name = str(error.get("propertyCausingError") or "an attribute")
        return {
            "category": CATEGORY_DUPLICATE_ATTRIBUTE,
            "severity": SEVERITY_BLOCKER,
            "details": f"Duplicate value on {name}{quoted}",
            "reason": (
                f"Entra requires {name} to be unique across the tenant and another object already "
                f"holds {value or 'this value'}. The export fails on the attribute and retries "
                "every cycle. The duplicate has to be removed from whichever object should not "
                "have it — on-prem, so the next export does not put it back."
            ),
            "heal_actions": [],
            "manual_steps": [
                f"Search Users for {value or 'the conflicting value'} to find the other holder.",
                "Clear it there, then run a full (Initial) sync cycle.",
            ],
        }

    if category in {"propertyvalidationfailure", "datavalidationfailure"}:
        name = str(error.get("propertyCausingError") or "an attribute")
        return {
            "category": CATEGORY_INVALID_VALUE,
            "severity": SEVERITY_BLOCKER,
            "details": f"{name} holds a value Entra rejects{quoted}",
            "reason": (
                f"Entra rejected the value on {name}: it fails a format rule — an unroutable "
                "domain suffix, a character Entra does not accept, or a length limit. The on-prem "
                "value has to be corrected; the cloud object simply keeps the last value that "
                "passed."
            ),
            "heal_actions": [],
            "manual_steps": [
                f"Open the account in Users and correct {name} on the on-prem object.",
                "Run a full (Initial) sync cycle so the corrected value is re-evaluated.",
            ],
        }

    detail = str(error.get("propertyCausingError") or error.get("category") or "unspecified")
    return {
        "category": CATEGORY_OBJECT_ERROR,
        "severity": SEVERITY_WARNING,
        "details": f"Entra reported a sync error on {detail}",
        "reason": (
            f"Entra recorded a provisioning error Warden does not have a specific reading for "
            f"(category '{error.get('category') or 'unknown'}', property "
            f"'{error.get('propertyCausingError') or 'unknown'}'{quoted}). The raw error is on "
            "the row so it can be searched against Microsoft's sync-error reference."
        ),
        "heal_actions": [],
        "manual_steps": [
            "Search the category above in Microsoft's 'Troubleshoot object synchronization' "
            "reference, then re-run the scan once the on-prem value is corrected.",
        ],
    }


def account_rows(
    users: list[dict[str, Any]],
    *,
    object_type: str = "USER",
) -> list[dict[str, Any]]:
    """One row per provisioning error Entra holds — an object can carry several.

    `object_type` is what keeps a group's duplicate address from being offered a
    proxy heal: that repair reads and writes an AD *user*, and pointing it at a
    group's DN would fail at the lookup after the operator had agreed to it.
    """
    rows: list[dict[str, Any]] = []
    for user in users:
        errors = [item for item in (user.get("onPremisesProvisioningErrors") or []) if isinstance(item, dict)]
        if not errors:
            continue
        dn = str(user.get("onPremisesDistinguishedName") or "").strip()
        for index, error in enumerate(errors):
            verdict = classify_provisioning_error(error)
            heal_actions = list(verdict["heal_actions"])
            manual_steps = list(verdict["manual_steps"])
            # A heal that writes to the on-prem object is only offered when there
            # is an on-prem object to write to. A cloud-only account carrying a
            # provisioning error is a different problem with a different fix, and
            # offering proxy heal for it would fail at the LDAP lookup.
            if not dn:
                heal_actions = [item for item in heal_actions if item not in ACCOUNT_ACTIONS]
                manual_steps = [
                    "Entra holds no on-prem distinguished name for this account, so the error is "
                    "on a cloud-mastered object — the on-prem heals do not apply.",
                    *manual_steps,
                ]
            elif object_type != "USER":
                # Proxy heal reads and writes an AD user. A group or contact with
                # the same duplicate address needs the same fix applied by hand,
                # not a repair that would fail after being agreed to.
                heal_actions = [item for item in heal_actions if item not in ACCOUNT_ACTIONS]
                manual_steps = [
                    f"This is a {object_type.lower()}, not a user account — Warden's on-prem "
                    "heals write to user objects only. Correct the attribute on the on-prem "
                    f"{object_type.lower()} ({dn}), then run a full (Initial) sync cycle.",
                    *manual_steps,
                ]
            rows.append(
                _row(
                    object_type=object_type,
                    category=verdict["category"],
                    scope=SCOPE_ACCOUNT,
                    severity=verdict["severity"],
                    details=verdict["details"],
                    reason=verdict["reason"],
                    heal_actions=heal_actions,
                    manual_steps=manual_steps,
                    audit_row_key=f"{user.get('id') or dn}:{index}",
                    cloud_id=str(user.get("id") or ""),
                    display_name=str(user.get("displayName") or ""),
                    user_principal_name=str(user.get("userPrincipalName") or ""),
                    mail=str(user.get("mail") or ""),
                    distinguished_name=dn,
                    target_ou=dn.split(",", 1)[1] if "," in dn else "",
                    property_causing_error=str(error.get("propertyCausingError") or ""),
                    conflicting_value=str(error.get("value") or ""),
                    error_category=str(error.get("category") or ""),
                    occurred_at=str(error.get("occurredDateTime") or ""),
                )
            )
    return rows


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------

_SEVERITY_ORDER = {SEVERITY_BLOCKER: 0, SEVERITY_WARNING: 1, SEVERITY_INFO: 2}


def build_sync_error_rows(
    *,
    connector_payload: dict[str, Any] | None = None,
    cloud_users: list[dict[str, Any]] | None = None,
    cloud_groups: list[dict[str, Any]] | None = None,
    cloud_contacts: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Connector findings first, then object errors, worst first within each.

    The order is the triage order. An operator working top-down fixes the thing
    that is stopping every account before spending an afternoon on four rows
    that were only ever symptoms of it.

    Groups and contacts are here because the tenant's own sync-error report
    counts them: a scan that walked users alone answered "no errors" to an alert
    that was counting a group's duplicate address.
    """
    connector = connector_rows(connector_payload or {})
    accounts = [
        *account_rows(cloud_users or [], object_type="USER"),
        *account_rows(cloud_groups or [], object_type="GROUP"),
        *account_rows(cloud_contacts or [], object_type="CONTACT"),
    ]
    connector.sort(key=lambda row: _SEVERITY_ORDER.get(row["severity"], 3))
    accounts.sort(
        key=lambda row: (
            _SEVERITY_ORDER.get(row["severity"], 3),
            row.get("display_name", ""),
        )
    )
    return [*connector, *accounts]


def summarize_sync_errors(
    rows: list[dict[str, Any]],
    *,
    users_scanned: int = 0,
    groups_scanned: int = 0,
    contacts_scanned: int = 0,
    connector_checked: bool = True,
) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for row in rows:
        key = str(row.get("category") or "UNKNOWN")
        summary[key] = summary.get(key, 0) + 1
    summary["USERS_SCANNED"] = users_scanned
    if groups_scanned:
        summary["GROUPS_SCANNED"] = groups_scanned
    if contacts_scanned:
        summary["CONTACTS_SCANNED"] = contacts_scanned
    # A check that did not run is not a check that passed. Counted separately so
    # "0 findings" can never be read as healthy while one of these is above zero.
    checks_skipped = sum(1 for row in rows if row.get("category") == CATEGORY_READ_ERROR)
    if checks_skipped:
        summary["CHECKS_SKIPPED"] = checks_skipped
    summary["ACCOUNT_ERRORS"] = sum(1 for row in rows if row.get("scope") == SCOPE_ACCOUNT)
    summary["CONNECTOR_FINDINGS"] = sum(1 for row in rows if row.get("scope") == SCOPE_CONNECTOR)
    summary["BLOCKERS"] = sum(1 for row in rows if row.get("severity") == SEVERITY_BLOCKER)
    summary["HEALABLE"] = sum(1 for row in rows if row.get("heal_actions"))
    if not connector_checked:
        # Named rather than left as a zero: "no connector findings" and "the sync
        # host was never asked" produce the same empty list and mean opposite
        # things.
        summary["CONNECTOR_NOT_READ"] = 1
    return summary


def actions_for_rows(rows: list[dict[str, Any]]) -> list[str]:
    """Heal actions offered for a selection — the ones every row supports."""
    offered: set[str] | None = None
    for row in rows:
        available = set(row.get("heal_actions") or [])
        offered = available if offered is None else (offered & available)
    return sorted(offered or set())


def validate_heal_request(action: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Refuse a heal the rows do not support, and say which rows disagree.

    The UI only offers applicable actions, but the endpoint is reachable without
    it, and an action applied to the wrong row is a write against an account
    nobody looked at.
    """
    definition = HEAL_ACTIONS.get(action)
    if definition is None:
        raise ValueError(
            f"Unknown heal action '{action}'. Known actions: {', '.join(sorted(HEAL_ACTIONS))}."
        )
    if definition["scope"] == SCOPE_ACCOUNT:
        if not rows:
            raise ValueError(f"'{definition['label']}' is applied per account — select at least one row.")
        rejected = [
            str(row.get("display_name") or row.get("user_principal_name") or "(unnamed row)")
            for row in rows
            if action not in (row.get("heal_actions") or [])
        ]
        if rejected:
            raise ValueError(
                f"'{definition['label']}' does not apply to {len(rejected)} selected row(s): "
                + ", ".join(rejected[:5])
                + ("…" if len(rejected) > 5 else "")
            )
    return definition
