"""What every service here needs before it can face a network: identity, limits, safe logs."""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

import jwt
from fastapi import FastAPI, HTTPException, Request
from starlette.responses import JSONResponse

access = logging.getLogger("access")
HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"cache-control", b"no-store"),
    (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"),
]
DOCS = {"/docs", "/openapi.json"}  # these pages need scripts, so they get no content policy


@dataclass(frozen=True)
class Caller:
    name: str
    roles: frozenset[str] = frozenset()
    claims: dict = field(default_factory=dict)

    def need(self, role: str) -> None:
        if role not in self.roles:
            raise HTTPException(403, "your account is not allowed to do this")


class Auth:
    """Checks signed tokens from the company's sign-in service (OpenID Connect).

    Production: AUTH_JWKS_URL, AUTH_ISSUER and AUTH_AUDIENCE.
    Local tests: AUTH_SECRET (32 characters or more), AUTH_ISSUER and AUTH_AUDIENCE.
    Without either, the service does not start. DEMO_MODE=1 accepts unsigned identities in the
    X-Demo-User, X-Demo-Roles and X-Demo-Claims headers, for trying things out on one computer.
    """

    def __init__(self, env: dict[str, str] | None = None) -> None:
        env = dict(os.environ) if env is None else env
        url, secret = env.get("AUTH_JWKS_URL"), env.get("AUTH_SECRET", "")
        self.demo = env.get("DEMO_MODE") == "1"
        if self.demo and (url or secret):
            raise RuntimeError("DEMO_MODE cannot be combined with real sign-in settings")
        if self.demo:
            logging.getLogger("auth").warning("DEMO_MODE: identities are NOT checked")
            return
        self.issuer, self.audience = env.get("AUTH_ISSUER"), env.get("AUTH_AUDIENCE")
        if not (self.issuer and self.audience and (url or len(secret) >= 32)):
            raise RuntimeError(
                "sign-in is not configured: set AUTH_JWKS_URL, AUTH_ISSUER and AUTH_AUDIENCE, "
                "or DEMO_MODE=1 for a local demo"
            )
        # The algorithm comes from this setting and never from the token itself.
        self.keys = jwt.PyJWKClient(url, cache_keys=True, timeout=5) if url else None
        self.secret, self.algorithms = secret, ["RS256", "ES256"] if url else ["HS256"]

    def __call__(self, request: Request) -> Caller:
        if self.demo:
            get = request.headers.get
            if not get("x-demo-user"):
                raise HTTPException(401, "demo mode: send an X-Demo-User header")
            try:
                claims = json.loads(get("x-demo-claims", "{}"))
            except ValueError as e:
                raise HTTPException(400, "X-Demo-Claims must be JSON") from e
            roles = frozenset(r.strip() for r in get("x-demo-roles", "").split(",") if r.strip())
            return Caller(get("x-demo-user"), roles, claims if isinstance(claims, dict) else {})
        kind, _, token = request.headers.get("authorization", "").partition(" ")
        denied = HTTPException(401, "sign in again", {"WWW-Authenticate": "Bearer"})
        if kind.lower() != "bearer" or not token:
            raise denied
        try:
            key = self.keys.get_signing_key_from_jwt(token).key if self.keys else self.secret
            claims = jwt.decode(
                token, key, algorithms=self.algorithms, audience=self.audience, issuer=self.issuer,
                leeway=30, options={"require": ["exp", "sub", "iss", "aud"]},
            )  # fmt: skip
        except jwt.PyJWKClientConnectionError as e:
            raise HTTPException(503, "the sign-in service cannot be reached") from e
        except jwt.PyJWTError as e:
            raise denied from e
        roles = claims.get("roles", [])
        roles = frozenset(r for r in roles if isinstance(r, str)) if isinstance(roles, list) else []
        return Caller(str(claims["sub"]), frozenset(roles), claims)


class Guard:
    """Size limit, overload protection, request IDs and one log line per request.

    The log holds the route template, never the path, the query or the body, because those can
    contain personal data.
    """

    def __init__(self, app, max_body: int, max_in_flight: int) -> None:
        self.app, self.max_body, self.max_in_flight = app, max_body, max_in_flight
        self.in_flight = 0

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        given = dict(scope["headers"]).get(b"x-request-id", b"").decode("latin-1")
        # A caller's ID is kept for tracing, but only if it cannot forge a log line.
        request_id = given if re.fullmatch(r"[\w-]{8,64}", given) else uuid.uuid4().hex
        started, status = time.perf_counter(), 500

        async def reply(message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                extra = HEADERS[:-1] if scope["path"] in DOCS else HEADERS
                message["headers"] = [
                    *message.get("headers", []), *extra, (b"x-request-id", request_id.encode()),
                ]  # fmt: skip
            await send(message)

        async def refuse(code: int, detail: str, **headers: str) -> None:
            await JSONResponse({"detail": detail}, code, headers)(scope, receive, reply)

        counted = not scope["path"].startswith(("/health", "/ready"))
        if counted and self.in_flight >= self.max_in_flight:
            # A quick "try later" keeps the requests that are already running fast.
            return await refuse(503, "too busy, try again soon", **{"Retry-After": "1"})
        self.in_flight += counted
        try:
            body, more = b"", True
            while more:
                part = await receive()
                if part["type"] == "http.disconnect":
                    return
                body += part.get("body", b"")
                more = part.get("more_body", False)
                if len(body) > self.max_body:
                    return await refuse(413, "the request is too large")
            sent = False

            async def replay():
                nonlocal sent
                if sent:
                    return await receive()
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}

            await self.app(scope, replay, reply)
        finally:
            self.in_flight -= counted
            route = getattr(scope.get("route"), "path", "unknown")
            access.info(
                json.dumps(
                    {
                        "id": request_id,
                        "method": scope["method"],
                        "route": route,
                        "status": status,
                        "ms": round((time.perf_counter() - started) * 1000, 1),
                    }
                )
            )


def protect(
    app: FastAPI, ready: Callable[[], None], max_body: int = 100_000, max_in_flight: int = 64
) -> None:
    """`ready` raises if something the service depends on is not working."""

    @app.get("/healthz", include_in_schema=False)
    def alive() -> dict:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    def can_work() -> dict:
        try:
            ready()
        except Exception as e:
            logging.getLogger("ready").warning("not ready: %s", type(e).__name__)
            raise HTTPException(503, "not ready") from e
        return {"status": "ready"}

    limit = int(os.environ.get("MAX_IN_FLIGHT", max_in_flight))
    app.add_middleware(Guard, max_body=max_body, max_in_flight=limit)
    if not access.handlers:
        out = logging.StreamHandler()
        out.setFormatter(logging.Formatter("%(message)s"))
        access.addHandler(out)
        access.setLevel(logging.INFO)
