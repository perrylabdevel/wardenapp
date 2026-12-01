from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    ad_bind_user: str = Field(default="", alias="AD_BIND_USER")
    ad_bind_password: str = Field(default="", alias="AD_BIND_PASSWORD")
    # Optional, and a different trust from the bind account above: the identity
    # Warden connects to the **sync host** as. Several ADSync cmdlets — run
    # history, connector-space lookups, run profiles, sync cycles — reach the
    # engine through a local named pipe that refuses an unelevated caller, and
    # over WinRM the session is elevated only when the connecting account is a
    # local administrator on that host. The LDAP bind account has no reason to
    # be one, so this exists rather than promoting it.
    #
    # Falls back to AD_BIND_* when unset, which is what every install did before
    # this existed.
    ad_sync_user: str = Field(default="", alias="AD_SYNC_USER")
    ad_sync_password: str = Field(default="", alias="AD_SYNC_PASSWORD")
    azure_tenant_id: str = Field(default="", alias="AZURE_TENANT_ID")
    azure_client_id: str = Field(default="", alias="AZURE_CLIENT_ID")
    azure_client_secret: str = Field(default="", alias="AZURE_CLIENT_SECRET")

    # Direct Oracle write path for institutional student email (GOREMAL).
    # This is the backend MVSU actually has: a dedicated, least-privilege Banner
    # account that may resolve SPRIDEN_ID -> PIDM and maintain one email code.
    # Set these in .env, which is gitignored and never leaves the server.
    banner_db_dsn: str = Field(default="", alias="BANNER_DB_DSN")
    banner_db_user: str = Field(default="", alias="BANNER_DB_USER")
    banner_db_password: str = Field(default="", alias="BANNER_DB_PASSWORD")
    # GOREMAL_EMAL_CODE; 'SCH' at MVSU. No default — posting under the wrong
    # email code writes a real row to the system of record.
    banner_db_email_code: str = Field(default="", alias="BANNER_DB_EMAIL_CODE")
    banner_db_preferred_ind: str = Field(default="N", alias="BANNER_DB_PREFERRED_IND")
    banner_db_disp_web_ind: str = Field(default="Y", alias="BANNER_DB_DISP_WEB_IND")
    banner_db_data_origin: str = Field(default="Banner", alias="BANNER_DB_DATA_ORIGIN")
    banner_db_deactivate_other_rows: bool = Field(
        default=True, alias="BANNER_DB_DEACTIVATE_OTHER_ROWS"
    )
    # Where Banner keeps the UCID, read back into AD's extensionAttribute9.
    # Defaults to Ellucian's UDC identifier map; confirm against your instance
    # with scripts/check_banner_db.py before filling anything from it.
    banner_db_ucid_table: str = Field(default="GOBUMAP", alias="BANNER_DB_UCID_TABLE")
    banner_db_ucid_column: str = Field(default="GOBUMAP_UDC_ID", alias="BANNER_DB_UCID_COLUMN")
    banner_db_ucid_pidm_column: str = Field(
        default="GOBUMAP_PIDM", alias="BANNER_DB_UCID_PIDM_COLUMN"
    )

    # Legacy ORDS service for the same write. Superseded by BANNER_DB_* above and
    # kept for installs whose DBA prefers the REST boundary; when both are set,
    # the direct Oracle path wins.
    banner_email_api_url: str = Field(default="", alias="BANNER_EMAIL_API_URL")
    banner_email_token_url: str = Field(default="", alias="BANNER_EMAIL_TOKEN_URL")
    banner_email_client_id: str = Field(default="", alias="BANNER_EMAIL_CLIENT_ID")
    banner_email_client_secret: str = Field(default="", alias="BANNER_EMAIL_CLIENT_SECRET")
    banner_email_type_code: str = Field(default="", alias="BANNER_EMAIL_TYPE_CODE")
    banner_email_timeout_seconds: float = Field(default=30.0, alias="BANNER_EMAIL_TIMEOUT_SECONDS")
    banner_email_verify_tls: bool = Field(default=True, alias="BANNER_EMAIL_VERIFY_TLS")


#: This host's own settings, layered over `config.yaml`. Gitignored.
#:
#: `config.yaml` is tracked so application settings follow every clone, and
#: every server also has values that are its own — `server.port`, the sign-in
#: redirect URL, trusted hosts, a switch it is trying out. Kept in the tracked
#: file, they made every `git pull` that touched config.yaml stop with "your
#: local changes would be overwritten". In here, a pull never sees them.
LOCAL_CONFIG_NAME = "config.local.yaml"


def local_config_path(config_path: str | Path) -> Path:
    return Path(config_path).with_name(LOCAL_CONFIG_NAME)


def _read_yaml(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping at the top level")
    return data


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """`base` with `override` laid over it. Mappings merge key by key; anything
    else (a list, a scalar) in `override` replaces the base value whole."""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config_layers(path: str | Path = "config.yaml") -> tuple[dict[str, Any], dict[str, Any]]:
    """(the tracked config, this host's overrides) — read separately, for writers."""
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")
    base = _read_yaml(config_path)
    local = {}
    if config_path.name == "config.yaml":
        local_path = local_config_path(config_path)
        if local_path.exists():
            local = _read_yaml(local_path)
    return base, local


def load_yaml_config(path: str | Path = "config.yaml") -> dict[str, Any]:
    """The effective configuration: `config.yaml` with `config.local.yaml` over it."""
    base, local = load_config_layers(path)
    return deep_merge(base, local) if local else base


def get_settings() -> Settings:
    return Settings()


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def ensure_data_dirs(config: dict[str, Any]) -> None:
    paths = config.get("paths", {})
    for key in ("uploads", "audit", "snapshots"):
        rel = paths.get(key, f"data/{key}")
        (project_root() / rel).mkdir(parents=True, exist_ok=True)
    # Per-operator preferences. Not in `paths` because it is not relocatable —
    # one file per operator, keyed on Entra object id, and nothing else reads it.
    (project_root() / "data" / "preferences").mkdir(parents=True, exist_ok=True)
