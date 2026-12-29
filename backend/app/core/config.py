import warnings
from typing import Annotated, Literal, Self

from pydantic import (
    EmailStr,
    HttpUrl,
    PostgresDsn,
    computed_field,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Environment = Literal["local", "preview", "staging", "production"]

# The staging bucket of the current app (staging_drawings_block8e.py in the
# July 16 transfer package). A preview never uses it, whatever else is set.
KNOWN_OPERATIONAL_S3_BUCKETS = ("vrinspector-files",)

# Settings a deployed server (preview, staging, production) must be given
# explicitly: none of them falls back to a default (increment 28).
REQUIRED_OUTSIDE_LOCAL = (
    "FRONTEND_HOST",
    "APP_PUBLIC_URL",
    "AWS_REGION",
    "SMTP_HOST",
    "EMAILS_FROM_EMAIL",
)

# A comma-separated list in the environment ("a.example, b.example").
CommaList = Annotated[list[str], NoDecode]


def _split_list(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Use top level .env file (one level above ./backend/)
        env_file="../.env",
        env_ignore_empty=True,
        extra="ignore",
    )
    API_V1_STR: str = "/api/v1"
    FRONTEND_HOST: str = "http://localhost:5173"
    FASTAPI_ENV: Literal["development"] | None = None
    # Where this server runs (increment 28). ``local`` is a developer machine
    # or CI and is what FASTAPI_ENV=development means when ENVIRONMENT is not
    # set. Every other server must say what it is: there is no default, so a
    # deployed server that forgets it refuses to start.
    ENVIRONMENT: Environment | None = None

    PROJECT_NAME: str
    SENTRY_DSN: HttpUrl | None = None
    DATABASE_URL: PostgresDsn

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def _use_psycopg_driver(cls, value: str | PostgresDsn) -> str:
        database_url = str(value)
        for scheme in ("postgres://", "postgresql://"):
            if database_url.startswith(scheme):
                return database_url.replace(scheme, "postgresql+psycopg://", 1)
        return database_url

    # --- Auth0 (identity provider; Hard Rule: Auth0 `sub` is the identity anchor) ---
    # Tenant domain, e.g. "example.us.auth0.com" (no scheme, no trailing slash).
    AUTH0_DOMAIN: str
    # API identifier registered in Auth0 ("audience" of access tokens).
    # The legacy backend used the env key AUTH0_API_AUDIENCE; keep the same name.
    AUTH0_API_AUDIENCE: str
    # Optional override, e.g. for a custom domain. Defaults to https://{AUTH0_DOMAIN}/
    AUTH0_ISSUER: str | None = None
    AUTH0_ALGORITHMS: list[str] = ["RS256"]
    # Seconds to cache the tenant JWKS before refreshing.
    AUTH0_JWKS_CACHE_SECONDS: int = 3600
    # Namespaced custom claim an Auth0 Action may use to copy the email into the
    # access token (access tokens for an API do not carry `email` by default).
    # The Action must also set `email_verified` in the same namespace
    # (https://vrinspector.com/email_verified): without it the address counts as
    # not verified and cannot pick up an invitation (development.md).
    AUTH0_EMAIL_CLAIM: str = "https://vrinspector.com/email"
    # If the access token carries no email claim, look it up at /userinfo
    # (result cached per token until the token expires).
    AUTH0_USERINFO_FALLBACK: bool = True

    @computed_field  # type: ignore[prop-decorator]
    @property
    def auth0_issuer(self) -> str:
        if self.AUTH0_ISSUER:
            return self.AUTH0_ISSUER
        return f"https://{self.AUTH0_DOMAIN}/"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def auth0_jwks_url(self) -> str:
        return f"https://{self.AUTH0_DOMAIN}/.well-known/jwks.json"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def auth0_userinfo_url(self) -> str:
        return f"https://{self.AUTH0_DOMAIN}/userinfo"

    # --- S3 (Hard Rule 8: file storage is S3 only) ---
    # Bucket and region are configuration, not secrets. AWS credentials come
    # from the runtime (instance role / env vars) and are never in the repo.
    # No default (increment 28): every server names its bucket.
    S3_BUCKET: str
    AWS_REGION: str = "us-east-1"
    # Lifetimes of presigned URLs (seconds), as deployed on staging.
    S3_PRESIGN_PUT_SECONDS: int = 600
    S3_PRESIGN_GET_SECONDS: int = 3600
    # Largest photo accepted as evidence (increment 23). The server reads every
    # uploaded photo once to check it, so this also bounds memory per request.
    PHOTO_MAX_BYTES: int = 30 * 1024 * 1024

    # --- Weather (Block 5, increment 10.5): Open-Meteo, free, no API key ---
    WEATHER_GEOCODING_URL: str = "https://geocoding-api.open-meteo.com/v1/search"
    WEATHER_FORECAST_URL: str = "https://api.open-meteo.com/v1/forecast"
    WEATHER_TIMEOUT_SECONDS: float = 4.0
    # Readings are cached in process per location; Open-Meteo updates every
    # 15 minutes, so ten minutes keeps a crew's repeated opens to one call.
    WEATHER_CACHE_SECONDS: int = 600

    # --- ITP starter library (increment 13.7) ---
    # Seed the starter master templates (app/itp-library.json) the first time
    # an account with no masters lists them. Off only in tests that need an
    # empty list.
    ITP_STARTER_LIBRARY: bool = True

    # --- Outbound email (increment 13.5; Block 7.1 pulled forward) ---
    # One SMTP service for every email the app sends. Production target is
    # AWS SES over SMTP (host email-smtp.<region>.amazonaws.com, port 587,
    # STARTTLS, SES SMTP credentials) — all supplied by the environment at
    # RG-3; nothing real is ever committed. Local dev and CI use Mailpit (the
    # maintained MailCatcher successor) on port 1025 without TLS. On a local
    # machine with no SMTP_HOST / EMAILS_FROM_EMAIL the app still works: each
    # email is logged with status "skipped" instead of being sent. A deployed
    # server must be given both (increment 28).
    SMTP_TLS: bool = True
    SMTP_SSL: bool = False
    SMTP_PORT: int = 587
    SMTP_HOST: str | None = None
    SMTP_USER: str | None = None
    SMTP_PASSWORD: str | None = None
    SMTP_TIMEOUT_SECONDS: float = 10.0
    EMAILS_FROM_EMAIL: EmailStr | None = None
    EMAILS_FROM_NAME: str | None = None
    # Optional Reply-To (e.g. a monitored support inbox).
    EMAILS_REPLY_TO: EmailStr | None = None
    # Optional SES configuration set (bounce / complaint tracking); sent as the
    # X-SES-CONFIGURATION-SET header only when set.
    SES_CONFIGURATION_SET: str | None = None
    # Public address of the web app, used for links inside emails. Defaults to
    # FRONTEND_HOST.
    APP_PUBLIC_URL: str | None = None
    # A member's invite email can be re-sent at most once per this many seconds.
    INVITE_RESEND_COOLDOWN_SECONDS: int = 60

    # --- Preview servers (increment 28) ---
    # A preview (ENVIRONMENT=preview) refuses to start when its database
    # host, bucket, Auth0 tenant or API audience is one of the operational
    # ones listed here. The lists are comma-separated; the database hosts and
    # Auth0 domains must be given on a preview (the code cannot know them),
    # and the current app's staging bucket is always on the bucket list.
    OPERATIONAL_DATABASE_HOSTS: CommaList = []
    OPERATIONAL_S3_BUCKETS: CommaList = []
    OPERATIONAL_AUTH0_DOMAINS: CommaList = []
    OPERATIONAL_AUTH0_AUDIENCES: CommaList = []
    # On a preview, email goes only to these addresses, or to any address at
    # a domain written as "@domain". Everything else is logged as "skipped"
    # and never sent. Empty: a preview sends no email at all.
    PREVIEW_EMAIL_ALLOWLIST: CommaList = []

    @field_validator(
        "OPERATIONAL_DATABASE_HOSTS",
        "OPERATIONAL_S3_BUCKETS",
        "OPERATIONAL_AUTH0_DOMAINS",
        "OPERATIONAL_AUTH0_AUDIENCES",
        "PREVIEW_EMAIL_ALLOWLIST",
        mode="before",
    )
    @classmethod
    def _comma_list(cls, value: object) -> object:
        return _split_list(value)

    # --- External sign-off (increment 14) ---
    # How long a no-account signing link works (PRD v2.63 §5: 14 days).
    SIGN_LINK_DAYS: int = 14
    # A link can be reminded (re-issued) at most once per this many seconds,
    # and a witness notice for the same line re-sent at most this often.
    SIGN_REMINDER_COOLDOWN_SECONDS: int = 60
    # Automatic reminders (``python -m app.sign_reminders``, run on a schedule
    # set up at RG-3): remind after this many days without a signature, at
    # most this many times per role and document.
    SIGN_REMINDER_AFTER_DAYS: int = 3
    SIGN_REMINDER_MAX: int = 2
    # Render the sign-off pack in the background after every signature, so the
    # signed version is in S3 straight away. Off only in tests that do not
    # look at packs (rendering takes a second).
    ITP_PACK_AUTOREGENERATE: bool = True

    # --- AI capture assistance (increment 15; Block 10A / 10B) ---
    # Claude API key for the contracted model API. Supplied by the environment
    # at RG-3 — never committed. Without it every AI button is hidden and the
    # /ai routes answer 503; the rest of the app is unaffected.
    ANTHROPIC_API_KEY: str | None = None
    ANTHROPIC_API_URL: str = "https://api.anthropic.com/v1/messages"
    # Model alias asked for; the exact version that answered is logged per
    # suggestion. Owner decision 2026-11-13: the smallest current Claude model,
    # to keep cost low; change here (environment) if draft quality falls short.
    AI_MODEL: str = "claude-haiku-5-5"
    AI_TIMEOUT_SECONDS: float = 30.0
    # Long edge (pixels) of the copy of a photo sent for analysis.
    AI_IMAGE_MAX_EDGE: int = 1568
    # Cost guard for a low-budget project: drafts one person may ask for per
    # UTC day (photo + voice together). 0 switches the cap off.
    AI_DAILY_LIMIT_PER_USER: int = 200
    # Longest transcript accepted for voice-to-finding (characters).
    AI_MAX_TRANSCRIPT_CHARS: int = 4000
    # --- increment 16 (Block 10C report drafting, 10E ITP import) ---
    # Reading a whole ITP document takes the model longer than a photo.
    AI_IMPORT_TIMEOUT_SECONDS: float = 150.0
    # ITP import uploads: at most this many files, this many bytes in all.
    AI_IMPORT_MAX_FILES: int = 8
    AI_IMPORT_MAX_BYTES: int = 20 * 1024 * 1024
    # Report drafting reads at most this many findings (newest dropped first
    # would hide the latest work, so the oldest resolved ones go first).
    AI_REPORT_MAX_FINDINGS: int = 150
    # --- increment 17 (Block 10D public ITP generator, no account) ---
    # The free, public scope → draft ITP page. On only when AI is set up too.
    PUBLIC_ITP_ENABLED: bool = True
    # Per visitor (keyed by a salted hash of the address, never the address):
    # drafts per rolling hour and per rolling 24 hours. Failed calls count.
    PUBLIC_ITP_PER_IP_HOURLY: int = 3
    PUBLIC_ITP_PER_IP_DAILY: int = 10
    # Cost ceiling across all visitors per UTC day (0 = no ceiling).
    PUBLIC_ITP_GLOBAL_DAILY: int = 25
    PUBLIC_ITP_MIN_SCOPE_CHARS: int = 20
    PUBLIC_ITP_MAX_SCOPE_CHARS: int = 2000
    PUBLIC_ITP_TIMEOUT_SECONDS: float = 90.0
    # A draft's link (and its PDF) stays readable this many days.
    PUBLIC_ITP_KEEP_DAYS: int = 30
    # Behind a reverse proxy (Nginx at RG-3) set this to the number of proxies
    # that append to X-Forwarded-For (usually 1); 0 trusts only the socket
    # address. Never trust more hops than there are proxies.
    PUBLIC_ITP_TRUSTED_PROXY_HOPS: int = 0
    # Key for hashing visitor addresses (placeholder only — set in the
    # environment at RG-3). Unset, a key derived from DATABASE_URL is used so
    # every worker counts the same visitor the same way.
    PUBLIC_ITP_IP_SALT: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ai_enabled(self) -> bool:
        return bool(self.ANTHROPIC_API_KEY)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def public_itp_enabled(self) -> bool:
        return bool(self.ANTHROPIC_API_KEY) and self.PUBLIC_ITP_ENABLED

    @computed_field  # type: ignore[prop-decorator]
    @property
    def app_public_url(self) -> str:
        return (self.APP_PUBLIC_URL or self.FRONTEND_HOST).rstrip("/")

    @model_validator(mode="after")
    def _set_default_emails_from(self) -> Self:
        if not self.EMAILS_FROM_NAME:
            self.EMAILS_FROM_NAME = self.PROJECT_NAME
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def emails_enabled(self) -> bool:
        return bool(self.SMTP_HOST and self.EMAILS_FROM_EMAIL)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def environment(self) -> Environment:
        # Set by _resolve_environment before any other check runs.
        assert self.ENVIRONMENT is not None
        return self.ENVIRONMENT

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_local(self) -> bool:
        return self.ENVIRONMENT == "local"

    def email_allowed(self, recipient: str) -> bool:
        """Whether this server may send email to ``recipient``.

        Only a preview restricts recipients: to PREVIEW_EMAIL_ALLOWLIST.
        """
        if self.ENVIRONMENT != "preview":
            return True
        address = recipient.strip().lower()
        domain = address.rpartition("@")[2]
        for entry in self.PREVIEW_EMAIL_ALLOWLIST:
            allowed = entry.strip().lower()
            if allowed.startswith("@"):
                if domain == allowed[1:]:
                    return True
            elif address == allowed:
                return True
        return False

    def _check_default_secret(self, var_name: str, value: str | None) -> None:
        if value == "changethis":
            message = (
                f'The value of {var_name} is "changethis", '
                "for security, please change it, at least for deployments."
            )
            if self.is_local:
                warnings.warn(message, stacklevel=1)
            else:
                raise ValueError(message)

    def _check_placeholder(self, var_name: str, value: str) -> None:
        if "changethis" in value or "example" in value:
            message = (
                f"The value of {var_name} is a placeholder ({value!r}). "
                "Set it to the real value for deployments."
            )
            if self.is_local:
                warnings.warn(message, stacklevel=1)
            else:
                raise ValueError(message)

    @model_validator(mode="after")
    def _resolve_environment(self) -> Self:
        if self.ENVIRONMENT is None:
            if self.FASTAPI_ENV != "development":
                raise ValueError(
                    "ENVIRONMENT is not set. Set it to local, preview, staging "
                    "or production (deployment.md)."
                )
            self.ENVIRONMENT = "local"
        elif self.ENVIRONMENT != "local" and self.FASTAPI_ENV == "development":
            raise ValueError(
                f"FASTAPI_ENV=development is for local machines only; it "
                f"cannot be used with ENVIRONMENT={self.ENVIRONMENT}."
            )
        return self

    @model_validator(mode="after")
    def _enforce_non_default_secrets(self) -> Self:
        for host in self.DATABASE_URL.hosts():
            self._check_default_secret("DATABASE_URL password", host["password"])
        self._check_placeholder("AUTH0_DOMAIN", self.AUTH0_DOMAIN)
        self._check_placeholder("AUTH0_API_AUDIENCE", self.AUTH0_API_AUDIENCE)
        return self

    @model_validator(mode="after")
    def _require_explicit_settings(self) -> Self:
        """A deployed server is told every resource it uses (increment 28)."""
        if self.is_local:
            return self
        missing = [
            name
            for name in REQUIRED_OUTSIDE_LOCAL
            if name not in self.model_fields_set or getattr(self, name) is None
        ]
        if missing:
            raise ValueError(
                f"ENVIRONMENT={self.ENVIRONMENT} needs these settings, which "
                f"have no default on a deployed server: {', '.join(missing)} "
                "(deployment.md)."
            )
        self._check_placeholder("S3_BUCKET", self.S3_BUCKET)
        self._check_placeholder("EMAILS_FROM_EMAIL", str(self.EMAILS_FROM_EMAIL))
        for name in ("FRONTEND_HOST", "APP_PUBLIC_URL"):
            value = str(getattr(self, name))
            self._check_placeholder(name, value)
            if not value.startswith("https://") or "localhost" in value:
                raise ValueError(
                    f"{name} must be the server's public https:// address on "
                    f"ENVIRONMENT={self.ENVIRONMENT} (got {value!r})."
                )
        return self

    @model_validator(mode="after")
    def _keep_preview_off_operational_resources(self) -> Self:
        """A preview never touches the operational database, files or logins."""
        if self.ENVIRONMENT != "preview":
            return self
        for name in ("OPERATIONAL_DATABASE_HOSTS", "OPERATIONAL_AUTH0_DOMAINS"):
            if not getattr(self, name):
                raise ValueError(
                    f"ENVIRONMENT=preview needs {name}: the operational ones, "
                    "so the preview can refuse to use them (deployment.md)."
                )

        def norm(values: list[str] | tuple[str, ...]) -> set[str]:
            return {v.strip().lower().rstrip("/") for v in values if v.strip()}

        hosts = norm([h["host"] or "" for h in self.DATABASE_URL.hosts()])
        clashes: list[str] = []
        if hosts & norm(self.OPERATIONAL_DATABASE_HOSTS):
            clashes.append(f"database host {', '.join(sorted(hosts))}")
        buckets = norm(self.OPERATIONAL_S3_BUCKETS) | set(KNOWN_OPERATIONAL_S3_BUCKETS)
        if self.S3_BUCKET.strip().lower() in buckets:
            clashes.append(f"S3 bucket {self.S3_BUCKET}")
        if norm([self.AUTH0_DOMAIN]) & norm(self.OPERATIONAL_AUTH0_DOMAINS):
            clashes.append(f"Auth0 tenant {self.AUTH0_DOMAIN}")
        if norm([self.AUTH0_API_AUDIENCE]) & norm(self.OPERATIONAL_AUTH0_AUDIENCES):
            clashes.append(f"Auth0 API audience {self.AUTH0_API_AUDIENCE}")
        if clashes:
            raise ValueError(
                "This preview is pointed at operational resources and will not "
                f"start: {'; '.join(clashes)}. Give the preview its own."
            )
        return self


settings = Settings()  # type: ignore # ty: ignore[unused-ignore-comment]
