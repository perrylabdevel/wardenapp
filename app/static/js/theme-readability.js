/**
 * Do the palettes still read?
 *
 * Its own module for one reason: the gallery needs it to mark a palette that
 * falls short, and the editor needs it for the live meter, and having either
 * import the other would be a cycle. The rules themselves ride along in
 * boot.js, generated from `scripts/build_themes.py`, so the meter in the
 * browser and the check that refuses to build a palette cannot drift into
 * disagreeing about what "readable" means.
 */

import { contrastRatio, perceptualDistance } from "./color.js";

const boot = () => window.__WARDEN_THEMES__;

/**
 * The build's rules, evaluated against a set of tokens.
 *
 * The rules themselves ride along in boot.js so this and
 * `scripts/build_themes.py` cannot drift into disagreeing about what "readable"
 * means.
 */
export function readabilityReport(tokens) {
  const themes = boot();
  const base = tokens["bg-0"];
  const rows = [];

  for (const [foreground, background, minimum] of themes.contrastRules) {
    const ratio = contrastRatio(tokens[foreground], tokens[background], base);
    rows.push({
      label: `${foreground} on ${background}`,
      value: `${ratio.toFixed(2)}:1`,
      needs: `${minimum}:1`,
      ok: ratio >= minimum,
    });
  }

  const semantic = themes.semanticKeys;
  for (let i = 0; i < semantic.length; i += 1) {
    for (let j = i + 1; j < semantic.length; j += 1) {
      const gap = perceptualDistance(tokens[semantic[i]], tokens[semantic[j]], base);
      rows.push({
        label: `${semantic[i]} vs ${semantic[j]}`,
        value: gap.toFixed(3),
        needs: String(themes.semanticMinGap),
        ok: gap >= themes.semanticMinGap,
      });
    }
    const gap = perceptualDistance(tokens.accent, tokens[semantic[i]], base);
    rows.push({
      label: `accent vs ${semantic[i]}`,
      value: gap.toFixed(3),
      needs: String(themes.accentMinGap),
      ok: gap >= themes.accentMinGap,
    });
  }

  return rows;
}

/** True when a palette breaks a rule in either mode — the gallery's warning mark. */
export function paletteFallsShort(paletteId) {
  const variants = boot().variantsFor(paletteId);
  return ["dark", "light"].some((mode) =>
    readabilityReport(variants[mode]).some((row) => !row.ok),
  );
}
