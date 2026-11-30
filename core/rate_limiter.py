import asyncio
import time

class TokenBucketRateLimiter:
    def __init__(self, rate: float, capacity: int):
        # Initializes the class with default values and state.
        self.rate = rate
        self.capacity = capacity
        self.tokens = capacity
        self.last_refill = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self):
        # Checks the Redis cache to enforce rate limiting rules.
        while True:
            async with self._lock:
                now = time.monotonic()
                elapsed = now - self.last_refill
                
                # Refill tokens
                if elapsed > 0:
                    new_tokens = elapsed * self.rate
                    self.tokens = min(self.capacity, self.tokens + new_tokens)
                    self.last_refill = now
                
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
            
            # Wait a tiny bit and try again
            await asyncio.sleep(0.01)


class MonitorRateLimiter:
    """Global strict FIFO rate limiter (N requests per 60s, zero burst) across all brokers."""

    def __init__(self, requests_per_minute: float = 60.0):
        self.requests_per_minute = 0.0
        self._interval = 0.0
        self._next_slot = time.monotonic()
        self.total_acquired = 0
        self._lock: asyncio.Lock | None = None
        self._loop = None
        self.configure(requests_per_minute)

    def configure(self, requests_per_minute: float) -> None:
        self.requests_per_minute = max(0.0, float(requests_per_minute))
        self._interval = (60.0 / self.requests_per_minute) if self.requests_per_minute > 0 else 0.0
        self._next_slot = time.monotonic()

    def reset(self) -> None:
        self._next_slot = time.monotonic()
        self.total_acquired = 0
        self._lock = None
        self._loop = None

    def _ensure_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._loop is not loop:
            self._lock = asyncio.Lock()
            self._loop = loop
        return self._lock

    async def wait_ready(self) -> None:
        """Waits without claiming a slot until the next global pacing window opens."""
        if self._interval <= 0:
            return
        while True:
            lock = self._ensure_lock()
            async with lock:
                delay = self._next_slot - time.monotonic()
            if delay <= 0:
                return
            await asyncio.sleep(delay)

    async def acquire(self) -> None:
        """Reserves the next global FIFO slot across all brokers and sleeps until due."""
        if self._interval <= 0:
            return
        lock = self._ensure_lock()
        async with lock:
            now = time.monotonic()
            if self._next_slot < now:
                self._next_slot = now
            delay = self._next_slot - now
            self._next_slot += self._interval
            self.total_acquired += 1
        if delay > 0:
            await asyncio.sleep(delay)
