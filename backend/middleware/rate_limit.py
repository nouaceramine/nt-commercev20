"""Shared slowapi Limiter — imported by main.py and public route modules
that need rate limiting (login, register, password-reset).

Key function resolves the real client IP behind the ingress proxy via
X-Forwarded-For. Loopback traffic (local test suites, health probes) is
exempted by returning a unique key per request.
"""
from __future__ import annotations

import time

_LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}


def client_ip_key(request) -> str:
    # SEC-H-03 remediation: Nginx sets X-Real-IP unconditionally ($remote_addr) on loopback-only proxy,
    # so client-supplied X-Forwarded-For first entry cannot spoof the rate-limit key.
    # Direct loopback (no X-Real-IP, socket peer is loopback) keeps test-suite bypass.
    headers = request.headers or {}
    real_ip = (headers.get("x-real-ip") or "").strip()
    peer = (request.client.host if request.client else "") or ""
    if real_ip:
        return real_ip
    if peer in _LOOPBACK:
        xff = (headers.get("x-forwarded-for") or "").strip()
        if xff:
            # Last entry was appended by our trusted Nginx proxy ($proxy_add_x_forwarded_for).
            cand = xff.split(",")[-1].strip()
            if cand and cand not in _LOOPBACK:
                return cand
        return f"local-{time.time_ns()}"
    if peer:
        return peer
    xff = (headers.get("x-forwarded-for") or "").strip()
    return xff.split(",")[-1].strip() if xff else "unknown"


try:
    import os as _os
    from slowapi import Limiter

    _storage_uri = _os.environ.get("RATE_LIMIT_STORAGE_URI") or _os.environ.get("REDIS_URL") or None
    _kwargs = {
        "key_func": client_ip_key,
        "in_memory_fallback_enabled": True,
        "swallow_errors": True,
    }
    if _storage_uri and str(_storage_uri).startswith("redis"):
        _kwargs["storage_uri"] = _storage_uri

    limiter = Limiter(**_kwargs)

    def rate_limit(spec: str):
        """Decorator applying spec (e.g. '10/minute'). Safe if slowapi unavailable."""
        return limiter.limit(spec)

except Exception:  # slowapi optional
    limiter = None  # type: ignore[assignment]

    def rate_limit(spec: str):  # type: ignore[misc]
        def deco(fn):
            return fn
        return deco


__all__ = ["limiter", "rate_limit", "client_ip_key"]
