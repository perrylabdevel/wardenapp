from __future__ import annotations

from typing import Any

from app.ad.client import ADClient, build_ad_config
from app.audit.logger import ImportJob, build_audit_logger
from app.config import get_settings, load_yaml_config, project_root
from app.transform.names import build_email, build_sam_account_base, display_name, truncate_for_suffix
from app.transform.proxy import (
    diff_proxy_addresses,
    expected_proxy_addresses,
    merge_proxy_addresses,
)

# API field name -> LDAP attribute name
FIELD_TO_LDAP: dict[str, str] = {
    "given_name": "givenName",
    "surname": "sn",
    "display_name": "displayName",
    "mail": "mail",
    "user_principal_name": "userPrincipalName",
    "sam_account_name": "sAMAccountName",
    "extension_attribute1": "extensionAttribute1",
    "extension_attribute3": "extensionAttribute3",
    "extension_attribute9": "extensionAttribute9",
    "country": "c",
    "ms_np_allow_dialin": "msNPAllowDialin",
}

DEFAULT_EDITABLE_FIELDS = list(FIELD_TO_LDAP.keys())


class UserEditorService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")
        self.audit = build_audit_logger(self.config, project_root())
        editor_cfg = self.config.get("user_editor", {}) or {}
        self.editor_cfg = editor_cfg
        self.onmicrosoft_domain = editor_cfg.get("onmicrosoft_domain", "mvsu.onmicrosoft.com")
        configured = editor_cfg.get("editable_attributes") or DEFAULT_EDITABLE_FIELDS
        self.editable_fields = [field for field in configured if field in FIELD_TO_LDAP]

    def _ad_client(self) -> ADClient:
        if not self.settings.ad_bind_user or not self.settings.ad_bind_password:
            raise ValueError(
                "AD credentials are not configured. Copy .env.example to .env and set AD_BIND_USER / AD_BIND_PASSWORD."
            )
        ad_config = build_ad_config(self.config)
        return ADClient(ad_config, self.settings.ad_bind_user, self.settings.ad_bind_password)

    def _editor_enabled(self) -> None:
        if not self.editor_cfg.get("enabled", True):
            raise ValueError("User editor is disabled in config.yaml (user_editor.enabled).")

    def search_users(self, query: str, *, limit: int = 25) -> list[dict[str, Any]]:
        self.reload_config()
        self._editor_enabled()
        with self._ad_client() as client:
            matches = client.search_users(query, limit=limit)
        return [self._attach_proxy_diff(match) for match in matches]

    def get_user(self, user_dn: str) -> dict[str, Any]:
        self.reload_config()
        self._editor_enabled()
        with self._ad_client() as client:
            detail = client.get_user_detail(user_dn)
        return self._attach_proxy_diff(detail)

    def _attach_proxy_diff(self, detail: dict[str, Any]) -> dict[str, Any]:
        mail = detail.get("mail", "")
        upn = detail.get("user_principal_name", "")
        if not mail:
            detail["proxy_diff"] = {"healthy": True, "current": detail.get("proxy_addresses", []), "expected": [], "entries": []}
            return detail
        try:
            # On-prem set excludes the onmicrosoft alias: it is cloud-owned (MOERA)
            # and Entra's proxy calculation discards on-prem *.onmicrosoft.com values.
            expected = expected_proxy_addresses(mail, upn, onmicrosoft_domain="")
        except ValueError:
            detail["proxy_diff"] = {"healthy": False, "current": detail.get("proxy_addresses", []), "expected": [], "entries": []}
            return detail
        diff = diff_proxy_addresses(
            detail.get("proxy_addresses", []),
            expected,
            mail=mail,
            upn=upn,
            sam=detail.get("sam_account_name", ""),
        )
        detail["proxy_diff"] = diff.to_dict()
        return detail

    def _graph_client(self):
        from app.azure.graph_client import GraphDirectoryClient

        if not all(
            [
                self.settings.azure_tenant_id,
                self.settings.azure_client_id,
                self.settings.azure_client_secret,
            ]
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

    def cloud_check(self, user_dn: str) -> dict[str, Any]:
        from app.transform.cloud_check import build_cloud_check_result, normalize_deleted_users

        self.reload_config()
        self._editor_enabled()
        if not self.editor_cfg.get("cloud_check_enabled", True):
            raise ValueError("Cloud check is disabled in config.yaml (user_editor.cloud_check_enabled).")

        with self._ad_client() as client:
            on_prem = self._attach_proxy_diff(client.get_user_detail(user_dn))

        graph = self._graph_client()
        graph_configured = graph is not None
        graph_error: str | None = None
        cloud_user: dict[str, Any] | None = None
        deleted_raw: list[dict[str, Any]] = []
        exo_proxy_addresses: list[str] | None = None
        exo_error: str | None = None
        exo_cfg = self.editor_cfg.get("exo", {}) or {}

        if not graph_configured:
            graph_error = (
                "Microsoft Graph is not configured. Set AZURE_TENANT_ID, "
                "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET in .env."
            )
        else:
            mail = on_prem.get("mail", "")
            upn = on_prem.get("user_principal_name", "")
            try:
                cloud_user = graph.get_user_by_identity(upn=upn, mail=mail)
                proxy_candidates: list[str] = []
                if mail:
                    try:
                        expected = expected_proxy_addresses(
                            mail,
                            upn,
                            onmicrosoft_domain=self.onmicrosoft_domain,
                        )
                        proxy_candidates = list(expected)
                    except ValueError:
                        proxy_candidates = []
                deleted_raw = graph.find_deleted_users(
                    mail=mail,
                    upn=upn,
                    proxy_addresses=proxy_candidates,
                )
            except Exception as exc:
                graph_error = str(exc)

        if (
            exo_cfg.get("enabled", True)
            and str(exo_cfg.get("execution", "manual")).lower() in ("winrm", "local")
            and on_prem.get("mail")
        ):
            from app.ad.exo import ExoExecutionError, fetch_mailbox_email_addresses

            identity = on_prem.get("user_principal_name") or on_prem.get("mail", "")
            try:
                exo_proxy_addresses = fetch_mailbox_email_addresses(
                    identity,
                    exo_config=exo_cfg,
                    bind_user=self.settings.ad_bind_user,
                    bind_password=self.settings.ad_bind_password,
                    adsync_config=self.config.get("adsync", {}),
                )
            except ExoExecutionError as exc:
                exo_error = str(exc)

        return build_cloud_check_result(
            on_prem,
            graph_configured=graph_configured,
            cloud_user=cloud_user,
            deleted_conflicts=normalize_deleted_users(deleted_raw),
            graph_error=graph_error,
            onmicrosoft_domain=self.onmicrosoft_domain,
            exo_proxy_addresses=exo_proxy_addresses,
            exo_error=exo_error,
        )

    def fix_cloud_alias(self, user_dn: str, *, dry_run: bool) -> ImportJob:
        """Repair stale onmicrosoft aliases on the cloud mailbox (Phase 3)."""
        from app.ad.exo import ExoExecutionError, run_exo_script
        from app.transform.exo_script import build_alias_fix_script, plan_cloud_alias_fix

        self.reload_config()
        self._editor_enabled()
        exo_cfg = self.editor_cfg.get("exo", {}) or {}
        if not exo_cfg.get("enabled", True):
            raise ValueError("Cloud alias fix is disabled in config.yaml (user_editor.exo.enabled).")

        job = self.audit.create_job(dry_run=dry_run, source_files=[], run_type="user_cloud_fix", target_ou="")

        with self._ad_client() as client:
            on_prem = client.get_user_detail(user_dn)
        mail = on_prem.get("mail", "")
        upn = on_prem.get("user_principal_name", "")
        sam = on_prem.get("sam_account_name", "")

        graph = self._graph_client()
        if graph is None:
            raise ValueError(
                "Microsoft Graph is not configured. Set AZURE_TENANT_ID, "
                "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET in .env."
            )
        cloud_user = graph.get_user_by_identity(upn=upn, mail=mail)
        if cloud_user is None:
            raise ValueError("No matching Entra ID user found by UPN or mail — nothing to fix in the cloud.")

        cloud_proxies = cloud_user.get("proxyAddresses") or []
        if isinstance(cloud_proxies, str):
            cloud_proxies = [cloud_proxies]
        plan = plan_cloud_alias_fix(
            [str(item) for item in cloud_proxies],
            mail=mail,
            upn=upn,
            sam=sam,
            onmicrosoft_domain=self.onmicrosoft_domain,
        )
        script = build_alias_fix_script(
            plan,
            app_id=str(exo_cfg.get("app_id", "")),
            certificate_thumbprint=str(exo_cfg.get("certificate_thumbprint", "")),
            organization=str(exo_cfg.get("organization", self.onmicrosoft_domain)),
        )
        execution = str(exo_cfg.get("execution", "manual")).lower()

        row: dict[str, Any] = {
            "action": "FIX_CLOUD_ALIAS",
            "distinguished_name": user_dn,
            "display_name": on_prem.get("display_name", ""),
            "extension_attribute3": on_prem.get("extension_attribute3", ""),
            "plan": plan.to_dict(),
            "script": script,
            "execution": execution,
            "cloud_proxy_addresses": [str(item) for item in cloud_proxies],
        }

        if not plan.has_changes:
            row["status"] = "SKIPPED"
            row["messages"] = ["Cloud onmicrosoft alias already matches the current identity"]
        elif dry_run:
            row["status"] = "DRY_CLOUD_FIX"
            row["messages"] = [
                f"Would add {len(plan.add)} and remove {len(plan.remove)} onmicrosoft alias(es) "
                f"via Exchange Online ({execution})"
            ]
        elif execution == "manual":
            row["status"] = "MANUAL"
            row["messages"] = [
                "user_editor.exo.execution is 'manual' — run the generated script in an "
                "Exchange Online PowerShell session, then re-run the cloud check."
            ]
        else:
            try:
                result = run_exo_script(
                    script,
                    exo_config=exo_cfg,
                    bind_user=self.settings.ad_bind_user,
                    bind_password=self.settings.ad_bind_password,
                    adsync_config=self.config.get("adsync", {}),
                )
                row["status"] = "FIXED"
                row["messages"] = [result.get("output") or "Cloud aliases updated"]
                row["target_host"] = result.get("target", "")
            except ExoExecutionError as exc:
                row["status"] = "FAILED"
                row["messages"] = [str(exc)]

        self.audit.append_event(job, row)
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job

    def remove_deleted_object(self, object_id: str, *, dry_run: bool) -> ImportJob:
        """Permanently purge a deleted Entra object holding a conflicting address."""
        from app.transform.cloud_check import normalize_deleted_users

        self.reload_config()
        self._editor_enabled()
        if not self.editor_cfg.get("allow_deleted_object_removal", False):
            raise ValueError(
                "Deleted-object removal is disabled. Set user_editor.allow_deleted_object_removal: true "
                "in config.yaml to enable this destructive action."
            )

        graph = self._graph_client()
        if graph is None:
            raise ValueError(
                "Microsoft Graph is not configured. Set AZURE_TENANT_ID, "
                "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET in .env."
            )

        target = graph.get_deleted_user(object_id)
        if not target:
            raise ValueError(f"Deleted object {object_id} was not found (already purged or restored?).")
        normalized = normalize_deleted_users([target])[0]

        job = self.audit.create_job(
            dry_run=dry_run, source_files=[], run_type="deleted_object_removal", target_ou=""
        )
        row: dict[str, Any] = {
            "action": "REMOVE_DELETED_OBJECT",
            "object_id": object_id,
            "display_name": normalized.get("display_name", ""),
            "user_principal_name": normalized.get("user_principal_name", ""),
            "proxy_addresses": normalized.get("proxy_addresses", []),
            "deleted_date_time": normalized.get("deleted_date_time", ""),
        }
        if dry_run:
            row["status"] = "DRY_REMOVE"
            row["messages"] = ["Would permanently purge this deleted Entra object (irreversible)"]
        else:
            try:
                graph.delete_deleted_item(object_id)
                row["status"] = "REMOVED"
                row["messages"] = ["Deleted object permanently purged from Entra ID"]
            except Exception as exc:
                row["status"] = "FAILED"
                row["messages"] = [str(exc)]

        self.audit.append_event(job, row)
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job

    def _validate_updates(self, client: ADClient, user_dn: str, updates: dict[str, Any]) -> dict[str, str]:
        unknown = sorted(set(updates) - set(self.editable_fields))
        if unknown:
            raise ValueError(f"Attributes not editable: {', '.join(unknown)}")

        ldap_changes: dict[str, Any] = {}
        for field, value in updates.items():
            if value is None:
                continue
            ldap_key = FIELD_TO_LDAP[field]
            if field == "ms_np_allow_dialin":
                ldap_changes[ldap_key] = bool(value)
            else:
                ldap_changes[ldap_key] = str(value).strip() if value is not None else ""

        new_id = updates.get("extension_attribute3")
        if new_id:
            existing = client.find_user_by_student_id(str(new_id).strip())
            if existing and existing.dn.casefold() != user_dn.casefold():
                raise ValueError(f"extensionAttribute3 {new_id} already belongs to another account")

        for mail_field in ("mail", "user_principal_name"):
            candidate = updates.get(mail_field)
            if not candidate:
                continue
            existing = client.find_user_by_mail(str(candidate).strip())
            if existing and existing.dn.casefold() != user_dn.casefold():
                raise ValueError(f"{mail_field} {candidate} already belongs to another account")

        new_sam = updates.get("sam_account_name")
        if new_sam:
            existing = client.find_user_by_sam(str(new_sam).strip())
            if existing and existing.dn.casefold() != user_dn.casefold():
                raise ValueError(f"sAMAccountName {new_sam} already belongs to another account")

        return ldap_changes

    def edit_user(self, user_dn: str, updates: dict[str, Any], *, dry_run: bool) -> ImportJob:
        self.reload_config()
        self._editor_enabled()
        job = self.audit.create_job(dry_run=dry_run, source_files=[], run_type="user_edit", target_ou="")

        with self._ad_client() as client:
            before = client.get_user_detail(user_dn)
            ldap_changes = self._validate_updates(client, user_dn, updates)
            row = {
                "action": "EDIT",
                "distinguished_name": user_dn,
                "display_name": before.get("display_name", ""),
                "extension_attribute3": before.get("extension_attribute3", ""),
                "before": {key: before.get(key) for key in updates if key in before},
                "after": updates,
                "ldap_changes": ldap_changes,
            }
            if not ldap_changes:
                row["status"] = "SKIPPED"
                row["messages"] = ["No editable changes submitted"]
                self.audit.append_event(job, row)
                self.audit.summarize(job)
                self.audit.save_job(job)
                return job

            if dry_run:
                row["status"] = "DRY_EDIT"
                row["messages"] = [f"Would update {len(ldap_changes)} attribute(s)"]
            else:
                try:
                    client.update_user_attributes(user_dn, ldap_changes)
                    row["status"] = "UPDATED"
                    row["messages"] = [f"Updated {len(ldap_changes)} attribute(s)"]
                except Exception as exc:
                    row["status"] = "FAILED"
                    row["messages"] = [str(exc)]
            self.audit.append_event(job, row)

        self.audit.summarize(job)
        self.audit.save_job(job)
        return job

    def heal_proxies(
        self,
        user_dn: str,
        *,
        dry_run: bool,
        keep_aliases: list[str] | None = None,
        run_adsync: bool = False,
    ) -> ImportJob:
        self.reload_config()
        self._editor_enabled()
        if not self.editor_cfg.get("allow_proxy_heal", True):
            raise ValueError("Proxy heal is disabled in config.yaml (user_editor.allow_proxy_heal).")

        job = self.audit.create_job(dry_run=dry_run, source_files=[], run_type="user_heal", target_ou="")
        adsync_result = None

        with self._ad_client() as client:
            before = client.get_user_detail(user_dn)
            mail = before.get("mail", "")
            upn = before.get("user_principal_name", "")
            if not mail:
                row = {
                    "action": "HEAL_PROXIES",
                    "distinguished_name": user_dn,
                    "status": "FAILED",
                    "messages": ["mail is required to heal proxy addresses"],
                }
                self.audit.append_event(job, row)
                self.audit.summarize(job)
                self.audit.save_job(job)
                return job

            expected = expected_proxy_addresses(
                mail,
                upn,
                onmicrosoft_domain="",
                keep_aliases=keep_aliases or [],
            )
            before_proxies = list(before.get("proxy_addresses") or [])
            sam = before.get("sam_account_name", "")
            target_proxies = merge_proxy_addresses(
                before_proxies, expected, mail=mail, upn=upn, sam=sam
            )
            diff = diff_proxy_addresses(
                before_proxies,
                expected,
                mail=mail,
                upn=upn,
                sam=before.get("sam_account_name", ""),
            )
            row = {
                "action": "HEAL_PROXIES",
                "distinguished_name": user_dn,
                "display_name": before.get("display_name", ""),
                "extension_attribute3": before.get("extension_attribute3", ""),
                "before": before_proxies,
                "after": target_proxies,
                "proxy_diff": diff.to_dict(),
            }
            if diff.healthy and set(before_proxies) == set(target_proxies):
                row["status"] = "SKIPPED"
                row["messages"] = ["Proxy addresses already healthy"]
            elif dry_run:
                row["status"] = "DRY_HEAL"
                row["messages"] = [
                    "Would replace proxyAddresses with expected set "
                    "(preserving x500/sip and matching onmicrosoft aliases)"
                ]
            else:
                try:
                    client.set_proxy_addresses(user_dn, target_proxies)
                    row["status"] = "HEALED"
                    row["messages"] = ["Proxy addresses replaced with expected set"]
                except Exception as exc:
                    row["status"] = "FAILED"
                    row["messages"] = [str(exc)]
            self.audit.append_event(job, row)

        if run_adsync and not dry_run:
            from app.services.import_service import ImportService

            try:
                adsync_result = ImportService().run_adsync()
            except Exception as exc:
                adsync_result = {"status": "failed", "message": str(exc)}

        job.adsync = adsync_result
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job

    def rename_user(
        self,
        user_dn: str,
        *,
        given_name: str,
        surname: str,
        dry_run: bool,
        heal_proxies: bool = True,
        keep_aliases: list[str] | None = None,
        run_adsync: bool = False,
    ) -> ImportJob:
        self.reload_config()
        self._editor_enabled()
        if not self.editor_cfg.get("allow_rename", True):
            raise ValueError("Rename is disabled in config.yaml (user_editor.allow_rename).")

        job = self.audit.create_job(dry_run=dry_run, source_files=[], run_type="user_rename", target_ou="")
        adsync_result = None
        sam_cfg = self.config.get("sam_account", {})
        max_length = int(sam_cfg.get("max_length", 20))
        suffix_reserve = int(sam_cfg.get("suffix_reserve", 3))

        with self._ad_client() as client:
            before = client.get_user_detail(user_dn)
            mail = before.get("mail", "")
            domain = mail.split("@")[-1] if "@" in mail else self.config.get("domains", {}).get("student", "mvsu.edu")
            new_display = display_name(given_name, surname)
            base_sam = build_sam_account_base(given_name, surname)
            new_sam = truncate_for_suffix(base_sam, max_length, suffix_reserve)
            new_mail = build_email(given_name, surname, domain)
            new_upn = new_mail

            existing_sam = client.find_user_by_sam(new_sam)
            if existing_sam and existing_sam.dn.casefold() != user_dn.casefold():
                raise ValueError(f"sAMAccountName {new_sam} is already in use")
            existing_mail = client.find_user_by_mail(new_mail)
            if existing_mail and existing_mail.dn.casefold() != user_dn.casefold():
                raise ValueError(f"mail {new_mail} is already in use")

            plan = {
                "given_name": given_name,
                "surname": surname,
                "display_name": new_display,
                "sam_account_name": new_sam,
                "mail": new_mail,
                "user_principal_name": new_upn,
            }
            ldap_changes = {FIELD_TO_LDAP[k]: v for k, v in plan.items()}

            steps: list[dict[str, Any]] = []
            if dry_run:
                steps.append({"step": "update_attributes", "status": "DRY", "changes": ldap_changes})
                if heal_proxies:
                    expected = expected_proxy_addresses(
                        new_mail,
                        new_upn,
                        onmicrosoft_domain="",
                        keep_aliases=keep_aliases or [],
                    )
                    target_proxies = merge_proxy_addresses(
                        list(before.get("proxy_addresses") or []),
                        expected,
                        mail=new_mail,
                        upn=new_upn,
                        sam=new_sam,
                    )
                    steps.append({"step": "heal_proxies", "status": "DRY", "after": target_proxies})
                steps.append({"step": "rename_cn", "status": "DRY", "new_cn": new_display})
                row = {
                    "action": "RENAME",
                    "distinguished_name": user_dn,
                    "status": "DRY_RENAME",
                    "plan": plan,
                    "steps": steps,
                    "messages": ["Would rename account and update identity attributes"],
                }
                self.audit.append_event(job, row)
            else:
                current_dn = user_dn
                try:
                    client.update_user_attributes(current_dn, ldap_changes)
                    steps.append({"step": "update_attributes", "status": "OK"})
                    if heal_proxies:
                        expected = expected_proxy_addresses(
                            new_mail,
                            new_upn,
                            onmicrosoft_domain="",
                            keep_aliases=keep_aliases or [],
                        )
                        before_proxies = list(before.get("proxy_addresses") or [])
                        target_proxies = merge_proxy_addresses(
                            before_proxies,
                            expected,
                            mail=new_mail,
                            upn=new_upn,
                            sam=new_sam,
                        )
                        client.set_proxy_addresses(current_dn, target_proxies)
                        steps.append({"step": "heal_proxies", "status": "OK", "after": target_proxies})
                    current_dn = client.rename_user_cn(current_dn, new_display)
                    steps.append({"step": "rename_cn", "status": "OK", "distinguished_name": current_dn})
                    row = {
                        "action": "RENAME",
                        "distinguished_name": current_dn,
                        "status": "RENAMED",
                        "plan": plan,
                        "steps": steps,
                        "messages": ["Account renamed and proxy addresses healed"],
                    }
                except Exception as exc:
                    row = {
                        "action": "RENAME",
                        "distinguished_name": user_dn,
                        "status": "FAILED",
                        "plan": plan,
                        "steps": steps,
                        "messages": [str(exc)],
                    }
                self.audit.append_event(job, row)

        if run_adsync and not dry_run:
            from app.services.import_service import ImportService

            try:
                adsync_result = ImportService().run_adsync()
            except Exception as exc:
                adsync_result = {"status": "failed", "message": str(exc)}

        job.adsync = adsync_result
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job
