"""Hybrid sync-link (source anchor) diagnosis for a single account.

`onPremisesSyncEnabled` answers "is Entra treating this object as fed by AD
Connect", but it never says *why* the answer is no. The interesting failure is
the one that leaves both halves of the account present and healthy-looking:
an AD user in a synced OU, an Entra user with the same UPN and correct mailbox
routing, and no link between them — the shape a recycle-bin restore leaves
behind, because restoring a cloud object brings back the object and not its
source anchor.

The anchor is `onPremisesImmutableId`: base64 of the little-endian bytes of the
on-prem GUID AD Connect uses as the source anchor (`mS-DS-ConsistencyGuid` when
populated, otherwise `objectGUID`). Comparing what AD would export against what
Entra actually holds separates the cases that look identical in the UI:

    UNLINKED               anchor absent — hard-match repair is safe
    ANCHOR_MISMATCH        anchor points at a different AD object
    ANCHOR_SET             anchor already correct, waiting on a sync cycle
    ANCHOR_HELD_BY_DELETED a recycle-bin object owns the anchor; repair 409s
"""

from __future__ import annotations

import base64
import binascii
import uuid
from typing import Any, Iterable

from app.ad.user_record import is_under_ou

# Entra's own name for the attribute, used in operator-facing text.
ANCHOR_FIELD = "onPremisesImmutableId"

STATE_UNKNOWN = "UNKNOWN"
STATE_CLOUD_ONLY = "CLOUD_ONLY"
STATE_NO_CLOUD_USER = "NO_CLOUD_USER"
STATE_LINKED = "LINKED"
STATE_UNLINKED = "UNLINKED"
STATE_ANCHOR_MISMATCH = "ANCHOR_MISMATCH"
STATE_ANCHOR_SET = "ANCHOR_SET"
STATE_ANCHOR_HELD_BY_DELETED = "ANCHOR_HELD_BY_DELETED"
STATE_NO_ANCHOR_SOURCE = "NO_ANCHOR_SOURCE"


def immutable_id_from_guid(guid: str) -> str:
    """Return the base64 source anchor AD Connect would export for a GUID."""
    text = str(guid or "").strip().strip("{}")
    if not text:
        return ""
    try:
        parsed = uuid.UUID(text)
    except (ValueError, AttributeError, TypeError):
        return ""
    return base64.b64encode(parsed.bytes_le).decode("ascii")


def guid_from_immutable_id(immutable_id: str) -> str:
    """Inverse of `immutable_id_from_guid`, so a mismatch can name the AD object.

    Returns "" for anchors that are not a 16-byte GUID — cloud accounts created
    before the hybrid era can carry arbitrary strings here.
    """
    text = str(immutable_id or "").strip()
    if not text:
        return ""
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return ""
    if len(raw) != 16:
        return ""
    return str(uuid.UUID(bytes_le=raw))


def anchor_source_guid(on_prem: dict[str, Any]) -> tuple[str, str]:
    """Pick the GUID AD Connect anchors on, and name the attribute it came from.

    `mS-DS-ConsistencyGuid` wins when populated: AD Connect seeds it from
    `objectGUID` on first export and then treats it as authoritative, so an
    account that has synced before keeps its original anchor even if the AD
    object was later rebuilt.
    """
    consistency = str(on_prem.get("ms_ds_consistency_guid") or "").strip()
    if consistency:
        return consistency, "mS-DS-ConsistencyGuid"
    return str(on_prem.get("object_guid") or "").strip(), "objectGUID"


def _normalize_anchor(value: Any) -> str:
    return str(value or "").strip()


def _deleted_holding_anchor(
    deleted_conflicts: Iterable[dict[str, Any]],
    *,
    expected: str,
) -> list[dict[str, Any]]:
    if not expected:
        return []
    holders = []
    for item in deleted_conflicts or []:
        if _normalize_anchor(item.get("on_premises_immutable_id")) == expected:
            holders.append(item)
    return holders


def _scope_note(dn: str, sync_scope_ous: Iterable[str]) -> tuple[bool | None, str]:
    """Report OU scope only when the install has told us what the scope is.

    An empty `adsync.sync_ou_scope` means "unconfigured", not "nothing is in
    scope" — guessing here produced a confident wrong answer about a test OU
    that was in fact synced.
    """
    scopes = [str(item).strip() for item in (sync_scope_ous or []) if str(item).strip()]
    if not scopes or not dn:
        return None, ""
    if any(is_under_ou(dn, scope) for scope in scopes):
        return True, ""
    return False, (
        "The AD object sits outside the configured AD Connect OU scope "
        "(adsync.sync_ou_scope), so a sync cycle will not export it."
    )


def evaluate_sync_link(
    *,
    on_prem: dict[str, Any],
    cloud_user: dict[str, Any] | None,
    deleted_conflicts: Iterable[dict[str, Any]] = (),
    sync_scope_ous: Iterable[str] = (),
) -> dict[str, Any]:
    """Classify the AD ↔ Entra link for one account.

    `applicable` is False when the question does not arise (a cloud-only record)
    or cannot be answered (an on-prem detail fetched without its GUID), so
    callers can leave overall health alone rather than reporting a failure they
    did not actually observe.
    """
    dn = str(on_prem.get("distinguished_name") or "").strip()
    cloud_only_record = bool(on_prem.get("cloud_only")) or not dn
    expected_guid, anchor_attr = anchor_source_guid(on_prem)
    expected = immutable_id_from_guid(expected_guid)
    actual = _normalize_anchor(
        (cloud_user or {}).get("onPremisesImmutableId")
        or (cloud_user or {}).get("on_premises_immutable_id")
    )
    synced = (cloud_user or {}).get("onPremisesSyncEnabled")
    if synced is None:
        synced = (cloud_user or {}).get("on_premises_sync_enabled")
    if synced is not None:
        synced = bool(synced)

    in_scope, scope_note = _scope_note(dn, sync_scope_ous)

    result: dict[str, Any] = {
        "state": STATE_UNKNOWN,
        "applicable": True,
        "linked": False,
        "fixable": False,
        "summary": "",
        "details": [],
        "actions": [],
        "expected_immutable_id": expected,
        "cloud_immutable_id": actual,
        "anchor_attribute": anchor_attr,
        "anchor_source_guid": expected_guid,
        "on_premises_dn": dn,
        "on_premises_sync_enabled": synced,
        "in_sync_scope": in_scope,
        "blocking_deleted": [],
    }

    if cloud_only_record:
        result.update(
            state=STATE_CLOUD_ONLY,
            applicable=False,
            summary="Cloud-only account — no on-prem object to link.",
        )
        return result

    if cloud_user is None:
        holders = _deleted_holding_anchor(deleted_conflicts, expected=expected)
        result.update(
            state=STATE_NO_CLOUD_USER,
            summary="AD object exists but no Entra user matches by UPN or mail.",
            blocking_deleted=holders,
        )
        details = [
            "AD Connect has not provisioned this user into Entra (or the cloud "
            "object was deleted)."
        ]
        actions = [
            "Run an AD sync and re-check.",
            "If nothing appears, run Diagnose AD Connect — the object may never have been "
            "imported into the connector space.",
        ]
        if holders:
            details.append(
                f"{len(holders)} soft-deleted Entra object(s) still hold this "
                f"account's source anchor — sync will fail to provision until they are "
                "restored or purged."
            )
            actions.insert(0, "Resolve the soft-deleted object holding the anchor first.")
        if scope_note:
            details.append(scope_note)
        result["details"] = details
        result["actions"] = actions
        return result

    if not expected:
        result.update(
            state=STATE_NO_ANCHOR_SOURCE,
            applicable=False,
            summary="Source anchor cannot be computed — no on-prem GUID was read.",
            details=["Re-open the account from Users so the AD detail lookup returns objectGUID."],
        )
        return result

    if synced is True:
        if actual and actual != expected:
            result.update(
                state=STATE_ANCHOR_MISMATCH,
                summary="Synced, but the Entra anchor points at a different AD object.",
                details=[
                    f"Entra {ANCHOR_FIELD} resolves to AD object "
                    f"{guid_from_immutable_id(actual) or actual}, while this account's "
                    f"{anchor_attr} is {expected_guid}.",
                    "Two AD objects are competing for one Entra user — the other one owns it.",
                ],
                actions=[
                    "Find the AD object that owns the anchor before changing anything; "
                    "Warden will not repoint an anchor Entra is actively syncing.",
                ],
            )
            return result
        result.update(
            state=STATE_LINKED,
            linked=True,
            summary="Linked — Entra is syncing this account from on-prem AD.",
        )
        return result

    # Not synced: the object is in Entra under cloud authority. Everything below
    # is a repairable (or explicitly not-repairable) break in the hybrid link.
    holders = _deleted_holding_anchor(deleted_conflicts, expected=expected)
    if holders:
        result.update(
            state=STATE_ANCHOR_HELD_BY_DELETED,
            summary="Not linked — a soft-deleted Entra object holds this account's source anchor.",
            blocking_deleted=holders,
            details=[
                f"{len(holders)} object(s) in the Entra recycle bin carry {ANCHOR_FIELD} "
                f"{expected}. Writing the same anchor onto the live user is rejected as a "
                "duplicate while they exist.",
            ],
            actions=[
                "Purge the deleted object holding the anchor (or restore it instead of the "
                "current one), then link.",
            ],
        )
        return result

    if actual == expected:
        result.update(
            state=STATE_ANCHOR_SET,
            summary="Anchor is already correct — waiting on an AD Connect cycle.",
            details=[
                f"{ANCHOR_FIELD} matches this account's {anchor_attr}, but Entra has not "
                "flipped onPremisesSyncEnabled yet — the cloud half is correct and the export "
                "has not happened.",
                "A delta cycle only reprocesses objects that changed on-prem, and writing the "
                "anchor changed the cloud object, so repeated deltas will not move this.",
            ],
            actions=[
                "Run a full (Initial) sync, not a delta — or touch the AD object so the next "
                "delta reprocesses it.",
                "If a full sync does not flip it, run Diagnose AD Connect: the object may be "
                "outside the connector's OU filter, cloudFiltered, or behind an export error.",
            ],
        )
        if scope_note:
            result["details"].append(scope_note)
            result["actions"] = ["Bring the OU into AD Connect scope, then run a sync."]
        return result

    if actual:
        result.update(
            state=STATE_ANCHOR_MISMATCH,
            fixable=True,
            summary="Not linked — the Entra anchor points at a different AD object.",
            details=[
                f"Entra {ANCHOR_FIELD} resolves to AD object "
                f"{guid_from_immutable_id(actual) or actual}; this account's {anchor_attr} "
                f"is {expected_guid}.",
                "The account is under cloud authority, so the anchor can be repointed here.",
            ],
            actions=[
                "Confirm no other AD object should own this Entra user, then link to AD "
                "(hard match) and run a sync.",
            ],
        )
        if scope_note:
            result["details"].append(scope_note)
        return result

    result.update(
        state=STATE_UNLINKED,
        fixable=True,
        summary="Not linked — Entra holds this user under cloud authority with no source anchor.",
        details=[
            "AD and Entra both have the account, but nothing ties them together: the Entra "
            f"object carries no {ANCHOR_FIELD}. A recycle-bin restore leaves exactly this "
            "state, because restore returns the object without its anchor.",
            "On-prem edits will not flow to Entra until the link exists.",
        ],
        actions=[
            "Link to AD (hard match) to write the source anchor, then run an AD sync.",
        ],
    )
    if scope_note:
        result["details"].append(scope_note)
        result["actions"].append("Bring the OU into AD Connect scope so the sync can export it.")
    return result
