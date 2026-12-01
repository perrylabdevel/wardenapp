from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

import httpx
import msal

from app.azure.graph_http import (
    GraphHttp,
    GraphNotFound,
    GraphRequestError,
    graph_error_detail,
    raise_for_graph_error,
)

__all__ = ["GraphDirectoryClient", "GraphSignInClient", "GraphNotFound", "GraphRequestError"]

GRAPH_ROOT = "https://graph.microsoft.com/v1.0"
GRAPH_BETA_ROOT = "https://graph.microsoft.com/beta"
GRAPH_SCOPES = ["https://graph.microsoft.com/.default"]
SIGN_IN_FIELDS = (
    "lastSuccessfulSignInDateTime",
    "lastSignInDateTime",
    "lastNonInteractiveSignInDateTime",
)


def parse_sign_in_activity(activity: dict[str, Any] | None) -> datetime | None:
    if not activity:
        return None
    parsed: list[datetime] = []
    for field in SIGN_IN_FIELDS:
        raw = activity.get(field)
        if not raw:
            continue
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        parsed.append(dt.astimezone(timezone.utc))
    return max(parsed) if parsed else None


@dataclass(frozen=True)
class GraphSignInSnapshot:
    by_identity: dict[str, datetime]
    users_seen: int


class GraphSignInClient:
    def __init__(
        self,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.tenant_id = tenant_id.strip()
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self._msal_app: msal.ConfidentialClientApplication | None = None
        self._transport = transport
        self._sleep = sleep
        if not all([self.tenant_id, self.client_id, self.client_secret]):
            raise ValueError("Azure Graph credentials are incomplete")

    def _access_token(self) -> str:
        # One MSAL application per client, so its token cache is used: a new
        # application per call fetched a new token for every request.
        if self._msal_app is None:
            self._msal_app = msal.ConfidentialClientApplication(
                self.client_id,
                authority=f"https://login.microsoftonline.com/{self.tenant_id}",
                client_credential=self.client_secret,
            )
        result = self._msal_app.acquire_token_for_client(scopes=GRAPH_SCOPES)
        token = result.get("access_token")
        if not token:
            error = result.get("error_description") or result.get("error") or "unknown error"
            raise RuntimeError(f"Microsoft Graph authentication failed: {error}")
        return token

    def fetch_sign_in_by_identity(self) -> GraphSignInSnapshot:
        """Map lowercased UPN/mail to the most recent Entra ID sign-in timestamp."""
        lookup: dict[str, datetime] = {}
        url = (
            f"{GRAPH_ROOT}/users?$select=userPrincipalName,mail,signInActivity"
            "&$top=999"
        )
        users_seen = 0

        http = GraphHttp(self._access_token, transport=self._transport, sleep=self._sleep)
        try:
            while url:
                response = http.send("GET", url)
                raise_for_graph_error(response, method="GET", url=url)
                payload = response.json()
                for user in payload.get("value", []):
                    users_seen += 1
                    sign_in = parse_sign_in_activity(user.get("signInActivity"))
                    if sign_in is None:
                        continue
                    for key in (user.get("userPrincipalName"), user.get("mail")):
                        if not key:
                            continue
                        normalized = str(key).strip().lower()
                        existing = lookup.get(normalized)
                        if existing is None or sign_in > existing:
                            lookup[normalized] = sign_in
                url = payload.get("@odata.nextLink")
        finally:
            http.close()

        return GraphSignInSnapshot(by_identity=lookup, users_seen=users_seen)


CLOUD_USER_SELECT = (
    "id,displayName,userPrincipalName,mail,proxyAddresses,accountEnabled,"
    "onPremisesSyncEnabled,onPremisesImmutableId,usageLocation,lastPasswordChangeDateTime,"
    # What a dynamic membership rule reading `user.extensionAttributeN` actually
    # evaluates. Carrying it means "waiting for AD Connect" and "waiting for the
    # rule" can be told apart, which are different problems with different fixes.
    "onPremisesExtensionAttributes,onPremisesLastSyncDateTime"
)
CLOUD_AUDIT_USER_SELECT = (
    "id,displayName,givenName,surname,userPrincipalName,mail,proxyAddresses,accountEnabled,"
    "onPremisesSyncEnabled,onPremisesImmutableId,onPremisesDistinguishedName,"
    "onPremisesSamAccountName,onPremisesUserPrincipalName,usageLocation,"
    "createdDateTime,signInActivity,lastPasswordChangeDateTime"
)
#: What a sync-error scan needs and nothing else.
#:
#: `onPremisesProvisioningErrors` is the tenant's own record of why an export for
#: an account failed — the same errors the "Sync errors detected" alert counts —
#: and `onPremisesDistinguishedName` is what makes them fixable, because the
#: repair belongs on the on-prem object rather than the cloud copy.
SYNC_ERROR_USER_SELECT = (
    "id,displayName,userPrincipalName,mail,proxyAddresses,accountEnabled,"
    "onPremisesSyncEnabled,onPremisesDistinguishedName,onPremisesSamAccountName,"
    "onPremisesLastSyncDateTime,onPremisesProvisioningErrors"
)
SYNC_ERROR_GROUP_SELECT = (
    "id,displayName,mail,mailNickname,proxyAddresses,onPremisesSyncEnabled,"
    "onPremisesDistinguishedName,onPremisesSamAccountName,onPremisesLastSyncDateTime,"
    "onPremisesProvisioningErrors"
)
SYNC_ERROR_CONTACT_SELECT = (
    "id,displayName,mail,proxyAddresses,onPremisesSyncEnabled,onPremisesProvisioningErrors"
)
DELETED_USER_SELECT = (
    "id,displayName,userPrincipalName,mail,proxyAddresses,deletedDateTime,"
    "onPremisesImmutableId"
)
DELETED_AUDIT_USER_SELECT = DELETED_USER_SELECT


def _escape_odata(value: str) -> str:
    return value.replace("'", "''")


class GraphDirectoryClient:
    """Read-only Entra ID lookups for user editor cloud checks."""

    def __init__(
        self,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.tenant_id = tenant_id.strip()
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self._msal_app: msal.ConfidentialClientApplication | None = None
        self._transport = transport
        self._sleep = sleep
        self._http_client: GraphHttp | None = None
        if not all([self.tenant_id, self.client_id, self.client_secret]):
            raise ValueError("Azure Graph credentials are incomplete")

    def _http(self) -> GraphHttp:
        if self._http_client is None:
            self._http_client = GraphHttp(self._access_token, transport=self._transport, sleep=self._sleep)
        return self._http_client

    @staticmethod
    def _url(path: str) -> str:
        return path if path.startswith("http") else f"{GRAPH_ROOT}{path}"

    def _msal_application(self) -> msal.ConfidentialClientApplication:
        if self._msal_app is None:
            self._msal_app = msal.ConfidentialClientApplication(
                self.client_id,
                authority=f"https://login.microsoftonline.com/{self.tenant_id}",
                client_credential=self.client_secret,
            )
        return self._msal_app

    def _access_token(self) -> str:
        result = self._msal_application().acquire_token_for_client(scopes=GRAPH_SCOPES)
        token = result.get("access_token")
        if not token:
            error = result.get("error_description") or result.get("error") or "unknown error"
            raise RuntimeError(f"Microsoft Graph authentication failed: {error}")
        return token

    def _get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        """GET; a 404 is an answer here ("no such object"), so it reads as {}."""
        url = self._url(path)
        response = self._http().send("GET", url, params=params or {})
        if response.status_code == 404:
            return {}
        raise_for_graph_error(response, method="GET", url=url)
        return response.json()

    def get_user_by_identity(self, *, upn: str = "", mail: str = "") -> dict[str, Any] | None:
        for value in (upn, mail):
            text = value.strip()
            if not text:
                continue
            escaped = _escape_odata(text)
            payload = self._get(
                "/users",
                {
                    "$filter": f"userPrincipalName eq '{escaped}' or mail eq '{escaped}'",
                    "$select": CLOUD_USER_SELECT,
                    "$top": "5",
                },
            )
            users = payload.get("value", [])
            if users:
                return users[0]
        return None

    def find_deleted_users(
        self,
        *,
        mail: str = "",
        upn: str = "",
        proxy_addresses: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        for value in (mail, upn):
            text = value.strip()
            if not text:
                continue
            escaped = _escape_odata(text)
            clauses.append(f"mail eq '{escaped}'")
            clauses.append(f"userPrincipalName eq '{escaped}'")
        for address in proxy_addresses or []:
            text = address.strip()
            if not text:
                continue
            escaped = _escape_odata(text)
            clauses.append(f"proxyAddresses/any(p:p eq '{escaped}')")
        if not clauses:
            return []

        payload = self._get(
            "/directory/deletedItems/microsoft.graph.user",
            {
                "$filter": " or ".join(clauses),
                "$select": DELETED_USER_SELECT,
                "$top": "25",
            },
        )
        return list(payload.get("value", []))

    def get_deleted_user(self, object_id: str) -> dict[str, Any] | None:
        payload = self._get(
            f"/directory/deletedItems/{object_id.strip()}",
            {"$select": DELETED_USER_SELECT},
        )
        return payload or None

    def delete_deleted_item(self, object_id: str) -> None:
        """Permanently purge a deleted directory object. Irreversible."""
        self._request("DELETE", f"/directory/deletedItems/{object_id.strip()}")

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        idempotent: bool | None = None,
    ) -> dict[str, Any]:
        """Any Graph request. A 404 reads as {} only for a GET.

        It used to read as {} for every method, so a restore, enable, licence
        assignment or usage-location write aimed at an object that no longer
        existed came back as success — and the job report said RESTORED or
        ASSIGNED for something that never happened. A write that finds nothing
        to write to raises GraphNotFound.
        """
        url = self._url(path)
        method = method.upper()
        response = self._http().send(method, url, json_body=json_body, params=params or {}, idempotent=idempotent)
        if response.status_code == 404 and method == "GET":
            return {}
        raise_for_graph_error(response, method=method, url=url)
        if not response.content:
            return {}
        return response.json()

    @staticmethod
    def _graph_error_detail(response: httpx.Response) -> str:
        return graph_error_detail(response)[1]

    def get_domain(self, name: str) -> dict[str, Any] | None:
        """The tenant's record of one domain (isVerified, supportedServices), or None."""
        payload = self._get(f"/domains/{name.strip().lower()}")
        return payload or None

    def list_subscribed_skus(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/subscribedSkus")
        return list(payload.get("value", []))

    def wait_for_user_by_upn(self, upn: str, timeout_seconds: float, poll_seconds: float) -> dict[str, Any] | None:
        import time

        deadline = time.monotonic() + max(timeout_seconds, 0)
        interval = max(poll_seconds, 1)
        while True:
            user = self.get_user_by_identity(upn=upn)
            if user and user.get("id"):
                return user
            if time.monotonic() >= deadline:
                return None
            time.sleep(interval)

    def set_usage_location(self, user_id: str, usage_location: str) -> None:
        self._request(
            "PATCH",
            f"/users/{user_id.strip()}",
            json_body={"usageLocation": usage_location.strip().upper()},
        )

    def get_license_details(self, user_id: str) -> list[dict[str, Any]]:
        payload = self._request("GET", f"/users/{user_id.strip()}/licenseDetails")
        return list(payload.get("value", []))

    def get_license_assignment_states(self, user_id: str) -> list[dict[str, Any]]:
        """Where each of a user's licenses came from.

        `get_license_details` says *what* they hold; this says *how*. The
        `assignedByGroup` field is the difference between a license Warden can
        swap on the user object and one inherited from a group, which no
        user-level call can remove — a distinction that decides whether a
        conflicting license can be cleared at all.
        """
        payload = self._get(f"/users/{user_id.strip()}", {"$select": "licenseAssignmentStates"})
        return list(payload.get("licenseAssignmentStates") or [])

    def assign_license(self, user_id: str, *, add_sku_ids: list[str], remove_sku_ids: list[str] | None = None) -> dict[str, Any]:
        add_licenses = [{"skuId": sku_id, "disabledPlans": []} for sku_id in add_sku_ids]
        return self._request(
            "POST",
            f"/users/{user_id.strip()}/assignLicense",
            # Adding a SKU the user already holds is a no-op, so a pass that
            # timed out may safely be sent again.
            idempotent=True,
            json_body={
                "addLicenses": add_licenses,
                "removeLicenses": list(remove_sku_ids or []),
            },
        )

    def get_user_by_id(self, object_id: str) -> dict[str, Any] | None:
        payload = self._get(
            f"/users/{object_id.strip()}",
            {"$select": CLOUD_USER_SELECT},
        )
        return payload or None

    def directory_roles_for(self, user_id: str) -> list[str]:
        """Directory roles this account holds, by display name.

        Only ever called to explain a refusal. Entra protects role holders from
        application-permission writes, so "Insufficient privileges" on one
        account out of a batch usually means the target is an admin rather than
        that the app is missing a grant — and naming the role is the difference
        between an operator chasing app registrations for an hour and reading
        one line. Needs no permission beyond the Directory.Read.All the audit
        already uses.
        """
        # Every page: an account in more than 100 groups had its role on page
        # two, and the explanation said it held none.
        entries = self._paginate_graph_collection(
            self._url(f"/users/{user_id.strip()}/transitiveMemberOf"),
            initial_params={"$select": "id,displayName"},
        )
        roles = []
        for entry in entries:
            if str(entry.get("@odata.type", "")).endswith("directoryRole"):
                name = (entry.get("displayName") or "").strip()
                if name:
                    roles.append(name)
        return sorted(set(roles))

    def set_account_enabled(self, user_id: str, *, enabled: bool) -> None:
        """Patch accountEnabled — used by cloud enable remediation."""
        self._request(
            "PATCH",
            f"/users/{user_id.strip()}",
            json_body={"accountEnabled": bool(enabled)},
        )

    def delete_user(self, user_id: str) -> None:
        """Soft-delete user — moves to Entra deleted users (~30 day retention)."""
        self._request("DELETE", f"/users/{user_id.strip()}")

    def _paginate_graph_collection(
        self,
        start_url: str,
        *,
        initial_params: dict[str, str] | None = None,
        timeout: float = 60.0,
    ) -> list[dict[str, Any]]:
        """Page a Graph collection, refreshing the token each page for long scans."""
        items: list[dict[str, Any]] = []
        params = initial_params
        url: str | None = start_url
        http = self._http()
        while url:
            # A token per page (the MSAL cache makes it cheap) so a long scan
            # cannot expire mid-pagination, and a throttled page is retried
            # rather than throwing away every page before it.
            response = http.send("GET", url, params=params)
            raise_for_graph_error(response, method="GET", url=url)
            payload = response.json()
            items.extend(payload.get("value", []))
            url = payload.get("@odata.nextLink")
            params = None
        return items

    def iter_all_users(
        self,
        *,
        page_size: int = 999,
        select: str | None = None,
    ) -> list[dict[str, Any]]:
        """Page through all Entra users."""
        resolved_select = select or CLOUD_USER_SELECT
        return self._paginate_graph_collection(
            f"{GRAPH_ROOT}/users",
            initial_params={"$select": resolved_select, "$top": str(page_size)},
        )

    def iter_all_users_for_audit(self, *, page_size: int = 999) -> list[dict[str, Any]]:
        return self.iter_all_users(page_size=page_size, select=CLOUD_AUDIT_USER_SELECT)

    def iter_dynamic_groups(self, *, page_size: int = 999) -> list[dict[str, Any]]:
        """Every group, with its membership rule and licence assignments.

        Not filtered to dynamic ones, despite the name it kept: a **static**
        group assigning a licence blocks exactly as hard, and filtering it out
        here made it invisible to a move plan rather than absent from the
        tenant. The distinction is reported per group instead — a static group
        can have members removed, a dynamic one cannot.


        Membership of a dynamic group cannot be changed through any API — Graph
        refuses an add or remove outright, because the rule owns it. So the only
        way to move somebody between two of them is to change the attribute the
        rule reads, and the rule is the only place that says which attribute
        that is. Reading them here is what turns "change their group" into a
        specific attribute and a specific value.
        """
        return self._paginate_graph_collection(
            f"{GRAPH_ROOT}/groups",
            initial_params={
                "$select": "id,displayName,description,groupTypes,membershipRule,"
                "membershipRuleProcessingState,assignedLicenses",
                "$top": str(page_size),
            },
        )

    def iter_groups_for_sync_errors(self, *, page_size: int = 999) -> list[dict[str, Any]]:
        """Groups carrying on-prem provisioning errors.

        The tenant's sync-error report counts users, groups **and** contacts;
        walking only `/users` reported zero at an install whose failing exports
        were on other object types. Duplicate `proxyAddresses` on a mail-enabled
        group is one of the commonest causes of a stuck export.
        """
        return self._paginate_graph_collection(
            f"{GRAPH_ROOT}/groups",
            initial_params={"$select": SYNC_ERROR_GROUP_SELECT, "$top": str(page_size)},
        )

    def iter_contacts_for_sync_errors(self, *, page_size: int = 999) -> list[dict[str, Any]]:
        """Organizational contacts carrying on-prem provisioning errors."""
        return self._paginate_graph_collection(
            f"{GRAPH_ROOT}/contacts",
            initial_params={"$select": SYNC_ERROR_CONTACT_SELECT, "$top": str(page_size)},
        )

    def iter_users_for_sync_errors(self, *, page_size: int = 999) -> list[dict[str, Any]]:
        """Every Entra user, carrying its provisioning errors — unfiltered.

        The caller keeps the ones with errors, so it can also report how many
        accounts were looked at: "4 sync errors" means something different
        against 6,600 users than against a page that stopped early.

        Filtering server-side is deliberately not done here. `$filter` over
        `onPremisesProvisioningErrors/any(...)` is an advanced query needing
        `$count=true` and the ConsistencyLevel header, and it answers 400 on a
        tenant where that path is not enabled — which would turn the feature off
        rather than making it slower. Paging the directory is a walk this app
        already does for both audits.
        """
        return self._paginate_graph_collection(
            f"{GRAPH_ROOT}/users",
            initial_params={"$select": SYNC_ERROR_USER_SELECT, "$top": str(page_size)},
        )

    def iter_deleted_users_for_audit(self, *, page_size: int = 999) -> list[dict[str, Any]]:
        """Page through soft-deleted Entra users in the recycle bin."""
        return self._paginate_graph_collection(
            f"{GRAPH_ROOT}/directory/deletedItems/microsoft.graph.user",
            initial_params={"$select": DELETED_AUDIT_USER_SELECT, "$top": str(page_size)},
        )

    def set_on_premises_immutable_id(self, user_id: str, immutable_id: str) -> dict[str, Any]:
        """Hard-match a cloud user to an on-prem object by writing its source anchor.

        Graph rejects this for accounts Entra already syncs from on-prem
        (`onPremisesSyncEnabled: true`) — the anchor is AD Connect's to own there.
        Callers must confirm the account is under cloud authority first.
        """
        return self._request(
            "PATCH",
            f"/users/{user_id.strip()}",
            json_body={"onPremisesImmutableId": immutable_id.strip()},
        )

    def restore_deleted_user(self, object_id: str) -> dict[str, Any]:
        """Restore a soft-deleted user from the Entra recycle bin."""
        return self._request("POST", f"/directory/deletedItems/{object_id.strip()}/restore")

    def list_phone_authentication_methods(self, user_id: str) -> list[dict[str, Any]]:
        payload = self._request("GET", f"/users/{user_id.strip()}/authentication/phoneMethods")
        return list(payload.get("value", []))

    def list_authentication_methods(self, user_id: str) -> list[dict[str, Any]]:
        payload = self._request("GET", f"/users/{user_id.strip()}/authentication/methods")
        return list(payload.get("value", []))

    def get_sign_in_preferences(self, user_id: str) -> dict[str, Any]:
        """Read the user's MFA method preferences.

        Only exposed on the beta endpoint; returns {} when unavailable so callers
        can degrade to a weaker risk assessment rather than failing the request.
        """
        try:
            return self._request(
                "GET",
                f"{GRAPH_BETA_ROOT}/users/{user_id.strip()}/authentication/signInPreferences",
            )
        except RuntimeError:
            return {}

    def create_phone_authentication_method(
        self,
        user_id: str,
        *,
        phone_number: str,
        phone_type: str = "mobile",
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/users/{user_id.strip()}/authentication/phoneMethods",
            json_body={"phoneNumber": phone_number, "phoneType": phone_type},
        )

    def update_phone_authentication_method(
        self,
        user_id: str,
        phone_method_id: str,
        *,
        phone_number: str,
        phone_type: str = "mobile",
    ) -> dict[str, Any]:
        return self._request(
            "PATCH",
            f"/users/{user_id.strip()}/authentication/phoneMethods/{phone_method_id.strip()}",
            json_body={"phoneNumber": phone_number, "phoneType": phone_type},
        )

    def search_users(self, query: str, *, limit: int = 25) -> list[dict[str, Any]]:
        text = query.strip()
        if not text:
            return []
        escaped = _escape_odata(text)
        clauses = [
            f"startswith(userPrincipalName,'{escaped}')",
            f"startswith(mail,'{escaped}')",
            f"startswith(displayName,'{escaped}')",
            f"startswith(givenName,'{escaped}')",
            f"startswith(surname,'{escaped}')",
        ]
        if "@" in text:
            clauses.append(f"userPrincipalName eq '{escaped}'")
            clauses.append(f"mail eq '{escaped}'")
        payload = self._get(
            "/users",
            {
                "$filter": " or ".join(clauses),
                "$select": CLOUD_USER_SELECT,
                "$top": str(limit),
            },
        )
        return list(payload.get("value", []))
