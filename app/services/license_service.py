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
    describe_dynamic_groups,
    describe_skus,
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

        with self._ad_client() as client:
            for row in pending:
                self._resolve_one(client, graph, row, resolved_sku)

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

    # -------------------------------------------------------------- assign

    def assign(
        self,
        rows: list[dict[str, Any]],
        *,
        sku: str,
        dry_run: bool,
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
                outcome["details"] = f"Would assign {resolved_sku['name']} to {upn}."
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
