from __future__ import annotations

import hashlib
import hmac
import math
import secrets
import time
from collections import deque
from threading import RLock

from fastapi import HTTPException, Request

SESSION_COOKIE_NAME = "refractoryiq_demo_session"


def get_client_ip(request: Request) -> str:
    """Resolve real client IP, honoring Caddy's X-Forwarded-For / X-Real-IP headers."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        first_ip = forwarded.split(",", 1)[0].strip()
        if first_ip:
            return first_ip
    real_ip = request.headers.get("x-real-ip", "").strip()
    if real_ip:
        return real_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def verify_access_code(submitted: str, configured: str) -> bool:
    """Constant-time validation of the 6-digit numeric guest passcode."""
    expected = (configured or "").strip()
    candidate = (submitted or "").strip()
    if not expected or len(candidate) != 6 or not candidate.isascii() or not candidate.isdigit():
        return False
    return hmac.compare_digest(candidate, expected)


def sign_session_token(
    secret: str, ttl_hours: int, now: float | None = None,
) -> tuple[str, int]:
    """Issue an HMAC-SHA256 signed session cookie token and return (token, max_age_seconds)."""
    if not secret:
        raise ValueError("DEMO_AUTH_SECRET must be configured when auth is enabled")
    issued = int(time.time() if now is None else now)
    max_age = max(60, int(ttl_hours) * 3600)
    expires = issued + max_age
    nonce = secrets.token_hex(12)
    payload = f"{issued}.{expires}.{nonce}"
    sig = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}", max_age


def verify_session_token(
    token: str | None, secret: str, now: float | None = None,
) -> bool:
    """Verify HMAC signature and expiration of the demo session cookie."""
    if not token or not secret:
        return False
    parts = token.split(".")
    if len(parts) != 4:
        return False
    issued_s, expires_s, nonce, sig = parts
    if not issued_s.isdigit() or not expires_s.isdigit() or not nonce or not sig:
        return False
    payload = f"{issued_s}.{expires_s}.{nonce}"
    expected_sig = hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return False
    current = time.time() if now is None else now
    return int(expires_s) > current


class LoginBruteForceGuard:
    """Per-IP failed passcode tracker with 15-minute lockout after N consecutive failures."""

    def __init__(self, max_attempts: int = 5, lockout_minutes: int = 15) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.lockout_seconds = max(60, int(lockout_minutes) * 60)
        self._lock = RLock()
        self._failures: dict[str, int] = {}
        self._locked_until: dict[str, float] = {}

    def check_locked(self, ip: str, now: float | None = None) -> int:
        current = time.monotonic() if now is None else now
        with self._lock:
            until = self._locked_until.get(ip, 0.0)
            if until > current:
                return max(1, math.ceil(until - current))
            if ip in self._locked_until:
                self._locked_until.pop(ip, None)
                self._failures.pop(ip, None)
            return 0

    def record_failure(self, ip: str, now: float | None = None) -> tuple[bool, int]:
        current = time.monotonic() if now is None else now
        with self._lock:
            until = self._locked_until.get(ip, 0.0)
            if until > current:
                return True, max(1, math.ceil(until - current))
            count = self._failures.get(ip, 0) + 1
            if count >= self.max_attempts:
                self._failures[ip] = count
                self._locked_until[ip] = current + self.lockout_seconds
                return True, self.lockout_seconds
            self._failures[ip] = count
            return False, self.max_attempts - count

    def record_success(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip, None)
            self._locked_until.pop(ip, None)


class DemoRateLimiter:
    """Sliding-window per-IP rate limiter (per-minute and per-day quotas)."""

    def __init__(self, per_minute: int = 10, per_day: int = 30) -> None:
        self.per_minute = max(1, int(per_minute))
        self.per_day = max(1, int(per_day))
        self._lock = RLock()
        self._events: dict[str, deque[float]] = {}

    def check_and_record(self, ip: str, now: float | None = None) -> tuple[bool, str]:
        current = time.monotonic() if now is None else now
        day_cutoff = current - 86400.0
        minute_cutoff = current - 60.0
        with self._lock:
            history = self._events.setdefault(ip, deque())
            while history and history[0] <= day_cutoff:
                history.popleft()
            if len(history) >= self.per_day:
                return (
                    False,
                    f"公开体验版单日调用已达上限（{self.per_day} 轮/日），请明天再试。",
                )
            minute_count = sum(1 for ts in history if ts > minute_cutoff)
            if minute_count >= self.per_minute:
                return (
                    False,
                    f"请求过于频繁（单分钟上限 {self.per_minute} 次），请稍候再试。",
                )
            history.append(current)
            return True, ""


def validate_input_length(max_chars: int, *texts: str | None) -> None:
    """Enforce maximum character length for user-submitted fields when enabled."""
    if max_chars <= 0:
        return
    for text in texts:
        if text is not None and len(text.strip()) > max_chars:
            raise HTTPException(
                status_code=400,
                detail=f"输入内容过长，公开体验版单次最多支持 {max_chars} 字，请精简后重试。",
            )
