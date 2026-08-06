/**
 * Colour arithmetic for the swatch editor — the browser half of
 * `scripts/color_tools.py`, and deliberately the same routines.
 *
 * Two jobs:
 *
 * * **parse or reject.** A value that does not parse never reaches the DOM and
 *   never reaches storage. The editor's text field is the authoritative input
 *   because `<input type="color">` cannot express alpha, and half of this
 *   palette carries alpha — a translucent panel is the whole reason surfaces
 *   layer the way they do.
 * * **measure.** WCAG contrast and OKLab distance, so the editor can say
 *   whether what someone just typed can still be read, using the same numbers
 *   the build uses to refuse a palette.
 */

const HEX = /^#[0-9a-f]+$/i;
const FUNC = /^rgba?\(([^)]*)\)$/i;

/** `{r, g, b, a}` with r/g/b in 0-255 and a in 0-1, or null if it is not a colour. */
export function parseColor(value) {
  if (typeof value !== "string") return null;
  const text = value.trim();

  if (text.charAt(0) === "#") {
    if (!HEX.test(text) || ![4, 5, 7, 9].includes(text.length)) return null;
    let digits = text.slice(1);
    if (digits.length <= 4) digits = digits.split("").map((c) => c + c).join("");
    const bytes = [];
    for (let i = 0; i < digits.length; i += 2) bytes.push(parseInt(digits.slice(i, i + 2), 16));
    return { r: bytes[0], g: bytes[1], b: bytes[2], a: bytes.length === 4 ? bytes[3] / 255 : 1 };
  }

  const func = FUNC.exec(text);
  if (!func) return null;
  const parts = func[1].replace(/\//g, " ").replace(/,/g, " ").trim().split(/\s+/);
  if (parts.length !== 3 && parts.length !== 4) return null;
  const channel = (part) => {
    const number = parseFloat(part);
    if (!Number.isFinite(number)) return null;
    return part.endsWith("%") ? (number * 255) / 100 : number;
  };
  const rgb = parts.slice(0, 3).map(channel);
  if (rgb.some((c) => c === null)) return null;
  let alpha = 1;
  if (parts.length === 4) {
    const raw = parts[3];
    const number = parseFloat(raw);
    if (!Number.isFinite(number)) return null;
    alpha = raw.endsWith("%") ? number / 100 : number;
  }
  return {
    r: clamp(rgb[0], 0, 255),
    g: clamp(rgb[1], 0, 255),
    b: clamp(rgb[2], 0, 255),
    a: clamp(alpha, 0, 1),
  };
}

function clamp(value, low, high) {
  return Math.min(high, Math.max(low, value));
}

export function isColor(value) {
  return parseColor(value) !== null;
}

const hex2 = (value) => Math.round(clamp(value, 0, 255)).toString(16).padStart(2, "0");

/** `#rrggbb` when opaque, `rgba(...)` when not — matching how the palettes are written. */
export function formatColor({ r, g, b, a }) {
  if (a >= 1) return `#${hex2(r)}${hex2(g)}${hex2(b)}`;
  return `rgba(${Math.round(r)}, ${Math.round(g)}, ${Math.round(b)}, ${Number(a.toFixed(4))})`;
}

/** The opaque part, for the colour well, which cannot show alpha. */
export function toHex(value) {
  const color = parseColor(value);
  return color ? `#${hex2(color.r)}${hex2(color.g)}${hex2(color.b)}` : "#000000";
}

export function withAlpha(value, alpha) {
  const color = parseColor(value);
  if (!color) return value;
  return formatColor({ ...color, a: clamp(alpha, 0, 1) });
}

export function alphaOf(value) {
  const color = parseColor(value);
  return color ? color.a : 1;
}

/** Source-over compositing, as the browser does it. */
export function over(foreground, background) {
  const a = foreground.a + background.a * (1 - foreground.a);
  if (a === 0) return { r: 0, g: 0, b: 0, a: 0 };
  const mix = (f, b) => (f * foreground.a + b * background.a * (1 - foreground.a)) / a;
  return {
    r: mix(foreground.r, background.r),
    g: mix(foreground.g, background.g),
    b: mix(foreground.b, background.b),
    a,
  };
}

function linear(channel) {
  const c = channel / 255;
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

export function relativeLuminance({ r, g, b }) {
  return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
}

const WHITE = { r: 255, g: 255, b: 255, a: 1 };

/**
 * WCAG 2.1 contrast, with both colours composited onto `base` first.
 *
 * Without the compositing step a translucent panel would be measured as the
 * colour written in the file rather than the colour anyone sees.
 */
export function contrastRatio(foreground, background, base) {
  const floor = (base && parseColor(base)) || WHITE;
  const front = parseColor(foreground);
  const back = parseColor(background);
  if (!front || !back) return 0;
  const surface = over(back, floor);
  const ink = over(front, surface);
  const [light, dark] = [relativeLuminance(ink), relativeLuminance(surface)].sort((a, b) => b - a);
  return (light + 0.05) / (dark + 0.05);
}

function oklab({ r, g, b }) {
  const lr = linear(r);
  const lg = linear(g);
  const lb = linear(b);
  const l = 0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb;
  const m = 0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb;
  const s = 0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb;
  const cbrt = (v) => (v > 0 ? Math.cbrt(v) : -Math.cbrt(-v));
  const [l_, m_, s_] = [cbrt(l), cbrt(m), cbrt(s)];
  return [
    0.2104542553 * l_ + 0.793617785 * m_ - 0.0040720468 * s_,
    1.9779984951 * l_ - 2.428592205 * m_ + 0.4505937099 * s_,
    0.0259040371 * l_ + 0.7827717662 * m_ - 0.808675766 * s_,
  ];
}

/** OKLab ΔE — how far apart two colours look, rather than how far apart they are. */
export function perceptualDistance(first, second, base) {
  const floor = (base && parseColor(base)) || WHITE;
  const a = parseColor(first);
  const b = parseColor(second);
  if (!a || !b) return 0;
  const one = oklab(over(a, floor));
  const two = oklab(over(b, floor));
  return Math.hypot(one[0] - two[0], one[1] - two[1], one[2] - two[2]);
}
