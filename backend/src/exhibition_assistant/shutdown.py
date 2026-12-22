"""Tell the app about a stop signal before the web server acts on it.

On SIGTERM uvicorn first waits for open requests, and only then runs the app's own shutdown. A
question in progress would keep it waiting, so the app hears of the signal first.
"""

import signal
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import FrameType
from typing import Final

STOP_SIGNALS: Final = (signal.SIGTERM, signal.SIGINT)


@contextmanager
def on_stop_signal(notify: Callable[[], None]) -> Iterator[None]:
    """Call ``notify`` on the first stop signal, then hand it to the handler set before."""
    if threading.current_thread() is not threading.main_thread():
        yield  # signals reach the main thread only
        return
    earlier = {number: signal.getsignal(number) for number in STOP_SIGNALS}

    def handle(number: int, _frame: FrameType | None) -> None:
        notify()
        signal.signal(number, earlier[signal.Signals(number)])
        signal.raise_signal(number)

    for number in STOP_SIGNALS:
        signal.signal(number, handle)
    try:
        yield
    finally:
        for number, handler in earlier.items():
            if signal.getsignal(number) is handle:
                signal.signal(number, handler)
