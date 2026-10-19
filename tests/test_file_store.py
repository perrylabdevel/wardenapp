from __future__ import annotations

from unittest.mock import Mock

import pytest

from app import file_store


@pytest.mark.parametrize("code", [5, 32, 33])
def test_transient_windows_reader_lock_is_retried(monkeypatch, tmp_path, code):
    source = tmp_path / "temporary"
    target = tmp_path / "report.json"
    source.write_text("new report", encoding="utf-8")
    target.write_text("old report", encoding="utf-8")
    failure = PermissionError("target is open")
    failure.winerror = code
    real_replace = file_store.os.replace
    attempts = []

    def replace(*args):
        attempts.append(args)
        if len(attempts) == 1:
            raise failure
        real_replace(*args)

    sleep = Mock()
    monkeypatch.setattr(file_store.os, "replace", replace)
    monkeypatch.setattr(file_store.time, "sleep", sleep)
    file_store.atomic_replace(source, target)
    assert target.read_text(encoding="utf-8") == "new report"
    assert len(attempts) == 2
    sleep.assert_called_once_with(0.01)


def test_persistent_windows_error_is_bounded_and_preserves_both_files(monkeypatch, tmp_path):
    source = tmp_path / "temporary"
    target = tmp_path / "report.json"
    source.write_text("new report", encoding="utf-8")
    target.write_text("old report", encoding="utf-8")
    failure = PermissionError("access denied")
    failure.winerror = 5
    replace = Mock(side_effect=failure)
    sleep = Mock()
    monkeypatch.setattr(file_store.os, "replace", replace)
    monkeypatch.setattr(file_store.time, "sleep", sleep)
    with pytest.raises(PermissionError):
        file_store.atomic_replace(source, target)
    assert replace.call_count == 6
    assert sum(call.args[0] for call in sleep.call_args_list) == pytest.approx(0.31)
    assert source.read_text(encoding="utf-8") == "new report"
    assert target.read_text(encoding="utf-8") == "old report"


def test_other_permission_errors_are_not_retried(monkeypatch, tmp_path):
    replace = Mock(side_effect=PermissionError("not a Windows sharing error"))
    sleep = Mock()
    monkeypatch.setattr(file_store.os, "replace", replace)
    monkeypatch.setattr(file_store.time, "sleep", sleep)
    with pytest.raises(PermissionError):
        file_store.atomic_replace(tmp_path / "source", tmp_path / "target")
    assert replace.call_count == 1
    sleep.assert_not_called()
