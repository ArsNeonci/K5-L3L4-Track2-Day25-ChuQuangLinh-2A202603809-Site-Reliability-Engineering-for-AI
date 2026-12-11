"""Bounded retries, per-model breakers, tenant isolation and admission control.

Decisions use only statuses and live gateway signals; no harness state is read.
The local mock generates read-only chat responses. A production client needs
an idempotency contract before retrying any operation with side effects.
"""
from __future__ import annotations

import random
import threading
import time

# --------------------------------------------------------------------------
# Tunables. The lab reads these; justify each value in REPORT.md.
# --------------------------------------------------------------------------
CONFIG = {
    "primary_model": "main-large",
    "fallback_model": "fallback-small",  # degrade explicitly after primary failure
    "max_attempts": 2,               # total tries per model (1 = no retry)
    "request_timeout_s": 1.0,        # per socket operation, not an end-to-end deadline
    "max_inflight": 12,              # six running plus roughly one wave queued
    "tenant_rate_per_s": 9.0,        # room for a normal interactive tenant
    "tenant_burst": 16,              # absorb short Poisson bursts, not sustained spam
    "breaker_failure_threshold": 4,  # consecutive failures that open the breaker (B)
    "breaker_reset_s": 2.0,          # how long the breaker stays open (B)
}


# --------------------------------------------------------------------------
# B1 · Retry with backoff
# --------------------------------------------------------------------------
def backoff_delay(attempt: int, retry_after_s: float | None, rng: random.Random) -> float:
    """Full jitter with a capped exponential envelope; Retry-After is a floor.

    The floor takes precedence over the jitter cap. It can exceed the TTFT
    budget, so the interactive retry classifier deliberately excludes 429.
    """
    ceiling = min(0.15, 0.025 * 2 ** min(max(attempt - 1, 0), 20))
    jitter = rng.uniform(0.0, ceiling)
    return max(jitter, max(0.0, retry_after_s or 0.0))


def is_retryable(status: int) -> bool:
    """Retry transient failures for read-only chat; fail fast on quota/auth errors."""
    return status in (408, 500, 502, 503, 504)


# --------------------------------------------------------------------------
# B2 · Circuit breaker (one instance per model)
# --------------------------------------------------------------------------
class CircuitBreaker:
    """Thread-safe breaker with one half-open request and stale-result fencing.

    Gateway calls allow once per model and record once per attempt. A probe
    therefore admits one request, which may make the configured bounded retry.
    """

    def __init__(self, failure_threshold: int, reset_s: float):
        if failure_threshold < 1 or reset_s < 0:
            raise ValueError("breaker requires a positive threshold and nonnegative reset")
        self.failure_threshold = failure_threshold
        self.reset_s = reset_s
        self.state = "closed"
        self.lock = threading.Lock()
        self.failures = 0
        self.opened_at = 0.0
        self.generation = 0
        self.local = threading.local()

    def allow(self) -> bool:
        with self.lock:
            if self.state == "open":
                if now() - self.opened_at < self.reset_s:
                    return False
                self.state = "half-open"
                self.local.probe = True
            elif self.state == "half-open":
                return False
            else:
                self.local.probe = False
            self.local.generation = self.generation
            return True

    def record(self, success: bool) -> None:
        with self.lock:
            if self.state == "open":
                return
            if getattr(self.local, "generation", self.generation) != self.generation:
                return  # completion from a request admitted before the last trip
            if self.state == "half-open":
                if not getattr(self.local, "probe", False):
                    return
                if success:
                    self.state = "closed"
                    self.failures = 0
                    self.generation += 1
                    return
            elif success:
                self.failures = 0
                return
            self.failures += 1
            if self.state == "half-open" or self.failures >= self.failure_threshold:
                self.state = "open"
                self.opened_at = now()
                self.generation += 1


# --------------------------------------------------------------------------
# C1 · Per-tenant token bucket
# --------------------------------------------------------------------------
class TokenBucket:
    """One full bucket per tenant; refill and debit form one critical section."""

    def __init__(self, rate_per_s: float, burst: int):
        if rate_per_s < 0 or burst < 1:
            raise ValueError("bucket requires a nonnegative rate and positive burst")
        self.rate_per_s = rate_per_s
        self.burst = burst
        self.tokens = float(burst)
        self.updated_at = now()
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            current = now()
            elapsed = max(0.0, current - self.updated_at)
            self.tokens = min(float(self.burst), self.tokens + elapsed * self.rate_per_s)
            self.updated_at = current
            if self.tokens < 1.0:
                return False
            self.tokens -= 1.0
            return True


# --------------------------------------------------------------------------
# C2 · Admission control / load shedding
# --------------------------------------------------------------------------
def should_shed(inflight: int, recent_p95_ttft_ms: float | None) -> bool:
    """Bound outstanding work; do not latch shedding on a stale latency sample.

    The last successful-request p95 cannot age out while all requests are
    rejected. Using it alone could prevent recovery. Inflight is live and
    falls as work completes. The frozen gateway's check/increment is not
    atomic, so this cap is approximate under concurrent admission.
    """
    return inflight >= CONFIG["max_inflight"]


def now() -> float:
    return time.monotonic()
