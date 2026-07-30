from __future__ import annotations

from enum import Enum
from typing import Any

from app.ad.client import ADClient, build_ad_config, excluded_ous_from_config
from app.ad.user_record import parse_cn_from_dn
from app.audit.logger import ImportJob, build_audit_logger
from app.config import get_settings, load_yaml_config, project_root
from app.services.snapshot_service import SnapshotService


class RemediationAction(str, Enum):
    MOVE_OU = "MOVE_OU"
    DISABLE = "DISABLE"


def account_delete_enabled(config: dict[str, Any]) -> bool:
    """Whether this install permits deleting AD accounts outright.

    Off by default. Warden's other retire path — disable and move to the
    DISABLED OU — is reversible and takes the account out of import lookups
    just as effectively, so an install only needs deletion if it genuinely
    wants the objects gone.
    """
    return bool((config.get("remediation") or {}).get("allow_account_delete", False))


def _enable_plan_detail(*, already_enabled: bool, destination: str) -> str:
    if already_enabled:
        base = "Already enabled"
    else:
        base = "Would enable account"
    if destination:
        return f"{base} and move to {destination}"
    return f"{base} — no move requested" if already_enabled else f"{base}, leaving it where it is"


def _enable_result_detail(*, changed: bool, destination: str, user_dn: str, final_dn: str) -> str:
    base = "Account enabled" if changed else "Account was already enabled"
    if not destination:
        return base
    if final_dn.casefold() == user_dn.casefold():
        return f"{base}; already in {destination}"
    renamed = parse_cn_from_dn(final_dn) != parse_cn_from_dn(user_dn)
    moved = f"{base} and moved to {destination}"
    return f"{moved} (renamed to {parse_cn_from_dn(final_dn)})" if renamed else moved


class RemediationService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")
        self.audit = build_audit_logger(self.config, project_root())

    def _ad_client(self) -> ADClient:
        if not self.settings.ad_bind_user or not self.settings.ad_bind_password:
            raise ValueError(
                "AD credentials are not configured. Copy .env.example to .env and set AD_BIND_USER / AD_BIND_PASSWORD."
            )
        ad_config = build_ad_config(self.config)
        return ADClient(
            ad_config,
            self.settings.ad_bind_user,
            self.settings.ad_bind_password,
            deprioritize_ous=excluded_ous_from_config(self.config),
        )

    def enable_accounts(
        self,
        accounts: list[dict[str, Any]],
        *,
        dry_run: bool,
        target_ou: str = "",
    ) -> ImportJob:
        """Re-enable AD accounts, optionally moving them out of where they sit.

        The undo for the retire path. Kept out of execute() for the same reason
        deletion is: that endpoint is classified `user.disable`, and being
        trusted to take an account out of service is not the same as being
        trusted to put one back.

        `target_ou` is the operator's answer to the question the retire path
        never has to ask — an account leaving the DISABLED OU has no obvious
        home to return to, since AD does not record where it came from. Empty
        means enable in place, which is a real choice and not a missing one.
        """
        self.reload_config()
        destination = (target_ou or "").strip()

        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="ad_enable",
            target_ou=destination,
        )

        with self._ad_client() as client:
            for item in accounts:
                user_dn = (item.get("distinguished_name") or "").strip()
                row = {
                    "action": "ENABLE",
                    "distinguished_name": user_dn,
                    "display_name": item.get("display_name", ""),
                    "extension_attribute3": item.get("extension_attribute3", ""),
                    "sam_account_name": item.get("sam_account_name", ""),
                    "mail": item.get("mail", ""),
                    "target_ou": destination,
                    "category": item.get("category", ""),
                }
                if not user_dn:
                    row["status"] = "FAILED"
                    row["details"] = "distinguished_name is required"
                    row["messages"] = [row["details"]]
                    self.audit.append_event(job, row)
                    continue

                try:
                    if dry_run:
                        # Same lookup the live path does, so a stale DN or an
                        # account someone already re-enabled is reported by the
                        # rehearsal rather than discovered mid-batch.
                        summary = client.find_user_by_dn(user_dn)
                        if summary is None:
                            raise ValueError(f"{user_dn} is not a user object (or no longer exists)")
                        row["status"] = "DRY_ENABLE"
                        row["details"] = _enable_plan_detail(
                            already_enabled=summary.enabled,
                            destination=destination,
                        )
                    else:
                        changed = client.enable_user_account(user_dn)
                        final_dn = user_dn
                        if destination:
                            final_dn = client.move_user_to_ou(
                                user_dn,
                                destination,
                                rename_on_collision=True,
                                display_name=row.get("display_name", ""),
                                sam_account_name=row.get("sam_account_name", ""),
                                extension_attribute3=row.get("extension_attribute3", ""),
                            )
                        row["status"] = "ENABLED"
                        row["details"] = _enable_result_detail(
                            changed=changed,
                            destination=destination,
                            user_dn=user_dn,
                            final_dn=final_dn,
                        )
                        row["distinguished_name"] = final_dn
                    row["messages"] = [row["details"]]
                except Exception as exc:
                    row["status"] = "FAILED"
                    row["details"] = str(exc)
                    row["messages"] = [str(exc)]

                self.audit.append_event(job, row)

        self.audit.summarize(job)
        self.audit.save_job(job)

        # The mirror of the retire correction: enabled again, and moved if the
        # operator picked a destination.
        moves = [
            (item.get("distinguished_name", ""), row["distinguished_name"])
            for item, row in zip(accounts, job.rows)
            if row.get("status") == "ENABLED"
        ]
        if moves:
            SnapshotService().mark_enabled(moves)
        return job

    def delete_accounts(
        self,
        accounts: list[dict[str, Any]],
        *,
        dry_run: bool,
    ) -> ImportJob:
        """Delete AD user objects, one job row each.

        Deliberately not folded into execute(): that endpoint is operator-tier
        and reversible, and deletion is neither. Keeping it separate means the
        permission, the typed confirmation and the config gate all apply to
        deletion alone, and an operator who may disable accounts does not
        silently gain the ability to remove them.
        """
        self.reload_config()
        if not account_delete_enabled(self.config):
            raise ValueError(
                "Account deletion is disabled. Set remediation.allow_account_delete: true "
                "in config.yaml to enable it — disable-and-move is the reversible alternative."
            )

        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="ad_delete",
            target_ou="",
        )

        with self._ad_client() as client:
            for item in accounts:
                user_dn = (item.get("distinguished_name") or "").strip()
                row = {
                    "action": "DELETE",
                    "distinguished_name": user_dn,
                    "display_name": item.get("display_name", ""),
                    "extension_attribute3": item.get("extension_attribute3", ""),
                    "sam_account_name": item.get("sam_account_name", ""),
                    "mail": item.get("mail", ""),
                    "category": item.get("category", ""),
                }
                if not user_dn:
                    row["status"] = "FAILED"
                    row["details"] = "distinguished_name is required"
                    row["messages"] = [row["details"]]
                    self.audit.append_event(job, row)
                    continue

                try:
                    if dry_run:
                        # Runs the same validation the live path does, so a bad DN
                        # or a non-user target is reported by the rehearsal.
                        summary = client.find_user_by_dn(user_dn)
                        if summary is None:
                            raise ValueError(f"{user_dn} is not a user object (or no longer exists)")
                        row["status"] = "DRY_DELETE"
                        row["details"] = (
                            f"Would delete {user_dn}"
                            f"{'' if summary.enabled else ' (disabled)'} — not reversible from Warden"
                        )
                    else:
                        client.delete_user_account(user_dn)
                        row["status"] = "DELETED"
                        row["details"] = f"Deleted {user_dn}"
                    row["messages"] = [row["details"]]
                except Exception as exc:
                    row["status"] = "FAILED"
                    row["details"] = str(exc)
                    row["messages"] = [str(exc)]

                self.audit.append_event(job, row)

        self.audit.summarize(job)
        self.audit.save_job(job)

        # Correct the shared snapshot rather than making the next screen re-scan
        # eight thousand users to learn about the handful just removed.
        deleted = [row["distinguished_name"] for row in job.rows if row.get("status") == "DELETED"]
        if deleted:
            SnapshotService().forget_accounts(deleted)
        return job

    def execute(
        self,
        actions: list[dict[str, Any]],
        *,
        dry_run: bool,
        target_ou: str = "",
    ) -> ImportJob:
        self.reload_config()
        audit_cfg = self.config.get("ad_audit", {})
        default_target = target_ou or self.config.get("ous", {}).get("student", "")
        disabled_ou = (audit_cfg.get("disabled_ou") or "OU=DISABLED,DC=mvsu,DC=edu").strip()

        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="ad_remediate",
            target_ou=default_target,
        )

        with self._ad_client() as client:
            for item in actions:
                action = RemediationAction(item.get("action", ""))
                user_dn = (item.get("distinguished_name") or "").strip()
                move_target = item.get("target_ou") or default_target
                if action == RemediationAction.DISABLE:
                    move_target = disabled_ou
                row = {
                    "action": action.value,
                    "distinguished_name": user_dn,
                    "display_name": item.get("display_name", ""),
                    "extension_attribute3": item.get("extension_attribute3", ""),
                    "sam_account_name": item.get("sam_account_name", ""),
                    "mail": item.get("mail", ""),
                    "target_ou": move_target,
                    "category": item.get("category", ""),
                }

                if not user_dn:
                    row["status"] = "FAILED"
                    row["details"] = "distinguished_name is required"
                    row["messages"] = [row["details"]]
                    self.audit.append_event(job, row)
                    continue

                try:
                    if dry_run:
                        if action == RemediationAction.MOVE_OU:
                            detail = f"Would move to {row['target_ou']}"
                        elif action == RemediationAction.DISABLE:
                            detail = f"Would disable account and move to {disabled_ou}"
                        else:
                            raise ValueError(f"Unsupported action: {action.value}")
                        row["status"] = f"DRY_{action.value}"
                        row["details"] = detail
                        row["messages"] = [detail]
                    elif action == RemediationAction.MOVE_OU:
                        client.move_user_to_ou(user_dn, row["target_ou"])
                        row["status"] = "MOVED"
                        row["details"] = f"Moved to {row['target_ou']}"
                        row["messages"] = [row["details"]]
                    elif action == RemediationAction.DISABLE:
                        client.disable_user_account(user_dn)
                        final_dn = client.move_user_to_ou(
                            user_dn,
                            disabled_ou,
                            rename_on_collision=True,
                            display_name=row.get("display_name", ""),
                            sam_account_name=row.get("sam_account_name", ""),
                            extension_attribute3=row.get("extension_attribute3", ""),
                        )
                        row["status"] = "DISABLED"
                        if final_dn.casefold() != user_dn.casefold():
                            row["details"] = (
                                f"Account disabled and moved to {disabled_ou} "
                                f"(renamed to {parse_cn_from_dn(final_dn)})"
                            )
                        else:
                            row["details"] = f"Account disabled and moved to {disabled_ou}"
                        row["messages"] = [row["details"]]
                        row["distinguished_name"] = final_dn
                    else:
                        raise ValueError(f"Unsupported action: {action.value}")
                except Exception as exc:
                    row["status"] = "FAILED"
                    row["details"] = str(exc)
                    row["messages"] = [str(exc)]

                self.audit.append_event(job, row)

        self.audit.summarize(job)
        self.audit.save_job(job)

        # A retired account moved OU and is no longer enabled — the two facts the
        # duplicate screens sort on. Correcting the snapshot beats re-fetching.
        moves = [
            (item.get("distinguished_name", ""), row["distinguished_name"])
            for item, row in zip(actions, job.rows)
            if row.get("status") == "DISABLED"
        ]
        if moves:
            SnapshotService().mark_disabled(moves)
        return job
