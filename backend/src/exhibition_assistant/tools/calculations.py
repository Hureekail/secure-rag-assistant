"""Calculations done in code, never by the model (design §2): climate fit, dates and weights.

The climate check compares the transport's temperature and humidity (a fleet setpoint is a range
of one value, a carrier gives a band) with each exhibit's limits from the collections database.
It reads those limits for exhibits in the user's venues even when the user may not use
get_exhibit, and returns the limits only, without the rest of the exhibit (ADR-0015). Dates
count calendar days in UTC. Weights add up the crates when every
item has one, otherwise the exhibits themselves, without packing.
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Literal

from exhibition_assistant.tools.records import Exhibit, Range, Record, Transport

Fit = Literal["within", "partly_outside", "outside"]

NOT_IN_YOUR_VENUES = "no exhibit record in your venues"
RECORDS_UNAVAILABLE = "exhibit records unavailable"


class LimitCheck(Record):
    fit: Fit
    exhibit: Range
    transport: Range
    above_maximum_by: float
    below_minimum_by: float


class ExhibitClimate(Record):
    exhibit_id: str
    temperature_c: LimitCheck | None = None
    humidity_pct: LimitCheck | None = None
    note: str | None = None


class Weight(Record):
    total_kg: float
    basis: Literal["crates", "exhibits"]
    complete: bool


class TransportChecks(Record):
    as_of: datetime
    days_until_departure: int
    hours_in_transit: float
    climate: tuple[ExhibitClimate, ...]
    weight: Weight | None


def limit_check(exhibit: Range, transport: Range) -> LimitCheck:
    """Whether the transport's range stays inside the exhibit's limits, and by how much not."""
    above = round(max(0.0, transport.maximum - exhibit.maximum), 2)
    below = round(max(0.0, exhibit.minimum - transport.minimum), 2)
    fit: Fit
    if not above and not below:
        fit = "within"
    elif transport.minimum > exhibit.maximum or transport.maximum < exhibit.minimum:
        fit = "outside"
    else:
        fit = "partly_outside"
    return LimitCheck(
        fit=fit,
        exhibit=exhibit,
        transport=transport,
        above_maximum_by=above,
        below_minimum_by=below,
    )


def climate_checks(
    transport: Transport, exhibits: Mapping[str, Exhibit], *, exhibits_available: bool = True
) -> tuple[ExhibitClimate, ...]:
    checks = []
    for item in transport.cargo:
        exhibit = exhibits.get(item.exhibit_id)
        if exhibit is None:
            note = NOT_IN_YOUR_VENUES if exhibits_available else RECORDS_UNAVAILABLE
            checks.append(ExhibitClimate(exhibit_id=item.exhibit_id, note=note))
            continue
        checks.append(
            ExhibitClimate(
                exhibit_id=exhibit.id,
                temperature_c=limit_check(exhibit.temperature_c, transport.temperature_c),
                humidity_pct=limit_check(exhibit.humidity_pct, transport.humidity_pct),
            )
        )
    return tuple(checks)


def days_until(moment: datetime, now: datetime) -> int:
    """Calendar days from ``now`` to ``moment`` in UTC; negative once the day has passed."""
    return (moment.astimezone(UTC).date() - now.astimezone(UTC).date()).days


def hours_between(start: datetime, end: datetime) -> float:
    return round((end - start).total_seconds() / 3600, 1)


def total_weight(transport: Transport, exhibits: Mapping[str, Exhibit]) -> Weight | None:
    if not transport.cargo:
        return None
    crates = [item.crate_weight_kg for item in transport.cargo]
    if all(weight is not None for weight in crates):
        return Weight(
            total_kg=round(sum(weight or 0.0 for weight in crates), 1),
            basis="crates",
            complete=True,
        )
    known = [exhibits[item.exhibit_id] for item in transport.cargo if item.exhibit_id in exhibits]
    return Weight(
        total_kg=round(sum(exhibit.weight_kg for exhibit in known), 1),
        basis="exhibits",
        complete=len(known) == len(transport.cargo),
    )


def transport_checks(
    transport: Transport,
    exhibits: Mapping[str, Exhibit],
    *,
    now: datetime,
    exhibits_available: bool = True,
) -> TransportChecks:
    return TransportChecks(
        as_of=now,
        days_until_departure=days_until(transport.departure_at, now),
        hours_in_transit=hours_between(transport.departure_at, transport.arrival_at),
        climate=climate_checks(transport, exhibits, exhibits_available=exhibits_available),
        weight=total_weight(transport, exhibits),
    )
