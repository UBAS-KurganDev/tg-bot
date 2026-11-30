import asyncio
import logging
from contextlib import suppress
from typing import Any
from uuid import UUID

import httpx
from pydantic import ValidationError
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine
from telegram import Message, Update
from telegram.error import InvalidToken
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    ExtBot,
    MessageHandler,
    filters,
)

from .backend import Backend, BackendResponseError, QueryMissing
from .notifications import Notifications
from .settings import Settings
from .subscriptions import Subscriptions

logger = logging.getLogger(__name__)
START_TEXT = (
    "Скопируйте UUID поиска на сайте UBAS и пришлите его сюда. "
    "Я сообщу, когда поиск завершится."
)
TEMPORARY_ERROR = (
    "Сейчас не удалось включить уведомление. Попробуйте отправить UUID ещё раз."
)

type BotApplication = Application[Any, Any, Any, Any, Any, Any]


def build_application(
        bot: ExtBot[None],
        client: httpx.AsyncClient,
        subscriptions: Subscriptions,
        site_url: str,
) -> BotApplication:
    backend = Backend(client)
    notifications = Notifications(backend, subscriptions, site_url)
    worker: asyncio.Task[None] | None = None

    async def subscribe(message: Message, value: str) -> None:
        value = value.strip()
        try:
            query_id = UUID(value)
            if str(query_id) != value.lower():
                raise ValueError
        except ValueError:
            await message.reply_text(
                "Пришлите UUID поиска целиком. Его можно скопировать на сайте UBAS."
            )
            return

        try:
            await backend.status(query_id)
            added = await subscriptions.add(message.chat_id, query_id)
        except QueryMissing:
            await message.reply_text(
                "Поиск с таким UUID не найден. Проверьте код на сайте UBAS."
            )
            return
        except (httpx.HTTPError, BackendResponseError, SQLAlchemyError) as error:
            logger.warning(
                "Could not register a subscription (%s)", type(error).__name__
            )
            await message.reply_text(TEMPORARY_ERROR)
            return

        if added:
            await message.reply_text(
                "Уведомление включено. Я сообщу, когда поиск завершится."
            )
        else:
            await message.reply_text("Вы уже подписывались на этот поиск.")

    async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.message
        if message is None:
            return
        if context.args:
            await subscribe(message, " ".join(context.args))
        else:
            await message.reply_text(START_TEXT)

    async def subscribe_from_message(
            update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        message = update.message
        if message is not None and message.text is not None:
            await subscribe(message, message.text)

    async def post_init(application: BotApplication) -> None:
        nonlocal worker
        await subscriptions.initialize()
        worker = asyncio.create_task(notifications.run(application.bot))

    async def post_stop(application: BotApplication) -> None:
        nonlocal worker
        if worker is not None:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
            worker = None

    async def post_shutdown(application: BotApplication) -> None:
        try:
            await post_stop(application)
        finally:
            await client.aclose()
            await subscriptions.engine.dispose()

    async def log_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        logger.warning("Telegram update failed (%s)", type(context.error).__name__)

    application = (
        Application.builder()
        .bot(bot)
        .post_init(post_init)
        .post_stop(post_stop)
        .post_shutdown(post_shutdown)
        .build()
    )
    application.add_handler(
        CommandHandler("start", start, filters=filters.ChatType.PRIVATE)
    )
    application.add_handler(
        MessageHandler(
            filters.UpdateType.MESSAGE
            & filters.ChatType.PRIVATE
            & filters.TEXT
            & ~filters.COMMAND,
            subscribe_from_message,
        )
    )
    application.add_error_handler(log_error)
    return application


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        settings = Settings()
    except ValidationError as error:
        raise SystemExit(str(error)) from None

    try:
        database_url = make_url(settings.ubas_bot_database_url.get_secret_value())
    except ArgumentError:
        raise SystemExit("Invalid UBAS_BOT_DATABASE_URL") from None
    if database_url.drivername != "postgresql+asyncpg":
        raise SystemExit("UBAS_BOT_DATABASE_URL must use postgresql+asyncpg")

    with asyncio.Runner() as runner:
        runner.get_loop()
        engine = create_async_engine(
            database_url, hide_parameters=True, pool_pre_ping=True
        )
        client = httpx.AsyncClient(
            base_url=str(settings.ubas_backend_api_url), timeout=8
        )
        try:
            bot: ExtBot[None] = ExtBot(settings.telegram_bot_token.get_secret_value())
            app = build_application(
                bot, client, Subscriptions(engine), str(settings.ubas_site_url)
            )
            app.run_polling(allowed_updates=[Update.MESSAGE], close_loop=False)
        except InvalidToken:
            raise SystemExit("Telegram rejected TELEGRAM_BOT_TOKEN") from None


if __name__ == "__main__":
    main()
