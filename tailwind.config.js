/**
 * Tailwind build config. Replaces the inline `tailwind.config` the CDN script
 * used to read at runtime.
 *
 * The content globs must include the JS, not just index.html: several utility
 * classes only ever appear inside template literals in app/static/js. They are
 * literal strings there, so the scanner finds them — but only if it looks.
 *
 * Rebuild after changing markup or adding classes:
 *   npm run build:css
 */
module.exports = {
  content: ["./app/static/index.html", "./app/static/js/**/*.js"],
  theme: {
    extend: {
      // No `colors` here. There was a set — surface/accent/muted aliased to the
      // theme tokens — and nothing ever used it: the palette reaches the app
      // through the custom properties in styles.css, not through utilities. It
      // could not have worked well either, since an opacity modifier
      // (`bg-accent/50`) cannot be applied to a raw `var()`.
      fontFamily: { sans: ["Inter", "Segoe UI", "system-ui", "sans-serif"] },
    },
  },
  plugins: [],
};
