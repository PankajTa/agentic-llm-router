from __future__ import annotations

from typing import Protocol

from pydantic import ValidationError
from sqlalchemy import JSON, String, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from agentic_llm_router.errors import InfrastructureError
from agentic_llm_router.models import ModelDefinition


class ModelRegistry(Protocol):
    async def list_models(self) -> list[ModelDefinition]: ...

    async def upsert(self, model: ModelDefinition) -> None: ...


class InMemoryModelRegistry:
    def __init__(self, models: list[ModelDefinition] | None = None) -> None:
        self._models = {model.model_id: model for model in models or []}

    async def list_models(self) -> list[ModelDefinition]:
        return list(self._models.values())

    async def upsert(self, model: ModelDefinition) -> None:
        self._models[model.model_id] = model


class _Base(DeclarativeBase):
    pass


class _ModelRow(_Base):
    __tablename__ = "model_registry"

    model_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    definition: Mapped[dict] = mapped_column(JSON, nullable=False)


class PostgresModelRegistry:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def initialize(self) -> None:
        try:
            async with self._engine.begin() as connection:
                await connection.run_sync(_Base.metadata.create_all)
        except SQLAlchemyError as exc:
            raise InfrastructureError(
                "Could not initialize the PostgreSQL model registry"
            ) from exc

    async def list_models(self) -> list[ModelDefinition]:
        try:
            async with self._sessions() as session:
                rows = (await session.scalars(select(_ModelRow))).all()
            return [ModelDefinition.model_validate(row.definition) for row in rows]
        except (SQLAlchemyError, ValidationError) as exc:
            raise InfrastructureError(
                "Could not load valid models from the PostgreSQL registry"
            ) from exc

    async def upsert(self, model: ModelDefinition) -> None:
        try:
            async with self._sessions() as session:
                row = await session.get(_ModelRow, model.model_id)
                if row is None:
                    session.add(
                        _ModelRow(
                            model_id=model.model_id,
                            definition=model.model_dump(mode="json"),
                        )
                    )
                else:
                    row.definition = model.model_dump(mode="json")
                await session.commit()
        except SQLAlchemyError as exc:
            raise InfrastructureError(
                "Could not save the model in the PostgreSQL registry"
            ) from exc

    async def close(self) -> None:
        await self._engine.dispose()
