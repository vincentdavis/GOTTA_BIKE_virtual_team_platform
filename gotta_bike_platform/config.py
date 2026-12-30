"""Application configuration using pydantic-settings."""

from pydantic import Field, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Django Core
    secret_key: str = Field(
        default="django-insecure-change-me-in-production",
        description="Django secret key for cryptographic signing",
    )
    debug: bool = Field(
        default=False,
        description="Enable debug mode (never use True in production)",
    )
    allowed_hosts_str: str = Field(
        default="localhost,127.0.0.1",
        alias="ALLOWED_HOSTS",
        description="Comma-separated list of allowed host/domain names",
    )
    internal_ips_str: str = Field(
        default="127.0.0.1",
        alias="INTERNAL_IPS",
        description="Comma-separated internal IPs for debug toolbar",
    )
    admin_path: str = Field(
        default="",
        description="Long random path to serve the Django admin from (blank = /admin/)",
    )
    hsts_seconds: int = Field(
        default=31536000,
        alias="SECURE_HSTS_SECONDS",
        description="HSTS max-age in seconds (0 disables). Lower it to trial HSTS before committing.",
    )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def allowed_hosts(self) -> list[str]:
        """Allowed hosts as a list.

        Returns:
            List of allowed host strings.

        """
        return [h.strip() for h in self.allowed_hosts_str.split(",") if h.strip()]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def csrf_trusted_origins(self) -> list[str]:
        """Origins Django will accept unsafe requests from, derived from ALLOWED_HOSTS.

        Derived rather than configured separately so the two cannot drift apart: a host added
        to ALLOWED_HOSTS and forgotten here would fail CSRF on every form post, which surfaces
        as a confusing 403 rather than a misconfiguration. Since Django 4.0 each entry must
        carry a scheme, and a leading-dot wildcard host becomes an explicit ``*`` subdomain
        pattern. ``*`` on its own has no origin form and is skipped.

        Returns:
            Scheme-qualified origins for CSRF_TRUSTED_ORIGINS.

        """
        origins: list[str] = []
        for host in self.allowed_hosts:
            if host == "*":
                continue
            scheme = "http" if host in ("localhost", "127.0.0.1", "[::1]") else "https"
            origins.append(f"{scheme}://*{host}" if host.startswith(".") else f"{scheme}://{host}")
        return origins

    @computed_field  # type: ignore[prop-decorator]
    @property
    def internal_ips(self) -> list[str]:
        """Internal IPs as a list.

        Returns:
            List of internal IP strings.

        """
        return [ip.strip() for ip in self.internal_ips_str.split(",") if ip.strip()]

    # Database
    database_url: str = Field(
        default="sqlite:///db.sqlite3",
        description="Database connection URL",
    )
    db_conn_max_age: int = Field(
        default=60,
        description="Seconds Django keeps a DB connection open for reuse (0 = close after every request). "
        "Each web thread and background process holds up to one connection for this long, so lower it "
        "(or set 0) if Postgres runs out of connections ('too many clients already').",
    )

    # S3 Storage (Railway.app or any S3-compatible service)
    aws_s3_endpoint_url: str | None = Field(
        default=None,
        description="S3 endpoint URL (e.g., https://storage.railway.app)",
    )
    aws_s3_region_name: str = Field(
        default="auto",
        description="S3 region name",
    )
    aws_access_key_id: str | None = Field(
        default=None,
        description="S3 access key ID",
    )
    aws_secret_access_key: str | None = Field(
        default=None,
        description="S3 secret access key",
    )
    aws_storage_bucket_name: str | None = Field(
        default=None,
        description="S3 bucket name for static/media files",
    )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def use_s3_storage(self) -> bool:
        """Check if S3 storage is configured.

        Returns:
            True if all required S3 settings are provided.

        """
        return all([
            self.aws_s3_endpoint_url,
            self.aws_access_key_id,
            self.aws_secret_access_key,
            self.aws_storage_bucket_name,
        ])

    # Logfire (optional)
    logfire_token: str | None = Field(
        default=None,
        description="Logfire API token for observability",
    )
    logfire_environment: str = Field(
        default="development",
        description="Logfire environment name (e.g., development, staging, production)",
    )

    # Discord OAuth (for user authentication)
    discord_client_id: str | None = Field(
        default=None,
        description="Discord OAuth application client ID",
    )
    discord_client_secret: str | None = Field(
        default=None,
        description="Discord OAuth application client secret",
    )

    # Google Service Account
    google_credentials_base64: str | None = Field(
        default=None,
        description="Base64-encoded Google service account JSON credentials",
    )

    # zwiftgopher TTT optimizer API (used by the TTT planner compare panel)
    zwift_gopher_api: str | None = Field(
        default=None,
        description="zwiftgopher.com API key (Bearer token) for the TTT optimize endpoint",
    )

    # GOTTA_BIKE Zwift API service (official Zwift OAuth connect flow). The
    # platform talks to this private microservice over the internal Railway
    # network for the /user/zauth page. See apps/zwift/client.py.
    zwift_api_base_url: str | None = Field(
        default=None,
        alias="ZWIFT_API_BASE_URL",
        description="Base URL of the GOTTA_BIKE Zwift API service (internal Railway URL)",
    )
    zwift_app_api_key: str | None = Field(
        default=None,
        alias="ZWIFT_APP_API_KEY",
        description="Per-app X-API-Key for the Zwift API service OAuth/status endpoints",
    )
    # Separate from the per-app key above, and deliberately so. The app key resolves to an
    # app name on the service and can only reach that app's own users; the service key can
    # request arbitrary zwids, which is what the rider-profile batch needs in order to cover
    # members who never linked Zwift. Two keys because they grant different reach.
    zwift_service_api_key: str | None = Field(
        default=None,
        alias="ZWIFT_SERVICE_API_KEY",
        description="Service X-API-Key for the Zwift API service's zwid-keyed batch endpoints",
    )
    # Our app's name as the zauth service knows it. Used only to ask the service "which
    # riders are linked to this app" -- the service derives the app name from the per-app
    # key for app-scoped calls, but the zwid batch runs under the service key, so the name
    # has to be stated.
    zwift_connected_app_name: str | None = Field(
        default=None,
        alias="ZWIFT_CONNECTED_APP_NAME",
        description="This platform's app name on the Zwift API service, for connected-rider batches",
    )

    # CORS
    cors_allowed_origins_str: str = Field(
        default="",
        alias="CORS_ALLOWED_ORIGINS",
        description="Comma-separated list of allowed CORS origins (use * for all)",
    )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def cors_allowed_origins(self) -> list[str]:
        """CORS allowed origins as a list.

        Returns:
            List of allowed origin strings.

        """
        if not self.cors_allowed_origins_str:
            return []
        return [o.strip() for o in self.cors_allowed_origins_str.split(",") if o.strip()]

    # Superuser (optional - for auto-creation)
    superuser_username: str | None = Field(
        default=None,
        description="Default superuser username for auto-creation",
    )
    superuser_email: str | None = Field(
        default=None,
        description="Default superuser email for auto-creation",
    )
    superuser_password: str | None = Field(
        default=None,
        description="Default superuser password for auto-creation",
    )


settings = Settings()  # ty:ignore[missing-argument]
