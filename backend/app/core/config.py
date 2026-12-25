"""Application configuration via Pydantic Settings."""

from __future__ import annotations

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # ── Database ──────────────────────────────────────────────────────
    database_url: str = "postgresql+asyncpg://postgres:postgres@db:5432/brev"

    # ── Auth ──────────────────────────────────────────────────────────
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60 * 24 * 30  # 30 days; browser sessions and access tokens share this TTL
    session_cookie_name: str = "brev_session"
    secure_cookies: bool = False

    # ── App ───────────────────────────────────────────────────────────
    click_event_retention_days: int = 90

    @field_validator("click_event_retention_days")
    @classmethod
    def positive_click_retention(cls, value: int) -> int:
        if value < 1:
            raise ValueError("Click event retention must be at least one day")
        return value

    default_domain: str = "brevl.ink"
    app_name: str = "Brev API"
    cors_origins: list[str] = []
    debug: bool = False
    environment: str = "development"
    docs_enabled: bool = True
    trusted_proxy_headers: bool = False
    cloud_mode: bool = False
    require_verified_email: bool = False
    free_custom_domains: int = 0

    # ── Cloudflare for SaaS (custom domains) ─────────────────────────
    # Optional: a self-hosted deployment that terminates TLS for customer
    # hostnames itself leaves these empty and Brev only keeps its own records.
    cloudflare_api_token: str | None = None
    cloudflare_zone_id: str | None = None

    # ── Transactional email ──────────────────────────────────────────
    # "none" is valid for self-hosted deployments without email. It keeps
    # startup, migrations, and existing-account login available while email-
    # dependent operations fail closed through UnconfiguredMailer.
    email_provider: str = "none"  # smtp | api | none
    email_from: str | None = None
    app_base_url: str = "http://localhost"
    # These are real routes owned by the configured frontend. Tokens are put
    # in the URL fragment so browser/proxy request logs do not receive them.
    frontend_verification_url: str | None = None
    frontend_password_reset_url: str | None = None
    frontend_email_change_url: str | None = None
    # Optional: the page that accepts a domain invitation. A deployment that
    # never shares a domain leaves it empty and the invite falls back to
    # app_base_url; if that is unset too, sending an invite fails loudly rather
    # than mailing a link nobody can open. Deliberately not required: turning
    # email on must never refuse to start because of a sharing feature that is
    # not in use yet.
    frontend_domain_invite_url: str | None = None
    email_verification_expire_minutes: int = 60 * 24
    password_reset_expire_minutes: int = 30
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_starttls: bool = True
    email_api_url: str | None = None
    email_api_token: str | None = None

    # ── Caddy On-Demand TLS ───────────────────────────────────────────
    proxy_origin: str = "http://backend:8000"  # internal docker network
    caddy_admin_api: str = "http://caddy:2019"  # Caddy admin API
    cname_target: str = "proxy.brevl.ink."

    @field_validator("cname_target")
    @classmethod
    def normalize_cname_target(cls, value: str) -> str:
        """Hand back a bare hostname for the dashboard to show.

        The FQDN form with the root dot is valid DNS but several DNS panels
        reject it or store it literally, breaking the CNAME the customer has to
        create.
        """
        return value.strip().rstrip(".").lower()

    # ── Stripe one-time Cloud checkout (Cloud only) ──────────────────
    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None
    stripe_price_id: str | None = None  # one-time Stripe Price ID
    stripe_success_url: str = "https://brevl.ink/app/dashboard?billing=success"
    stripe_cancel_url: str = "https://brevl.ink/app/dashboard?billing=cancelled"
    # One-time Price for a single hosted custom domain. Empty disables the
    # per-domain checkout; the price itself lives only in Stripe.
    stripe_domain_price_id: str | None = None
    stripe_domain_success_url: str = "https://brevl.ink/app/dashboard/domains?domain_checkout=success"
    stripe_domain_cancel_url: str = "https://brevl.ink/app/dashboard/domains?domain_checkout=cancelled"

    @property
    def is_production(self) -> bool:
        return self.environment.lower() in {"prod", "production"}

    @model_validator(mode="after")
    def validate_production_settings(self) -> "Settings":
        if self.email_provider not in {"none", "smtp", "api"}:
            raise ValueError("EMAIL_PROVIDER must be none, smtp, or api")
        if self.is_production:
            if len(self.jwt_secret) < 32:
                raise ValueError("JWT_SECRET must be a strong secret in production")
            if "*" in self.cors_origins:
                raise ValueError("CORS_ORIGINS cannot contain '*' in production")
            if not self.secure_cookies:
                raise ValueError("SECURE_COOKIES must be true in production")
        if self.email_provider in {"smtp", "api"} and not self.email_from:
            raise ValueError("EMAIL_FROM is required when email is enabled")
        if self.email_provider in {"smtp", "api"}:
            for name, value in (
                ("FRONTEND_VERIFICATION_URL", self.frontend_verification_url),
                ("FRONTEND_PASSWORD_RESET_URL", self.frontend_password_reset_url),
                ("FRONTEND_EMAIL_CHANGE_URL", self.frontend_email_change_url),
            ):
                if not value or not value.startswith(("http://", "https://")):
                    raise ValueError(f"{name} must be an absolute http(s) URL when email is enabled")
        return self


settings = Settings()
