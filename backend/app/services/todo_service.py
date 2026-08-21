import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.todo import Todo
from app.schemas.todo import TodoCreate, TodoUpdate


async def create(
    db: AsyncSession,
    user_id: uuid.UUID,
    data: TodoCreate,
) -> Todo:
    todo = Todo(
        user_id=user_id,
        title=data.title,
        description=data.description,
        due_date=data.due_date,
        priority=data.priority,
    )
    db.add(todo)
    await db.commit()
    await db.refresh(todo)
    return todo


async def list_todos(
    db: AsyncSession,
    user_id: uuid.UUID,
    completed: bool | None = None,
    priority: str | None = None,
) -> list[Todo]:
    stmt = select(Todo).where(Todo.user_id == user_id)
    if completed is not None:
        stmt = stmt.where(Todo.is_completed == completed)
    if priority is not None:
        stmt = stmt.where(Todo.priority == priority)
    stmt = stmt.order_by(Todo.created_at.desc())
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get(
    db: AsyncSession,
    todo_id: uuid.UUID,
    user_id: uuid.UUID,
) -> Todo:
    result = await db.execute(
        select(Todo).where(Todo.id == todo_id, Todo.user_id == user_id)
    )
    todo = result.scalar_one_or_none()
    if todo is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Todo not found")
    return todo


async def update(
    db: AsyncSession,
    todo_id: uuid.UUID,
    user_id: uuid.UUID,
    data: TodoUpdate,
) -> Todo:
    todo = await get(db, todo_id, user_id)
    # Use model_fields_set so nullable fields (description, due_date) can be
    # explicitly cleared to None. Non-nullable fields (title, priority,
    # is_completed) are skipped when None to avoid DB NOT NULL violations.
    if data.title is not None:
        todo.title = data.title
    if "description" in data.model_fields_set:
        todo.description = data.description
    if "due_date" in data.model_fields_set:
        todo.due_date = data.due_date
    if data.priority is not None:
        todo.priority = data.priority
    if data.is_completed is not None:
        todo.is_completed = data.is_completed
    await db.commit()
    await db.refresh(todo)
    return todo


async def toggle_complete(
    db: AsyncSession,
    todo_id: uuid.UUID,
    user_id: uuid.UUID,
) -> Todo:
    todo = await get(db, todo_id, user_id)
    todo.is_completed = not todo.is_completed
    await db.commit()
    await db.refresh(todo)
    return todo


async def delete(
    db: AsyncSession,
    todo_id: uuid.UUID,
    user_id: uuid.UUID,
) -> None:
    todo = await get(db, todo_id, user_id)
    await db.delete(todo)
    await db.commit()
