#!/usr/bin/env python3
"""Derive the built-in palettes added after Warden Midnight from a short seed.

A palette is 32 tokens in two modes, and most of them are not decisions — they
are the same relationships every time: a panel is the panel surface at 72%, a
border is the neutral line colour at 12%, the accent's soft wash is the accent
at 12%. Writing 64 values by hand per palette is how a set of palettes stops
looking like one family, and it is a lot of places for a typo that only shows up
on one screen in one mode.

So each palette here is 18 anchors per mode and a rule set. The rules were
derived from Warden Midnight — feed them Midnight's anchors and they reproduce
its file — which is what makes "structurally consistent with the default" a
property rather than an intention.

The two originals are not listed here. Warden Midnight predates the recipe and
MVSU Valley answers to a brand book rather than to a formula; both stay
hand-authored, and both are still held to the contrast rules in
`tests/test_themes.py`.

Usage:
  python scripts/derive_palette.py            # write the derived palette files
  python scripts/derive_palette.py --check    # exit 1 if any is out of date
  python scripts/derive_palette.py --audit    # print the contrast/distance table
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from scripts.color_tools import contrast_ratio, perceptual_distance, with_alpha

THEMES_DIR = Path(__file__).resolve().parents[1] / "app" / "static" / "themes"

# ---------------------------------------------------------------------------
# the rules
# ---------------------------------------------------------------------------

#: Alphas that differ between the modes. A dark panel wants to let the backdrop
#: through; a light one mostly wants to sit on it.
MODE_ALPHAS = {
    "dark": {"panel": 0.72, "border": 0.12, "border_strong": 0.22, "glow_a": 0.10, "glow_b": 0.08, "selection": 0.28},
    "light": {"panel": 0.88, "border": 0.18, "border_strong": 0.28, "glow_a": 0.08, "glow_b": 0.06, "selection": 0.22},
}

#: Anchor names every seed must provide, per mode.
ANCHORS = (
    "bg0",          # the page
    "bg1",          # the second surface: table headers, the backdrop gradient
    "shade",        # the deepest surface, used translucently for chrome
    "panelSolid",   # panels, popovers, dialogs
    "surface",      # the resting fill of secondary controls
    "surfaceHi",    # the same, hovered
    "line",         # the neutral borders are struck from
    "lineSoft",     # the lighter line under the header
    "text",
    "textDim",
    "textFaint",
    "accent",
    "accentStrong",
    "accentContrast",  # what can be read *on* the accent
    "accentAlt",
    "glowB",        # the second backdrop glow, always the cooler of the two
    "success",
    "warning",
    "danger",
    "selectionText",
)


def derive(anchors: dict[str, str], mode: str) -> dict[str, str]:
    a, alpha = anchors, MODE_ALPHAS[mode]
    tokens = {
        "bg-0": a["bg0"],
        "bg-1": a["bg1"],
        "panel": with_alpha(a["panelSolid"], alpha["panel"]),
        "panel-solid": a["panelSolid"],
        "border": with_alpha(a["line"], alpha["border"]),
        "border-strong": with_alpha(a["line"], alpha["border_strong"]),
        "text": a["text"],
        "text-dim": a["textDim"],
        "text-faint": a["textFaint"],
        "accent": a["accent"],
        "accent-strong": a["accentStrong"],
        "accent-soft": with_alpha(a["accent"], 0.12),
        "accent-contrast": a["accentContrast"],
        "accent-alt": a["accentAlt"],
        "success": a["success"],
        "warning": a["warning"],
        "danger": a["danger"],
        "glow-a": with_alpha(a["accent"], alpha["glow_a"]),
        "glow-b": with_alpha(a["glowB"], alpha["glow_b"]),
        "selection-bg": with_alpha(a["accent"], alpha["selection"]),
        "selection-text": a["selectionText"],
    }
    if mode == "dark":
        tokens.update(
            {
                "header-bg": with_alpha(a["shade"], 0.60),
                "header-border": with_alpha(a["surface"], 0.80),
                "sidebar-bg": with_alpha(a["shade"], 0.30),
                "input-bg": with_alpha(a["bg0"], 0.60),
                "btn-secondary-bg": with_alpha(a["surface"], 0.60),
                "btn-secondary-hover": with_alpha(a["surfaceHi"], 0.70),
                "surface-subtle": with_alpha(a["surface"], 0.38),
                "surface-hover": with_alpha(a["surfaceHi"], 0.62),
                "table-header-bg": with_alpha(a["bg1"], 0.96),
                "table-sticky-bg": with_alpha(a["bg1"], 0.98),
                "code-bg": with_alpha(a["shade"], 0.80),
            }
        )
    else:
        tokens.update(
            {
                "header-bg": with_alpha(a["panelSolid"], 0.85),
                "header-border": with_alpha(a["lineSoft"], 0.35),
                "sidebar-bg": with_alpha(a["bg0"], 0.75),
                "input-bg": with_alpha(a["panelSolid"], 0.90),
                "btn-secondary-bg": with_alpha(a["bg1"], 0.90),
                "btn-secondary-hover": with_alpha(a["surfaceHi"], 0.95),
                "surface-subtle": with_alpha(a["bg1"], 0.72),
                "surface-hover": with_alpha(a["surfaceHi"], 0.82),
                "table-header-bg": with_alpha(a["bg0"], 0.97),
                "table-sticky-bg": with_alpha(a["shade"], 0.99),
                "code-bg": with_alpha(a["bg1"], 0.90),
            }
        )
    return tokens


# ---------------------------------------------------------------------------
# the seeds
# ---------------------------------------------------------------------------

SEEDS: dict[str, dict] = {
    "warden-graphite": {
        "name": "Graphite",
        "description": "Neutral greys with a soft blue accent — the low-chroma option",
        "order": 30,
        "dark": dict(
            bg0="#0c0d0f", bg1="#131519", shade="#08090b", panelSolid="#17191d",
            surface="#24272d", surfaceHi="#343841", line="#9aa1ab", lineSoft="#9aa1ab",
            text="#e8eaed", textDim="#9aa1ab", textFaint="#6d737c",
            accent="#7aa2f7", accentStrong="#5b86e0", accentContrast="#050b19", accentAlt="#c3a6e8",
            glowB="#7c6bd6", success="#6fd3a3", warning="#e6c15c", danger="#f09a9a",
            selectionText="#f5f6f7",
        ),
        "light": dict(
            bg0="#f4f5f6", bg1="#e7e9eb", shade="#fbfbfc", panelSolid="#ffffff",
            surface="#e7e9eb", surfaceHi="#ced2d7", line="#6b7280", lineSoft="#9aa1ab",
            text="#16181c", textDim="#4a4f57", textFaint="#6b7280",
            accent="#2b5fb8", accentStrong="#1f4a94", accentContrast="#f8fafc", accentAlt="#6b3fa8",
            glowB="#7c6bd6", success="#0d7350", warning="#9a5406", danger="#c22a2a",
            selectionText="#16181c",
        ),
    },
    "warden-harbor": {
        "name": "Harbor",
        "description": "Desaturated blue-grey and frost — softer contrast than Midnight",
        "order": 40,
        "dark": dict(
            bg0="#10161d", bg1="#171f28", shade="#0b0f14", panelSolid="#1c2530",
            surface="#2a3644", surfaceHi="#3b4a5c", line="#93a3b5", lineSoft="#93a3b5",
            text="#e3ebf2", textDim="#9db0c2", textFaint="#6f8093",
            accent="#88c0d0", accentStrong="#6aa8ba", accentContrast="#08181e", accentAlt="#c39ac0",
            glowB="#5e81ac", success="#9ed194", warning="#ebcb8b", danger="#eb9aa2",
            selectionText="#f2f7fa",
        ),
        "light": dict(
            bg0="#eef2f5", bg1="#dfe6ec", shade="#f7f9fb", panelSolid="#ffffff",
            surface="#dfe6ec", surfaceHi="#c4d0da", line="#5d7285", lineSoft="#93a3b5",
            text="#12202b", textDim="#3d5566", textFaint="#5d7285",
            accent="#0e7490", accentStrong="#0b5c73", accentContrast="#f0fdff", accentAlt="#8a4f7d",
            glowB="#5e81ac", success="#1a7548", warning="#95590a", danger="#b23a48",
            selectionText="#12202b",
        ),
    },
    "warden-ember": {
        "name": "Ember",
        "description": "Warm sepia dark and paper-cream light — the only warm light mode",
        "order": 50,
        "dark": dict(
            bg0="#16110d", bg1="#1e1712", shade="#0f0b08", panelSolid="#241c15",
            surface="#33281e", surfaceHi="#46372a", line="#b8a08a", lineSoft="#b8a08a",
            text="#f3e9df", textDim="#c3ae99", textFaint="#94806d",
            accent="#f0885f", accentStrong="#d96a41", accentContrast="#220d04", accentAlt="#cfa3d8",
            glowB="#b5652c", success="#a3c987", warning="#e8c15a", danger="#ef9ba6",
            selectionText="#fdf6ee",
        ),
        "light": dict(
            bg0="#faf5ee", bg1="#f0e7da", shade="#fdfbf7", panelSolid="#fffdf9",
            surface="#f0e7da", surfaceHi="#ddcfbb", line="#7a6650", lineSoft="#b8a08a",
            text="#2a1f16", textDim="#5c4a38", textFaint="#7a6650",
            accent="#b1401e", accentStrong="#8e3115", accentContrast="#fffaf2", accentAlt="#7a4a8c",
            glowB="#b5652c", success="#2f6b34", warning="#8a6410", danger="#a51d3f",
            selectionText="#2a1f16",
        ),
    },
    "warden-indigo": {
        "name": "Indigo Dusk",
        "description": "Midnight's cooler sibling — indigo surfaces, violet accent",
        "order": 60,
        "dark": dict(
            bg0="#0b0a18", bg1="#12102a", shade="#06050f", panelSolid="#171436",
            surface="#241f4d", surfaceHi="#342c6b", line="#a5a0c8", lineSoft="#a5a0c8",
            text="#eae8f7", textDim="#a5a0c8", textFaint="#7a74a0",
            accent="#a78bfa", accentStrong="#8b5cf6", accentContrast="#140828", accentAlt="#f0abfc",
            glowB="#d946ef", success="#6ee7b7", warning="#fcd34d", danger="#fca5a5",
            selectionText="#f5f3ff",
        ),
        "light": dict(
            bg0="#f5f3fb", bg1="#e9e5f6", shade="#fbfaff", panelSolid="#ffffff",
            surface="#e9e5f6", surfaceHi="#d3cbec", line="#6b6394", lineSoft="#a5a0c8",
            text="#16123a", textDim="#443c78", textFaint="#6b6394",
            accent="#6d28d9", accentStrong="#5b21b6", accentContrast="#faf5ff", accentAlt="#a21caf",
            glowB="#d946ef", success="#047857", warning="#a35a06", danger="#be123c",
            selectionText="#16123a",
        ),
    },
    "warden-console": {
        "name": "Console",
        "description": "Near-black with a phosphor green accent, for operators who live in one",
        "order": 70,
        "dark": dict(
            bg0="#050705", bg1="#0a0f0a", shade="#020402", panelSolid="#0d140d",
            surface="#172119", surfaceHi="#243226", line="#8fae95", lineSoft="#8fae95",
            text="#d8f2dc", textDim="#8fae95", textFaint="#64806a",
            accent="#4ade80", accentStrong="#22c55e", accentContrast="#03180a", accentAlt="#67e8f9",
            glowB="#22d3ee", success="#5eead4", warning="#fbbf24", danger="#fb7185",
            selectionText="#f0fff4",
        ),
        "light": dict(
            bg0="#f2f5f2", bg1="#e4eae5", shade="#fafcfa", panelSolid="#ffffff",
            surface="#e4eae5", surfaceHi="#c8d4ca", line="#4f6354", lineSoft="#8fae95",
            text="#0b1a0e", textDim="#314736", textFaint="#4f6354",
            accent="#15803d", accentStrong="#0f6330", accentContrast="#f0fff4", accentAlt="#0e7490",
            glowB="#22d3ee", success="#0f766e", warning="#a35a06", danger="#b91c1c",
            selectionText="#0b1a0e",
        ),
    },
    "warden-contrast": {
        "name": "High Contrast",
        "description": "Maximum separation for low vision and bright rooms — every pair clears AAA",
        "order": 80,
        "dark": dict(
            bg0="#000000", bg1="#0a0a0a", shade="#000000", panelSolid="#121212",
            surface="#1f1f1f", surfaceHi="#333333", line="#d4d4d4", lineSoft="#d4d4d4",
            text="#ffffff", textDim="#e0e0e0", textFaint="#b0b0b0",
            accent="#66d9ff", accentStrong="#33ccff", accentContrast="#000000", accentAlt="#d9a6ff",
            glowB="#b366ff", success="#5eff9f", warning="#ffd633", danger="#ff8f8f",
            selectionText="#ffffff",
        ),
        "light": dict(
            bg0="#ffffff", bg1="#f0f0f0", shade="#ffffff", panelSolid="#ffffff",
            surface="#f0f0f0", surfaceHi="#d9d9d9", line="#333333", lineSoft="#666666",
            text="#000000", textDim="#262626", textFaint="#4d4d4d",
            accent="#0047b3", accentStrong="#003380", accentContrast="#ffffff", accentAlt="#6b00b3",
            glowB="#b366ff", success="#005c2b", warning="#7a4200", danger="#a30000",
            selectionText="#ffffff",
        ),
    },
}


def build(palette_id: str) -> dict:
    seed = SEEDS[palette_id]
    for mode in ("dark", "light"):
        missing = set(ANCHORS) - set(seed[mode])
        if missing:
            raise SystemExit(f"{palette_id} {mode} seed is missing anchors: {sorted(missing)}")
    return {
        "id": palette_id,
        "name": seed["name"],
        "description": seed["description"],
        "source": "builtin",
        "order": seed["order"],
        "variants": {mode: derive(seed[mode], mode) for mode in ("dark", "light")},
    }


def render(palette_id: str) -> str:
    return json.dumps(build(palette_id), indent=2) + "\n"


# ---------------------------------------------------------------------------
# the audit table (the same checks tests/test_themes.py enforces)
# ---------------------------------------------------------------------------


def audit(variants: dict[str, dict[str, str]]) -> str:
    lines = []
    for mode, tokens in variants.items():
        base = tokens["bg-0"]
        ratio = lambda f, b: contrast_ratio(tokens[f], tokens[b], base)  # noqa: E731
        gap = lambda f, s: perceptual_distance(tokens[f], tokens[s], base)  # noqa: E731
        lines.append(
            f"  {mode:<5} text/panel {ratio('text', 'panel'):5.2f}  dim {ratio('text-dim', 'panel'):5.2f}"
            f"  faint {ratio('text-faint', 'panel'):5.2f}  on-accent {ratio('accent-contrast', 'accent'):5.2f}"
            f"  acc {ratio('accent', 'panel'):5.2f}  ok {ratio('success', 'panel'):5.2f}"
            f"  warn {ratio('warning', 'panel'):5.2f}  err {ratio('danger', 'panel'):5.2f}"
        )
        lines.append(
            f"        ΔE  acc/ok {gap('accent', 'success'):.3f}  acc/warn {gap('accent', 'warning'):.3f}"
            f"  acc/err {gap('accent', 'danger'):.3f}  ok/warn {gap('success', 'warning'):.3f}"
            f"  ok/err {gap('success', 'danger'):.3f}  warn/err {gap('warning', 'danger'):.3f}"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify the files match their seeds.")
    parser.add_argument("--audit", action="store_true", help="Print the contrast/distance table.")
    args = parser.parse_args()

    if args.audit:
        for palette_id in SEEDS:
            print(palette_id)
            print(audit(build(palette_id)["variants"]))
        for palette_id in ("warden-midnight", "mvsu-valley"):
            print(f"{palette_id} (hand-authored)")
            data = json.loads((THEMES_DIR / f"{palette_id}.json").read_text(encoding="utf-8"))
            print(audit(data["variants"]))
        return 0

    stale = []
    for palette_id in SEEDS:
        target = THEMES_DIR / f"{palette_id}.json"
        generated = render(palette_id)
        if args.check:
            current = target.read_text(encoding="utf-8") if target.exists() else ""
            if current != generated:
                stale.append(target.name)
            continue
        target.write_text(generated, encoding="utf-8")
        print(f"wrote {target}")

    if args.check:
        if stale:
            print(
                f"{', '.join(stale)} out of date — run: python scripts/derive_palette.py",
                file=sys.stderr,
            )
            return 1
        print("derived palettes are up to date")
    else:
        print("now run: python scripts/build_themes.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
