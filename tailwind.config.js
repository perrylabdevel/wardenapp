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
      colors: {
        surface: {
          DEFAULT: "var(--bg-0)",
          raised: "var(--panel-solid)",
          border: "var(--border-strong)",
        },
        accent: { DEFAULT: "var(--accent)", strong: "var(--accent-strong)" },
        muted: { DEFAULT: "var(--text-dim)", faint: "var(--text-faint)" },
      },
      fontFamily: { sans: ["Inter", "Segoe UI", "system-ui", "sans-serif"] },
    },
  },
  plugins: [],
};
