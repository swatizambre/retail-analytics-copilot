"""Identity, limits and logs. The same checks protect every service in this portfolio."""

import json
import logging
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from retail_copilot.service import Auth, Caller, protect

SECRET = "x" * 40
ENV = {"AUTH_SECRET": SECRET, "AUTH_ISSUER": "https://login.example", "AUTH_AUDIENCE": "api"}


def token(secret=SECRET, algorithm="HS256", **changes) -> str:
    claims = {"sub": "asha", "iss": ENV["AUTH_ISSUER"], "aud": "api", "exp": time.time() + 60}
    claims |= {"roles": ["reader"], **changes}
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, secret, algorithm)


def service(ready=lambda: None, env=ENV, **limits) -> TestClient:
    app = FastAPI()
    user = Depends(Auth(env))

    @app.get("/me/{secret_id}")
    def me(secret_id: str, caller: Caller = user) -> dict:
        caller.need("reader")
        return {"name": caller.name}

    @app.post("/echo")
    def echo(body: dict) -> dict:
        return body

    protect(app, ready, **limits)
    return TestClient(app)


def ask(client, value) -> int:
    return client.get("/me/1", headers={"Authorization": f"Bearer {value}"}).status_code


def test_only_a_valid_signed_token_is_accepted():
    client = service()
    assert ask(client, token()) == 200
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    bad = [
        token(secret="y" * 40),
        token(exp=time.time() - 60),
        token(exp=None),
        token(sub=None),
        token(aud="another-service"),
        token(iss="https://evil.example"),
        jwt.encode({"sub": "asha"}, None, "none"),
        token(secret=other_key, algorithm="RS256"),
        "not-a-token",
        "",
    ]
    assert [ask(client, b) for b in bad] == [401] * len(bad)
    assert client.get("/me/1").status_code == 401
    assert ask(client, token(roles=["other"])) == 403
    assert ask(client, token(roles="reader")) == 403


@pytest.mark.parametrize(
    "env",
    [{}, {"AUTH_SECRET": SECRET}, {**ENV, "AUTH_SECRET": "short"}, {**ENV, "AUTH_AUDIENCE": ""},
     {**ENV, "DEMO_MODE": "1"}],
)  # fmt: skip
def test_the_service_refuses_to_start_without_complete_sign_in_settings(env):
    with pytest.raises(RuntimeError):
        Auth(env)


def test_large_requests_and_overload_are_refused():
    client = service(max_body=100)
    assert client.post("/echo", json={"a": "b"}).json() == {"a": "b"}
    assert client.post("/echo", json={"a": "b" * 200}).status_code == 413
    chunks = (b"x" * 50 for _ in range(10))  # no length header to trust
    assert client.post("/echo", content=chunks).status_code == 413
    busy = service(max_in_flight=0)
    out = busy.post("/echo", json={})
    assert out.status_code == 503 and out.headers["retry-after"] == "1"
    assert busy.get("/healthz").status_code == 200


def test_readiness_follows_the_dependencies_and_reveals_nothing():
    def broken():
        raise RuntimeError("password=hunter2")

    out = service(ready=broken).get("/readyz")
    assert out.status_code == 503 and "hunter2" not in out.text
    assert service().get("/readyz").status_code == 200


def test_logs_have_the_route_and_a_safe_id_but_no_personal_data(caplog):
    client = service()
    with caplog.at_level(logging.INFO, logger="access"):
        headers = {"Authorization": f"Bearer {token()}", "X-Request-ID": "abc-12345"}
        out = client.get("/me/patient-77?name=asha", headers=headers)
        forged = client.get("/healthz", headers={"X-Request-ID": 'x","status":1'})
    line = json.loads(caplog.records[0].getMessage())
    assert line["route"] == "/me/{secret_id}" and line["status"] == 200
    assert out.headers["x-request-id"] == line["id"] == "abc-12345"
    assert out.headers["x-content-type-options"] == "nosniff"
    assert (
        "patient-77" not in caplog.text.split("httpx")[0]
        and "status" not in forged.headers["x-request-id"]
    )
