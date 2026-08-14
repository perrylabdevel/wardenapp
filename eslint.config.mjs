/**
 * ESLint for the browser code — W6-6 in docs/CLEANUP-PLAN.md.
 *
 * Deliberately the JavaScript analogue of what `pyflakes` does for Python here:
 * **correctness only, no style.** A name that is not defined, a variable that is
 * assigned and never read, a `case` that falls through, a duplicate key in an
 * object literal. Nothing about quotes, semicolons, indentation or line length —
 * this codebase has a house style that reads well and a linter arguing with it
 * would be noise, and noise is how a lint step stops being read.
 *
 * The rule of thumb for adding a rule: it should fail on code that is *wrong*,
 * not on code written differently from how the rule's author would write it.
 */

import js from "@eslint/js";
import globals from "globals";

export default [
  {
    ignores: [
      // Vendored build output — not ours to lint.
      "app/static/vendor/**",
      "node_modules/**",
    ],
  },
  {
    // The app: ES modules in a browser, loaded as `<script type="module">`.
    files: ["app/static/js/**/*.js"],
    languageOptions: {
      ecmaVersion: 2023,
      sourceType: "module",
      globals: {
        ...globals.browser,
      },
    },
    rules: {
      ...js.configs.recommended.rules,

      // An unused *argument* is often the signature of a callback the caller
      // defines, so only flag the ones after the last used parameter. An
      // unused catch binding is idiomatic (`catch { }` is not always available
      // in the places this code runs), and a leading underscore is the
      // conventional way to say "deliberately unused".
      "no-unused-vars": [
        "error",
        {
          args: "after-used",
          argsIgnorePattern: "^_",
          varsIgnorePattern: "^_",
          caughtErrors: "none",
        },
      ],

      // Not in `recommended`, and each of these has bitten a real codebase:
      // an `==` against a different type, a `var` hoisted out of its block, a
      // promise executor that swallows a throw, a `return` inside `finally`
      // that discards the exception on its way out.
      eqeqeq: ["error", "smart"],
      "no-var": "error",
      "no-promise-executor-return": "error",
      "no-unsafe-finally": "error",
      "no-constant-binary-expression": "error",
      "no-self-compare": "error",
      "no-template-curly-in-string": "error",

      // Tried and rejected, so it does not get added back:
      //
      // `no-unmodified-loop-condition` flags `maxAttempts` in
      // `while (!maxAttempts || attempt < maxAttempts)` — the retry shape used
      // by the sync and licensing loops, where `attempt` is what moves and
      // `maxAttempts` of 0 deliberately means unbounded. The loop terminates;
      // the rule reads one variable at a time and cannot see it. A rule that
      // fires on correct code is a rule people learn to skip past.
    },
  },
  {
    // Build tooling: Node, CommonJS.
    files: ["tailwind.config.js"],
    languageOptions: {
      ecmaVersion: 2023,
      sourceType: "commonjs",
      globals: {
        ...globals.node,
      },
    },
    rules: {
      ...js.configs.recommended.rules,
    },
  },
];
