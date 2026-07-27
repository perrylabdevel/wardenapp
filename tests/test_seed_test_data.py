"""The seed generator must emit CSVs the real source parser accepts.

Seed data that silently stops parsing is worse than none — the test forest would
look clean while exercising nothing.
"""

from __future__ import annotations

import collections
import csv

import pytest

from app.transform.source_parser import parse_source_csv
from app.transform.names import build_sam_account_base
from scripts.seed_test_data import main


@pytest.fixture(scope="module")
def seed_dir(tmp_path_factory):
    out = tmp_path_factory.mktemp("seed")
    main(["--out", str(out), "--count", "12", "--staff-count", "4", "--seed", "99"])
    return out


def _parse(path):
    with path.open("rb") as handle:
        return parse_source_csv(handle, path.name, email_domain="wardenlab.local")


def test_generated_files_exist(seed_dir) -> None:
    for name in (
        "students-clean.csv",
        "students-collisions.csv",
        "students-reimport.csv",
        "students-issues.csv",
        "staff-clean.csv",
        "Seed-TestAd.ps1",
        "README.md",
    ):
        assert (seed_dir / name).exists(), name


def test_student_files_parse_without_issues(seed_dir) -> None:
    for name in ("students-clean.csv", "students-collisions.csv", "students-reimport.csv"):
        rows, issues = _parse(seed_dir / name)
        assert rows, name
        assert issues == [], f"{name} produced parse issues: {issues}"
        assert all(row.csv_format == "student" for row in rows)


def test_staff_file_is_detected_as_staff(seed_dir) -> None:
    rows, issues = _parse(seed_dir / "staff-clean.csv")
    assert issues == []
    assert rows and all(row.csv_format == "staff" for row in rows)


def test_issue_file_is_rejected_row_by_row(seed_dir) -> None:
    rows, issues = _parse(seed_dir / "students-issues.csv")
    assert rows == []
    codes = {issue.code for issue in issues}
    assert codes == {"MISSING_ID", "MISSING_NAME"}


def test_reimport_rows_are_a_subset_of_clean(seed_dir) -> None:
    clean, _ = _parse(seed_dir / "students-clean.csv")
    reimport, _ = _parse(seed_dir / "students-reimport.csv")
    clean_ids = {row.student_id for row in clean}
    assert {row.student_id for row in reimport} <= clean_ids


def test_collisions_actually_collide(seed_dir) -> None:
    """The point of the file: derived usernames and ids must genuinely clash."""
    rows, _ = _parse(seed_dir / "students-collisions.csv")

    sams = collections.Counter(build_sam_account_base(row.fname, row.lname) for row in rows)
    assert any(count >= 3 for count in sams.values()), "no three-way sAMAccountName collision"

    ids = collections.Counter(row.student_id for row in rows)
    assert any(count > 1 for count in ids.values()), "no duplicate source ID"

    assert any(len(sam) > 20 for sam in sams), "nothing exceeds the 20-char SAM limit"


def test_external_assigned_email_is_not_treated_as_institutional(seed_dir) -> None:
    rows, _ = _parse(seed_dir / "students-collisions.csv")
    # institutional_email() drops non-institutional addresses, so the row falls
    # through to a derived address rather than importing a personal mailbox.
    assert not any("gmail.com" in (row.school_email or "") for row in rows)


def test_no_production_values_leak_into_seed_data(seed_dir) -> None:
    # Seed-TestAd.ps1 is excluded on purpose: it names the production domain in
    # the guard that refuses to run against it, which is covered separately.
    for path in seed_dir.iterdir():
        if path.name == "Seed-TestAd.ps1":
            continue
        text = path.read_text(encoding="utf-8-sig", errors="ignore").lower()
        assert "mvsu" not in text, f"{path.name} mentions the production domain"


def test_generator_refuses_production_targets(tmp_path) -> None:
    with pytest.raises(SystemExit):
        main(["--out", str(tmp_path), "--domain", "mvsu.edu"])
    with pytest.raises(SystemExit):
        main(["--out", str(tmp_path), "--student-ou", "OU=process,DC=mvsu,DC=edu"])


def test_seed_script_guards_against_production(seed_dir) -> None:
    script = (seed_dir / "Seed-TestAd.ps1").read_text(encoding="utf-8-sig")
    assert "$domain -match 'mvsu'" in script
    assert "throw" in script
    # $domain must interpolate, so the UPN cannot be single-quoted.
    assert '@$domain"' in script
    # mail is written by -EmailAddress; duplicating it in -OtherAttributes fails.
    assert "mail=" not in script
