"""A Settings save must not rewrite config.yaml when no setting changed.

The Settings page saves through ruamel.yaml, which writes some values in its
own form — an escaped "\\u2014" in a quoted string comes back as the literal
em-dash. With the tracked file in the other form, every save left a one-line
"local change" on the server that blocked the next `git pull`, though no
setting differed. Keeping the tracked file in the form a save produces makes a
save of unchanged settings a no-op on disk.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from app.config_store import save_yaml_config

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("name", ["config.yaml", "config.example.yaml"])
def test_saving_unchanged_settings_leaves_the_file_byte_for_byte(tmp_path, name) -> None:
    source = ROOT / name
    copy = tmp_path / name
    copy.write_bytes(source.read_bytes())
    save_yaml_config(yaml.safe_load(copy.read_text(encoding="utf-8")), copy)
    before = source.read_text(encoding="utf-8").splitlines()
    after = copy.read_text(encoding="utf-8").splitlines()
    changed = [(b, a) for b, a in zip(before, after) if b != a]
    assert before == after, (
        f"A Settings save rewrites {name} even with no setting changed — on a server that is a "
        f"local change blocking the next git pull. Commit the file in the saved form: {changed[:3]}"
    )
