import pytest

from app.banner.models import normalize_email_address, normalize_student_id, normalize_update


def test_student_id_is_trimmed_and_uppercased():
    assert normalize_student_id(" v00123456 ") == "V00123456"


@pytest.mark.parametrize("value", ["", "ab", "V 123", "V123/45", "x" * 21])
def test_invalid_student_ids_are_rejected(value):
    with pytest.raises(ValueError):
        normalize_student_id(value)


def test_email_is_lowercased_and_domain_limited():
    assert (
        normalize_email_address(
            "JSmith1@Students.MVSU.edu",
            allowed_domains={"students.mvsu.edu"},
        )
        == "jsmith1@students.mvsu.edu"
    )


def test_display_name_email_is_rejected():
    with pytest.raises(ValueError):
        normalize_email_address("Jane Smith <jsmith1@students.mvsu.edu>")


def test_unapproved_domain_is_rejected():
    with pytest.raises(ValueError):
        normalize_update(
            "V00123456",
            "jsmith@gmail.com",
            allowed_domains={"mvsu.edu", "students.mvsu.edu"},
        )
