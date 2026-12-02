"""config.local.yaml: this host's settings, laid over the tracked config.yaml.

The point is that a `git pull` never collides with a server's own values again,
which only holds if nothing writes those values back into config.yaml — so the
Settings save path is tested as hard as the load path.
"""

from __future__ import annotations

import importlib.util
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from app.config import deep_merge, load_config_layers, load_yaml_config
from app.config_store import save_editable_updates

BASE = {
    "server": {"host": "127.0.0.1", "port": 8000},
    "adsync": {"winrm_host": "MVSU-AZURE", "timeout_seconds": 300},
    "ad_audit": {"exclude_ous": ["OU=A", "OU=B"]},
}


def _write(path: Path, data: dict) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


@pytest.fixture
def folder(tmp_path):
    _write(tmp_path / "config.yaml", BASE)
    return tmp_path


def test_without_a_local_file_the_config_is_config_yaml(folder) -> None:
    assert load_yaml_config(folder / "config.yaml") == BASE


def test_the_local_file_is_laid_over_key_by_key(folder) -> None:
    _write(folder / "config.local.yaml", {"server": {"port": 8081}, "ad_audit": {"exclude_ous": ["OU=C"]}})
    config = load_yaml_config(folder / "config.yaml")
    assert config["server"] == {"host": "127.0.0.1", "port": 8081}  # merged, not replaced
    assert config["ad_audit"]["exclude_ous"] == ["OU=C"]  # a list replaces whole
    assert config["adsync"] == BASE["adsync"]


def test_only_config_yaml_gets_a_local_layer(tmp_path) -> None:
    _write(tmp_path / "other.yaml", {"a": 1})
    _write(tmp_path / "config.local.yaml", {"a": 2})
    assert load_yaml_config(tmp_path / "other.yaml") == {"a": 1}


def test_an_edit_to_the_local_file_alone_is_picked_up(folder) -> None:
    from app.services.base import _load_config, clear_config_cache

    clear_config_cache()
    assert _load_config(folder / "config.yaml")["server"]["port"] == 8000
    time.sleep(0.01)
    _write(folder / "config.local.yaml", {"server": {"port": 8081}})
    assert _load_config(folder / "config.yaml")["server"]["port"] == 8081
    clear_config_cache()


def test_settings_never_write_the_tracked_file(folder) -> None:
    """Every save goes to config.local.yaml, so `git pull` on the server never collides."""
    tracked_before = (folder / "config.yaml").read_text(encoding="utf-8")
    _write(folder / "config.local.yaml", {"adsync": {"winrm_host": "AZURE-TEST"}})
    changed = save_editable_updates(
        {"adsync.winrm_host": "AZURE-NEW", "adsync.timeout_seconds": 600}, path=folder / "config.yaml"
    )
    assert sorted(changed) == ["adsync.timeout_seconds", "adsync.winrm_host"]
    assert (folder / "config.yaml").read_text(encoding="utf-8") == tracked_before
    base, local = load_config_layers(folder / "config.yaml")
    assert base == BASE
    assert local == {"adsync": {"winrm_host": "AZURE-NEW", "timeout_seconds": 600}}
    assert load_yaml_config(folder / "config.yaml")["adsync"] == {"winrm_host": "AZURE-NEW", "timeout_seconds": 600}


def test_a_first_settings_save_creates_the_local_file(folder) -> None:
    tracked_before = (folder / "config.yaml").read_text(encoding="utf-8")
    save_editable_updates({"adsync.timeout_seconds": 120}, path=folder / "config.yaml")
    assert (folder / "config.yaml").read_text(encoding="utf-8") == tracked_before
    assert load_config_layers(folder / "config.yaml")[1] == {"adsync": {"timeout_seconds": 120}}


def test_setting_a_key_back_to_the_committed_value_drops_the_override(folder) -> None:
    """The local file keeps only what differs, so a later change to the default reaches this host."""
    _write(folder / "config.local.yaml", {"adsync": {"timeout_seconds": 900}, "server": {"port": 8081}})
    save_editable_updates({"adsync.timeout_seconds": 300}, path=folder / "config.yaml")
    base, local = load_config_layers(folder / "config.yaml")
    assert local == {"server": {"port": 8081}}, "the emptied adsync mapping is removed too"
    assert load_yaml_config(folder / "config.yaml")["adsync"]["timeout_seconds"] == 300


# ---------- scripts/split_local_config.py ----------


def _script():
    path = Path(__file__).resolve().parent.parent / "scripts" / "split_local_config.py"
    spec = importlib.util.spec_from_file_location("split_local_config", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_split_finds_what_differs_and_what_was_deleted() -> None:
    working = deep_merge(BASE, {"server": {"port": 8081}, "new": {"x": 1}})
    working["adsync"] = {"winrm_host": "MVSU-AZURE"}  # timeout_seconds deleted
    overrides, removed = _script().split(BASE, working)
    assert overrides == {"server": {"port": 8081}, "new": {"x": 1}}
    assert removed == ["adsync.timeout_seconds"]


def test_the_script_moves_local_edits_and_restores_the_tracked_file(tmp_path, monkeypatch, capsys) -> None:
    repo = tmp_path / "warden"
    repo.mkdir()
    _write(repo / "config.yaml", BASE)

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q")
    git("-c", "user.email=t@t", "-c", "user.name=t", "add", "config.yaml")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")
    _write(repo / "config.yaml", deep_merge(BASE, {"server": {"host": "10.0.0.10", "port": 8081}}))

    script = _script()
    monkeypatch.setattr(script, "ROOT", repo)
    monkeypatch.setattr("sys.argv", ["split_local_config.py", "--apply"])
    assert script.main() == 0

    assert yaml.safe_load((repo / "config.yaml").read_text()) == BASE  # back to committed
    local = yaml.safe_load((repo / "config.local.yaml").read_text())
    assert local == {"server": {"host": "10.0.0.10", "port": 8081}}
    assert load_yaml_config(repo / "config.yaml")["server"] == {"host": "10.0.0.10", "port": 8081}
    status = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout
    assert "config.yaml" not in status.replace("config.local.yaml", "")


def test_a_formatting_only_difference_is_named_and_restored(tmp_path, monkeypatch, capsys) -> None:
    repo = tmp_path / "warden"
    repo.mkdir()
    (repo / "config.yaml").write_text('subject: "dash \\u2014 here"\n', encoding="utf-8")

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q")
    git("add", "config.yaml")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")
    # What a Settings save does to it: same value, literal character.
    (repo / "config.yaml").write_text('subject: "dash \u2014 here"\n', encoding="utf-8")

    script = _script()
    monkeypatch.setattr(script, "ROOT", repo)
    monkeypatch.setattr("sys.argv", ["split_local_config.py"])
    assert script.main() == 0
    assert "formatting only" in capsys.readouterr().out

    monkeypatch.setattr("sys.argv", ["split_local_config.py", "--apply"])
    assert script.main() == 0
    status = subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout
    assert status.strip() == ""
    assert not (repo / "config.local.yaml").exists()
