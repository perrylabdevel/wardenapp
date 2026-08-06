"""Colour arithmetic shared by the theme build and its tests.

Enough of it to answer two questions about a palette: can this text be read on
that surface, and are these two status colours far enough apart that a badge row
means anything. Both are cheap to check and expensive to discover on a screen in
a dark office, which is why they are a build step rather than a review note.

No dependency, by design — `scripts/build_themes.py` runs before anything is
installed, and the swatch editor will mirror these same routines in JavaScript.
"""

from __future__ import annotations

import re

RGBA = tuple[float, float, float, float]

_HEX = re.compile(r"^#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_FUNC = re.compile(r"^rgba?\(([^)]*)\)$")


def parse_color(value: str) -> RGBA:
    """`#rgb`, `#rgba`, `#rrggbb`, `#rrggbbaa`, `rgb()`, `rgba()` -> 0-255 + alpha 0-1."""
    text = value.strip()

    if _HEX.match(text):
        digits = text[1:]
        if len(digits) in (3, 4):
            digits = "".join(ch * 2 for ch in digits)
        channels = [int(digits[i : i + 2], 16) for i in range(0, len(digits), 2)]
        r, g, b = channels[:3]
        alpha = channels[3] / 255 if len(channels) == 4 else 1.0
        return (float(r), float(g), float(b), alpha)

    func = _FUNC.match(text)
    if func:
        parts = [p.strip() for p in func.group(1).replace("/", " ").replace(",", " ").split()]
        if len(parts) not in (3, 4):
            raise ValueError(f"cannot parse colour: {value!r}")
        numbers = [float(p[:-1]) * 255 / 100 if p.endswith("%") else float(p) for p in parts[:3]]
        alpha = 1.0
        if len(parts) == 4:
            raw = parts[3]
            alpha = float(raw[:-1]) / 100 if raw.endswith("%") else float(raw)
        return (numbers[0], numbers[1], numbers[2], alpha)

    raise ValueError(f"cannot parse colour: {value!r}")


def over(foreground: RGBA, background: RGBA) -> RGBA:
    """Composite `foreground` onto `background` — source-over, as the browser does.

    Half the palette carries alpha (`panel`, `surface-subtle`, `accent-soft`),
    so a contrast check that ignored it would be measuring a colour nothing
    renders.
    """
    fr, fg, fb, fa = foreground
    br, bg, bb, ba = background
    alpha = fa + ba * (1 - fa)
    if alpha == 0:
        return (0.0, 0.0, 0.0, 0.0)
    mix = lambda f, b: (f * fa + b * ba * (1 - fa)) / alpha  # noqa: E731
    return (mix(fr, br), mix(fg, bg), mix(fb, bb), alpha)


def _linear(channel: float) -> float:
    c = channel / 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(color: RGBA) -> float:
    r, g, b, _ = color
    return 0.2126 * _linear(r) + 0.7152 * _linear(g) + 0.0722 * _linear(b)


def contrast_ratio(foreground: str, background: str, base: str | None = None) -> float:
    """WCAG 2.1 contrast, compositing both colours onto an opaque base first.

    `base` is the surface everything ultimately sits on — the palette's `bg-0` —
    so a translucent panel is measured as it actually appears rather than as the
    colour written in the file.
    """
    floor = parse_color(base) if base else (255.0, 255.0, 255.0, 1.0)
    back = over(parse_color(background), floor)
    front = over(parse_color(foreground), back)
    light, dark = sorted((relative_luminance(front), relative_luminance(back)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


# ---------------------------------------------------------------------------
# perceptual distance
# ---------------------------------------------------------------------------


def _oklab(color: RGBA) -> tuple[float, float, float]:
    r, g, b = (_linear(c) for c in color[:3])
    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b  # noqa: E741
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l_, m_, s_ = (v ** (1 / 3) if v > 0 else -((-v) ** (1 / 3)) for v in (l, m, s))
    return (
        0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
        1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
        0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_,
    )


def perceptual_distance(first: str, second: str, base: str | None = None) -> float:
    """OKLab ΔE between two colours as rendered on `base`.

    Euclidean RGB distance would call a dim red and a bright red further apart
    than a green and a blue; OKLab is close enough to how an eye ranks them that
    a single threshold means the same thing in every palette.
    """
    floor = parse_color(base) if base else (255.0, 255.0, 255.0, 1.0)
    a = _oklab(over(parse_color(first), floor))
    b = _oklab(over(parse_color(second), floor))
    return sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5


def format_rgba(color: RGBA) -> str:
    r, g, b, a = color
    if a >= 1:
        return "#%02x%02x%02x" % (round(r), round(g), round(b))
    return f"rgba({round(r)}, {round(g)}, {round(b)}, {round(a, 4):g})"


def with_alpha(value: str, alpha: float) -> str:
    r, g, b, _ = parse_color(value)
    return format_rgba((r, g, b, alpha))
