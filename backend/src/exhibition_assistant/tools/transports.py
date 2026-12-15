"""Transports from two systems with two record shapes, as one safe result (design ④, ADR-0011).

The in-house fleet API returns flat records and can filter by venue; the carrier's API returns
nested records and cannot. Both are called with the signed-in user's own access token, and both
return restricted fields: declared and insured values, policy numbers, names and contacts of
drivers, couriers and agents. Each shape is read through a model that declares its safe fields
only, so nothing else is ever parsed. The venue of every record is checked in code: a record of
another venue is simply not found.

A transport ID can live in either system, so both are asked at once. If both have it, the
lookup fails rather than guessing which one is meant.
"""

import asyncio
from collections.abc import Collection
from dataclasses import dataclass
from http import HTTPStatus
from typing import Annotated, Final, Literal

import httpx2
import structlog
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from exhibition_assistant.http_client import bearer, read_limited
from exhibition_assistant.tools.records import (
    AmbiguousRecordError,
    CargoItem,
    InvalidRecordError,
    LookupUnavailableError,
    Range,
    Transport,
    TransportSystem,
)
from exhibition_assistant.tools.registry import ExhibitId, TransportId

logger = structlog.get_logger(__name__)

MAX_RESPONSE_BYTES: Final = 256 * 1024
MAX_CARGO_ITEMS: Final = 50

Text = Annotated[str, StringConstraints(min_length=1, max_length=300)]
Status = Annotated[str, StringConstraints(min_length=1, max_length=40)]
VenueCode = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]{1,16}$")]


class _Shape(BaseModel):
    """A source record, read for its declared fields only; everything else is never parsed."""

    model_config = ConfigDict(extra="ignore", frozen=True)


# ---- fleet API: flat, snake_case ----


class _FleetRecord(_Shape):
    transport_id: TransportId
    venue_id: VenueCode
    exhibit_ids: Annotated[list[ExhibitId], Field(max_length=MAX_CARGO_ITEMS)]
    origin: Text
    destination: Text
    departure_at: AwareDatetime
    arrival_at: AwareDatetime
    vehicle: Text
    climate_setpoint_c: float
    rh_setpoint_pct: float
    status: Status

    def transport(self) -> Transport:
        return Transport(
            id=self.transport_id,
            system="fleet",
            venue=self.venue_id,
            status=self.status.lower(),
            origin=self.origin,
            destination=self.destination,
            departure_at=self.departure_at,
            arrival_at=self.arrival_at,
            vehicle=self.vehicle,
            # A setpoint is a range of one value.
            temperature_c=Range(minimum=self.climate_setpoint_c, maximum=self.climate_setpoint_c),
            humidity_pct=Range(minimum=self.rh_setpoint_pct, maximum=self.rh_setpoint_pct),
            cargo=tuple(CargoItem(exhibit_id=exhibit_id) for exhibit_id in self.exhibit_ids),
        )


# ---- carrier API: nested, camelCase ----


class _Shipment(_Shape):
    ref: TransportId
    state: Status
    venue_code: VenueCode = Field(alias="venueCode")


class _Place(_Shape):
    site: Text
    city: Text | None = None
    country: Text | None = None

    def text(self) -> str:
        return ", ".join(part for part in (self.site, self.city, self.country) if part)


class _Route(_Shape):
    origin: _Place = Field(alias="from")
    destination: _Place = Field(alias="to")


class _Schedule(_Shape):
    pickup: AwareDatetime
    delivery: AwareDatetime


class _Band(_Shape):
    minimum: float = Field(alias="min")
    maximum: float = Field(alias="max")

    def range(self) -> Range:
        return Range(minimum=self.minimum, maximum=self.maximum)


class _Environment(_Shape):
    temperature: _Band = Field(alias="temperatureC")
    humidity: _Band = Field(alias="humidityPct")


class _Crate(_Shape):
    dimensions_cm: tuple[float, float, float] | None = Field(default=None, alias="dimensionsCm")
    weight_kg: float | None = Field(default=None, alias="weightKg")


class _Cargo(_Shape):
    exhibit_ref: ExhibitId = Field(alias="exhibitRef")
    crate: _Crate | None = None


class _CarrierRecord(_Shape):
    shipment: _Shipment
    route: _Route
    schedule: _Schedule
    environment: _Environment
    cargo: Annotated[list[_Cargo], Field(max_length=MAX_CARGO_ITEMS)]

    def transport(self) -> Transport:
        return Transport(
            id=self.shipment.ref,
            system="carrier",
            venue=self.shipment.venue_code,
            status=self.shipment.state.lower(),
            origin=self.route.origin.text(),
            destination=self.route.destination.text(),
            departure_at=self.schedule.pickup,
            arrival_at=self.schedule.delivery,
            vehicle=None,
            temperature_c=self.environment.temperature.range(),
            humidity_pct=self.environment.humidity.range(),
            cargo=tuple(
                CargoItem(
                    exhibit_id=item.exhibit_ref,
                    crate_dimensions_cm=item.crate.dimensions_cm if item.crate else None,
                    crate_weight_kg=item.crate.weight_kg if item.crate else None,
                )
                for item in self.cargo
            ),
        )


# ---- one lookup over both systems ----

Outcome = Literal["found", "not_found", "unavailable", "invalid"]


@dataclass(frozen=True, slots=True)
class _Answer:
    outcome: Outcome
    transport: Transport | None = None


@dataclass(frozen=True, slots=True)
class _Source:
    system: TransportSystem
    url: str  # with {id} for the transport ID
    shape: type[_FleetRecord | _CarrierRecord]
    # The fleet API can filter by venue itself; the carrier API cannot.
    filters_by_venue: bool


class TransportReader:
    def __init__(
        self,
        *,
        fleet_url: str,
        carrier_url: str,
        http: httpx2.AsyncClient,
        timeout: float = 5.0,
    ) -> None:
        self._sources = (
            _Source("fleet", f"{fleet_url}/transports/{{id}}", _FleetRecord, True),
            _Source("carrier", f"{carrier_url}/shipments/{{id}}", _CarrierRecord, False),
        )
        self._http = http
        self._timeout = timeout

    def endpoints(self, transport_id: str) -> dict[TransportSystem, str]:
        """Where each system keeps a transport; for diagnostics."""
        return {source.system: source.url.format(id=transport_id) for source in self._sources}

    async def get(
        self, transport_id: str, *, venues: Collection[str], token: str
    ) -> Transport | None:
        """The transport with this ID if it belongs to one of ``venues``, from either system."""
        if not venues:
            return None
        async with asyncio.TaskGroup() as group:
            tasks = [
                group.create_task(self._ask(source, transport_id, venues=venues, token=token))
                for source in self._sources
            ]
        answers = [task.result() for task in tasks]
        found = [answer.transport for answer in answers if answer.transport is not None]
        if len(found) > 1:
            logger.error("record_ambiguous", record_id=transport_id)
            raise AmbiguousRecordError(transport_id)
        if found:
            return found[0]
        if any(answer.outcome == "invalid" for answer in answers):
            raise InvalidRecordError(transport_id)
        if any(answer.outcome == "unavailable" for answer in answers):
            raise LookupUnavailableError(transport_id)
        return None

    async def _ask(
        self, source: _Source, transport_id: str, *, venues: Collection[str], token: str
    ) -> _Answer:
        body = await self._fetch(source, transport_id, venues=venues, token=token)
        if isinstance(body, _Answer):
            return body
        return _read(source, body, transport_id, venues)

    async def _fetch(
        self, source: _Source, transport_id: str, *, venues: Collection[str], token: str
    ) -> bytes | _Answer:
        params = {"venue": sorted(venues)} if source.filters_by_venue else None
        try:
            async with self._http.stream(
                "GET",
                source.url.format(id=transport_id),
                params=params,
                headers=bearer(token),
                timeout=self._timeout,
            ) as response:
                if response.status_code == HTTPStatus.NOT_FOUND:
                    return _Answer("not_found")
                if response.status_code != HTTPStatus.OK:
                    logger.warning(
                        "lookup_failed", system=source.system, status=response.status_code
                    )
                    return _Answer("unavailable")
                body, complete = await read_limited(response, MAX_RESPONSE_BYTES)
        except httpx2.HTTPError as error:
            logger.warning("lookup_failed", system=source.system, error_type=type(error).__name__)
            return _Answer("unavailable")
        if not complete:
            logger.error("record_invalid", system=source.system, reason="too_large")
            return _Answer("invalid")
        return body


def _read(source: _Source, body: bytes, transport_id: str, venues: Collection[str]) -> _Answer:
    try:
        transport = source.shape.model_validate_json(body).transport()
    except ValidationError as error:
        logger.error("record_invalid", system=source.system, errors=error.error_count())
        return _Answer("invalid")
    if transport.id != transport_id:
        logger.error("record_invalid", system=source.system, reason="other_id")
        return _Answer("invalid")
    if transport.venue not in venues:
        if source.filters_by_venue:
            logger.error("venue_filter_violation", system=source.system, record_id=transport.id)
        return _Answer("not_found")
    return _Answer("found", transport)
