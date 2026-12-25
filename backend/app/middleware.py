from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware

from backend.app import admin_credentials
from backend.app.auth import ACCESS_COOKIE_NAME, LOGIN_UNAVAILABLE, auth_exempt_path, get_optional_app_user
from backend.app.config import get_allowed_cors_origins
from backend.broker_api.session.kite_auth import CALLBACK_PATH


async def _auth_middleware(request: Request, call_next):
    if request.scope["path"] == CALLBACK_PATH:
        # Uvicorn builds the access log from the ASGI scope when the response starts.
        request.scope["query_string"] = b""
        server = request.scope.get("server")
        local_get = server and server[0] == "127.0.0.1" and request.method == "GET"
        return Response(
            status_code=200 if local_get else 404,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )
    path = request.url.path
    if request.method == "OPTIONS" or not path.startswith("/api") or auth_exempt_path(path):
        return await call_next(request)

    # The credential version is cached; only a stale cache costs a query, off the loop.
    if admin_credentials.is_fresh() or not request.cookies.get(ACCESS_COOKIE_NAME):
        user = get_optional_app_user(request)
    else:
        user = await run_in_threadpool(get_optional_app_user, request)
    if user is None:
        if request.cookies.get(ACCESS_COOKIE_NAME) and admin_credentials.unavailable():
            return JSONResponse(status_code=503, content={"detail": LOGIN_UNAVAILABLE})
        return JSONResponse(status_code=401, content={"detail": "App authentication required"})

    request.state.app_user = user
    return await call_next(request)


def setup_middleware(app: FastAPI) -> None:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=get_allowed_cors_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.middleware("http")(_auth_middleware)
