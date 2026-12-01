"""Directory "migrate selected" and the advance address notice.

The property worth protecting: the address a sent notice names is the address
the migration assigns — or the migration refuses that student with CONFLICT.
Never a quiet third answer.
"""

from __future__ import annotations

import pytest

from app.audit.logger import AuditLogger
from app.audit.pilot_reservations import PilotReservationStore
from app.notifications.sender import SendResult
from app.security.permissions import DESTRUCTIVE_ROUTES, NOTIFICATION_SEND, ROUTE_PERMISSIONS, USER_UPDATE
from app.services.pilot_notice_service import PilotMigrationNoticeService
from app.services.student_pilot_migration_service import StudentPilotMigrationService
from tests.pilot_graph_fakes import attach

STUDENT_OU = "OU=process,OU=MVSU Students,DC=mvsu,DC=edu"
JOHN_A = f"CN=John Smith,{STUDENT_OU}"
JOHN_B = f"CN=John Smith2,{STUDENT_OU}"
STAFF = "CN=Jane Doe,OU=process,OU=MVSU Employees,DC=mvsu,DC=edu"


def _user(dn, sam, ext3, *, given="John", surname="Smith", ext1="Student"):
    mail = f"{sam}@mvsu.edu"
    return {
        "distinguished_name": dn,
        "given_name": given,
        "surname": surname,
        "display_name": f"{given} {surname}",
        "sam_account_name": sam,
        "mail": mail,
        "user_principal_name": mail,
        "extension_attribute1": ext1,
        "extension_attribute3": ext3,
        "ou": dn.split(",", 1)[1],
        "proxy_addresses": [f"SMTP:{mail}"],
    }


def _config(**pilot):
    notice = pilot.pop("notice", {"enabled": True})
    return {
        "domains": {"student": "mvsu.edu", "staff": "mvsu.edu"},
        "ous": {"student": STUDENT_OU},
        "sam_account": {"max_length": 20},
        "student_identity_pilot": {
            "domain": "students.mvsu.edu",
            "number_start": 1,
            "allowlist_ids": [],
            **pilot,
        },
        "student_sso_documents": {"enabled": False},
        "notifications": {
            "account_created": {"from_address": "helpdesk@mvsu.edu"},
            "pilot_migration_notice": notice,
        },
    }


class Hit:
    def __init__(self, dn):
        self.dn = dn


class FakeAD:
    def __init__(self, users):
        self.users = {u["distinguished_name"]: dict(u) for u in users}
        self.writes: list[tuple[str, dict]] = []
        self.proxies: dict[str, list[str]] = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def get_user_detail(self, dn):
        if dn not in self.users:
            raise ValueError(f"User not found: {dn}")
        return dict(self.users[dn])

    def find_user_by_sam(self, sam):
        for dn, user in self.users.items():
            if user["sam_account_name"].lower() == sam.lower():
                return Hit(dn)
        return None

    def find_user_by_mail(self, mail):
        for dn, user in self.users.items():
            if user["mail"].lower() == mail.lower():
                return Hit(dn)
        return None

    def find_address_holders(self, address):
        return [
            dn
            for dn, user in self.users.items()
            if address.lower() in {user["mail"].lower(), user["user_principal_name"].lower()}
        ]

    def update_user_attributes(self, dn, changes):
        self.writes.append((dn, changes))
        self.users[dn]["sam_account_name"] = changes["sAMAccountName"]
        self.users[dn]["mail"] = changes["mail"]
        self.users[dn]["user_principal_name"] = changes["userPrincipalName"]
        if "proxyAddresses" in changes:
            # One modify now carries the proxies too.
            self.proxies[dn] = list(changes["proxyAddresses"])

    def set_proxy_addresses(self, dn, proxies):
        self.proxies[dn] = proxies


class Recorder:
    def __init__(self, result=None):
        self.sent = []
        self.result = result or SendResult(sent=True)

    def send(self, message):
        self.sent.append(message)
        return self.result


def _wire(service, tmp_path, ad, config):
    service.config = config
    service.audit = AuditLogger(tmp_path / "audit")
    service.reload_config = lambda: None
    service._ad_client = lambda: ad
    attach(service)
    return service


def _migrator(tmp_path, ad, config=None):
    service = StudentPilotMigrationService.__new__(StudentPilotMigrationService)
    return _wire(service, tmp_path, ad, config or _config())


def _notifier(tmp_path, ad, config=None, sender=None):
    service = PilotMigrationNoticeService(sender=sender or Recorder())
    return _wire(service, tmp_path, ad, config or _config())


def _two_johns():
    return FakeAD([_user(JOHN_A, "john.smith", "V001"), _user(JOHN_B, "john.smith2", "V002")])


def _store(tmp_path):
    return PilotReservationStore(tmp_path / "audit")


# ------------------------------------------------------------------ batch migrate


def test_batch_dry_run_gives_two_johns_different_addresses_and_writes_nothing(tmp_path):
    ad = _two_johns()
    job = _migrator(tmp_path, ad).migrate_batch([JOHN_A, JOHN_B], dry_run=True)
    assert job.run_type == "user_pilot_migration"
    assert [r["status"] for r in job.rows] == ["DRY_MIGRATE", "DRY_MIGRATE"]
    assert [r["mail"] for r in job.rows] == ["jsmith1@students.mvsu.edu", "jsmith2@students.mvsu.edu"]
    assert job.rows[0]["previous_mail"] == "john.smith@mvsu.edu"
    assert ad.writes == []


def test_batch_live_writes_each_account_and_keeps_the_old_address(tmp_path):
    ad = _two_johns()
    job = _migrator(tmp_path, ad).migrate_batch([JOHN_A, JOHN_B], dry_run=False, require_notice=False)
    assert [r["status"] for r in job.rows] == ["MIGRATED", "MIGRATED"]
    assert ad.users[JOHN_A]["user_principal_name"] == "jsmith1@students.mvsu.edu"
    assert ad.users[JOHN_B]["sam_account_name"] == "jsmith2"
    assert "smtp:john.smith@mvsu.edu" in ad.proxies[JOHN_A]


def test_an_ineligible_account_is_a_row_not_the_end_of_the_batch(tmp_path):
    ad = FakeAD([_user(STAFF, "jane.doe", "E1", given="Jane", surname="Doe", ext1="Staff"),
                 _user(JOHN_A, "john.smith", "V001")])
    job = _migrator(tmp_path, ad).migrate_batch(["CN=Missing,DC=mvsu,DC=edu", STAFF, JOHN_A], dry_run=True)
    assert [r["status"] for r in job.rows] == ["FAILED", "NOT_ELIGIBLE", "DRY_MIGRATE"]


def test_require_notice_skips_students_never_told(tmp_path):
    ad = _two_johns()
    job = _migrator(tmp_path, ad).migrate_batch([JOHN_A], dry_run=False, require_notice=True)
    assert job.rows[0]["status"] == "NOT_NOTIFIED"
    assert ad.writes == []


def test_the_batch_cap_refuses_an_oversized_selection(tmp_path):
    ad = _two_johns()
    service = _migrator(tmp_path, ad, _config(migration_bulk_max=1))
    with pytest.raises(ValueError, match="migration_bulk_max"):
        service.migrate_batch([JOHN_A, JOHN_B], dry_run=True)


def test_allowlist_only_off_lets_the_whole_student_body_move(tmp_path):
    ad = _two_johns()
    blocked = _migrator(tmp_path, ad, _config(allowlist_ids=["V999"])).migrate_batch([JOHN_A], dry_run=True)
    assert blocked.rows[0]["status"] == "NOT_ELIGIBLE"
    opened = _migrator(tmp_path, ad, _config(allowlist_ids=["V999"], allowlist_only=False)).migrate_batch(
        [JOHN_A], dry_run=True
    )
    assert opened.rows[0]["status"] == "DRY_MIGRATE"


# ------------------------------------------------------------------ notice


def test_notice_dry_run_names_the_address_but_sends_and_reserves_nothing(tmp_path):
    sender = Recorder()
    job = _notifier(tmp_path, _two_johns(), sender=sender).send([JOHN_A, JOHN_B], dry_run=True)
    assert job.run_type == "pilot_migration_notice"
    assert [r["status"] for r in job.rows] == ["DRY_SEND", "DRY_SEND"]
    assert [r["new_mail"] for r in job.rows] == ["jsmith1@students.mvsu.edu", "jsmith2@students.mvsu.edu"]
    assert sender.sent == []
    assert _store(tmp_path).load() == {}


def test_a_live_notice_is_refused_while_switched_off(tmp_path):
    service = _notifier(tmp_path, _two_johns(), _config(notice={"enabled": False}))
    with pytest.raises(ValueError, match="pilot_migration_notice.enabled"):
        service.send([JOHN_A], dry_run=False)
    # ...and the dry run still works, which is how a batch is checked first.
    assert service.send([JOHN_A], dry_run=True).rows[0]["status"] == "DRY_SEND"


def test_a_live_notice_goes_to_the_current_mailbox_and_reserves_the_address(tmp_path):
    sender = Recorder()
    job = _notifier(tmp_path, _two_johns(), sender=sender).send(
        [JOHN_A], effective_date="Monday, January 4", dry_run=False
    )
    assert job.rows[0]["status"] == "SENT"
    message = sender.sent[0]
    assert message.to_address == "john.smith@mvsu.edu"
    assert "jsmith1@<wbr>students.mvsu.edu" in message.body_html
    assert "jsmith1@students.mvsu.edu" in message.body_text
    assert "On Monday, January 4" in message.body_text
    held = _store(tmp_path).for_account(JOHN_A, "V001")
    assert held["local"] == "jsmith1" and held["notice_job_id"] == job.job_id


def test_a_failed_send_reserves_nothing(tmp_path):
    sender = Recorder(SendResult(sent=False, detail="550"))
    job = _notifier(tmp_path, _two_johns(), sender=sender).send([JOHN_A], dry_run=False)
    assert job.rows[0]["status"] == "FAILED"
    assert _store(tmp_path).load() == {}


# ------------------------------------------------------------------ promise kept


def test_migration_assigns_the_promised_address_even_when_a_lower_number_frees_up(tmp_path):
    ad = FakeAD([_user(JOHN_A, "john.smith", "V001"), _user(JOHN_B, "john.smith2", "V002")])
    # John B is told jsmith2 because John A holds jsmith1's promise.
    _notifier(tmp_path, ad).send([JOHN_A, JOHN_B], dry_run=False)
    assert _store(tmp_path).for_account(JOHN_B, "V002")["local"] == "jsmith2"
    # Migrating John B alone must still give jsmith2, not the "first free" jsmith1.
    job = _migrator(tmp_path, ad).migrate_batch([JOHN_B], dry_run=False)
    assert job.rows[0]["status"] == "MIGRATED"
    assert job.rows[0]["noticed_in_job"]
    assert ad.users[JOHN_B]["mail"] == "jsmith2@students.mvsu.edu"
    # Released once used; John A's promise is untouched.
    assert _store(tmp_path).for_account(JOHN_B, "V002") is None
    assert _store(tmp_path).for_account(JOHN_A, "V001")["local"] == "jsmith1"


def test_a_promised_address_taken_since_is_a_conflict_not_a_new_address(tmp_path):
    ad = _two_johns()
    _notifier(tmp_path, ad).send([JOHN_A], dry_run=False)
    # Someone else ends up as jsmith1 outside Warden's allocation.
    ad.users["CN=Intruder,DC=mvsu,DC=edu"] = _user("CN=Intruder,DC=mvsu,DC=edu", "jsmith1", "X9")
    job = _migrator(tmp_path, ad).migrate_batch([JOHN_A], dry_run=False)
    assert job.rows[0]["status"] == "CONFLICT"
    assert ad.writes == []


def test_another_students_promise_is_never_allocated(tmp_path):
    ad = _two_johns()
    _notifier(tmp_path, ad).send([JOHN_B], dry_run=False)  # B is promised jsmith1
    job = _migrator(tmp_path, ad).migrate_batch([JOHN_A], dry_run=True)
    assert job.rows[0]["mail"] == "jsmith2@students.mvsu.edu"


def test_a_re_notice_repeats_the_same_address(tmp_path):
    ad = _two_johns()
    sender = Recorder()
    _notifier(tmp_path, ad, sender=sender).send([JOHN_B], dry_run=False)
    _notifier(tmp_path, ad, sender=sender).send([JOHN_A, JOHN_B], dry_run=False)
    assert "jsmith1@students.mvsu.edu" in sender.sent[0].body_text
    # B keeps jsmith1; A, now notified for the first time, gets jsmith2.
    assert "jsmith2@students.mvsu.edu" in sender.sent[1].body_text
    assert "jsmith1@students.mvsu.edu" in sender.sent[2].body_text


def test_an_import_skips_an_address_promised_to_someone_else():
    from tests.test_reconcile_pilot import FakeADClient
    from app.transform.reconcile import _resolve_pilot_identity
    from app.transform.source_parser import SourceRow

    client = FakeADClient(sams=set(), mails=set(), by_id={})
    row = SourceRow(source_file="x", line_number=1, term="", student_id="V777", fname="John",
                    lname="Smith", ucid="", school_email="")
    email, _, flags, _ = _resolve_pilot_identity(
        row, client, pilot_domain="students.mvsu.edu", number_start=1, sam_max_length=20,
        reserved_locals={"jsmith1": "V001"},
    )
    assert email == "jsmith2@students.mvsu.edu"
    own, _, flags, _ = _resolve_pilot_identity(
        row, client, pilot_domain="students.mvsu.edu", number_start=1, sam_max_length=20,
        reserved_locals={"jsmith1": "V777"},
    )
    assert own == "jsmith1@students.mvsu.edu" and "PILOT_ADDRESS_NOTIFIED" in flags


# ------------------------------------------------------------------ routes


def test_routes_are_classified_and_typed_confirmation_gated():
    batch = ("POST", "/api/ad/users/migrate-student-pilot/batch")
    notice = ("POST", "/api/notifications/pilot-migration-notice")
    assert ROUTE_PERMISSIONS[batch] == USER_UPDATE
    assert ROUTE_PERMISSIONS[notice] == NOTIFICATION_SEND
    assert DESTRUCTIVE_ROUTES[batch] == "MIGRATE"
    assert DESTRUCTIVE_ROUTES[notice] == "SEND"
