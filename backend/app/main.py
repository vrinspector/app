from pathlib import Path
from typing import Any

import sentry_sdk
from fastapi import FastAPI, Request
from fastapi.routing import APIRoute
from starlette.middleware.cors import CORSMiddleware

from app.api.main import api_router
from app.core.config import settings
from app.core.redact import install_log_filter, scrub_sentry_event

FRONTEND_DIR = Path(__file__).parent / "frontend"


def custom_generate_unique_id(route: APIRoute) -> str:
    return f"{route.tags[0]}-{route.name}"


# Signing-link tokens never reach a log line or an error report (increment 28).
install_log_filter()

if settings.SENTRY_DSN and not settings.is_local:
    sentry_sdk.init(
        dsn=str(settings.SENTRY_DSN),
        environment=settings.environment,
        enable_tracing=True,
        send_default_pii=False,
        before_send=scrub_sentry_event,
        before_send_transaction=scrub_sentry_event,
        before_breadcrumb=scrub_sentry_event,
    )

app = FastAPI(
    title=settings.PROJECT_NAME,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    generate_unique_id_function=custom_generate_unique_id,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.FRONTEND_HOST],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # Increment 30: the offline queue reads which conflict kept its change.
    expose_headers=["X-Sync-Conflict"],
)


@app.middleware("http")
async def _no_referrer_on_signing_links(request: Request, call_next: Any) -> Any:
    """The signing page and its API calls never pass the token on.

    ``no-referrer`` keeps the token out of the Referer header (and so out of
    S3's and any other site's logs) when the page opens a photo; ``no-store``
    keeps it out of shared caches.
    """
    response = await call_next(request)
    if "/sign/" in request.url.path:
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
    return response


app.include_router(api_router, prefix=settings.API_V1_STR)
app.frontend("/", directory=FRONTEND_DIR)
