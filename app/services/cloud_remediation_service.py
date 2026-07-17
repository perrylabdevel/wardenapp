from __future__ import annotations

from enum import Enum
from typing import Any

from app.audit.logger import ImportJob, build_audit_logger
from app.azure.graph_client import GraphDirectoryClient
from app.config import get_settings, load_yaml_config, project_root


class CloudRemediationAction(str, Enum):
    DISABLE = "DISABLE"


class CloudRemediationService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")
        self.audit = build_audit_logger(self.config, project_root())

    def _graph_client(self) -> GraphDirectoryClient:
        if not all(
            [
                self.settings.azure_tenant_id,
                self.settings.azure_client_id,
                self.settings.azure_client_secret,
            ]
        ):
            raise ValueError(
                "Microsoft Graph is not configured. Set AZURE_TENANT_ID, "
                "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET in .env."
            )
        return GraphDirectoryClient(
            self.settings.azure_tenant_id,
            self.settings.azure_client_id,
            self.settings.azure_client_secret,
        )

    def execute(
        self,
        actions: list[dict[str, Any]],
        *,
        dry_run: bool,
    ) -> ImportJob:
        self.reload_config()
        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="cloud_remediate",
            target_ou="Entra ID",
        )

        client = self._graph_client()
        for item in actions:
            action = CloudRemediationAction(item.get("action", ""))
            cloud_id = (item.get("cloud_id") or "").strip()
            row = {
                "action": action.value,
                "cloud_id": cloud_id,
                "display_name": item.get("display_name", ""),
                "mail": item.get("mail", ""),
                "user_principal_name": item.get("user_principal_name", ""),
                "category": item.get("category", ""),
                "on_premises_sync_enabled": item.get("on_premises_sync_enabled"),
                "distinguished_name": item.get("distinguished_name", ""),
            }

            if not cloud_id:
                row["status"] = "FAILED"
                row["details"] = "cloud_id is required"
                row["messages"] = [row["details"]]
                self.audit.append_event(job, row)
                continue

            try:
                if action != CloudRemediationAction.DISABLE:
                    raise ValueError(f"Unsupported action: {action.value}")
                if dry_run:
                    detail = "Would disable account in Entra ID"
                    if row.get("on_premises_sync_enabled"):
                        detail += " (synced — on-prem may re-enable on next AD Connect cycle)"
                    row["status"] = "DRY_DISABLE"
                    row["details"] = detail
                    row["messages"] = [detail]
                else:
                    client.set_account_enabled(cloud_id, enabled=False)
                    detail = "Account disabled in Entra ID"
                    if row.get("on_premises_sync_enabled"):
                        detail += " — disable on-premises if this account is hybrid-synced"
                    row["status"] = "DISABLED"
                    row["details"] = detail
                    row["messages"] = [detail]
            except Exception as exc:
                row["status"] = "FAILED"
                row["details"] = str(exc)
                row["messages"] = [str(exc)]

            self.audit.append_event(job, row)

        self.audit.summarize(job)
        self.audit.save_job(job)
        return job
