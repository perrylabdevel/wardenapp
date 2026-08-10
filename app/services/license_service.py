"""Assign one license to a roster of campus IDs.

Warden could already license accounts it had just created, as the last step of
an import. This is the other half of the same job: a list of people who already
exist, a license chosen by name, and no import involved — the request that
arrives as a spreadsheet from a department.

Two passes, on purpose. **Preview** resolves every ID to an account and says
what would happen to it; **assign** acts on the rows the operator kept. The
resolution is the part that goes wrong — an ID that matches nobody, an ID that
matches two people, an account that has not reached Entra yet — and it is worth
seeing before any seat is spent.

The write itself is `app.azure.licensing.assign_license_for_user`, which the
import path already uses: it sets usage location when it has to, refuses to
double-assign, and retries the race where a freshly-set location has not
settled. A second implementation of that here would be a second thing to keep
correct.
"""

from __future__ import annotations

from typing import Any

from app.audit.logger import ImportJob
from app.azure.licensing import assign_license_for_user
from app.services.base import ConfigBackedService
from app.transform.license_roster import (
    conflicting_direct_skus,
    describe_dynamic_groups,
    describe_skus,
    plan_group_move,
    explain_license_conflict,
    find_sku,
    parse_license_roster,
    summarize_license_rows,
)

#: Statuses a preview row can carry into an assignment.
#:
#: ALREADY_ASSIGNED is deliberately included: the assignment path re-checks and
#: reports it rather than writing, so keeping such a row costs one Graph read
#: and keeps the report a complete account of the roster.
ASSIGNABLE_STATUSES = frozenset({"READY", "ALREADY_ASSIGNED"})

#: Rows whose licence is delivered by a dynamic group, and which therefore need
#: an attribute written rather than a licence assigned. A different write with a
#: different outcome, so it is a different action rather than a flag on the
#: existing one.
GROUP_MOVE_STATUSES = frozenset({"NEEDS_GROUP_MOVE"})


def _state_label(state: dict[str, Any], names: dict[str, str]) -> str:
    """One held license, named, with its source when that is a group."""
    sku_id = str(state.get("skuId") or "").lower()
    name = names.get(sku_id, sku_id or "unknown license")
    group = str(state.get("assignedByGroup") or "").strip()
    return f"{name} (group {group})" if group else name


class LicenseService(ConfigBackedService):
    _sku_name_cache: dict[str, str] | None = None

    def configure(self) -> None:
        self.license_cfg = self.config.get("licensing", {}) or {}
        self._sku_name_cache = None

    def _require_enabled(self) -> None:
        if not self.license_cfg.get("enabled", False):
            raise ValueError("Licensing is disabled in config.yaml (licensing.enabled).")

    # ---------------------------------------------------------------- SKUs

    def list_skus(self) -> dict[str, Any]:
        """What this tenant actually subscribes to, with seats left."""
        self.reload_config()
        self._require_enabled()
        graph = self._graph_client()
        return {
            "skus": describe_skus(graph.list_subscribed_skus()),
            "usage_location": str(self.license_cfg.get("usage_location") or "US").upper(),
        }

    def list_dynamic_groups(self) -> dict[str, Any]:
        """The licence-carrying dynamic groups, and what each rule reads.

        Membership of a dynamic group is owned by its rule — Graph refuses an
        add or remove — so moving somebody between two of them means writing the
        attribute the rule reads. This is how that attribute stops being a guess:
        it comes from the tenant's own rules.
        """
        self.reload_config()
        self._require_enabled()
        graph = self._graph_client()
        described = describe_dynamic_groups(
            graph.iter_dynamic_groups(),
            graph.list_subscribed_skus(),
        )
        return {
            "groups": described,
            # A rule Warden cannot read as one attribute and one value is not
            # one it will write for: the wrong attribute moves somebody into the
            # wrong licence, and a compound rule cannot be satisfied by a single
            # write with any confidence.
            "actionable": [group for group in described if group["simple"]],
            "unreadable": [group for group in described if not group["simple"]],
        }

    def _sku_names(self) -> dict[str, str]:
        """skuId → the name a licensing page uses, for reporting what is held."""
        if getattr(self, "_sku_name_cache", None) is None:
            self._sku_name_cache = {
                sku["sku_id"].lower(): sku["name"]
                for sku in describe_skus(self._graph_client().list_subscribed_skus())
            }
        return self._sku_name_cache

    def _resolve_sku(self, sku: str) -> dict[str, Any]:
        graph = self._graph_client()
        described = describe_skus(graph.list_subscribed_skus())
        resolved = find_sku(described, sku)
        if resolved is None:
            names = ", ".join(item["name"] for item in described[:8]) or "none"
            raise ValueError(
                f"'{sku}' is not a subscription in this tenant. Available: {names}"
                + ("…" if len(described) > 8 else "")
            )
        return resolved

    # ------------------------------------------------------------- preview

    def preview(self, roster_text: str, *, sku: str) -> ImportJob:
        """Resolve every ID and say what an assignment would do to it."""
        self.reload_config()
        self._require_enabled()

        parsed = parse_license_roster(
            roster_text,
            max_rows=int(self.license_cfg.get("roster_max", 2000)),
        )
        resolved_sku = self._resolve_sku(sku)

        job = self.audit.create_job(
            dry_run=True,
            source_files=[],
            run_type="license_roster",
            target_ou=resolved_sku["name"],
        )

        graph = self._graph_client()
        pending = [row for row in parsed["rows"] if row.get("status") == "PENDING"]
        unusable = [row for row in parsed["rows"] if row.get("status") != "PENDING"]

        # Read once, for the whole roster: which dynamic groups carry which
        # licence, and what each rule reads. Without it a group-held licence can
        # only be reported; with it the row carries the attribute and value that
        # actually move the account.
        try:
            groups = describe_dynamic_groups(
                graph.iter_dynamic_groups(), graph.list_subscribed_skus()
            )
        except Exception:
            groups = []

        # If a group grants this licence, the group is how it is granted - for
        # every row, not only the ones currently blocked. A READY row here would
        # otherwise be offered a direct assignment of a licence the group is
        # about to hand out, leaving the account holding it twice from two
        # sources.
        group_carried = any(
            resolved_sku["sku_id"].lower() in {str(item).lower() for item in group.get("license_ids", [])}
            for group in groups
        )

        with self._ad_client() as client:
            for row in pending:
                self._resolve_one(client, graph, row, resolved_sku)
                if not groups:
                    continue
                if row.get("status") == "GROUP_LICENSED" or (
                    group_carried and row.get("status") == "READY"
                ):
                    self._plan_group_move(client, row, resolved_sku, groups)

        for row in [*parsed["rows"]]:
            row["sku_id"] = resolved_sku["sku_id"]
            row["license_name"] = resolved_sku["name"]
            self.audit.append_event(job, row)

        job.summary = summarize_license_rows(parsed["rows"], sku=resolved_sku)
        ready = job.summary.get("READY", 0)
        job.issues = [
            {
                "code": "LICENSE_ROSTER_PREVIEW",
                "message": (
                    f"{parsed['unique_ids']} unique campus ID(s) read from column "
                    f"'{parsed['id_column']}' ({parsed['delimiter']}-separated); "
                    f"{ready} ready for {resolved_sku['name']}, "
                    f"{len(unusable)} line(s) unusable."
                ),
            },
            *parsed["issues"],
        ]
        # Seats are a decision an operator makes before the run, not a failure
        # they discover during it.
        if ready > resolved_sku["available_units"]:
            job.issues.append(
                {
                    "code": "LICENSE_SEATS_SHORT",
                    "message": (
                        f"{ready} account(s) are ready but {resolved_sku['name']} has "
                        f"{resolved_sku['available_units']} seat(s) available. The run will "
                        "assign until the subscription is exhausted and fail the rest."
                    ),
                }
            )
        self.audit.save_job(job)
        return job

    def _resolve_one(
        self,
        client: Any,
        graph: Any,
        row: dict[str, Any],
        sku: dict[str, Any],
    ) -> None:
        """One roster line → an account, a cloud object, and a verdict."""
        campus_id = str(row.get("extension_attribute3") or "")
        try:
            matches = client.find_users_by_student_id(campus_id)
        except Exception as exc:
            row.update(status="LOOKUP_FAILED", details=str(exc))
            return

        if not matches:
            row.update(
                status="NOT_FOUND",
                details=f"No AD account carries campus ID {campus_id}.",
            )
            return
        if len(matches) > 1:
            # Never guessed. Two accounts with one ID is a directory problem the
            # AD audit reports as DUPLICATE_EXT3, and picking one here would
            # license whichever happened to sort first.
            row.update(
                status="AMBIGUOUS",
                details=(
                    f"{len(matches)} AD accounts carry campus ID {campus_id}: "
                    + ", ".join(match.sam_account_name or match.dn for match in matches[:4])
                    + ". Resolve the duplicate before licensing."
                ),
            )
            return

        match = matches[0]
        row["distinguished_name"] = match.dn
        row["sam_account_name"] = match.sam_account_name
        row["mail"] = match.mail
        row["user_principal_name"] = match.user_principal_name or match.mail
        # The AD display name wins over the roster's: the roster says who the
        # department meant, and this says who the ID actually belongs to. A
        # disagreement is worth seeing before a seat is spent.
        if match.display_name:
            row["ad_display_name"] = match.display_name
            if row.get("display_name") and match.display_name.casefold() != str(row["display_name"]).casefold():
                row["name_mismatch"] = True

        upn = str(row.get("user_principal_name") or "").strip()
        if not upn:
            row.update(status="NO_UPN", details="The AD account has no UPN or mail to match in Entra.")
            return

        try:
            cloud_user = graph.get_user_by_identity(upn=upn, mail=str(row.get("mail") or ""))
        except Exception as exc:
            row.update(status="LOOKUP_FAILED", details=f"Entra lookup failed: {exc}")
            return

        if not cloud_user:
            row.update(
                status="NO_CLOUD_USER",
                details=(
                    f"{upn} has not reached Entra yet. Run an AD Connect sync and preview again."
                ),
            )
            return

        row["cloud_id"] = str(cloud_user.get("id") or "")
        row["usage_location"] = str(cloud_user.get("usageLocation") or "")
        # Entra's copy of the on-prem extension attributes: what a dynamic
        # membership rule actually reads.
        # Kept exactly as Graph returns them and matched case-insensitively
        # below: a rule says `user.extensionAttribute4` and Graph answers
        # `extensionAttribute4`, and re-casing either one turns a match into a
        # miss that reads as "not synced yet" forever.
        row["cloud_extension_attributes"] = {
            str(key): str(value)
            for key, value in (cloud_user.get("onPremisesExtensionAttributes") or {}).items()
            if value
        }
        row["cloud_last_sync"] = str(cloud_user.get("onPremisesLastSyncDateTime") or "")
        try:
            # licenseAssignmentStates rather than licenseDetails: it answers
            # "do they already hold this" *and* "where did it come from", and
            # the second half decides whether a conflicting license can be
            # removed on the user at all.
            states = graph.get_license_assignment_states(row["cloud_id"])
        except Exception as exc:
            row.update(status="LOOKUP_FAILED", details=f"Could not read current licenses: {exc}")
            return

        assigned = {str(state.get("skuId") or "") for state in states}
        row["current_licenses"] = "; ".join(
            sorted(_state_label(state, self._sku_names()) for state in states)
        )
        row["group_ids"] = "; ".join(
            sorted(
                {
                    str(state.get("assignedByGroup") or "").strip()
                    for state in states
                    if str(state.get("assignedByGroup") or "").strip()
                }
            )
        )
        row["group_assigned_licenses"] = "; ".join(
            sorted(
                _state_label(state, self._sku_names())
                for state in states
                if str(state.get("assignedByGroup") or "").strip()
            )
        )

        if sku["sku_id"] in assigned:
            row.update(
                status="ALREADY_ASSIGNED",
                details=f"{sku['name']} is already on this account.",
            )
            return

        # A licence held from a group is the case a direct assignment cannot
        # win. If its service plans are exclusive with the target's, Graph
        # refuses the add - and no user-level call can remove the blocker,
        # because the group's rule owns it. Saying that here is the difference
        # between a decision and a batch of identical failures.
        inherited = [
            state for state in states if str(state.get("assignedByGroup") or "").strip()
        ]
        if inherited:
            names = self._sku_names()
            held = ", ".join(sorted(_state_label(state, names) for state in inherited))
            row.update(
                status="GROUP_LICENSED",
                details=(
                    f"This account already holds {held}. A licence assigned by a group cannot "
                    "be removed on the user, so if its service plans are mutually exclusive "
                    f"with {sku['name']} the assignment will be refused. Move the account "
                    "between groups by changing the attribute their membership rules read - "
                    "see the licensing dynamic-groups view."
                ),
            )
            return

        needs_location = (row["usage_location"] or "").upper() != str(
            self.license_cfg.get("usage_location") or "US"
        ).upper()
        row.update(
            status="READY",
            details=(
                f"Would assign {sku['name']}"
                + (
                    f" and set usage location {self.license_cfg.get('usage_location', 'US')}"
                    if needs_location
                    else ""
                )
                + "."
            ),
        )

    def _plan_group_move(
        self,
        client: Any,
        row: dict[str, Any],
        sku: dict[str, Any],
        groups: list[dict[str, Any]],
    ) -> None:
        """Turn "held from a group" into the one attribute write that fixes it."""
        try:
            detail = client.get_user_detail(str(row.get("distinguished_name") or ""))
        except Exception:
            detail = {}

        plan = plan_group_move(
            target_sku_id=sku["sku_id"],
            held_group_ids=[
                str(state).strip()
                for state in str(row.get("group_ids") or "").split(";")
                if str(state).strip()
            ],
            groups=groups,
            current_values=detail,
        )
        row["group_move"] = plan
        if not plan["actionable"]:
            row["details"] = f"{row['details']} {plan['reason']}"
            return

        if plan["already_set"]:
            # The attribute is right on-prem and the licence has not followed.
            # Two different waits hide behind that, with different owners: the
            # attribute may not have reached Entra at all, or it may be there and
            # the rule not yet re-evaluated. The cloud object says which.
            cloud_attributes = {
                str(key).casefold(): str(value)
                for key, value in (row.get("cloud_extension_attributes") or {}).items()
            }
            cloud_value = cloud_attributes.get(plan["attribute"].casefold(), "").strip()
            if cloud_value == plan["value"]:
                detail = (
                    f"{plan['attribute']} is '{plan['value']}' on-prem and in Entra, so AD "
                    f"Connect has carried it. What is outstanding is {plan['target_group']} "
                    "re-evaluating its rule and group licensing acting on the result. Nothing "
                    "else to write — re-run the preview later."
                )
            else:
                synced = str(row.get("cloud_last_sync") or "").strip()
                detail = (
                    f"{plan['attribute']} is '{plan['value']}' on the AD object but Entra still "
                    f"reads '{cloud_value or 'nothing'}', so the change has not synced yet"
                    + (f" (last sync {synced})" if synced else "")
                    + ". The group cannot evaluate a value it cannot see. If this persists, the "
                    "export is failing rather than merely slow — check AD Audit → Sync health."
                )
            row.update(status="GROUP_MOVE_PENDING", details=detail)
            return

        warning = ""
        if plan["blocking_groups"]:
            names = ", ".join(group["name"] for group in plan["blocking_groups"])
            warning = (
                f" Warning: {names} will still match after this write, so the account keeps that "
                "licence and the new one may still be refused. Those rules read something else."
            )
        row.update(
            status="NEEDS_GROUP_MOVE",
            details=(
                f"Set {plan['attribute']} to '{plan['value']}'"
                + (f" (currently '{plan['from_value']}')" if plan["from_value"] else " (currently empty)")
                + f" — that is what puts this account in {plan['target_group']}"
                + (f" and takes it out of {', '.join(plan['releases'])}" if plan["releases"] else "")
                + "." + warning
            ),
        )

    # -------------------------------------------------------------- assign

    def _retry_with_replacement(
        self,
        graph: Any,
        row: dict[str, Any],
        outcome: dict[str, Any],
        sku: dict[str, Any],
        subscribed: list[dict[str, Any]],
        message: str,
    ) -> tuple[str, dict[str, Any]]:
        """Swap a directly-held conflicting licence for the target, in one call."""
        user_id = str(row.get("cloud_id") or "").strip()
        if not user_id:
            return message, outcome
        try:
            states = graph.get_license_assignment_states(user_id)
        except Exception:
            return message, outcome

        removable = conflicting_direct_skus(
            message, subscribed_skus=subscribed, held=states
        )
        if not removable:
            # Either nothing was named, or what was named came from a group -
            # which no user-level call can remove, so there is nothing to retry.
            return message, outcome

        names = ", ".join(item["name"] for item in removable)
        try:
            graph.assign_license(
                user_id,
                add_sku_ids=[sku["sku_id"]],
                remove_sku_ids=[item["sku_id"] for item in removable],
            )
        except Exception as exc:
            return f"{message} Replacing {names} also failed: {exc}", outcome

        outcome["status"] = "REPLACED"
        outcome["license_status"] = "REPLACED"
        outcome["removed_licenses"] = names
        return f"Removed {names} and assigned {sku['name']} in one call.", outcome

    def move_groups(
        self,
        rows: list[dict[str, Any]],
        *,
        dry_run: bool,
    ) -> ImportJob:
        """Write the attribute that moves each account between licence groups.

        This is not an assignment and does not pretend to be one. Warden writes
        one attribute on the on-prem object; AD Connect has to sync it, the
        group's rule has to re-evaluate, and group-based licensing has to act —
        three systems, none of them Warden. So a live run reports QUEUED rather
        than ASSIGNED, and the way to know it worked is to preview again.
        """
        self.reload_config()
        self._require_enabled()

        planned = [
            row
            for row in rows
            if str(row.get("status")) in GROUP_MOVE_STATUSES
            and (row.get("group_move") or {}).get("actionable")
        ]
        if not planned:
            raise ValueError(
                "None of the selected rows have a group move to make — only rows the preview "
                "marked NEEDS_GROUP_MOVE carry one."
            )
        batch_max = int(self.license_cfg.get("assign_max", 500))
        if len(planned) > batch_max:
            raise ValueError(
                f"{len(planned)} rows selected but the batch cap is {batch_max} "
                "(licensing.assign_max). Run it in slices."
            )

        # One attribute, one value, for the whole batch. Two different writes in
        # one run would be two different licence outcomes under one confirmation.
        attributes = {
            (plan["ldap_attribute"], plan["value"])
            for plan in (row["group_move"] for row in planned)
        }
        if len(attributes) > 1:
            described = ", ".join(f"{attr}={value}" for attr, value in sorted(attributes))
            raise ValueError(
                f"The selection needs more than one write ({described}). Filter to one licence "
                "and run them separately."
            )

        from app.services.user_editor_service import UserEditorService

        editor = UserEditorService()
        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="license_group_move",
            target_ou=next(iter(planned))["group_move"]["target_group"],
        )

        for row in planned:
            plan = row["group_move"]
            outcome = {
                **row,
                "action": "GROUP_MOVE",
                "group_attribute": plan["attribute"],
                "group_value": plan["value"],
                "group_from_value": plan["from_value"],
                "target_group": plan["target_group"],
            }
            try:
                # The user editor owns attribute writes: it validates, logs the
                # before/after and honours dry run. A second write path here
                # would be a second thing to keep correct.
                edit = editor.edit_user(
                    str(row.get("distinguished_name") or ""),
                    {plan["ldap_attribute"]: plan["value"]},
                    dry_run=dry_run,
                )
                edited = edit.rows[0] if edit.rows else {}
                failed = str(edited.get("status", "")).upper() in {"FAILED", "ERROR"}
                outcome["status"] = "DRY_GROUP_MOVE" if dry_run else ("FAILED" if failed else "QUEUED")
                outcome["details"] = (
                    f"Would set {plan['attribute']} to '{plan['value']}'."
                    if dry_run
                    else (
                        "; ".join(str(item) for item in (edited.get("messages") or []))
                        if failed
                        else (
                            f"{plan['attribute']} set to '{plan['value']}'. The licence follows "
                            f"once AD Connect syncs the change and {plan['target_group']} "
                            "re-evaluates its rule — preview again to confirm it landed."
                        )
                    )
                )
                outcome["edit_job_id"] = edit.job_id
            except Exception as exc:
                outcome["status"] = "FAILED"
                outcome["details"] = str(exc)
            self.audit.append_event(job, outcome)

        self.audit.summarize(job)
        job.issues = [
            {
                "code": "LICENSE_GROUP_MOVE",
                "message": (
                    f"{'Planned' if dry_run else 'Wrote'} "
                    f"{next(iter(planned))['group_move']['attribute']} for {len(planned)} "
                    "account(s). Group-based licensing applies after a sync cycle and a rule "
                    "evaluation, so nothing here is licensed yet."
                ),
            }
        ]
        self.audit.save_job(job)
        return job

    def assign(
        self,
        rows: list[dict[str, Any]],
        *,
        sku: str,
        dry_run: bool,
        replace_conflicting: bool = False,
    ) -> ImportJob:
        """Assign the chosen license to the rows the operator kept."""
        self.reload_config()
        self._require_enabled()
        if not rows:
            raise ValueError("Select at least one roster row to license.")

        resolved_sku = self._resolve_sku(sku)
        batch_max = int(self.license_cfg.get("assign_max", 500))
        actionable = [row for row in rows if str(row.get("status")) in ASSIGNABLE_STATUSES]
        if not actionable:
            raise ValueError(
                "None of the selected rows can be licensed — only rows the preview marked "
                "READY (or already assigned) are eligible."
            )
        if len(actionable) > batch_max:
            raise ValueError(
                f"{len(actionable)} rows selected but the batch cap is {batch_max} "
                "(licensing.assign_max). Run it in slices."
            )

        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="license_assign",
            target_ou=resolved_sku["name"],
        )

        graph = self._graph_client()
        # Read once. `assign_license_for_user` takes the tenant's SKU list and
        # re-resolves from it, and paging subscriptions per user would turn a
        # 300-row batch into 300 extra Graph calls.
        subscribed = graph.list_subscribed_skus()
        # It resolves the SKU through the licensing config, so the chosen SKU is
        # handed over as a one-off type entry rather than by rewriting config.
        chosen_cfg = {
            **self.license_cfg,
            "_roster": {"sku_id": resolved_sku["sku_id"], "sku_name": resolved_sku["name"]},
        }

        for row in actionable:
            outcome = dict(row)
            outcome["sku_id"] = resolved_sku["sku_id"]
            outcome["license_name"] = resolved_sku["name"]
            upn = str(row.get("user_principal_name") or row.get("mail") or "").strip()

            if dry_run:
                outcome["status"] = "DRY_ASSIGN"
                outcome["license_status"] = "DRY_ASSIGN"
                outcome["details"] = (
                    f"Would assign {resolved_sku['name']} to {upn}."
                    + (
                        " Any directly-assigned licence Graph names as conflicting would be "
                        "removed in the same call."
                        if replace_conflicting
                        else ""
                    )
                )
                self.audit.append_event(job, outcome)
                continue

            result = assign_license_for_user(
                graph,
                upn=upn,
                user_type="_roster",
                license_cfg=chosen_cfg,
                subscribed_skus=subscribed,
                # Already resolved in the preview, and re-resolved by the call
                # itself; no reason to wait for a user that is known to exist.
                wait_for_user=lambda identity, timeout, poll: graph.get_user_by_identity(upn=identity),
            )
            outcome["status"] = result.get("status", "FAILED")
            outcome["license_status"] = result.get("status", "FAILED")
            message = result.get("message", "")
            if outcome["status"] == "FAILED" and replace_conflicting:
                # Retry once, removing only what Graph itself named. The first
                # attempt is what identifies the conflict - Microsoft publishes
                # no exclusivity table - so this can never remove a licence on a
                # guess, and never one the account holds through a group.
                message, outcome = self._retry_with_replacement(
                    graph, row, outcome, resolved_sku, subscribed, message
                )
            if outcome["status"] == "FAILED":
                # "service plans <guid>,<guid> are mutually exclusive" is true and
                # unusable. Turn the GUIDs back into the licenses they belong to,
                # and say whether the blocking one can be removed here at all.
                try:
                    states = graph.get_license_assignment_states(str(row.get("cloud_id") or ""))
                except Exception:
                    states = []
                message = explain_license_conflict(
                    message,
                    subscribed_skus=subscribed,
                    held=states,
                    target_name=resolved_sku["name"],
                )
            outcome["details"] = message
            self.audit.append_event(job, outcome)

        skipped = [row for row in rows if str(row.get("status")) not in ASSIGNABLE_STATUSES]
        for row in skipped:
            outcome = dict(row)
            outcome["license_status"] = "SKIPPED"
            outcome["details"] = (
                f"Not eligible: the preview marked this row {row.get('status')}."
            )
            outcome["status"] = "SKIPPED"
            self.audit.append_event(job, outcome)

        self.audit.summarize(job)
        job.summary["LICENSE_NAME"] = resolved_sku["name"]
        job.issues = [
            {
                "code": "LICENSE_ASSIGN_COMPLETE",
                "message": (
                    f"{'Planned' if dry_run else 'Assigned'} {resolved_sku['name']} for "
                    f"{len(actionable)} account(s); {len(skipped)} skipped as ineligible."
                ),
            }
        ]
        self.audit.save_job(job)
        return job
