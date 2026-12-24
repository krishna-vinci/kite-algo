"""Request signing for the backend's privileged market-runtime clients."""

import hashlib
import hmac
import os
import secrets
import time
import unicodedata

import httpx


class _MarketRuntimeAuth(httpx.Auth):
    requires_request_body = True

    def __init__(self, account: str, secret: bytes):
        self._account = account
        self._secret = secret

    def auth_flow(self, request: httpx.Request):
        path = request.url.path
        if b"?" in request.url.raw_path or request.url.fragment or any(c in path for c in "\\%?#\r\n\x00"):
            raise ValueError("Invalid market-runtime request target")
        timestamp = str(int(time.time()))
        nonce = secrets.token_hex(16)
        # Match Go's URL.Path (decoded once) and hash HTTPX's actual wire bytes.
        message = "\n".join((
            "market-runtime-v1", self._account, request.method.upper(), path,
            timestamp, nonce, hashlib.sha256(request.content).hexdigest(),
        ))
        request.headers["X-Market-Time"] = timestamp
        request.headers["X-Market-Nonce"] = nonce
        request.headers["X-Market-Signature"] = hmac.new(
            self._secret, message.encode("utf-8"), hashlib.sha256,
        ).hexdigest()
        yield request


def market_runtime_auth(base_url: str) -> httpx.Auth | None:
    if "?" in base_url or "#" in base_url or httpx.URL(base_url).userinfo:
        raise ValueError("Invalid market-runtime base URL")
    flag = os.getenv("MARKET_RUNTIME_REQUIRE_AUTH", "0")
    if flag == "0":
        return None
    if flag != "1":
        raise ValueError("MARKET_RUNTIME_REQUIRE_AUTH must be 0 or 1")
    account = os.getenv("MARKET_RUNTIME_AUTH_ACCOUNT", "")
    secret = os.getenv("MARKET_RUNTIME_AUTH_SECRET", "")
    if not account or any(char.isspace() or unicodedata.category(char) == "Cc" for char in account):
        raise ValueError("Invalid MARKET_RUNTIME_AUTH_ACCOUNT")
    if secret.strip() != secret or "\n" in secret or "\r" in secret or len(secret.encode("utf-8")) < 32:
        raise ValueError("Invalid MARKET_RUNTIME_AUTH_SECRET")
    return _MarketRuntimeAuth(account, secret.encode("utf-8"))
