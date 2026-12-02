from __future__ import annotations

import copy
import io
from pathlib import Path
from typing import Any
from uuid import uuid4

from ruamel.yaml import YAML

from app.config import deep_merge, load_yaml_config, project_root
from app.file_store import atomic_replace

# Keys operators may change from the Settings UI. Secrets and server bind options
# stay in .env / manual config.yaml edits.
EDITABLE_PATHS: frozenset[str] = frozenset(
    {
        "domains.student",
        "domains.staff",
        "ous.student",
        "ous.staff",
        "defaults.usage_location",
        "defaults.extension_attribute1.student",
        "defaults.extension_attribute1.staff",
        "defaults.extension_attribute2.staff",
        "student_identity_pilot.enabled",
        "student_identity_pilot.allowlist_only",
        "sam_account.max_length",
        "sam_account.suffix_reserve",
        "sam_account.default_suffix_strategy",
        "import.account_enabled",
        "import.force_password_change",
        "import.ms_np_allow_dialin",
        "import.allow_mixed_batch",
        "import.default_batch_mode",
        "adsync.enabled",
        "adsync.host",
        "adsync.execution",
        "adsync.winrm_host",
        "adsync.require_local_host",
        "adsync.default_policy",
        "adsync.auto_sync_after_import",
        "adsync.timeout_seconds",
        "ad_audit.search_base",
        "ad_audit.stale_days",
        "ad_audit.exclude_machine_accounts",
        "ad_audit.disabled_ou",
        "ad_audit.exclude_stale_for_disabled",
        "ad_audit.include_cloud_sign_in",
        "ad_audit.scan_cache_seconds",
        "ad_audit.graph_cache_seconds",
        "ad_audit.cloud_alias.batch_max",
        "ad_audit.cloud_alias.stop_after_failures",
        "ad_audit.cloud_alias.exo_precheck",
        "ad_audit.cloud_alias.exo_precheck_scan",
        "ad_audit.non_person.enabled",
        "ad_audit.non_person.mode",
        "ad_audit.non_person.strict",
        "ad_audit.non_person.sam_denylist",
        "ad_audit.non_person.allowlist",
        "ad_audit.non_person.name_denylist_substrings",
        "licensing.enabled",
        "licensing.usage_location",
        "licensing.usage_location_label",
        "licensing.after_sync_wait_seconds",
        "licensing.cloud_user_timeout_seconds",
        "licensing.cloud_user_poll_seconds",
        "licensing.student.sku_name",
        "licensing.student.sku_id",
        "licensing.staff.sku_name",
        "licensing.staff.sku_id",
        "reports.retention_max_jobs",
        "reports.retention_max_age_days",
        "student_sso_documents.enabled",
        "student_sso_documents.operations.create",
        "student_sso_documents.operations.update",
        "student_sso_documents.operations.link",
        "student_sso_documents.operations.migrate",
        "student_sso_documents.operations.edit",
        "student_sso_documents.operations.rename",
        "notifications.account_created.enabled",
        "notifications.account_created.attach_sso_pdf",
        "notifications.account_created.allow_work1",
        "notifications.account_created.from_address",
        "notifications.account_created.reply_to",
        "notifications.account_created.subject",
        "notifications.account_created.max_per_run",
        "notifications.account_created.stop_after_failures",
        "notifications.sso_document.enabled",
        "notifications.sso_document.subject",
        "notifications.sso_document.max_per_run",
        "notifications.sso_document.stop_after_failures",
        "notifications.pilot_migration_notice.enabled",
        "notifications.pilot_migration_notice.subject",
        "notifications.pilot_migration_notice.max_per_run",
        "notifications.password_reset_url",
        "confirmations.suppress_for_admins",
    }
)

#: Microsoft's self-service reset portal — where a person who has forgotten
#: their password goes. Both the create-time notice and the on-demand handout
#: print this one value, and so does the PDF, because a "printable copy of these
#: instructions" that disagrees with the mail is worse than no copy.
#:
#: It lives here rather than in `app.notifications` because the PDF renderer
#: needs it too, and `app.documents` must not import the mail composer.
DEFAULT_PASSWORD_RESET_URL = "https://passwordreset.microsoftonline.com"

_PATH_DEFAULTS: dict[str, Any] = {
    "domains.student": "mvsu.edu",
    "domains.staff": "mvsu.edu",
    "defaults.usage_location": "US",
    "sam_account.max_length": 20,
    "sam_account.suffix_reserve": 3,
    "sam_account.default_suffix_strategy": "numeric",
    "import.account_enabled": True,
    "import.force_password_change": False,
    "import.ms_np_allow_dialin": True,
    "import.allow_mixed_batch": False,
    "import.default_batch_mode": "strict",
    "adsync.enabled": False,
    "adsync.default_policy": "delta",
    "adsync.auto_sync_after_import": False,
    "adsync.timeout_seconds": 300,
    "ad_audit.stale_days": 365,
    "ad_audit.exclude_machine_accounts": True,
    "ad_audit.include_cloud_sign_in": True,
    "ad_audit.scan_cache_seconds": 600,
    "ad_audit.graph_cache_seconds": 1800,
    "ad_audit.cloud_alias.batch_max": 50,
    "ad_audit.cloud_alias.stop_after_failures": 5,
    "ad_audit.non_person.enabled": False,
    "ad_audit.non_person.mode": "exclude",
    "ad_audit.non_person.strict": False,
    "licensing.enabled": False,
    "licensing.usage_location": "US",
    "licensing.usage_location_label": "United States",
    "licensing.after_sync_wait_seconds": 20,
    "licensing.cloud_user_timeout_seconds": 180,
    "licensing.cloud_user_poll_seconds": 15,
    "student_sso_documents.enabled": True,
    "student_sso_documents.operations.create": True,
    "student_sso_documents.operations.update": True,
    "student_sso_documents.operations.link": True,
    "student_sso_documents.operations.migrate": True,
    "student_sso_documents.operations.edit": True,
    "student_sso_documents.operations.rename": True,
    # Ships disabled. Enabling it sends real mail to real people, and it needs a
    # Graph Mail.Send grant scoped to the Help Desk mailbox first.
    "notifications.account_created.enabled": False,
    "notifications.account_created.attach_sso_pdf": True,
    "notifications.account_created.allow_work1": False,
    "notifications.account_created.from_address": "helpdesk@mvsu.edu",
    "notifications.account_created.reply_to": "helpdesk@mvsu.edu",
    "notifications.account_created.subject": "Your MVSU account is ready",
    "notifications.account_created.max_per_run": 250,
    "notifications.account_created.stop_after_failures": 5,
    # Same Graph grant, separate decision: the notice above fires on new
    # accounts, this one arms a button that mails whatever is selected.
    "notifications.sso_document.enabled": False,
    "notifications.sso_document.subject": "Your MVSU SSO account — login instructions",
    "notifications.sso_document.max_per_run": 250,
    "notifications.sso_document.stop_after_failures": 5,
    # Mails every selected student their future address. Its own decision.
    "notifications.pilot_migration_notice.enabled": False,
    "notifications.pilot_migration_notice.subject": "Your MVSU student email address is changing",
    "notifications.pilot_migration_notice.max_per_run": 250,
    "notifications.password_reset_url": DEFAULT_PASSWORD_RESET_URL,
    # Off, and the only honest default. The consent dialog is where an operator
    # reads *which* accounts a batch names before it runs, and turning it off
    # trades that reading for a click. An install that has decided the trade is
    # worth it for its admins can say so here; nothing else may say it, which is
    # why this is not a per-operator preference — see app/preferences/store.py,
    # where the rule is that a preference may narrow what you may do and never
    # widen it.
    "confirmations.suppress_for_admins": False,
}


def password_reset_url(config: dict[str, Any]) -> str:
    """`notifications.password_reset_url`, or Microsoft's portal.

    A key that is present but **empty** is a decision — SSPR is not enabled in
    this tenant — so it is honoured rather than falling back. Hence the
    membership test instead of `.get(key) or DEFAULT`: sending someone to a
    reset page they cannot complete is worse than telling them to call.
    """
    notifications = config.get("notifications", {}) or {}
    if "password_reset_url" not in notifications:
        return DEFAULT_PASSWORD_RESET_URL
    return str(notifications.get("password_reset_url") or "").strip()

_BOOL_PATHS = frozenset(
    {
        "import.account_enabled",
        "import.force_password_change",
        "import.ms_np_allow_dialin",
        "import.allow_mixed_batch",
        "adsync.enabled",
        "adsync.require_local_host",
        "adsync.auto_sync_after_import",
        "ad_audit.exclude_machine_accounts",
        "ad_audit.exclude_stale_for_disabled",
        "ad_audit.include_cloud_sign_in",
        "ad_audit.cloud_alias.exo_precheck",
        "ad_audit.cloud_alias.exo_precheck_scan",
        "ad_audit.non_person.enabled",
        "ad_audit.non_person.strict",
        "licensing.enabled",
        "student_identity_pilot.enabled",
        "student_identity_pilot.allowlist_only",
        "student_sso_documents.enabled",
        "student_sso_documents.operations.create",
        "student_sso_documents.operations.update",
        "student_sso_documents.operations.link",
        "student_sso_documents.operations.migrate",
        "student_sso_documents.operations.edit",
        "student_sso_documents.operations.rename",
        "notifications.account_created.enabled",
        "notifications.account_created.attach_sso_pdf",
        "notifications.account_created.allow_work1",
        "notifications.sso_document.enabled",
        "notifications.pilot_migration_notice.enabled",
        "confirmations.suppress_for_admins",
    }
)

# List-valued settings — the UI submits comma/newline separated text.
_LIST_PATHS = frozenset(
    {
        "ad_audit.non_person.sam_denylist",
        "ad_audit.non_person.allowlist",
        "ad_audit.non_person.name_denylist_substrings",
    }
)


def _coerce_list(value: Any) -> list[str]:
    if isinstance(value, str):
        parts = [part.strip() for chunk in value.split("\n") for part in chunk.split(",")]
    elif isinstance(value, (list, tuple)):
        parts = [str(item).strip() for item in value]
    else:
        raise ValueError("Expected a list or comma-separated text")
    return [part for part in parts if part]


def config_path() -> Path:
    return project_root() / "config.yaml"


def _get_path(data: dict[str, Any], dotted: str) -> Any:
    node: Any = data
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return _PATH_DEFAULTS.get(dotted)
        node = node[part]
    return node


def _set_path(data: dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    node = data
    for part in parts[:-1]:
        child = node.setdefault(part, {})
        if not isinstance(child, dict):
            raise ValueError(f"Cannot set {dotted}: parent is not a mapping")
        node = child
    node[parts[-1]] = value


def get_editable_settings(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Flatten editable config paths for the Settings UI."""
    cfg = config if config is not None else load_yaml_config(config_path())
    return {path: _get_path(cfg, path) for path in sorted(EDITABLE_PATHS)}


def apply_editable_updates(config: dict[str, Any], updates: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Merge allowed updates into a config copy. Returns list of paths changed."""
    unknown = sorted(set(updates) - set(EDITABLE_PATHS))
    if unknown:
        raise ValueError(f"Unsupported settings: {', '.join(unknown)}")

    changed: list[str] = []
    merged = copy.deepcopy(config)
    for path, value in updates.items():
        if value is None or value == "":
            continue
        if path == "import.default_batch_mode" and value not in {"strict", "mixed"}:
            raise ValueError("import.default_batch_mode must be 'strict' or 'mixed'")
        if path == "adsync.default_policy" and value not in {"delta", "initial"}:
            raise ValueError("adsync.default_policy must be 'delta' or 'initial'")
        if path == "ad_audit.non_person.mode" and value not in {"exclude", "report"}:
            raise ValueError("ad_audit.non_person.mode must be 'exclude' or 'report'")
        if path in _LIST_PATHS:
            value = _coerce_list(value)
        if path == "sam_account.default_suffix_strategy" and value not in {"numeric", "id_suffix"}:
            raise ValueError("sam_account.default_suffix_strategy must be 'numeric' or 'id_suffix'")
        if path in {
            "sam_account.max_length",
            "sam_account.suffix_reserve",
            "ad_audit.stale_days",
            "ad_audit.scan_cache_seconds",
            "ad_audit.graph_cache_seconds",
            "ad_audit.cloud_alias.batch_max",
            "ad_audit.cloud_alias.stop_after_failures",
            "notifications.account_created.max_per_run",
            "notifications.account_created.stop_after_failures",
            "notifications.sso_document.max_per_run",
            "notifications.sso_document.stop_after_failures",
            "notifications.pilot_migration_notice.max_per_run",
            "adsync.timeout_seconds",
            "licensing.after_sync_wait_seconds",
            "licensing.cloud_user_timeout_seconds",
            "licensing.cloud_user_poll_seconds",
            "reports.retention_max_jobs",
            "reports.retention_max_age_days",
        }:
            value = int(value)
            if value < 0:
                raise ValueError(f"{path} must be >= 0")
        if path in _BOOL_PATHS:
            value = bool(value)

        current = _get_path(merged, path)
        if current != value:
            _set_path(merged, path, value)
            changed.append(path)

    return merged, changed


def _has_path(data: dict[str, Any], dotted: str) -> bool:
    node: Any = data
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return True


def _raw_path(data: dict[str, Any], dotted: str) -> Any:
    node: Any = data
    for part in dotted.split("."):
        node = node[part]
    return node


def _del_path(data: dict[str, Any], dotted: str) -> None:
    """Remove a key, and any mapping it leaves empty on the way back up."""
    parts = dotted.split(".")
    trail: list[tuple[dict[str, Any], str]] = []
    node: Any = data
    for part in parts:
        if not isinstance(node, dict) or part not in node:
            return
        trail.append((node, part))
        node = node[part]
    parent, key = trail.pop()
    del parent[key]
    while trail:
        parent, key = trail.pop()
        if parent[key] == {}:
            del parent[key]
        else:
            break


def save_editable_updates(updates: dict[str, Any], path: Path | None = None) -> list[str]:
    """Apply Settings edits to this host's config.local.yaml. Returns what changed.

    Validation runs against the effective config (both files merged). The write
    never touches the tracked config.yaml: every Settings save used to land in
    it for any key the host did not already override, and the next `git pull`
    on the server stopped with "your local changes would be overwritten" — the
    conflict the override file exists to end. Now a changed key is written to
    config.local.yaml, and a key set back to the committed value is *removed*
    from it, so the local file holds only what actually differs and a later
    change to the committed default reaches this host.
    """
    from app.config import load_config_layers, local_config_path

    target = path or config_path()
    base, local = load_config_layers(target)
    merged, changed = apply_editable_updates(deep_merge(base, local), updates)
    if not changed:
        return []
    new_local = copy.deepcopy(local)
    for dotted in changed:
        value = _get_path(merged, dotted)
        if _has_path(base, dotted) and _raw_path(base, dotted) == value:
            _del_path(new_local, dotted)
        else:
            _set_path(new_local, dotted, value)
    if new_local != local:
        save_yaml_config(new_local, local_config_path(target))
    return changed


def save_yaml_config(config: dict[str, Any], path: Path | None = None) -> None:
    target = path or config_path()
    yaml = YAML()
    yaml.preserve_quotes = True
    document = yaml.load(target.read_text(encoding="utf-8")) if target.exists() else {}

    def merge(current, desired):
        # Update the round-trip mapping in place so untouched keys retain their
        # comments, scalar styles and ordering, including comments inside lists.
        for key in list(current):
            if key not in desired:
                del current[key]
        for key, value in desired.items():
            if isinstance(value, dict) and isinstance(current.get(key), dict):
                merge(current[key], value)
            elif key not in current or current[key] != value:
                current[key] = value

    document = document if document is not None else {}
    merge(document, config)
    output = io.StringIO()
    yaml.dump(document, output)
    text = output.getvalue()
    tmp = target.with_name(f".{target.name}.tmp-{uuid4().hex}")
    with tmp.open("w", encoding="utf-8") as handle:
        handle.write(text)
    atomic_replace(tmp, target)
