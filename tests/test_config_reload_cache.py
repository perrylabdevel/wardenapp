"""`reload_config` keeps its promise without paying for it every call.

Every read path in the app reloads the config so two services answering one
request cannot disagree about what it says. Parsing `config.yaml` costs ~43 ms,
which nothing noticed until quick search started calling it twice per keystroke
and turned a 3 ms lookup into an 89 ms one — the reload was 96% of it.

So the parse is cached against the file's identity on disk. These tests pin both
halves of that: it must not re-parse an unchanged file, and it must not serve a
stale one. The second is the dangerous direction — a settings save that appears
not to have taken effect is far worse than a slow search.
"""

from __future__ import annotations

import app.services.base as base
from app.services.base import ConfigBackedService, clear_config_cache


class _Service(ConfigBackedService):
    keeps_audit_log = False


def _write(path, marker: str) -> None:
    path.write_text(f"ad:\n  base_dn: DC=mvsu,DC=edu\nmarker: {marker}\n", encoding="utf-8")


def _point_at(monkeypatch, tmp_path):
    config = tmp_path / "config.yaml"
    monkeypatch.setattr(base, "project_root", lambda: tmp_path)
    clear_config_cache()
    return config


def test_an_unchanged_config_is_parsed_once(monkeypatch, tmp_path) -> None:
    config = _point_at(monkeypatch, tmp_path)
    _write(config, "first")

    parses = []
    real = base.load_yaml_config
    monkeypatch.setattr(base, "load_yaml_config", lambda path: (parses.append(path), real(path))[1])

    service = _Service()
    for _ in range(5):
        service.reload_config()

    assert service.config["marker"] == "first"
    assert len(parses) == 1, f"config.yaml was parsed {len(parses)} times"


def test_a_saved_change_is_picked_up_on_the_next_read(monkeypatch, tmp_path) -> None:
    config = _point_at(monkeypatch, tmp_path)
    _write(config, "first")

    service = _Service()
    assert service.config["marker"] == "first"

    _write(config, "second")
    service.reload_config()
    assert service.config["marker"] == "second"


def test_a_change_that_keeps_the_same_size_is_still_seen(monkeypatch, tmp_path) -> None:
    """Same length, different content — the mtime has to carry it."""
    config = _point_at(monkeypatch, tmp_path)
    _write(config, "aaaa")

    service = _Service()
    assert service.config["marker"] == "aaaa"

    _write(config, "bbbb")
    service.reload_config()
    assert service.config["marker"] == "bbbb"


def test_two_services_see_the_same_config_object_but_not_the_same_dict(monkeypatch, tmp_path) -> None:
    """A cached dict handed out twice is a dict two services can edit under each other."""
    config = _point_at(monkeypatch, tmp_path)
    _write(config, "shared")

    one, two = _Service(), _Service()
    assert one.config == two.config
    assert one.config is not two.config

    one.config["marker"] = "mutated"
    two.reload_config()
    assert two.config["marker"] == "shared"


def test_a_missing_config_still_raises_rather_than_serving_a_ghost(monkeypatch, tmp_path) -> None:
    config = _point_at(monkeypatch, tmp_path)
    _write(config, "first")
    _Service()

    config.unlink()
    try:
        _Service()
    except Exception:
        return
    raise AssertionError("a missing config.yaml must not resolve from the cache")
