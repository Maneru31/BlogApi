from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env")

    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/blog"
    redis_url: str = "redis://localhost:6379"
    cache_ttl: int = 300  # seconds


settings = Settings()
