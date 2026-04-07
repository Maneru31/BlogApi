from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.database import get_db
from app.models import Post
from app.schemas import PostCreate, PostUpdate, PostResponse
from app import cache

router = APIRouter(prefix="/posts", tags=["posts"])


@router.post("/", response_model=PostResponse, status_code=status.HTTP_201_CREATED)
async def create_post(body: PostCreate, db: AsyncSession = Depends(get_db)):
    post = Post(**body.model_dump())
    db.add(post)
    await db.commit()
    await db.refresh(post)
    return post


@router.get("/{post_id}", response_model=PostResponse)
async def get_post(post_id: int, db: AsyncSession = Depends(get_db)):
    # 1. Проверяем кеш
    cached = await cache.get_cached_post(post_id)
    if cached:
        return cached

    # 2. Идём в БД
    post = await db.get(Post, post_id)
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")

    # 3. Кладём в кеш
    post_data = PostResponse.model_validate(post).model_dump()
    await cache.set_cached_post(post_id, post_data)

    return post


@router.put("/{post_id}", response_model=PostResponse)
async def update_post(
    post_id: int, body: PostUpdate, db: AsyncSession = Depends(get_db)
):
    post = await db.get(Post, post_id)
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")

    update_data = body.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(post, field, value)

    await db.commit()
    await db.refresh(post)

    # Инвалидируем кеш после обновления
    await cache.invalidate_post_cache(post_id)

    return post


@router.delete("/{post_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_post(post_id: int, db: AsyncSession = Depends(get_db)):
    post = await db.get(Post, post_id)
    if not post:
        raise HTTPException(status_code=404, detail="Post not found")

    await db.delete(post)
    await db.commit()

    # Инвалидируем кеш после удаления
    await cache.invalidate_post_cache(post_id)


@router.get("/", response_model=list[PostResponse])
async def list_posts(
    skip: int = 0, limit: int = 20, db: AsyncSession = Depends(get_db)
):
    result = await db.execute(
        select(Post).order_by(Post.created_at.desc()).offset(skip).limit(limit)
    )
    return result.scalars().all()
