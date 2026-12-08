"""User-scoped configuration storage for Coppr for KiCad.

Secrets (such as the Coppr API key) are stored strictly in the user's OS
configuration directory with owner-only permissions on POSIX (0600) and are
never written into KiCad project directories. A "Sign in with Coppr" session
lives in its own file beside this one (``auth.py``); ``auth_mode`` says which
credential the plugin presents: ``api_key`` or ``session``.
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from .version import DEFAULT_API_URL, DEFAULT_LIB_NAME

ENV_CONFIG_PATH = "COPPR_KICAD_CONFIG_PATH"
_LOCALHOST_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_LIB_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
AUTH_MODE_API_KEY = "api_key"
AUTH_MODE_SESSION = "session"
AUTH_MODES = (AUTH_MODE_API_KEY, AUTH_MODE_SESSION)


class ConfigError(ValueError):
    """Raised when configuration values are invalid or unsafe."""


@dataclasses.dataclass
class CopprConfig:
    api_url: str = DEFAULT_API_URL
    api_key: str = ""
    copper_cli_path: str = ""
    default_lib_name: str = DEFAULT_LIB_NAME
    request_timeout_s: float = 30.0
    auth_mode: str = AUTH_MODE_API_KEY

    def to_dict(self) -> dict:
        return {
            "api_url": self.api_url,
            "api_key": self.api_key,
            "auth_mode": normalize_auth_mode(self.auth_mode),
            "copper_cli_path": self.copper_cli_path,
            "default_lib_name": self.default_lib_name,
            "request_timeout_s": self.request_timeout_s,
        }

    def safe_summary(self) -> dict:
        """Return a log-safe dictionary with the API key masked."""
        return {
            "api_url": self.api_url,
            "api_key": mask_api_key(self.api_key),
            "auth_mode": normalize_auth_mode(self.auth_mode),
            "copper_cli_path": self.copper_cli_path,
            "default_lib_name": self.default_lib_name,
            "request_timeout_s": self.request_timeout_s,
        }


def validate_api_url(url: str) -> str:
    """Validate and normalize the Coppr API base URL.

    Allows HTTPS URLs for remote hosts and HTTP only for loopback addresses
    (localhost, 127.0.0.1, ::1) used in local development and tests.
    """
    raw = (url or "").strip()
    if not raw:
        return DEFAULT_API_URL
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme not in ("https", "http"):
        raise ConfigError(
            f"Unsupported API URL scheme {scheme!r}: use https:// (or http://localhost for local testing)."
        )
    if not host:
        raise ConfigError(f"API URL {raw!r} is missing a hostname.")
    if scheme == "http" and host not in _LOCALHOST_HOSTS:
        raise ConfigError(
            f"Refusing insecure HTTP for remote host {host!r}: use https:// to protect your API key."
        )
    if parsed.username or parsed.password:
        raise ConfigError("API URL must not embed credentials in the URL.")
    if parsed.query or parsed.fragment:
        raise ConfigError("API URL must be a base origin/path without query or fragment.")
    return raw.rstrip("/")


def normalize_auth_mode(mode: object) -> str:
    """``session`` or ``api_key``; anything else (an older file has none) is ``api_key``."""
    value = str(mode or "").strip().lower()
    return value if value in AUTH_MODES else AUTH_MODE_API_KEY


def validate_lib_name(name: str) -> str:
    """Validate a KiCad project library nickname (e.g. 'coppr')."""
    cleaned = (name or "").strip()
    if not cleaned:
        return DEFAULT_LIB_NAME
    if not _LIB_NAME_RE.match(cleaned):
        raise ConfigError(
            f"Invalid library name {cleaned!r}: use letters, digits, '.', '_' or '-' (starting with alphanumeric)."
        )
    return cleaned


def mask_api_key(api_key: str) -> str:
    """Mask an API key for safe display or diagnostics."""
    key = (api_key or "").strip()
    if not key:
        return ""
    if len(key) <= 10:
        return "*" * len(key)
    return f"{key[:8]}...{key[-4:]}"


def default_config_path() -> Path:
    """Return the OS-standard user configuration file path."""
    override = os.environ.get(ENV_CONFIG_PATH, "").strip()
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = os.environ.get("APPDATA", "").strip()
        root = Path(base) if base else (Path.home() / "AppData" / "Roaming")
        return root / "coppr-kicad" / "config.json"
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    root = Path(xdg).expanduser() if xdg else (Path.home() / ".config")
    return root / "coppr-kicad" / "config.json"


def load_config(path: Optional[Path] = None, *, strict: bool = False) -> CopprConfig:
    """Load configuration from disk, returning safe defaults if absent."""
    target = Path(path) if path is not None else default_config_path()
    if not target.is_file():
        return CopprConfig()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ConfigError("Configuration file root must be a JSON object.")
    except (OSError, json.JSONDecodeError, ConfigError) as exc:
        if strict:
            raise ConfigError(f"Failed to read config {target}: {exc}") from exc
        return CopprConfig()

    try:
        api_url = validate_api_url(str(raw.get("api_url") or DEFAULT_API_URL))
    except ConfigError:
        if strict:
            raise
        api_url = DEFAULT_API_URL

    try:
        lib_name = validate_lib_name(str(raw.get("default_lib_name") or DEFAULT_LIB_NAME))
    except ConfigError:
        if strict:
            raise
        lib_name = DEFAULT_LIB_NAME

    try:
        timeout = float(raw.get("request_timeout_s", 30.0))
        if timeout <= 0 or timeout > 600:
            timeout = 30.0
    except (TypeError, ValueError):
        timeout = 30.0

    return CopprConfig(
        api_url=api_url,
        api_key=str(raw.get("api_key") or "").strip(),
        copper_cli_path=str(raw.get("copper_cli_path") or "").strip(),
        default_lib_name=lib_name,
        request_timeout_s=timeout,
        auth_mode=normalize_auth_mode(raw.get("auth_mode")),
    )


def save_config(cfg: CopprConfig, path: Optional[Path] = None) -> Path:
    """Atomically save user configuration with 0600 permissions on POSIX."""
    normalized = CopprConfig(
        api_url=validate_api_url(cfg.api_url),
        api_key=(cfg.api_key or "").strip(),
        copper_cli_path=(cfg.copper_cli_path or "").strip(),
        default_lib_name=validate_lib_name(cfg.default_lib_name),
        request_timeout_s=float(cfg.request_timeout_s) if cfg.request_timeout_s > 0 else 30.0,
        auth_mode=normalize_auth_mode(cfg.auth_mode),
    )
    target = Path(path) if path is not None else default_config_path()
    existed_dir = target.parent.is_dir()
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt" and not existed_dir:
        try:
            os.chmod(target.parent, 0o700)
        except OSError:
            pass

    payload = json.dumps(normalized.to_dict(), indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name != "nt":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target
