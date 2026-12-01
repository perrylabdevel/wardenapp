"""A pilot migration must not cost a student their M365 license.

The migration rewrites UPN, mail, sAMAccountName and proxy addresses. A license
assigned directly, or by a static group, or by a dynamic group whose rule reads
none of those, survives. One from a dynamic group whose rule reads one of them
(`user.userPrincipalName -endsWith "@mvsu.edu"`) is silently removed once AD
Connect syncs the rename. The migration reads which case each student is and
holds back the third — and Verify checks afterwards against the snapshot.
"""

from __future__ import annotations

import pytest

from app.audit.logger import AuditLogger
from app.services.student_pilot_migration_service import StudentPilotMigrationService
from app.transform.pilot_license_guard import (
    assess_licenses,
    compare_licenses,
    pilot_domain_problem,
    rule_attributes,
)
from tests.pilot_graph_fakes import FakePilotGraph, attach
from tests.test_pilot_migration_batch import JOHN_A, JOHN_B, FakeAD, _config, _user

SKUS = {"a1": "STANDARDWOFFPACK_STUDENT", "a3": "M365EDU_A3_STUUSEBNFT"}


def _group(gid, rule="", *, dynamic=True, name=None):
    return {
        "id": gid,
        "displayName": name or gid,
        "groupTypes": ["DynamicMembership"] if dynamic else [],
        "membershipRule": rule,
    }


def _state(sku, group=None, state="Active"):
    return {"skuId": sku, "assignedByGroup": group, "state": state}


# ---------- the pure rules ----------


def test_rule_attributes_reads_every_user_property() -> None:
    rule = '(user.extensionAttribute1 -eq "Student") -and (user.userPrincipalName -endsWith "@mvsu.edu")'
    assert rule_attributes(rule) == {"extensionattribute1", "userprincipalname"}


@pytest.mark.parametrize(
    "states, groups, at_risk",
    [
        ([_state("a1")], {}, 0),  # direct
        ([_state("a1", "g1")], {"g1": _group("g1", dynamic=False)}, 0),  # static group
        ([_state("a1", "g1")], {"g1": _group("g1", '(user.extensionAttribute1 -eq "Student")')}, 0),
        ([_state("a1", "g1")], {"g1": _group("g1", '(user.userPrincipalName -endsWith "@mvsu.edu")')}, 1),
        ([_state("a1", "g1")], {"g1": _group("g1", '(user.mail -contains "mvsu.edu")')}, 1),
        ([_state("a1", "g1")], {"g1": _group("g1", '(user.proxyAddresses -any (_ -contains "mvsu"))')}, 1),
        ([_state("a1", "g1")], {"g1": _group("g1", '(user.onPremisesSamAccountName -ne null)')}, 1),
        ([_state("a1", "gone")], {}, 1),  # a group that cannot be read is not "safe"
        ([_state("a1", "g1", state="Error")], {"g1": _group("g1", "(user.mail -ne null)")}, 0),
    ],
)
def test_which_licenses_a_rename_would_drop(states, groups, at_risk) -> None:
    result = assess_licenses(states, groups, SKUS)
    assert len(result["at_risk"]) == at_risk


def test_the_snapshot_names_the_sku_and_its_source() -> None:
    result = assess_licenses(
        [_state("a1"), _state("a3", "g1")],
        {"g1": _group("g1", '(user.extensionAttribute4 -eq "A3")', name="A3 students")},
        SKUS,
    )
    assert [(item["sku"], item["source"]) for item in result["licenses"]] == [
        ("STANDARDWOFFPACK_STUDENT", "direct"),
        ("M365EDU_A3_STUUSEBNFT", "group A3 students"),
    ]
    assert compare_licenses(result["licenses"], {"a1"}) == [result["licenses"][1]]


@pytest.mark.parametrize(
    "domain, problem",
    [
        (None, "not a domain in this Microsoft 365 tenant"),
        ({"isVerified": False}, "not verified"),
        ({"isVerified": True, "supportedServices": ["OfficeCommunicationsOnline"]}, "not set up for Email"),
        ({"isVerified": True, "supportedServices": ["Email"]}, ""),
    ],
)
def test_the_pilot_domain_must_be_verified_for_sign_in_and_mail(domain, problem) -> None:
    found = pilot_domain_problem(domain, "students.mvsu.edu")
    assert (problem in found) if problem else found == ""


# ---------- the migration uses them ----------


def _migrator(tmp_path, ad, graph, config=None):
    service = StudentPilotMigrationService.__new__(StudentPilotMigrationService)
    service.config = config or _config()
    service.audit = AuditLogger(tmp_path / "audit")
    service.reload_config = lambda: None
    service._ad_client = lambda: ad
    attach(service, graph)
    return service


def _two_johns():
    return FakeAD([_user(JOHN_A, "john.smith", "V001"), _user(JOHN_B, "john.smith2", "V002")])


def test_a_student_whose_license_would_drop_is_held_back_and_the_rest_move(tmp_path) -> None:
    risky = _group("g-upn", '(user.userPrincipalName -endsWith "@mvsu.edu")', name="A1 by domain")
    graph = FakePilotGraph(
        groups=[risky],
        licenses={"john.smith@mvsu.edu": [_state("a1-sku", "g-upn")]},
    )
    ad = _two_johns()
    job = _migrator(tmp_path, ad, graph).migrate_batch([JOHN_A, JOHN_B], dry_run=False)

    held, moved = job.rows
    assert held["status"] == "LICENSE_AT_RISK"
    assert "A1 by domain" in held["details"] and "user.userprincipalname" in held["details"]
    assert moved["status"] == "MIGRATED"
    assert [dn for dn, _ in ad.writes] == [JOHN_B], "a held-back student was written anyway"


def test_licenses_that_cannot_be_read_hold_the_student_back(tmp_path) -> None:
    graph = FakePilotGraph(license_error=RuntimeError("Graph 503"))
    ad = _two_johns()
    job = _migrator(tmp_path, ad, graph).migrate_batch([JOHN_A], dry_run=False)
    assert job.rows[0]["status"] == "LICENSE_AT_RISK"
    assert "could not read" in job.rows[0]["details"]
    assert ad.writes == []


def test_the_license_snapshot_is_recorded_for_verify(tmp_path) -> None:
    ad = _two_johns()
    job = _migrator(tmp_path, ad, FakePilotGraph()).migrate_batch([JOHN_A], dry_run=True)
    row = job.rows[0]
    assert row["status"] == "DRY_MIGRATE"
    assert row["licenses_before"] == [{"sku_id": "a1-sku", "sku": "STANDARDWOFFPACK_STUDENT", "source": "direct"}]
    assert "licenses kept: STANDARDWOFFPACK_STUDENT (direct)" in row["details"]


def test_an_unverified_pilot_domain_refuses_a_live_run_and_writes_nothing(tmp_path) -> None:
    ad = _two_johns()
    graph = FakePilotGraph(domain={"isVerified": False})
    with pytest.raises(ValueError, match="not verified"):
        _migrator(tmp_path, ad, graph).migrate_batch([JOHN_A, JOHN_B], dry_run=False)
    assert ad.writes == []


def test_an_unverified_pilot_domain_still_allows_a_rehearsal_and_says_why(tmp_path) -> None:
    ad = _two_johns()
    graph = FakePilotGraph(domain={})
    job = _migrator(tmp_path, ad, graph).migrate_batch([JOHN_A], dry_run=True)
    assert job.rows[0]["status"] == "DRY_MIGRATE"
    assert job.issues[0]["code"] == "PILOT_DOMAIN_NOT_READY"


def test_without_graph_the_migration_is_refused(tmp_path) -> None:
    service = _migrator(tmp_path, _two_johns(), FakePilotGraph())
    service._graph_client = lambda required=True: None
    with pytest.raises(ValueError, match="Graph is not configured"):
        service.migrate_batch([JOHN_A], dry_run=True)


def test_the_identity_and_the_proxies_are_one_write(tmp_path) -> None:
    ad = _two_johns()
    _migrator(tmp_path, ad, FakePilotGraph()).migrate_batch([JOHN_A], dry_run=False)
    [(dn, changes)] = ad.writes
    assert set(changes) == {"userPrincipalName", "mail", "sAMAccountName", "proxyAddresses"}
    assert "smtp:john.smith@mvsu.edu" in changes["proxyAddresses"]


def test_an_address_held_as_someone_elses_alias_is_not_handed_out(tmp_path) -> None:
    ad = _two_johns()
    real_holders = ad.find_address_holders
    ad.find_address_holders = lambda address: (
        ["CN=Someone Renamed,OU=x,DC=mvsu,DC=edu"] if address == "jsmith1@students.mvsu.edu" else real_holders(address)
    )
    job = _migrator(tmp_path, ad, FakePilotGraph()).migrate_batch([JOHN_A], dry_run=True)
    assert job.rows[0]["mail"] == "jsmith2@students.mvsu.edu"


# ---------- Verify ----------


def _migrated_job(tmp_path, graph):
    ad = _two_johns()
    service = _migrator(tmp_path, ad, graph)
    job = service.migrate_batch([JOHN_A, JOHN_B], dry_run=False)
    return service, job


def test_verify_reports_synced_and_licensed(tmp_path) -> None:
    graph = FakePilotGraph()
    service, job = _migrated_job(tmp_path, graph)
    for row in job.rows:
        graph.cloud_upns[row["cloud_id"]] = row["user_principal_name"]
    verified = service.verify_job(job.job_id)
    assert [r["verify_status"] for r in verified.rows] == ["VERIFIED", "VERIFIED"]
    assert verified.summary["VERIFY_VERIFIED"] == 2


def test_verify_says_not_synced_until_entra_shows_the_new_sign_in(tmp_path) -> None:
    graph = FakePilotGraph()
    service, job = _migrated_job(tmp_path, graph)
    verified = service.verify_job(job.job_id)  # cloud_upns untouched: Entra still shows the old UPN
    assert {r["verify_status"] for r in verified.rows} == {"NOT_SYNCED_YET"}


def test_verify_names_a_license_that_did_not_survive(tmp_path) -> None:
    graph = FakePilotGraph()
    service, job = _migrated_job(tmp_path, graph)
    for row in job.rows:
        graph.cloud_upns[row["cloud_id"]] = row["user_principal_name"]
    first_upn = job.rows[0]["previous_mail"].lower()
    graph.licenses[first_upn] = []  # the licence is gone after the rename
    verified = service.verify_job(job.job_id)
    assert verified.rows[0]["verify_status"] == "LICENSE_MISSING"
    assert "STANDARDWOFFPACK_STUDENT" in verified.rows[0]["verify_details"]
    assert verified.rows[1]["verify_status"] == "VERIFIED"


def test_verify_refuses_a_dry_run_job(tmp_path) -> None:
    ad = _two_johns()
    service = _migrator(tmp_path, ad, FakePilotGraph())
    job = service.migrate_batch([JOHN_A], dry_run=True)
    with pytest.raises(ValueError, match="live pilot migration"):
        service.verify_job(job.job_id)


# ---------- the rehearsal answers the licence question before any notice ----------


def test_a_student_never_notified_still_has_their_licenses_checked(tmp_path) -> None:
    ad = _two_johns()
    job = _migrator(tmp_path, ad, FakePilotGraph()).migrate_batch([JOHN_A], dry_run=True, require_notice=True)
    row = job.rows[0]
    assert row["status"] == "NOT_NOTIFIED"
    assert row["license_summary"] == "STANDARDWOFFPACK_STUDENT (direct)"
    assert "kept by the migration" in row["details"]


def test_a_licence_at_risk_is_reported_ahead_of_a_missing_notice(tmp_path) -> None:
    risky = _group("g-upn", '(user.userPrincipalName -endsWith "@mvsu.edu")')
    graph = FakePilotGraph(groups=[risky], licenses={"john.smith@mvsu.edu": [_state("a1-sku", "g-upn")]})
    job = _migrator(tmp_path, _two_johns(), graph).migrate_batch([JOHN_A], dry_run=True, require_notice=True)
    assert job.rows[0]["status"] == "LICENSE_AT_RISK"


# ---------- an empty display name is filled, never changed ----------


def _nameless_john():
    user = _user(JOHN_A, "john.smith", "V001")
    user["display_name"] = ""
    return FakeAD([user])


def test_an_empty_display_name_is_filled_with_first_last(tmp_path) -> None:
    ad = _nameless_john()
    service = _migrator(tmp_path, ad, FakePilotGraph())
    rehearsal = service.migrate_batch([JOHN_A], dry_run=True)
    assert "would set the empty display name to 'John Smith'" in rehearsal.rows[0]["details"]
    assert ad.writes == []

    job = service.migrate_batch([JOHN_A], dry_run=False)
    [(_dn, changes)] = ad.writes
    assert changes["displayName"] == "John Smith"
    assert job.rows[0]["display_name"] == "John Smith"
    assert "display name set to 'John Smith' (was empty)" in job.rows[0]["details"]


def test_an_existing_display_name_is_not_written(tmp_path) -> None:
    ad = _two_johns()
    _migrator(tmp_path, ad, FakePilotGraph()).migrate_batch([JOHN_A], dry_run=False)
    [(_dn, changes)] = ad.writes
    assert "displayName" not in changes


# ---------- the CSV carries what the report shows ----------


def test_the_results_csv_has_the_migration_columns(tmp_path) -> None:
    import csv

    ad = _two_johns()
    service = _migrator(tmp_path, ad, FakePilotGraph())
    job = service.migrate_batch([JOHN_A], dry_run=True, require_notice=True)
    path = tmp_path / "audit" / f"{job.job_id}-results.csv"
    with path.open(encoding="utf-8-sig") as handle:
        [record] = list(csv.DictReader(handle))
    assert record["previous_mail"] == "john.smith@mvsu.edu"
    assert record["mail"] == "jsmith1@students.mvsu.edu"
    assert record["license_summary"] == "STANDARDWOFFPACK_STUDENT (direct)"
    assert record["status"] == "NOT_NOTIFIED"
    assert "notice" in record["details"]
