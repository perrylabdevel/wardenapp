from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.ad.user_record import ADUserRecord
from app.transform.duplicate_ids import find_duplicate_ids, summarize_duplicate_clusters
from app.transform.reconcile import summarize_duplicate_ids

DISABLED_OU = "OU=DISABLED,DC=mvsu,DC=edu"
LIVE_OU = "OU=DirsyncTesting OU,DC=mvsu,DC=edu"


def _record(
    cn: str,
    ou: str,
    *,
    campus_id: str,
    enabled: bool = True,
    given: str = "",
    surname: str = "",
) -> ADUserRecord:
    return ADUserRecord(
        dn=f"CN={cn},{ou}",
        ou=ou,
        sam_account_name=cn.lower().replace(" ", "."),
        user_principal_name=f"{cn.lower().replace(' ', '.')}@mvsu.edu",
        mail=f"{cn.lower().replace(' ', '.')}@mvsu.edu",
        extension_attribute3=campus_id,
        extension_attribute9="",
        given_name=given,
        surname=surname,
        display_name=cn,
        enabled=enabled,
        last_logon=datetime.now(timezone.utc) - timedelta(days=10),
        when_created=datetime.now(timezone.utc) - timedelta(days=900),
    )


def test_only_shared_ids_are_reported() -> None:
    users = [
        _record("Ashley Easton", LIVE_OU, campus_id="200845026"),
        _record("Ashley Kingsbury", DISABLED_OU, campus_id="200845026", enabled=False),
        _record("Solo Student", LIVE_OU, campus_id="202500001"),
    ]
    clusters = find_duplicate_ids(users, exclude_ous=[DISABLED_OU])
    assert [cluster["student_id"] for cluster in clusters] == ["200845026"]
    assert clusters[0]["account_count"] == 2


def test_ids_without_a_campus_id_are_not_grouped_together() -> None:
    """Empty extensionAttribute3 is a gap, not an ID that half the domain shares."""
    users = [
        _record("No Id One", LIVE_OU, campus_id=""),
        _record("No Id Two", LIVE_OU, campus_id="   "),
    ]
    assert find_duplicate_ids(users) == []


def test_case_and_padding_do_not_split_a_cluster() -> None:
    users = [
        _record("A", LIVE_OU, campus_id="v00191090"),
        _record("B", LIVE_OU, campus_id=" V00191090 "),
    ]
    clusters = find_duplicate_ids(users)
    assert len(clusters) == 1
    assert clusters[0]["student_id"] == "V00191090"


def test_severity_ranks_live_conflicts_first() -> None:
    users = [
        # hidden: nothing live at all
        _record("Old A", DISABLED_OU, campus_id="300", enabled=False),
        _record("Old B", DISABLED_OU, campus_id="300", enabled=False),
        # stale: one live, one parked
        _record("Live", LIVE_OU, campus_id="200"),
        _record("Parked", DISABLED_OU, campus_id="200", enabled=False),
        # conflict: two live accounts
        _record("Live A", LIVE_OU, campus_id="100"),
        _record("Live B", LIVE_OU, campus_id="100"),
    ]
    clusters = find_duplicate_ids(users, exclude_ous=[DISABLED_OU])
    assert [cluster["severity"] for cluster in clusters] == ["conflict", "stale", "hidden"]


def test_an_enabled_account_in_an_excluded_ou_does_not_count_as_live() -> None:
    users = [
        _record("Live", LIVE_OU, campus_id="100"),
        _record("Hidden", DISABLED_OU, campus_id="100", enabled=True),
    ]
    clusters = find_duplicate_ids(users, exclude_ous=[DISABLED_OU])
    # Enabled but invisible to an operator, so it is not a second live account.
    assert clusters[0]["severity"] == "stale"
    assert clusters[0]["enabled_count"] == 2
    hidden = {account["dn"]: account["excluded_ou"] for account in clusters[0]["accounts"]}
    assert hidden[f"CN=Hidden,{DISABLED_OU}"] is True
    assert hidden[f"CN=Live,{LIVE_OU}"] is False


def test_excluded_ou_accounts_are_annotated_not_dropped() -> None:
    users = [
        _record("Live", LIVE_OU, campus_id="100"),
        _record("Hidden", DISABLED_OU, campus_id="100", enabled=False),
    ]
    clusters = find_duplicate_ids(users, exclude_ous=[DISABLED_OU])
    assert clusters[0]["account_count"] == 2
    hidden = [a for a in clusters[0]["accounts"] if a["excluded_ou"]]
    assert len(hidden) == 1
    assert DISABLED_OU in hidden[0]["dn"]


def test_summary_counts_by_severity() -> None:
    users = [
        _record("Live A", LIVE_OU, campus_id="100"),
        _record("Live B", LIVE_OU, campus_id="100"),
        _record("Old A", DISABLED_OU, campus_id="300", enabled=False),
        _record("Old B", DISABLED_OU, campus_id="300", enabled=False),
    ]
    summary = summarize_duplicate_clusters(find_duplicate_ids(users, exclude_ous=[DISABLED_OU]))
    assert summary["id_count"] == 2
    assert summary["account_count"] == 4
    assert summary["by_severity"] == {"conflict": 1, "stale": 0, "hidden": 1}


# --- batch-level summary over planned preview rows -------------------------


def _planned(student_id: str, candidates: list[str], *, chosen: str = "", flags: list[str] | None = None):
    return {
        "student_id": student_id,
        "display_name": "Someone",
        "source_file": "roster.csv",
        "line_number": 4,
        "flags": flags or [],
        "ad_existing": {"distinguished_name": chosen or (candidates[0] if candidates else "")},
        "ad_candidates": [{"distinguished_name": dn} for dn in candidates],
    }


def test_batch_summary_counts_only_duplicated_rows() -> None:
    rows = [
        _planned("100", [f"CN=A,{LIVE_OU}", f"CN=B,{DISABLED_OU}"]),
        _planned("200", [f"CN=C,{LIVE_OU}"]),
        _planned("300", []),
    ]
    summary = summarize_duplicate_ids(rows)
    assert summary["row_count"] == 1
    assert summary["id_count"] == 1
    assert summary["rows"][0]["other_dns"] == [f"CN=B,{DISABLED_OU}"]


def test_batch_summary_flags_rows_needing_a_decision() -> None:
    rows = [
        _planned("100", [f"CN=A,{LIVE_OU}", f"CN=B,{LIVE_OU}"], flags=["AMBIGUOUS_ID_MATCH"]),
        _planned("200", [f"CN=C,{LIVE_OU}", f"CN=D,{DISABLED_OU}"]),
    ]
    summary = summarize_duplicate_ids(rows)
    assert summary["row_count"] == 2
    assert summary["needs_decision_count"] == 1


def test_batch_summary_is_empty_for_a_clean_preview() -> None:
    summary = summarize_duplicate_ids([_planned("100", [f"CN=A,{LIVE_OU}"])])
    assert summary == {"rows": [], "row_count": 0, "id_count": 0, "needs_decision_count": 0}
