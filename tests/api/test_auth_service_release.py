import pytest

from backend.app import admin_credentials, auth


@pytest.fixture(autouse=True)
def _no_database_password(monkeypatch):
    admin_credentials.reset_cache()
    monkeypatch.setattr(admin_credentials, "read", lambda: admin_credentials.Credential())
    yield
    admin_credentials.reset_cache()


def _set_auth_env(monkeypatch, **env):
    for key in (
        "APP_ENV",
        "APP_ALLOW_INSECURE_DEV_AUTH",
        "APP_JWT_SECRET",
        "JWT_SECRET",
        "APP_ADMIN_USERNAME",
        "APP_ADMIN_PASSWORD",
        "APP_ADMIN_PASSWORD_HASH",
        "APP_ADMIN_PASSWORD_HASH_B64",
        "APP_ADMIN_PASSWORD_HASH_FILE",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)


def test_missing_jwt_secret_raises_outside_explicit_dev_mode(monkeypatch):
    _set_auth_env(monkeypatch)

    with pytest.raises(RuntimeError, match="APP_JWT_SECRET"):
        auth._jwt_secret()


def test_explicit_dev_gate_allows_insecure_jwt_secret(monkeypatch):
    _set_auth_env(
        monkeypatch,
        APP_ENV="development",
        APP_ALLOW_INSECURE_DEV_AUTH="true",
    )

    assert auth._jwt_secret() == "dev-insecure-change-me"


def test_missing_admin_credentials_raise_outside_explicit_dev_mode(monkeypatch):
    _set_auth_env(monkeypatch, APP_JWT_SECRET="release-secret")

    with pytest.raises(RuntimeError, match="APP_ADMIN_PASSWORD"):
        auth.verify_app_credentials("admin", "admin123")


def test_explicit_dev_gate_allows_admin123(monkeypatch):
    _set_auth_env(
        monkeypatch,
        APP_ENV="development",
        APP_ALLOW_INSECURE_DEV_AUTH="true",
        APP_JWT_SECRET="dev-secret",
    )

    assert auth.verify_app_credentials("admin", "admin123") is True
    assert auth.verify_app_credentials("admin", "wrong") is False
