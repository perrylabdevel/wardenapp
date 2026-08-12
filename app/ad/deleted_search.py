"""LDAP search helpers for deleted AD user objects (Recycle Bin).

The methods mirror what lives on ADClient in the design doc; they sit here so
installs where client.py is not writable can still ship the feature. When
client.py is editable, these can be folded into ADClient unchanged.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from ldap3.protocol.microsoft import show_deleted_control

from app.ad.client import ADClient
from app.ad.deleted_attrs import DELETED_USER_ATTRS
from app.transform.recycle_analyze import parse_when_changed


class DeletedUserSearch:
    def __init__(self, client: ADClient) -> None:
        self._client = client

    @staticmethod
    def _raw_attr(raw_attrs: dict[str, Any], name: str) -> Any:
        value = raw_attrs.get(name)
        if isinstance(value, list):
            return value[0] if value else None
        return value

    def _build_deleted_row(self, dn: str, raw_attrs: dict[str, Any]) -> dict[str, Any]:
        """Normalize LDAP attributes into the raw row shape recycle_analyze expects."""
        row = {
            attr: ADClient._scalar(self._raw_attr(raw_attrs, attr))
            for attr in DELETED_USER_ATTRS
            if self._raw_attr(raw_attrs, attr) is not None
        }
        if not row.get("distinguishedName"):
            row["distinguishedName"] = dn
        row["object_guid"] = ADClient.format_object_guid(self._raw_attr(raw_attrs, "objectGUID"))
        return row

    @staticmethod
    def sort_rows_by_when_changed(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Most recently changed first (typical proxy for deletion order)."""

        def _sort_key(row: dict[str, Any]) -> datetime:
            parsed = parse_when_changed(row.get("whenChanged"))
            if parsed is None:
                return datetime.min.replace(tzinfo=timezone.utc)
            return parsed

        return sorted(rows, key=_sort_key, reverse=True)

    def _deleted_objects_search_base(self) -> str:
        return f"CN=Deleted Objects,{self._client.config.base_dn}"

    def _search_deleted_entries(
        self,
        search_filter: str,
        *,
        search_base: str | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        attrs = DELETED_USER_ATTRS
        controls = [show_deleted_control()]
        bases: list[str] = []
        if search_base:
            bases.append(search_base)
        else:
            bases.append(self._deleted_objects_search_base())
            bases.append(self._client.config.base_dn)

        seen_guids: set[str] = set()
        results: list[dict[str, Any]] = []
        for base in bases:
            self._client.connection.search(
                search_base=base,
                search_filter=search_filter,
                search_scope="SUBTREE",
                attributes=attrs,
                controls=controls,
                size_limit=max(limit, 1),
            )
            for entry in self._client.connection.entries:
                raw_attrs = {
                    attr: getattr(entry, attr).value
                    for attr in attrs
                    if hasattr(entry, attr)
                }
                row = self._build_deleted_row(str(entry.entry_dn), raw_attrs)
                guid = row.get("object_guid") or ""
                if guid and guid in seen_guids:
                    continue
                if guid:
                    seen_guids.add(guid)
                results.append(row)
                if len(results) >= limit:
                    return results
        return results

    def search_deleted_users(
        self,
        query: str,
        *,
        mode: str = "query",
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        text = (query or "").strip()
        limit = max(1, min(limit, 200))
        # objectCategory=person does not match recycle-bin users on this forest;
        # objectClass=user + isDeleted is sufficient with SHOW_DELETED.
        base_filter = "(&(objectClass=user)(isDeleted=TRUE))"

        if not text:
            rows = self.scan_all_deleted_users(limit=limit)
            return self.sort_rows_by_when_changed(rows)

        mode_key = (mode or "query").strip().lower()
        if mode_key in {"ext3", "extension_attribute3", "student_id", "id"}:
            search_filter = (
                f"(&{base_filter}(extensionAttribute3={self._client._escape(text)}))"
            )
        elif mode_key in {"sam", "samaccountname"}:
            escaped = self._client._escape(text)
            search_filter = f"(&{base_filter}(|(sAMAccountName={escaped})(sAMAccountName=*{escaped}*)))"
        elif mode_key in {"mail", "email"}:
            escaped = self._client._escape(text)
            search_filter = (
                f"(&{base_filter}(|(mail={escaped})(proxyAddresses=smtp:{escaped})(proxyAddresses=SMTP:{escaped})))"
            )
        elif mode_key in {"upn", "userprincipalname"}:
            escaped = self._client._escape(text)
            search_filter = f"(&{base_filter}(userPrincipalName={escaped}))"
        else:
            escaped = self._client._escape(text)
            clauses = [
                f"(extensionAttribute3={escaped})",
                f"(sAMAccountName={escaped})",
                f"(mail={escaped})",
                f"(userPrincipalName={escaped})",
            ]
            if "@" in text:
                clauses.append(f"(proxyAddresses=smtp:{escaped})")
                clauses.append(f"(proxyAddresses=SMTP:{escaped})")
            else:
                clauses.append(f"(displayName=*{escaped}*)")
                clauses.append(f"(cn=*{escaped}*)")
            search_filter = f"(&{base_filter}(|{''.join(clauses)}))"

        return self._search_deleted_entries(search_filter, limit=limit)

    def scan_all_deleted_users(
        self,
        *,
        limit: int = 5000,
        paged_size: int = 500,
    ) -> list[dict[str, Any]]:
        """Paged LDAP scan of deleted user objects in CN=Deleted Objects."""
        max_rows = max(1, limit)
        page = max(1, min(paged_size, 1000))
        base_filter = "(&(objectClass=user)(isDeleted=TRUE))"
        attrs = DELETED_USER_ATTRS
        controls = [show_deleted_control()]
        search_base = self._deleted_objects_search_base()

        seen_guids: set[str] = set()
        results: list[dict[str, Any]] = []
        entry_generator = self._client.connection.extend.standard.paged_search(
            search_base=search_base,
            search_filter=base_filter,
            search_scope="SUBTREE",
            attributes=attrs,
            paged_size=page,
            generator=True,
            controls=controls,
        )
        for entry in entry_generator:
            if entry.get("type") != "searchResEntry":
                continue
            row = self._build_deleted_row(
                str(entry.get("dn", "")),
                entry.get("attributes") or {},
            )
            guid = row.get("object_guid") or ""
            if guid and guid in seen_guids:
                continue
            if guid:
                seen_guids.add(guid)
            results.append(row)
            if len(results) >= max_rows:
                break
        return results

    def get_deleted_user_by_guid(self, object_guid: str) -> dict[str, Any] | None:
        guid_text = (object_guid or "").strip().strip("{}")
        if not guid_text:
            raise ValueError("object_guid is required")
        try:
            guid_bytes = uuid.UUID(guid_text).bytes_le
        except ValueError as exc:
            raise ValueError(f"object_guid is not a valid GUID: {object_guid}") from exc

        from ldap3.utils.conv import escape_bytes

        hex_guid = "\\" + escape_bytes(guid_bytes)
        search_filter = (
            f"(&(&(objectClass=user)(isDeleted=TRUE))(objectGUID={hex_guid}))"
        )
        entries = self._search_deleted_entries(search_filter, limit=1)
        return entries[0] if entries else None

    def probe_recycle_bin_enabled(self) -> dict[str, Any]:
        self._client.connection.search(
            search_base="",
            search_filter="(objectClass=*)",
            search_scope="BASE",
            attributes=["defaultNamingContext", "configurationNamingContext", "msDS-EnabledFeature"],
        )
        root = self._client.connection.entries[0] if self._client.connection.entries else None
        if root is None:
            return {"enabled": False, "message": "Could not read rootDSE.", "scopes": [], "source": "ldap"}

        enabled_features: list[str] = []
        if "msDS-EnabledFeature" in getattr(root, "entry_attributes_as_dict", {}):
            raw = root["msDS-EnabledFeature"].value
            if isinstance(raw, list):
                enabled_features = [str(item) for item in raw]
            elif raw:
                enabled_features = [str(raw)]

        recycle_dn_fragment = "CN=Recycle Bin Feature,"
        enabled = any(recycle_dn_fragment.casefold() in feat.casefold() for feat in enabled_features)
        message = (
            "AD Recycle Bin appears enabled for this forest."
            if enabled
            else "AD Recycle Bin does not appear enabled (msDS-EnabledFeature on rootDSE)."
        )
        return {
            "enabled": enabled,
            "scopes": enabled_features,
            "message": message,
            "source": "ldap",
        }
