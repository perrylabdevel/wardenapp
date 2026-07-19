from __future__ import annotations

from typing import Any

from app.ad.client import ADClient, build_ad_config
from app.config import get_settings, load_yaml_config, project_root
from app.transform.student_pilot import StudentPilotConfig
from app.transform.student_pilot_migration import build_pilot_migration_proxies


class StudentPilotMigrationService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.reload_config()

    def reload_config(self) -> None:
        self.config = load_yaml_config(project_root() / "config.yaml")

    def _ad_client(self) -> ADClient:
        if not self.settings.ad_bind_user or not self.settings.ad_bind_password:
            raise ValueError(
                "AD credentials are not configured. Copy .env.example to .env and set AD_BIND_USER / AD_BIND_PASSWORD."
            )
        return ADClient(build_ad_config(self.config), self.settings.ad_bind_user, self.settings.ad_bind_password)

    def plan_migration(self, user_dn: str) -> dict[str, Any]:
        self.reload_config()
        pilot_cfg = StudentPilotConfig.from_config(self.config)
        legacy_domain = str((self.config.get("domains") or {}).get("student") or "mvsu.edu").lower()

        with self._ad_client() as client:
            detail = client.get_user_detail(user_dn.strip())
            given = str(detail.get("given_name") or "").strip()
            surname = str(detail.get("surname") or "").strip()
            if not given or not surname:
                raise ValueError("User must have givenName and sn to plan pilot migration")

            upn = str(detail.get("user_principal_name") or "").strip().lower()
            mail = str(detail.get("mail") or "").strip().lower()
            if upn.endswith(f"@{pilot_cfg.domain}") or mail.endswith(f"@{pilot_cfg.domain}"):
                raise ValueError("User already uses the pilot students domain")

            if not (upn.endswith(f"@{legacy_domain}") or mail.endswith(f"@{legacy_domain}")):
                raise ValueError(f"Migration expects a legacy @{legacy_domain} student account")

            sam_cfg = self.config.get("sam_account") or {}
            local, new_email, number = client.find_free_pilot_identity(
                given,
                surname,
                domain=pilot_cfg.domain,
                number_start=pilot_cfg.number_start,
                max_length=int(sam_cfg.get("max_length", 20)),
            )

            old_primary = mail or upn
            proxies = list(detail.get("proxy_addresses") or [])
            new_proxies = build_pilot_migration_proxies(
                new_email=new_email,
                old_primary=old_primary,
                existing_proxies=proxies,
            )
            alias_address = f"smtp:{old_primary}" if old_primary else ""

            return {
                "distinguished_name": user_dn,
                "display_name": detail.get("display_name") or "",
                "extension_attribute3": detail.get("extension_attribute3") or "",
                "before": {
                    "sam_account_name": detail.get("sam_account_name") or "",
                    "user_principal_name": detail.get("user_principal_name") or "",
                    "mail": detail.get("mail") or "",
                },
                "after": {
                    "sam_account_name": local,
                    "user_principal_name": new_email,
                    "mail": new_email,
                    "pilot_number": number,
                },
                "alias_preserved": alias_address,
                "proxy_addresses": new_proxies,
                "flags": ["STUDENT_IDENTITY_PILOT", "PILOT_MIGRATION"],
                "messages": [
                    f"Would migrate login/mail to {new_email}",
                    f"Would preserve {old_primary} as secondary alias" if old_primary else "No legacy mail to preserve",
                ],
            }

    def execute_migration(
        self,
        user_dn: str,
        *,
        dry_run: bool,
    ) -> dict[str, Any]:
        plan = self.plan_migration(user_dn)
        if dry_run:
            plan["status"] = "DRY_RUN"
            return plan

        after = plan["after"]
        with self._ad_client() as client:
            client.update_user_attributes(
                user_dn,
                {
                    "sAMAccountName": after["sam_account_name"],
                    "userPrincipalName": after["user_principal_name"],
                    "mail": after["mail"],
                },
            )
            client.set_proxy_addresses(user_dn, plan["proxy_addresses"])

        plan["status"] = "MIGRATED"
        plan["messages"] = [
            *plan.get("messages", []),
            "Pilot identity applied in Active Directory",
        ]
        return plan
