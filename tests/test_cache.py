"""
Интеграционные тесты для логики кеширования.

Требования для запуска:
  - Запущенный Redis (можно через docker: docker run -p 6379:6379 redis:alpine)
  - Переменная окружения REDIS_URL (или дефолт localhost:6379)
"""

import json
import pytest
import pytest_asyncio
from unittest.mock import AsyncMock, patch, MagicMock
from app import cache


# ─── Фикстуры ────────────────────────────────────────────────────────────────

@pytest_asyncio.fixture(autouse=True)
async def reset_redis_singleton():
    """Сбрасывает синглтон Redis между тестами."""
    cache._redis = None
    yield
    await cache.close_redis()


def make_fake_redis(store: dict) -> AsyncMock:
    """Фабрика мок-Redis с in-memory хранилищем."""
    redis = AsyncMock()

    async def fake_get(key):
        return store.get(key)

    async def fake_setex(key, ttl, value):
        store[key] = value

    async def fake_delete(key):
        store.pop(key, None)

    redis.get.side_effect = fake_get
    redis.setex.side_effect = fake_setex
    redis.delete.side_effect = fake_delete
    return redis


# ─── Тесты ───────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_cache_miss_returns_none():
    """При отсутствии ключа get_cached_post возвращает None."""
    store = {}
    with patch("app.cache.get_redis", return_value=AsyncMock(
        get=AsyncMock(return_value=None)
    )):
        result = await cache.get_cached_post(999)
        assert result is None


@pytest.mark.asyncio
async def test_set_and_get_cached_post():
    """Сохранённый пост возвращается из кеша корректно."""
    store = {}
    fake_redis = make_fake_redis(store)

    with patch("app.cache.get_redis", new=AsyncMock(return_value=fake_redis)):
        post_data = {
            "id": 1,
            "title": "Hello",
            "content": "World",
            "created_at": "2024-01-01T00:00:00",
            "updated_at": "2024-01-01T00:00:00",
        }
        await cache.set_cached_post(1, post_data)
        result = await cache.get_cached_post(1)

    assert result is not None
    assert result["id"] == 1
    assert result["title"] == "Hello"


@pytest.mark.asyncio
async def test_invalidate_removes_cache():
    """После инвалидации кеш-ключ удаляется."""
    post_data = {"id": 2, "title": "Test", "content": "...",
                 "created_at": "2024-01-01T00:00:00", "updated_at": "2024-01-01T00:00:00"}
    store = {"post:2": json.dumps(post_data)}
    fake_redis = make_fake_redis(store)

    with patch("app.cache.get_redis", new=AsyncMock(return_value=fake_redis)):
        # До инвалидации пост есть в кеше
        before = await cache.get_cached_post(2)
        assert before is not None

        # Инвалидируем
        await cache.invalidate_post_cache(2)

        # После — нет
        after = await cache.get_cached_post(2)
        assert after is None


@pytest.mark.asyncio
async def test_cache_key_format():
    """Проверяем формат ключа в Redis."""
    store = {}
    fake_redis = make_fake_redis(store)

    with patch("app.cache.get_redis", new=AsyncMock(return_value=fake_redis)):
        await cache.set_cached_post(42, {"id": 42, "title": "x", "content": "y",
                                         "created_at": "2024-01-01", "updated_at": "2024-01-01"})

    assert "post:42" in store


@pytest.mark.asyncio
async def test_set_uses_ttl():
    """set_cached_post вызывает setex с настроенным TTL."""
    fake_redis = AsyncMock()
    fake_redis.setex = AsyncMock()

    with patch("app.cache.get_redis", new=AsyncMock(return_value=fake_redis)):
        from app.config import settings
        await cache.set_cached_post(1, {"id": 1, "title": "t", "content": "c",
                                        "created_at": "2024-01-01", "updated_at": "2024-01-01"})

    fake_redis.setex.assert_called_once()
    call_args = fake_redis.setex.call_args
    assert call_args[0][1] == settings.cache_ttl  # второй аргумент = TTL
