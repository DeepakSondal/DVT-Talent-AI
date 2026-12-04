"""
DVT Talent AI — PyBreaker Circuit Breakers for External Providers
Protects FastAPI workers from cascading hangs when third-party APIs (Gmail/Resend/Graph,
Serper search, LLM gateways) suffer transient outages or 5xx storms.
"""
from typing import Any, Awaitable, Callable, TypeVar

import pybreaker
import structlog

log = structlog.get_logger(__name__)
T = TypeVar("T")


class ProviderTransientError(RuntimeError):
    """Raised when an upstream provider fails with a network error or 5xx status."""


class _StructlogBreakerListener(pybreaker.CircuitBreakerListener):
    def state_change(self, cb: pybreaker.CircuitBreaker, old_state: Any, new_state: Any) -> None:
        log.warning(
            "circuit_breaker_state_change",
            breaker=cb.name,
            old_state=getattr(old_state, "name", str(old_state)),
            new_state=getattr(new_state, "name", str(new_state)),
            fail_counter=cb.fail_counter,
        )


_listener = _StructlogBreakerListener()

email_provider_breaker = pybreaker.CircuitBreaker(
    fail_max=5,
    reset_timeout=60,
    name="email_provider",
    listeners=[_listener],
)

serper_breaker = pybreaker.CircuitBreaker(
    fail_max=5,
    reset_timeout=60,
    name="serper_search",
    listeners=[_listener],
)

llm_breaker = pybreaker.CircuitBreaker(
    fail_max=5,
    reset_timeout=60,
    name="llm_provider",
    exclude=[ValueError, TypeError],
    listeners=[_listener],
)


async def call_async_with_breaker(
    breaker: pybreaker.CircuitBreaker,
    func: Callable[..., Awaitable[T]],
    *args: Any,
    **kwargs: Any,
) -> T:
    """Execute an async callable guarded by a PyBreaker CircuitBreaker without holding locks across awaits."""
    with breaker._lock:
        state = breaker.state
        state.before_call(func, *args, **kwargs)
        for listener in breaker.listeners:
            listener.before_call(breaker, func, *args, **kwargs)
    try:
        result = await func(*args, **kwargs)
    except BaseException as exc:
        with breaker._lock:
            breaker.state._handle_error(exc)
        raise
    else:
        with breaker._lock:
            breaker.state._handle_success()
        return result


def reset_all_breakers() -> None:
    """Close and reset all shared breakers (used by tests and admin recovery)."""
    for cb in (email_provider_breaker, serper_breaker, llm_breaker):
        cb.close()
