from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.ad.client import ADClient
from app.audit.logger import ImportJob
from app.documents.student_sso import StudentSsoDocumentService
from app.transform.names import (
    build_email,
    build_password,
    build_sam_account_base,
    display_name,
    password_identity_conflict,
    truncate_for_suffix,
)
from app.transform.proxy import (
    diff_proxy_addresses,
    expected_proxy_addresses,
    merge_proxy_addresses,
)
from app.services.base import ConfigBackedService

if TYPE_CHECKING:
    from app.transform.auth_phone import AuthPhoneRisk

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
    # The licensing marker a dynamic group rule can key on without overloading
    # a field that already means something else.
    "extension_attribute4": "extensionAttribute4",
    "extension_attribute9": "extensionAttribute9",
    "country": "c",
    "ms_np_allow_dialin": "msNPAllowDialin",
}

DEFAULT_EDITABLE_FIELDS = list(FIELD_TO_LDAP.keys())


class UserEditorService(ConfigBackedService):
    def configure(self) -> None:
        editor_cfg = self.config.get("user_editor", {}) or {}
        self.editor_cfg = editor_cfg
        self.onmicrosoft_domain = editor_cfg.get("onmicrosoft_domain", "mvsu.onmicrosoft.com")
        configured = editor_cfg.get("editable_attributes") or DEFAULT_EDITABLE_FIELDS
        self.editable_fields = [field for field in configured if field in FIELD_TO_LDAP]

    def _editor_enabled(self) -> None:
        if not self.editor_cfg.get("enabled", True):
            raise ValueError("User editor is disabled in config.yaml (user_editor.enabled).")

    def search_users(self, query: str, *, limit: int = 25) -> list[dict[str, Any]]:
        self.reload_config()
        self._editor_enabled()
        with self._ad_client() as client:
            ad_matches = client.search_users(query, limit=limit)
        results = [self._attach_proxy_diff(match) for match in ad_matches]
        seen = {
            value.casefold()
            for match in results
            for value in (match.get("user_principal_name"), match.get("mail"))
            if value
        }

        graph = self._graph_client(required=False)
        if graph is None or len(results) >= limit:
            return results[:limit]

        for user in graph.search_users(query, limit=limit):
            detail = self._graph_user_to_editor_detail(user)
            keys = {
                value.casefold()
                for value in (detail.get("user_principal_name"), detail.get("mail"))
                if value
            }
            if keys & seen:
                continue
            if detail.get("on_premises_sync_enabled") and not detail.get("cloud_only"):
                continue
            results.append(self._attach_cloud_proxy_diff(detail))
            seen |= keys
            if len(results) >= limit:
                break
        return results[:limit]

    def get_user(self, user_dn: str) -> dict[str, Any]:
        from app.services.student_pilot_migration_service import check_migration_eligibility

        self.reload_config()
        self._editor_enabled()
        with self._ad_client() as client:
            detail = client.get_user_detail(user_dn)
        detail = self._attach_proxy_diff(detail)
        detail["student_pilot"] = check_migration_eligibility(detail, self.config)
        return detail

    def get_cloud_user(self, *, cloud_id: str = "", upn: str = "") -> dict[str, Any]:
        self.reload_config()
        self._editor_enabled()
        graph = self._graph_client(required=False)
        if graph is None:
            raise ValueError(
                "Microsoft Graph is not configured. Set AZURE_TENANT_ID, "
                "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET in .env."
            )
        cloud_user = None
        if cloud_id.strip():
            cloud_user = graph.get_user_by_id(cloud_id.strip())
        elif upn.strip():
            cloud_user = graph.get_user_by_identity(upn=upn.strip())
        if not cloud_user:
            raise ValueError("Cloud user not found in Entra ID.")
        return self._attach_cloud_proxy_diff(self._graph_user_to_editor_detail(cloud_user))

    def _graph_user_to_editor_detail(self, user: dict[str, Any]) -> dict[str, Any]:
        from app.transform.cloud_check import _normalize_cloud_user

        normalized = _normalize_cloud_user(user)
        synced_raw = user.get("onPremisesSyncEnabled", user.get("on_premises_sync_enabled"))
        synced = bool(synced_raw) if synced_raw is not None else None
        proxies = normalized.get("proxy_addresses") or []
        return {
            "source": "cloud",
            "cloud_only": synced is not True,
            "cloud_id": normalized.get("id", ""),
            "distinguished_name": "",
            "display_name": normalized.get("display_name", ""),
            "given_name": user.get("givenName") or user.get("given_name") or "",
            "surname": user.get("surname") or "",
            "mail": normalized.get("mail", ""),
            "user_principal_name": normalized.get("user_principal_name", ""),
            "sam_account_name": "",
            "extension_attribute1": "",
            "extension_attribute3": "",
            "extension_attribute9": "",
            "country": "",
            "ms_np_allow_dialin": False,
            "proxy_addresses": proxies,
            "enabled": normalized.get("account_enabled", False),
            "on_premises_sync_enabled": synced,
            "ou": "Entra ID (cloud-only)" if synced is not True else "Entra ID",
            "object_guid": "",
            "when_created": "",
            "when_changed": "",
            "password_last_set": user.get("lastPasswordChangeDateTime") or "",
            "last_logon": "",
        }

    def _attach_cloud_proxy_diff(self, detail: dict[str, Any]) -> dict[str, Any]:
        mail = detail.get("mail", "")
        upn = detail.get("user_principal_name", "")
        if not mail:
            detail["proxy_diff"] = {
                "healthy": True,
                "current": detail.get("proxy_addresses", []),
                "expected": [],
                "entries": [],
            }
            return detail
        try:
            expected = expected_proxy_addresses(mail, upn, onmicrosoft_domain=self.onmicrosoft_domain)
        except ValueError:
            detail["proxy_diff"] = {
                "healthy": False,
                "current": detail.get("proxy_addresses", []),
                "expected": [],
                "entries": [],
            }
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

    def cloud_check(self, user_dn: str = "", *, cloud_id: str = "") -> dict[str, Any]:
        from app.transform.cloud_check import build_cloud_check_result, normalize_deleted_users

        self.reload_config()
        self._editor_enabled()
        if not self.editor_cfg.get("cloud_check_enabled", True):
            raise ValueError("Cloud check is disabled in config.yaml (user_editor.cloud_check_enabled).")

        if cloud_id.strip():
            on_prem = self.get_cloud_user(cloud_id=cloud_id)
        elif user_dn.strip():
            with self._ad_client() as client:
                on_prem = self._attach_proxy_diff(client.get_user_detail(user_dn))
        else:
            raise ValueError("distinguished_name or cloud_id is required.")

        graph = self._graph_client(required=False)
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
                    **self._sync_host_auth(),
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
            sync_scope_ous=self._sync_scope_ous(),
        )

    def _sync_scope_ous(self) -> list[str]:
        """OUs AD Connect exports, from `adsync.sync_ou_scope`.

        Optional and empty by default: Warden only reports OU scope when the
        install has told it what the connector filter is, rather than inferring
        it from the import target OUs (which are not the same list).
        """
        raw = (self.config.get("adsync", {}) or {}).get("sync_ou_scope") or []
        if isinstance(raw, str):
            raw = [raw]
        return [str(item).strip() for item in raw if str(item).strip()]

    def diagnose_sync(self, user_dn: str) -> dict[str, Any]:
        """Ask AD Connect why one object has not exported. Read-only, no job.

        The sync cycle's own status cannot answer this: a clean cycle exports
        nothing for an object it never imported, filtered, or failed to join.
        """
        from app.ad.sync import AdSyncError, SyncExecution, diagnose_object_sync
        from app.transform.sync_diagnose import interpret_diagnostics, parse_diagnostics

        self.reload_config()
        self._editor_enabled()
        if not user_dn.strip():
            raise ValueError("distinguished_name is required.")

        adsync = self.config.get("adsync", {}) or {}
        if not adsync.get("enabled", False):
            raise ValueError("AD sync is disabled in config.yaml (adsync.enabled).")

        # The DN arrives in the request body and is written into a script that
        # runs on the AD Connect server. Diagnose only an account that exists,
        # and hand the script AD's own spelling of its DN rather than the
        # request's — quoting is the first defence, this is the second.
        with self._ad_client() as client:
            account = client.find_user_by_dn(user_dn.strip())
        if account is None or not account.dn:
            raise ValueError(f"No AD account has the distinguished name {user_dn.strip()!r}.")
        user_dn = account.dn

        execution = SyncExecution(adsync.get("execution", "local"))
        try:
            raw = diagnose_object_sync(
                user_dn.strip(),
                powershell_path=adsync.get("powershell_path", "powershell.exe"),
                timeout_seconds=min(int(adsync.get("timeout_seconds", 300)), 120),
                execution=execution,
                expected_host=adsync.get("host", "MVSU-AZURE"),
                winrm_host=adsync.get("winrm_host"),
                require_local_host=adsync.get(
                    "require_local_host", execution == SyncExecution.LOCAL
                ),
                **self._sync_host_auth(),
                adsync_config=adsync,
            )
        except AdSyncError as exc:
            raise ValueError(str(exc)) from exc

        link_state = ""
        cloud_anchor = ""
        try:
            link = self.cloud_check(user_dn.strip()).get("sync_link", {})
            link_state = str(link.get("state", ""))
            cloud_anchor = str(link.get("cloud_immutable_id", ""))
        except Exception:
            # Diagnostics stand on their own; a Graph hiccup should not hide them.
            pass

        result = interpret_diagnostics(
            parse_diagnostics(raw.get("raw", "")),
            sync_link_state=link_state,
            distinguished_name=user_dn.strip(),
            cloud_immutable_id=cloud_anchor,
        )
        result["target_host"] = raw.get("target_host", "")
        result["sync_link_state"] = link_state
        return result

    def _exported_source_anchor(self, user_dn: str) -> dict[str, str]:
        """The anchor AD Connect would actually export, read on the sync host.

        Best effort: the link action is still worth taking when the sync host
        cannot be reached, it just falls back to Warden's own LDAP read.
        """
        from app.transform.sync_diagnose import evaluate_source_anchor, parse_diagnostics

        try:
            from app.ad.sync import SyncExecution, diagnose_object_sync

            adsync = self.config.get("adsync", {}) or {}
            if not adsync.get("enabled", False):
                return {"anchor": "", "from": "", "error": "AD sync is disabled in config.yaml."}
            execution = SyncExecution(adsync.get("execution", "local"))
            raw = diagnose_object_sync(
                user_dn,
                powershell_path=adsync.get("powershell_path", "powershell.exe"),
                timeout_seconds=min(int(adsync.get("timeout_seconds", 300)), 120),
                execution=execution,
                expected_host=adsync.get("host", "MVSU-AZURE"),
                winrm_host=adsync.get("winrm_host"),
                require_local_host=adsync.get("require_local_host", execution == SyncExecution.LOCAL),
                **self._sync_host_auth(),
                adsync_config=adsync,
            )
        except Exception as exc:
            return {"anchor": "", "from": "", "error": str(exc)}

        payload = parse_diagnostics(raw.get("raw", ""))
        anchor = evaluate_source_anchor(payload)
        return {
            "anchor": str(anchor.get("exported_anchor") or ""),
            "from": str(anchor.get("exported_from") or ""),
            "error": str(payload.get("AdReadError") or ""),
        }

    def link_sync_anchor(self, user_dn: str = "", *, dry_run: bool, cloud_id: str = "") -> ImportJob:
        """Hard-match an unlinked Entra user to its on-prem AD object.

        Writes `onPremisesImmutableId` from the AD source anchor so the next AD
        Connect cycle claims the existing cloud object instead of provisioning a
        duplicate. Only ever applied to accounts Entra holds under cloud
        authority — see `evaluate_sync_link` for the states this refuses.
        """
        from app.transform.cloud_check import normalize_deleted_users
        from app.transform.sync_link import evaluate_sync_link

        self.reload_config()
        self._editor_enabled()

        if not user_dn.strip():
            raise ValueError(
                "A distinguished_name is required — linking needs the on-prem object "
                "whose source anchor should be written."
            )

        graph = self._graph_client(required=False)
        if graph is None:
            raise ValueError(
                "Microsoft Graph is not configured. Set AZURE_TENANT_ID, "
                "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET in .env."
            )

        with self._ad_client() as client:
            on_prem = client.get_user_detail(user_dn.strip())

        mail = str(on_prem.get("mail") or "")
        upn = str(on_prem.get("user_principal_name") or "")
        cloud_user = (
            graph.get_user_by_id(cloud_id.strip())
            if cloud_id.strip()
            else graph.get_user_by_identity(upn=upn, mail=mail)
        )
        deleted = normalize_deleted_users(graph.find_deleted_users(mail=mail, upn=upn))
        link = evaluate_sync_link(
            on_prem=on_prem,
            cloud_user=cloud_user,
            deleted_conflicts=deleted,
            sync_scope_ous=self._sync_scope_ous(),
        )

        # Warden computes the anchor from its own LDAP read, but AD Connect
        # exports whichever attribute it is configured for. Writing the wrong one
        # produces a link that looks right in both directions and never syncs, so
        # prefer the sync host's answer when it can be had.
        anchor = link["expected_immutable_id"]
        anchor_source = f"{link['anchor_attribute']} (read by Warden)"
        exported = self._exported_source_anchor(user_dn.strip())
        if exported.get("anchor") and exported["anchor"] != anchor:
            anchor = exported["anchor"]
            anchor_source = f"{exported['from']} (read on the sync host)"

        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="user_sync_link",
            target_ou=on_prem.get("ou", ""),
        )
        row: dict[str, Any] = {
            "action": "LINK_SYNC_ANCHOR",
            "distinguished_name": on_prem.get("distinguished_name", user_dn),
            "cloud_id": str((cloud_user or {}).get("id") or ""),
            "display_name": on_prem.get("display_name", ""),
            "user_principal_name": upn,
            "mail": mail,
            "extension_attribute3": on_prem.get("extension_attribute3", ""),
            "sync_link_state": link["state"],
            "expected_immutable_id": anchor,
            "warden_immutable_id": link["expected_immutable_id"],
            "cloud_immutable_id": link["cloud_immutable_id"],
            "anchor_attribute": anchor_source,
        }

        if not link["fixable"]:
            row["status"] = "SKIPPED"
            row["messages"] = [link["summary"], *link["actions"]]
        elif dry_run:
            row["status"] = "DRY_SYNC_LINK"
            row["messages"] = [
                f"Would set onPremisesImmutableId to {anchor} (from {anchor_source}), then an "
                "AD sync would claim the existing Entra object.",
            ]
            if exported.get("error"):
                row["messages"].append(
                    "The sync host could not confirm which anchor AD Connect exports: "
                    f"{exported['error']}"
                )
        else:
            try:
                graph.set_on_premises_immutable_id(row["cloud_id"], anchor)
                row["status"] = "LINKED"
                row["messages"] = [
                    f"Source anchor written to Entra ({anchor}, from {anchor_source}). "
                    "Run a full (Initial) AD sync, then re-run the cloud check — "
                    "onPremisesSyncEnabled flips on the next successful export.",
                ]
            except Exception as exc:  # Graph surfaces duplicate-anchor and permission errors here
                row["status"] = "FAILED"
                row["messages"] = [str(exc)]

        self.audit.append_event(job, row)
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job

    def _resolve_entra_user(
        self,
        user_dn: str = "",
        *,
        cloud_id: str = "",
    ) -> tuple[str, dict[str, Any]]:
        if cloud_id.strip():
            user = self.get_cloud_user(cloud_id=cloud_id.strip())
            entra_id = str(user.get("cloud_id") or cloud_id).strip()
            if not entra_id:
                raise ValueError("Cloud user is missing an Entra object id.")
            return entra_id, user
        if user_dn.strip():
            with self._ad_client() as client:
                user = client.get_user_detail(user_dn.strip())
            graph = self._graph_client(required=False)
            if graph is None:
                raise ValueError(
                    "Microsoft Graph is not configured. Set AZURE_TENANT_ID, "
                    "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET in .env."
                )
            cloud_user = graph.get_user_by_identity(
                upn=str(user.get("user_principal_name") or ""),
                mail=str(user.get("mail") or ""),
            )
            if not cloud_user or not cloud_user.get("id"):
                raise ValueError("No matching Entra ID user found by UPN or mail.")
            user["cloud_id"] = str(cloud_user["id"])
            return str(cloud_user["id"]), user
        raise ValueError("distinguished_name or cloud_id is required.")

    def get_auth_phone(self, user_dn: str = "", *, cloud_id: str = "") -> dict[str, Any]:
        from app.transform.auth_phone import summarize_auth_phones

        self.reload_config()
        self._editor_enabled()
        auth_cfg = self.editor_cfg.get("auth_phone", {}) or {}
        if not auth_cfg.get("enabled", True):
            raise ValueError("Authentication phone editing is disabled (user_editor.auth_phone.enabled).")

        entra_id, user = self._resolve_entra_user(user_dn, cloud_id=cloud_id)
        graph = self._graph_client(required=False)
        if graph is None:
            raise ValueError(
                "Microsoft Graph is not configured. Set AZURE_TENANT_ID, "
                "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET in .env."
            )
        methods = graph.list_phone_authentication_methods(entra_id)
        return {
            "cloud_id": entra_id,
            "display_name": user.get("display_name", ""),
            "user_principal_name": user.get("user_principal_name", ""),
            "phones": summarize_auth_phones(methods),
            "risk": self._assess_auth_phone_risk(graph, entra_id).to_dict(),
        }

    def _assess_auth_phone_risk(self, graph: Any, entra_id: str) -> AuthPhoneRisk:
        """Read all MFA methods + sign-in preferences to judge the blast radius."""
        from app.transform.auth_phone import assess_auth_phone_risk

        try:
            all_methods = graph.list_authentication_methods(entra_id)
        except Exception:
            all_methods = []
        preferences = graph.get_sign_in_preferences(entra_id)
        return assess_auth_phone_risk(all_methods, preferences)

    def set_auth_phone(
        self,
        user_dn: str = "",
        *,
        cloud_id: str = "",
        phone_number: str,
        phone_type: str = "mobile",
        dry_run: bool = True,
        acknowledge_risk: bool = False,
    ) -> ImportJob:
        from app.transform.auth_phone import PhoneType, plan_auth_phone_update

        self.reload_config()
        self._editor_enabled()
        auth_cfg = self.editor_cfg.get("auth_phone", {}) or {}
        if not auth_cfg.get("enabled", True):
            raise ValueError("Authentication phone editing is disabled (user_editor.auth_phone.enabled).")

        resolved_type: PhoneType = phone_type if phone_type in {"mobile", "alternateMobile", "office"} else "mobile"
        entra_id, user = self._resolve_entra_user(user_dn, cloud_id=cloud_id)
        graph = self._graph_client(required=False)
        if graph is None:
            raise ValueError(
                "Microsoft Graph is not configured. Set AZURE_TENANT_ID, "
                "AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET in .env."
            )

        risk = self._assess_auth_phone_risk(graph, entra_id)
        # A live write is pre-verified by Entra and takes effect instantly, so an
        # unacknowledged high-risk change is refused before the job is created.
        if not dry_run and risk.requires_acknowledgement and not acknowledge_risk:
            raise ValueError(
                f"This change is {risk.severity}: " + " ".join(risk.warnings) +
                " Re-run with the risk acknowledgement to proceed."
            )

        job = self.audit.create_job(
            dry_run=dry_run,
            source_files=[],
            run_type="user_auth_phone",
            target_ou="Entra ID",
        )
        methods = graph.list_phone_authentication_methods(entra_id)
        plan = plan_auth_phone_update(methods, phone_number=phone_number, phone_type=resolved_type)
        row: dict[str, Any] = {
            "action": "SET_AUTH_PHONE",
            "status": "DRY_AUTH_PHONE" if dry_run else "UPDATED",
            "cloud_id": entra_id,
            "distinguished_name": user.get("distinguished_name", user_dn),
            "display_name": user.get("display_name", ""),
            "extension_attribute3": user.get("extension_attribute3", ""),
            "phone_type": plan.phone_type,
            "phone_number": plan.phone_number,
            "previous_phone_number": plan.current_phone_number,
            "plan": plan.to_dict(),
            "risk": risk.to_dict(),
            "messages": [],
        }

        if plan.action == "noop":
            row["status"] = "SKIPPED"
            row["messages"] = ["Authentication phone already matches the requested number."]
        elif dry_run:
            row["messages"] = [
                f"Would {plan.action} {plan.phone_type} authentication phone "
                f"({plan.current_phone_number or 'none'} -> {plan.phone_number})",
                *risk.warnings,
            ]
        else:
            try:
                if plan.action == "create":
                    graph.create_phone_authentication_method(
                        entra_id,
                        phone_number=plan.phone_number,
                        phone_type=plan.phone_type,
                    )
                else:
                    graph.update_phone_authentication_method(
                        entra_id,
                        plan.method_id,
                        phone_number=plan.phone_number,
                        phone_type=plan.phone_type,
                    )
                row["messages"] = [f"Set {plan.phone_type} authentication phone to {plan.phone_number}"]
            except Exception as exc:
                row["status"] = "FAILED"
                row["messages"] = [str(exc)]

        job.rows = [row]
        job.summary = {
            row["status"]: 1,
            "PHONE_TYPE": plan.phone_type,
            "RISK": risk.severity,
        }
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job

    def fix_cloud_alias(self, user_dn: str = "", *, dry_run: bool, cloud_id: str = "") -> ImportJob:
        """Repair stale onmicrosoft aliases on the cloud mailbox (Phase 3)."""
        from app.ad.exo import ExoExecutionError, run_exo_script
        from app.transform.exo_script import build_alias_fix_script, plan_cloud_alias_fix

        self.reload_config()
        self._editor_enabled()
        exo_cfg = self.editor_cfg.get("exo", {}) or {}
        if not exo_cfg.get("enabled", True):
            raise ValueError("Cloud alias fix is disabled in config.yaml (user_editor.exo.enabled).")

        job = self.audit.create_job(dry_run=dry_run, source_files=[], run_type="user_cloud_fix", target_ou="")

        if cloud_id.strip():
            on_prem = self.get_cloud_user(cloud_id=cloud_id)
        elif user_dn.strip():
            with self._ad_client() as client:
                on_prem = client.get_user_detail(user_dn)
        else:
            raise ValueError("distinguished_name or cloud_id is required.")
        mail = on_prem.get("mail", "")
        upn = on_prem.get("user_principal_name", "")
        sam = on_prem.get("sam_account_name", "")

        graph = self._graph_client(required=False)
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
            "distinguished_name": user_dn or on_prem.get("distinguished_name", ""),
            "cloud_id": on_prem.get("cloud_id", cloud_id),
            "cloud_only": bool(on_prem.get("cloud_only")),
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
                    **self._sync_host_auth(),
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

        graph = self._graph_client(required=False)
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
                str_value = str(value).strip()
                if not str_value:
                    continue
                ldap_changes[ldap_key] = str_value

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
            final_identity = {
                "user_type": self._infer_user_type(before),
                "student_id": before.get("extension_attribute3", ""),
                "extension_attribute1": before.get("extension_attribute1", ""),
                "extension_attribute3": before.get("extension_attribute3", ""),
                "given_name": before.get("given_name", ""),
                "surname": before.get("surname", ""),
                "display_name": before.get("display_name", ""),
                "sam_account_name": before.get("sam_account_name", ""),
                "mail": before.get("mail", ""),
                "user_principal_name": before.get("user_principal_name", ""),
            }
            for key in final_identity:
                if key in updates and updates[key] not in (None, ""):
                    final_identity[key] = updates[key]
            if "extension_attribute3" in updates and updates["extension_attribute3"]:
                final_identity["student_id"] = updates["extension_attribute3"]
            row = {
                **final_identity,
                "action": "EDIT",
                "distinguished_name": user_dn,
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

        StudentSsoDocumentService(self.config, self.audit).generate_for_job(job)
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job

    def fill_ucids_from_banner(
        self,
        distinguished_names: list[str],
        *,
        dry_run: bool = True,
    ) -> ImportJob:
        """Fill `extensionAttribute9` from Banner for accounts that have none.

        Banner holds a UCID for every person it knows, so the value AD is
        missing already exists in the system of record — reading it from there
        beats assembling a spreadsheet by hand, and cannot transcribe a digit
        wrong.

        The rule is FILL's, and deliberately so: an attribute that is **empty**
        in AD gets written, and one that already holds a different value is
        reported as a conflict and left alone. Overwriting is a separate
        decision from filling, and it is not one a batch should make quietly —
        AD may be right and Banner stale, or the account may be matched to the
        wrong person entirely, and that second case is exactly what a
        conflicting UCID looks like.
        """
        from app.services.banner_email_service import BannerEmailService

        self.reload_config()
        self._editor_enabled()
        job = self.audit.create_job(
            dry_run=dry_run, source_files=[], run_type="ucid_fill", target_ou=""
        )

        wanted = [dn for dn in distinguished_names if str(dn or "").strip()]
        if not wanted:
            raise ValueError("Select at least one account.")

        with self._ad_client() as client:
            accounts = []
            for user_dn in wanted:
                try:
                    detail = client.get_user_detail(user_dn)
                except Exception as exc:
                    accounts.append((user_dn, None, str(exc)))
                    continue
                accounts.append((user_dn, detail, ""))

            campus_ids = [
                str((detail or {}).get("extension_attribute3") or "").strip()
                for _, detail, _ in accounts
            ]
            try:
                ucids = BannerEmailService().lookup_ucids([cid for cid in campus_ids if cid])
            except Exception as exc:
                # One lookup covers the whole batch, so a failure here is the
                # batch's failure — every row says the same true thing rather
                # than the job reporting a partial result it never attempted.
                for user_dn, detail, _ in accounts:
                    self.audit.append_event(job, {
                        "action": "FILL_UCID",
                        "status": "FAILED",
                        "distinguished_name": user_dn,
                        "display_name": (detail or {}).get("display_name", ""),
                        "extension_attribute3": (detail or {}).get("extension_attribute3", ""),
                        "messages": [f"Banner lookup failed: {exc}"],
                    })
                self.audit.summarize(job)
                self.audit.save_job(job)
                return job

            for user_dn, detail, error in accounts:
                row: dict[str, Any] = {
                    "action": "FILL_UCID",
                    "distinguished_name": user_dn,
                    "display_name": (detail or {}).get("display_name", ""),
                    "sam_account_name": (detail or {}).get("sam_account_name", ""),
                    "extension_attribute3": (detail or {}).get("extension_attribute3", ""),
                    "extension_attribute9": (detail or {}).get("extension_attribute9", ""),
                }
                if error or detail is None:
                    row.update(status="FAILED", messages=[error or "Account not found in AD"])
                    self.audit.append_event(job, row)
                    continue

                campus_id = str(detail.get("extension_attribute3") or "").strip()
                current = str(detail.get("extension_attribute9") or "").strip()
                banner_ucid = ucids.get(campus_id.upper(), "") if campus_id else ""

                if not campus_id:
                    row.update(
                        status="SKIPPED",
                        messages=["No campus ID on the account, so Banner cannot be asked."],
                    )
                elif not banner_ucid:
                    row.update(
                        status="SKIPPED",
                        messages=[f"Banner holds no UCID for ID {campus_id}."],
                    )
                elif current and current == banner_ucid:
                    row.update(status="NO_CHANGE", messages=["Already matches Banner."])
                elif current:
                    row.update(
                        status="CONFLICT",
                        banner_ucid=banner_ucid,
                        messages=[
                            f"AD holds {current}, Banner holds {banner_ucid}. Left alone — "
                            "a differing UCID can mean the account is matched to the wrong person."
                        ],
                    )
                elif dry_run:
                    row.update(
                        status="DRY_FILL",
                        banner_ucid=banner_ucid,
                        messages=[f"Would set extensionAttribute9 to {banner_ucid}."],
                    )
                else:
                    try:
                        client.update_user_attributes(
                            user_dn, {"extensionAttribute9": banner_ucid}
                        )
                        row.update(
                            status="FILLED",
                            extension_attribute9=banner_ucid,
                            banner_ucid=banner_ucid,
                            messages=[f"Set extensionAttribute9 to {banner_ucid}."],
                        )
                    except Exception as exc:
                        row.update(status="FAILED", messages=[str(exc)])
                self.audit.append_event(job, row)

        self.audit.summarize(job)
        self.audit.save_job(job)
        return job

    def _heal_one(
        self,
        client: Any,
        user_dn: str,
        *,
        dry_run: bool,
        keep_aliases: list[str] | None = None,
    ) -> dict[str, Any]:
        """Plan or apply one account's proxy heal and return its audit row.

        Shared by the single-user heal and the bulk heal so the two cannot drift
        apart — the bulk path must do exactly what the reviewed single path does.
        """
        before = client.get_user_detail(user_dn)
        mail = before.get("mail", "")
        upn = before.get("user_principal_name", "")
        if not mail:
            return {
                "action": "HEAL_PROXIES",
                "distinguished_name": user_dn,
                "display_name": before.get("display_name", ""),
                "status": "FAILED",
                "messages": ["mail is required to heal proxy addresses"],
            }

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
        return row

    def _run_adsync_if_requested(self, run_adsync: bool, dry_run: bool) -> dict[str, Any] | None:
        if not run_adsync or dry_run:
            return None
        from app.services.import_service import ImportService

        try:
            return ImportService().run_adsync()
        except Exception as exc:
            return {"status": "failed", "message": str(exc)}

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
        with self._ad_client() as client:
            row = self._heal_one(client, user_dn, dry_run=dry_run, keep_aliases=keep_aliases)
            self.audit.append_event(job, row)

        job.adsync = self._run_adsync_if_requested(run_adsync, dry_run)
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job

    def bulk_heal_proxies(
        self,
        user_dns: list[str],
        *,
        dry_run: bool,
        run_adsync: bool = False,
    ) -> ImportJob:
        """Heal proxy addresses for several accounts as one reviewable job.

        Stale aliases are never kept here. The single-user panel offers that as a
        deliberate per-account choice; applying it blindly across a selection
        would preserve addresses nobody looked at.
        """
        self.reload_config()
        self._editor_enabled()
        if not self.editor_cfg.get("allow_proxy_heal", True):
            raise ValueError("Proxy heal is disabled in config.yaml (user_editor.allow_proxy_heal).")

        targets = [dn.strip() for dn in user_dns if dn and dn.strip()]
        if not targets:
            raise ValueError("Select at least one account.")
        batch_max = int(self.editor_cfg.get("bulk_max", 50))
        if len(targets) > batch_max:
            raise ValueError(
                f"{len(targets)} accounts selected but the batch cap is {batch_max} "
                "(user_editor.bulk_max). Narrow the selection and run it in slices."
            )

        job = self.audit.create_job(dry_run=dry_run, source_files=[], run_type="user_heal", target_ou="")
        with self._ad_client() as client:
            for user_dn in targets:
                try:
                    row = self._heal_one(client, user_dn, dry_run=dry_run, keep_aliases=[])
                except Exception as exc:
                    # One unreadable account must not abandon the rest of the batch.
                    row = {
                        "action": "HEAL_PROXIES",
                        "distinguished_name": user_dn,
                        "status": "FAILED",
                        "messages": [str(exc)],
                    }
                self.audit.append_event(job, row)

        job.adsync = self._run_adsync_if_requested(run_adsync, dry_run)
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job

    def reset_password(
        self,
        user_dn: str,
        *,
        dry_run: bool,
        mode: str = "formula",
        new_password: str = "",
        force_change: bool = False,
    ) -> ImportJob:
        """Set a new password on one on-prem account.

        Two modes, because a help desk reset has two honest answers to "what is
        the password now?":

        * ``formula`` — the same ``{ID}@{FInitial}{LInitial}`` an import would
          have generated, built here from the account's own attributes. Nobody
          has to be told a value: whoever is standing at the desk already knows
          the formula, and the account card shows the campus ID it uses.
        * ``custom`` — a value the operator typed, and therefore one they
          already know. It is read from the request, written to AD, and never
          stored: no job row, no report, no response carries it, which is the
          same rule import follows for the passwords it generates.

        The password is never echoed back in either mode. The row records which
        mode ran and whether a change was forced — enough to answer "who reset
        this account, and when?" a month later, and nothing more.
        """
        self.reload_config()
        self._editor_enabled()
        if not self.editor_cfg.get("allow_password_reset", True):
            raise ValueError(
                "Password reset is disabled in config.yaml (user_editor.allow_password_reset)."
            )
        if not (user_dn or "").strip():
            raise ValueError("distinguished_name is required")

        source = "custom" if str(mode or "").strip().lower() == "custom" else "formula"
        minimum = int(self.editor_cfg.get("password_min_length", 8) or 0)

        with self._ad_client() as client:
            before = client.get_user_detail(user_dn)
            if source == "custom":
                # Length is the only rule checked here on purpose. The domain
                # password policy is the real authority and it lives in AD, so
                # a second opinion about complexity would either duplicate it or
                # contradict it; a refusal from the directory comes back named
                # (`_format_ldap_error` calls out `unwillingToPerform`) and is a
                # better answer than a guess.
                password = new_password or ""
                if len(password) < minimum:
                    raise ValueError(
                        f"A typed password must be at least {minimum} characters."
                    )
            else:
                campus_id = (before.get("extension_attribute3") or "").strip()
                given = (before.get("given_name") or "").strip()
                surname = (before.get("surname") or "").strip()
                if not (campus_id and given and surname):
                    raise ValueError(
                        "The standard password is built from this account's campus ID "
                        "(extensionAttribute3), given name and surname, and at least one "
                        "of them is empty. Fill them in, or type a password instead."
                    )
                try:
                    password = build_password(campus_id, given, surname)
                except IndexError as exc:
                    # A name that survives `strip()` but has no letters in it —
                    # `build_password` indexes the first initial and there is
                    # none. A refusal naming the account beats an IndexError
                    # travelling out of a route as a 502.
                    raise ValueError(
                        "This account's given name or surname has no initial to build "
                        "the standard password from. Type a password instead."
                    ) from exc

            job = self.audit.create_job(
                dry_run=dry_run,
                source_files=[],
                run_type="user_password_reset",
                target_ou="",
            )
            row: dict[str, Any] = {
                "action": "RESET_PASSWORD",
                "distinguished_name": user_dn,
                "display_name": before.get("display_name", ""),
                "sam_account_name": before.get("sam_account_name", ""),
                "user_principal_name": before.get("user_principal_name", ""),
                "mail": before.get("mail", ""),
                "extension_attribute3": before.get("extension_attribute3", ""),
                # What was set, never the value that was set.
                "password_source": source,
                "force_change": bool(force_change),
                "messages": [],
            }
            described = (
                "a typed password"
                if source == "custom"
                else "the standard password built from the campus ID and initials"
            )
            change_note = (
                "must be changed at next sign-in"
                if force_change
                else "stays as set — no change is forced"
            )

            if dry_run:
                row["status"] = "DRY_PASSWORD_RESET"
                row["messages"] = [f"Would set {described}; it {change_note}."]
                # LDAPS is what makes the live write possible at all, and the
                # rehearsal is where an operator should find out it is missing
                # — not on the commit, with the person waiting at the desk.
                if not getattr(getattr(client.connection, "server", None), "ssl", True):
                    row["messages"].append(
                        "This connection is not LDAPS, so the live reset would be refused. "
                        "Set ad.use_ssl: true and port 636."
                    )
            else:
                try:
                    client.reset_user_password(user_dn, password, force_change=force_change)
                    row["status"] = "PASSWORD_RESET"
                    row["messages"] = [f"Set {described}; it {change_note}."]
                except Exception as exc:
                    row["status"] = "FAILED"
                    row["messages"] = [str(exc)]

            self.audit.append_event(job, row)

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
            final_identity = {
                **plan,
                "user_type": self._infer_user_type(before),
                "student_id": before.get("extension_attribute3", ""),
                "extension_attribute1": before.get("extension_attribute1", ""),
                "extension_attribute3": before.get("extension_attribute3", ""),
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
                    **final_identity,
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
                        **final_identity,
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
        StudentSsoDocumentService(self.config, self.audit).generate_for_job(job)
        self.audit.summarize(job)
        self.audit.save_job(job)
        return job

    def _infer_user_type(self, user: dict[str, Any]) -> str:
        ext1 = str(user.get("extension_attribute1") or "").strip().lower()
        if ext1 == "staff":
            return "staff"
        if ext1 == "student":
            return "student"
        ou = str(user.get("ou") or "").lower()
        ous = self.config.get("ous") or {}
        staff_ou = str(ous.get("staff") or "").lower()
        student_ou = str(ous.get("student") or "").lower()
        if staff_ou and staff_ou in ou:
            return "staff"
        if student_ou and student_ou in ou:
            return "student"
        return "student"

    def get_create_template(self, *, user_dn: str = "", cloud_id: str = "") -> dict[str, Any]:
        self.reload_config()
        self._editor_enabled()
        if not self.editor_cfg.get("allow_create", True):
            raise ValueError("Manual user creation is disabled in config.yaml (user_editor.allow_create).")

        if cloud_id.strip():
            user = self.get_cloud_user(cloud_id=cloud_id.strip())
        elif user_dn.strip():
            with self._ad_client() as client:
                user = client.get_user_detail(user_dn.strip())
        else:
            raise ValueError("distinguished_name or cloud_id is required.")

        user_type = self._infer_user_type(user)
        domain = str((self.config.get("domains") or {}).get(user_type) or "mvsu.edu")
        given = str(user.get("given_name") or "").strip()
        surname = str(user.get("surname") or "").strip()
        mail = str(user.get("mail") or "").strip()
        use_school_email = False
        if mail and given and surname:
            derived = build_email(given, surname, domain)
            use_school_email = mail.casefold() != derived.casefold()

        defaults_cfg = (self.config.get("defaults") or {}).get("extension_attribute1") or {}
        ous = self.config.get("ous") or {}
        return {
            "source": {
                "display_name": user.get("display_name") or "",
                "distinguished_name": user.get("distinguished_name") or "",
                "cloud_id": user.get("cloud_id") or "",
                "mail": mail,
                "user_principal_name": user.get("user_principal_name") or "",
                "extension_attribute1": user.get("extension_attribute1") or "",
                "ou": user.get("ou") or "",
            },
            "defaults": {
                "user_type": user_type,
                "use_school_email": use_school_email,
                "target_ou": ous.get(user_type) or user.get("ou") or "",
                "extension_attribute1": defaults_cfg.get(user_type) or user.get("extension_attribute1") or "",
            },
        }

    def plan_manual_create(
        self,
        *,
        user_type: str,
        given_name: str,
        surname: str,
        student_id: str,
        ucid: str = "",
        mail_override: str = "",
        student_identity_pilot: bool | None = None,
    ) -> dict[str, Any]:
        self.reload_config()
        self._editor_enabled()
        if not self.editor_cfg.get("allow_create", True):
            raise ValueError("Manual user creation is disabled in config.yaml (user_editor.allow_create).")

        normalized_type = user_type.strip().lower()
        if normalized_type not in {"student", "staff"}:
            raise ValueError("user_type must be 'student' or 'staff'.")

        from app.services.import_service import ImportService
        from app.transform.source_parser import SourceRow, CsvFormat

        fname = given_name.strip()
        lname = surname.strip()
        sid = student_id.strip()
        if not fname or not lname or not sid:
            raise ValueError("Given name, surname, and ID are required.")

        override = mail_override.strip()
        row = SourceRow(
            source_file="manual",
            line_number=1,
            term="",
            student_id=sid,
            fname=fname,
            lname=lname,
            ucid=ucid.strip(),
            school_email=override,
            csv_format=CsvFormat.STUDENT.value if normalized_type == "student" else CsvFormat.STAFF.value,
            raw={"EMAIL_ADDRESS": override} if override and normalized_type == "staff" else {"SCHOOL": override},
        )

        import_service = ImportService()
        planned, issues = import_service.preview_rows(
            [row],
            user_type=normalized_type,
            student_identity_pilot=student_identity_pilot,
        )
        planned_row = planned[0] if planned else {}

        # Say it in the preview rather than at the domain controller. The first
        # password is derived from the ID, so an ID carrying the person's own
        # name — `VENDOR:hailey.estrada` — puts the sAMAccountName inside the
        # password, and AD's complexity rule refuses that with the same 0000052D
        # it uses for a password that is too short. The create then dies at its
        # last step and rolls the object back, which is a slow and confusing way
        # to be told to type a different ID.
        collision = password_identity_conflict(
            build_password(sid, fname, lname),
            sam_account_name=planned_row.get("sam_account_name", ""),
            display_name_value=planned_row.get("display_name", ""),
        )
        if collision:
            planned_row.setdefault("messages", []).append(
                f"The ID puts '{collision}' inside the generated password, which Active "
                "Directory's complexity rule refuses — a password may not contain the "
                "account's own name. Set a password below, or use an ID without the "
                "person's name in it."
            )

        can_create = (
            planned_row.get("action") == "CREATE"
            and planned_row.get("status") not in {"DUPLICATE_ID", "FAILED"}
        )
        return {
            "planned_row": planned_row,
            "issues": issues,
            "can_create": can_create,
            "target_ou": planned_row.get("target_ou", ""),
        }

    def create_manual_user(
        self,
        *,
        planned_row: dict[str, Any],
        dry_run: bool = True,
        run_adsync: bool = False,
        assign_license: bool = False,
        password: str = "",
    ) -> ImportJob:
        self.reload_config()
        self._editor_enabled()
        if not self.editor_cfg.get("allow_create", True):
            raise ValueError("Manual user creation is disabled in config.yaml (user_editor.allow_create).")
        if not planned_row:
            raise ValueError("planned_row is required.")

        from app.services.import_service import ImportService, dicts_to_planned_users
        from app.transform.reconcile import RowAction

        if planned_row.get("action") != RowAction.CREATE.value:
            detail = "; ".join(planned_row.get("messages") or [])
            raise ValueError(f"Cannot create this account — collision or review required. {detail}")

        if planned_row.get("status") == "DUPLICATE_ID":
            raise ValueError("ID already exists in Active Directory.")

        if planned_row.get("status") == "FAILED":
            raise ValueError("; ".join(planned_row.get("messages") or ["Plan validation failed."]))

        import_service = ImportService()
        planned_users = dicts_to_planned_users([planned_row])

        # An operator-chosen password, for the manual path only.
        #
        # `dicts_to_planned_users` regenerates `{ID}@{FInitial}{LInitial}` and
        # never trusts a password from the client — that rule exists for import,
        # where the rows come from a spreadsheet and nobody is looking at them
        # one at a time, and it stays exactly as it was. This overrides the
        # result afterwards rather than reaching into it.
        #
        # It exists because the formula cannot serve every account. A vendor or
        # contractor whose ID carries their own name — `VENDOR:hailey.estrada` —
        # produces a password containing the sAMAccountName, which AD's
        # complexity rule refuses at any length. Before this there was no way to
        # create that account at all.
        #
        # Same handling as the reset's typed password: read from the request,
        # written to AD, stored nowhere. `PlannedUser.to_dict()` omits it, so no
        # job row, report or response carries the value.
        chosen = (password or "").strip()
        if chosen:
            minimum = int(self.editor_cfg.get("password_min_length", 8) or 0)
            if len(chosen) < minimum:
                raise ValueError(f"A typed password must be at least {minimum} characters.")
            planned_users[0].password = chosen

        job = import_service.execute_import(
            planned_users,
            source_files=["manual"],
            dry_run=dry_run,
            run_type="user_create",
        )

        adsync_result = None
        if run_adsync and not dry_run:
            try:
                pre_status = import_service.get_adsync_status()
                baseline_snapshot = import_service.scheduler_snapshot(pre_status)
                baseline = str(baseline_snapshot.get("last_success") or "").strip()
                adsync_result = import_service.run_adsync()
                if adsync_result.get("status") in {"started", "already_running"}:
                    adsync_result["wait"] = import_service.wait_for_adsync_cycle_complete(
                        baseline_success_time=baseline,
                        baseline_snapshot=baseline_snapshot,
                    )
            except Exception as exc:
                adsync_result = {"status": "failed", "message": str(exc)}
            job.adsync = adsync_result
            import_service.audit.save_job(job)

        if assign_license and not dry_run:
            sync_waited = (
                adsync_result is not None
                and adsync_result.get("wait", {}).get("status") == "completed"
            )
            license_result = import_service.assign_licenses_for_job(
                job,
                after_sync=bool(adsync_result and not sync_waited),
            )
            if license_result.get("status") != "skipped":
                job.licensing = license_result
                import_service.audit.save_job(job)

        return job
