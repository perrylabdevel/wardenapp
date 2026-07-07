from app.ad.client import build_create_user_attributes


def test_create_user_attributes_omit_empty_extension_attrs() -> None:
    attrs = build_create_user_attributes(
        cn="Alfred Gray",
        sam_account_name="alfred.gray",
        user_principal_name="alfred.gray@mvsu.edu",
        given_name="Alfred",
        surname="Gary",
        display_name="Alfred Gray",
        mail="alfred.gray@mvsu.edu",
        extension_attribute1="Staff",
        extension_attribute3="V00191224",
        extension_attribute9="",
        user_account_control=514,
    )
    assert "extensionAttribute1" in attrs
    assert "extensionAttribute3" in attrs
    assert "extensionAttribute9" not in attrs
