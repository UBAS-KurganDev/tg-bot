import asyncio
import logging
from datetime import timedelta

import httpx
from sqlalchemy.exc import SQLAlchemyError
from telegram import Bot, LinkPreviewOptions
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

from .backend import (
    Backend,
    BackendResponseError,
    QueryMissing,
    ResultPending,
)
from .messages import completed_message, result_link
from .subscriptions import Delivery, Subscriptions

logger = logging.getLogger(__name__)
QUERY_CHECK_DELAY = 10
ERROR_RETRY_DELAY = 30


class Notifications:
    def __init__(
            self, backend: Backend, subscriptions: Subscriptions, site_url: str
    ) -> None:
        self.backend = backend
        self.subscriptions = subscriptions
        self.site_url = site_url

    async def run(self, bot: Bot) -> None:
        while True:
            try:
                await self.deliver_due(bot)
            except SQLAlchemyError as error:
                logger.warning(
                    "Could not read subscriptions (%s)", type(error).__name__
                )
            await asyncio.sleep(2)

    async def deliver_due(self, bot: Bot) -> None:
        deliveries = await self.subscriptions.claim_due()
        await asyncio.gather(*(self._deliver(bot, delivery) for delivery in deliveries))

    async def _deliver(self, bot: Bot, delivery: Delivery) -> None:
        retry_after: float | None = None
        try:
            # Bound HTTP work so the 90-second database lease cannot expire mid-send.
            async with asyncio.timeout(40):
                text = await self._notification_text(delivery)
                if text is None:
                    retry_after = QUERY_CHECK_DELAY
                else:
                    await bot.send_message(
                        chat_id=delivery.chat_id,
                        text=text,
                        link_preview_options=LinkPreviewOptions(is_disabled=True),
                    )
        except RetryAfter as error:
            wait = error.retry_after
            retry_after = max(
                1, wait.total_seconds() if isinstance(wait, timedelta) else wait
            )
        except (Forbidden, BadRequest) as error:
            logger.warning(
                "Telegram rejected a notification (%s)", type(error).__name__
            )
        except (
                httpx.HTTPError,
                BackendResponseError,
                TelegramError,
                TimeoutError,
        ) as error:
            retry_after = ERROR_RETRY_DELAY
            logger.warning("Notification will be retried (%s)", type(error).__name__)

        try:
            await self.subscriptions.settle(delivery, retry_after=retry_after)
        except SQLAlchemyError as error:
            logger.warning("Could not update a subscription (%s)", type(error).__name__)

    async def _notification_text(self, delivery: Delivery) -> str | None:
        query_id = delivery.query_id
        link = result_link(self.site_url, query_id)
        try:
            status = await self.backend.status(query_id)
            match status:
                case "queued" | "running":
                    return None
                case "failed":
                    return f"Поиск завершился ошибкой.\n\nОткрыть поиск: {link}"
                case "completed":
                    result = await self.backend.result(query_id)
        except QueryMissing:
            return f"Поиск больше недоступен.\n\nОткрыть поиск: {link}"
        except ResultPending:
            return None
        return await completed_message(self.backend, result, link)
