import base64
import binascii
import hashlib
import hmac
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_gateway_container() -> str | None:
    """Container name to attach workspaces to: $HOSTNAME inside Docker, else None (host mode)."""
    import os

    if Path("/.dockerenv").exists():
        return os.environ.get("HOSTNAME")
    return None


def _decode_secret_key(raw: str) -> bytes:
    """Decode standard or URL-safe base64 (padding optional); require >= 32 bytes."""
    text = raw.strip()
    padded = text + "=" * (-len(text) % 4)
    try:
        key = base64.b64decode(padded.replace("-", "+").replace("_", "/"), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("EDITION_SECRET_KEY must be base64-encoded") from None
    if len(key) < 32:
        raise ValueError("EDITION_SECRET_KEY must decode to at least 32 bytes")
    return key


def _derive_instance_id(secret_key: bytes) -> str:
    """Stable per installation (it follows the secret key) and reveals nothing about the key."""
    return hmac.new(secret_key, b"edition/instance-id", hashlib.sha256).hexdigest()[:12]


class EditionSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EDITION_", extra="ignore", hide_input_in_errors=True
    )

    public_url: AnyHttpUrl
    secret_key: SecretStr
    database_url: str
    allowed_origins: list[str] = []

    listen_host: str = "0.0.0.0"  # noqa: S104 - bound inside a container
    public_port: int = 8080
    internal_port: int = 8081
    internal_hostname: str = "gateway"
    gateway_container: str | None = None
    # Labels every Docker resource this installation creates (``edition.instance``), so cleanup
    # and the orphan sweep never touch another installation's workspaces on a shared daemon.
    # Default: derived from the secret key.
    instance_id: str = ""
    canvas_dir: Path | None = None
    # The browser editor (VS Code) under /vscode. Off by default: its pages run script in the
    # gateway's origin, so the agent's workspace could act as the person there (see README).
    editor_enabled: bool = False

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

    @field_validator("secret_key")
    @classmethod
    def _validate_secret_key(cls, value: SecretStr) -> SecretStr:
        _decode_secret_key(value.get_secret_value())
        return value

    def secret_key_bytes(self) -> bytes:
        return _decode_secret_key(self.secret_key.get_secret_value())

    @model_validator(mode="after")
    def _derive_defaults(self) -> "EditionSettings":
        if not self.allowed_origins:
            parts = urlsplit(str(self.public_url))
            self.allowed_origins = [f"{parts.scheme}://{parts.netloc}"]
        if self.gateway_container is None:
            self.gateway_container = _default_gateway_container()
        self.instance_id = self.instance_id.strip() or _derive_instance_id(self.secret_key_bytes())
        return self


@lru_cache
def get_settings() -> EditionSettings:
    return EditionSettings()  # type: ignore[call-arg]  # values come from the environment
