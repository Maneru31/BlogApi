from contextlib import asynccontextmanager
from fastapi import FastAPI
from app.database import engine, Base
from app.routers.posts import router as posts_router
from app.cache import close_redis


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: создаём таблицы
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    # Shutdown: закрываем Redis
    await close_redis()


app = FastAPI(
    title="Blog API",
    description="REST API для блога с Redis-кешированием",
    version="1.0.0",
    lifespan=lifespan,
)

app.include_router(posts_router)


@app.get("/health")
async def health():
    return {"status": "ok"}
