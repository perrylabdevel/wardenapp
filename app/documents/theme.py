"""Design tokens for generated MVSU documents.

Values here are lifted from the approved OIT design: a deep green masthead,
Source Serif headings, Public Sans body copy, and IBM Plex Mono for anything a
student has to type exactly. Keeping them in one module means the PDF, and
anything added later, stay visually identical without re-deriving the palette.

Fonts are vendored under ``fonts/``. All three families are open source:
Public Sans (OFL, US Web Design System), IBM Plex Mono (OFL, IBM), and
Source Serif 4 (OFL, Adobe). If registration fails for any reason the module
falls back to the PDF base-14 fonts so document generation never breaks — the
layout survives, only the typography degrades.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger("warden.documents")

FONT_DIR = Path(__file__).resolve().parent / "fonts"
ASSET_DIR = Path(__file__).resolve().parent / "assets"

#: Institutional lockup: monogram, banner, and wordmark, white-on-transparent
#: so it sits directly on the masthead green.
LOGO_PATH = ASSET_DIR / "mvsu-logo.png"
#: Drawn size in points, preserving the asset's 4.516 aspect ratio.
LOGO_WIDTH = 180.8
LOGO_HEIGHT = 40.0


def logo_available() -> bool:
    return LOGO_PATH.is_file()


# ---------------------------------------------------------------------------
# palette
# ---------------------------------------------------------------------------


class Palette:
    """Colours sampled from the approved design."""

    #: Masthead and primary brand green.
    BRAND = "#006F3C"
    #: Accent green for section numerals and inline emphasis.
    ACCENT = "#1F8A52"
    #: Headings — near-black with a green cast.
    HEADING = "#132F1F"
    #: Body copy — warm dark grey, deliberately not pure black.
    BODY = "#3A3C36"
    #: Secondary copy, captions, helper text.
    MUTED = "#6A796F"
    #: Callout panel fill.
    TINT = "#E9F2EC"
    #: Callout panel header strip.
    TINT_STRONG = "#E1E9E3"
    #: Panel borders.
    BORDER = "#CFE0D5"
    #: Hairline under a panel header strip.
    BORDER_SOFT = "#D8E7DD"
    #: Warm hairline used for section rules on white.
    RULE = "#EBE9E3"
    WHITE = "#FFFFFF"


# ---------------------------------------------------------------------------
# fonts
# ---------------------------------------------------------------------------

# Logical name -> (vendored file, base-14 fallback)
_FONT_FILES: dict[str, tuple[str, str]] = {
    "Sans": ("PublicSans-Regular.ttf", "Helvetica"),
    "Sans-Medium": ("PublicSans-Medium.ttf", "Helvetica"),
    "Sans-SemiBold": ("PublicSans-SemiBold.ttf", "Helvetica-Bold"),
    "Sans-Bold": ("PublicSans-Bold.ttf", "Helvetica-Bold"),
    "Serif": ("SourceSerif4-Text.ttf", "Times-Roman"),
    "Mono": ("IBMPlexMono-Regular.ttf", "Courier"),
    "Mono-Medium": ("IBMPlexMono-Medium.ttf", "Courier"),
    "Mono-SemiBold": ("IBMPlexMono-SemiBold.ttf", "Courier-Bold"),
}

_resolved: dict[str, str] | None = None


def register_fonts() -> dict[str, str]:
    """Register the vendored fonts, returning logical name -> usable font name.

    Idempotent and safe to call per document. A missing or unreadable font
    degrades to its base-14 fallback rather than raising, because a plain-looking
    credential sheet is better than no credential sheet.
    """
    global _resolved
    if _resolved is not None:
        return _resolved

    resolved: dict[str, str] = {}
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
    except ImportError:  # pragma: no cover - reportlab absence handled upstream
        _resolved = {name: fallback for name, (_, fallback) in _FONT_FILES.items()}
        return _resolved

    registered = set(pdfmetrics.getRegisteredFontNames())
    for logical, (filename, fallback) in _FONT_FILES.items():
        internal = f"MVSU-{logical}"
        if internal in registered:
            resolved[logical] = internal
            continue
        path = FONT_DIR / filename
        try:
            pdfmetrics.registerFont(TTFont(internal, str(path)))
            resolved[logical] = internal
        except Exception as exc:
            logger.warning("Falling back to %s for %s (%s): %s", fallback, logical, path.name, exc)
            resolved[logical] = fallback

    _resolved = resolved
    return resolved


def fonts_available() -> bool:
    """True when every vendored font file is present on disk."""
    return all((FONT_DIR / filename).is_file() for filename, _ in _FONT_FILES.values())


# ---------------------------------------------------------------------------
# type scale
# ---------------------------------------------------------------------------


class Type:
    """Sizes and leading, in points, matching the approved design."""

    # Masthead
    EYEBROW = 9.6
    EYEBROW_TRACKING = 1.7
    TITLE = 28.8
    TITLE_LEADING = 32.0
    LEAD = 11.6
    LEAD_LEADING = 17.6

    # Sections
    SECTION_NUMBER = 10.4
    SECTION_TITLE = 18.4
    BODY = 11.0
    BODY_LEADING = 16.0
    SMALL = 9.6
    SMALL_LEADING = 13.5

    # Credential fields
    FIELD_LABEL = 8.4
    FIELD_LABEL_TRACKING = 0.7
    FIELD_VALUE = 11.2
    CAPTION = 9.6


class Layout:
    """Page geometry, in points, for US Letter."""

    PAGE_WIDTH = 612.0
    PAGE_HEIGHT = 792.0

    #: The design sits on a card inset from the page edge.
    CARD_INSET_X = 18.0
    CARD_INSET_Y = 40.0

    #: Content margin, measured from the page edge.
    MARGIN = 69.2
    CONTENT_WIDTH = PAGE_WIDTH - (MARGIN * 2)

    #: Deep green masthead height on page one.
    MASTHEAD_HEIGHT = 243.2

    #: Rounded-panel corner radius and header-strip height.
    PANEL_RADIUS = 8.0
    PANEL_STRIP = 32.0
