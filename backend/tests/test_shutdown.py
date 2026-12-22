"""The app hears of a stop signal before the web server's own handler runs."""

import signal
import threading
from collections.abc import Iterator

import pytest

from exhibition_assistant.shutdown import STOP_SIGNALS, on_stop_signal


@pytest.fixture
def heard() -> Iterator[list[str]]:
    """Records the calls; stands in for uvicorn's handlers and restores the earlier ones."""
    calls: list[str] = []
    earlier = {
        number: signal.signal(number, lambda *_: calls.append("server")) for number in STOP_SIGNALS
    }
    yield calls
    for number, handler in earlier.items():
        signal.signal(number, handler)


@pytest.mark.parametrize("number", STOP_SIGNALS)
def test_the_app_hears_of_the_signal_first_and_once(
    heard: list[str], number: signal.Signals
) -> None:
    with on_stop_signal(lambda: heard.append("app")):
        signal.raise_signal(number)
        assert heard == ["app", "server"]
        signal.raise_signal(number)

    assert heard == ["app", "server", "server"]


def test_the_earlier_handlers_are_put_back(heard: list[str]) -> None:
    with on_stop_signal(lambda: heard.append("app")):
        pass

    signal.raise_signal(signal.SIGTERM)

    assert heard == ["server"]


def test_outside_the_main_thread_nothing_is_changed() -> None:
    handlers = [signal.getsignal(number) for number in STOP_SIGNALS]
    inside: list[object] = []

    def run() -> None:
        with on_stop_signal(lambda: None):
            inside.extend(signal.getsignal(number) for number in STOP_SIGNALS)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()

    assert inside == handlers
