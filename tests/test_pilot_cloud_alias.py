"""A migrated student's onmicrosoft alias: the old one is kept, the new one is added.

Exchange Online makes a mailbox's `@mvsu.onmicrosoft.com` address from the
mailbox alias when the mailbox is created and never regenerates it on a rename.
After a pilot migration every student therefore carries the pre-migration one
(`Nora.Pruitt@mvsu.onmicrosoft.com`) and lacks one for the new name (`npruitt1@`).
The cloud check used to call the old one stale and the alias fix would have
removed it; now it is kept, and the only change offered is the addition — found
by Verify in Entra and applied from the migration report.
"""

from __future__ import annotations

import pytest

from app.transform.cloud_alias_scan import analyze_cloud_user_for_stale_alias
from app.transform.exo_script import plan_cloud_alias_fix
from app.transform.proxy import (
    diff_proxy_addresses,
    expected_proxy_addresses,
    is_pilot_legacy_cloud_alias,
    merge_proxy_addresses,
)
from tests.pilot_graph_fakes import FakePilotGraph
from tests.test_pilot_license_guard import JOHN_A, JOHN_B, _migrator, _two_johns

TENANT = "mvsu.onmicrosoft.com"
NEW = "npruitt1@students.mvsu.edu"
MIGRATED_CLOUD = [
    f"SMTP:{NEW}",
    "smtp:Nora.Pruitt@mvsu.edu",
    "smtp:Nora.Pruitt@mvsu.onmicrosoft.com",
]


def test_the_old_onmicrosoft_alias_is_kept_on_a_migrated_account() -> None:
    assert is_pilot_legacy_cloud_alias("smtp:Nora.Pruitt@mvsu.onmicrosoft.com", mail=NEW, upn=NEW)
    # Not for an account still on @mvsu.edu: there a mismatched alias is drift.
    assert not is_pilot_legacy_cloud_alias(
        "smtp:Nora.Pruitt@mvsu.onmicrosoft.com", mail="n.pruitt@mvsu.edu", upn="n.pruitt@mvsu.edu"
    )
    # Never the primary, never a non-cloud domain.
    assert not is_pilot_legacy_cloud_alias("smtp:Nora.Pruitt@mvsu.edu", mail=NEW, upn=NEW)


def test_the_cloud_check_reports_kept_and_only_the_new_alias_missing() -> None:
    expected = expected_proxy_addresses(NEW, NEW, onmicrosoft_domain=TENANT)
    entries = {e.address.lower(): e for e in diff_proxy_addresses(MIGRATED_CLOUD, expected, mail=NEW, upn=NEW).entries}
    assert entries["smtp:nora.pruitt@mvsu.onmicrosoft.com"].status == "kept"
    assert entries["smtp:npruitt1@mvsu.onmicrosoft.com"].status == "missing"
    assert not [e for e in entries.values() if e.status == "stale"]


def test_heal_keeps_the_old_onmicrosoft_alias() -> None:
    expected = expected_proxy_addresses(NEW, NEW, onmicrosoft_domain=TENANT)
    merged = [item.lower() for item in merge_proxy_addresses(MIGRATED_CLOUD, expected, mail=NEW, upn=NEW)]
    assert "smtp:nora.pruitt@mvsu.onmicrosoft.com" in merged


def test_the_alias_fix_on_a_migrated_account_only_adds() -> None:
    plan = plan_cloud_alias_fix(MIGRATED_CLOUD, mail=NEW, upn=NEW, onmicrosoft_domain=TENANT)
    assert plan.remove == []
    assert [a.lower() for a in plan.add] == ["smtp:npruitt1@mvsu.onmicrosoft.com"]


def test_the_alias_fix_still_removes_real_drift_on_an_unmigrated_account() -> None:
    mail = "nora.pruitt@mvsu.edu"
    plan = plan_cloud_alias_fix(
        [f"SMTP:{mail}", "smtp:nai.pruitt@mvsu.onmicrosoft.com"], mail=mail, upn=mail, onmicrosoft_domain=TENANT
    )
    assert plan.remove == ["smtp:nai.pruitt@mvsu.onmicrosoft.com"]


def test_the_tenant_scan_labels_an_add_only_finding() -> None:
    finding = analyze_cloud_user_for_stale_alias(
        {"id": "u1", "mail": NEW, "userPrincipalName": NEW, "proxyAddresses": MIGRATED_CLOUD},
        onmicrosoft_domain=TENANT,
    )
    assert finding["category"] == "MISSING_ONMICROSOFT"
    assert finding["plan"]["remove"] == []
    assert "add only" in finding["details"]


# ---------- Verify in Entra finds them; the report fixes them ----------


def _verified(tmp_path, proxies_for):
    graph = FakePilotGraph()
    service = _migrator(tmp_path, _two_johns(), graph)
    job = service.migrate_batch([JOHN_A, JOHN_B], dry_run=False)
    for row in job.rows:
        graph.cloud_upns[row["cloud_id"]] = row["user_principal_name"]
        graph.cloud_proxies[row["cloud_id"]] = proxies_for(row)
    return service, service.verify_job(job.job_id)


def _old_alias_only(row):
    return [
        f"SMTP:{row['user_principal_name']}",
        f"smtp:{row['previous_mail']}",
        f"smtp:{row['previous_mail'].split('@')[0]}@{TENANT}",
    ]


def test_verify_records_the_missing_alias_without_touching_the_verdict(tmp_path) -> None:
    _service, job = _verified(tmp_path, _old_alias_only)
    for row in job.rows:
        assert row["verify_status"] == "VERIFIED", "a missing alias is not a failed migration"
        assert row["alias_status"] == "MISSING"
        local = row["user_principal_name"].split("@")[0]
        assert row["alias_add"].lower() == f"{local}@{TENANT}"
    assert job.summary["ALIAS_MISSING"] == 2


def test_verify_reads_ok_once_the_new_alias_is_there(tmp_path) -> None:
    def both(row):
        local = row["user_principal_name"].split("@")[0]
        return [*_old_alias_only(row), f"smtp:{local}@{TENANT}"]

    _service, job = _verified(tmp_path, both)
    assert {row["alias_status"] for row in job.rows} == {"OK"}
    assert "ALIAS_MISSING" not in job.summary


def test_verify_leaves_an_unsynced_account_unchecked(tmp_path) -> None:
    graph = FakePilotGraph()
    service = _migrator(tmp_path, _two_johns(), graph)
    job = service.migrate_batch([JOHN_A], dry_run=False)
    graph.cloud_proxies[job.rows[0]["cloud_id"]] = ["SMTP:john.smith@mvsu.edu"]
    verified = service.verify_job(job.job_id)  # Entra still shows the old UPN
    assert verified.rows[0]["verify_status"] == "NOT_SYNCED_YET"
    assert "alias_status" not in verified.rows[0]


class FakeAliasService:
    """Stands in for CloudAliasService.remediate; records what it was asked to do."""

    calls: list[tuple[list[dict], bool]] = []
    answer = "FIXED"

    def __init__(self) -> None:
        self.cloud_cfg = {"batch_max": 1}

    def remediate(self, rows, *, dry_run):
        from app.audit.logger import ImportJob

        FakeAliasService.calls.append((rows, dry_run))
        job = ImportJob(job_id=f"{len(FakeAliasService.calls):032x}", created_at="", dry_run=dry_run,
                        source_files=[], target_ou="Exchange Online", run_type="cloud_alias_batch_fix")
        status = "DRY_CLOUD_FIX" if dry_run else FakeAliasService.answer
        job.rows = [{**row, "status": status} for row in rows]
        return job


@pytest.fixture
def alias_service(monkeypatch):
    FakeAliasService.calls = []
    FakeAliasService.answer = "FIXED"
    monkeypatch.setattr("app.services.cloud_alias_service.CloudAliasService", FakeAliasService)
    return FakeAliasService


def test_the_fix_is_add_only_and_built_from_verify_not_the_browser(tmp_path, alias_service) -> None:
    service, job = _verified(tmp_path, _old_alias_only)
    _job, result = service.fix_cloud_aliases(job.job_id, dry_run=True)
    assert result["requested"] == 2
    assert len(alias_service.calls) == 2, "batch_max chunks the run"
    for rows, dry_run in alias_service.calls:
        assert dry_run is True
        (row,) = rows
        assert row["plan"]["remove"] == []
        local = row["user_principal_name"].split("@")[0]
        assert [a.lower() for a in row["plan"]["add"]] == [f"smtp:{local}@{TENANT}"]
    reloaded = service.audit.load_job(job.job_id)
    assert {row["alias_status"] for row in reloaded.rows} == {"MISSING"}, "a dry run stamped the report"


def test_a_live_fix_stamps_added_on_the_migration_report(tmp_path, alias_service) -> None:
    service, job = _verified(tmp_path, _old_alias_only)
    service.fix_cloud_aliases(job.job_id, dry_run=False)
    reloaded = service.audit.load_job(job.job_id)
    assert {row["alias_status"] for row in reloaded.rows} == {"ADDED"}
    assert all(row["alias_fix_job_id"] for row in reloaded.rows)
    assert reloaded.summary["ALIAS_ADDED"] == 2 and "ALIAS_MISSING" not in reloaded.summary


def test_a_failed_add_stays_missing(tmp_path, alias_service) -> None:
    alias_service.answer = "FAILED"
    service, job = _verified(tmp_path, _old_alias_only)
    service.fix_cloud_aliases(job.job_id, dry_run=False)
    reloaded = service.audit.load_job(job.job_id)
    assert {row["alias_status"] for row in reloaded.rows} == {"MISSING"}


def test_the_fix_refuses_when_verify_found_nothing(tmp_path, alias_service) -> None:
    graph = FakePilotGraph()
    service = _migrator(tmp_path, _two_johns(), graph)
    job = service.migrate_batch([JOHN_A], dry_run=False)
    with pytest.raises(ValueError, match="Verify in Entra first"):
        service.fix_cloud_aliases(job.job_id, dry_run=True)
    assert alias_service.calls == []
