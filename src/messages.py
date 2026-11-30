import json
from decimal import Decimal
from importlib.resources import files
from typing import cast
from uuid import UUID

from httpx import URL

from .backend import Backend, SearchResult

CITY_NAMES = cast(
    "dict[str, str]",
    json.loads(
        files("ubas_tg_bot").joinpath("city_names.json").read_text(encoding="utf-8")
    ),
)


def _format_price(amount: Decimal) -> str:
    rubles, _, fraction = format(amount, ",f").partition(".")
    rubles = rubles.replace(",", ".")
    fraction = fraction.rstrip("0")
    return f"{rubles},{fraction.ljust(2, '0')}" if fraction else rubles


def result_link(site_url: str, query_id: UUID) -> str:
    return str(URL(site_url).copy_merge_params({"query_id": str(query_id)}))


async def completed_message(backend: Backend, result: SearchResult, link: str) -> str:
    heading = (
        "Поиск завершён."
        if result.complete
        else "Получены частичные результаты поиска."
    )
    if not result.routes:
        text = (
            "Маршруты по заданным параметрам не найдены."
            if result.complete
            else "Вариантов в частичной выдаче нет."
        )
        return f"{heading}\n{text}\n\nОткрыть поиск: {link}"

    routes = [item.route for item in result.routes[:3]]
    paths = [route.city_codes() for route in routes]
    names = {
        route.stopover.city_code: " ".join(route.stopover.name.split())
        for route in routes
        if route.stopover and route.stopover.name.strip()
    }
    codes = {code for path in paths for code in path}
    names.update({code: CITY_NAMES[code] for code in codes & CITY_NAMES.keys()})
    names.update(await backend.city_names(codes - names.keys()))

    lines = [heading, ""]
    for route, path in zip(routes, paths, strict=True):
        cities = " - ".join(names[code] for code in path)
        currency = (
            "₽" if route.total_cost.currency == "RUB" else route.total_cost.currency
        )
        price = f"{_format_price(route.total_cost.amount)} {currency}"
        if not route.full_cost_known:
            price += " (полная стоимость неизвестна)"
        lines.append(f"{cities} {price}")
    return "\n".join([*lines, "", f"Открыть результаты: {link}"])
