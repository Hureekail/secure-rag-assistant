import json
import logging
import sys
from unittest.mock import ANY

import pytest

from exhibition_assistant.observability.logging import (
    QUIET_LIBRARY_LOGGERS,
    UVICORN_LOGGERS,
    configure_logging,
)


@pytest.mark.parametrize("level", ["DEBUG", "INFO"])
def test_library_info_lines_stay_out_of_the_logs(level: str) -> None:
    configure_logging(level)

    for name in QUIET_LIBRARY_LOGGERS:
        assert not logging.getLogger(name).isEnabledFor(logging.INFO)


def test_quieting_never_lowers_a_stricter_level() -> None:
    configure_logging("ERROR")

    for name in QUIET_LIBRARY_LOGGERS:
        assert not logging.getLogger(name).isEnabledFor(logging.WARNING)


def _format(record: logging.LogRecord) -> str:
    (handler,) = logging.getLogger().handlers
    return handler.format(record)


def test_library_records_are_written_as_json() -> None:
    configure_logging("INFO")
    record = logging.LogRecord(
        "some.library", logging.WARNING, __file__, 1, "disk %s is full", ("sda",), None
    )

    assert json.loads(_format(record)) == {
        "event": "disk sda is full",
        "level": "warning",
        "logger": "some.library",
        "timestamp": ANY,
    }


def test_a_library_exception_is_written_as_json() -> None:
    configure_logging("INFO")
    try:
        message = "boom"
        raise RuntimeError(message)
    except RuntimeError:
        record = logging.LogRecord(
            "some.library", logging.ERROR, __file__, 1, "failed", (), sys.exc_info()
        )

    written = json.loads(_format(record))

    assert written["event"] == "failed"
    assert written["exception"][0]["exc_type"] == "RuntimeError"


def test_uvicorn_records_go_through_the_json_handler() -> None:
    for name in UVICORN_LOGGERS:
        logging.getLogger(name).addHandler(logging.StreamHandler())
        logging.getLogger(name).propagate = False

    configure_logging("INFO")

    for name in UVICORN_LOGGERS:
        assert logging.getLogger(name).handlers == []
        assert logging.getLogger(name).propagate
