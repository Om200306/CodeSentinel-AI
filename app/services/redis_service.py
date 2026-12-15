from redis import Redis
from redis.exceptions import RedisError

from app.config import settings


def get_redis_client(url: str | None = None) -> Redis:
    """Create a Redis client configured with timeouts and health-check interval."""
    target_url = url or settings.REDIS_URL
    if not target_url:
        raise RuntimeError("REDIS_URL is not configured")

    return Redis.from_url(
        target_url,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
        health_check_interval=30,
    )


def check_redis_connection(client: Redis | None = None) -> bool:
    """Verify Redis connectivity using PING."""
    redis_client = client or get_redis_client()
    try:
        return bool(redis_client.ping())
    except RedisError:
        return False
    finally:
        if client is None:
            redis_client.close()
