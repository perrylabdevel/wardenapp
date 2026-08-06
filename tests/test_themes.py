"""The theme pipeline's contract.

Everything generated (`boot.js`, `manifest.json`) is asserted to be in sync with
the palette files it is built from, and the token list is imported from the
build script rather than restated — it used to exist in four hand-maintained
copies, and `--accent-alt` reached the palette JSON while missing the `:root`
fallback, which left one panel with no colour at all if the boot script did not
run. The copies are gone; these tests are what keeps them gone.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from scripts.build_themes import (
    ACCENT_MIN_GAP,
    CONTRAST_RULES,
    DEFAULT_MODE,
    DEFAULT_PALETTE,
    MODES,
    SEMANTIC_KEYS,
    SEMANTIC_MIN_GAP,
    TOKEN_KEYS,
    contrast_violations,
    load_palettes,
    render,
    render_manifest,
    swatches_for,
)
from scripts.color_tools import contrast_ratio, over, parse_color, perceptual_distance

STATIC_DIR = Path(__file__).resolve().parents[1] / "app" / "static"
THEMES_DIR = STATIC_DIR / "themes"

#: Hex/rgb literals still sitting outside `:root`, mostly in rules the
#: compatibility layer overrides further down. Every one of them is a colour a
#: palette cannot reach. The number only goes down — if a change needs it to go
#: up, the change wants a token instead.
COLOR_LITERAL_BUDGET = 61


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _styles() -> str:
    return (STATIC_DIR / "styles.css").read_text(encoding="utf-8")


def _strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def _root_block(css: str) -> str:
    return css.split(":root {", 1)[1].split("\n}", 1)[0]


def _boot_payload() -> tuple[dict, list[str]]:
    content = (THEMES_DIR / "boot.js").read_text(encoding="utf-8")
    palettes_match = re.search(r"var PALETTES = (.*?);\n  var TOKEN_KEYS", content)
    keys_match = re.search(r"var TOKEN_KEYS = (.*?);\n", content)
    assert palettes_match, "boot.js must embed the palette payload"
    assert keys_match, "boot.js must declare TOKEN_KEYS"
    return json.loads(palettes_match.group(1)), json.loads(keys_match.group(1))


# ---------------------------------------------------------------------------
# palette sources
# ---------------------------------------------------------------------------


def test_every_palette_file_satisfies_the_token_contract() -> None:
    palettes = load_palettes()
    assert palettes, "there must be at least one palette"

    for palette in palettes:
        assert isinstance(palette.get("id"), str) and palette["id"]
        assert isinstance(palette.get("name"), str) and palette["name"]
        for mode in MODES:
            tokens = palette["variants"][mode]
            assert set(tokens) == set(TOKEN_KEYS), (
                f"{palette['id']} variants.{mode} token contract drifted: "
                f"missing={set(TOKEN_KEYS) - set(tokens)}, extra={set(tokens) - set(TOKEN_KEYS)}"
            )
            for key, value in tokens.items():
                assert isinstance(value, str) and value.strip(), (
                    f"{palette['id']} variants.{mode}.{key} must be a non-empty string"
                )


def test_palette_files_do_not_restate_generated_metadata() -> None:
    """`swatches` is derived from the tokens, so a file must not carry its own.

    The manifest and the palette files used to hold separate copies of the name,
    description and swatch list, and nothing compared them.
    """
    for path in THEMES_DIR.glob("*.json"):
        if path.name == "manifest.json":
            continue
        assert "swatches" not in _load_json(path), (
            f"{path.name} must not hand-author swatches — they come from the variants"
        )


# ---------------------------------------------------------------------------
# readability
# ---------------------------------------------------------------------------


def test_every_palette_is_readable() -> None:
    """The gate that makes eight palettes maintainable instead of eight risks.

    `load_palettes` already refuses to build a palette that breaks these, so a
    failure here means someone bypassed the build. The point of asserting it
    again is the message: it names the pair and the ratio.
    """
    problems = [line for palette in load_palettes() for line in contrast_violations(palette)]
    assert not problems, "palette readability:\n  " + "\n  ".join(problems)


def test_the_readability_rules_are_actually_enforced() -> None:
    """A palette with unreadable text must be rejected, not merely measured."""
    palette = {
        "id": "test-unreadable",
        "variants": {
            "dark": {**next(p for p in load_palettes() if p["id"] == DEFAULT_PALETTE)["variants"]["dark"]}
        },
    }
    palette["variants"]["dark"]["text"] = palette["variants"]["dark"]["bg-0"]
    problems = contrast_violations(palette)
    assert any("text on bg-0" in line for line in problems), problems


def test_the_distinguishability_rules_are_actually_enforced() -> None:
    default = next(p for p in load_palettes() if p["id"] == DEFAULT_PALETTE)
    palette = {"id": "test-samey", "variants": {"dark": {**default["variants"]["dark"]}}}
    palette["variants"]["dark"]["warning"] = palette["variants"]["dark"]["success"]
    problems = contrast_violations(palette)
    assert any("success and warning" in line for line in problems), problems


def test_contrast_math_agrees_with_known_values() -> None:
    """Anchor the arithmetic to values anyone can check by hand.

    A contrast routine that is subtly wrong passes every palette and protects
    nothing, so this pins the two ends of the scale and the alpha case.
    """
    assert round(contrast_ratio("#000000", "#ffffff"), 2) == 21.0
    assert round(contrast_ratio("#ffffff", "#ffffff"), 2) == 1.0
    assert round(contrast_ratio("#767676", "#ffffff"), 2) == 4.54  # the classic AA boundary

    # A 50% black veil over white composites to mid-grey, not to black.
    assert over(parse_color("rgba(0, 0, 0, 0.5)"), parse_color("#ffffff")) == (
        127.5,
        127.5,
        127.5,
        1.0,
    )
    # Identical colours are zero apart; blue and yellow are far apart.
    assert perceptual_distance("#38bdf8", "#38bdf8") == 0
    # Blue against yellow is about as far apart as sRGB goes: ΔE ≈ 0.73, an
    # order of magnitude past the 0.09 two status colours have to clear.
    assert perceptual_distance("#0000ff", "#ffff00") > 0.5
    assert perceptual_distance("#38bdf8", "#0ea5e9") < 0.1  # two shades of one hue


def test_readability_thresholds_are_documented_where_they_are_set() -> None:
    """The numbers are a judgement call; they must be defensible in one place."""
    assert len(CONTRAST_RULES) >= 10
    assert SEMANTIC_KEYS == ("success", "warning", "danger")
    assert 0 < ACCENT_MIN_GAP <= SEMANTIC_MIN_GAP


# ---------------------------------------------------------------------------
# generated files
# ---------------------------------------------------------------------------


def test_boot_js_is_generated_from_the_palette_sources() -> None:
    """boot.js is built, not hand-synced.

    A failure here means someone edited a palette without regenerating:
    run `python scripts/build_themes.py`.
    """
    assert (THEMES_DIR / "boot.js").read_text(encoding="utf-8") == render()


def test_the_derived_palettes_match_their_seeds() -> None:
    """The palettes added after Midnight are built from anchors, not typed out.

    Editing one of those files by hand is the failure this catches: the change
    belongs in the seed, or the palette stops being consistent with the family
    and nobody finds out until it is on a screen.
    """
    from scripts.derive_palette import SEEDS, render as render_palette

    for palette_id in SEEDS:
        path = THEMES_DIR / f"{palette_id}.json"
        assert path.exists(), f"{palette_id} is seeded but has no file"
        assert path.read_text(encoding="utf-8") == render_palette(palette_id), (
            f"{palette_id}.json is stale — run: python scripts/derive_palette.py"
        )


def test_the_gallery_offers_a_real_choice() -> None:
    """Both modes, several moods, and an accessibility option that is not a mood."""
    palettes = {p["id"]: p for p in load_palettes()}
    assert len(palettes) >= 8
    assert "warden-contrast" in palettes, "the high-contrast palette is the one nobody may drop"
    for palette in palettes.values():
        assert set(palette["variants"]) == set(MODES)


def test_manifest_is_generated_from_the_palette_sources() -> None:
    assert (THEMES_DIR / "manifest.json").read_text(encoding="utf-8") == render_manifest(
        load_palettes()
    )


def test_boot_payload_matches_palette_sources() -> None:
    boot_palettes, token_keys = _boot_payload()
    assert tuple(token_keys) == TOKEN_KEYS
    for palette in load_palettes():
        assert boot_palettes[palette["id"]] == palette["variants"]


def test_manifest_swatches_are_real_palette_colours() -> None:
    manifest = _load_json(THEMES_DIR / "manifest.json")
    assert manifest["defaultPalette"] == DEFAULT_PALETTE
    assert manifest["defaultMode"] == DEFAULT_MODE

    by_id = {p["id"]: p for p in load_palettes()}
    assert [entry["id"] for entry in manifest["palettes"]] == list(by_id)
    for entry in manifest["palettes"]:
        assert entry["swatches"] == swatches_for(by_id[entry["id"]])


def test_boot_clears_tokens_a_palette_does_not_define() -> None:
    """A partial palette must fall through to :root, not to the last palette applied.

    Custom properties set on documentElement persist across a palette switch, so
    an applyTheme that only ever sets means a missing token silently inherits
    whatever was showing before.
    """
    boot = (THEMES_DIR / "boot.js").read_text(encoding="utf-8")
    assert "removeProperty" in boot


def test_boot_owns_the_defaults_and_applies_before_paint() -> None:
    boot = (THEMES_DIR / "boot.js").read_text(encoding="utf-8")
    for expected in ("defaultPaletteId", "legacyPaletteIds", "storageKey", "readState"):
        assert expected in boot, f"boot.js must expose {expected} for theme-manager.js"
    assert re.search(r"applyTheme\(state\.paletteId", boot), (
        "boot.js must apply the saved palette itself — that is what makes it pre-paint"
    )


def test_index_carries_no_inline_script() -> None:
    """The pre-paint bootstrap moved into boot.js, so the CSP can drop a loosener.

    An inline <script> reappearing here silently requires script-src
    'unsafe-inline' back, and the page would break instead of saying so.
    """
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for tag in re.findall(r"<script\b[^>]*>", html):
        assert "src=" in tag, f"inline script in index.html: {tag}"

    from app.security.settings import DEFAULT_CSP

    script_src = next(d for d in DEFAULT_CSP.split("; ") if d.startswith("script-src"))
    assert "unsafe-inline" not in script_src
    assert "unsafe-eval" not in script_src


# ---------------------------------------------------------------------------
# the :root fallback
# ---------------------------------------------------------------------------


def test_root_fallback_covers_and_matches_the_default_palette() -> None:
    root = _root_block(_styles())
    values = {k: v.strip() for k, v in re.findall(r"--([a-z0-9-]+):\s*([^;]+);", root)}

    default_dark = next(p for p in load_palettes() if p["id"] == DEFAULT_PALETTE)["variants"]["dark"]
    missing = set(TOKEN_KEYS) - set(values)
    assert not missing, f":root is missing a fallback for {sorted(missing)}"
    for key, expected in default_dark.items():
        assert values[key] == expected, (
            f":root --{key} is {values[key]!r}, but {DEFAULT_PALETTE} dark says {expected!r}"
        )


# ---------------------------------------------------------------------------
# the compatibility layer
# ---------------------------------------------------------------------------


def test_compatibility_selectors_cannot_match_a_variant_prefix() -> None:
    """`[class*="text-sky-"]` also matches `hover:text-sky-400`.

    That is how every hover-coloured link in the app came to render its hover
    colour permanently, with !important, beating the utility it stood in for.
    A colour-mapping selector must anchor to the start of the class attribute or
    to a space; only a rule that deliberately handles a variant may name one,
    and it must carry the matching pseudo-class.
    """
    css = _strip_comments(_styles())
    for rule in re.findall(r"[^{}]+\{[^{}]*\}", css):
        selector = rule.split("{", 1)[0]
        for value in re.findall(r'\[class\*="([^"]+)"\]', selector):
            if ":" in value:
                assert ":hover" in selector or ":focus" in selector, (
                    f"variant selector {value!r} must apply only in its own state: {selector.strip()}"
                )
            else:
                assert value.startswith(" "), (
                    f'unanchored [class*="{value}"] also matches hover:/focus: variants — '
                    f'write it as [class^="{value}"], [class*=" {value}"]'
                )


def test_theme_compatibility_layer_covers_legacy_color_utilities() -> None:
    styles = _styles()
    required = (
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
    for selector in required:
        assert selector in styles, f"theme compatibility selector missing: {selector}"


def test_hover_variants_are_restored_deliberately() -> None:
    """Anchoring the mapping rules removes the accidental hover; put it back.

    These are the variants the markup actually uses. Losing one is a link that
    no longer responds to the pointer, which is exactly the bug this file's
    substring selectors used to cause from the other direction.
    """
    styles = _styles()
    for variant in (
        'hover:text-sky-',
        'hover:text-slate-300',
        'hover:bg-slate-',
        'hover:text-amber-',
        'hover:text-rose-',
    ):
        assert f'[class*="{variant}' in styles, f"no hover rule for {variant}"


def test_status_families_read_the_palette() -> None:
    """The families that Phase 1 found still painting fixed midnight colours."""
    styles = _styles()
    expectations = {
        ".summary-badge.status-FAILED": "var(--danger)",
        ".summary-badge.status-DRY_DELETE": "var(--warning)",
        ".summary-badge.status-OU_SUMMARY": "var(--accent)",
        ".summary-badge.status-AD_ONLY": "var(--accent-alt)",
        ".status-FAILED": "var(--danger)",
        ".status-NEEDS_REVIEW": "var(--warning)",
        ".status-EMAIL_SUFFIXED": "var(--accent)",
        ".status-pill-error": "var(--danger)",
    }
    for selector, token in expectations.items():
        match = re.search(re.escape(selector) + r"[^{}]*\{([^{}]*)\}", styles)
        assert match, f"{selector} is gone"
        assert token in match.group(1), f"{selector} should paint with {token}"

    danger_button = re.search(r"\.btn-danger \{([^{}]*)\}", styles)
    assert danger_button and "var(--danger)" in danger_button.group(1), (
        ".btn-danger was the only button ignoring the palette; it must read --danger"
    )


def test_no_new_hardcoded_colors_outside_the_token_block() -> None:
    css = _strip_comments(_styles())
    outside_root = css.replace(_root_block(css), "")
    literals = re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)", outside_root)
    assert len(literals) <= COLOR_LITERAL_BUDGET, (
        f"{len(literals)} hardcoded colour literals outside :root, budget is "
        f"{COLOR_LITERAL_BUDGET}. A colour written here cannot follow a palette — "
        f"use a token or a color-mix of one."
    )


# ---------------------------------------------------------------------------
# the gallery
# ---------------------------------------------------------------------------


def test_palette_gallery_builds_nodes_rather_than_markup() -> None:
    """Palette names and colours must not be concatenated into HTML.

    Harmless while every palette is a file in this repo; script injection into
    an authenticated session the moment one can be named, coloured or imported
    by whoever is using the console.
    """
    source = _strip_comments((STATIC_DIR / "js" / "theme-manager.js").read_text(encoding="utf-8"))
    assert "innerHTML" not in source
    assert "textContent" in source and "createElement" in source


def test_the_editor_covers_every_token_exactly_once() -> None:
    """A token added to the palettes must reach the editor, or it is uneditable.

    `TOKEN_GROUPS` is UI copy — grouping and one-line descriptions — so it lives
    in the JS. What it must not do is disagree with the contract about which
    tokens exist.
    """
    source = (STATIC_DIR / "js" / "theme-editor.js").read_text(encoding="utf-8")
    block = source.split("export const TOKEN_GROUPS = [", 1)[1].split("\n];", 1)[0]
    listed = re.findall(r'\["([a-z0-9-]+)",\s*"', block)

    assert len(listed) == len(set(listed)), "a token appears in two groups"
    assert set(listed) == set(TOKEN_KEYS), (
        f"editor token drift: missing={sorted(set(TOKEN_KEYS) - set(listed))}, "
        f"unknown={sorted(set(listed) - set(TOKEN_KEYS))}"
    )


def test_the_editor_reads_the_readability_rules_from_the_build() -> None:
    """The live meter and the check that refuses a palette are one source.

    The rules are generated into boot.js; the browser must not carry a second
    hand-typed copy that can quietly diverge from what CI enforces.
    """
    boot = (THEMES_DIR / "boot.js").read_text(encoding="utf-8")
    rules = json.loads(re.search(r"var CONTRAST_RULES = (\[.*?\]);\n", boot).group(1))
    assert [tuple(rule) for rule in rules] == [tuple(rule) for rule in CONTRAST_RULES]
    assert json.loads(re.search(r"var SEMANTIC_MIN_GAP = ([0-9.]+);", boot).group(1)) == SEMANTIC_MIN_GAP
    assert json.loads(re.search(r"var ACCENT_MIN_GAP = ([0-9.]+);", boot).group(1)) == ACCENT_MIN_GAP

    for module in ("theme-readability.js", "theme-editor.js"):
        source = (STATIC_DIR / "js" / module).read_text(encoding="utf-8")
        assert "contrastRules" in source or "readabilityReport" in source
        assert "4.5" not in _strip_comments(source), (
            f"{module} appears to hardcode a threshold; read it from boot.js instead"
        )


def test_a_custom_palette_cannot_smuggle_a_value_past_the_boot_script() -> None:
    """Everything in the custom store is attacker-controlled by definition.

    boot.js reads it before first paint and writes the result into inline
    styles, so the validation has to live there and not only in the editor.
    """
    boot = (THEMES_DIR / "boot.js").read_text(encoding="utf-8")
    assert "function isColor(" in boot
    assert "TOKEN_SET[key] && isColor(" in boot, "unknown keys and non-colours must both be dropped"
    assert "theme=reset" in boot, "the escape hatch has to be in the pre-paint script"


def test_dynamic_renderers_use_semantic_theme_classes_for_statuses() -> None:
    for relative_path in ("js/ui.js", "js/name-lookup.js", "js/user-editor.js", "js/app.js"):
        content = (STATIC_DIR / relative_path).read_text(encoding="utf-8")
        assert "feedback-" in content or "theme-text-" in content, (
            f"{relative_path} must use semantic theme presentation classes"
        )
