from __future__ import annotations

import json
import re
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parents[1] / "app" / "static"
THEMES_DIR = STATIC_DIR / "themes"
PALETTE_FILES = ("warden-midnight.json", "mvsu-valley.json")
REQUIRED_TOKEN_KEYS = (
    "bg-0",
    "bg-1",
    "panel",
    "panel-solid",
    "border",
    "border-strong",
    "text",
    "text-dim",
    "text-faint",
    "accent",
    "accent-strong",
    "accent-soft",
    "accent-contrast",
    "accent-alt",
    "success",
    "warning",
    "danger",
    "glow-a",
    "glow-b",
    "header-bg",
    "header-border",
    "sidebar-bg",
    "input-bg",
    "btn-secondary-bg",
    "btn-secondary-hover",
    "selection-bg",
    "selection-text",
    "surface-subtle",
    "surface-hover",
    "table-header-bg",
    "table-sticky-bg",
    "code-bg",
)


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _boot_payload() -> tuple[dict, list[str]]:
    content = (THEMES_DIR / "boot.js").read_text(encoding="utf-8")
    palettes_match = re.search(r"var PALETTES = (.*?);\n  var TOKEN_KEYS", content)
    keys_match = re.search(r"var TOKEN_KEYS = (.*?);\n", content)
    assert palettes_match, "boot.js must embed the palette payload"
    assert keys_match, "boot.js must declare TOKEN_KEYS"
    return json.loads(palettes_match.group(1)), json.loads(keys_match.group(1))


def test_manifest_structure() -> None:
    manifest = _load_json(THEMES_DIR / "manifest.json")
    assert isinstance(manifest.get("palettes"), list)
    assert manifest["palettes"], "manifest must list at least one palette"

    for palette in manifest["palettes"]:
        assert isinstance(palette.get("id"), str) and palette["id"]
        assert isinstance(palette.get("name"), str) and palette["name"]
        assert isinstance(palette.get("swatches"), list) and palette["swatches"]


def test_palette_files_have_complete_theme_contract() -> None:
    manifest = _load_json(THEMES_DIR / "manifest.json")
    manifest_ids = {palette["id"] for palette in manifest["palettes"]}

    for filename in PALETTE_FILES:
        data = _load_json(THEMES_DIR / filename)
        assert data.get("id") == filename.removesuffix(".json")
        assert data["id"] in manifest_ids

        variants = data.get("variants")
        assert isinstance(variants, dict)
        for mode in ("dark", "light"):
            assert mode in variants, f"{filename} missing variants.{mode}"
            tokens = variants[mode]
            assert isinstance(tokens, dict)
            assert set(tokens) == set(REQUIRED_TOKEN_KEYS), (
                f"{filename} variants.{mode} token contract drifted: "
                f"missing={set(REQUIRED_TOKEN_KEYS) - set(tokens)}, "
                f"extra={set(tokens) - set(REQUIRED_TOKEN_KEYS)}"
            )
            for key in REQUIRED_TOKEN_KEYS:
                value = tokens.get(key)
                assert isinstance(value, str) and value, (
                    f"{filename} variants.{mode}.{key} must be a non-empty string"
                )


def test_boot_payload_matches_palette_sources() -> None:
    boot_palettes, token_keys = _boot_payload()
    assert tuple(token_keys) == REQUIRED_TOKEN_KEYS

    for filename in PALETTE_FILES:
        data = _load_json(THEMES_DIR / filename)
        assert boot_palettes[data["id"]] == data["variants"]


def test_boot_js_is_generated_from_the_palette_sources() -> None:
    """boot.js is built, not hand-synced.

    The assertion above catches drift; this one says whose job it is to fix.
    A failure here means someone edited a palette without regenerating.
    """
    from scripts.build_themes import render

    current = (THEMES_DIR / "boot.js").read_text(encoding="utf-8")
    assert current == render(), (
        "boot.js is stale — run: python scripts/build_themes.py"
    )


def test_theme_compatibility_layer_covers_legacy_color_utilities() -> None:
    styles = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    required_selectors = (
        ".theme-text",
        ".theme-text-dim",
        ".theme-text-faint",
        ".theme-accent",
        ".theme-surface-subtle",
        ".theme-surface-code",
        ".theme-border",
        ".feedback-success",
        ".feedback-warning",
        ".feedback-danger",
        ".feedback-info",
        ".settings-group { background: var(--surface-subtle); }",
        "table thead th { background: var(--table-header-bg);",
    )
    for selector in required_selectors:
        assert selector in styles, f"theme compatibility selector missing: {selector}"


def test_dynamic_renderers_use_semantic_theme_classes_for_statuses() -> None:
    for relative_path in (
        "js/ui.js",
        "js/name-lookup.js",
        "js/user-editor.js",
        "js/app.js",
    ):
        content = (STATIC_DIR / relative_path).read_text(encoding="utf-8")
        assert "feedback-" in content or "theme-text-" in content, (
            f"{relative_path} must use semantic theme presentation classes"
        )
