from __future__ import annotations

import pytest

from app.audit.logger import AuditLogger
from tests.pilot_graph_fakes import attach
from app.services.student_pilot_migration_service import (
    StudentPilotMigrationService,
    allocate_pilot_local,
    build_migration_plan,
    build_pilot_local_base,
    check_migration_eligibility,
    pilot_local_candidate,
    pilot_settings,
)

CONFIG = {
    "domains": {"student": "mvsu.edu", "staff": "mvsu.edu"},
    "ous": {
        "student": "OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
        "staff": "OU=process,OU=MVSU Employees,DC=mvsu,DC=edu",
    },
    "sam_account": {"max_length": 20, "suffix_reserve": 3},
    "student_identity_pilot": {
        "domain": "students.mvsu.edu",
        "legacy_domain": "mvsu.edu",
        "number_start": 1,
        "migration_enabled": True,
        "allowlist_ids": [],
    },
}


def make_user(**overrides):
    user = {
        "distinguished_name": "CN=John Smith,OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
        "given_name": "John",
        "surname": "Smith",
        "display_name": "John Smith",
        "sam_account_name": "john.smith",
        "mail": "john.smith@mvsu.edu",
        "user_principal_name": "john.smith@mvsu.edu",
        "extension_attribute1": "Student",
        "extension_attribute3": "201247742",
        "ou": "OU=process,OU=MVSU Students,DC=mvsu,DC=edu",
        "proxy_addresses": ["SMTP:john.smith@mvsu.edu", "x500:/o=Exchange/cn=jsmith"],
    }
    user.update(overrides)
    return user


def test_pilot_settings_defaults() -> None:
    cfg = pilot_settings({})
    assert cfg["domain"] == "students.mvsu.edu"
    assert cfg["legacy_domain"] == "mvsu.edu"
    assert cfg["number_start"] == 1
    assert cfg["migration_enabled"] is True
    assert cfg["allowlist_ids"] == []
    assert cfg["sam_max_length"] == 20


def test_build_pilot_local_base_compound_names() -> None:
    assert build_pilot_local_base("John", "Smith") == "jsmith"
    # Compound: first letter of primary given name + last word of last name
    assert build_pilot_local_base("Mary Jane", "Smith Jones") == "mjones"
    assert build_pilot_local_base("A'Tasha", "O'Neal") == "aoneal"


def test_pilot_local_candidate_truncates_keeping_digits() -> None:
    assert pilot_local_candidate("jsmith", 1) == "jsmith1"
    long_base = "j" + "x" * 25
    candidate = pilot_local_candidate(long_base, 12, max_length=20)
    assert len(candidate) == 20
    assert candidate.endswith("12")


def test_allocate_pilot_local_increments_until_free() -> None:
    taken = {"jsmith1", "jsmith2"}
    assert allocate_pilot_local("jsmith", lambda local: local in taken) == "jsmith3"
    assert allocate_pilot_local("jsmith", lambda local: False) == "jsmith1"


def test_allocate_pilot_local_respects_number_start() -> None:
    assert allocate_pilot_local("jsmith", lambda local: False, number_start=5) == "jsmith5"


def test_eligibility_legacy_student_is_eligible() -> None:
    result = check_migration_eligibility(make_user(), CONFIG)
    assert result["eligible"] is True
    assert result["reasons"] == []
    assert result["legacy_address"] == "john.smith@mvsu.edu"
    assert result["pilot_domain"] == "students.mvsu.edu"


def test_eligibility_rejects_staff() -> None:
    result = check_migration_eligibility(make_user(extension_attribute1="Staff"), CONFIG)
    assert result["eligible"] is False
    assert any("Not a student" in reason for reason in result["reasons"])


def test_eligibility_rejects_already_pilot_domain() -> None:
    result = check_migration_eligibility(
        make_user(
            mail="jsmith1@students.mvsu.edu",
            user_principal_name="jsmith1@students.mvsu.edu",
        ),
        CONFIG,
    )
    assert result["eligible"] is False
    assert any("Already on the pilot domain" in reason for reason in result["reasons"])


def test_eligibility_rejects_cloud_only() -> None:
    result = check_migration_eligibility(
        make_user(distinguished_name="", cloud_only=True), CONFIG
    )
    assert result["eligible"] is False
    assert any("on-premises" in reason for reason in result["reasons"])


def test_eligibility_rejects_non_legacy_domain() -> None:
    result = check_migration_eligibility(
        make_user(mail="john@example.com", user_principal_name="john@example.com"), CONFIG
    )
    assert result["eligible"] is False
    assert any("No legacy" in reason for reason in result["reasons"])


def test_eligibility_respects_migration_toggle() -> None:
    config = {**CONFIG, "student_identity_pilot": {**CONFIG["student_identity_pilot"], "migration_enabled": False}}
    result = check_migration_eligibility(make_user(), config)
    assert result["eligible"] is False
    assert result["enabled"] is False


def test_eligibility_allowlist_gates_ids() -> None:
    config = {
        **CONFIG,
        "student_identity_pilot": {**CONFIG["student_identity_pilot"], "allowlist_ids": ["999"]},
    }
    result = check_migration_eligibility(make_user(), config)
    assert result["eligible"] is False
    assert any("allowlist" in reason for reason in result["reasons"])

    config["student_identity_pilot"]["allowlist_ids"] = ["201247742"]
    assert check_migration_eligibility(make_user(), config)["eligible"] is True


def test_eligibility_student_ou_without_ext1() -> None:
    result = check_migration_eligibility(make_user(extension_attribute1=""), CONFIG)
    assert result["eligible"] is True

    staff_ou_user = make_user(
        extension_attribute1="",
        ou="OU=process,OU=MVSU Employees,DC=mvsu,DC=edu",
    )
    assert check_migration_eligibility(staff_ou_user, CONFIG)["eligible"] is False


def test_build_migration_plan_preserves_legacy_alias() -> None:
    plan = build_migration_plan(make_user(), new_local="jsmith1", pilot_domain="students.mvsu.edu")
    assert plan["new"] == {
        "user_principal_name": "jsmith1@students.mvsu.edu",
        "mail": "jsmith1@students.mvsu.edu",
        "sam_account_name": "jsmith1",
        "display_name": "John Smith",
    }
    assert plan["display_name_filled"] is False  # already had one: never rewritten
    assert plan["old"]["mail"] == "john.smith@mvsu.edu"
    assert plan["legacy_aliases"] == ["smtp:john.smith@mvsu.edu"]
    after = plan["proxy_addresses_after"]
    assert "SMTP:jsmith1@students.mvsu.edu" in after
    assert "smtp:john.smith@mvsu.edu" in after
    # Old primary must not survive as a primary
    assert "SMTP:john.smith@mvsu.edu" not in after
    # Exchange system entries preserved
    assert "x500:/o=Exchange/cn=jsmith" in after


def test_build_migration_plan_distinct_upn_and_mail_both_kept() -> None:
    plan = build_migration_plan(
        make_user(user_principal_name="jsmith@mvsu.edu"),
        new_local="jsmith1",
        pilot_domain="students.mvsu.edu",
    )
    assert plan["legacy_aliases"] == ["smtp:john.smith@mvsu.edu", "smtp:jsmith@mvsu.edu"]


class FakeADClient:
    def __init__(self, user, taken_sams=None):
        self.user = user
        self.taken_sams = set(taken_sams or [])
        self.updated_attributes = None
        self.set_proxies = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get_user_detail(self, user_dn):
        return dict(self.user)

    def find_user_by_sam(self, sam):
        if sam in self.taken_sams:
            class Hit:
                dn = "CN=Other,DC=mvsu,DC=edu"

            return Hit()
        return None

    def find_user_by_mail(self, mail):
        return None

    def find_address_holders(self, address):
        return []


def make_service(tmp_path, fake_client) -> StudentPilotMigrationService:
    service = StudentPilotMigrationService.__new__(StudentPilotMigrationService)
    service.config = CONFIG
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir(exist_ok=True)
    service.audit = AuditLogger(audit_dir)
    service._ad_client = lambda: fake_client  # type: ignore[method-assign]
    service.reload_config = lambda: None  # type: ignore[method-assign]
    attach(service)
    return service


def test_migrate_dry_run_response_shape(tmp_path) -> None:
    fake = FakeADClient(make_user(), taken_sams={"jsmith1"})
    service = make_service(tmp_path, fake)
    job = service.migrate(make_user()["distinguished_name"], dry_run=True)

    assert job.dry_run is True
    assert job.run_type == "user_pilot_migration"
    row = job.rows[0]
    assert row["status"] == "DRY_MIGRATE"
    assert row["action"] == "MIGRATE_STUDENT_PILOT"
    # jsmith1 is taken by another account -> increments to jsmith2
    assert row["plan"]["new"]["user_principal_name"] == "jsmith2@students.mvsu.edu"
    assert row["plan"]["new"]["sam_account_name"] == "jsmith2"
    assert row["plan"]["legacy_aliases"] == ["smtp:john.smith@mvsu.edu"]
    assert row["eligibility"]["eligible"] is True
    assert fake.updated_attributes is None  # dry run writes nothing


def test_migrate_rejects_ineligible_account(tmp_path) -> None:
    fake = FakeADClient(make_user(extension_attribute1="Staff"))
    service = make_service(tmp_path, fake)
    with pytest.raises(ValueError, match="not eligible"):
        service.migrate(make_user()["distinguished_name"], dry_run=True)


# --- Import MIGRATE uses the same plan as the Directory -------------------------

class FakeImportAD:
    def __init__(self, proxies):
        self.proxies = list(proxies)
        self.updated = None
        self.set_proxies = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get_proxy_addresses(self, dn):
        return list(self.proxies)

    # What the import's server-side gate asks before a MIGRATE: the account
    # holding this campus ID (a legacy @mvsu.edu student), and whether the new
    # address and username are free.
    def find_users_by_student_id(self, student_id):
        from app.ad.client import ADUserSummary

        if student_id != "201247742":
            return []
        return [
            ADUserSummary(
                dn=make_user()["distinguished_name"],
                sam_account_name="john.smith",
                user_principal_name="jsmith@mvsu.edu",
                mail="john.smith@mvsu.edu",
                extension_attribute3="201247742",
                extension_attribute1="Student",
            )
        ]

    def find_users_by_mail(self, mail):
        return []

    def find_address_holders(self, address):
        return []

    def find_user_by_sam(self, sam):
        return None

    def update_user_attributes(self, dn, changes):
        self.updated = changes
        if "proxyAddresses" in changes:
            # The identity and the proxies are one modify now.
            self.set_proxies = list(changes["proxyAddresses"])

    def set_proxy_addresses(self, dn, proxies):
        self.set_proxies = proxies


def _import_service(tmp_path, fake):
    from app.services.import_service import ImportService

    service = ImportService.__new__(ImportService)
    service.config = {
        **CONFIG,
        "import": {},
        "student_sso_documents": {"enabled": False},
        "notifications": {"account_created": {"enabled": False}},
    }
    service.audit = AuditLogger(tmp_path / "audit")
    service.reload_config = lambda: None  # type: ignore[method-assign]
    service._ad_client = lambda: fake  # type: ignore[method-assign]
    return service


def _migrate_row(**overrides):
    from app.transform.planner import PlannedUser

    row = dict(
        source_file="x.csv", line_number=2, student_id="201247742", user_type="student",
        given_name="John", surname="Smith", display_name="John Smith",
        sam_account_name="jsmith1", user_principal_name="jsmith1@students.mvsu.edu",
        mail="jsmith1@students.mvsu.edu", password="201247742@JS",
        extension_attribute1="Student", extension_attribute3="201247742", extension_attribute9="",
        usage_location="US", target_ou="OU=x", action="MIGRATE", suggested_action="MIGRATE",
        flags=["STUDENT_IDENTITY_PILOT", "PILOT_MIGRATION"],
        ad_existing={
            "distinguished_name": make_user()["distinguished_name"],
            "sam_account_name": "john.smith",
            "user_principal_name": "jsmith@mvsu.edu",
            "mail": "john.smith@mvsu.edu",
        },
    )
    row.update(overrides)
    return PlannedUser(**row)


def test_import_migrate_writes_the_same_aliases_as_the_directory(tmp_path) -> None:
    current = ["SMTP:john.smith@mvsu.edu", "smtp:jsmith@mvsu.edu", "smtp:old.nick@mvsu.edu",
               "x500:/o=Exchange/cn=jsmith"]
    fake = FakeImportAD(current)
    job = _import_service(tmp_path, fake).execute_import(
        [_migrate_row()], source_files=[], dry_run=False, student_identity_pilot=True
    )
    assert job.rows[0]["status"] == "MIGRATED"

    expected = build_migration_plan(
        {"user_principal_name": "jsmith@mvsu.edu", "mail": "john.smith@mvsu.edu",
         "sam_account_name": "john.smith", "proxy_addresses": current},
        new_local="jsmith1", pilot_domain="students.mvsu.edu",
    )["proxy_addresses_after"]
    assert fake.set_proxies == expected
    # Every old address still delivers; the new one is primary.
    for alias in ("smtp:john.smith@mvsu.edu", "smtp:jsmith@mvsu.edu", "smtp:old.nick@mvsu.edu"):
        assert alias in fake.set_proxies
    assert fake.set_proxies[0] == "SMTP:jsmith1@students.mvsu.edu"


def test_import_refuses_migrate_on_a_row_not_planned_as_a_migration(tmp_path) -> None:
    fake = FakeImportAD(["SMTP:john.smith@mvsu.edu"])
    row = _migrate_row(flags=[], mail="john.smith@mvsu.edu", user_principal_name="john.smith@mvsu.edu")
    job = _import_service(tmp_path, fake).execute_import(
        [row], source_files=[], dry_run=False, student_identity_pilot=True
    )
    assert job.rows[0]["status"] == "FAILED"
    # Refused because the row does not move the account to a pilot address —
    # decided from the row and AD, not from the PILOT_MIGRATION flag it omits.
    assert "students.mvsu.edu" in job.rows[0]["messages"][-1]
    assert fake.updated is None and fake.set_proxies is None


def test_the_dry_run_shows_the_same_refusal(tmp_path) -> None:
    row = _migrate_row(flags=[], mail="john.smith@mvsu.edu", user_principal_name="john.smith@mvsu.edu")
    job = _import_service(tmp_path, FakeImportAD([])).execute_import([row], source_files=[], dry_run=True)
    assert job.rows[0]["status"] == "FAILED"
