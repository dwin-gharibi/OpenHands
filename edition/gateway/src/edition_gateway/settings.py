from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_gateway_container() -> str | None:
    """Container name to attach workspaces to: $HOSTNAME inside Docker, else None (host mode)."""
    import os

    if Path("/.dockerenv").exists():
        return os.environ.get("HOSTNAME")
    return None


class EditionSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="EDITION_", extra="ignore")

    public_url: AnyHttpUrl
    secret_key: SecretStr
    database_url: str
    allowed_origins: list[str] = []

    listen_host: str = "0.0.0.0"  # noqa: S104 - bound inside a container
    public_port: int = 8080
    internal_port: int = 8081
    internal_hostname: str = "gateway"
    gateway_container: str | None = None
    canvas_dir: Path | None = None

    workspace_image: str = "ghcr.io/openhands/agent-canvas:1.47.0"
    workspace_idle_minutes: int = 60
    workspace_start_timeout_s: int = 240
    docker_subnet_pool: str = "10.231.0.0/16"
    docker_subnet_prefix_len: int = 28

    allow_password_login: bool = True
    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: SecretStr | None = None
    bootstrap_org_name: str = "Default"

    default_llm_provider: str | None = None
    default_llm_model: str | None = None
    default_llm_base_url: str | None = None
    default_llm_api_key: SecretStr | None = None

    session_ttl_s: int = 604800
    session_idle_s: int = 86400
    do_not_track: bool = True

    @model_validator(mode="after")
    def _derive_defaults(self) -> "EditionSettings":
        if not self.allowed_origins:
            parts = urlsplit(str(self.public_url))
            self.allowed_origins = [f"{parts.scheme}://{parts.netloc}"]
        if self.gateway_container is None:
            self.gateway_container = _default_gateway_container()
        return self


@lru_cache
def get_settings() -> EditionSettings:
    return EditionSettings()  # type: ignore[call-arg]  # values come from the environment
