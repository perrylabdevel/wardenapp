"""Register AD Recycle Bin route permissions.

When permissions.py cannot be patched at install time, apply_recycle_authz()
mutates the route table at import. After running scripts/integrate_ad_recycle_bin.py
the constants and ROUTE_PERMISSIONS entries live in permissions.py and this
becomes a no-op.
"""

from __future__ import annotations

from app.security import permissions as p

_APPLIED = False


def apply_recycle_authz() -> None:
    global _APPLIED
    if _APPLIED:
        return
    _APPLIED = True

    if hasattr(p, "AD_RECYCLE_VIEW") and ("GET", "/api/ad/recycle-bin/status") in p.ROUTE_PERMISSIONS:
        return

    if not hasattr(p, "AD_RECYCLE_VIEW"):
        p.AD_RECYCLE_VIEW = "ad.recycle.view"
    if not hasattr(p, "AD_RESTORE"):
        p.AD_RESTORE = "ad.restore"

    p.ROUTE_PERMISSIONS.update(
        {
            ("GET", "/api/ad/recycle-bin/status"): p.AUDIT_RUN,
            ("POST", "/api/ad/recycle-bin/search"): p.AD_RECYCLE_VIEW,
            ("POST", "/api/ad/recycle-bin/restore"): p.AD_RESTORE,
            ("POST", "/api/ad/audit/recycle-bin"): p.AUDIT_RUN,
        }
    )
    p.DESTRUCTIVE_ROUTES[("POST", "/api/ad/recycle-bin/restore")] = "RESTORE"

    extended = set(p.ALL_PERMISSIONS) | {p.AD_RECYCLE_VIEW, p.AD_RESTORE}
    p.ALL_PERMISSIONS = frozenset(extended)
    p.DEFAULT_ROLE_PERMISSIONS[p.ROLE_READER] = p.DEFAULT_ROLE_PERMISSIONS[p.ROLE_READER] | frozenset(
        {p.AD_RECYCLE_VIEW}
    )
    p.DEFAULT_ROLE_PERMISSIONS[p.ROLE_ADMIN] = p.ALL_PERMISSIONS
