"""
Интеграционные тесты для проверки логики кеширования через HTTP.

Тестирует полный цикл запросов:
  cache-miss → запрос в БД → запись в Redis → cache-hit → инвалидация

Запуск:
  pytest tests/test_integration.py -v
"""

import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from httpx import ASGITransport

from app.database import get_db
from app.main import app


# ─── Helpers ─────────────────────────────────────────────────────────────────


def make_post_orm(
    id: int, title: str = "Test Post", content: str = "Hello"
) -> MagicMock:
    """Создаёт объект поста, имитирующий ORM-модель."""
    post = MagicMock()
    post.id = id
    post.title = title
    post.content = content
    now = datetime(2024, 1, 1, tzinfo=timezone.utc)
    post.created_at = now
    post.updated_at = now
    return post


def make_fake_redis() -> tuple[AsyncMock, dict]:
    """Возвращает (mock Redis, in-memory store) для изоляции тестов."""
    store: dict = {}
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
    return redis, store


# ─── Fixtures ────────────────────────────────────────────────────────────────


def make_mock_engine() -> MagicMock:
    """
    Создаёт мок engine с методом begin() как async context manager.
    AsyncEngine.begin — read-only атрибут, поэтому патчим весь engine в app.main.
    """
    mock_engine = MagicMock()

    @asynccontextmanager
    async def mock_begin():
        conn = AsyncMock()
        conn.run_sync = AsyncMock()
        yield conn

    mock_engine.begin = mock_begin
    return mock_engine


@pytest.fixture
def mock_db():
    """Мок AsyncSession с предустановленными AsyncMock-методами."""
    session = AsyncMock()
    session.get = AsyncMock(return_value=None)
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    session.delete = AsyncMock()
    return session


@pytest.fixture
async def client(mock_db):
    """
    Тестовый HTTP-клиент с:
      - отключённым подключением к БД при старте (нет CREATE TABLE)
      - переопределённой зависимостью get_db
    """

    async def override_get_db():
        yield mock_db

    app.dependency_overrides[get_db] = override_get_db

    with patch("app.main.engine", make_mock_engine()):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            yield c

    app.dependency_overrides.clear()


# ─── Тесты ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_post_cache_miss_fetches_from_db(client, mock_db):
    """При cache-miss GET /posts/{id} обращается к PostgreSQL и кладёт результат в Redis."""
    post = make_post_orm(id=1)
    mock_db.get.return_value = post
    fake_redis, store = make_fake_redis()

    with patch("app.cache.get_redis", new=AsyncMock(return_value=fake_redis)):
        resp = await client.get("/posts/1")

    assert resp.status_code == 200
    data = resp.json()
    assert data["id"] == 1
    assert data["title"] == "Test Post"

    # БД была вызвана
    mock_db.get.assert_called_once()

    # Пост сохранён в Redis
    assert "post:1" in store
    cached = json.loads(store["post:1"])
    assert cached["id"] == 1


@pytest.mark.asyncio
async def test_get_post_cache_hit_skips_db(client, mock_db):
    """При cache-hit GET /posts/{id} НЕ обращается к PostgreSQL."""
    cached_post = {
        "id": 2,
        "title": "Cached Post",
        "content": "From Redis",
        "created_at": "2024-01-01T00:00:00+00:00",
        "updated_at": "2024-01-01T00:00:00+00:00",
    }
    fake_redis, store = make_fake_redis()
    store["post:2"] = json.dumps(cached_post)

    with patch("app.cache.get_redis", new=AsyncMock(return_value=fake_redis)):
        resp = await client.get("/posts/2")

    assert resp.status_code == 200
    assert resp.json()["title"] == "Cached Post"

    # БД не вызывалась
    mock_db.get.assert_not_called()


@pytest.mark.asyncio
async def test_cache_miss_then_hit_sequence(client, mock_db):
    """
    Полный цикл: первый GET → cache-miss (запрос в БД) →
    второй GET → cache-hit (БД не вызывается).
    """
    post = make_post_orm(id=3)
    mock_db.get.return_value = post
    fake_redis, store = make_fake_redis()

    with patch("app.cache.get_redis", new=AsyncMock(return_value=fake_redis)):
        # Первый запрос — cache miss
        resp1 = await client.get("/posts/3")
        assert resp1.status_code == 200
        assert mock_db.get.call_count == 1
        assert "post:3" in store

        # Второй запрос — cache hit
        mock_db.get.reset_mock()
        resp2 = await client.get("/posts/3")
        assert resp2.status_code == 200
        assert resp2.json()["id"] == 3
        mock_db.get.assert_not_called()


@pytest.mark.asyncio
async def test_update_post_invalidates_cache(client, mock_db):
    """PUT /posts/{id} удаляет ключ из Redis, следующий GET снова идёт в БД."""
    post = make_post_orm(id=4, title="Old Title")
    mock_db.get.return_value = post
    fake_redis, store = make_fake_redis()

    # Заполняем кеш вручную
    store["post:4"] = json.dumps({
        "id": 4,
        "title": "Old Title",
        "content": "Hello",
        "created_at": "2024-01-01T00:00:00+00:00",
        "updated_at": "2024-01-01T00:00:00+00:00",
    })

    with patch("app.cache.get_redis", new=AsyncMock(return_value=fake_redis)):
        # Обновляем пост
        resp = await client.put("/posts/4", json={"title": "New Title"})
        assert resp.status_code == 200

        # Кеш инвалидирован
        assert "post:4" not in store

        # Следующий GET снова идёт в БД
        mock_db.get.reset_mock()
        updated_post = make_post_orm(id=4, title="New Title")
        mock_db.get.return_value = updated_post

        resp2 = await client.get("/posts/4")
        assert resp2.status_code == 200
        mock_db.get.assert_called_once()

        # Новые данные закешированы
        assert "post:4" in store


@pytest.mark.asyncio
async def test_delete_post_invalidates_cache(client, mock_db):
    """DELETE /posts/{id} удаляет ключ из Redis."""
    post = make_post_orm(id=5)
    mock_db.get.return_value = post
    fake_redis, store = make_fake_redis()

    # Заполняем кеш вручную
    store["post:5"] = json.dumps({
        "id": 5,
        "title": "To Delete",
        "content": "...",
        "created_at": "2024-01-01T00:00:00+00:00",
        "updated_at": "2024-01-01T00:00:00+00:00",
    })

    with patch("app.cache.get_redis", new=AsyncMock(return_value=fake_redis)):
        resp = await client.delete("/posts/5")
        assert resp.status_code == 204

        # Кеш инвалидирован
        assert "post:5" not in store


@pytest.mark.asyncio
async def test_get_post_not_found_returns_404(client, mock_db):
    """GET /posts/{id} возвращает 404, если поста нет ни в кеше, ни в БД."""
    mock_db.get.return_value = None
    fake_redis, store = make_fake_redis()

    with patch("app.cache.get_redis", new=AsyncMock(return_value=fake_redis)):
        resp = await client.get("/posts/999")

    assert resp.status_code == 404
    assert resp.json()["detail"] == "Post not found"
