"""Verifies Supabase Auth access tokens.

* Projects on JWT signing keys (ES256/RS256): verified locally with the project's
  public keys from /auth/v1/.well-known/jwks.json (cached).
* Legacy HS256 projects: verified locally if SUPABASE_JWT_SECRET is set,
  otherwise by asking Supabase Auth (/auth/v1/user) — result cached briefly.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import Any

import jwt

from leadfinder.db.database import AuthUser

log = logging.getLogger(__name__)


class AuthError(Exception):
    pass


class SupabaseAuth:
    JWKS_TTL = 600
    REMOTE_TTL = 60

    def __init__(self, supabase_url: str, publishable_key: str, jwt_secret: str = "", session=None):
        self.url = supabase_url.rstrip("/")
        self.issuer = f"{self.url}/auth/v1"
        self.publishable_key = publishable_key
        self.jwt_secret = jwt_secret
        self.session = session
        self._jwks: tuple[float, dict[str, Any]] | None = None
        self._remote_cache: dict[str, tuple[float, AuthUser]] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ public
    def verify(self, token: str) -> AuthUser:
        if not token or token.count(".") != 2:
            raise AuthError("Missing or malformed access token")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AuthError("Malformed access token") from None
        alg = header.get("alg")
        if alg in ("ES256", "RS256", "EdDSA"):
            claims = self._decode(token, self._public_key(header.get("kid")), alg)
        elif alg == "HS256" and self.jwt_secret:
            claims = self._decode(token, self.jwt_secret, "HS256")
        elif alg == "HS256":
            return self._remote_verify(token)
        else:
            raise AuthError("Unsupported token algorithm")
        return self._user(claims)

    # ------------------------------------------------------------------ internals
    def _decode(self, token: str, key: Any, alg: str) -> dict[str, Any]:
        try:
            return jwt.decode(token, key, algorithms=[alg], audience="authenticated", issuer=self.issuer,
                              options={"require": ["exp", "sub"]}, leeway=30)
        except jwt.ExpiredSignatureError:
            raise AuthError("Session expired") from None
        except jwt.PyJWTError as exc:
            raise AuthError(f"Invalid access token ({type(exc).__name__})") from None

    @staticmethod
    def _user(claims: dict[str, Any]) -> AuthUser:
        if claims.get("role") != "authenticated":
            raise AuthError("Token is not for a signed-in user")
        email = (claims.get("email") or "").lower()
        keep = {k: claims[k] for k in ("sub", "email", "role", "aud", "exp", "iat", "session_id", "aal") if k in claims}
        return AuthUser(id=claims["sub"], email=email, claims=keep)

    def _fetch_jwks(self) -> dict[str, Any]:
        resp = self.session.get(f"{self.issuer}/.well-known/jwks.json", timeout=10)
        if resp.status_code != 200:
            raise AuthError("Could not load Supabase signing keys")
        return resp.json()

    def _public_key(self, kid: str | None):
        now = time.monotonic()
        with self._lock:
            cached = self._jwks
        for attempt in range(2):
            if cached is None or now - cached[0] > self.JWKS_TTL or attempt == 1:
                data = self._fetch_jwks()
                cached = (time.monotonic(), data)
                with self._lock:
                    self._jwks = cached
            keyset = jwt.PyJWKSet.from_dict(cached[1])
            for key in keyset.keys:
                if kid is None or key.key_id == kid:
                    return key.key
            # Unknown kid: keys may have been rotated — refetch once.
        raise AuthError("Token signed with an unknown key")

    def _remote_verify(self, token: str) -> AuthUser:
        digest = hashlib.sha256(token.encode()).hexdigest()
        now = time.monotonic()
        with self._lock:
            hit = self._remote_cache.get(digest)
        if hit and now - hit[0] < self.REMOTE_TTL:
            return hit[1]
        resp = self.session.get(f"{self.issuer}/user", timeout=10,
                                headers={"apikey": self.publishable_key, "Authorization": f"Bearer {token}"})
        if resp.status_code != 200:
            raise AuthError("Session expired or invalid")
        data = resp.json()
        user = AuthUser(id=data["id"], email=(data.get("email") or "").lower(),
                        claims={"sub": data["id"], "email": (data.get("email") or "").lower(), "role": "authenticated"})
        with self._lock:
            if len(self._remote_cache) > 5000:
                self._remote_cache.clear()
            self._remote_cache[digest] = (now, user)
        return user


class SupabaseAdmin:
    """Server-side Supabase Auth admin calls (needs the secret/service key)."""

    def __init__(self, supabase_url: str, secret_key: str, session):
        self.url = supabase_url.rstrip("/")
        self.secret_key = secret_key
        self.session = session

    @property
    def enabled(self) -> bool:
        return bool(self.secret_key)

    def _headers(self) -> dict[str, str]:
        h = {"apikey": self.secret_key, "Content-Type": "application/json"}
        if self.secret_key.startswith("eyJ"):       # legacy service_role JWT
            h["Authorization"] = f"Bearer {self.secret_key}"
        return h

    def invite(self, email: str, redirect_to: str | None) -> tuple[str | None, bool]:
        """Returns (user_id, already_existed)."""
        params = {"redirect_to": redirect_to} if redirect_to else None
        resp = self.session.post(f"{self.url}/auth/v1/invite", params=params, json={"email": email},
                                 headers=self._headers(), timeout=20)
        if resp.status_code in (200, 201):
            return resp.json().get("id"), False
        text = resp.text.lower()
        if resp.status_code in (400, 422) and ("already" in text or "registered" in text or "exists" in text):
            return None, True
        raise AuthError(f"Supabase could not send the invite (HTTP {resp.status_code})")
