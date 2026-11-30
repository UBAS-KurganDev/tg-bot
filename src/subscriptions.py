from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, DateTime, Index, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Subscription(Base):
    __tablename__ = "telegram_subscriptions"

    chat_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )
    query_id: Mapped[UUID] = mapped_column(primary_key=True)
    next_check_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    lease_token: Mapped[UUID | None]

    __table_args__ = (
        Index(
            "ix_telegram_subscriptions_due",
            next_check_at,
            postgresql_where=next_check_at.is_not(None),
        ),
    )


@dataclass(frozen=True, slots=True)
class Delivery:
    chat_id: int
    query_id: UUID
    token: UUID


class Subscriptions:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def initialize(self) -> None:
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def add(self, chat_id: int, query_id: UUID) -> bool:
        statement = (
            insert(Subscription)
            .values(chat_id=chat_id, query_id=query_id)
            .on_conflict_do_nothing(
                index_elements=[Subscription.chat_id, Subscription.query_id]
            )
            .returning(Subscription.query_id)
        )
        async with self.sessions.begin() as session:
            return await session.scalar(statement) is not None

    async def claim_due(self, *, limit: int = 8) -> list[Delivery]:
        statement = (
            select(Subscription)
            .where(Subscription.next_check_at <= func.now())
            .order_by(Subscription.next_check_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        async with self.sessions.begin() as session:
            due = (await session.scalars(statement)).all()
            if not due:
                return []
            token = uuid4()
            lease_until = await session.scalar(
                select(func.now() + timedelta(seconds=90))
            )
            for subscription in due:
                subscription.next_check_at = lease_until
                subscription.lease_token = token
            return [Delivery(item.chat_id, item.query_id, token) for item in due]

    async def settle(
            self, delivery: Delivery, *, retry_after: float | None = None
    ) -> None:
        statement = (
            update(Subscription)
            .where(
                Subscription.query_id == delivery.query_id,
                Subscription.chat_id == delivery.chat_id,
                Subscription.lease_token == delivery.token,
            )
            .values(
                lease_token=None,
                next_check_at=None
                if retry_after is None
                else func.now() + timedelta(seconds=retry_after),
            )
        )
        async with self.sessions.begin() as session:
            await session.execute(statement)
