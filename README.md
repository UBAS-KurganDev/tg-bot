# UBAS Telegram Bot

Бот принимает UUID поиска в личном чате через `/start <uuid>` или обычным
сообщением, сохраняет подписку в своей PostgreSQL
и проверяет статус через HTTP API UBAS. После завершения он отправляет до трёх
первых вариантов в порядке выдачи бэкенда и ссылку на `/?query_id=<uuid>`.
Если маршрутов нет или поиск завершился ошибкой, бот сообщает об этом.
Можно подписаться и на уже завершённый поиск.

Так выглядит строка уведомления.

```text
Екатеринбург - Москва - Анталья 13.456 ₽
```

## Запуск

1. Установите [uv](https://docs.astral.sh/uv/getting-started/installation/) и
   создайте бота в [BotFather](https://t.me/BotFather).
2. Создайте отдельную PostgreSQL-базу `ubas_bot` и роль с правами на создание
   таблиц в этой базе. Скопируйте `.env.example` в `.env` и заполните настройки.

| Переменная | Значение |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | Токен от BotFather |
| `UBAS_BOT_DATABASE_URL` | URL базы бота с драйвером `postgresql+asyncpg` |
| `UBAS_BACKEND_API_URL` | Базовый URL backend, включая `/api/v1` |
| `UBAS_SITE_URL` | Публичный адрес сайта, который открывается из Telegram |

```sh
uv sync --locked
uv run --locked --env-file .env ubas-tg-bot
```

Таблица подписок создаётся при первом запуске. Бот получает сообщения через
long polling. На один токен запускайте один экземпляр сервиса. Бот обращается к
`GET /queries/{uuid}` и `GET /queries/{uuid}/result` относительно базового URL API.
При временных ошибках запрос или доставка повторяются. Если процесс остановился
после отправки в Telegram, но до фиксации доставки в PostgreSQL, сообщение может
прийти повторно.

Во frontend задайте `VITE_TELEGRAM_BOT_USERNAME` с публичным именем бота и
перезапустите Vite или пересоберите сайт. Для production-сборки в GitHub Actions
задайте `UBAS_TELEGRAM_BOT_USERNAME` в переменных окружения `production`.
В окне «Получить уведомление в Telegram» ссылка открывает чат с UUID в
черновике сообщения. При первом входе нажмите «Старт» в Telegram, скопируйте
UUID на сайте и отправьте его вручную.

Русские названия городов взяты из справочника frontend ревизии
`704361f36f88514121d9c7ac5e7f7d56e262b41c` ([исходные данные](https://github.com/UBAS-KurganDev/frontend/blob/704361f36f88514121d9c7ac5e7f7d56e262b41c/src/data/cities.json)).
Для остальных городов бот запрашивает имя из API и использует код города,
если имя недоступно.

## Проверки

```sh
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
uv run --locked mypy
uv run --locked python -m unittest discover -s tests -v
```

Для интеграционных тестов задайте `UBAS_BOT_TEST_DATABASE_URL` с драйвером
`postgresql+asyncpg` и именем отдельной пустой базы, начинающимся с `ubas_test_`.
Тесты используют настоящий PostgreSQL и подменяют HTTP-ответы UBAS и Telegram.
