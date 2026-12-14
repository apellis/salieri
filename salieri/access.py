"""Local access gate for self-hosted LAN mode (docs/self-hosted.md).

One household password, set at install time. This is deliberately not an account
system: PBKDF2 hashing, an HMAC-signed expiry cookie, and login rate limiting, from the
standard library only. The gate is on only when SALIERI_ACCESS_PASSWORD_HASH is set;
binding beyond loopback without it makes the app refuse to start (see app.main).
"""
from __future__ import annotations

import getpass
import hashlib
import hmac
import os
import pathlib
import secrets
import time

ITERATIONS = 240_000
COOKIE = "salieri_access"
TOKEN_TTL_S = 30 * 24 * 3600  # a paired device stays paired for a month


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    return f"pbkdf2_sha256${ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_hex, dk_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(dk.hex(), dk_hex)
    except (ValueError, TypeError):
        return False


def load_or_create_secret(var: pathlib.Path) -> bytes:
    """The cookie-signing secret lives beside the data, mode 0600, never in the repo."""
    p = var / ".access_secret"
    if p.exists():
        return p.read_bytes().strip()
    var.mkdir(parents=True, exist_ok=True)
    secret = secrets.token_bytes(32)
    p.write_bytes(secret)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return secret


def make_token(secret: bytes, now: float | None = None, binding: str = "") -> str:
    """A signed expiry token. `binding` ties it to the current password hash, so changing
    the password revokes every issued cookie (the signing secret alone would not)."""
    exp = int((now or time.time()) + TOKEN_TTL_S)
    sig = hmac.new(secret, f"{exp}:{binding}".encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def verify_token(secret: bytes, token: str | None, now: float | None = None, binding: str = "") -> bool:
    if not token or "." not in token:
        return False
    exp_s, sig = token.split(".", 1)
    try:
        exp = int(exp_s)
    except ValueError:
        return False
    if exp < (now or time.time()):
        return False
    expected = hmac.new(secret, f"{exp_s}:{binding}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def main() -> None:
    """`salieri-access-hash`: print the SALIERI_ACCESS_PASSWORD_HASH line for a password."""
    pw = getpass.getpass("Salieri access password: ")
    if len(pw) < 8:
        raise SystemExit("use at least 8 characters")
    if pw != getpass.getpass("Again: "):
        raise SystemExit("passwords differ")
    # Single quotes: Compose would otherwise interpolate the $-delimited fields as variables.
    print(f"SALIERI_ACCESS_PASSWORD_HASH='{hash_password(pw)}'")


if __name__ == "__main__":
    main()
