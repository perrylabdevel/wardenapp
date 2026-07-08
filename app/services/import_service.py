from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.ad.client import ADClient, build_ad_config
from app.ad.sync import SyncExecution, SyncPolicyType, current_host, get_adsync_status, trigger_adsync
from app.audit.logger import AuditLogger, ImportJob, build_audit_logger
from app.azure.graph_client import GraphDirectoryClient
from app.azure.licensing import assign_license_for_user, license_label_for_user_type
from app.config import get_settings, load_yaml_config, project_root
from app.config_store import apply_editable_updates, get_editable_settings, save_yaml_config
from app.transform.argos_parser import ArgosRow, ParseIssue, dedupe_rows
from app.transform.names import build_password
from app.transform.planner import PlannedUser, RowStatus, SuffixStrategy
from app.transform.reconcile import RowAction, plan_user_reconcile


class ImportService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")
        self.audit = build_audit_logger(self.config, project_root())

    def get_config_summary(self) -> dict[str, Any]:
        ad_cfg = self.config.get("ad", {})
        audit_cfg = self.config.get("ad_audit", {})
        adsync = self.config.get("adsync", {})
        licensing = self.config.get("licensing", {})
        base_dn = (ad_cfg.get("base_dn") or "").strip()
        return {
            "domains": self.config.get("domains", {}),
            "ous": self.config.get("ous", {}),
            "defaults": self.config.get("defaults", {}),
            "sam_account": self.config.get("sam_account", {}),
            "import": {
                "account_enabled": self.config.get("import", {}).get("account_enabled", True),
                "force_password_change": self.config.get("import", {}).get("force_password_change", False),
                "ms_np_allow_dialin": self.config.get("import", {}).get("ms_np_allow_dialin", True),
                "allow_mixed_batch": self.config.get("import", {}).get("allow_mixed_batch", False),
                "default_batch_mode": self.config.get("import", {}).get("default_batch_mode", "strict"),
            },
            "ad": {
                "base_dn": base_dn,
            },
            "adsync": {
                "enabled": adsync.get("enabled", False),
                "host": adsync.get("host", ""),
                "execution": adsync.get("execution", "local"),
                "winrm_host": adsync.get("winrm_host", ""),
                "current_host": current_host(),
                "default_policy": adsync.get("default_policy", "delta"),
                "auto_sync_after_import": adsync.get("auto_sync_after_import", False),
            },
            "ad_audit": {
                "search_base": (audit_cfg.get("search_base") or base_dn).strip(),
                "stale_days": self.config.get("ad_audit", {}).get("stale_days", 365),
                "exclude_machine_accounts": self.config.get("ad_audit", {}).get("exclude_machine_accounts", True),
                "include_cloud_sign_in": self.config.get("ad_audit", {}).get("include_cloud_sign_in", True),
                "graph_configured": bool(
                    self.settings.azure_tenant_id
                    and self.settings.azure_client_id
                    and self.settings.azure_client_secret
                ),
                "disabled_ou": self.config.get("ad_audit", {}).get("disabled_ou", ""),
                "exclude_ous": self.config.get("ad_audit", {}).get("exclude_ous", []),
            },
            "licensing": {
                "enabled": licensing.get("enabled", False),
                "usage_location_label": licensing.get("usage_location_label", "United States"),
                "student_sku": (licensing.get("student", {}) or {}).get("sku_name", "Office A1 Students"),
                "staff_sku": (licensing.get("staff", {}) or {}).get("sku_name", "Office A1 Faculty"),
                "graph_configured": bool(
                    self.settings.azure_tenant_id
                    and self.settings.azure_client_id
                    and self.settings.azure_client_secret
                ),
            },
        }

    def get_settings_form(self) -> dict[str, Any]:
        self.reload_config()
        return get_editable_settings(self.config)

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        self.reload_config()
        merged, changed = apply_editable_updates(self.config, updates)
        if changed:
            save_yaml_config(merged)
        self.reload_config()
        return {
            "changed": changed,
            "settings": get_editable_settings(self.config),
            "summary": self.get_config_summary(),
        }

    def _adsync_settings(self) -> dict[str, Any]:
        return self.config.get("adsync", {})

    def _adsync_kwargs(self, adsync: dict[str, Any]) -> dict[str, Any]:
        execution = SyncExecution(adsync.get("execution", "local"))
        return {
            "powershell_path": adsync.get("powershell_path", "powershell.exe"),
            "execution": execution,
            "expected_host": adsync.get("host", "MVSU-AZURE"),
            "winrm_host": adsync.get("winrm_host"),
            "require_local_host": adsync.get("require_local_host", execution == SyncExecution.LOCAL),
        }

    def _adsync_credentials(self) -> tuple[str, str]:
        return self.settings.ad_bind_user, self.settings.ad_bind_password

    def run_adsync(self, policy_type: SyncPolicyType | None = None) -> dict[str, Any]:
        self.reload_config()
        adsync = self._adsync_settings()
        if not adsync.get("enabled", False):
            raise ValueError("AD sync is disabled in config.yaml.")

        policy_name = (policy_type or SyncPolicyType(adsync.get("default_policy", "delta"))).value
        policy = SyncPolicyType(policy_name)
        bind_user, bind_password = self._adsync_credentials()

        return trigger_adsync(
            policy_type=policy,
            timeout_seconds=adsync.get("timeout_seconds", 300),
            bind_user=bind_user,
            bind_password=bind_password,
            adsync_config=adsync,
            **self._adsync_kwargs(adsync),
        )

    def get_adsync_status(self) -> dict[str, Any]:
        self.reload_config()
        adsync = self._adsync_settings()
        bind_user, bind_password = self._adsync_credentials()
        return get_adsync_status(
            timeout_seconds=min(adsync.get("timeout_seconds", 300), 60),
            bind_user=bind_user,
            bind_password=bind_password,
            adsync_config=adsync,
            **self._adsync_kwargs(adsync),
        )

    def resolve_target_ou(self, user_type: str, override: str | None = None) -> str:
        target_ou = (override or "").strip() or self.config["ous"].get(user_type, "")
        if not target_ou:
            raise ValueError(
                f"Target OU for '{user_type}' is not configured. "
                f"Run AD discovery, set ous.{user_type} in config.yaml, or choose a target OU in the UI."
            )
        return target_ou

    def _ad_client(self) -> ADClient:
        if not self.settings.ad_bind_user or not self.settings.ad_bind_password:
            raise ValueError(
                "AD credentials are not configured. Copy .env.example to .env and set AD_BIND_USER / AD_BIND_PASSWORD."
            )
        ad_config = build_ad_config(self.config)
        return ADClient(ad_config, self.settings.ad_bind_user, self.settings.ad_bind_password)

    def discover(self) -> dict[str, Any]:
        self.reload_config()
        with self._ad_client() as client:
            return client.discover()

    def test_connection(self) -> dict[str, Any]:
        self.reload_config()
        with self._ad_client() as client:
            return client.test_connection()

    def preview_rows(
        self,
        rows: list[ArgosRow],
        *,
        user_type: str = "student",
        suffix_strategy: SuffixStrategy = SuffixStrategy.NUMERIC,
        target_ou_override: str | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        self.reload_config()
        unique_rows, dedupe_issues = dedupe_rows(rows)
        domain = self.config["domains"][user_type]
        target_ou = self.resolve_target_ou(user_type, target_ou_override)

        sam_cfg = self.config["sam_account"]
        ext_attr = self.config["defaults"]["extension_attribute1"][user_type]
        usage_location = self.config["defaults"]["usage_location"]

        planned: list[dict[str, Any]] = []
        issues = [issue.__dict__ for issue in dedupe_issues]

        import_cfg = self.config["import"]
        ms_np_allow_dialin = import_cfg.get("ms_np_allow_dialin", True)

        name_groups: dict[tuple[str, str], list[ArgosRow]] = defaultdict(list)
        for row in unique_rows:
            name_groups[(row.fname.strip().lower(), row.lname.strip().lower())].append(row)

        with self._ad_client() as client:
            for row in unique_rows:
                user = plan_user_reconcile(
                    row,
                    client,
                    user_type=user_type,
                    domain=domain,
                    target_ou=target_ou,
                    usage_location=usage_location,
                    extension_attribute1=ext_attr,
                    sam_max_length=sam_cfg["max_length"],
                    suffix_reserve=sam_cfg["suffix_reserve"],
                    suffix_strategy=suffix_strategy,
                    ms_np_allow_dialin=ms_np_allow_dialin,
                )
                peers = name_groups[(row.fname.strip().lower(), row.lname.strip().lower())]
                if len(peers) > 1:
                    peer_ids = ", ".join(sorted({peer.student_id for peer in peers}))
                    user.flags.append("DUPLICATE_NAME_IN_CSV")
                    user.messages.append(
                        f"Duplicate name in CSV ({len(peers)} rows) — compare IDs: {peer_ids}"
                    )
                planned.append(user.to_dict())

        return planned, issues

    def _graph_client(self) -> GraphDirectoryClient | None:
        if not (
            self.settings.azure_tenant_id
            and self.settings.azure_client_id
            and self.settings.azure_client_secret
        ):
            return None
        try:
            return GraphDirectoryClient(
                self.settings.azure_tenant_id,
                self.settings.azure_client_id,
                self.settings.azure_client_secret,
            )
        except ValueError:
            return None

    def _licensing_config(self) -> dict[str, Any]:
        return self.config.get("licensing", {}) or {}

    def assign_licenses_for_job(self, job: ImportJob, *, after_sync: bool = False) -> dict[str, Any]:
        """Assign M365 licenses to newly created accounts after Entra sync."""
        self.reload_config()
        license_cfg = self._licensing_config()
        if not license_cfg.get("enabled", False):
            return {"status": "skipped", "message": "Licensing disabled in config.yaml"}

        graph = self._graph_client()
        if graph is None:
            return {
                "status": "failed",
                "message": (
                    "Microsoft Graph is not configured. Set AZURE_TENANT_ID, "
                    "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET to assign licenses."
                ),
            }

        created_rows = [row for row in job.rows if row.get("status") == "CREATED"]
        if not created_rows:
            return {"status": "skipped", "message": "No newly created accounts to license"}

        try:
            subscribed_skus = graph.list_subscribed_skus()
        except Exception as exc:
            return {"status": "failed", "message": f"Could not read tenant SKUs: {exc}"}

        initial_wait = float(license_cfg.get("after_sync_wait_seconds", 20)) if after_sync else 0.0
        usage_label = str(license_cfg.get("usage_location_label") or "United States")
        results: list[dict[str, Any]] = []
        summary = {"ASSIGNED": 0, "ALREADY_ASSIGNED": 0, "FAILED": 0}

        for index, row in enumerate(created_rows):
            upn = str(row.get("user_principal_name") or row.get("mail") or "").strip()
            user_type = str(row.get("user_type") or "student").strip().lower()
            license_label = license_label_for_user_type(user_type, license_cfg)
            if not upn:
                result = {"status": "FAILED", "message": "Missing user principal name for license assignment"}
            else:
                try:
                    result = assign_license_for_user(
                        graph,
                        upn=upn,
                        user_type=user_type,
                        license_cfg=license_cfg,
                        subscribed_skus=subscribed_skus,
                        wait_for_user=graph.wait_for_user_by_upn,
                        initial_wait_seconds=initial_wait if index == 0 else 0,
                    )
                except Exception as exc:
                    result = {"status": "FAILED", "message": str(exc)}

            summary[result["status"]] = summary.get(result["status"], 0) + 1
            row.setdefault("messages", [])
            if result["status"] in {"ASSIGNED", "ALREADY_ASSIGNED"}:
                row["license_status"] = result["status"]
                row["messages"].append(result["message"])
            else:
                row["license_status"] = "FAILED"
                row["messages"].append(
                    result.get("message")
                    or f"Failed to assign {license_label} ({usage_label})"
                )
            results.append(
                {
                    "student_id": row.get("student_id"),
                    "user_principal_name": upn,
                    "user_type": user_type,
                    "license": license_label,
                    **result,
                }
            )

        job.summary["LICENSE_ASSIGNED"] = summary.get("ASSIGNED", 0)
        job.summary["LICENSE_ALREADY_ASSIGNED"] = summary.get("ALREADY_ASSIGNED", 0)
        job.summary["LICENSE_FAILED"] = summary.get("FAILED", 0)
        status = "completed"
        if summary.get("FAILED"):
            status = "partial" if summary.get("ASSIGNED") or summary.get("ALREADY_ASSIGNED") else "failed"
        return {"status": status, "results": results, "summary": summary}

    def annotate_dry_run_licenses(self, job: ImportJob) -> None:
        license_cfg = self._licensing_config()
        if not license_cfg.get("enabled", False):
            return
        usage_label = str(license_cfg.get("usage_location_label") or "United States")
        for row in job.rows:
            if row.get("status") != "DRY_CREATE":
                continue
            user_type = str(row.get("user_type") or "student").strip().lower()
            license_label = license_label_for_user_type(user_type, license_cfg)
            row.setdefault("messages", [])
            row["messages"].append(
                f"Would assign {license_label} with usage location {usage_label} after Entra sync"
            )

    def execute_import(
        self,
        planned_users: list[PlannedUser],
        *,
        source_files: list[str],
        dry_run: bool,
        adsync_result: dict[str, Any] | None = None,
    ) -> ImportJob:
        self.reload_config()
        target_ou = planned_users[0].target_ou if planned_users else ""
        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=source_files,
            run_type="import",
            target_ou=target_ou,
        )
        import_cfg = self.config["import"]

        if dry_run:
            for user in planned_users:
                payload = user.to_dict()
                payload["status"] = f"DRY_{user.action}"
                self.audit.append_event(job, payload)
            self.annotate_dry_run_licenses(job)
            job.adsync = adsync_result
            self.audit.summarize(job)
            self.audit.save_job(job)
            return job

        with self._ad_client() as client:
            for user in planned_users:
                payload = user.to_dict()
                action = RowAction(user.action or user.suggested_action or RowAction.SKIP.value)

                if action == RowAction.SKIP:
                    payload["status"] = RowStatus.SKIPPED.value
                    payload["messages"] = [*user.messages, "Skipped by reconcile action"]
                    self.audit.append_event(job, payload)
                    continue

                if action in {RowAction.UPDATE, RowAction.LINK}:
                    target_dn = (user.ad_existing or {}).get("distinguished_name", "")
                    if not target_dn:
                        payload["status"] = RowStatus.FAILED.value
                        payload["messages"] = [*user.messages, "UPDATE/LINK requires ad_existing.distinguished_name"]
                        self.audit.append_event(job, payload)
                        continue
                    try:
                        client.update_user(
                            target_dn,
                            given_name=user.given_name,
                            surname=user.surname,
                            display_name=user.display_name,
                            mail=user.mail,
                            user_principal_name=user.user_principal_name or user.mail,
                            extension_attribute1=user.extension_attribute1,
                            extension_attribute3=user.extension_attribute3,
                            extension_attribute9=user.extension_attribute9,
                            usage_location=user.usage_location,
                            link_only=action == RowAction.LINK,
                        )
                        payload["status"] = (
                            RowStatus.LINKED.value if action == RowAction.LINK else RowStatus.UPDATED.value
                        )
                        payload["distinguished_name"] = target_dn
                        payload["messages"] = [
                            *user.messages,
                            "Linked Argos identifiers to existing AD account"
                            if action == RowAction.LINK
                            else "Updated existing AD account from Argos",
                        ]
                    except Exception as exc:
                        payload["status"] = RowStatus.FAILED.value
                        payload["messages"] = [*user.messages, str(exc)]
                    self.audit.append_event(job, payload)
                    continue

                if user.status in {RowStatus.FAILED, RowStatus.DUPLICATE_ID}:
                    payload["status"] = RowStatus.SKIPPED.value
                    payload["messages"] = [*user.messages, "Skipped — row not eligible for create"]
                    self.audit.append_event(job, payload)
                    continue

                try:
                    dn = client.create_user(
                        target_ou=user.target_ou,
                        sam_account_name=user.sam_account_name,
                        user_principal_name=user.user_principal_name,
                        given_name=user.given_name,
                        surname=user.surname,
                        display_name=user.display_name,
                        mail=user.mail,
                        password=user.password,
                        extension_attribute1=user.extension_attribute1,
                        extension_attribute3=user.extension_attribute3,
                        extension_attribute9=user.extension_attribute9,
                        usage_location=user.usage_location,
                        account_enabled=import_cfg.get("account_enabled", True),
                        force_password_change=import_cfg.get("force_password_change", False),
                        ms_np_allow_dialin=user.ms_np_allow_dialin,
                    )
                    payload["status"] = RowStatus.CREATED.value
                    payload["distinguished_name"] = dn
                    payload["messages"] = [*user.messages, "User created in Active Directory"]
                except Exception as exc:
                    payload["status"] = RowStatus.FAILED.value
                    payload["messages"] = [*user.messages, str(exc)]

                self.audit.append_event(job, payload)

        job.adsync = adsync_result
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job

    def save_preview_report(
        self,
        *,
        planned_rows: list[dict[str, Any]],
        issues: list[dict[str, Any]],
        source_files: list[str],
        target_ou: str,
    ) -> ImportJob:
        self.reload_config()
        job = self.audit.create_job(
            dry_run=False,
            source_files=source_files,
            run_type="preview",
            target_ou=target_ou,
        )
        for row in planned_rows:
            self.audit.append_event(job, row)
        for issue in issues:
            self.audit.append_issue(job, issue)
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job


def dicts_to_planned_users(rows: list[dict[str, Any]]) -> list[PlannedUser]:
    planned: list[PlannedUser] = []
    for row in rows:
        # Always regenerate server-side — never trust a password from the client payload.
        password = build_password(row["student_id"], row["given_name"], row["surname"])
        planned.append(
            PlannedUser(
                source_file=row["source_file"],
                line_number=row["line_number"],
                student_id=row["student_id"],
                user_type=row["user_type"],
                given_name=row["given_name"],
                surname=row["surname"],
                display_name=row["display_name"],
                sam_account_name=row["sam_account_name"],
                user_principal_name=row["user_principal_name"],
                mail=row["mail"],
                password=password,
                extension_attribute1=row["extension_attribute1"],
                extension_attribute3=row["extension_attribute3"],
                extension_attribute9=row["extension_attribute9"],
                usage_location=row["usage_location"],
                target_ou=row["target_ou"],
                ms_np_allow_dialin=row.get("ms_np_allow_dialin", True),
                status=RowStatus(row.get("status", RowStatus.READY.value)),
                flags=row.get("flags", []),
                messages=row.get("messages", []),
                action=row.get("action", RowAction.CREATE.value),
                suggested_action=row.get("suggested_action", row.get("action", RowAction.CREATE.value)),
                ad_existing=row.get("ad_existing"),
            )
        )
    return planned
