"""Settings for the pravo.gov.ru parser."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import urlparse

from dotenv import dotenv_values

ALLOWED_PAGE_SIZES = (10, 30, 100, 200)


class ConfigError(ValueError):
    """Raised when a parser setting is invalid."""


@dataclass(frozen=True)
class Settings:
    base_url: str = "http://publication.pravo.gov.ru"
    storage_path: Path = Path("data/parsers/pravo")
    http_timeout_seconds: float = 60.0
    http_retries: int = 4
    page_size: int = 200
    user_agent: str = "benefits-recommender-pravo-parser/0.1"


def _parse_float(name: str, value: str) -> float:
    try:
        return float(value)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number") from exc


def _parse_int(name: str, value: str) -> int:
    try:
        return int(value)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc


def load_settings(
    env_file: Optional[Path] = Path(".env"),
    environment: Optional[Mapping[str, str]] = None,
) -> Settings:
    """Load settings with precedence: environment > .env > safe defaults."""
    defaults = Settings()
    values: Dict[str, str] = {}
    if env_file is not None and env_file.is_file():
        values.update(
            {key: value for key, value in dotenv_values(env_file).items() if value}
        )
    values.update(environment if environment is not None else os.environ)

    base_url = values.get("PRAVO_BASE_URL", defaults.base_url).rstrip("/")
    storage_path = Path(values.get("PRAVO_STORAGE_PATH", str(defaults.storage_path)))
    timeout = _parse_float(
        "PRAVO_HTTP_TIMEOUT_SECONDS",
        values.get("PRAVO_HTTP_TIMEOUT_SECONDS", str(defaults.http_timeout_seconds)),
    )
    retries = _parse_int(
        "PRAVO_HTTP_RETRIES",
        values.get("PRAVO_HTTP_RETRIES", str(defaults.http_retries)),
    )
    page_size = _parse_int(
        "PRAVO_PAGE_SIZE",
        values.get("PRAVO_PAGE_SIZE", str(defaults.page_size)),
    )
    user_agent = values.get("PRAVO_USER_AGENT", defaults.user_agent).strip()

    parsed_url = urlparse(base_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise ConfigError("PRAVO_BASE_URL must be an absolute HTTP(S) URL")
    if timeout <= 0:
        raise ConfigError("PRAVO_HTTP_TIMEOUT_SECONDS must be greater than zero")
    if retries < 0:
        raise ConfigError("PRAVO_HTTP_RETRIES must not be negative")
    if page_size not in ALLOWED_PAGE_SIZES:
        allowed = ", ".join(str(value) for value in ALLOWED_PAGE_SIZES)
        raise ConfigError(f"PRAVO_PAGE_SIZE must be one of: {allowed}")
    if not user_agent:
        raise ConfigError("PRAVO_USER_AGENT must not be empty")

    return Settings(
        base_url=base_url,
        storage_path=storage_path,
        http_timeout_seconds=timeout,
        http_retries=retries,
        page_size=page_size,
        user_agent=user_agent,
    )
