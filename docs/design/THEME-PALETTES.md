# Theme palettes — expansion, swatch editing, and the drift to clean up first

Status: **shipped** — all three phases. Parts 1–4 below are the plan as written
and the record of what each phase turned up; the closing sections say what
actually landed.

Two asks drive this document:

1. **more palettes to choose from** than the two that shipped with Phase 1, and
2. **an editor**, so an operator can change a swatch when a palette is nearly
   right rather than filing a request and waiting for a release.

Both land on the same foundation, and that foundation has picked up some drift
since the token system went in. Part 1 is what is wrong now; parts 2–4 are the
work. The order matters: the editor multiplies every existing weakness in the
pipeline (four hand-maintained copies of the token list, `innerHTML` holding
palette strings, `applyTheme` that never clears a token), so the cleanup is not
a nice-to-have that follows the feature — it is the first phase of it.

---

## Part 1 — Oddities found in the current system

### 1.1 The compatibility layer eats `hover:` variants (visible today)

`styles.css` maps legacy Tailwind colour utilities onto tokens with substring
attribute selectors and `!important`:

```css
.theme-accent, [class*="text-sky-"] { color: var(--accent) !important; }
```

`[class*="text-sky-"]` matches the class string, and `hover:text-sky-400` *is*
that string. So the rule fires **at rest**, with `!important`, beating the
Tailwind utility that was only supposed to apply on hover. There is a matching
`[class*="hover:bg-slate-"]:hover` rule for backgrounds, but **no equivalent for
text**, so every hover-coloured text affordance in the app is dead:

| Call site | Written intent | What renders |
| --- | --- | --- |
| `index.html:500`, `:1306`, `:1851` | sky-400 → lighter on hover | accent, no hover change |
| `index.html:369`, `:430`, `:769`, `:1889` | dim `<summary>` → brighter on hover | `--text` always (`text-slate-300` matches the `.theme-text` rule) |
| `ui.js:1391`, `user-editor.js:1612`, `name-lookup.js:218` | dim link → accent on hover | accent always |
| `ui.js:1219` | `text-amber-400/90` when notable, `text-slate-600` otherwise | **both branches render accent** — both contain `hover:text-sky-400`, and that rule is last in the cascade, so the notable/ordinary distinction is erased entirely |

`ui.js:1219` is the one worth fixing first: it is not a lost hover, it is a lost
signal.

Two more of the same shape:

* `hover:bg-slate-800/40` (`ui.js:1227`, `:2267`, `user-editor.js:1598`) matches
  `[class*="bg-slate-800"]`, so those rows carry `--surface-subtle` **at rest**.
  The hover rule still wins on hover, so the effect is a permanently shaded row
  rather than no hover at all.
* `bg-amber-950/10` (`ui.js:1227`, NEEDS_REVIEW rows) matches
  `[class*="bg-amber-"]`, which substitutes
  `color-mix(in srgb, var(--warning) 14%, var(--panel-solid))` — an opaque 14%
  wash where a 10%-alpha tint was intended. Review rows shout louder than they
  were drawn to.

**Fix:** the compatibility layer must not match variant-prefixed utilities. Two
options, and the second is the one to take:

* scope every rule with `:not([class*="hover:"])` — cheap, but the moment a
  `focus:` or `group-hover:` variant appears the same bug returns; or
* anchor the selectors to a word boundary the variant prefix cannot satisfy —
  `[class^="text-sky-"], [class*=" text-sky-"]` — which matches only a class at
  the start of the attribute or after a space, and therefore never matches
  `hover:text-sky-400`. Applies uniformly to all ~20 compat selectors.

Then add the handful of intentional hover rules back explicitly
(`[class^="hover:text-sky-"]:hover` and friends), so hovers work again on
purpose rather than by accident.

### 1.2 Whole component families never got themed

The compat layer's tail neutralises many pre-palette components, but these were
missed and still carry hardcoded midnight values. Under **MVSU Valley**, and
especially in **light mode**, they render as sky-blue/slate islands:

| Rule | Hardcoded | Should be |
| --- | --- | --- |
| `.summary-badge.status-*` (~15 rules, `styles.css:539–…`) | `#6ee7b7`, `#fca5a5`, `#fcd34d`, `#7dd3fc` + rgba borders | `--success` / `--danger` / `--warning` / `--accent`. The compat layer overrides the `.summary-badge` base but not the `.summary-badge.status-X` family, which outranks it |
| `.status-READY`, `.status-FAILED`, `.status-DUPLICATE_*`, `.status-*_SUFFIXED` (table cells) | same four hexes | same four tokens |
| `.btn-danger` and its `:hover` / `:active` | `#dc2626`, `#e14a4a`, `#b91c1c`, `#fff` | derive from `--danger`; it is the only button in the app that ignores the palette |
| `.panel-warn` | `rgba(245,158,11,.28)` border over a slate gradient | `--warning` over `--panel` |
| `.panel::before`, `.shimmer`, `.shimmer::after`, `.btn-loading::after`, `.grid-col-resize:hover` | white-alpha overlays | fine on dark, near-invisible on light. No new token needed in the end: mixing from `--text` inverts with the palette on its own |
| `.theme-swatch` border | `rgba(255,255,255,.12)` | `--border-strong`; ironic given this is the swatch chip in the theme picker itself |

Also: `.btn-danger.btn-loading::after` (`styles.css:277`) tints its spinner with
`--accent-contrast` — the colour meant to sit *on the accent*, used on a red
button. Reads as a copy-paste leftover.

### 1.3 `--accent-alt` has no `:root` fallback

`:root` in `styles.css` is a hand-maintained copy of the Warden Midnight **dark**
variant, used before `boot.js` runs and as a floor if it fails. It carries 31 of
the 32 contract tokens — `--accent-alt` was added to the palette JSON and never
back-ported. Three rules depend on it bare (`.accent-alt-panel`,
`.accent-alt-heading`, `.accent-alt-text`), and a fourth (`.grid-tag-alt`) is
defensively written `var(--accent-alt, var(--accent))`. So the Entra
authentication-phone panel has no colour at all if the boot script does not run.

This is the failure mode a hand-copied fallback will keep producing. §2.1 makes
a test assert `:root` covers the contract.

### 1.4 The token contract exists in four places

`build_themes.py:TOKEN_KEYS`, `tests/test_themes.py:REQUIRED_TOKEN_KEYS`, the
generated `TOKEN_KEYS` in `boot.js`, and the `:root` block. Only the first two
are sources; they are byte-identical today and nothing enforces that. The test
also hardcodes `PALETTE_FILES = ("warden-midnight.json", "mvsu-valley.json")`,
so **adding a palette requires editing the test suite** — a paper cut that
becomes a real obstacle at eight palettes, let alone user-authored ones.

### 1.5 Palette metadata is duplicated between the manifest and each palette file

`name`, `description`, and `swatches` appear in both `manifest.json` and the
palette's own JSON. `build_themes.py` reads only `variants`, and no test
compares the two copies, so they can drift silently — and `swatches` is a
hand-picked list of four hexes that nothing checks against the actual tokens.

### 1.6 The default palette id is written in four places

`manifest.json:defaultPalette`, `build_themes.py:DEFAULT_PALETTE` (inlined into
`boot.js`), the inline bootstrap in `index.html:16`, and
`theme-manager.js:33`. The legacy-id migration map (`argos-midnight` →
`warden-midnight`) is written twice. `manifest.defaultPalette` and
`manifest.defaultMode` are read by **nothing** — the manifest is fetched only to
render the gallery.

### 1.7 `applyTheme` never clears a token

```js
TOKEN_KEYS.forEach(function (key) {
  if (tokens[key] !== undefined) root.style.setProperty('--' + key, tokens[key]);
});
```

Custom properties are set on `documentElement` and never removed. With two
complete built-in palettes this is invisible. With user-authored palettes it
becomes a live bug: a palette missing a key silently inherits the *previously
applied palette's* value instead of falling back to `:root`. Switching A → B → A
can produce a different result than loading A cold.

### 1.8 The gallery builds its markup by string concatenation

`theme-manager.js:renderPaletteGallery` interpolates `palette.name`,
`palette.description`, and each swatch colour into `innerHTML`, with the swatch
going straight into a `style` attribute. Today those strings come from files in
the repo. The moment a palette can be named and coloured by a user — or imported
from a JSON file someone was sent — that is script injection into a page that
holds an authenticated AD session. Must be rebuilt with `textContent` and
validated colour values *before* the editor ships, not after.

### 1.9 Smaller things

* **`tailwind.config.js` colour extensions are dead.** `surface`, `accent`,
  `muted` are defined and used zero times. They would also not survive an
  opacity modifier (`bg-accent/50`) since the values are raw `var()`. Delete, or
  commit to them and migrate the compat layer onto them.
* **CSP.** The pre-paint bootstrap in `index.html` is inline, which is why
  `script-src` still carries `'unsafe-inline'` (noted in `ROADMAP.md:52`). The
  editor adds no new inline script, and moving the bootstrap into `boot.js`
  itself (see §2.2) removes the last one, so the roadmap item comes free here.
* **The vendored Tailwind build is stale.** `npm run build:css` against the
  markup at HEAD produces a file that differs from the committed
  `app/static/vendor/tailwind.css`: utilities the markup uses today — `invisible`,
  `contents`, `mb-1.5`, and `!hidden` among them — have **no CSS at all**, and
  others are present but no longer used. `!hidden` is the one to look at: an
  element relying on it to be hidden is not hidden. Unrelated to the palettes
  and deliberately not fixed here — a rebuild also *drops* classes the scanner
  cannot see, and the config's own comment warns that dynamically constructed
  class names are exactly what it misses, so that rebuild wants its own change
  and its own look at the diff.
* **The gallery re-fetches `manifest.json`** at runtime although `boot.js`
  already inlines every palette. One more moving part than the feature needs.
* **`html[data-resolved-mode="dark"]` overrides for audit-row severity** are the
  only mode-conditional rules in the stylesheet. They are correct, but they mean
  a palette's dark variant cannot fully control that hierarchy from its tokens —
  worth remembering when a new dark palette looks wrong there specifically.

---

## Part 2 — Phase 1: make the pipeline hold more than two palettes

No new palettes, no editor. Purely the substrate, so the rest is cheap.

### 2.1 One source for the token contract

* `scripts/build_themes.py` keeps `TOKEN_KEYS` and becomes the only definition.
* `tests/test_themes.py` imports it instead of re-listing it, and derives the
  palette file list from `manifest.json` instead of a literal tuple.
* New test: **every contract token is defined in the `:root` block of
  `styles.css`** — catches §1.3, and catches the next token added to the JSON
  without a fallback.
* New test: **`:root`'s values equal the default palette's dark variant**, so
  the fallback cannot silently diverge from the palette it claims to mirror.
  (They match exactly today; this locks it.)

### 2.2 Generate the manifest, and stop repeating the default

* Palette JSON files become the single source for `id`, `name`, `description`,
  `source`, and `variants`. `build_themes.py` **generates** `manifest.json` from
  the files it finds in `app/static/themes/*.json`, and `--check` covers it too.
* `swatches` is **derived**, not authored: `[bg-0, accent, panel-solid, success]`
  of the dark variant, matching what the two shipped palettes already chose by
  hand. Removes §1.5 and makes a user-authored palette produce a correct chip
  with no extra input.
* `boot.js` exposes `defaultPaletteId`, `defaultMode`, and `legacyPaletteIds` on
  `window.__WARDEN_THEMES__`. `theme-manager.js` reads them. The inline
  bootstrap in `index.html` **moves into the generated `boot.js`** — same
  synchronous, pre-paint position, one fewer copy, and `'unsafe-inline'` can
  come out of `script-src` (§1.9).

### 2.3 Make `applyTheme` total

```js
TOKEN_KEYS.forEach(function (key) {
  var value = tokens[key];
  if (value === undefined || value === null || value === '') root.style.removeProperty('--' + key);
  else root.style.setProperty('--' + key, value);
});
```

Fixes §1.7 and gives partial custom palettes a defined meaning: an unset token
falls through to `:root`.

### 2.4 Repair the compatibility layer

§1.1 (word-boundary selectors + explicit hover rules) and §1.2 (theme the
`.summary-badge.status-*` / `.status-*` / `.btn-danger` / `.panel-warn`
families). Extend `test_themes.py`'s compatibility assertions to cover the new
selectors, and add one that greps `styles.css` **below** the compat marker for
raw hex/rgb literals outside `:root` — the scan that found §1.2 in the first
place, kept as a guard rail.

### 2.5 Rebuild the gallery without `innerHTML`

`createElement` + `textContent`, and swatch colours applied via
`style.backgroundColor` after passing the parser from §3.2. Closes §1.8 before
anything user-authored exists.

---

## Part 3 — Phase 2: more palettes

Six new built-ins, eight total. Each is a JSON file with complete `dark` and
`light` variants; `python scripts/build_themes.py` regenerates `boot.js` and
`manifest.json`; the gallery picks them up with no JS change.

| id | Name | Character | Why it earns a slot |
| --- | --- | --- | --- |
| `warden-midnight` | Warden Midnight | sky on slate | ships today, stays default |
| `mvsu-valley` | MVSU Valley | green + gold | institutional |
| `warden-graphite` | Graphite | neutral greys, blue accent | the low-chroma option for people who find the blue cast tiring over a full shift |
| `warden-harbor` | Harbor | desaturated blue-grey, cyan accent | Nord-adjacent; softer contrast than Midnight |
| `warden-ember` | Ember | warm sepia dark, paper-cream light | the warm counterpart; the only genuinely warm light mode |
| `warden-indigo` | Indigo Dusk | indigo/violet, magenta accent-alt | Midnight's cooler sibling, distinct enough to tell apart at a glance |
| `warden-console` | Console | near-black, phosphor green | terminal idiom, for operators who live in one |
| `warden-contrast` | High Contrast | pure black/white, saturated primaries | **accessibility**, not taste: every pair clears WCAG AAA. Also the reference the editor's contrast meter is calibrated against |

The six new ones are **derived, not typed**: `scripts/derive_palette.py` holds
18 anchors per mode per palette and a rule set that turns them into the full 32
tokens — a panel is its surface at 72%, a border is the neutral line at 12%, the
accent's soft wash is the accent at 12%. The rules were reverse-engineered from
Warden Midnight and reproduce its file from its own anchors, which is what makes
"structurally consistent with the default" a property rather than an intention,
and what stops 64 hand-typed values per palette from drifting into six unrelated
designs. `--check` fails if a file was edited instead of its seed. Midnight and
Valley stay hand-authored — one predates the recipe, the other answers to a
brand book — and both are still held to the readability rules.

Authoring rules, enforced by the build:

* every one of the 32 tokens present in **both** variants — already enforced;
* alpha-carrying tokens (`panel`, `border`, `accent-soft`, `glow-*`,
  `surface-*`, …) keep alpha, so the layered-surface depth survives;
* `accent-contrast` must clear **4.5:1** against `accent` — it is button text;
* `text` must clear **7:1** against `bg-0` and `panel-solid`; `text-dim` **4.5:1**;
  `text-faint` **3:1** (it is never load-bearing);
* `success` / `warning` / `danger` must clear **4.5:1** against `panel-solid` and
  stay distinguishable from `accent` — a palette whose accent is green needs a
  success that is not the same green.

`scripts/build_themes.py` computes these ratios for every palette and **refuses
to build** on a violation; `tests/test_themes.py` asserts the same thing with a
message that names the pair and the number. That is what makes eight palettes
maintainable rather than eight chances to ship something unreadable, and it is
the same routine the editor will call at runtime (§4.3).

**What it turned up on the palettes that already shipped.** The rules are not
free — two of the originals broke them:

* **Warden Midnight, light mode** failed four ways: its accent (4.05:1), success
  (3.73:1) and warning (3.15:1) were all under AA on a panel, and white on the
  accent — every primary button's label — was 3.91:1. The accent moved to
  `#0369a1` (accent-strong to `#075985`), success to `#047857`, warning to
  `#b45309`. Nothing about the palette's character changed; it is the same blue,
  one step darker, and now readable.
* **MVSU Valley** had two collisions rather than a contrast problem. In light
  mode the accent (`#006F3C`) and success (`#047857`) were 0.042 apart — the
  same green, so an accent-coloured control and a success badge were
  indistinguishable. Success moved to `#0f766e`, a teal-green that still reads
  as success at 0.074. In dark mode the gold accent and the amber warning were
  0.084 apart; warning moved to `#fb923c`, orange enough to tell from gold.

The thresholds live in `CONTRAST_RULES`, `SEMANTIC_MIN_GAP` (0.09) and
`ACCENT_MIN_GAP` (0.06) in `scripts/build_themes.py`, with the reasoning beside
them. The accent is held to a looser bar than the three status colours against
each other on purpose: a palette built on a brand colour will legitimately share
a hue family with one of them, and the badge still carries a label.

---

## Part 4 — Phase 3: the swatch editor

### 4.1 Model

A built-in palette is **never mutated**. Editing one **forks** it:

```
custom:<slug>  →  { id, name, basePalette, variants: { dark: {...}, light: {...} } }
```

The fork stores only tokens that differ from its base, so a palette that changed
one accent is a two-line object, and a base palette that gains a token in a
later release propagates into every fork instead of leaving them stale. "Reset
this token" is then literally *delete the override*, and "Reset all" is *delete
the fork*, which is why forking beats copying all 32 values.

* **Storage:** `localStorage["warden-theme-custom-v1"]` — `{ version, palettes: {} }`.
  Consistent with the existing "Theme preferences are saved in this browser
  only" copy in Settings, and with `warden.density`. No server round trip, no
  `config.yaml` write, no new endpoint.
* **Portability:** Export downloads the palette as JSON; Import reads a file and
  validates it. That covers "put my palette on the other workstation" and "send
  it to a colleague" without a server.
* **Explicitly out of scope for this phase:** an install-wide default pushed
  from the server. It needs a `PUT /api/config/settings` field, an RBAC decision
  about who may restyle everyone's console, and a story for what a client does
  when the server palette and the local fork disagree. Worth doing; not worth
  coupling to this.

### 4.2 Interface

In **Settings → Appearance**, under the existing gallery:

* each palette card gains a **Customize** action (pencil, appears on
  hover/focus); custom palettes additionally get **Rename**, **Duplicate**,
  **Export**, **Delete**;
* the gallery gets **New from current…** and **Import…** buttons;
* choosing Customize opens an editor `<dialog>` (same chrome as the consent
  dialog, which is already fully tokenised):
  * a **dark / light** tab pair — one mode edited at a time, mirroring the JSON;
  * tokens grouped into six sections rather than a flat list of 32:
    **Surfaces** (`bg-0`, `bg-1`, `panel`, `panel-solid`, `surface-subtle`,
    `surface-hover`, `code-bg`), **Text** (`text`, `text-dim`, `text-faint`,
    `selection-*`), **Accent** (`accent`, `accent-strong`, `accent-soft`,
    `accent-contrast`, `accent-alt`, `glow-*`), **Feedback**
    (`success`, `warning`, `danger`), **Chrome** (`border`, `border-strong`,
    `header-*`, `sidebar-bg`, `input-bg`, `btn-secondary-*`), **Tables**
    (`table-header-bg`, `table-sticky-bg`);
  * each row: name, one-line description of what it actually paints, a colour
    well, a text field holding the authoritative value, an opacity slider shown
    only when the token's value carries alpha, and a reset affordance that is
    present only while an override exists;
  * **live application** — every keystroke that parses applies to the real page,
    which is the whole point: the console *is* the preview, so a token that
    looks fine in isolation and wrong on a table gets caught immediately;
  * **Cancel restores** the pre-edit state (keep a snapshot on open);
  * a contrast panel, §4.3.

The one thing the editor must never do is be the only way back. A **Reset to
built-in** button sits in the dialog, and a `?theme=reset` query parameter
clears the custom store on load — because an operator who has made `--text`
equal `--bg-0` cannot read the button that would undo it.

### 4.3 Colour handling and guard rails

* New `app/static/js/color.js`: parse `#rgb`, `#rrggbb`, `#rrggbbaa`, `rgb()`,
  `rgba()` → `{r,g,b,a}`; format back; relative luminance; WCAG contrast ratio.
  ~80 lines, no dependency. **Anything that does not parse is rejected** — the
  field goes invalid and the value is never written to the DOM or to storage.
  This is both the UX guard and the §1.8 injection fix; `<input type="color">`
  cannot express alpha, which is why the text field is authoritative and the
  well only drives the opaque component.
* The contrast panel runs the same checks as the Phase-2 build test and shows
  pass/fail per pair, live. **It warns, it does not block** — an operator who
  wants a low-contrast palette on a big monitor may have it — but the palette
  card carries a persistent "below AA" mark so nobody wonders later why the
  console is hard to read.
* On load, a custom palette is validated: unknown keys dropped, unparseable
  values dropped, missing keys inherited from `basePalette`. A fork whose base
  no longer exists falls back to the default palette rather than applying half a
  theme.

### 4.4 Boot path

The pre-paint bootstrap (now inside `boot.js`, §2.2) reads the custom store
before applying, so a custom palette does not flash the built-in first. It stays
synchronous and dependency-free: read two `localStorage` keys, merge overrides
over the base's variants, apply. `theme-manager.js` gains
`registerCustomPalette(id, variants)` for edits made after boot.

### 4.5 Tests

* `test_themes.py` — contract, generated-file freshness, and contrast for all
  eight built-ins (Phase 2/3 above).
* Python-side unit coverage for the merge/validation rules by extracting them
  into a small pure module the JS mirrors, or — preferred — a
  **`test_theme_editor_browser.py`** alongside the existing Playwright tests:
  open Settings, fork a palette, change `--accent`, assert the computed style on
  a real element changed, reload and assert it persisted, hit reset and assert
  it reverted, then import a palette with a hostile `name` and assert it renders
  as text. The consent-dialog test's docstring makes the case for why this
  suite exists; a theme that half-applies is exactly the failure a Python test
  walks straight past.

---

## Sequencing

| Phase | Contents | Ships value on its own? |
| --- | --- | --- |
| **1** ✅ | §2.1–2.5 — contract consolidation, generated manifest, total `applyTheme`, compat-layer repair, safe gallery | Shipped. Fixed the dead hovers, the erased notable/ordinary signal, the unthemed badge families, the missing `--accent-alt`, and took `'unsafe-inline'` out of `script-src` |
| **2** ✅ | §3 — six new palettes + the contrast test | Shipped. Eight palettes, all held to readability rules the build enforces; two of the originals had to move to meet them |
| **3** ✅ | §4 — the editor | Shipped. Forks rather than mutates, stores only overrides, and cannot be edited into a corner |

Phase 1 is the one to do first even if the editor slips: everything in it is a
bug that exists in the console today.

---

## What Phase 1 actually shipped

* `scripts/build_themes.py` owns the token contract, the defaults, the storage
  keys and the legacy-id map, and generates **both** `boot.js` and
  `manifest.json`. Palette files carry `order` and no longer hand-author
  `swatches` — the gallery chip is derived from the tokens, and now reads dark
  background → dark accent → light accent → light background, so a palette whose
  two modes differ (MVSU Valley's gold and green) shows both.
* The pre-paint bootstrap moved from an inline block in `index.html` into
  `boot.js`. `script-src` is plain `'self'`; `index.html` has no inline script.
* `applyTheme` removes a property the incoming palette does not define, so a
  partial palette falls to the `:root` floor instead of the last palette applied.
* The compatibility layer's selectors are anchored, so they no longer match
  `hover:`/`focus:` variants, and the variants the markup uses are mapped back
  deliberately. Feedback surfaces mix toward `transparent` rather than
  `--panel-solid`, which restores the tint the opacity modifiers meant.
* `.summary-badge.status-*`, the `.status-*` table cells, `.status-pill-*`,
  `.report-link`, `.btn-danger`, `.panel-warn`, the loading spinner, the panel
  highlight and the swatch chip all read the palette. Colour literals outside
  `:root` went from 120 to 61, and a test holds that ceiling.
* `.btn-danger` is the one judgement call worth flagging: it was a fixed crimson
  fill with white text and is now `--danger` on a wash of itself, matching the
  error pill, the danger toast and the consent dialog's high tier. It is a less
  heavy button than it was. `--danger` is a foreground colour in the dark
  palettes, so a solid fill of it is pale, and filling with anything else means
  inventing a colour no palette agreed to.
* The gallery builds nodes and sets `textContent`; swatch values are validated
  before they reach the DOM.
* `tests/test_themes.py` covers all of the above, including a rule that fails any
  new unanchored compatibility selector. `tests/test_theme_browser.py` drives it
  in Chromium: the palette applies with the module bundle blocked, a partial
  palette falls back correctly, a hostile palette name from the manifest renders
  as text, and a `hover:` utility no longer paints at rest.

---

## What Phase 3 actually shipped

Close to the plan, with three things worth recording because they were decided
while building rather than before.

* **The fork happens on open, not on first edit.** The plan left it implicit.
  Doing it on open means the palette being previewed is always the palette that
  will be saved — there is never a moment where the page shows edits attributed
  to a built-in, and `Cancel` has exactly one thing to undo.
* **Validation lives in `boot.js`, not in the editor.** The editor validates
  too, but boot.js is what reads the custom store before first paint and writes
  the result into inline styles, so it is the only place where validating is
  load-bearing: unknown keys dropped, unparseable values dropped, a missing base
  resolved to the default. The editor could be bypassed by anyone willing to
  type into `localStorage`; the boot script cannot.
* **The gallery and the editor talk through events, not imports.** The gallery
  needs the readability check to mark a palette that falls short, and the editor
  needs the gallery's names — a direct import each way is a cycle. The
  readability rules moved into their own `theme-readability.js`, and
  `warden:edit-palette` / `warden:export-palette` / `warden:delete-palette` /
  `warden:import-palette` carry the rest.

What did not change from the plan: the fork stores only overrides (an edited
accent is a two-line object, and "reset this token" is deleting a key); the
console is its own preview; the meter warns rather than blocks, and marks the
card so a hard-to-read palette is never a mystery later; and `?theme=reset`
clears both keys in the pre-paint script, which is the only way back once
`--text` has been set to `--bg-0`.

The readability rules are generated into `boot.js` from
`scripts/build_themes.py`, so the meter in the browser and the check that
refuses to build a palette are one source. A test asserts the editor's token
list covers the contract exactly, and another asserts neither browser module
hardcodes a threshold.

**Still deliberately out of scope:** the install-wide default pushed from the
server. It needs a settings field, an RBAC decision about who may restyle
everyone's console, and an answer for what a client does when the server palette
and a local fork disagree. Nothing in what shipped forecloses it.
