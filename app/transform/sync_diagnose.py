"""Turn AD Connect's connector state into an answer about one account.

`Start-ADSyncSyncCycle` reports on the *cycle*, not on your user. A cycle that
ran clean still exports nothing for an object that the connector never imported,
that a sync rule marked `cloudFiltered`, or that sits behind a connector-wide
export error. This module reads the connector-space view collected by
`app.ad.sync.diagnose_object_sync` and names which of those is true.

The rule that catches most repeat visits: a **delta** cycle only reprocesses
objects that changed. Repairing the cloud half of a link changes nothing on-prem,
so delta after delta is a no-op — the re-evaluation needs a full (Initial) cycle
or a touched AD object.
"""

from __future__ import annotations

import json
from typing import Any

from app.ad.user_record import is_under_ou

SEVERITY_BLOCKER = "blocker"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

# Run-profile results AD Connect reports for a step that did its job. Anything
# else is worth naming, including the partial successes ("completed-*-errors").
_CLEAN_RUN_RESULTS = {"success", "completed-no-objects"}

# Run results meaning the connector could not run at all. These are a different
# class of problem from a per-object failure: while one is true, nothing syncs
# for anyone, and every account-level finding underneath is noise.
_CONNECTOR_DOWN_RESULTS = {
    "stopped-server-down",
    "stopped-extension-dll-exception",
    "stopped-extension-dll-load",
    "stopped-extension-dll-timeout",
    "stopped-connectivity",
    "stopped-authentication",
    "stopped-connection-failure",
}

#: Public because the tenant-wide scan hits the same endpoint and needs the same
#: reading: `Get-ADSyncRunProfileResult` goes through this pipe too, so a health
#: scan can lose its run history to the exact error a per-account diagnostic
#: loses its connector-space lookup to — and must not answer it with the same
#: wrong advice.
# Get-ADSyncCSObject talks to a *local named pipe* the ADSync service hosts,
# while Get-ADSyncScheduler and Get-ADSyncConnector read the sync database. So
# the scheduler answering while the object query fails is not a permission
# problem — it means the management endpoint itself is not listening for this
# session. Membership in ADSyncAdmins never fixes that.
PIPE_ENDPOINT_MARKERS = (
    "net.pipe://localhost/adsyncmanagement",
    "no endpoint listening",
)

# A lookup that reaches the engine and finds nothing is an answer, not a
# failure: the object is absent from the connector space.
_NOT_FOUND_MARKERS = (
    "not found",
    "no object",
    "cannot find",
    "does not exist",
)


def object_error_for_lookup(payload: dict[str, Any]) -> str:
    """The error from the connector that owns this DN, not whichever failed first."""
    errors = [item for item in (payload.get("ObjectErrors") or []) if isinstance(item, dict)]
    for item in errors:
        if str(item.get("Type") or "").strip().upper() == "AD":
            return str(item.get("Error") or "").strip()
    if errors:
        return str(errors[0].get("Error") or "").strip()
    return str(payload.get("ObjectError") or "").strip()


def parse_diagnostics(raw: str) -> dict[str, Any]:
    """Parse the PowerShell JSON payload, tolerating an empty or noisy result."""
    # lstrip the BOM before stripping whitespace: `str.strip()` does not remove
    # U+FEFF, and PowerShell 5.1's `Out-File -Encoding utf8` writes one. The
    # scheduled-task path routes its output through such a file, so a single
    # invisible character would turn a good payload into "not readable JSON".
    text = (raw or "").lstrip("﻿").strip()
    if not text:
        return {}
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return {}
    if isinstance(payload, list):
        payload = payload[0] if payload else {}
    return payload if isinstance(payload, dict) else {}


def _finding(severity: str, title: str, detail: str, action: str = "") -> dict[str, str]:
    return {"severity": severity, "title": title, "detail": detail, "action": action}


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return bool(value)


def evaluate_connector_scope(
    connectors: list[dict[str, Any]],
    distinguished_name: str,
) -> dict[str, Any]:
    """Decide whether the connector's OU filter covers this DN.

    Reads the connector's partition scope, which comes from the sync database —
    available even when the per-object management endpoint is not, and a direct
    answer to the question the OU filter is usually blamed for.

    AD Connect resolves overlapping entries by **most specific container wins**,
    so the longest matching inclusion or exclusion decides, not the first.
    """
    dn = (distinguished_name or "").strip()
    for connector in connectors:
        for partition in connector.get("Partitions") or []:
            if not isinstance(partition, dict):
                continue
            partition_dn = str(partition.get("DN") or "").strip()
            if not partition_dn or not is_under_ou(dn, partition_dn):
                continue

            # A partition can be configured and still be deselected, in which
            # case nothing under it is imported no matter what the container
            # filter says. Checking containers first would report "in scope" for
            # a domain the connector does not read at all.
            if "Selected" in partition and not _truthy(partition.get("Selected")):
                return {
                    "known": True,
                    "in_scope": False,
                    "reason": "partition_not_selected",
                    "connector": str(connector.get("Name") or ""),
                    "partition": partition_dn,
                    "container": "",
                }

            included = [str(item).strip() for item in (partition.get("Included") or []) if str(item).strip()]
            excluded = [str(item).strip() for item in (partition.get("Excluded") or []) if str(item).strip()]
            matches: list[tuple[int, bool, str]] = []
            for container in included:
                if is_under_ou(dn, container):
                    matches.append((len(container), True, container))
            for container in excluded:
                if is_under_ou(dn, container):
                    matches.append((len(container), False, container))

            if matches:
                _length, in_scope, container = max(matches, key=lambda item: item[0])
                return {
                    "known": True,
                    "in_scope": in_scope,
                    "reason": "container_filter",
                    "connector": str(connector.get("Name") or ""),
                    "partition": partition_dn,
                    "container": container,
                }
            # No container matched: an empty inclusion list means the whole
            # partition syncs; a populated one means everything else is out.
            return {
                "known": True,
                "in_scope": not included,
                "reason": "container_filter",
                "connector": str(connector.get("Name") or ""),
                "partition": partition_dn,
                "container": "",
            }
    return {
        "known": False,
        "in_scope": None,
        "reason": "",
        "connector": "",
        "partition": "",
        "container": "",
    }


def _scope_finding(scope: dict[str, Any]) -> dict[str, str] | None:
    if not scope.get("known"):
        return None
    connector = scope.get("connector") or "the AD connector"
    if scope.get("in_scope"):
        container = scope.get("container") or scope.get("partition")
        return _finding(
            SEVERITY_INFO,
            "The OU is inside the connector's sync scope",
            f"'{connector}' includes {container}, so the OU filter is not what is holding this "
            "account back.",
            "",
        )
    if scope.get("reason") == "partition_not_selected":
        return _finding(
            SEVERITY_BLOCKER,
            "The domain partition is not selected on the connector",
            f"'{connector}' lists {scope.get('partition')} but does not have it selected, so "
            "AD Connect imports nothing from that domain — container filters underneath it never "
            "come into play.",
            "Select the partition in the connector's Directory Partitions page on the sync host, "
            "then run a full (Initial) sync.",
        )
    container = scope.get("container")
    detail = (
        f"'{connector}' excludes {container}, so AD Connect never imports objects there."
        if container
        else f"'{connector}' has an inclusion list that does not cover this DN, so AD Connect "
        "never imports it."
    )
    return _finding(
        SEVERITY_BLOCKER,
        "The OU is outside the connector's sync scope",
        detail,
        "Add the OU to the connector's directory partition filter on the sync host, then run a "
        "full (Initial) sync.",
    )


def evaluate_source_anchor(
    payload: dict[str, Any],
    *,
    cloud_immutable_id: str = "",
) -> dict[str, Any]:
    """Compare the anchor AD Connect will export against the one Entra holds.

    Warden computes its expected anchor from its own LDAP read; this reads both
    candidate attributes on the sync host and asks AD Connect which one it is
    configured to export. A disagreement here is decisive: AD Connect exports an
    anchor Entra does not hold, so the export can never hard-match — and it looks
    exactly like a sync that quietly does nothing.
    """
    configured = str(payload.get("SourceAnchorAttribute") or "").strip()
    object_guid_anchor = str(payload.get("AdObjectGuidAnchor") or "").strip()
    consistency_anchor = str(payload.get("AdConsistencyAnchor") or "").strip()
    cloud = str(cloud_immutable_id or "").strip()

    uses_consistency = configured.lower().replace("-", "") == "msdsconsistencyguid"
    if uses_consistency:
        # Empty consistency GUID: AD Connect stamps it from objectGUID on the
        # first successful export, so objectGUID is the anchor it will use.
        exported = consistency_anchor or object_guid_anchor
        exported_from = "mS-DS-ConsistencyGuid" if consistency_anchor else "objectGUID"
    elif configured:
        exported = object_guid_anchor
        exported_from = "objectGUID"
    else:
        exported = consistency_anchor or object_guid_anchor
        exported_from = "mS-DS-ConsistencyGuid" if consistency_anchor else "objectGUID"

    return {
        "known": bool(exported and cloud),
        "configured_attribute": configured,
        "exported_anchor": exported,
        "exported_from": exported_from,
        "cloud_anchor": cloud,
        "matches": bool(exported and cloud and exported == cloud),
        "object_guid_anchor": object_guid_anchor,
        "consistency_anchor": consistency_anchor,
    }


def _anchor_finding(anchor: dict[str, Any], payload: dict[str, Any]) -> dict[str, str] | None:
    read_error = str(payload.get("AdReadError") or "").strip()
    if read_error:
        if any(marker in read_error.lower() for marker in _NOT_FOUND_MARKERS):
            # Both the connector-space query and the anchor comparison key on the
            # DN, so a stale one makes every object-level answer meaningless.
            return _finding(
                SEVERITY_BLOCKER,
                "The distinguished name does not resolve in AD",
                f"The sync host could not find this DN: {read_error}. The object has been renamed "
                "or moved since Warden read it, and the connector-space lookup keys on the same "
                "DN — so 'not in the connector space' may just mean 'not at this DN'.",
                "Re-open the account in Users to pick up its current DN, then re-run the "
                "diagnostic.",
            )
        return _finding(
            SEVERITY_INFO,
            "The AD object could not be read on the sync host",
            f"Source anchor comparison was skipped: {read_error}",
            "",
        )
    if not anchor["known"]:
        return None
    if anchor["matches"]:
        return _finding(
            SEVERITY_INFO,
            "The exported anchor matches Entra",
            f"AD Connect exports {anchor['exported_from']} as the source anchor, and Entra holds "
            "the same value — the hard match is in place.",
            "",
        )
    return _finding(
        SEVERITY_BLOCKER,
        "AD Connect exports a different anchor than Entra holds",
        f"The source anchor is {anchor['exported_from']} ({anchor['exported_anchor']}), but the "
        f"Entra object carries {anchor['cloud_anchor']}. The export cannot hard-match, so AD "
        "Connect treats this as a new user and leaves the existing cloud object untouched.",
        "Re-run Link to AD — it now anchors on the attribute AD Connect actually exports — then "
        "run a full (Initial) sync.",
    )


def _pending_change_findings(connectors: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Staged changes a connector has not confirmed by importing them back.

    This is the failure that reads as nothing at all: the sync step cannot
    persist a provisioned object to a connector space holding unconfirmed
    changes, so the join succeeds, the flows compute correctly, and the object
    still never reaches Entra. The engine says so only inside a sync-rule error.
    """
    findings: list[dict[str, str]] = []
    for connector in connectors:
        try:
            pending = int(connector.get("PendingExports", -1))
        except (TypeError, ValueError):
            continue
        if pending <= 0:
            continue
        name = str(connector.get("Name") or "?")
        findings.append(
            _finding(
                SEVERITY_BLOCKER,
                f"'{name}' holds {pending} unconfirmed change(s)",
                "Changes are staged on this connector but have not been imported back to confirm "
                "them. Until they are, the sync step cannot persist anything new to it — "
                "provisioning fails with 'the target object contains an unconfirmed change' and "
                "the cycle still reports success.",
                f"Run Export then Delta Import on '{name}' in Synchronization Service Manager "
                "(Connectors → Run), then a full (Initial) sync.",
            )
        )
    return findings


def _projection_filter_findings(payload: dict[str, Any]) -> list[dict[str, str]]:
    """On-prem attributes that make AD Connect refuse to project an object.

    These are the out-of-box filters, and they read over ordinary LDAP — so they
    are answerable even when the connector-space endpoint is not, which is when
    an operator most needs to know why an imported object stays a disconnector.
    """
    findings: list[dict[str, str]] = []
    admin_description = str(payload.get("AdminDescription") or "").strip()
    if admin_description.lower().startswith(("user_", "group_")):
        findings.append(
            _finding(
                SEVERITY_BLOCKER,
                "adminDescription filters this object out of sync",
                f"AD Connect's out-of-box filter discards objects whose adminDescription starts "
                f"with 'User_' or 'Group_'. This object has '{admin_description}', so it is "
                "imported and then left as a disconnector.",
                "Clear adminDescription on the AD object, then run a full (Initial) sync.",
            )
        )
    if _truthy(payload.get("IsCriticalSystemObject")):
        findings.append(
            _finding(
                SEVERITY_BLOCKER,
                "The object is flagged isCriticalSystemObject",
                "AD Connect never syncs critical system objects.",
                "This is not a normal state for a user account — confirm the object is the one "
                "you mean.",
            )
        )
    if "SamAccountName" in payload and not str(payload.get("SamAccountName") or "").strip():
        findings.append(
            _finding(
                SEVERITY_BLOCKER,
                "The object has no sAMAccountName",
                "AD Connect's out-of-box filter discards user objects without a sAMAccountName.",
                "Set sAMAccountName on the AD object, then run a full (Initial) sync.",
            )
        )
    return findings


def _explain_object_error(object_error: str, payload: dict[str, Any]) -> dict[str, str]:
    """Name the cause of a failed connector-space query instead of guessing.

    The named-pipe failure has three distinct causes with three different fixes,
    and "check ADSyncAdmins" is none of them.
    """
    text = object_error.lower()
    host = str(payload.get("RunHost") or "").strip()
    where = f" on {host}" if host else ""
    service = str(payload.get("AdSyncServiceStatus") or "").strip()
    elevated = payload.get("Elevated")

    if not any(marker in text for marker in PIPE_ENDPOINT_MARKERS):
        return _finding(
            SEVERITY_INFO,
            "Connector-space lookup failed",
            f"AD Connect could not be queried for this object: {object_error}",
            "Confirm the bind account is in ADSyncAdmins on the sync host.",
        )

    if service and service.lower() not in {"running", ""}:
        detail = (
            f"The ADSync service{where} reports '{service}', so the management endpoint "
            "it hosts is not listening."
        )
        if service.lower() == "notinstalled":
            detail = (
                f"No ADSync service exists{where} — the query reached a machine that is not "
                "the AD Connect server."
            )
            action = (
                "Point adsync.winrm_host at the sync server and set adsync.execution: winrm."
            )
        else:
            action = f"Start the 'Microsoft Azure AD Sync' service{where}, then re-run."
        return _finding(SEVERITY_BLOCKER, "The ADSync service is not running", detail, action)

    if elevated is False:
        return _finding(
            SEVERITY_BLOCKER,
            "The session is not elevated",
            f"Connector-space cmdlets need an elevated token{where}; this session "
            f"({payload.get('RunAs') or 'unknown account'}) does not have one, so the "
            "ADSyncManagement pipe refuses it.",
            "Run Warden's sync account as a local administrator on the sync host (a WinRM "
            "session is only elevated when the connecting account is one).",
        )

    observed = ", ".join(
        part
        for part in (
            f"service '{service}'" if service else "",
            "elevated session" if elevated is True else "",
        )
        if part
    )
    return _finding(
        SEVERITY_WARNING,
        "AD Connect's management endpoint did not answer",
        f"The scheduler and connector list read fine{where}"
        + (f" ({observed})" if observed else "")
        + ", so the sync engine is reachable — only the per-object management endpoint (a local "
        "named pipe) refused the call. That is not an ADSyncAdmins problem: those cmdlets read "
        "the sync database, this one does not. Connector-level checks above, including OU scope, "
        "do not depend on it.",
        "On the sync host, restart the 'Microsoft Azure AD Sync' service, then run "
        "Get-ADSyncCSObject locally in an elevated PowerShell to confirm the endpoint is back. "
        "A pending AD Connect upgrade leaves it down until the service restarts. This blocks "
        "diagnosis only — a full (Initial) sync does not go through this endpoint, so it can be "
        "run without waiting on it.",
    )


def interpret_diagnostics(
    payload: dict[str, Any],
    *,
    sync_link_state: str = "",
    distinguished_name: str = "",
    cloud_immutable_id: str = "",
) -> dict[str, Any]:
    """Rank what AD Connect's state says about why this object has not exported."""
    findings: list[dict[str, str]] = []
    connectors = [item for item in (payload.get("Connectors") or []) if isinstance(item, dict)]
    obj = payload.get("Object") if isinstance(payload.get("Object"), dict) else None
    object_error = object_error_for_lookup(payload)
    # "No such object" answers the question the lookup was asked; only a failure
    # to reach the engine leaves the object-level checks unanswered.
    #
    # Endpoint failures are checked first and win: the WCF named-pipe error
    # carries an inner "the system cannot find the file specified", which matched
    # the not-found markers and turned "could not ask" into a confident "the
    # object is not there" — for an object that was sitting in the connector
    # space the whole time.
    lowered = object_error.lower()
    unreachable = any(marker in lowered for marker in PIPE_ENDPOINT_MARKERS)
    object_absent = (
        bool(object_error)
        and not unreachable
        and any(marker in lowered for marker in _NOT_FOUND_MARKERS)
    )
    if object_absent:
        object_error = ""

    if _truthy(payload.get("StagingModeEnabled")):
        findings.append(
            _finding(
                SEVERITY_BLOCKER,
                "AD Connect is in staging mode",
                "This server imports and synchronizes but never exports, so no change reaches "
                "Entra no matter how many cycles run.",
                "Take the server out of staging mode (or run the sync from the active server).",
            )
        )

    if "SyncCycleEnabled" in payload and not _truthy(payload.get("SyncCycleEnabled")):
        findings.append(
            _finding(
                SEVERITY_WARNING,
                "The sync scheduler is disabled",
                "Scheduled cycles are off. Manual cycles still run, but nothing happens between them.",
                "Re-enable with Set-ADSyncScheduler -SyncCycleEnabled $true once the cause is known.",
            )
        )

    anchor = evaluate_source_anchor(payload, cloud_immutable_id=cloud_immutable_id)
    anchor_finding = _anchor_finding(anchor, payload)
    if anchor_finding is not None:
        findings.append(anchor_finding)

    findings.extend(_pending_change_findings(connectors))
    findings.extend(_projection_filter_findings(payload))

    scope = evaluate_connector_scope(connectors, distinguished_name)
    scope_finding = _scope_finding(scope)
    if scope_finding is not None:
        findings.append(scope_finding)

    if obj is None and not object_error:
        # With scope confirmed good, "never imported" means no import has run for
        # it — saying "check the OU filter" here would send the operator at a
        # filter we just read and cleared.
        if scope.get("in_scope"):
            detail = (
                "AD Connect has never imported this object even though its OU is in scope, so "
                "either no import has run since the object was created or moved there, or the "
                "connector filters it out before import (object class, or an import-time rule)."
            )
            action = (
                "Run a full (Initial) sync cycle; if it still does not appear, check the "
                "connector's object-type filter and confirm the DN is current."
            )
        else:
            detail = (
                "AD Connect has never imported this object, so there is nothing to export. That "
                "means the connector's OU filter excludes its OU, or no import has run since it "
                "was created or moved."
            )
            action = (
                "Check the AD connector's OU filter on the sync host, then run a full (Initial) "
                "sync cycle."
            )
        findings.append(
            _finding(SEVERITY_BLOCKER, "The AD object is not in the connector space", detail, action)
        )
    elif obj is not None:
        if _truthy(obj.get("CloudFiltered")):
            findings.append(
                _finding(
                    SEVERITY_BLOCKER,
                    "A sync rule filters this object out",
                    "The connector-space object carries cloudFiltered=True, so synchronization "
                    "deliberately skips it. This is attribute-based filtering, not OU scope.",
                    "Find the sync rule setting cloudFiltered (often adminDescription or a custom "
                    "rule) and exclude this account from it.",
                )
            )
        elif not _truthy(obj.get("IsConnector")) or not str(obj.get("ConnectedMVObjectId") or "").strip():
            findings.append(
                _finding(
                    SEVERITY_BLOCKER,
                    "Imported, but not joined to a metaverse object",
                    "The object sits in the connector space as a disconnector — 'Connector' reads "
                    "False in Search Connector Space — so no export is ever staged for it. "
                    "Scope and anchors are downstream of this and cannot matter until it joins.",
                    "If a full (Initial) sync has already run, a sync rule is discarding it: open "
                    "the object in Synchronization Service Manager, click Preview, generate a full "
                    "sync preview, and read which rule filters it.",
                )
            )
        else:
            findings.append(
                _finding(
                    SEVERITY_INFO,
                    "The object is imported and joined",
                    "AD Connect holds this object and links it to a metaverse object, so scope and "
                    "join rules are not the problem.",
                    "",
                )
            )

    if object_error:
        findings.append(_explain_object_error(object_error, payload))

    # Recent history, not just the last run: a clean delta import after a failed
    # export reports success while the export that mattered is still broken.
    seen_runs: set[tuple[str, str]] = set()
    for run in payload.get("RunErrors") or []:
        if not isinstance(run, dict):
            continue
        result = str(run.get("Result") or "").strip()
        if not result or result.lower() in _CLEAN_RUN_RESULTS:
            continue
        profile = str(run.get("RunProfile") or "?")
        key = (str(run.get("Connector") or "?"), result)
        if key in seen_runs:
            continue
        seen_runs.add(key)
        connector_name = str(run.get("Connector") or "?")
        if result.lower() in _CONNECTOR_DOWN_RESULTS:
            findings.append(
                _finding(
                    SEVERITY_BLOCKER,
                    f"CONNECTOR DOWN: '{connector_name}' cannot run ({result})",
                    f"Run profile {profile} at {run.get('StartDate') or 'unknown time'} did not "
                    "start, or could not reach the far end. While this is true nothing syncs for "
                    "anyone, and no per-account finding below can be acted on meaningfully.",
                    "Fix the connector before looking at any individual account. The run result "
                    "names the failure class; the cause is in the Application event log (source "
                    "ADSync). 'Schema could not get attribute <name>' means the connector binary "
                    "expects an attribute the stored schema lacks - refresh the directory schema. "
                    "'Error Code: 78' with a tracking ID is service-side - open a support case "
                    "with it.",
                )
            )
            continue
        is_export = "export" in profile.lower() or "export" in result.lower()
        findings.append(
            _finding(
                SEVERITY_BLOCKER if is_export else SEVERITY_WARNING,
                f"Run on '{connector_name}' ended {result}",
                f"Run profile {profile} at {run.get('StartDate') or 'unknown time'} did not "
                "finish clean."
                + (
                    " An export error is exactly what a hard match that cannot be applied looks "
                    "like — the object stays unlinked and the cycle still reports success."
                    if is_export
                    else ""
                ),
                "Open Synchronization Service Manager on the sync host, select that connector's "
                "run, and read the per-object errors.",
            )
        )

    # No blocker found, yet the link is still open: name the delta trap, which is
    # the state an operator reaches by re-running delta and seeing no change.
    if sync_link_state in {"ANCHOR_SET", "UNLINKED", "NO_CLOUD_USER"} and not any(
        item["severity"] == SEVERITY_BLOCKER for item in findings
    ):
        findings.append(
            _finding(
                SEVERITY_WARNING,
                "A delta cycle will not pick this up",
                "Delta only reprocesses objects that changed on-prem. Writing the anchor changed "
                "the cloud object, not the AD one, so repeated deltas are a no-op here.",
                "Run a full (Initial) sync cycle, or touch the AD object (re-save a harmless "
                "attribute) so the next delta reprocesses it.",
            )
        )

    order = {SEVERITY_BLOCKER: 0, SEVERITY_WARNING: 1, SEVERITY_INFO: 2}
    findings.sort(
        key=lambda item: (
            0 if item["title"].startswith("CONNECTOR DOWN") else 1,
            order.get(item["severity"], 3),
        )
    )

    return {
        "distinguished_name": distinguished_name,
        "findings": findings,
        # The object-level checks did not run, so "no blocker" is not a clean bill
        # of health — only the connector-wide checks got an answer.
        "partial": obj is None and bool(object_error),
        "run_host": str(payload.get("RunHost") or ""),
        "run_as": str(payload.get("RunAs") or ""),
        "elevated": payload.get("Elevated"),
        "adsync_service_status": str(payload.get("AdSyncServiceStatus") or ""),
        "connector_scope": scope,
        "source_anchor": anchor,
        "staging_mode": _truthy(payload.get("StagingModeEnabled")),
        "sync_cycle_enabled": _truthy(payload.get("SyncCycleEnabled")),
        "sync_cycle_in_progress": _truthy(payload.get("SyncCycleInProgress")),
        "connectors": connectors,
        "object": obj,
        "object_error": object_error,
        "blocked": any(item["severity"] == SEVERITY_BLOCKER for item in findings),
        "connector_down": any(item["title"].startswith("CONNECTOR DOWN") for item in findings),
    }
