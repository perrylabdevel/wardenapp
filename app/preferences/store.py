"""Settings that belong to a person rather than to the install.

"Settings" meant three different things that happened to share a screen, and two
of them were wrong for more than one operator in opposite directions:

1. **Install settings** — domains, OUs, SKU ids, the sync host. These describe
   *the directory*. There is exactly one right value for ``domains.student``.
   They stay in ``config.yaml`` under ``settings.manage``, and this module has
   nothing to do with them.

2. **Operator preferences** — theme, density, sidebar, column widths. Per-browser
   today, which means your setup does not follow you to another machine and two
   people sharing a browser profile inherit each other's. Not a security problem;
   the kind of papercut that makes an evaluator think the app is unfinished.

3. **Operational defaults** — ``adsync.auto_sync_after_import`` and friends.
   These shape what a *run does*, and they were global. One admin flipping one of
   them changed what everybody else's next import did, mid-session, with no
   signal in their browser. With several people learning the tool by running
   things, that is the one that produces a confusing incident.

This module holds 2 and 3. The rule that keeps 3 safe is at the bottom of the
file, in ``_validate``: **a preference may narrow what you may do, never widen
it.** A preference may force dry run on and must never turn it off; it may
disable auto-sync and must never enable it beyond what the permission already
allows. That is the same rule ``write.execute`` enforces, seen from the other
side — which is why breaking it is the one failure here that is a security bug
rather than a cosmetic one.

Files are keyed on the Entra **object id**, not the UPN. The directory is in the
middle of a UPN standardization exercise (docs/SOW-MVSU-UPN-Standardization.md),
so UPNs are precisely the identifier about to change underneath us; an object id
does not.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from app.config import load_yaml_config, project_root
from app.config_store import _PATH_DEFAULTS, _get_path, config_path

# ---------------------------------------------------------------------------
# what is a preference, and what stays global
# ---------------------------------------------------------------------------

#: Chrome. No bearing on what a run does — the reason these are safe to let
#: anyone set for themselves without a permission of any kind.
UI_PATHS: frozenset[str] = frozenset(
    {
        "ui.theme",
        "ui.theme_mode",
        "ui.custom_palettes",
        "ui.density",
        "ui.sidebar_collapsed",
        "ui.grid_columns",
        "ui.pane_sizes",
        "ui.recent_users",
        "ui.activity_collapsed",
    }
)

#: Operational defaults that shape a run, per-operator instead of per-install.
#:
#: Every one of these is already in ``EDITABLE_PATHS``, so the admin-only global
#: value stays exactly where it was and keeps being the fallback. What changes is
#: that an operator's own value wins for their own runs, so an admin flipping the
#: global no longer reaches into someone else's session mid-task.
#:
#: Deliberately *not* here: domains, OUs, SKU ids, the sync host, audit
#: thresholds, retention. Those describe the directory, and a per-person value
#: for them would not be a preference, it would be a second install.
OPERATIONAL_PATHS: frozenset[str] = frozenset(
    {
        "import.default_batch_mode",
        "import.account_enabled",
        "import.force_password_change",
        "import.allow_mixed_batch",
        "adsync.auto_sync_after_import",
        "adsync.default_policy",
        "student_identity_pilot.enabled",
        "student_identity_pilot.allowlist_only",
    }
)

#: A preference with no global counterpart: let a full Operator opt into the
#: Observer's guardrails for an afternoon. It is *not* the enforcement —
#: ``write.execute`` is, and this is a preference the operator sets on themselves
#: — but it is a genuinely useful thing to have while people are learning, and it
#: only ever narrows, so it costs nothing to allow.
FORCE_DRY_RUN = "run.force_dry_run"

PREFERENCE_PATHS: frozenset[str] = UI_PATHS | OPERATIONAL_PATHS | {FORCE_DRY_RUN}

#: Preferences whose only legal movement is toward the more cautious value.
#:
#: A preference is allowed to be *more* restrictive than the install default and
#: never less. These are the ones where "more restrictive" is a direction rather
#: than a matter of taste, so it can be checked.
_NARROWING_ONLY: dict[str, bool] = {
    # Turning auto-sync on for yourself would start a real AD Connect cycle that
    # the install has not asked for. Turning it off only means doing it by hand.
    "adsync.auto_sync_after_import": False,
    # Mixed batches are the permissive setting; a per-operator value may refuse
    # them, not permit them where the install does not.
    "import.allow_mixed_batch": False,
    # Forcing dry run only ever removes capability, so True is the safe pole.
    FORCE_DRY_RUN: True,
}

_OBJECT_ID_RE = re.compile(r"^[A-Za-z0-9._@-]{1,128}$")


class PreferenceError(ValueError):
    """A preference was rejected: unknown path, bad value, or a widening one."""


# ---------------------------------------------------------------------------
# storage
# ---------------------------------------------------------------------------


def preferences_dir() -> Path:
    return project_root() / "data" / "preferences"


def _preference_file(object_id: str) -> Path:
    """One file per operator, named by object id.

    The id is validated rather than sanitized: an id that does not look like one
    is a bug upstream, and quietly rewriting it into a valid filename would make
    two operators share a file.
    """
    key = str(object_id or "").strip()
    if not key or not _OBJECT_ID_RE.match(key):
        raise PreferenceError(f"Not a usable operator object id: {object_id!r}")
    return preferences_dir() / f"{key}.json"


def load_preferences(object_id: str) -> dict[str, Any]:
    """This operator's stored preferences, or an empty mapping.

    A corrupt or unreadable file reads as "no preferences set" rather than
    raising: preferences are chrome and operational *defaults*, and failing a
    request because someone's theme file got truncated would trade a papercut for
    an outage.
    """
    path = _preference_file(object_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {key: value for key, value in data.items() if key in PREFERENCE_PATHS} if isinstance(data, dict) else {}


def save_preferences(object_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    """Merge validated updates into this operator's file. Returns the new state.

    Same atomic write-and-replace as ``save_yaml_config``: a half-written file
    would be read as "no preferences" on the next load, silently resetting
    someone's setup.

    A value of ``None`` removes the preference, which is how "go back to whatever
    the install says" is expressed — distinct from storing the install's current
    value, which would freeze it against a later global change.
    """
    merged = load_preferences(object_id)
    for path, value in updates.items():
        if value is None:
            merged.pop(path, None)
            continue
        merged[path] = _validate(path, value)

    target = _preference_file(object_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(merged, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, target)
    return merged


# ---------------------------------------------------------------------------
# resolution
# ---------------------------------------------------------------------------


def resolve(
    object_id: str,
    path: str,
    config: dict[str, Any] | None = None,
    stored: dict[str, Any] | None = None,
) -> Any:
    """The effective value of a setting for one operator.

    Most specific first::

        operator preference → config.yaml value → _PATH_DEFAULTS

    ``config_store._get_path`` already implements the last two hops; this wraps
    it. A path outside ``PREFERENCE_PATHS`` never consults the operator's file at
    all, so the split is one list to read: a setting is per-person or it is
    global, and adding one means deciding which.
    """
    if path in PREFERENCE_PATHS:
        # `stored` lets a caller resolving several paths read the file once.
        current = load_preferences(object_id) if stored is None else stored
        if path in current:
            return current[path]
    if path in UI_PATHS or path == FORCE_DRY_RUN:
        # Chrome has no global counterpart to fall back to.
        return None
    cfg = config if config is not None else load_yaml_config(config_path())
    return _get_path(cfg, path)


def effective_settings(object_id: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Every preference path resolved for this operator, for the UI to apply."""
    cfg = config if config is not None else load_yaml_config(config_path())
    stored = load_preferences(object_id)
    return {path: resolve(object_id, path, cfg, stored) for path in sorted(PREFERENCE_PATHS)}


def for_current_operator(path: str, config: dict[str, Any] | None = None) -> Any:
    """Resolve an operational default for whoever is making this request.

    The operator is already on a context variable by the time a handler runs, so
    services deep in the call stack can ask without threading the request down
    through every signature — the same reason audit attribution works.

    Outside a request there is nobody to have a preference, so this is exactly
    the global value. That is the right answer for a background thread and for a
    test that constructs a service directly.
    """
    from app.security.identity import current_operator

    operator = current_operator()
    if operator is None or not operator.object_id:
        cfg = config if config is not None else load_yaml_config(config_path())
        return _get_path(cfg, path)
    return resolve(operator.object_id, path, config)


def global_defaults(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """What each operational path falls back to, so the UI can say "install default".

    Without this the UI can show that a value is set but not what unsetting it
    would produce, which is the question someone asks right before they click.
    """
    cfg = config if config is not None else load_yaml_config(config_path())
    return {path: _get_path(cfg, path) for path in sorted(OPERATIONAL_PATHS)}


# ---------------------------------------------------------------------------
# the rule
# ---------------------------------------------------------------------------


def _validate(path: str, value: Any) -> Any:
    """Reject anything that is not a preference, or that widens what you may do.

    The widening check is the one that matters. Everything else here is
    housekeeping; this is the part that is a security boundary, and it lives next
    to the store rather than in the route handler so that a second caller cannot
    reach the file without passing it.
    """
    if path not in PREFERENCE_PATHS:
        raise PreferenceError(f"Not a per-operator preference: {path}")

    if path in _NARROWING_ONLY:
        safe = _NARROWING_ONLY[path]
        if not isinstance(value, bool):
            raise PreferenceError(f"{path} must be true or false")
        if value is not safe:
            raise PreferenceError(
                f"{path} may only be set to {str(safe).lower()} as a preference. "
                "A preference may narrow what an operator does, never widen it — "
                "the permissive value is an install decision and stays in "
                "config.yaml under settings.manage."
            )
        return value

    if path in OPERATIONAL_PATHS:
        return _validate_operational(path, value)

    return _validate_ui(path, value)


def _validate_operational(path: str, value: Any) -> Any:
    """Same value rules the global settings endpoint applies, so the two agree.

    A preference that accepts a value ``config.yaml`` would reject is a way to
    reach an invalid state through the side door.
    """
    if path == "import.default_batch_mode":
        if value not in {"strict", "mixed"}:
            raise PreferenceError("import.default_batch_mode must be 'strict' or 'mixed'")
        return value
    if path == "adsync.default_policy":
        if value not in {"delta", "initial"}:
            raise PreferenceError("adsync.default_policy must be 'delta' or 'initial'")
        return value
    if isinstance(_PATH_DEFAULTS.get(path), bool) or isinstance(value, bool):
        if not isinstance(value, bool):
            raise PreferenceError(f"{path} must be true or false")
        return value
    raise PreferenceError(f"Unsupported value for {path}: {value!r}")


#: Chrome is stored as-is, but not unboundedly: these files are written from the
#: browser by anyone with a session, so a size ceiling keeps a bug or a bored
#: operator from filling the disk one palette at a time.
_MAX_UI_VALUE_BYTES = 64 * 1024


def _validate_ui(path: str, value: Any) -> Any:
    if not isinstance(value, (str, bool, int, float, list, dict)):
        raise PreferenceError(f"{path} must be a JSON value")
    encoded = json.dumps(value)
    if len(encoded.encode("utf-8")) > _MAX_UI_VALUE_BYTES:
        raise PreferenceError(f"{path} is too large ({_MAX_UI_VALUE_BYTES} byte limit)")
    return value
