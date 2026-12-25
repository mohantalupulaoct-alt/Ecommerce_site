"""Redis client, distributed lock and rate limiter."""
import logging
import uuid
from contextlib import contextmanager

import redis

from app.config import settings

log = logging.getLogger(__name__)

_client: redis.Redis | None = None


def get_redis() -> redis.Redis:
    global _client
    if _client is None:
        _client = redis.Redis.from_url(
            settings.redis_url, decode_responses=True, socket_timeout=1, socket_connect_timeout=1
        )
    return _client


class LockNotAcquired(Exception):
    pass


# Delete the lock only if we still own it (our token), so we never release someone else's lock
# after ours expired.
_RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


@contextmanager
def redis_lock(name: str, ttl_seconds: int):
    """Mutual exclusion across all app instances. Raises LockNotAcquired if already held.

    If Redis itself is down we log and continue WITHOUT the lock ("fail open"): the Redis lock is
    only the fast first line of defence, correctness is enforced by Postgres (unique key + row locks).
    """
    token = uuid.uuid4().hex
    client = None
    try:
        client = get_redis()
        if not client.set(name, token, nx=True, ex=ttl_seconds):
            raise LockNotAcquired(name)
    except redis.RedisError:
        log.warning("Redis unavailable, continuing without lock %s", name)
        client = None

    try:
        yield
    finally:
        if client is not None:
            try:
                client.eval(_RELEASE_SCRIPT, 1, name, token)
            except redis.RedisError:
                pass  # lock expires on its own via TTL


def hit_rate_limit(key: str, limit: int, window_seconds: int) -> int | None:
    """Fixed-window counter. Returns None if the call is allowed, otherwise the seconds until it resets.

    SET NX EX + INCR run in one atomic pipeline, so a crash can never leave a counter without an
    expiry (which would block the user forever). Fails open if Redis is down: better to serve than lock out.
    """
    try:
        pipe = get_redis().pipeline()
        pipe.set(key, 0, ex=window_seconds, nx=True)  # starts the window on the first hit
        pipe.incr(key)
        pipe.ttl(key)
        _, count, ttl = pipe.execute()
    except redis.RedisError:
        log.warning("Redis unavailable, rate limit skipped for %s", key)
        return None
    return max(ttl, 1) if count > limit else None
