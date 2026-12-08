import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app import auth
from app.config import get_settings

POOL, CLIENT, REGION = "ap-south-1_TEST", "client-123", "ap-south-1"
ISSUER = f"https://cognito-idp.{REGION}.amazonaws.com/{POOL}"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(**overrides) -> str:
    claims = {
        "iss": ISSUER,
        "aud": CLIENT,
        "token_use": "id",
        "sub": "u1",
        "email": "analyst@example.com",
        "iat": int(time.time()),
        "exp": int(time.time()) + 300,
    }
    claims.update(overrides)
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


@pytest.fixture
def client(monkeypatch):
    from app.main import app

    return TestClient(app)


@pytest.fixture
def cognito(monkeypatch):
    monkeypatch.setenv("COGNITO_REGION", REGION)
    monkeypatch.setenv("COGNITO_USER_POOL_ID", POOL)
    monkeypatch.setenv("COGNITO_CLIENT_ID", CLIENT)
    get_settings.cache_clear()

    class FakeJwks:
        def get_signing_key_from_jwt(self, _token):
            return type("Key", (), {"key": KEY.public_key()})()

    monkeypatch.setattr(auth, "_jwks_client", lambda issuer: FakeJwks())


def test_fails_closed_when_cognito_is_not_configured(client):
    assert client.get("/api/me").status_code == 503


def test_health_check_is_public(client, monkeypatch):
    monkeypatch.setattr("app.main.connect", lambda: (_ for _ in ()).throw(RuntimeError("no db")))
    assert client.get("/api/health").status_code == 503  # reachable without a token


def test_every_data_route_requires_a_token(client, cognito):
    routes = [
        ("get", "/api/dashboard"),
        ("get", "/api/clusters/00000000-0000-4000-8000-000000000000"),
        ("patch", "/api/clusters/00000000-0000-4000-8000-000000000000"),
        ("put", "/api/settings"),
        ("post", "/api/ingest"),
        ("post", "/api/alerts/test"),
        ("post", "/api/demo"),
        ("delete", "/api/demo"),
        ("get", "/api/me"),
    ]
    for method, path in routes:
        assert getattr(client, method)(path).status_code == 401, path


def test_accepts_a_valid_cognito_id_token(client, cognito):
    response = client.get("/api/me", headers={"Authorization": f"Bearer {token()}"})
    assert response.status_code == 200
    assert response.json()["email"] == "analyst@example.com"


@pytest.mark.parametrize(
    "bad",
    [
        {"aud": "another-app"},
        {"iss": "https://cognito-idp.ap-south-1.amazonaws.com/other-pool"},
        {"exp": int(time.time()) - 10},
        {"token_use": "access"},
    ],
)
def test_rejects_wrong_audience_issuer_expiry_or_token_type(client, cognito, bad):
    response = client.get("/api/me", headers={"Authorization": f"Bearer {token(**bad)}"})
    assert response.status_code == 401


def test_rejects_a_token_signed_by_another_key(client, cognito):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(
        {"iss": ISSUER, "aud": CLIENT, "token_use": "id", "iat": int(time.time()), "exp": int(time.time()) + 300},
        other,
        algorithm="RS256",
    )
    assert client.get("/api/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


def test_auth_cannot_be_disabled_in_production(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "disabled")
    monkeypatch.setenv("ENVIRONMENT", "production")
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="not allowed"):
        get_settings()
