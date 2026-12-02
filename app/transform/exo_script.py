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

from app.ad.powershell import ps_quote

from app.transform.proxy import (
    _address_key,
    _email_local_part,
    _has_reserved_cloud_suffix,
    _identity_local_parts,
    _normalize_address,
    _sanitized_identity_locals,
    is_pilot_legacy_cloud_alias,
    sanitize_moera_local,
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

    local = _email_local_part(mail)
    expected_local = sanitize_moera_local(local)
    expected_alias = f"smtp:{expected_local}@{onmicrosoft}"
    expected_key = _address_key(expected_alias)
    identity_locals = _identity_local_parts(mail, upn, sam)
    sanitized_locals = _sanitized_identity_locals(mail, upn, sam)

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
        local = _email_local_part(email)
        if local in identity_locals or local in sanitized_locals:
            if local in identity_locals:
                have_expected = True
            continue
        if is_pilot_legacy_cloud_alias(address, mail=mail, upn=upn):
            # A migrated student's pre-migration alias: add the new one beside
            # it, never take it away — something may still know the student by it.
            continue
        plan.remove.append(address)

    if not have_expected:
        plan.add.append(expected_alias)
    return plan


def _ps_quote(value: str) -> str:
    # Kept as a name for the call sites; the rules live in app.ad.powershell.
    return ps_quote(value)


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
    Write-Output ('Cloud aliases updated for ' + {identity} + '.')
}}
finally {{
    Set-Mailbox -Identity {identity} -IsExchangeCloudManaged $false
    Disconnect-ExchangeOnline -Confirm:$false
}}
"""


def build_batch_alias_fix_script(
    plans: list[CloudAliasPlan],
    *,
    app_id: str = "",
    certificate_thumbprint: str = "",
    organization: str = "",
    stop_after_failures: int = 5,
) -> str:
    """One EXO session that fixes multiple mailboxes; emits WARDEN markers per mailbox."""
    if not plans:
        raise ValueError("At least one mailbox plan is required")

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

    blocks: list[str] = []
    for plan in plans:
        identity = _ps_quote(plan.identity)
        add_items = ", ".join(_ps_quote(a) for a in plan.add)
        remove_items = ", ".join(_ps_quote(r) for r in plan.remove)
        email_parts = []
        if plan.add:
            email_parts.append(f"Add = @({add_items})")
        if plan.remove:
            email_parts.append(f"Remove = @({remove_items})")
        email_addresses = "; ".join(email_parts)
        blocks.append(
            # The identity is single-quoted everywhere, including the markers:
            # inside double quotes PowerShell would evaluate $(...) in it.
            f"""Write-Output ('WARDEN_MAILBOX_START:' + {identity})
try {{
    Set-Mailbox -Identity {identity} -IsExchangeCloudManaged $true
    Set-Mailbox -Identity {identity} -EmailAddresses @{{{email_addresses}}}
    Set-Mailbox -Identity {identity} -IsExchangeCloudManaged $false
    Write-Output ('WARDEN_MAILBOX_OK:' + {identity})
}} catch {{
    try {{ Set-Mailbox -Identity {identity} -IsExchangeCloudManaged $false }} catch {{ }}
    Write-Output ('WARDEN_MAILBOX_FAIL:' + {identity} + ':' + $_.Exception.Message)
    $script:failCount++
    if ($script:failCount -ge {int(stop_after_failures)}) {{
        throw "Warden batch circuit breaker tripped after {int(stop_after_failures)} consecutive failures."
    }}
}}"""
        )

    loop = "\n".join(blocks)
    return f"""$ErrorActionPreference = 'Stop'
Import-Module ExchangeOnlineManagement
$script:failCount = 0
{connect}
try {{
{loop}
}}
finally {{
    Disconnect-ExchangeOnline -Confirm:$false
}}
"""


def parse_batch_alias_output(output: str) -> dict[str, str]:
    """Map mailbox identity -> OK or error message from batch script markers."""
    results: dict[str, str] = {}
    for line in (output or "").splitlines():
        text = line.strip()
        if text.startswith("WARDEN_MAILBOX_OK:"):
            identity = text.split(":", 1)[1].strip()
            results[identity] = "OK"
        elif text.startswith("WARDEN_MAILBOX_FAIL:"):
            _, _, rest = text.partition("WARDEN_MAILBOX_FAIL:")
            identity, _, message = rest.partition(":")
            results[identity.strip()] = message.strip() or "failed"
    return results


def build_batch_fetch_mailbox_script(
    identities: list[str],
    *,
    app_id: str = "",
    certificate_thumbprint: str = "",
    organization: str = "",
) -> str:
    """One EXO session that reads EmailAddresses for multiple mailboxes."""
    if not identities:
        raise ValueError("At least one mailbox identity is required")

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

    blocks: list[str] = []
    for identity in identities:
        identity_q = _ps_quote(identity)
        blocks.append(
            # The identity stays single-quoted in every position. These marker
            # lines used to put it raw inside double quotes, where PowerShell
            # evaluates $(...) - so a mailbox identity was code.
            f"""Write-Output ('WARDEN_MAILBOX_START:' + {identity_q})
try {{
    $mbx = Get-Mailbox -Identity {identity_q}
    foreach ($addr in $mbx.EmailAddresses) {{
        Write-Output ('WARDEN_PROXY:' + {identity_q} + ':' + [string]$addr)
    }}
    Write-Output ('WARDEN_MAILBOX_OK:' + {identity_q})
}} catch {{
    Write-Output ('WARDEN_MAILBOX_FAIL:' + {identity_q} + ':' + $_.Exception.Message)
}}"""
        )

    loop = "\n".join(blocks)
    return f"""$ErrorActionPreference = 'Stop'
Import-Module ExchangeOnlineManagement
{connect}
try {{
{loop}
}}
finally {{
    Disconnect-ExchangeOnline -Confirm:$false
}}
"""


def parse_batch_fetch_output(output: str) -> dict[str, list[str] | str]:
    """Map mailbox identity -> proxy list, or an error string when the fetch failed."""
    results: dict[str, list[str] | str] = {}
    for line in (output or "").splitlines():
        text = line.strip()
        if text.startswith("WARDEN_MAILBOX_START:"):
            identity = text.split(":", 1)[1].strip()
            if identity:
                results[identity] = []
            continue
        if text.startswith("WARDEN_PROXY:"):
            _, _, rest = text.partition("WARDEN_PROXY:")
            identity, _, address = rest.partition(":")
            identity = identity.strip()
            address = address.strip()
            bucket = results.get(identity)
            if identity and address and isinstance(bucket, list):
                bucket.append(address)
            continue
        if text.startswith("WARDEN_MAILBOX_OK:"):
            continue
        if text.startswith("WARDEN_MAILBOX_FAIL:"):
            _, _, rest = text.partition("WARDEN_MAILBOX_FAIL:")
            identity, _, message = rest.partition(":")
            identity = identity.strip()
            if identity:
                results[identity] = message.strip() or "failed"
    return results
