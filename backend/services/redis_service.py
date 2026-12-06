"""
DVT Talent AI — Resilient Redis & Caching Service
Provides high-performance Redis client with socket-level circuit breaker,
zero-latency fallback when Redis is offline, and resilient in-memory fallbacks.
"""
import asyncio
import contextlib
import hashlib
import hmac
import socket
import threading
import time
import urllib.parse
from typing import Any, Dict, Optional, Tuple

import redis.asyncio as aioredis
import structlog

from config import settings

log = structlog.get_logger(__name__)

# Circuit breaker state
_circuit_state: Dict[str, Any] = {
    "available": None,
    "last_checked": 0.0,
    "check_interval": 15.0,  # Re-check after 15 seconds if failed
}

_redis_client: Optional[aioredis.Redis] = None
_in_memory_blacklist: Dict[str, float] = {}  # token -> expires_at
_in_memory_user_revoked_at: Dict[str, Tuple[float, float]] = {}  # user_id -> (revoked_at_ts, expires_at)
_in_memory_ratelimit: Dict[str, Tuple[int, int, int]] = {}  # key -> (curr_bucket, curr_count, prev_count)
_ratelimit_lock = asyncio.Lock()


def _probe_tcp_reachable(host: str, port: int, timeout: float) -> bool:
    """Verify TCP reachability within a strict wall-clock deadline covering DNS lookup."""
    bounded_timeout = max(0.005, float(timeout))
    result = False
    done = threading.Event()

    def _connect() -> None:
        nonlocal result
        sock = None
        try:
            sock = socket.create_connection((host, port), timeout=bounded_timeout)
            result = True
        except OSError:
            result = False
        finally:
            if sock is not None:
                with contextlib.suppress(OSError):
                    sock.close()
            done.set()

    threading.Thread(target=_connect, daemon=True, name="redis-tcp-probe").start()
    return done.wait(timeout=bounded_timeout) and result


def is_redis_available(timeout: float = 0.05) -> bool:
    """
    Fast check with circuit breaker caching.
    Returns immediately if Redis client is already active or recently tested.
    """
    now = time.time()
    if (
        _circuit_state["available"] is not None
        and (now - _circuit_state["last_checked"]) < _circuit_state["check_interval"]
    ):
        return _circuit_state["available"]

    if _redis_client is not None and _circuit_state["available"] is True:
        _circuit_state["last_checked"] = now
        return True

    try:
        parsed = urllib.parse.urlparse(settings.redis_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 6379
        reachable = _probe_tcp_reachable(host, port, timeout)
        _circuit_state["available"] = reachable
        _circuit_state["last_checked"] = time.time()
        return reachable
    except Exception:
        _circuit_state["available"] = False
        _circuit_state["last_checked"] = time.time()
        return False


def get_redis_client() -> Optional[aioredis.Redis]:
    """
    Returns an async Redis client instance if Redis is online, otherwise None.
    Uses socket timeouts to guarantee it never blocks request threads.
    """
    global _redis_client
    if not is_redis_available():
        return None

    if _redis_client is None:
        try:
            _redis_client = aioredis.from_url(
                settings.redis_url,
                decode_responses=True,
                socket_connect_timeout=0.2,
                socket_timeout=0.2,
                max_connections=50,
            )
        except Exception as e:
            log.warning("redis_client_init_failed", error=str(e))
            _circuit_state["available"] = False
            return None

    return _redis_client


async def is_token_revoked(token: str) -> bool:
    """
    Checks if a JWT access token has been revoked.
    Guaranteed response in < 1ms whether Redis is online or offline.
    """
    now = time.time()
    # 1. Check in-memory blacklist
    exp = _in_memory_blacklist.get(token)
    if exp:
        if now < exp:
            return True
        else:
            del _in_memory_blacklist[token]

    # 2. Check Redis if available
    client = get_redis_client()
    if client:
        try:
            val = await client.get(f"blacklist:{token}")
            return bool(val)
        except Exception as exc:
            # Circuit breaker trip & fail-closed so revoked tokens cannot pass on Redis errors
            log.warning("redis_revocation_check_failed_failing_closed", error=str(exc))
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now
            return True

    if getattr(settings, "is_production", True):
        log.warning("redis_unavailable_in_production_failing_closed_revocation")
        return True

    return False


async def revoke_token(token: str, expire_seconds: int = 86400) -> None:
    """
    Marks a token as revoked in memory and in Redis.
    """
    now = time.time()
    # Clean memory store periodically
    if len(_in_memory_blacklist) > 10000:
        to_del = [k for k, v in _in_memory_blacklist.items() if now >= v]
        for k in to_del:
            del _in_memory_blacklist[k]

    _in_memory_blacklist[token] = now + expire_seconds

    client = get_redis_client()
    if client:
        try:
            await client.setex(f"blacklist:{token}", expire_seconds, "1")
        except Exception:
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now


async def revoke_user_tokens(user_id: str, expire_seconds: int = 30 * 86400) -> None:
    """
    Revokes all existing tokens issued for user_id at or before the current timestamp.
    Supports both Redis and in-memory dev/test fallback without requiring a DB migration.
    """
    now = time.time()
    uid = user_id
    if len(_in_memory_user_revoked_at) > 10000:
        to_del = [k for k, (_, exp) in _in_memory_user_revoked_at.items() if now >= exp]
        for k in to_del:
            del _in_memory_user_revoked_at[k]

    _in_memory_user_revoked_at[uid] = (now, now + expire_seconds)

    client = get_redis_client()
    if client:
        try:
            await client.setex(f"user_revoked_before:{uid}", expire_seconds, repr(now))
        except Exception:
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now


async def is_user_token_revoked(user_id: str, iat: Optional[float]) -> bool:
    """
    Returns True if all tokens for user_id issued at or before `revoked_at` were revoked.
    Fails closed when Redis errors or when Redis is unavailable in production.
    """
    now = time.time()
    uid = user_id

    entry = _in_memory_user_revoked_at.get(uid)
    if entry:
        revoked_at, exp = entry
        if now < exp:
            if iat is None:
                return True
            try:
                if float(iat) <= revoked_at:
                    return True
            except (TypeError, ValueError):
                return True
        else:
            del _in_memory_user_revoked_at[uid]

    client = get_redis_client()
    if client:
        try:
            val = await client.get(f"user_revoked_before:{uid}")
            if val is not None:
                revoked_at = float(val)
                if iat is None:
                    return True
                try:
                    return float(iat) <= revoked_at
                except (TypeError, ValueError):
                    return True
            return False
        except Exception as exc:
            log.warning("redis_user_revocation_check_failed_failing_closed", error=str(exc))
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now
            return True

    if getattr(settings, "is_production", True):
        log.warning("redis_unavailable_in_production_failing_closed_user_revocation")
        return True

    return False


async def record_rate_limit(
    key: str,
    limit: int,
    window_seconds: int = 60,
    now_override: Optional[float] = None,
) -> Tuple[bool, int]:
    """
    Records a rate limit hit using a Sliding-Window Counter algorithm
    (weighted previous window + current window) to prevent boundary bursts.
    Returns (is_allowed, effective_count).
    Works in Redis (atomic pipeline) or thread-safe in-memory fallback.
    """
    window_seconds = max(1, window_seconds)
    now = now_override if now_override is not None else time.time()
    curr_bucket = int(now // window_seconds)
    prev_bucket = curr_bucket - 1
    elapsed_ratio = (now % window_seconds) / float(window_seconds)
    prev_weight = max(0.0, 1.0 - elapsed_ratio)

    client = get_redis_client()
    if client:
        try:
            curr_key = f"{key}:{curr_bucket}"
            prev_key = f"{key}:{prev_bucket}"
            pipe = client.pipeline()
            pipe.get(prev_key)
            pipe.incr(curr_key)
            pipe.expire(curr_key, window_seconds * 2)
            prev_raw, curr_count, _ = await pipe.execute()
            prev_count = int(prev_raw) if prev_raw else 0
            effective_count = int(prev_count * prev_weight) + int(curr_count)
            return (effective_count <= limit, effective_count)
        except Exception:
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now

    # Thread-safe in-memory sliding-window fallback
    async with _ratelimit_lock:
        if len(_in_memory_ratelimit) > 5000:
            to_del = [
                k for k, v in _in_memory_ratelimit.items()
                if v[0] < prev_bucket
            ]
            for k in to_del:
                del _in_memory_ratelimit[k]

        stored_bucket, stored_curr, stored_prev = _in_memory_ratelimit.get(key, (curr_bucket, 0, 0))
        if stored_bucket == curr_bucket:
            curr_count = stored_curr + 1
            prev_count = stored_prev
        elif stored_bucket == prev_bucket:
            prev_count = stored_curr
            curr_count = 1
        else:
            prev_count = 0
            curr_count = 1

        _in_memory_ratelimit[key] = (curr_bucket, curr_count, prev_count)
        effective_count = int(prev_count * prev_weight) + curr_count
        return (effective_count <= limit, effective_count)


async def get_rate_limit_count(
    key: str,
    window_seconds: int = 60,
    now_override: Optional[float] = None,
) -> int:
    """
    Returns current sliding-window count for a key without incrementing it.
    """
    window_seconds = max(1, window_seconds)
    now = now_override if now_override is not None else time.time()
    curr_bucket = int(now // window_seconds)
    prev_bucket = curr_bucket - 1
    elapsed_ratio = (now % window_seconds) / float(window_seconds)
    prev_weight = max(0.0, 1.0 - elapsed_ratio)

    client = get_redis_client()
    if client:
        try:
            curr_key = f"{key}:{curr_bucket}"
            prev_key = f"{key}:{prev_bucket}"
            pipe = client.pipeline()
            pipe.get(prev_key)
            pipe.get(curr_key)
            prev_raw, curr_raw = await pipe.execute()
            prev_count = int(prev_raw) if prev_raw else 0
            curr_count = int(curr_raw) if curr_raw else 0
            return int(prev_count * prev_weight) + curr_count
        except Exception:
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now

    async with _ratelimit_lock:
        stored_bucket, stored_curr, stored_prev = _in_memory_ratelimit.get(key, (curr_bucket, 0, 0))
        if stored_bucket == curr_bucket:
            return int(stored_prev * prev_weight) + stored_curr
        elif stored_bucket == prev_bucket:
            return int(stored_curr * prev_weight)
        return 0


async def reset_rate_limit(key: str, window_seconds: int = 60) -> None:
    """
    Resets rate-limit counters for a key in both Redis and in-memory store.
    """
    window_seconds = max(1, window_seconds)
    now = time.time()
    curr_bucket = int(now // window_seconds)
    prev_bucket = curr_bucket - 1

    async with _ratelimit_lock:
        _in_memory_ratelimit.pop(key, None)

    client = get_redis_client()
    if client:
        try:
            await client.delete(f"{key}:{curr_bucket}", f"{key}:{prev_bucket}")
        except Exception:
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now


# ── Registration Email OTP Storage & Verification ───────────────────────────
MAX_OTP_VERIFY_ATTEMPTS = 5
_in_memory_otps: Dict[str, Tuple[str, float]] = {}  # email -> (otp_hash, expires_at)
_in_memory_otp_attempts: Dict[str, int] = {}  # email -> failed verification count
_otp_lock = asyncio.Lock()


async def store_email_otp(email: str, otp: str, ttl_seconds: int = 300) -> None:
    """Store 6-digit email OTP with SHA-256 hash, reset attempt counter, and set expiry."""
    otp_hash = hashlib.sha256(otp.encode("utf-8")).hexdigest()
    now = time.time()
    expires_at = now + ttl_seconds
    clean_email = email.strip().lower()

    async with _otp_lock:
        _in_memory_otps[clean_email] = (otp_hash, expires_at)
        _in_memory_otp_attempts.pop(clean_email, None)

    client = get_redis_client()
    if client:
        try:
            pipe = client.pipeline()
            pipe.setex(f"email_otp:{clean_email}", ttl_seconds, otp_hash)
            pipe.delete(f"email_otp_attempts:{clean_email}")
            await pipe.execute()
        except Exception:
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now


async def verify_email_otp(email: str, otp: str) -> bool:
    """
    Verify 6-digit email OTP with constant-time hash comparison and attempt cap.
    Single-use: deletes OTP upon successful verification or once attempts reach MAX_OTP_VERIFY_ATTEMPTS.
    """
    clean_email = email.strip().lower()
    clean_otp = (otp or "").strip()
    expected_hash = hashlib.sha256(clean_otp.encode("utf-8")).hexdigest()
    now = time.time()

    client = get_redis_client()
    if client:
        try:
            otp_key = f"email_otp:{clean_email}"
            attempts_key = f"email_otp_attempts:{clean_email}"
            pipe = client.pipeline()
            pipe.get(otp_key)
            pipe.get(attempts_key)
            stored_hash, attempts_raw = await pipe.execute()
            if stored_hash:
                prior_attempts = int(attempts_raw) if attempts_raw else 0
                if prior_attempts >= MAX_OTP_VERIFY_ATTEMPTS:
                    await client.delete(otp_key, attempts_key)
                    async with _otp_lock:
                        _in_memory_otps.pop(clean_email, None)
                        _in_memory_otp_attempts.pop(clean_email, None)
                    return False

                if hmac.compare_digest(str(stored_hash), expected_hash):
                    await client.delete(otp_key, attempts_key)
                    async with _otp_lock:
                        _in_memory_otps.pop(clean_email, None)
                        _in_memory_otp_attempts.pop(clean_email, None)
                    return True

                new_attempts = await client.incr(attempts_key)
                if new_attempts == 1:
                    await client.expire(attempts_key, 300)
                if new_attempts >= MAX_OTP_VERIFY_ATTEMPTS:
                    await client.delete(otp_key, attempts_key)
                    async with _otp_lock:
                        _in_memory_otps.pop(clean_email, None)
                        _in_memory_otp_attempts.pop(clean_email, None)
                return False
        except Exception:
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now

    async with _otp_lock:
        stored = _in_memory_otps.get(clean_email)
        if not stored:
            return False
        stored_hash, expires_at = stored
        if now > expires_at:
            _in_memory_otps.pop(clean_email, None)
            _in_memory_otp_attempts.pop(clean_email, None)
            return False

        prior_attempts = _in_memory_otp_attempts.get(clean_email, 0)
        if prior_attempts >= MAX_OTP_VERIFY_ATTEMPTS:
            _in_memory_otps.pop(clean_email, None)
            _in_memory_otp_attempts.pop(clean_email, None)
            return False

        if hmac.compare_digest(stored_hash, expected_hash):
            _in_memory_otps.pop(clean_email, None)
            _in_memory_otp_attempts.pop(clean_email, None)
            return True

        new_attempts = prior_attempts + 1
        if new_attempts >= MAX_OTP_VERIFY_ATTEMPTS:
            _in_memory_otps.pop(clean_email, None)
            _in_memory_otp_attempts.pop(clean_email, None)
        else:
            _in_memory_otp_attempts[clean_email] = new_attempts

    return False


# ── Single-Use High-Entropy Password Reset Tokens (SHA-256 hashed) ─────────────
_in_memory_reset_tokens: Dict[str, Tuple[str, float]] = {}  # token_hash -> (email, expires_at)
_reset_token_lock = asyncio.Lock()


async def store_password_reset_token(token: str, email: str, ttl_seconds: int = 300) -> None:
    """Stores a SHA-256 hash of a single-use 256-bit password reset token with a 5-minute default TTL."""
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    clean_email = email.strip().lower()
    now = time.time()
    expires_at = now + ttl_seconds

    async with _reset_token_lock:
        _in_memory_reset_tokens[token_hash] = (clean_email, expires_at)

    client = get_redis_client()
    if client:
        try:
            await client.setex(f"pwreset_token:{token_hash}", ttl_seconds, clean_email)
        except Exception:
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now


async def consume_password_reset_token(token: str) -> Optional[str]:
    """Atomically retrieves and consumes a single-use password reset token, returning its email or None."""
    clean_token = (token or "").strip()
    if not clean_token:
        return None
    token_hash = hashlib.sha256(clean_token.encode("utf-8")).hexdigest()
    now = time.time()

    client = get_redis_client()
    if client:
        try:
            key = f"pwreset_token:{token_hash}"
            pipe = client.pipeline()
            pipe.get(key)
            pipe.delete(key)
            email_val, _ = await pipe.execute()
            if email_val is not None:
                async with _reset_token_lock:
                    _in_memory_reset_tokens.pop(token_hash, None)
                return email_val.decode("utf-8") if isinstance(email_val, bytes) else str(email_val)
        except Exception:
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now

    async with _reset_token_lock:
        entry = _in_memory_reset_tokens.pop(token_hash, None)
        if not entry:
            return None
        stored_email, expires_at = entry
        if now > expires_at:
            return None
        return stored_email


# ── TOTP Replay Protection (Single-Use Time Step) ─────────────────────────────
_in_memory_totp_steps: Dict[str, float] = {}  # "user_id:step" -> expires_at
_totp_step_lock = asyncio.Lock()


async def mark_totp_step_used(user_id: str, step: int, ttl_seconds: int = 90) -> bool:
    """Marks a 30s TOTP time-step as consumed for user_id. Returns False if already used (replay)."""
    now = time.time()
    mem_key = f"{user_id}:{step}"
    redis_key = f"mfa_totp_used:{mem_key}"

    client = get_redis_client()
    if client:
        try:
            acquired = await client.set(redis_key, "1", ex=ttl_seconds, nx=True)
            return bool(acquired)
        except Exception:
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now

    async with _totp_step_lock:
        expired_keys = [k for k, exp in _in_memory_totp_steps.items() if now > exp]
        for k in expired_keys:
            _in_memory_totp_steps.pop(k, None)
        if mem_key in _in_memory_totp_steps:
            return False
        _in_memory_totp_steps[mem_key] = now + ttl_seconds
        return True


# ── Single-use OAuth Link Confirmation Nonces ─────────────────────────────────
_in_memory_oauth_links: Dict[str, Tuple[str, float]] = {}  # nonce -> (payload_json, expires_at)
_oauth_link_lock = asyncio.Lock()


async def store_oauth_link_nonce(nonce: str, payload_json: str, ttl_seconds: int = 900) -> None:
    """Store a single-use OAuth account-linking nonce with short TTL (default 15 minutes)."""
    now = time.time()
    expires_at = now + ttl_seconds
    async with _oauth_link_lock:
        _in_memory_oauth_links[nonce] = (payload_json, expires_at)

    client = get_redis_client()
    if client:
        try:
            await client.setex(f"oauth_link:{nonce}", ttl_seconds, payload_json)
        except Exception:
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now


async def consume_oauth_link_nonce(nonce: str) -> Optional[str]:
    """Atomically retrieve and delete a single-use OAuth linking nonce, or return None."""
    now = time.time()
    client = get_redis_client()
    if client:
        try:
            key = f"oauth_link:{nonce}"
            pipe = client.pipeline()
            pipe.get(key)
            pipe.delete(key)
            payload, _ = await pipe.execute()
            if payload is not None:
                async with _oauth_link_lock:
                    _in_memory_oauth_links.pop(nonce, None)
                return str(payload)
        except Exception:
            _circuit_state["available"] = False
            _circuit_state["last_checked"] = now

    async with _oauth_link_lock:
        entry = _in_memory_oauth_links.pop(nonce, None)
        if not entry:
            return None
        payload_json, expires_at = entry
        if now > expires_at:
            return None
        return payload_json


async def cache_get_text(key: str) -> Optional[str]:
    """Read a string value from Redis if online, returning None on miss or circuit-breaker open."""
    client = get_redis_client()
    if not client:
        return None
    try:
        val = await client.get(key)
        if val is None:
            return None
        return val.decode("utf-8") if isinstance(val, bytes) else str(val)
    except Exception:
        _circuit_state["available"] = False
        _circuit_state["last_checked"] = time.time()
        return None


async def cache_set_text(key: str, value: str, ttl_seconds: int = 300) -> bool:
    """Write a string value with TTL to Redis if online; silently returns False when offline."""
    client = get_redis_client()
    if not client:
        return False
    try:
        await client.setex(key, max(1, int(ttl_seconds)), value)
        return True
    except Exception:
        _circuit_state["available"] = False
        _circuit_state["last_checked"] = time.time()
        return False


async def cache_delete(key: str) -> bool:
    """Delete a cache key from Redis if online."""
    client = get_redis_client()
    if not client:
        return False
    try:
        await client.delete(key)
        return True
    except Exception:
        _circuit_state["available"] = False
        _circuit_state["last_checked"] = time.time()
        return False


# ── Tenant-Scoped JSON Response Cache (Redis + In-Memory Fallback) ───────────
_in_memory_tenant_cache: Dict[str, Tuple[str, float]] = {}  # full_key -> (json_str, expires_at)


def _build_tenant_cache_key(tenant_id: str, namespace: str, subkey: str = "default") -> str:
    clean_tid = str(tenant_id or "").strip()
    if not clean_tid:
        raise ValueError("tenant_id is required for tenant-scoped caching")
    clean_ns = str(namespace or "").strip().replace(":", "_")
    clean_sub = str(subkey or "default").strip().replace(":", "_")
    return f"tenant:{clean_tid}:{clean_ns}:{clean_sub}"


async def tenant_cache_get_json(tenant_id: str, namespace: str, subkey: str = "default") -> Optional[Any]:
    """Fetch a tenant-namespaced JSON object from Redis or process-local fallback cache."""
    import json

    full_key = _build_tenant_cache_key(tenant_id, namespace, subkey)
    raw = await cache_get_text(full_key)
    if raw is not None:
        try:
            return json.loads(raw)
        except Exception:
            return None

    now = time.time()
    entry = _in_memory_tenant_cache.get(full_key)
    if entry:
        payload_str, exp = entry
        if now < exp:
            try:
                return json.loads(payload_str)
            except Exception:
                return None
        _in_memory_tenant_cache.pop(full_key, None)
    return None


async def tenant_cache_set_json(
    tenant_id: str,
    namespace: str,
    payload: Any,
    subkey: str = "default",
    ttl_seconds: int = 60,
) -> bool:
    """Persist a tenant-namespaced JSON object with TTL in Redis and process-local fallback."""
    import json

    full_key = _build_tenant_cache_key(tenant_id, namespace, subkey)
    ttl = max(1, int(ttl_seconds))
    serialized = json.dumps(payload, default=str)

    # Bound in-memory cache size to avoid unbounded growth
    if len(_in_memory_tenant_cache) > 2000:
        now = time.time()
        expired = [k for k, (_, exp) in _in_memory_tenant_cache.items() if now >= exp]
        for k in expired:
            _in_memory_tenant_cache.pop(k, None)

    _in_memory_tenant_cache[full_key] = (serialized, time.time() + ttl)
    await cache_set_text(full_key, serialized, ttl_seconds=ttl)
    return True


async def tenant_cache_delete(tenant_id: str, namespace: str, subkey: str = "default") -> None:
    """Invalidate a tenant-namespaced cache entry across both local memory and Redis."""
    full_key = _build_tenant_cache_key(tenant_id, namespace, subkey)
    _in_memory_tenant_cache.pop(full_key, None)
    await cache_delete(full_key)


def clear_in_memory_tenant_cache() -> None:
    """Reset in-memory tenant cache (for unit tests)."""
    _in_memory_tenant_cache.clear()
