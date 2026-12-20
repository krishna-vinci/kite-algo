import asyncio
import logging
import os

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from backend.api.config.openapi import OPENAPI_TAGS
from backend.app.bootstrap import combined_lifespan
from backend.app.database import SessionLocal
from backend.app.middleware import setup_middleware
from backend.assistant.router import router as assistant_router

from backend.api.routers import ALL_ROUTERS
from backend.market.router import router as market_router, worker_router as market_worker_router
from backend.options.api.market_router import router as options_market_router

load_dotenv()  # Load environment variables from .env file

# Configure logging for the main application
# force=True: module-level basicConfig calls in imported modules (e.g.
# backend.app.database) otherwise win the race and leave root at WARNING,
# silently dropping every app-level INFO line (bootstrap, runtime sampler).
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s', force=True)


def _validate_auth_config_at_startup() -> None:
    """Fail fast at startup if required auth secrets are missing in non-dev mode."""
    app_env = (os.getenv("APP_ENV") or "").strip().lower()
    allow_insecure = (os.getenv("APP_ALLOW_INSECURE_DEV_AUTH") or "false").strip().lower() == "true"
    is_dev = app_env == "development" and allow_insecure

    jwt_secret = os.getenv("APP_JWT_SECRET") or os.getenv("JWT_SECRET")
    if not jwt_secret and not is_dev:
        raise RuntimeError(
            "APP_JWT_SECRET is required unless APP_ENV=development and APP_ALLOW_INSECURE_DEV_AUTH=true"
        )

    has_admin = bool(
        os.getenv("APP_ADMIN_PASSWORD")
        or os.getenv("APP_ADMIN_PASSWORD_HASH")
        or os.getenv("APP_ADMIN_PASSWORD_HASH_B64")
        or os.getenv("APP_ADMIN_PASSWORD_HASH_FILE")
    )
    if not has_admin and not is_dev:
        raise RuntimeError(
            "APP_ADMIN_PASSWORD or APP_ADMIN_PASSWORD_HASH* is required unless APP_ENV=development and APP_ALLOW_INSECURE_DEV_AUTH=true"
        )

    if is_dev:
        if not jwt_secret:
            logging.warning(
                "APP_JWT_SECRET is not set; using insecure development secret because APP_ENV=development and APP_ALLOW_INSECURE_DEV_AUTH=true"
            )
        if not has_admin:
            logging.warning(
                "APP admin credentials are not configured; allowing development fallback password because APP_ENV=development and APP_ALLOW_INSECURE_DEV_AUTH=true"
            )


_validate_auth_config_at_startup()

# Suppress INFO level logs from httpx for specific API calls
logging.getLogger("httpx").setLevel(logging.WARNING)

app = FastAPI(title="Kite App API", lifespan=combined_lifespan, openapi_tags=OPENAPI_TAGS)
setup_middleware(app)

# 3. Include API routes under /api
for router, prefix in ALL_ROUTERS:
    app.include_router(router, prefix=prefix)

app.include_router(options_market_router)
app.include_router(market_router)
app.include_router(assistant_router)
app.include_router(market_worker_router)

logger = logging.getLogger(__name__)


@app.get("/", tags=["System"])
async def root():
    return {"message": "Welcome to Kite App API!"}


def _database_probe() -> None:
    with SessionLocal() as session:
        session.execute(text("SELECT 1"))


@app.get("/api/health/ready", tags=["System"])
async def health_ready():
    try:
        await asyncio.wait_for(asyncio.to_thread(_database_probe), timeout=2.0)
    except Exception as exc:
        logger.warning("readiness database probe failed: %s", exc)
        return JSONResponse(status_code=503, content={"ok": False})
    return {"ok": True}
