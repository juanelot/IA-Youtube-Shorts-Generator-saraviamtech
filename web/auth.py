"""Login for the web UI.

The app holds API keys that cost real money per job, so an internet-facing
deployment must not be open. This is deliberately small: one account, a signed
session cookie, and a password compared in constant time. No user database, no
extra dependencies — ``hashlib.pbkdf2_hmac`` and Starlette's session middleware
are enough for a single-operator tool.

Configuration (environment):

    SHORTS_AUTH_ENABLED   0 disables login entirely — only for a private
                          network (Tailscale, LAN). Default: enabled whenever a
                          password is configured.
    SHORTS_USERNAME       default "admin"
    SHORTS_PASSWORD       plain password; hashed at startup, never stored
    SHORTS_PASSWORD_HASH  preferred: output of scripts/hash_password.py, so the
                          plain password never appears in compose files or logs
    SHORTS_SECRET_KEY     signs the session cookie; generated if unset, which
                          logs everyone out on restart
"""
import hashlib
import hmac
import os
import secrets
from typing import Optional

PBKDF2_ITERATIONS = 240_000
HASH_PREFIX = "pbkdf2_sha256"
SESSION_KEY = "user"


def hash_password(password: str, salt: Optional[str] = None) -> str:
    """Return ``pbkdf2_sha256$iterations$salt$hash``."""
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 salt.encode("utf-8"), PBKDF2_ITERATIONS)
    return f"{HASH_PREFIX}${PBKDF2_ITERATIONS}${salt}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    """Constant-time check of a password against an encoded hash."""
    try:
        algorithm, iterations, salt, expected = encoded.split("$", 3)
        if algorithm != HASH_PREFIX:
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                     salt.encode("utf-8"), int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), expected)


class AuthConfig:
    """Resolved auth settings. Built once at import time."""

    def __init__(self) -> None:
        self.username = os.getenv("SHORTS_USERNAME", "admin").strip() or "admin"

        encoded = os.getenv("SHORTS_PASSWORD_HASH", "").strip()
        plain = os.getenv("SHORTS_PASSWORD", "").strip()
        if not encoded and plain:
            # Hashing here keeps the plain value out of memory comparisons and
            # out of any later dump of the config.
            encoded = hash_password(plain)
        self.password_hash = encoded

        explicit = os.getenv("SHORTS_AUTH_ENABLED", "").strip().lower()
        if explicit in ("0", "false", "no", "off"):
            self.enabled = False
        elif explicit in ("1", "true", "yes", "on"):
            self.enabled = True
        else:
            # Safe default: protected as soon as a password exists.
            self.enabled = bool(self.password_hash)

        self.secret_key = os.getenv("SHORTS_SECRET_KEY", "").strip() or secrets.token_urlsafe(32)
        self.secret_was_generated = not os.getenv("SHORTS_SECRET_KEY", "").strip()

        # Secure cookies require HTTPS. Behind Traefik that is the norm, but a
        # plain-HTTP LAN deployment would silently fail to keep a session.
        https_only = os.getenv("SHORTS_COOKIE_SECURE", "").strip().lower()
        self.cookie_secure = https_only in ("1", "true", "yes", "on")

    @property
    def misconfigured(self) -> bool:
        """Auth demanded but no password to check against."""
        return self.enabled and not self.password_hash

    def check(self, username: str, password: str) -> bool:
        if not self.password_hash:
            return False
        user_ok = hmac.compare_digest(username.strip(), self.username)
        password_ok = verify_password(password, self.password_hash)
        return user_ok and password_ok


config = AuthConfig()

# Paths reachable without a session: the login page itself, its assets, and the
# health probe Docker uses. Everything else requires a session.
#
# /app.css is the stylesheet login.html actually links to — the list used to name
# a /login.css that never existed, so the browser's request for the real file was
# answered with a 303 to /login and the login page rendered completely unstyled.
# A stylesheet leaks nothing, and the page is unusable without it.
PUBLIC_PATHS = frozenset({"/login", "/api/login", "/api/health", "/logout",
                          "/app.css", "/favicon.ico"})


def is_public(path: str) -> bool:
    return path in PUBLIC_PATHS
