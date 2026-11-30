from __future__ import annotations

from dataclasses import dataclass

from app.ad.client import ADUserSummary
from app.transform.source_parser import SourceRow
from app.transform.reconcile import plan_user_reconcile
from app.transform.planner import SuffixStrategy
from app.transform.student_pilot import StudentPilotConfig


@dataclass
class FakeADClient:
    sams: set[str]
    mails: set[str]
    by_id: dict[str, ADUserSummary]

    def find_users_by_student_id(self, student_id: str) -> list[ADUserSummary]:
        found = self.by_id.get(student_id.strip().upper())
        return [found] if found else []

    def find_user_by_student_id(self, student_id: str) -> ADUserSummary | None:
        matches = self.find_users_by_student_id(student_id)
        return matches[0] if matches else None

    def find_user_by_sam(self, sam_account_name: str) -> ADUserSummary | None:
        if sam_account_name in self.sams:
            return ADUserSummary(
                dn="CN=x",
                sam_account_name=sam_account_name,
                user_principal_name=f"{sam_account_name}@students.mvsu.edu",
                mail=f"{sam_account_name}@students.mvsu.edu",
                extension_attribute3="",
            )
        return None

    def find_users_by_mail(self, mail: str) -> list[ADUserSummary]:
        found = self.find_user_by_mail(mail)
        return [found] if found else []

    def find_address_holders(self, address):
        return [u.dn for u in self.find_users_by_mail(address)]

    def find_user_by_mail(self, mail: str) -> ADUserSummary | None:
        if mail.lower() in {item.lower() for item in self.mails}:
            return ADUserSummary(
                dn="CN=x",
                sam_account_name="taken",
                user_principal_name=mail,
                mail=mail,
                extension_attribute3="",
            )
        return None

    def find_free_pilot_identity(
        self,
        first_name: str,
        last_name: str,
        *,
        domain: str,
        number_start: int,
        max_length: int,
        reserved: dict[str, str] | None = None,
        owner_id: str = "",
    ) -> tuple[str, str, int]:
        from app.transform.names import build_pilot_student_email, build_pilot_student_local

        reserved = reserved or {}
        for number in range(max(1, number_start), 100):
            local = build_pilot_student_local(first_name, last_name, number, max_length=max_length)
            email = build_pilot_student_email(first_name, last_name, number, domain, max_length=max_length)
            holder = reserved.get(local.casefold())
            if holder is not None and holder != owner_id.strip().upper():
                continue
            if local in self.sams or email.lower() in {m.lower() for m in self.mails}:
                continue
            return local, email, number
        raise ValueError("no identity")


def _row(**kwargs: str) -> SourceRow:
    defaults = {
        "source_file": "paste",
        "line_number": 1,
        "term": "",
        "student_id": "V00191090",
        "fname": "Tyler",
        "lname": "Crowell",
        "ucid": "",
        "school_email": "",
    }
    defaults.update(kwargs)
    return SourceRow(**defaults)


def test_pilot_plan_allocates_students_domain() -> None:
    client = FakeADClient(sams=set(), mails=set(), by_id={})
    pilot = StudentPilotConfig(domain="students.mvsu.edu", number_start=1)
    planned = plan_user_reconcile(
        _row(),
        client,
        user_type="student",
        domain="mvsu.edu",
        target_ou="OU=test",
        usage_location="US",
        extension_attribute1="Student",
        sam_max_length=20,
        suffix_reserve=3,
        suffix_strategy=SuffixStrategy.NUMERIC,
        ms_np_allow_dialin=True,
        student_identity_pilot=True,
        pilot_config=pilot,
        legacy_domain="mvsu.edu",
    )
    assert "STUDENT_IDENTITY_PILOT" in planned.flags
    assert planned.mail.endswith("@students.mvsu.edu")
    assert planned.sam_account_name == planned.mail.split("@")[0]


def test_pilot_dual_role_allows_create() -> None:
    staff = ADUserSummary(
        dn="CN=Staff,OU=MVSU Employees,DC=mvsu,DC=edu",
        sam_account_name="tcrowell",
        user_principal_name="tcrowell@mvsu.edu",
        mail="tcrowell@mvsu.edu",
        extension_attribute3="V00191090",
        extension_attribute2="Staff",
    )
    client = FakeADClient(sams=set(), mails=set(), by_id={"V00191090": staff})
    pilot = StudentPilotConfig(domain="students.mvsu.edu")
    planned = plan_user_reconcile(
        _row(),
        client,
        user_type="student",
        domain="mvsu.edu",
        target_ou="OU=test",
        usage_location="US",
        extension_attribute1="Student",
        sam_max_length=20,
        suffix_reserve=3,
        suffix_strategy=SuffixStrategy.NUMERIC,
        ms_np_allow_dialin=True,
        student_identity_pilot=True,
        pilot_config=pilot,
        legacy_domain="mvsu.edu",
    )
    assert "DUAL_ROLE_ID" in planned.flags
    assert planned.action == "CREATE"


def test_pilot_migrates_legacy_student_same_id() -> None:
    student = ADUserSummary(
        dn="CN=Student,OU=MVSU Students,DC=mvsu,DC=edu",
        sam_account_name="tyler.crowell",
        user_principal_name="tyler.crowell@mvsu.edu",
        mail="tyler.crowell@mvsu.edu",
        extension_attribute3="V00191090",
        extension_attribute1="Student",
    )
    client = FakeADClient(sams=set(), mails=set(), by_id={"V00191090": student})
    pilot = StudentPilotConfig(domain="students.mvsu.edu")
    planned = plan_user_reconcile(
        _row(),
        client,
        user_type="student",
        domain="mvsu.edu",
        target_ou="OU=test",
        usage_location="US",
        extension_attribute1="Student",
        sam_max_length=20,
        suffix_reserve=3,
        suffix_strategy=SuffixStrategy.NUMERIC,
        ms_np_allow_dialin=True,
        student_identity_pilot=True,
        pilot_config=pilot,
        legacy_domain="mvsu.edu",
    )
    assert "PILOT_MIGRATION" in planned.flags
    # Suggested, never defaulted: the operator opts each migration in.
    assert planned.suggested_action == "MIGRATE"
    assert planned.action == "SKIP"
    assert planned.status.value == "NEEDS_REVIEW"
    assert planned.mail.endswith("@students.mvsu.edu")
    assert planned.ad_existing is not None
