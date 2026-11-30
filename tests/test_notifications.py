import asyncio
import os
import unittest
from itertools import pairwise
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
from sqlalchemy import delete, func, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from telegram import Update
from telegram.ext import ExtBot
from telegram.request import HTTPXRequest

from ubas_tg_bot.app import build_application
from ubas_tg_bot.backend import Backend
from ubas_tg_bot.notifications import Notifications
from ubas_tg_bot.subscriptions import Subscription, Subscriptions

TEST_DATABASE_URL = os.getenv("UBAS_BOT_TEST_DATABASE_URL")
USER_ID = 5_000_000_001
SITE_URL = "https://ubas.example/?ref=telegram"
BOT_USER = {
    "id": 123,
    "first_name": "UBAS",
    "is_bot": True,
    "username": "ubas_test_bot",
}


def route(codes: tuple[str, ...], amount: str, *, full_cost_known: bool = True) -> dict:
    tickets = [
        {
            "segments": [
                {"origin": {"city_code": origin}, "destination": {"city_code": dest}}
            ]
        }
        for origin, dest in pairwise(codes)
    ]
    return {
        "route": {
            "tickets": tickets,
            "total_cost": {"amount": amount, "currency": "RUB"},
            "full_cost_known": full_cost_known,
        }
    }


class TelegramAPI:
    def __init__(self) -> None:
        self.messages: list[tuple[int, str]] = []
        self.reply_code: int | None = None

    def respond(self, request: httpx.Request) -> httpx.Response:
        match request.url.path.rsplit("/", 1)[-1]:
            case "getMe":
                payload = BOT_USER
            case "sendMessage":
                if self.reply_code is not None:
                    return httpx.Response(
                        self.reply_code,
                        json={"ok": False, "description": "Test Telegram error"},
                    )
                params = parse_qs(request.content.decode())
                chat_id, text = int(params["chat_id"][0]), params["text"][0]
                self.messages.append((chat_id, text))
                payload = {
                    "message_id": len(self.messages),
                    "date": 1_800_000_000,
                    "chat": {"id": chat_id, "type": "private"},
                    "text": text,
                }
            case _:
                raise AssertionError(f"Unexpected Telegram request: {request.url.path}")
        return httpx.Response(200, json={"ok": True, "result": payload})

    def bot(self) -> ExtBot:
        return ExtBot(
            "123:test-token",
            request=HTTPXRequest(
                httpx_kwargs={"transport": httpx.MockTransport(self.respond)}
            ),
        )


@unittest.skipUnless(
    TEST_DATABASE_URL, "Set UBAS_BOT_TEST_DATABASE_URL for PostgreSQL tests"
)
class NotificationFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        database_url = make_url(TEST_DATABASE_URL)
        if database_url.drivername != "postgresql+asyncpg":
            self.fail("UBAS_BOT_TEST_DATABASE_URL must use postgresql+asyncpg")
        if not (database_url.database or "").startswith("ubas_test_"):
            self.fail("Use a dedicated PostgreSQL database named ubas_test_*")
        self.engine = create_async_engine(database_url, hide_parameters=True)
        self.addAsyncCleanup(self.engine.dispose)
        self.subscriptions = Subscriptions(self.engine)
        await self.subscriptions.initialize()
        self.query_id = uuid4()
        self.status = "queued"
        self.status_code = 200
        self.routes = [
            route(("SVX", "MOW", "AYT"), "13456.00"),
            route(("SVX", "AYT"), "15000.25"),
            route(("SVX", "IST", "AYT"), "16789", full_cost_known=False),
            route(("SVX", "TYO", "AYT"), "99999"),
        ]
        self.requests: list[str] = []
        self.client = httpx.AsyncClient(
            base_url="http://backend.example/api/v1/",
            transport=httpx.MockTransport(self.respond),
        )
        self.addAsyncCleanup(self.client.aclose)
        self.telegram = TelegramAPI()
        self.bot = self.telegram.bot()
        self.app = build_application(
            self.bot, self.client, self.subscriptions, SITE_URL
        )
        await self.app.initialize()
        self.addAsyncCleanup(self.app.shutdown)

    async def asyncTearDown(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(
                delete(Subscription).where(Subscription.query_id == self.query_id)
            )

    def respond(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(path)
        if path == f"/api/v1/queries/{self.query_id}":
            return httpx.Response(
                self.status_code,
                json={"query_id": str(self.query_id), "status": self.status},
            )
        if path == f"/api/v1/queries/{self.query_id}/result":
            return httpx.Response(
                200,
                json={
                    "query_id": str(self.query_id),
                    "result": {
                        "schema_version": 2,
                        "complete": True,
                        "routes": self.routes,
                        "warnings": ["synthetic_demo_data"],
                    },
                },
            )
        return httpx.Response(404)

    async def message(self, text: str, *, chat_type: str = "private") -> None:
        message = {
            "message_id": 1,
            "date": 1_800_000_000,
            "from": {"id": USER_ID, "is_bot": False, "first_name": "Test"},
            "chat": {"id": USER_ID, "type": chat_type},
            "text": text,
        }
        if text == "/start" or text.startswith("/start "):
            message["entities"] = [{"type": "bot_command", "offset": 0, "length": 6}]
        await self.app.process_update(
            Update.de_json({"update_id": 1, "message": message}, self.bot)
        )

    async def make_due(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(
                update(Subscription)
                .where(Subscription.query_id == self.query_id)
                .values(next_check_at=func.now())
            )

    async def deliver(self) -> None:
        # A fresh repository reads subscriptions persisted by the Telegram handler.
        notifications = Notifications(
            Backend(self.client), Subscriptions(self.engine), SITE_URL
        )
        await notifications.deliver_due(self.bot)

    async def test_subscribes_then_delivers_top_three_once(self) -> None:
        await self.message(f" {str(self.query_id).upper()} ")
        await self.message(str(self.query_id))
        await self.deliver()
        self.assertEqual(len(self.telegram.messages), 2)
        self.assertIn("Уведомление включено", self.telegram.messages[0][1])
        self.assertIn("уже подписывались", self.telegram.messages[1][1])
        self.assertFalse(any(path.endswith("/result") for path in self.requests))

        self.status = "completed"
        await self.make_due()
        await asyncio.gather(self.deliver(), self.deliver())
        await self.deliver()
        self.assertEqual(len(self.telegram.messages), 3)
        chat_id, text = self.telegram.messages[-1]
        self.assertEqual(chat_id, USER_ID)
        self.assertTrue(text.startswith("Поиск завершён.\n\n"))
        self.assertEqual(
            text.split("\n\n")[1].splitlines(),
            [
                "Екатеринбург - Москва - Анталья 13.456 ₽",
                "Екатеринбург - Анталья 15.000,25 ₽",
                "Екатеринбург - Стамбул - Анталья 16.789 ₽ "
                "(полная стоимость неизвестна)",
            ],
        )
        self.assertNotIn("Токио", text)
        self.assertTrue(text.endswith(f"?ref=telegram&query_id={self.query_id}"))

    async def test_subscribes_from_start_payload(self) -> None:
        self.status = "completed"
        await self.message(f"/start {self.query_id}")
        self.assertIn("Уведомление включено", self.telegram.messages[0][1])
        await self.deliver()
        self.assertIn("Поиск завершён", self.telegram.messages[1][1])

        await self.message(str(self.query_id))
        self.assertIn("уже подписывались", self.telegram.messages[2][1])
        await self.deliver()
        self.assertEqual(len(self.telegram.messages), 3)

    async def test_rejects_unknown_ids_and_only_accepts_private_chat(self) -> None:
        await self.message(str(self.query_id), chat_type="group")
        await self.message("/start")
        await self.message(f"/start {self.query_id} extra")
        await self.message("bad UUID")
        await self.message(str(uuid4()))
        self.assertEqual(len(self.telegram.messages), 4)
        self.assertIn("Скопируйте UUID", self.telegram.messages[0][1])
        self.assertIn("UUID поиска целиком", self.telegram.messages[1][1])
        self.assertIn("UUID поиска целиком", self.telegram.messages[2][1])
        self.assertIn("не найден", self.telegram.messages[3][1])
        self.assertEqual(await self.subscriptions.claim_due(), [])

    async def test_retries_backend_and_telegram_errors_for_already_completed_search(
            self,
    ) -> None:
        self.status = "completed"
        self.routes = []
        await self.message(str(self.query_id))
        self.status_code = 503
        await self.deliver()
        self.assertEqual(len(self.telegram.messages), 1)
        self.assertEqual(await self.subscriptions.claim_due(), [])
        self.status_code = 200
        self.telegram.reply_code = 502
        await self.make_due()
        await self.deliver()
        self.assertEqual(len(self.telegram.messages), 1)
        self.telegram.reply_code = None
        await self.make_due()
        await self.deliver()
        self.assertIn(
            "Маршруты по заданным параметрам не найдены", self.telegram.messages[1][1]
        )

    async def test_notifies_about_failure(self) -> None:
        await self.message(str(self.query_id))
        self.status = "failed"
        await self.deliver()
        self.assertIn("Поиск завершился ошибкой", self.telegram.messages[1][1])
        self.assertFalse(any(path.endswith("/result") for path in self.requests))

    async def test_stale_delivery_cannot_settle_a_reclaimed_subscription(self) -> None:
        await self.subscriptions.add(USER_ID, self.query_id)
        (first,) = await self.subscriptions.claim_due()
        await self.make_due()
        (second,) = await self.subscriptions.claim_due()
        self.assertNotEqual(first.token, second.token)
        await self.subscriptions.settle(first)
        await self.subscriptions.settle(second, retry_after=0)
        (third,) = await self.subscriptions.claim_due()
        self.assertEqual(third.query_id, self.query_id)
