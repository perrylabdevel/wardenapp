from app.transform.student_pilot_migration import build_pilot_migration_proxies


def test_build_pilot_migration_proxies_preserves_legacy_alias() -> None:
    proxies = build_pilot_migration_proxies(
        new_email="tcrowell1@students.mvsu.edu",
        old_primary="tyler.crowell@mvsu.edu",
        existing_proxies=["SMTP:tyler.crowell@mvsu.edu", "smtp:other@mvsu.edu"],
    )
    assert proxies[0] == "SMTP:tcrowell1@students.mvsu.edu"
    assert "smtp:tyler.crowell@mvsu.edu" in proxies
    assert "smtp:other@mvsu.edu" in proxies
