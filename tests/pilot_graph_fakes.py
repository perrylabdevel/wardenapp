"""A fake Entra for pilot migration tests: a verified pilot domain, users, groups, licenses."""

from __future__ import annotations


class FakePilotGraph:
    def __init__(
        self,
        *,
        domain: dict | None = None,
        groups: list[dict] | None = None,
        skus: list[dict] | None = None,
        licenses: dict[str, list[dict]] | None = None,
        missing_users: set[str] | None = None,
        license_error: Exception | None = None,
    ) -> None:
        self.domain = (
            {"id": "students.mvsu.edu", "isVerified": True, "supportedServices": ["Email"]}
            if domain is None
            else domain
        )
        self.groups = groups or []
        self.skus = skus or [{"skuId": "a1-sku", "skuPartNumber": "STANDARDWOFFPACK_STUDENT"}]
        #: upn (lower) -> licenseAssignmentStates
        self.licenses = licenses or {}
        self.missing_users = {u.lower() for u in (missing_users or set())}
        self.license_error = license_error
        self.cloud_upns = {}
        #: cloud id -> proxyAddresses Entra shows (absent: the read carries none)
        self.cloud_proxies = {}

    def get_domain(self, name):
        return self.domain or None

    def iter_dynamic_groups(self):
        return list(self.groups)

    def list_subscribed_skus(self):
        return list(self.skus)

    def get_user_by_identity(self, *, upn="", mail=""):
        key = (upn or mail).lower()
        if key in self.missing_users:
            return None
        return {"id": f"cloud:{key}", "userPrincipalName": upn}

    #: After a migration: cloud id -> the UPN Entra shows now (default: unsynced).
    cloud_upns: dict = {}

    def get_user_by_id(self, object_id):
        upn = self.cloud_upns.get(object_id, object_id.split("cloud:", 1)[-1])
        user = {"id": object_id, "userPrincipalName": upn}
        if object_id in self.cloud_proxies:
            user["proxyAddresses"] = list(self.cloud_proxies[object_id])
        return user

    def get_license_assignment_states(self, user_id):
        if self.license_error:
            raise self.license_error
        upn = user_id.split("cloud:", 1)[-1]
        return list(self.licenses.get(upn, [{"skuId": "a1-sku", "assignedByGroup": None, "state": "Active"}]))


def attach(service, graph: FakePilotGraph | None = None) -> FakePilotGraph:
    graph = graph or FakePilotGraph()
    service._graph_client = lambda required=True: graph  # type: ignore[method-assign]
    return graph
