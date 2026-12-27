from __future__ import annotations

import os
from dataclasses import dataclass


def _csv_setting(name: str, default: str = "") -> tuple[str, ...]:
    return tuple(value.strip() for value in os.getenv(name, default).split(",") if value.strip())


@dataclass(frozen=True)
class Settings:
    database_url: str
    database_ssl_ca: str | None
    youtube_api_key: str | None
    allowed_origins: tuple[str, ...]
    session_secret: str
    admin_username: str
    admin_password_hash: str
    app_environment: str
    trust_proxy_headers: bool

    @property
    def is_production(self) -> bool:
        return self.app_environment.lower() == "production"


def get_settings() -> Settings:
    return Settings(
        database_url=os.getenv("DATABASE_URL", "sqlite:///./copsplaining-local.db"),
        database_ssl_ca=os.getenv("DATABASE_SSL_CA") or None,
        youtube_api_key=os.getenv("YOUTUBE_API_KEY") or None,
        allowed_origins=_csv_setting(
            "ALLOWED_ORIGINS",
            "https://copsplaining.org,https://www.copsplaining.org,http://localhost:8080,http://127.0.0.1:8080",
        ),
        session_secret=os.getenv("SESSION_SECRET", "development-only-change-me"),
        admin_username=os.getenv("ADMIN_USERNAME", ""),
        admin_password_hash=os.getenv("ADMIN_PASSWORD_HASH", ""),
        app_environment=os.getenv("APP_ENV", "development"),
        trust_proxy_headers=os.getenv("TRUST_PROXY_HEADERS", "").lower() == "true",
    )


settings = get_settings()

