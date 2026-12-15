"""What the lookups return: safe fields only, one shape per kind of record.

Each source is read through a model that declares its safe fields only (see ``exhibits`` and
``transports``), and the results below are built from those. A field that is not declared can
never reach the model, whatever a source sends.
"""

from datetime import datetime
from typing import ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

TransportSystem = Literal["fleet", "carrier"]
RecordSystem = Literal["collections", "fleet", "carrier"]
FailureOutcome = Literal["unavailable", "invalid_record", "ambiguous"]


class Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Range(Record):
    minimum: float
    maximum: float

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.minimum > self.maximum:
            msg = "minimum above maximum"
            raise ValueError(msg)
        return self


class Exhibit(Record):
    id: str
    venue: str
    venue_name: str
    title: str
    artist: str
    object_type: str
    materials: str
    year_created: int | None
    height_cm: float
    width_cm: float
    depth_cm: float
    weight_kg: float
    temperature_c: Range
    humidity_pct: Range
    max_lux: int
    handling_notes: str
    updated_at: datetime


class CargoItem(Record):
    exhibit_id: str
    crate_dimensions_cm: tuple[float, float, float] | None = None
    crate_weight_kg: float | None = None


class Transport(Record):
    id: str
    system: TransportSystem
    venue: str
    status: str
    origin: str
    destination: str
    departure_at: datetime
    arrival_at: datetime
    vehicle: str | None
    temperature_c: Range
    humidity_pct: Range
    cargo: tuple[CargoItem, ...]

    @model_validator(mode="after")
    def _arrives_after_departure(self) -> Self:
        if self.arrival_at < self.departure_at:
            msg = "arrival before departure"
            raise ValueError(msg)
        return self


class LookupFailedError(Exception):
    """A lookup gave no answer. Only the outcome reaches the model, never the details."""

    outcome: ClassVar[FailureOutcome] = "unavailable"


class LookupUnavailableError(LookupFailedError):
    """The system did not answer, answered with an error, or refused the call."""


class InvalidRecordError(LookupFailedError):
    """The system answered with a record that does not have the expected shape."""

    outcome: ClassVar[FailureOutcome] = "invalid_record"


class AmbiguousRecordError(LookupFailedError):
    """More than one system has a record with this ID."""

    outcome: ClassVar[FailureOutcome] = "ambiguous"
