from app.config import settings
from app.services import redis_service


def test_redis_url_configured():
    assert settings.REDIS_URL.startswith(("redis://", "rediss://"))


def test_check_redis_connection_with_mock_client():
    class FakeRedis:
        def __init__(self, result: bool):
            self.result = result
            self.closed = False

        def ping(self) -> bool:
            return self.result

        def close(self) -> None:
            self.closed = True

    assert redis_service.check_redis_connection(FakeRedis(True)) is True
    assert redis_service.check_redis_connection(FakeRedis(False)) is False


def test_check_redis_connection_handles_redis_error(monkeypatch):
    from redis.exceptions import ConnectionError as RedisConnectionError

    class FailingRedis:
        def __init__(self):
            self.closed = False

        def ping(self) -> bool:
            raise RedisConnectionError("Redis unavailable")

        def close(self) -> None:
            self.closed = True

    failing = FailingRedis()
    monkeypatch.setattr(redis_service, "get_redis_client", lambda url=None: failing)

    assert redis_service.check_redis_connection() is False
    assert failing.closed is True


def test_live_redis_connection():
    client = redis_service.get_redis_client()
    try:
        assert client.ping() is True
    finally:
        client.close()
