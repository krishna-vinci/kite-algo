"""Session revocation and fallback rules, without a database."""

import pytest
from fastapi import HTTPException

from backend.app import admin_credentials, auth


@pytest.fixture
def stored(monkeypatch):
    state = {"credential": admin_credentials.Credential(), "down": False}

    def read():
        if state["down"]:
            raise admin_credentials.CredentialUnavailable("down")
        return state["credential"]

    admin_credentials.reset_cache()
    monkeypatch.setattr(admin_credentials, "read", read)
    monkeypatch.setenv("APP_JWT_SECRET", "synthetic-jwt-secret-for-tests-only")
    monkeypatch.setenv("APP_ADMIN_USERNAME", "owner")
    monkeypatch.setenv("APP_ADMIN_PASSWORD", "synthetic-legacy-password")
    for name in ("APP_ENV", "APP_ALLOW_INSECURE_DEV_AUTH", "APP_ADMIN_PASSWORD_HASH",
                 "APP_ADMIN_PASSWORD_HASH_B64", "APP_ADMIN_PASSWORD_HASH_FILE"):
        monkeypatch.delenv(name, raising=False)
    yield state
    admin_credentials.reset_cache()


def _change(state, password="synthetic-new-password"):
    state["credential"] = admin_credentials.Credential(auth.hash_password(password, iterations=1000), 1)


def test_database_password_replaces_legacy(stored):
    assert auth.authenticate_admin("owner", "synthetic-legacy-password") == 0
    _change(stored)
    assert auth.authenticate_admin("owner", "synthetic-legacy-password") is None
    assert auth.authenticate_admin("owner", "synthetic-new-password") == 1
    assert auth.authenticate_admin("other", "synthetic-new-password") is None


def test_unreachable_database_never_falls_back(stored):
    stored["down"] = True
    with pytest.raises(admin_credentials.CredentialUnavailable):
        auth.authenticate_admin("owner", "synthetic-legacy-password")


def test_change_revokes_old_tokens_and_newer_token_skips_cache(stored):
    old = auth.create_access_token(auth.AppUser("owner"))
    assert auth._decode_token(old, "access").username == "owner"
    _change(stored)
    new = auth.create_access_token(auth.AppUser("owner", credential_version=1))
    assert auth._decode_token(new, "access").credential_version == 1
    with pytest.raises(HTTPException) as refused:
        auth._decode_token(old, "access")
    assert refused.value.status_code == 401


def test_refresh_ignores_the_cache(stored):
    old = auth.create_refresh_token(auth.AppUser("owner"))
    assert admin_credentials.session_version() == 0
    _change(stored)
    with pytest.raises(HTTPException):
        auth._decode_token(old, "refresh")


def test_outage_with_nothing_cached_is_503(stored):
    stored["down"] = True
    with pytest.raises(HTTPException) as refused:
        auth._decode_token(auth.create_access_token(auth.AppUser("owner")), "access")
    assert refused.value.status_code == 503
