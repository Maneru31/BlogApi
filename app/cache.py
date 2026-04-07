import json
from redis.asyncio import Redis
from app.config import settings

_redis: Redis | None = None


async def get_redis() -> Redis:
    global _redis
    if _redis is None:
        _redis = Redis.from_url(settings.redis_url, decode_responses=True)
    return _redis


async def close_redis():
    global _redis
    if _redis:
        await _redis.aclose()
        _redis = None


def _post_key(post_id: int) -> str:
    return f"post:{post_id}"


async def get_cached_post(post_id: int) -> dict | None:
    redis = await get_redis()
    data = await redis.get(_post_key(post_id))
    return json.loads(data) if data else None


async def set_cached_post(post_id: int, post_data: dict) -> None:
    redis = await get_redis()
    await redis.setex(
        _post_key(post_id),
        settings.cache_ttl,
        json.dumps(post_data, default=str),
    )


async def invalidate_post_cache(post_id: int) -> None:
    redis = await get_redis()
    await redis.delete(_post_key(post_id))
