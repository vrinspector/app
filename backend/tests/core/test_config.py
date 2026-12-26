from typing import Any

import pytest

from app.core.config import Settings

BASE: dict[str, Any] = {
    # scripts/test.sh exports FASTAPI_ENV=development; be explicit per test.
    "FASTAPI_ENV": None,
    "ENVIRONMENT": "local",
    "PROJECT_NAME": "VR Inspector",
    "DATABASE_URL": "postgresql://postgres:strong-password@localhost:5432/app",
    "AUTH0_DOMAIN": "tenant.us.auth0.com",
    "AUTH0_API_AUDIENCE": "https://api.vrinspector.com",
    "S3_BUCKET": "vri-local-files",
}

# Everything a deployed server must be told (increment 28).
DEPLOYED: dict[str, Any] = {
    **BASE,
    "ENVIRONMENT": "staging",
    "DATABASE_URL": "postgresql://app:strong-password@db.staging.internal:5432/app",
    "S3_BUCKET": "vri-staging-files",
    "AWS_REGION": "us-east-1",
    "FRONTEND_HOST": "https://staging.vrinspector.test",
    "APP_PUBLIC_URL": "https://staging.vrinspector.test",
    "SMTP_HOST": "email-smtp.us-east-1.amazonaws.com",
    "EMAILS_FROM_EMAIL": "noreply@vrinspector.com",
}

PREVIEW: dict[str, Any] = {
    **DEPLOYED,
    "ENVIRONMENT": "preview",
    "DATABASE_URL": "postgresql://app:strong-password@db.preview.internal:5432/app",
    "S3_BUCKET": "vri-preview-files",
    "AUTH0_DOMAIN": "vri-preview.us.auth0.com",
    "AUTH0_API_AUDIENCE": "https://api.preview.vrinspector.test",
    "FRONTEND_HOST": "https://preview.vrinspector.test",
    "APP_PUBLIC_URL": "https://preview.vrinspector.test",
    "OPERATIONAL_DATABASE_HOSTS": "db.staging.internal, db.production.internal",
    "OPERATIONAL_AUTH0_DOMAINS": "tenant.us.auth0.com",
    "OPERATIONAL_AUTH0_AUDIENCES": "https://api.vrinspector.com",
    "PREVIEW_EMAIL_ALLOWLIST": "tester@vrinspector.test, @qa.vrinspector.test",
}


def make(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_auth0_urls_are_derived_from_domain() -> None:
    s = Settings(_env_file=None, **BASE)  # type: ignore[call-arg]
    assert s.auth0_issuer == "https://tenant.us.auth0.com/"
    assert s.auth0_jwks_url == "https://tenant.us.auth0.com/.well-known/jwks.json"
    assert s.auth0_userinfo_url == "https://tenant.us.auth0.com/userinfo"
    assert str(s.DATABASE_URL).startswith("postgresql+psycopg://")


def test_auth0_issuer_override() -> None:
    s = Settings(_env_file=None, AUTH0_ISSUER="https://login.vrinspector.com/", **BASE)  # type: ignore[call-arg]
    assert s.auth0_issuer == "https://login.vrinspector.com/"


def test_placeholder_auth0_values_rejected_outside_development() -> None:
    with pytest.raises(ValueError, match="AUTH0_DOMAIN"):
        make(**{**DEPLOYED, "AUTH0_DOMAIN": "example.us.auth0.com"})
    with pytest.raises(ValueError, match="AUTH0_API_AUDIENCE"):
        make(**{**DEPLOYED, "AUTH0_API_AUDIENCE": "https://changethis"})


def test_placeholder_auth0_values_warn_in_development() -> None:
    with pytest.warns(UserWarning, match="AUTH0_DOMAIN"):
        Settings(  # type: ignore[call-arg]
            _env_file=None,
            **{
                **BASE,
                "FASTAPI_ENV": "development",
                "ENVIRONMENT": None,
                "AUTH0_DOMAIN": "example.us.auth0.com",
            },
        )


def test_default_database_password_rejected_outside_development() -> None:
    with pytest.raises(ValueError, match="DATABASE_URL password"):
        make(
            **{
                **DEPLOYED,
                "DATABASE_URL": "postgresql://postgres:changethis@db:5432/app",
            }
        )


def test_emails_enabled_requires_host_and_sender() -> None:
    s = Settings(_env_file=None, **BASE)  # type: ignore[call-arg]
    assert s.emails_enabled is False
    assert s.EMAILS_FROM_NAME == "VR Inspector"
    s = Settings(
        _env_file=None,
        SMTP_HOST="smtp.example.com",
        EMAILS_FROM_EMAIL="noreply@example.com",
        **BASE,
    )  # type: ignore[call-arg]
    assert s.emails_enabled is True


# --- Increment 28: deployment settings made safe -------------------------------


def test_development_means_local() -> None:
    s = make(**{**BASE, "ENVIRONMENT": None, "FASTAPI_ENV": "development"})
    assert s.environment == "local"
    assert s.is_local is True


def test_server_without_environment_refuses_to_start() -> None:
    with pytest.raises(ValueError, match="ENVIRONMENT is not set"):
        make(**{**DEPLOYED, "ENVIRONMENT": None})


def test_development_mode_cannot_be_used_on_a_deployed_server() -> None:
    for env in ("preview", "staging", "production"):
        with pytest.raises(ValueError, match="local machines only"):
            make(**{**PREVIEW, "ENVIRONMENT": env, "FASTAPI_ENV": "development"})


def test_bucket_has_no_default() -> None:
    values = {k: v for k, v in BASE.items() if k != "S3_BUCKET"}
    with pytest.raises(ValueError, match="S3_BUCKET"):
        make(**values)


def test_deployed_server_with_every_setting_starts() -> None:
    for env in ("staging", "production"):
        s = make(**{**DEPLOYED, "ENVIRONMENT": env})
        assert s.environment == env
        assert s.is_local is False
        assert s.emails_enabled is True
    assert make(**PREVIEW).environment == "preview"


@pytest.mark.parametrize(
    "name",
    ["FRONTEND_HOST", "APP_PUBLIC_URL", "AWS_REGION", "SMTP_HOST", "EMAILS_FROM_EMAIL"],
)
def test_deployed_server_refuses_a_missing_setting(name: str) -> None:
    for values in (DEPLOYED, PREVIEW, {**DEPLOYED, "ENVIRONMENT": "production"}):
        missing = {k: v for k, v in values.items() if k != name}
        with pytest.raises(ValueError, match=name):
            make(**missing)


def test_empty_setting_counts_as_missing() -> None:
    # Compose passes unset variables as empty strings; those must not pass.
    with pytest.raises(ValueError, match="SMTP_HOST"):
        make(**{**DEPLOYED, "SMTP_HOST": None})


@pytest.mark.parametrize(
    ("name", "value", "match"),
    [
        ("S3_BUCKET", "changethis-bucket", "S3_BUCKET"),
        ("EMAILS_FROM_EMAIL", "info@example.com", "EMAILS_FROM_EMAIL"),
        ("APP_PUBLIC_URL", "https://app.example.com", "APP_PUBLIC_URL"),
        ("APP_PUBLIC_URL", "http://staging.vrinspector.test", "https://"),
        ("FRONTEND_HOST", "http://localhost:5173", "FRONTEND_HOST"),
        ("APP_PUBLIC_URL", "https://localhost:8000", "https://"),
    ],
)
def test_deployed_server_refuses_placeholders_and_local_addresses(
    name: str, value: str, match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        make(**{**DEPLOYED, name: value})


def test_local_keeps_its_defaults() -> None:
    s = make(**BASE)
    assert s.FRONTEND_HOST == "http://localhost:5173"
    assert s.AWS_REGION == "us-east-1"
    assert s.emails_enabled is False


@pytest.mark.parametrize(
    "name", ["OPERATIONAL_DATABASE_HOSTS", "OPERATIONAL_AUTH0_DOMAINS"]
)
def test_preview_must_be_told_the_operational_resources(name: str) -> None:
    with pytest.raises(ValueError, match=name):
        make(**{**PREVIEW, name: ""})


@pytest.mark.parametrize(
    ("override", "match"),
    [
        (
            {"DATABASE_URL": "postgresql://app:pw-strong@DB.Staging.Internal:5432/x"},
            "database host",
        ),
        ({"S3_BUCKET": "vrinspector-files"}, "S3 bucket"),
        (
            {"S3_BUCKET": "vri-prod", "OPERATIONAL_S3_BUCKETS": "vri-prod"},
            "S3 bucket",
        ),
        ({"AUTH0_DOMAIN": "Tenant.us.auth0.com"}, "Auth0 tenant"),
        ({"AUTH0_API_AUDIENCE": "https://api.vrinspector.com/"}, "Auth0 API audience"),
    ],
)
def test_preview_refuses_operational_resources(
    override: dict[str, str], match: str
) -> None:
    with pytest.raises(ValueError, match=f"operational resources.*{match}"):
        make(**{**PREVIEW, **override})


def test_staging_may_use_its_own_resources() -> None:
    # The operational lists guard previews only.
    s = make(
        **{
            **DEPLOYED,
            "S3_BUCKET": "vrinspector-files",
            "OPERATIONAL_DATABASE_HOSTS": "db.staging.internal",
        }
    )
    assert s.S3_BUCKET == "vrinspector-files"


def test_lists_are_comma_separated() -> None:
    s = make(**PREVIEW)
    assert s.OPERATIONAL_DATABASE_HOSTS == [
        "db.staging.internal",
        "db.production.internal",
    ]
    assert s.PREVIEW_EMAIL_ALLOWLIST == [
        "tester@vrinspector.test",
        "@qa.vrinspector.test",
    ]


def test_preview_mails_only_approved_test_addresses() -> None:
    s = make(**PREVIEW)
    assert s.email_allowed("tester@vrinspector.test")
    assert s.email_allowed(" Tester@VRInspector.test ")
    assert s.email_allowed("anyone@qa.vrinspector.test")
    assert not s.email_allowed("client@realcompany.com")
    assert not s.email_allowed("tester@vrinspector.test.evil.com")
    assert not s.email_allowed("someone@sub.qa.vrinspector.test")
    assert not make(**{**PREVIEW, "PREVIEW_EMAIL_ALLOWLIST": ""}).email_allowed(
        "tester@vrinspector.test"
    )
    # Other servers send to whoever the app addresses.
    assert make(**DEPLOYED).email_allowed("client@realcompany.com")
    assert make(**BASE).email_allowed("client@realcompany.com")
