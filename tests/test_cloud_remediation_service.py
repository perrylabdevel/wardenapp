from __future__ import annotations

from unittest.mock import MagicMock, patch

from app.services.cloud_remediation_service import CloudRemediationService, _progress_save_interval


def test_progress_save_interval_scales() -> None:
    assert _progress_save_interval(4) == 1
    assert _progress_save_interval(50) == 1
    assert _progress_save_interval(200) == 5
    assert _progress_save_interval(3000) == 25


def test_cloud_remediation_dry_run_progress(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AZURE_TENANT_ID", "tenant")
    monkeypatch.setenv("AZURE_CLIENT_ID", "client")
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "secret")

    config = {
        "paths": {"audit": "data/audit"},
        "reports": {},
        "ad_audit": {},
    }
    config_path = tmp_path / "config.yaml"
    import yaml

    config_path.write_text(yaml.dump(config), encoding="utf-8")

    service = CloudRemediationService()
    with patch.object(service, "reload_config") as reload_mock:
        reload_mock.side_effect = lambda: None
        service.config = config
        from app.audit.logger import AuditLogger

        audit_dir = tmp_path / "audit"
        audit_dir.mkdir()
        service.audit = AuditLogger(audit_dir)

        actions = [
            {
                "action": "DELETE",
                "cloud_id": f"id-{index}",
                "display_name": f"User {index}",
                "mail": f"user{index}@mvsu.edu",
                "user_principal_name": f"user{index}@mvsu.edu",
                "category": "STALE",
            }
            for index in range(3)
        ]
        job = service.execute(actions, dry_run=True)

    assert job.summary["PROGRESS_STATUS"] == "completed"
    assert job.summary["PROGRESS_DONE"] == 3
    assert job.summary["DRY_DELETE"] == 3
    assert (audit_dir / f"{job.job_id}.json").exists()


def test_cloud_remediation_live_runs_in_background(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AZURE_TENANT_ID", "tenant")
    monkeypatch.setenv("AZURE_CLIENT_ID", "client")
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "secret")

    service = CloudRemediationService()
    service.config = {"paths": {"audit": "data/audit"}, "reports": {}, "ad_audit": {}}
    from app.audit.logger import AuditLogger

    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    service.audit = AuditLogger(audit_dir)

    mock_client = MagicMock()
    with (
        patch.object(service, "reload_config", lambda: None),
        patch.object(service, "_graph_client", return_value=mock_client),
    ):
        job = service.start_background(
            [{"action": "DELETE", "cloud_id": "abc-123", "display_name": "Test"}],
            dry_run=False,
        )

        assert job.summary["PROGRESS_STATUS"] == "running"
        assert service.active_job_id() == job.job_id

        import time

        deadline = time.time() + 5
        while time.time() < deadline:
            meta = service.audit.load_job_meta(job.job_id)
            if meta and meta.get("summary", {}).get("PROGRESS_STATUS") == "completed":
                break
            time.sleep(0.05)

        meta = service.audit.load_job_meta(job.job_id)
        assert meta is not None
        assert meta["summary"]["PROGRESS_STATUS"] == "completed"
        assert meta["summary"]["DELETED"] == 1
        assert service.active_job_id() is None
        mock_client.delete_user.assert_called_once_with("abc-123")


def test_cloud_remediation_saves_progress_each_step_small_batch(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AZURE_TENANT_ID", "tenant")
    monkeypatch.setenv("AZURE_CLIENT_ID", "client")
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "secret")

    service = CloudRemediationService()
    service.config = {"paths": {"audit": "data/audit"}, "reports": {}, "ad_audit": {}}
    from app.audit.logger import AuditLogger, ImportJob

    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    service.audit = AuditLogger(audit_dir)

    actions = [
        {"action": "DELETE", "cloud_id": f"id-{index}", "display_name": f"User {index}"}
        for index in range(4)
    ]
    saved_done: list[int] = []
    real_save_meta = service.audit.save_job_meta

    def track_meta(job) -> None:
        saved_done.append(int(job.summary.get("PROGRESS_DONE", 0)))
        real_save_meta(job)

    job = ImportJob(
        job_id="00000000-0000-4000-8000-00000000beef",
        created_at="2026-01-01T00:00:00+00:00",
        dry_run=False,
        run_type="cloud_remediate",
        summary={"PROGRESS_STATUS": "running", "PROGRESS_DONE": 0, "PROGRESS_TOTAL": 4},
    )
    mock_client = MagicMock()
    with (
        patch.object(service, "reload_config", lambda: None),
        patch.object(service, "_graph_client", return_value=mock_client),
        patch.object(service.audit, "save_job_meta", side_effect=track_meta),
        patch.object(service.audit, "save_job"),
    ):
        service._execute(job, actions, dry_run=False)

    assert saved_done == [1, 2, 3, 4]


def test_cloud_remediation_legacy_disable_action_maps_to_delete(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AZURE_TENANT_ID", "tenant")
    monkeypatch.setenv("AZURE_CLIENT_ID", "client")
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "secret")

    service = CloudRemediationService()
    service.config = {"paths": {"audit": "data/audit"}, "reports": {}, "ad_audit": {}}
    from app.audit.logger import AuditLogger

    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    service.audit = AuditLogger(audit_dir)

    with patch.object(service, "reload_config", lambda: None):
        job = service.execute(
            [{"action": "DISABLE", "cloud_id": "legacy-id", "display_name": "Legacy"}],
            dry_run=True,
        )

    assert job.summary["DRY_DELETE"] == 1
    assert job.rows[0]["status"] == "DRY_DELETE"


def test_cloud_remediation_restore_dry_run(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AZURE_TENANT_ID", "tenant")
    monkeypatch.setenv("AZURE_CLIENT_ID", "client")
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "secret")

    service = CloudRemediationService()
    service.config = {"paths": {"audit": "data/audit"}, "reports": {}, "ad_audit": {}}
    from app.audit.logger import AuditLogger

    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    service.audit = AuditLogger(audit_dir)

    with patch.object(service, "reload_config", lambda: None):
        job = service.execute(
            [
                {
                    "action": "RESTORE",
                    "cloud_id": "deleted-id",
                    "display_name": "Andre Williams",
                    "category": "SOFT_DELETED",
                }
            ],
            dry_run=True,
        )

    assert job.summary["DRY_RESTORE"] == 1
    assert job.rows[0]["status"] == "DRY_RESTORE"


def test_cloud_remediation_restore_live(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AZURE_TENANT_ID", "tenant")
    monkeypatch.setenv("AZURE_CLIENT_ID", "client")
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "secret")

    service = CloudRemediationService()
    service.config = {"paths": {"audit": "data/audit"}, "reports": {}, "ad_audit": {}}
    from app.audit.logger import AuditLogger

    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    service.audit = AuditLogger(audit_dir)

    mock_client = MagicMock()
    with (
        patch.object(service, "reload_config", lambda: None),
        patch.object(service, "_graph_client", return_value=mock_client),
    ):
        job = service.execute(
            [{"action": "RESTORE", "cloud_id": "deleted-id", "display_name": "Test"}],
            dry_run=False,
        )

    assert job.summary["RESTORED"] == 1
    mock_client.restore_deleted_user.assert_called_once_with("deleted-id")
