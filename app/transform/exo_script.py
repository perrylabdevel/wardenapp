"""Exchange Online alias cleanup — plan + PowerShell script generation.

The onmicrosoft (MOERA) alias is cloud-owned: Entra discards on-prem
*.onmicrosoft.com values, so a stale alias after a rename can only be fixed in
Exchange Online. Downstream services at MVSU (e.g. Canvas) key on this alias,
so a misspelled one is a real outage, not cosmetic.

The generated script uses the supported IsExchangeCloudManaged flow: flip the
mailbox to cloud-managed, edit EmailAddresses, then hand authority back to
on-prem in a finally block so a failed edit never leaves the mailbox
cloud-managed by accident.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.transform.proxy import (
    _address_key,
    _email_local_part,
    _has_reserved_cloud_suffix,
    _identity_local_parts,
    _normalize_address,
)


@dataclass
class CloudAliasPlan:
    identity: str
    add: list[str] = field(default_factory=list)
    remove: list[str] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.add or self.remove)

    def to_dict(self) -> dict:
        return {
            "identity": self.identity,
            "add": self.add,
            "remove": self.remove,
            "has_changes": self.has_changes,
        }


def plan_cloud_alias_fix(
    cloud_proxy_addresses: list[str],
    *,
    mail: str,
    upn: str,
    sam: str = "",
    onmicrosoft_domain: str,
) -> CloudAliasPlan:
    """Compute onmicrosoft alias add/remove for the cloud mailbox.

    Only touches *.onmicrosoft.com aliases — regular domain addresses are
    on-prem-owned and flow through AD + sync, never through this path.
    """
    identity = upn.strip() or mail.strip()
    if not mail.strip() or "@" not in mail:
        raise ValueError("mail is required to plan a cloud alias fix")

    onmicrosoft = onmicrosoft_domain.strip().lower().lstrip("@")
    if not onmicrosoft:
        raise ValueError("onmicrosoft_domain is required")

    expected_alias = f"smtp:{_email_local_part(mail)}@{onmicrosoft}"
    expected_key = _address_key(expected_alias)
    identity_locals = _identity_local_parts(mail, upn, sam)

    plan = CloudAliasPlan(identity=identity)
    have_expected = False
    for item in cloud_proxy_addresses:
        address = _normalize_address(item)
        prefix, email = _address_key(address)
        if prefix != "smtp" or not _has_reserved_cloud_suffix(email):
            continue
        if _address_key(address) == expected_key:
            have_expected = True
            continue
        if _email_local_part(email) not in identity_locals:
            plan.remove.append(address)

    if not have_expected:
        plan.add.append(expected_alias)
    return plan


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_alias_fix_script(
    plan: CloudAliasPlan,
    *,
    app_id: str = "",
    certificate_thumbprint: str = "",
    organization: str = "",
) -> str:
    """Render the EXO PowerShell script for the plan.

    With app_id/thumbprint/organization set, connects app-only (unattended,
    suitable for WinRM execution on MVSU-AZURE). Without them, emits an
    interactive Connect-ExchangeOnline for manual copy/paste.
    """
    identity = _ps_quote(plan.identity)
    add_items = ", ".join(_ps_quote(a) for a in plan.add)
    remove_items = ", ".join(_ps_quote(r) for r in plan.remove)

    email_parts = []
    if plan.add:
        email_parts.append(f"Add = @({add_items})")
    if plan.remove:
        email_parts.append(f"Remove = @({remove_items})")
    email_addresses = "; ".join(email_parts)

    if app_id and certificate_thumbprint and organization:
        connect = (
            "Connect-ExchangeOnline -AppId "
            + _ps_quote(app_id)
            + " -CertificateThumbprint "
            + _ps_quote(certificate_thumbprint)
            + " -Organization "
            + _ps_quote(organization)
            + " -ShowBanner:$false"
        )
    else:
        connect = "Connect-ExchangeOnline  # interactive sign-in"

    return f"""$ErrorActionPreference = 'Stop'
Import-Module ExchangeOnlineManagement
{connect}
try {{
    Set-Mailbox -Identity {identity} -IsExchangeCloudManaged $true
    Set-Mailbox -Identity {identity} -EmailAddresses @{{{email_addresses}}}
    Write-Output "Cloud aliases updated for {plan.identity}."
}}
finally {{
    Set-Mailbox -Identity {identity} -IsExchangeCloudManaged $false
    Disconnect-ExchangeOnline -Confirm:$false
}}
"""
