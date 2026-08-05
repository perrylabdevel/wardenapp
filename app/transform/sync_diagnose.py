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

SEVERITY_BLOCKER = "blocker"
SEVERITY_WARNING = "warning"
SEVERITY_INFO = "info"

# Run-profile results AD Connect reports for a step that did its job. Anything
# else is worth naming, including the partial successes ("completed-*-errors").
_CLEAN_RUN_RESULTS = {"success", "completed-no-objects"}


def parse_diagnostics(raw: str) -> dict[str, Any]:
    """Parse the PowerShell JSON payload, tolerating an empty or noisy result."""
    text = (raw or "").strip()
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


def interpret_diagnostics(
    payload: dict[str, Any],
    *,
    sync_link_state: str = "",
    distinguished_name: str = "",
) -> dict[str, Any]:
    """Rank what AD Connect's state says about why this object has not exported."""
    findings: list[dict[str, str]] = []
    connectors = [item for item in (payload.get("Connectors") or []) if isinstance(item, dict)]
    obj = payload.get("Object") if isinstance(payload.get("Object"), dict) else None
    object_error = str(payload.get("ObjectError") or "").strip()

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

    if obj is None and not object_error:
        findings.append(
            _finding(
                SEVERITY_BLOCKER,
                "The AD object is not in the connector space",
                "AD Connect has never imported this object, so there is nothing to export. That "
                "means the connector's OU filter excludes its OU, or no import has run since it "
                "was created or moved.",
                "Check the AD connector's OU filter on the sync host, then run a full (Initial) "
                "sync cycle.",
            )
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
                    "The object is in the connector space with no metaverse link, so no export is "
                    "ever staged for it. Join and projection rules are only re-evaluated when the "
                    "object is reprocessed.",
                    "Run a full (Initial) sync cycle — a delta will not re-evaluate an object that "
                    "has not changed on-prem.",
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
        findings.append(
            _finding(
                SEVERITY_INFO,
                "Connector-space lookup failed",
                f"AD Connect could not be queried for this object: {object_error}",
                "Confirm the bind account is in ADSyncAdmins on the sync host.",
            )
        )

    for connector in connectors:
        result = str(connector.get("LastRunResult") or "").strip()
        if not result or result.lower() in _CLEAN_RUN_RESULTS:
            continue
        findings.append(
            _finding(
                SEVERITY_WARNING,
                f"Last run on '{connector.get('Name', '?')}' ended {result}",
                f"Run profile {connector.get('LastRunProfile') or '?'} at "
                f"{connector.get('LastRunTime') or 'unknown time'} did not finish clean. Export "
                "errors on the connector hold back every object in the same batch.",
                "Open Synchronization Service Manager on the sync host and read the errors for "
                "that run.",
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
    findings.sort(key=lambda item: order.get(item["severity"], 3))

    return {
        "distinguished_name": distinguished_name,
        "findings": findings,
        "staging_mode": _truthy(payload.get("StagingModeEnabled")),
        "sync_cycle_enabled": _truthy(payload.get("SyncCycleEnabled")),
        "sync_cycle_in_progress": _truthy(payload.get("SyncCycleInProgress")),
        "connectors": connectors,
        "object": obj,
        "object_error": object_error,
        "blocked": any(item["severity"] == SEVERITY_BLOCKER for item in findings),
    }
