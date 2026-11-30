import asyncio
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

import httpx
from pydantic import BaseModel, Field, ValidationError

type CityCode = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
type QueryStatus = Literal["queued", "running", "completed", "failed"]


class QueryMissing(Exception):
    """The UUID does not exist in UBAS."""


class ResultPending(Exception):
    """The result endpoint has not published the result yet."""


class BackendResponseError(Exception):
    """The backend returned a response outside its contract."""


class Query(BaseModel):
    query_id: UUID
    status: QueryStatus


class Airport(BaseModel):
    city_code: CityCode


class Segment(BaseModel):
    origin: Airport
    destination: Airport


class Ticket(BaseModel):
    segments: tuple[Segment, ...] = Field(min_length=1)


class Money(BaseModel):
    amount: Decimal = Field(ge=0, allow_inf_nan=False)
    currency: str = Field(default="RUB", pattern=r"^[A-Z]{3}$")


class City(BaseModel):
    city_code: CityCode
    name: str = Field(min_length=1)


class Route(BaseModel):
    tickets: tuple[Ticket, ...] = Field(min_length=1)
    total_cost: Money
    full_cost_known: bool = True
    stopover: City | None = None

    def city_codes(self) -> tuple[str, ...]:
        segments = [segment for ticket in self.tickets for segment in ticket.segments]
        return (
            segments[0].origin.city_code,
            *(segment.destination.city_code for segment in segments),
        )


class RankedRoute(BaseModel):
    route: Route


class SearchResult(BaseModel):
    schema_version: Literal[1, 2] = 1
    complete: bool
    routes: tuple[RankedRoute, ...]


class QueryResult(BaseModel):
    query_id: UUID
    result: SearchResult


class Backend:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    async def status(self, query_id: UUID) -> QueryStatus:
        response = await self.client.get(f"queries/{query_id}")
        if response.status_code == 404:
            raise QueryMissing
        query = self._parse(response, Query)
        if query.query_id != query_id:
            raise BackendResponseError("Query UUID does not match response")
        return query.status

    async def result(self, query_id: UUID) -> SearchResult:
        response = await self.client.get(f"queries/{query_id}/result")
        if response.status_code == 404:
            raise QueryMissing
        if response.status_code == 202:
            raise ResultPending
        query = self._parse(response, QueryResult)
        if query.query_id != query_id:
            raise BackendResponseError("Query UUID does not match response")
        return query.result

    async def city_names(self, codes: set[str]) -> dict[str, str]:
        async def resolve(code: str) -> str:
            try:
                city = self._parse(await self.client.get(f"cities/{code}"), City)
            except httpx.HTTPError, BackendResponseError:
                return code
            if city.city_code != code:
                return code
            return " ".join(city.name.split()) or code

        ordered_codes = sorted(codes)
        names = await asyncio.gather(*(resolve(code) for code in ordered_codes))
        return dict(zip(ordered_codes, names, strict=True))

    @staticmethod
    def _parse[Model: BaseModel](response: httpx.Response, model: type[Model]) -> Model:
        response.raise_for_status()
        try:
            return model.model_validate_json(response.content)
        except ValidationError as error:
            raise BackendResponseError("Invalid UBAS response") from error
