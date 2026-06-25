from app.ad.sync import SyncPolicyType, _normalize_host


def test_sync_policy_powershell_value() -> None:
    assert SyncPolicyType.DELTA.powershell_value == "Delta"
    assert SyncPolicyType.INITIAL.powershell_value == "Initial"


def test_normalize_host() -> None:
    assert _normalize_host("MVSU-AZURE.mvsu.edu") == "MVSU-AZURE"
    assert _normalize_host("mvsu-azure") == "MVSU-AZURE"
