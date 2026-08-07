"""Web-layer regression test — the login path, with auth actually enabled.

Three failures reached the VPS that a local run could never show, because a
developer machine has no password configured and therefore never walks this
code:

  1. ``itsdangerous`` undeclared — the app died at import.
  2. SessionMiddleware registered BEFORE require_login, so the gate ran outside
     the session and every protected page answered 500.
  3. Both looked perfectly healthy locally, where auth is disabled and
     require_login returns on its first line.

So this test enables auth with a real hash and drives the whole flow. It speaks
ASGI directly instead of using TestClient, which would drag httpx into the
runtime image just to be tested.

    python scripts/test_web.py
"""
import asyncio
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Must be set before importing web.app: auth.config is built at import time.
PASSWORD = "gate-test-password"
os.environ["LOCAL_OUTPUT_DIR"] = tempfile.mkdtemp(prefix="shorts-web-test-")
os.environ["SHORTS_USERNAME"] = "admin"
os.environ["SHORTS_SECRET_KEY"] = "test-secret-key-not-used-anywhere-real"
os.environ["SHORTS_COOKIE_SECURE"] = "1"
os.environ.pop("SHORTS_AUTH_ENABLED", None)

import web.auth as auth_module  # noqa: E402

# web.auth builds its config at import time, and we need its own hash_password to
# produce the value — so set the hash, then rebuild the config before web.app is
# imported and captures it.
os.environ["SHORTS_PASSWORD_HASH"] = auth_module.hash_password(PASSWORD)
auth_module.config = auth_module.AuthConfig()

import web.app as webapp  # noqa: E402

failures: list[str] = []


def check(condition: bool, label: str, detail: str = "") -> bool:
    print(f"  [{'ok  ' if condition else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))
    if not condition:
        failures.append(label)
    return condition


async def call(method: str, path: str, *, body: bytes = b"", cookie: str = ""):
    """Drive the ASGI app directly. Returns (status, headers, body)."""
    headers = []
    if body:
        headers.append((b"content-type", b"application/json"))
        headers.append((b"content-length", str(len(body)).encode()))
    if cookie:
        headers.append((b"cookie", cookie.encode()))

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": method, "scheme": "https",
        "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "headers": headers,
        "client": ("127.0.0.1", 1234), "server": ("testserver", 443),
    }
    sent = []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        sent.append(message)

    error = ""
    try:
        await webapp.app(scope, receive, send)
    except Exception as exc:  # ServerErrorMiddleware re-raises after responding
        error = f"{type(exc).__name__}: {exc}"

    start = next((m for m in sent if m["type"] == "http.response.start"), None)
    payload = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    if start is None:
        return 0, [], error.encode()
    return start["status"], start.get("headers", []), payload


def session_cookie(headers) -> str:
    for name, value in headers:
        if name.lower() == b"set-cookie" and b"shorts_session=" in value:
            return value.decode().split(";", 1)[0]
    return ""


async def main() -> int:
    print("Middleware order")
    names = [m.cls.__name__ for m in webapp.app.user_middleware]
    print(f"  stack (0 = outermost): {names}")
    # SessionMiddleware has to sit OUTSIDE require_login, which reads
    # request.session. Inverted, every protected page raises AssertionError.
    check("SessionMiddleware" in names, "SessionMiddleware is installed")
    if "SessionMiddleware" in names and "BaseHTTPMiddleware" in names:
        check(names.index("SessionMiddleware") < names.index("BaseHTTPMiddleware"),
              "SessionMiddleware runs outside the login gate", " -> ".join(names))

    print("\nAuth is enabled for this run")
    check(webapp.auth.config.enabled, "auth enabled with a password hash")
    check(not webapp.auth.config.misconfigured, "password hash is usable")

    print("\nPublic paths need no session")
    status, _, body = await call("GET", "/api/health")
    check(status == 200, "GET /api/health", str(status))
    if status == 200:
        check(json.loads(body).get("ok") is True, "health reports ok")
    status, _, _ = await call("GET", "/login")
    check(status == 200, "GET /login serves the login page", str(status))

    # Every asset login.html references must be reachable logged out, or the page
    # renders unstyled: the gate answers the CSS request with a redirect and the
    # browser tries to parse HTML as a stylesheet.
    login_html = (Path(__file__).resolve().parent.parent / "web" / "static" / "login.html").read_text(encoding="utf-8")
    assets = re.findall(r'(?:href|src)="(/[^"]+)"', login_html)
    check(bool(assets), "login.html references at least one local asset", str(assets))
    for asset in assets:
        status, _, _ = await call("GET", asset)
        check(status == 200, f"GET {asset} is reachable logged out", str(status))

    print("\nProtected paths without a session")
    status, headers, _ = await call("GET", "/")
    location = next((v.decode() for k, v in headers if k.lower() == b"location"), "")
    check(status == 303, "GET / redirects instead of 500", f"status={status} location={location}")
    check(location == "/login", "redirect points at the login page", location or "(none)")
    status, _, _ = await call("GET", "/api/jobs")
    check(status == 401, "GET /api/jobs is 401, not a redirect", str(status))

    print("\nLogging in")
    status, _, _ = await call("POST", "/api/login",
                              body=json.dumps({"username": "admin", "password": "wrong"}).encode())
    check(status == 401, "wrong password is rejected", str(status))

    status, headers, _ = await call("POST", "/api/login",
                                    body=json.dumps({"username": "admin",
                                                     "password": PASSWORD}).encode())
    check(status == 200, "correct password is accepted", str(status))
    cookie = session_cookie(headers)
    check(bool(cookie), "a session cookie is issued")

    print("\nWith a session")
    if cookie:
        status, _, _ = await call("GET", "/", cookie=cookie)
        check(status == 200, "GET / serves the app", str(status))
        status, _, _ = await call("GET", "/api/jobs", cookie=cookie)
        check(status == 200, "GET /api/jobs is authorised", str(status))

    print(f"\n{len(failures)} failure(s)")
    if failures:
        for name in failures:
            print(f"  - {name}")
        return 1
    print("All web checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
