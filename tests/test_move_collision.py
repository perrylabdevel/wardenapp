from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.ad.client import ADClient, ADConfig, ADServerConfig
from app.ad.user_record import build_unique_cn_candidates, parse_cn_from_dn


def test_parse_cn_from_dn() -> None:
    assert parse_cn_from_dn("CN=Carrie Williams,OU=temp,DC=mvsu,DC=edu") == "Carrie Williams"


def test_build_unique_cn_candidates_prefers_sam_suffix() -> None:
    candidates = build_unique_cn_candidates(
        display_name="Carrie Williams",
        sam_account_name="carrie.williams",
        extension_attribute3="202012345",
        current_cn="Carrie Williams",
    )
    assert candidates[0] == "Carrie Williams (carrie.williams)"
    assert "Carrie Williams (202012345)" in candidates
    assert "carrie.williams" in candidates
    assert "Carrie Williams" not in candidates


def test_move_user_to_ou_renames_on_collision() -> None:
    client = ADClient(
        ADConfig(
            domain="mvsu.edu",
            base_dn="DC=mvsu,DC=edu",
            servers=[ADServerConfig(host="dc.example.com")],
        ),
        "user@example.com",
        "secret",
    )
    connection = MagicMock()
    client._connection = connection
    connection.result = {"result": 68, "description": "entryAlreadyExists"}

    user_dn = "CN=Carrie Williams,OU=Inactive Students,OU=MVSU Students,DC=mvsu,DC=edu"
    target_ou = "OU=DISABLED,DC=mvsu,DC=edu"

    def modify_side_effect(dn: str, relative_dn: str, new_superior: str) -> bool:
        if relative_dn == "CN=Carrie Williams":
            connection.result = {"result": 68, "description": "entryAlreadyExists"}
            return False
        if relative_dn == "CN=Carrie Williams (carrie.williams)":
            connection.result = {"result": 0, "description": "success"}
            return True
        raise AssertionError(f"unexpected relative_dn: {relative_dn}")

    connection.modify_dn.side_effect = modify_side_effect

    final_dn = client.move_user_to_ou(
        user_dn,
        target_ou,
        rename_on_collision=True,
        display_name="Carrie Williams",
        sam_account_name="carrie.williams",
        extension_attribute3="202012345",
    )

    assert final_dn == "CN=Carrie Williams (carrie.williams),OU=DISABLED,DC=mvsu,DC=edu"
    assert connection.modify_dn.call_count == 2


def test_move_user_to_ou_renames_when_modify_dn_raises_entry_exists() -> None:
    from ldap3.core.exceptions import LDAPEntryAlreadyExistsResult

    client = ADClient(
        ADConfig(
            domain="mvsu.edu",
            base_dn="DC=mvsu,DC=edu",
            servers=[ADServerConfig(host="dc.example.com")],
        ),
        "user@example.com",
        "secret",
    )
    connection = MagicMock()
    client._connection = connection

    user_dn = "CN=Richard Myers III,OU=temp,OU=1111GOTHRU,DC=mvsu,DC=edu"
    target_ou = "OU=DISABLED,DC=mvsu,DC=edu"
    calls: list[str] = []

    def modify_side_effect(dn: str, relative_dn: str, new_superior: str) -> bool:
        calls.append(relative_dn)
        if relative_dn == "CN=Richard Myers III":
            raise LDAPEntryAlreadyExistsResult("entryAlreadyExists")
        if relative_dn == "CN=Richard Myers III (richard.myers)":
            return True
        raise AssertionError(f"unexpected relative_dn: {relative_dn}")

    connection.modify_dn.side_effect = modify_side_effect

    final_dn = client.move_user_to_ou(
        user_dn,
        target_ou,
        rename_on_collision=True,
        display_name="Richard Myers III",
        sam_account_name="richard.myers",
        extension_attribute3="",
    )

    assert calls == ["CN=Richard Myers III", "CN=Richard Myers III (richard.myers)"]
    assert final_dn == "CN=Richard Myers III (richard.myers),OU=DISABLED,DC=mvsu,DC=edu"


def test_move_user_to_ou_raises_without_collision_handling() -> None:
    from ldap3.core.exceptions import LDAPEntryAlreadyExistsResult

    client = ADClient(
        ADConfig(
            domain="mvsu.edu",
            base_dn="DC=mvsu,DC=edu",
            servers=[ADServerConfig(host="dc.example.com")],
        ),
        "user@example.com",
        "secret",
    )
    connection = MagicMock()
    client._connection = connection
    connection.modify_dn.side_effect = LDAPEntryAlreadyExistsResult("entryAlreadyExists")

    with pytest.raises(RuntimeError, match="move user"):
        client.move_user_to_ou("CN=User,OU=temp,DC=mvsu,DC=edu", "OU=DISABLED,DC=mvsu,DC=edu")
