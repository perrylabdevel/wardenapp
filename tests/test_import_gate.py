"""The import's server-side gate, and the collisions the planner used to miss.

Rows reach `execute_import` from the browser, so nothing in them is trusted as a
decision: not `status`, not `flags`, not the extension attributes or the OU.
The gate re-derives what configuration decides and re-reads AD for what makes
each write safe — in the dry run as well as the live run. These tests drive the
real `execute_import` and `preview_rows` against a small fake directory.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from app.ad.client import ADClient, ADUserSummary
from app.audit.logger import AuditLogger
from app.services.import_service import ImportService
from app.transform.planner import PlannedUser, RowStatus, SuffixStrategy
from app.transform.source_parser import SourceRow

BASE = "DC=mvsu,DC=edu"
STUDENT_OU = f"OU=process,OU=MVSU Students,{BASE}"

CONFIG = {
    "ad": {"base_dn": BASE},
    "domains": {"student": "mvsu.edu", "staff": "mvsu.edu"},
    "ous": {"student": STUDENT_OU, "staff": f"OU=process,OU=MVSU Employees,{BASE}"},
    "defaults": {
        "usage_location": "US",
        "extension_attribute1": {"student": "Student", "staff": "Staff"},
    },
    "sam_account": {"max_length": 20, "suffix_reserve": 3, "default_suffix_strategy": "numeric"},
    "import": {"ms_np_allow_dialin": True},
    "student_identity_pilot": {"enabled": False, "domain": "students.mvsu.edu", "number_start": 1},
    "student_sso_documents": {"enabled": False},
    "notifications": {"account_created": {"enabled": False}},
}


@dataclass
class FakeDirectory:
    """Users by DN, plus addresses held by objects that are not primary mail."""

    users: list[ADUserSummary] = field(default_factory=list)
    aliases: dict[str, list[str]] = field(default_factory=dict)
    created: list[dict] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    fail_lookup_for: str = ""
    deprioritize_ous: list[str] = field(default_factory=list)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def find_users_by_student_id(self, student_id: str) -> list[ADUserSummary]:
        if self.fail_lookup_for and student_id == self.fail_lookup_for:
            raise RuntimeError("LDAP socket closed")
        return [u for u in self.users if u.extension_attribute3 == student_id]

    def find_users_by_mail(self, mail: str) -> list[ADUserSummary]:
        m = mail.lower()
        return [u for u in self.users if m in {u.mail.lower(), u.user_principal_name.lower()}]

    def find_user_by_mail(self, mail: str) -> ADUserSummary | None:
        found = self.find_users_by_mail(mail)
        return found[0] if found else None

    def find_user_by_sam(self, sam: str) -> ADUserSummary | None:
        return next((u for u in self.users if u.sam_account_name.lower() == sam.lower()), None)

    def find_address_holders(self, address: str) -> list[str]:
        return [u.dn for u in self.find_users_by_mail(address)] + list(self.aliases.get(address.lower(), []))

    # The real allocator, running over this fake's lookups.
    find_free_pilot_identity = ADClient.find_free_pilot_identity

    def create_user(self, **kwargs) -> str:
        self.created.append(kwargs)
        dn = f"CN={kwargs['display_name']},{kwargs['target_ou']}"
        self.users.append(
            ADUserSummary(
                dn=dn,
                sam_account_name=kwargs["sam_account_name"],
                user_principal_name=kwargs["user_principal_name"],
                mail=kwargs["mail"],
                extension_attribute3=kwargs["extension_attribute3"],
                extension_attribute1=kwargs["extension_attribute1"],
            )
        )
        return dn

    def update_user(self, dn: str, **kwargs) -> list[str]:
        self.updated.append(dn)
        return ["givenName"]


def account(dn_name: str, *, sam: str, mail: str, student_id: str, ext1: str = "Student") -> ADUserSummary:
    return ADUserSummary(
        dn=f"CN={dn_name},{STUDENT_OU}",
        sam_account_name=sam,
        user_principal_name=mail,
        mail=mail,
        extension_attribute3=student_id,
        extension_attribute1=ext1,
    )


def service(tmp_path, directory: FakeDirectory, **config_overrides) -> ImportService:
    svc = ImportService.__new__(ImportService)
    svc.config = {**CONFIG, **config_overrides}
    svc.audit = AuditLogger(tmp_path / "audit")
    svc.reload_config = lambda: None  # type: ignore[method-assign]
    svc._ad_client = lambda: directory  # type: ignore[method-assign]
    return svc


def row(**overrides) -> PlannedUser:
    values = dict(
        source_file="students.csv",
        line_number=2,
        student_id="900000001",
        user_type="student",
        given_name="Pat",
        surname="Jones",
        display_name="Pat Jones",
        sam_account_name="pat.jones",
        user_principal_name="pat.jones@mvsu.edu",
        mail="pat.jones@mvsu.edu",
        password="900000001@PJ",
        extension_attribute1="Student",
        extension_attribute3="900000001",
        extension_attribute9="",
        usage_location="US",
        target_ou=STUDENT_OU,
        status="READY",
        action="CREATE",
        suggested_action="CREATE",
    )
    values.update(overrides)
    values["status"] = RowStatus(values["status"])
    return PlannedUser(**values)


def run(tmp_path, directory, rows, *, dry_run=False, **kwargs):
    return service(tmp_path, directory).execute_import(rows, source_files=["students.csv"], dry_run=dry_run, **kwargs)


# ---------- CREATE ----------


def test_a_clean_create_goes_through(tmp_path) -> None:
    directory = FakeDirectory()
    job = run(tmp_path, directory, [row()])
    assert job.rows[0]["status"] == "CREATED"
    assert len(directory.created) == 1


@pytest.mark.parametrize("dry_run", [False, True])
def test_create_refused_when_the_id_is_already_in_ad(tmp_path, dry_run) -> None:
    # Covers both a tampered status (DUPLICATE_ID rewritten to READY) and an
    # account made since the preview: the gate reads AD, not the row.
    directory = FakeDirectory(users=[account("Pat Jones2", sam="pjones", mail="pjones@mvsu.edu", student_id="900000001")])
    job = run(tmp_path, directory, [row(status="READY")], dry_run=dry_run)
    assert job.rows[0]["status"] == "FAILED"
    assert "900000001 is already on" in job.rows[0]["messages"][-1]
    assert directory.created == []


def test_create_refused_when_the_address_is_another_accounts_alias(tmp_path) -> None:
    holder = f"CN=Patricia Jones-Smith,{STUDENT_OU}"
    directory = FakeDirectory(aliases={"pat.jones@mvsu.edu": [holder]})
    job = run(tmp_path, directory, [row()])
    assert job.rows[0]["status"] == "FAILED"
    assert holder in job.rows[0]["messages"][-1]
    assert directory.created == []


def test_create_refused_when_the_username_is_taken(tmp_path) -> None:
    directory = FakeDirectory(users=[account("Other", sam="pat.jones", mail="other@mvsu.edu", student_id="1")])
    job = run(tmp_path, directory, [row()])
    assert job.rows[0]["status"] == "FAILED"
    assert "pat.jones" in job.rows[0]["messages"][-1]


def test_two_rows_in_one_dry_run_cannot_both_create_one_address(tmp_path) -> None:
    rows = [row(), row(line_number=3, student_id="900000002", sam_account_name="pat.jones2")]
    job = run(tmp_path, FakeDirectory(), rows, dry_run=True)
    assert job.rows[0]["status"] == "DRY_CREATE"
    assert job.rows[1]["status"] == "FAILED"
    assert "line 2" in job.rows[1]["messages"][-1]


def test_a_tampered_target_ou_is_refused(tmp_path) -> None:
    directory = FakeDirectory()
    job = run(tmp_path, directory, [row(target_ou=f"OU=Domain Controllers,{BASE}")])
    assert job.rows[0]["status"] == "FAILED"
    assert directory.created == []
    job = run(tmp_path, directory, [row(target_ou=f"CN=Users,{BASE}")])
    assert job.rows[0]["status"] == "FAILED"


def test_an_operator_chosen_ou_inside_the_domain_is_allowed(tmp_path) -> None:
    job = run(tmp_path, FakeDirectory(), [row(target_ou=f"OU=Summer Bridge,{BASE}")])
    assert job.rows[0]["status"] == "CREATED"


def test_config_owned_fields_are_rederived(tmp_path) -> None:
    directory = FakeDirectory()
    run(
        tmp_path,
        directory,
        [row(extension_attribute1="Staff", usage_location="XX", extension_attribute3="123456789")],
    )
    created = directory.created[0]
    assert created["extension_attribute1"] == "Student"
    assert created["usage_location"] == "US"
    # The campus ID is one value: the row's ID, whatever ext3 claimed.
    assert created["extension_attribute3"] == "900000001"


def test_an_unknown_user_type_is_refused(tmp_path) -> None:
    job = run(tmp_path, FakeDirectory(), [row(user_type="admin")])
    assert job.rows[0]["status"] == "FAILED"


# ---------- UPDATE ----------


def test_update_onto_an_account_matched_only_by_username_is_refused(tmp_path) -> None:
    holder = account("Pat Jones Senior", sam="pat.jones", mail="pjsenior@mvsu.edu", student_id="777")
    directory = FakeDirectory(users=[holder])
    job = run(tmp_path, directory, [row(action="UPDATE", ad_existing={"distinguished_name": holder.dn})])
    assert job.rows[0]["status"] == "FAILED"
    assert directory.updated == []


def test_update_onto_the_id_matched_account_goes_through(tmp_path) -> None:
    target = account("Pat Jones", sam="pjones", mail="pjones@mvsu.edu", student_id="900000001")
    directory = FakeDirectory(users=[target])
    job = run(tmp_path, directory, [row(action="UPDATE", ad_existing={"distinguished_name": target.dn})])
    assert job.rows[0]["status"] == "UPDATED"
    assert directory.updated == [target.dn]


def test_update_refused_when_the_new_address_belongs_to_someone_else(tmp_path) -> None:
    target = account("Pat Jones", sam="pjones", mail="pjones@mvsu.edu", student_id="900000001")
    other = account("Pat Jones B", sam="pat.jones", mail="pat.jones@mvsu.edu", student_id="555")
    directory = FakeDirectory(users=[target, other])
    job = run(tmp_path, directory, [row(action="UPDATE", ad_existing={"distinguished_name": target.dn})])
    assert job.rows[0]["status"] == "FAILED"
    assert directory.updated == []


# ---------- MIGRATE ----------


def test_a_forged_pilot_migration_flag_does_not_make_a_migration(tmp_path) -> None:
    # Pilot off for this run: the row's own PILOT_MIGRATION flag is not asked.
    target = account("Pat Jones", sam="pjones", mail="pjones@mvsu.edu", student_id="900000001")
    directory = FakeDirectory(users=[target])
    forged = row(
        action="MIGRATE",
        flags=["PILOT_MIGRATION"],
        mail="pjones1@students.mvsu.edu",
        user_principal_name="pjones1@students.mvsu.edu",
        sam_account_name="pjones1",
        ad_existing={"distinguished_name": target.dn},
    )
    job = run(tmp_path, directory, [forged])
    assert job.rows[0]["status"] == "FAILED"
    assert "pilot" in job.rows[0]["messages"][-1]


def test_migrate_is_refused_on_a_staff_account(tmp_path) -> None:
    staff = account("Pat Jones", sam="pjones", mail="pjones@mvsu.edu", student_id="900000001", ext1="Staff")
    directory = FakeDirectory(users=[staff])
    migrate = row(
        action="MIGRATE",
        mail="pjones1@students.mvsu.edu",
        user_principal_name="pjones1@students.mvsu.edu",
        sam_account_name="pjones1",
        ad_existing={"distinguished_name": staff.dn},
    )
    job = run(tmp_path, directory, [migrate], student_identity_pilot=True)
    assert job.rows[0]["status"] == "FAILED"
    assert "not a legacy" in job.rows[0]["messages"][-1]


# ---------- a failing check is one row, not the batch ----------


def test_an_ldap_failure_in_the_gate_fails_one_row_and_the_job_is_saved(tmp_path) -> None:
    directory = FakeDirectory(fail_lookup_for="900000001")
    rows = [row(), row(line_number=3, student_id="900000002", sam_account_name="sam.two", mail="sam.two@mvsu.edu", user_principal_name="sam.two@mvsu.edu")]
    job = run(tmp_path, directory, rows)
    assert [r["status"] for r in job.rows] == ["FAILED", "CREATED"]
    assert "could not check" in job.rows[0]["messages"][-1]
    assert AuditLogger(tmp_path / "audit").load_job_meta(job.job_id) is not None


def test_an_unknown_action_fails_one_row(tmp_path) -> None:
    directory = FakeDirectory()
    rows = [row(action="NUKE"), row(line_number=3, student_id="900000002", sam_account_name="sam.two", mail="sam.two@mvsu.edu", user_principal_name="sam.two@mvsu.edu")]
    job = run(tmp_path, directory, rows)
    assert [r["status"] for r in job.rows] == ["FAILED", "CREATED"]


# ---------- the planner: collisions within a batch, and aliases ----------


def source(line: int, student_id: str, first: str, last: str, email: str = "") -> SourceRow:
    return SourceRow(
        source_file="students.csv",
        line_number=line,
        term="202610",
        student_id=student_id,
        fname=first,
        lname=last,
        ucid="",
        school_email=email,
    )


def preview(tmp_path, directory, rows, **kwargs):
    planned, _ = service(tmp_path, directory).preview_rows(
        rows, suffix_strategy=SuffixStrategy.NUMERIC, **kwargs
    )
    return planned


def test_two_john_smiths_in_one_file_do_not_both_plan_one_address(tmp_path) -> None:
    planned = preview(tmp_path, FakeDirectory(), [source(2, "1001", "John", "Smith"), source(3, "1002", "John", "Smith")])
    assert planned[0]["action"] == "CREATE"
    assert planned[1]["action"] == "SKIP"
    assert planned[1]["status"] == "NEEDS_REVIEW"
    assert "DUPLICATE_IN_BATCH" in planned[1]["flags"]


def test_a_username_clash_within_the_batch_is_suffixed(tmp_path) -> None:
    # Different people whose usernames truncate to the same 17 characters.
    planned = preview(
        tmp_path,
        FakeDirectory(),
        [source(2, "1001", "Alexandrina", "Montgomery"), source(3, "1002", "Alexandrina", "Montgomeryson")],
    )
    sams = [p["sam_account_name"] for p in planned]
    assert len(set(sams)) == 2, sams
    assert planned[1]["action"] == "CREATE"
    assert "SAM_SUFFIXED" in planned[1]["flags"]


def test_an_address_held_as_an_alias_goes_to_review(tmp_path) -> None:
    holder = f"CN=John Smith-Jones,{STUDENT_OU}"
    planned = preview(tmp_path, FakeDirectory(aliases={"john.smith@mvsu.edu": [holder]}), [source(2, "1001", "John", "Smith")])
    assert planned[0]["action"] == "SKIP"
    assert planned[0]["status"] == "NEEDS_REVIEW"
    assert "MAIL_ALIAS_IN_AD" in planned[0]["flags"]


def test_two_pilot_students_with_one_name_get_different_numbers(tmp_path) -> None:
    planned = preview(
        tmp_path,
        FakeDirectory(),
        [source(2, "1001", "John", "Smith"), source(3, "1002", "John", "Smith")],
        student_identity_pilot=True,
    )
    mails = [p["mail"] for p in planned]
    assert len(set(mails)) == 2, mails
    assert all(m.endswith("@students.mvsu.edu") for m in mails)
    assert [p["action"] for p in planned] == ["CREATE", "CREATE"]


def test_the_pilot_allocator_skips_an_address_held_as_an_alias(tmp_path) -> None:
    holder = f"CN=Someone,{STUDENT_OU}"
    planned = preview(
        tmp_path,
        FakeDirectory(aliases={"jsmith1@students.mvsu.edu": [holder]}),
        [source(2, "1001", "John", "Smith")],
        student_identity_pilot=True,
    )
    assert planned[0]["mail"] == "jsmith2@students.mvsu.edu"


def test_a_preview_then_run_of_the_whole_batch_creates_each_person_once(tmp_path) -> None:
    directory = FakeDirectory()
    planned = preview(tmp_path, directory, [source(2, "1001", "John", "Smith"), source(3, "1002", "Jane", "Doe")])
    from app.services.import_service import dicts_to_planned_users

    job = run(tmp_path, directory, dicts_to_planned_users(planned))
    assert [r["status"] for r in job.rows] == ["CREATED", "CREATED"]
    rerun = run(tmp_path, directory, dicts_to_planned_users(planned))
    assert [r["status"] for r in rerun.rows] == ["FAILED", "FAILED"], "a re-run of a stale preview must not duplicate"
