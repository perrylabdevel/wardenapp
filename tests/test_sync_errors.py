from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.ad.sync import HEAL_ACTION_SCRIPTS, AdSyncError, _heal_script
from app.audit.logger import AuditLogger
from app.services.sync_health_service import SyncHealthService
from app.transform.sync_errors import (
    ACTION_CONFIRM_EXPORTS,
    ACTION_FULL_SYNC,
    ACTION_HEAL_PROXIES,
    ACTION_REFRESH_SCHEMA,
    ACTION_RESTART_SERVICE,
    HEAL_ACTIONS,
    actions_for_rows,
    build_sync_error_rows,
    classify_provisioning_error,
    connector_rows,
    schema_attribute_from_events,
    summarize_sync_errors,
    validate_heal_request,
)

DN = "CN=Mikayla Carter,OU=process,OU=MVSU Students,DC=mvsu,DC=edu"


@pytest.fixture(autouse=True)
def isolated_audit(monkeypatch, tmp_path):
    monkeypatch.setattr("app.services.base.build_audit_logger", lambda *_: AuditLogger(tmp_path))

# The failure this feature was built from: an Agent Updater connector update in
# June left the AAD connector asking for an attribute its stored schema did not
# list, and every full import died at the same object count.
SCHEMA_CRASH_PAYLOAD = {
    "RunHost": "MVSU-AZURE",
    "AdSyncServiceStatus": "Running",
    "SyncCycleEnabled": True,
    "StagingModeEnabled": False,
    "SyncCycleInProgress": False,
    "SchedulerOverdue": False,
    "Connectors": [
        {
            "Name": "mvsu.onmicrosoft.com - AAD",
            "Type": "Extensible2",
            "PendingExports": 0,
            "PendingImports": 0,
            "Runs": [
                {
                    "RunProfile": "Full Import",
                    "Result": "stopped-extension-dll-exception",
                    "StartDate": "2026-08-05 04:55:00",
                }
            ],
        },
        {
            "Name": "mvsu.edu",
            "Type": "AD",
            "PendingExports": 55,
            "PendingImports": 0,
            "Runs": [{"RunProfile": "Delta Import", "Result": "success", "StartDate": "x"}],
        },
    ],
    "Events": [
        {
            "Id": 109,
            "Provider": "ADSync",
            "TimeCreated": "2026-08-05 04:55:01",
            "Message": "The management agent controller encountered an unexpected error. "
            "Schema could not get attribute reasonFiltered",
        }
    ],
}


def categories(rows: list[dict[str, object]]) -> list[str]:
    return [str(row["category"]) for row in rows]


# --------------------------------------------------------------- connector


def test_schema_attribute_is_read_from_the_event_log() -> None:
    attribute, message = schema_attribute_from_events(SCHEMA_CRASH_PAYLOAD["Events"])
    assert attribute == "reasonFiltered"
    assert "Schema could not get attribute" in message


def test_crashed_import_is_named_as_a_schema_gap_not_a_generic_outage() -> None:
    rows = connector_rows(SCHEMA_CRASH_PAYLOAD)
    schema = next(row for row in rows if row["category"] == "SCHEMA_ATTRIBUTE_MISSING")
    assert schema["connector"] == "mvsu.onmicrosoft.com - AAD"
    assert schema["schema_attribute"] == "reasonFiltered"
    # The whole point of reading the event: the repair can name the attribute,
    # so it is runnable rather than a pointer at the log.
    assert ACTION_REFRESH_SCHEMA in schema["heal_actions"]
    assert schema["severity"] == "blocker"


def test_unconfirmed_exports_are_reported_with_the_flush_that_clears_them() -> None:
    rows = connector_rows(SCHEMA_CRASH_PAYLOAD)
    pending = next(row for row in rows if row["category"] == "PENDING_EXPORTS")
    assert pending["pending_exports"] == 55
    assert pending["connector"] == "mvsu.edu"
    assert pending["heal_actions"][0] == ACTION_CONFIRM_EXPORTS


def test_stopped_server_down_is_a_connector_outage_with_no_schema_guess() -> None:
    payload = {
        **SCHEMA_CRASH_PAYLOAD,
        "Events": [],
        "Connectors": [
            {
                "Name": "mvsu.onmicrosoft.com - AAD",
                "Runs": [
                    {
                        "RunProfile": "Delta Import",
                        "Result": "stopped-server-down",
                        "StartDate": "2026-08-05 05:10:00",
                    }
                ],
                "PendingExports": 0,
            }
        ],
    }
    rows = connector_rows(payload)
    assert categories(rows) == ["CONNECTOR_DOWN"]
    assert "Error Code 78" in rows[0]["reason"]


def test_staging_mode_is_reported_but_never_offered_as_a_button() -> None:
    rows = connector_rows({**SCHEMA_CRASH_PAYLOAD, "StagingModeEnabled": True})
    staging = next(row for row in rows if row["category"] == "STAGING_MODE")
    # Clearing staging on the wrong server of a pair exports a second copy of
    # the directory, so this one stays a manual decision.
    assert staging["heal_actions"] == []
    assert staging["manual_steps"]
    assert staging["actionable"] is False


def test_a_stopped_service_and_a_stalled_scheduler_both_offer_the_restart() -> None:
    stopped = connector_rows({**SCHEMA_CRASH_PAYLOAD, "AdSyncServiceStatus": "Stopped"})
    assert ACTION_RESTART_SERVICE in stopped[0]["heal_actions"]

    stalled = connector_rows({**SCHEMA_CRASH_PAYLOAD, "SchedulerOverdue": True})
    overdue = next(row for row in stalled if row["category"] == "SCHEDULER_STALLED")
    assert ACTION_RESTART_SERVICE in overdue["heal_actions"]


def test_a_disabled_scheduler_outranks_the_overdue_reading() -> None:
    # An overdue next-run time on a disabled scheduler is a consequence, not a
    # second finding — reporting both would send an operator at the restart.
    rows = connector_rows(
        {**SCHEMA_CRASH_PAYLOAD, "SyncCycleEnabled": False, "SchedulerOverdue": True}
    )
    assert "SCHEDULER_DISABLED" in categories(rows)
    assert "SCHEDULER_STALLED" not in categories(rows)


# --- the regression: a scan that reported a clean engine at a broken install ---

# What MVSU-AZURE actually reports: both connectors ending every Export with
# completed-export-errors, every 30 minutes, while Delta Import and Delta
# Synchronization succeed. The first version of this scan called that healthy.
LIVE_EXPORT_ERRORS = {
    "RunHost": "MVSU-AZURE",
    "AdSyncServiceStatus": "Running",
    "SyncCycleEnabled": True,
    "StagingModeEnabled": False,
    "SyncCycleInProgress": False,
    "SchedulerOverdue": False,
    "Events": [],
    "ReadErrors": [],
    "Connectors": [
        {
            "Name": "mvsu.edu",
            "PendingExports": 4,
            "Runs": [
                {"RunProfile": "Export", "Result": "completed-export-errors", "StartDate": "8/10/2026 2:20:59 PM"},
                {"RunProfile": "Delta Synchronization", "Result": "success", "StartDate": "8/10/2026 2:20:56 PM"},
                {"RunProfile": "Delta Import", "Result": "success", "StartDate": "8/10/2026 2:20:47 PM"},
                {"RunProfile": "Export", "Result": "completed-export-errors", "StartDate": "8/10/2026 1:50:55 PM"},
                {"RunProfile": "Export", "Result": "completed-export-errors", "StartDate": "8/10/2026 1:20:49 PM"},
            ],
            "RunSteps": [
                {
                    "RunProfile": "Export",
                    "StepResult": "completed-export-errors",
                    "Counters": {"ExportErrors": "4"},
                }
            ],
        }
    ],
}


def test_repeated_export_errors_are_a_blocker_not_a_clean_engine() -> None:
    rows = connector_rows(LIVE_EXPORT_ERRORS)
    run = next(row for row in rows if row["category"] == "RUN_ERRORS")
    assert run["severity"] == "blocker"
    # The recurrence is the difference between "one export last Tuesday" and
    # "every cycle since this morning", and only the run list holds it.
    assert "3×" in run["details"]
    assert "ExportErrors 4" in run["reason"]


def test_an_empty_run_history_with_no_error_is_still_reported() -> None:
    # The second shape of the same false-clean: an elevated remote session that
    # is handed nothing instead of a refusal. A connector that exists has run
    # history — a cycle writes to it every 30 minutes.
    payload = {
        **LIVE_EXPORT_ERRORS,
        "Connectors": [{"Name": "mvsu.edu", "PendingExports": 0, "Runs": []}],
        "ReadErrors": [],
    }
    row = next(r for r in connector_rows(payload) if r["category"] == "CHECK_DID_NOT_RUN")
    assert "No run history returned" in row["details"]
    assert "refused silently" in row["reason"]
    assert any("CredSSP" in step for step in row["manual_steps"])


def test_an_empty_run_list_is_not_reported_twice_when_the_read_already_failed() -> None:
    payload = {
        **LIVE_EXPORT_ERRORS,
        "Connectors": [{"Name": "mvsu.edu", "PendingExports": 0, "Runs": []}],
        "ReadErrors": [{"Section": "RunHistory", "Connector": "mvsu.edu", "Error": "boom"}],
    }
    skipped = [r for r in connector_rows(payload) if r["category"] == "CHECK_DID_NOT_RUN"]
    assert len(skipped) == 1
    assert "boom" in skipped[0]["reason"]


def test_a_check_that_could_not_run_is_a_finding_not_an_empty_list() -> None:
    payload = {
        **LIVE_EXPORT_ERRORS,
        # What the first version did silently: the run-history call failed, so
        # Runs came back empty and the engine looked clean.
        "Connectors": [{"Name": "mvsu.edu", "PendingExports": -1, "Runs": []}],
        "ReadErrors": [
            {
                "Section": "RunHistory",
                "Connector": "mvsu.edu",
                "Error": "Access to the path is denied.",
            }
        ],
    }
    rows = connector_rows(payload)
    skipped = next(row for row in rows if row["category"] == "CHECK_DID_NOT_RUN")
    assert "run history" in skipped["details"]
    assert "Access to the path is denied." in skipped["reason"]
    assert "incomplete" in skipped["reason"]
    # And it must be impossible to read the summary as healthy.
    assert summarize_sync_errors(rows)["CHECKS_SKIPPED"] == 1


PIPE_ERROR = (
    "There was no endpoint listening at net.pipe://localhost/ADSyncManagement that could "
    "accept the message. This is often caused by an incorrect address or SOAP action."
)


def _pipe_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        **LIVE_EXPORT_ERRORS,
        "RunAs": "MVSU\\svc-warden",
        "Connectors": [
            {"Name": "mvsu.edu", "PendingExports": 10, "Runs": []},
            {"Name": "mvsu.onmicrosoft.com - AAD", "PendingExports": 5, "Runs": []},
        ],
        "ReadErrors": [
            {"Section": "RunHistory", "Connector": "mvsu.edu", "Error": PIPE_ERROR},
            {"Section": "RunHistory", "Connector": "mvsu.onmicrosoft.com - AAD", "Error": PIPE_ERROR},
        ],
    }
    payload.update(overrides)
    return payload


def test_the_named_pipe_failure_is_not_answered_with_adsyncadmins() -> None:
    row = connector_rows(_pipe_payload(Elevated=True))[0]
    # sync_diagnose has said since it was written that ADSyncAdmins governs the
    # cmdlets reading the sync database and never this endpoint. The first
    # version of this scan told operators the opposite.
    assert "ADSyncAdmins" not in " ".join(row["manual_steps"])
    assert "ADSyncAdmins does not govern it" in row["reason"]
    assert any("restart" in step.lower() for step in row["manual_steps"])


def test_an_elevated_session_that_is_still_refused_stops_blaming_the_account() -> None:
    row = connector_rows(_pipe_payload(Elevated=True))[0]
    # Elevation was the obvious explanation and the token has ruled it out.
    # Repeating "make the account a local administrator" here would send an
    # operator back at something they have already done.
    assert "neither the account nor its rights are the problem" in row["reason"]
    assert "network logon" in row["reason"]
    steps = row["manual_steps"]
    # The RunAs session configuration leads: it is the only route that gives the
    # endpoint a full logon without either moving Warden or delegating a
    # credential to the sync host.
    assert "winrm_configuration_name" in steps[0]
    assert "adsync.execution: local" in steps[1]
    assert "CredSSP" in steps[2] and "delegates reusable credentials" in steps[2]
    # And it says what else this blocks, rather than leaving the operator to
    # discover it by clicking a heal that cannot work yet.
    assert any("will fail the same way" in step for step in steps)


def test_an_unelevated_session_is_named_as_the_cause_when_it_is_one() -> None:
    row = connector_rows(_pipe_payload(Elevated=False))[0]
    assert "is not elevated" in row["reason"]
    assert "local administrator" in row["manual_steps"][0]
    # And it says what else will fail, because every repair goes through the
    # same endpoint.
    assert "same endpoint" in row["manual_steps"][1]


def test_a_stopped_service_wins_over_the_elevation_reading() -> None:
    row = connector_rows(_pipe_payload(Elevated=False, AdSyncServiceStatus="Stopped"))[0]
    assert "reports 'Stopped'" in row["reason"]


def test_one_row_names_every_connector_the_same_failure_hit() -> None:
    rows = connector_rows(_pipe_payload(Elevated=False))
    skipped = [row for row in rows if row["category"] == "CHECK_DID_NOT_RUN"]
    # One endpoint, one problem — but a row naming only the connector that
    # failed first read as though the other had been checked.
    assert len(skipped) == 1
    assert "mvsu.edu" in skipped[0]["details"]
    assert "mvsu.onmicrosoft.com - AAD" in skipped[0]["details"]


# ----------------------------------------------------------------- accounts


def test_duplicate_proxy_address_is_healed_on_prem() -> None:
    verdict = classify_provisioning_error(
        {
            "category": "PropertyConflict",
            "propertyCausingError": "ProxyAddresses",
            "value": "smtp:jane.doe@mvsu.edu",
            "occurredDateTime": "2026-08-10T04:55:00Z",
        }
    )
    assert verdict["category"] == "DUPLICATE_PROXY_ADDRESS"
    assert verdict["heal_actions"][0] == ACTION_HEAL_PROXIES
    assert "on-prem" in verdict["reason"]


def test_duplicate_upn_is_explained_but_never_rewritten_automatically() -> None:
    verdict = classify_provisioning_error(
        {"category": "PropertyConflict", "propertyCausingError": "UserPrincipalName", "value": "j.doe@mvsu.edu"}
    )
    assert verdict["category"] == "DUPLICATE_UPN"
    # Which of two people keeps a UPN is not a decision an automated heal gets
    # to make.
    assert verdict["heal_actions"] == []
    assert verdict["manual_steps"]


def test_an_unknown_error_is_still_a_row_with_its_raw_values() -> None:
    verdict = classify_provisioning_error({"category": "SomethingNew", "propertyCausingError": "Whatever"})
    assert verdict["category"] == "OBJECT_SYNC_ERROR"
    assert "SomethingNew" in verdict["reason"]
    assert verdict["heal_actions"] == []


def test_cloud_mastered_rows_do_not_offer_an_on_prem_heal() -> None:
    users = [
        {
            "id": "cloud-1",
            "displayName": "Cloud Only",
            "userPrincipalName": "cloud.only@mvsu.edu",
            "onPremisesProvisioningErrors": [
                {"category": "PropertyConflict", "propertyCausingError": "ProxyAddresses", "value": "smtp:x@mvsu.edu"}
            ],
        }
    ]
    row = build_sync_error_rows(cloud_users=users)[0]
    assert ACTION_HEAL_PROXIES not in row["heal_actions"]
    assert "cloud-mastered" in row["manual_steps"][0]


def test_group_and_contact_errors_are_scanned_but_never_offered_a_user_heal() -> None:
    error = [{"category": "PropertyConflict", "propertyCausingError": "ProxyAddresses", "value": "smtp:staff@mvsu.edu"}]
    rows = build_sync_error_rows(
        cloud_groups=[
            {
                "id": "g1",
                "displayName": "Staff All",
                "mail": "staff@mvsu.edu",
                "onPremisesDistinguishedName": "CN=Staff All,OU=Groups,DC=mvsu,DC=edu",
                "onPremisesProvisioningErrors": error,
            }
        ],
        cloud_contacts=[
            {"id": "k1", "displayName": "Vendor Contact", "onPremisesProvisioningErrors": error}
        ],
    )
    # The tenant's sync-error count includes these; walking /users alone
    # answered "no errors" to an alert that was counting them.
    assert {row["object_type"] for row in rows} == {"GROUP", "CONTACT"}
    group = next(row for row in rows if row["object_type"] == "GROUP")
    # Proxy heal reads and writes an AD user, so a group must not be offered it.
    assert ACTION_HEAL_PROXIES not in group["heal_actions"]
    assert "not a user account" in group["manual_steps"][0]


def test_rows_are_ordered_connector_first_because_accounts_are_downstream() -> None:
    users = [
        {
            "id": "cloud-1",
            "displayName": "Mikayla Carter",
            "onPremisesDistinguishedName": DN,
            "onPremisesProvisioningErrors": [
                {"category": "PropertyConflict", "propertyCausingError": "ProxyAddresses", "value": "smtp:a@mvsu.edu"}
            ],
        }
    ]
    rows = build_sync_error_rows(connector_payload=SCHEMA_CRASH_PAYLOAD, cloud_users=users)
    assert rows[0]["scope"] == "connector"
    assert rows[-1]["scope"] == "account"
    assert rows[-1]["distinguished_name"] == DN


def test_every_row_gets_its_own_selection_key() -> None:
    payload = {
        **SCHEMA_CRASH_PAYLOAD,
        "Connectors": [
            {
                "Name": "mvsu.edu",
                "PendingExports": 0,
                # One connector, two different bad results: keyed on
                # category+connector alone, ticking one would tick both.
                "Runs": [
                    {"RunProfile": "Export", "Result": "completed-export-errors", "StartDate": "a"},
                    {"RunProfile": "Delta Import", "Result": "completed-import-errors", "StartDate": "b"},
                ],
            }
        ],
    }
    users = [
        {
            "id": "c1",
            "displayName": "Mikayla Carter",
            "onPremisesDistinguishedName": DN,
            "onPremisesProvisioningErrors": [
                {"category": "PropertyConflict", "propertyCausingError": "ProxyAddresses", "value": "smtp:a@mvsu.edu"},
                {"category": "PropertyConflict", "propertyCausingError": "UserPrincipalName", "value": "a@mvsu.edu"},
            ],
        }
    ]
    rows = build_sync_error_rows(connector_payload=payload, cloud_users=users)
    keys = [row["audit_row_key"] for row in rows]
    assert len(keys) == len(set(keys)) == 4


def test_summary_says_when_the_sync_host_was_never_read() -> None:
    rows = build_sync_error_rows(cloud_users=[])
    summary = summarize_sync_errors(rows, users_scanned=6600, connector_checked=False)
    # "No connector findings" and "the connector was never asked" produce the
    # same empty list and mean opposite things.
    assert summary["CONNECTOR_NOT_READ"] == 1
    assert summary["USERS_SCANNED"] == 6600


# --------------------------------------------------------------- heal gate


def test_offered_actions_are_the_ones_every_selected_row_supports() -> None:
    rows = connector_rows(SCHEMA_CRASH_PAYLOAD)
    schema = next(row for row in rows if row["category"] == "SCHEMA_ATTRIBUTE_MISSING")
    pending = next(row for row in rows if row["category"] == "PENDING_EXPORTS")
    assert actions_for_rows([schema]) == sorted(schema["heal_actions"])
    # No repair clears both, so a mixed selection offers none rather than one
    # that would apply to half of it.
    assert actions_for_rows([schema, pending]) == []


def test_validate_refuses_an_action_the_rows_do_not_offer() -> None:
    row = {"display_name": "Mikayla Carter", "heal_actions": [ACTION_FULL_SYNC]}
    with pytest.raises(ValueError, match="Mikayla Carter"):
        validate_heal_request(ACTION_HEAL_PROXIES, [row])


def test_validate_refuses_an_unknown_action() -> None:
    with pytest.raises(ValueError, match="Unknown heal action"):
        validate_heal_request("rm -rf", [])


def test_every_connector_action_has_a_script_and_every_script_an_explanation() -> None:
    scripted = {
        action_id
        for action_id, action in HEAL_ACTIONS.items()
        if action["scope"] == "connector"
    }
    assert scripted == set(HEAL_ACTION_SCRIPTS)
    for action in HEAL_ACTIONS.values():
        assert action["label"] and action["summary"] and action["detail"]


def test_heal_scripts_are_a_whitelist_not_a_command_channel() -> None:
    with pytest.raises(AdSyncError):
        _heal_script("Restart-Computer")


def test_connector_names_are_quoted_into_the_script() -> None:
    script = _heal_script(
        ACTION_REFRESH_SCHEMA,
        connector="it's - AAD",
        attribute="reasonFiltered",
    )
    assert "$connectorName = 'it''s - AAD'" in script
    assert "Add-ADSyncConnectorAttributeInclusion" in script
    assert "Update-ADSyncConnectorSchema" in script


# ------------------------------------------------------- sync-host identity


def test_the_sync_host_credential_is_separable_from_the_bind_account() -> None:
    service = SyncHealthService()
    service.settings = SimpleNamespace(
        ad_bind_user="MVSU\\svc-ldap",
        ad_bind_password="ldap-secret",
        ad_sync_user="MVSU-AZURE\\wardensync",
        ad_sync_password="sync-secret",
        azure_tenant_id="",
    )
    # The LDAP bind account has no reason to be a local administrator on the
    # sync host; this is what lets the elevated one exist without promoting it.
    assert service._sync_host_auth() == {
        "bind_user": "MVSU-AZURE\\wardensync",
        "bind_password": "sync-secret",
    }


def test_a_half_set_sync_credential_falls_back_rather_than_half_applying() -> None:
    service = SyncHealthService()
    service.settings = SimpleNamespace(
        ad_bind_user="MVSU\\svc-ldap",
        ad_bind_password="ldap-secret",
        ad_sync_user="MVSU-AZURE\\wardensync",
        ad_sync_password="",
        azure_tenant_id="",
    )
    # A user with no password would fail at the far end with an error naming
    # neither credential.
    assert service._sync_host_auth()["bind_user"] == "MVSU\\svc-ldap"


def test_the_coverage_line_says_whether_the_session_was_elevated() -> None:
    from app.services.sync_health_service import _connection_note

    assert "NOT elevated" in _connection_note({"RunAs": "MVSU\\svc-ldap", "Elevated": False}, "")
    assert "(elevated)" in _connection_note({"RunAs": "MVSU-AZURE\\wardensync", "Elevated": True}, "")
    # Unknown is its own answer - it is what a payload from an older scan, or
    # one that never reached the host, carries.
    assert "elevation unknown" in _connection_note({}, "fallback-account")


# ------------------------------------------------------------------ service


def _service() -> SyncHealthService:
    service = SyncHealthService()
    service.reload_config = lambda: None
    service.adsync_cfg = {"enabled": True, "host": "MVSU-AZURE", "execution": "local"}
    service.sync_health_cfg = {}
    return service


def test_dry_run_heal_writes_a_job_and_touches_no_sync_host() -> None:
    service = _service()
    with patch("app.services.sync_health_service.run_sync_heal") as runner:
        job = service.heal(
            ACTION_RESTART_SERVICE,
            [{"category": "SERVICE_STOPPED", "heal_actions": [ACTION_RESTART_SERVICE]}],
            dry_run=True,
        )
    runner.assert_not_called()
    assert job.run_type == "sync_heal"
    assert job.rows[0]["status"] == "DRY_HEAL"
    assert "Restart the ADSync service" in job.rows[0]["messages"][0]


def test_live_heal_reports_the_steps_the_sync_host_took() -> None:
    service = _service()
    payload = json.dumps(
        {
            "Status": "APPLIED",
            "Message": "Schema refreshed on 'mvsu.onmicrosoft.com - AAD'.",
            "Steps": ["Added 'reasonFiltered' to the attribute inclusion list."],
        }
    )
    with patch(
        "app.services.sync_health_service.run_sync_heal",
        return_value={"raw": payload, "target_host": "MVSU-AZURE"},
    ) as runner:
        job = service.heal(
            ACTION_REFRESH_SCHEMA,
            [
                {
                    "category": "SCHEMA_ATTRIBUTE_MISSING",
                    "connector": "mvsu.onmicrosoft.com - AAD",
                    "schema_attribute": "reasonFiltered",
                    "heal_actions": [ACTION_REFRESH_SCHEMA],
                }
            ],
            dry_run=False,
        )
    # The connector and attribute come off the scan row, so the operator does
    # not retype what the scan just read.
    assert runner.call_args.kwargs["connector"] == "mvsu.onmicrosoft.com - AAD"
    assert runner.call_args.kwargs["attribute"] == "reasonFiltered"
    assert job.rows[0]["status"] == "APPLIED"
    assert "reasonFiltered" in " ".join(job.rows[0]["messages"])


def test_a_failed_heal_is_a_recorded_row_rather_than_an_exception() -> None:
    service = _service()
    with patch(
        "app.services.sync_health_service.run_sync_heal",
        side_effect=AdSyncError("WinRM cannot reach MVSU-AZURE"),
    ):
        job = service.heal(
            ACTION_RESTART_SERVICE,
            [{"heal_actions": [ACTION_RESTART_SERVICE]}],
            dry_run=False,
        )
    assert job.rows[0]["status"] == "FAILED"
    assert "WinRM" in job.rows[0]["messages"][0]


def test_account_heal_delegates_to_the_proxy_heal_that_already_exists() -> None:
    service = _service()
    editor = MagicMock()
    with patch("app.services.user_editor_service.UserEditorService", return_value=editor):
        service.heal(
            ACTION_HEAL_PROXIES,
            [{"distinguished_name": DN, "heal_actions": [ACTION_HEAL_PROXIES]}],
            dry_run=True,
        )
    editor.bulk_heal_proxies.assert_called_once_with([DN], dry_run=True)


def test_the_csv_export_carries_the_reason_and_the_repairs(tmp_path) -> None:
    from app.audit.csv_report import write_sync_health_results_csv

    rows = connector_rows(SCHEMA_CRASH_PAYLOAD)
    path = tmp_path / "results.csv"
    write_sync_health_results_csv(path, rows)
    text = path.read_text(encoding="utf-8-sig")
    # The import-shaped writer has no category, reason or heal columns, so a
    # sync report exported through it answered nothing away from the screen.
    assert "reason" in text.splitlines()[0]
    assert "reasonFiltered" in text
    assert "refresh_connector_schema; restart_sync_service" in text


def test_scan_refuses_to_report_health_when_neither_side_answered() -> None:
    service = _service()
    service.adsync_cfg = {"enabled": False}
    with patch.object(SyncHealthService, "_graph_configured", return_value=False):
        with pytest.raises(ValueError, match="either side"):
            service.scan()


# --- the scheduled-task path -----------------------------------------------
#
# Running the read as a SYSTEM task is the only route past the named pipe from a
# remote Warden, and it moves the payload through a file and a remote pipeline.
# Both of those have a way of turning a failure into a quiet success.


def test_a_payload_written_by_powershell_survives_its_byte_order_mark() -> None:
    from app.transform.sync_diagnose import parse_diagnostics

    # Out-File -Encoding utf8 writes a BOM in 5.1, and str.strip() does not
    # remove U+FEFF - so one invisible character read as "not readable JSON".
    assert parse_diagnostics('﻿{"SyncCycleEnabled": true}')["SyncCycleEnabled"] is True


def test_a_remote_error_with_a_zero_exit_code_is_not_treated_as_success() -> None:
    import app.ad.sync as sync_module

    class _Done:
        returncode = 0
        stdout = ""
        stderr = "Get-ADSyncRunProfileResult : Access is denied."

    original = sync_module._run_powershell
    sync_module._run_powershell = lambda script, **kwargs: _Done()
    try:
        with pytest.raises(sync_module.AdSyncError, match="Access is denied"):
            sync_module._run_on_sync_host(
                "Get-ADSyncScheduler",
                powershell_path="powershell.exe",
                timeout_seconds=30,
                execution=sync_module.SyncExecution.LOCAL,
                expected_host=sync_module.current_host(),
                winrm_host=None,
                require_local_host=False,
                bind_user="MVSU\\svc",
                bind_password="pw",
                adsync_config={},
                purpose="AD Connect health",
            )
    finally:
        sync_module._run_powershell = original


def test_the_scheduled_task_launcher_keeps_a_failing_exit_code() -> None:
    from app.ad.sync import _winrm_invoke_script_via_scheduled_task

    captured = {}

    class _Done:
        returncode = 0
        stdout = ""
        stderr = ""

    import app.ad.sync as sync_module

    original = sync_module._run_powershell
    sync_module._run_powershell = lambda script, **kwargs: (captured.update(script=script), _Done())[1]
    try:
        _winrm_invoke_script_via_scheduled_task(
            "MVSU-AZURE.mvsu.edu",
            "Get-ADSyncScheduler",
            powershell_path="powershell.exe",
            timeout_seconds=60,
            bind_user="MVSU\\svc",
            bind_password="pw",
            adsync={"winrm_scheduled_task": True},
        )
    finally:
        sync_module._run_powershell = original

    # `if ($?) { $code = 0 }` ran after an assignment, whose own success is what
    # $? then reported - so every run exited 0 and a failed read looked clean.
    assert "if (`$?) {" not in captured["script"]
    assert "$LASTEXITCODE" in captured["script"]
