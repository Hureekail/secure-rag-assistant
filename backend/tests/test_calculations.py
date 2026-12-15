from datetime import UTC, datetime, timedelta

import pytest

from exhibition_assistant.tools.calculations import (
    NOT_IN_YOUR_VENUES,
    RECORDS_UNAVAILABLE,
    climate_checks,
    days_until,
    hours_between,
    limit_check,
    total_weight,
    transport_checks,
)
from exhibition_assistant.tools.records import CargoItem, Range
from tests.lookups import NOW, exhibit, transport


def band(minimum: float, maximum: float) -> Range:
    return Range(minimum=minimum, maximum=maximum)


@pytest.mark.parametrize(
    ("exhibit_range", "transport_range", "fit", "above", "below"),
    [
        ((18, 22), (20, 20), "within", 0, 0),
        ((18, 22), (18, 22), "within", 0, 0),  # the limits themselves are allowed
        ((16, 20), (18, 21), "partly_outside", 1, 0),  # TR-101 with EX-7
        ((45, 55), (40, 50), "partly_outside", 0, 5),
        ((18, 20), (16, 22), "partly_outside", 2, 2),
        ((16, 22), (24, 24), "outside", 2, 0),  # TR-3 with EX-9
        ((45, 55), (40, 42), "outside", 0, 5),
        ((18.5, 21.5), (21.6, 21.6), "outside", 0.1, 0),
    ],
)
def test_limit_check(
    exhibit_range: tuple[float, float],
    transport_range: tuple[float, float],
    fit: str,
    above: float,
    below: float,
) -> None:
    check = limit_check(band(*exhibit_range), band(*transport_range))
    assert (check.fit, check.above_maximum_by, check.below_minimum_by) == (fit, above, below)


def test_a_range_cannot_be_upside_down() -> None:
    with pytest.raises(ValueError, match="minimum above maximum"):
        band(22, 18)


def test_climate_is_checked_for_every_exhibit_in_the_cargo() -> None:
    trip = transport("TR-1", cargo=["EX-1", "EX-3"], temperature=(20, 20), humidity=(50, 50))
    exhibits = {
        "EX-1": exhibit("EX-1", temperature=(18, 22), humidity=(45, 55)),
        "EX-3": exhibit("EX-3", temperature=(15, 25), humidity=(35, 48)),
    }

    first, second = climate_checks(trip, exhibits)

    assert first.exhibit_id == "EX-1"
    assert first.temperature_c is not None
    assert first.temperature_c.fit == "within"
    assert first.humidity_pct is not None
    assert first.humidity_pct.fit == "within"
    assert second.humidity_pct is not None
    assert (second.humidity_pct.fit, second.humidity_pct.above_maximum_by) == ("outside", 2)


def test_only_the_limits_of_an_exhibit_are_returned() -> None:
    # The transport tool reads limits even for users without get_exhibit (ADR-0015).
    trip = transport("TR-1", cargo=["EX-1"])
    (check,) = climate_checks(trip, {"EX-1": exhibit("EX-1", title="Seascape at Dawn")})
    assert "Seascape" not in check.model_dump_json()


def test_an_exhibit_without_a_record_gets_a_note_instead_of_a_check() -> None:
    trip = transport("TR-1", cargo=["EX-1"])
    (missing,) = climate_checks(trip, {})
    assert (missing.temperature_c, missing.humidity_pct, missing.note) == (
        None,
        None,
        NOT_IN_YOUR_VENUES,
    )
    (unavailable,) = climate_checks(trip, {}, exhibits_available=False)
    assert unavailable.note == RECORDS_UNAVAILABLE


@pytest.mark.parametrize(
    ("moment", "days"),
    [
        (NOW, 0),
        (NOW.replace(hour=23, minute=59), 0),
        (NOW.replace(hour=0, minute=1) + timedelta(days=1), 1),
        (NOW + timedelta(days=31), 31),
        (NOW - timedelta(days=4), -4),
        # Calendar days in UTC, whatever the offset of the record.
        (datetime.fromisoformat("2026-12-13T00:30:00+02:00"), 0),
    ],
)
def test_days_until_counts_calendar_days_in_utc(moment: datetime, days: int) -> None:
    assert days_until(moment, NOW) == days


def test_hours_between() -> None:
    start = datetime(2026, 12, 8, 6, 0, tzinfo=UTC)
    assert hours_between(start, start + timedelta(hours=32)) == 32
    assert hours_between(start, start + timedelta(minutes=150)) == 2.5


def test_the_weight_of_crates_is_used_when_every_item_has_one() -> None:
    trip = transport(
        "TR-102",
        cargo=[
            CargoItem(exhibit_id="EX-8", crate_weight_kg=38),
            CargoItem(exhibit_id="EX-10", crate_weight_kg=9),
        ],
    )
    weight = total_weight(trip, {"EX-8": exhibit("EX-8", weight_kg=24)})
    assert weight is not None
    assert (weight.total_kg, weight.basis, weight.complete) == (47, "crates", True)


def test_without_crates_the_exhibits_are_weighed() -> None:
    trip = transport("TR-1", cargo=["EX-1", "EX-3"])
    exhibits = {"EX-1": exhibit("EX-1", weight_kg=18.5), "EX-3": exhibit("EX-3", weight_kg=42)}
    weight = total_weight(trip, exhibits)
    assert weight is not None
    assert (weight.total_kg, weight.basis, weight.complete) == (60.5, "exhibits", True)


def test_a_weight_that_misses_an_exhibit_says_so() -> None:
    trip = transport("TR-1", cargo=["EX-1", "EX-3"])
    weight = total_weight(trip, {"EX-1": exhibit("EX-1", weight_kg=18.5)})
    assert weight is not None
    assert (weight.total_kg, weight.complete) == (18.5, False)


def test_an_empty_cargo_has_no_weight() -> None:
    assert total_weight(transport("TR-9", cargo=[]), {}) is None


def test_transport_checks_put_it_together() -> None:
    trip = transport("TR-4", departure_at=NOW + timedelta(days=31), hours=26.5)
    checks = transport_checks(trip, {"EX-1": exhibit("EX-1")}, now=NOW)
    assert checks.as_of == NOW
    assert checks.days_until_departure == 31
    assert checks.hours_in_transit == 26.5
    assert [item.exhibit_id for item in checks.climate] == ["EX-1"]
    assert checks.weight is not None
