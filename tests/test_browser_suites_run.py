"""The guard on W6-5: in CI, a missing Playwright fails instead of skipping.

Installing Playwright in the workflow fixes the symptom once. This is the part
that stops it coming back, which `docs/CLEANUP-PLAN.md`'s enforcement rule asks
every de-duplication task to answer before its box is ticked.

The failure being guarded against is quiet by construction. Each `*_browser.py`
module calls `pytest.importorskip` at import, so a missing Playwright removes
the whole module for **one line** of output. Seven modules disappearing looks
like "1368 passed, 8 skipped" rather than "roughly 130 checks did not run", and
among the missing is the consent-dialog suite — the one that exists to catch a
dialog resolving as consent when the operator pressed Escape.

Local runs may still opt out: Chromium is a large download and most work here
does not touch the frontend. CI has no such excuse.
"""

from __future__ import annotations

import importlib
import os
from pathlib import Path

import pytest

BROWSER_SUITES = sorted(path.name for path in Path(__file__).parent.glob("test_*_browser.py"))


def test_the_browser_suites_still_exist() -> None:
    """A guard that guards nothing is worse than none — it reads as covered."""
    assert BROWSER_SUITES, "no *_browser.py suites found; this guard is watching nothing"


@pytest.mark.skipif(not os.environ.get("CI"), reason="Local runs may skip the browser suites.")
def test_playwright_is_installed_in_ci() -> None:
    """Fails the CI run that drops Playwright, instead of skipping quietly."""
    try:
        importlib.import_module("playwright.sync_api")
    except ImportError as exc:  # pragma: no cover - only on a broken workflow
        pytest.fail(
            "Playwright is not installed, so "
            f"{len(BROWSER_SUITES)} browser suites ({', '.join(BROWSER_SUITES)}) "
            "skipped at import and their checks did not run. Restore the install "
            "steps in .github/workflows/tests.yml — see W6-5 in "
            f"docs/CLEANUP-PLAN.md. Import error: {exc}"
        )
