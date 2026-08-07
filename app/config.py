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

    # Optional ORDS service for writing institutional student email to Banner.
    banner_email_api_url: str = Field(default="", alias="BANNER_EMAIL_API_URL")
    banner_email_token_url: str = Field(default="", alias="BANNER_EMAIL_TOKEN_URL")
    banner_email_client_id: str = Field(default="", alias="BANNER_EMAIL_CLIENT_ID")
    banner_email_client_secret: str = Field(default="", alias="BANNER_EMAIL_CLIENT_SECRET")
    banner_email_type_code: str = Field(default="", alias="BANNER_EMAIL_TYPE_CODE")
    banner_email_timeout_seconds: float = Field(default=30.0, alias="BANNER_EMAIL_TIMEOUT_SECONDS")
    banner_email_verify_tls: bool = Field(default=True, alias="BANNER_EMAIL_VERIFY_TLS")


def load_yaml_config(path: str | Path = "config.yaml") -> dict[str, Any]:
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")
    with config_path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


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
