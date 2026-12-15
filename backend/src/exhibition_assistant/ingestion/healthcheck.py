"""Container health check of the ingestion worker.

``python -m exhibition_assistant.ingestion.healthcheck`` exits 0 while the worker's heartbeat
file is younger than five minutes. The worker touches the file after every document and every
30 seconds while it waits, so an old file means a stuck worker. Only the settings are imported,
not the models, so the check takes a fraction of a second.
"""

import time
from pathlib import Path
from typing import Final

from exhibition_assistant.config import get_settings

MAX_AGE_SECONDS: Final = 300.0


def heartbeat_is_fresh(path: Path, *, max_age: float = MAX_AGE_SECONDS) -> bool:
    try:
        modified = path.stat().st_mtime
    except OSError:
        return False
    return time.time() - modified <= max_age


def main() -> int:
    return 0 if heartbeat_is_fresh(get_settings().worker_heartbeat_file) else 1


if __name__ == "__main__":
    raise SystemExit(main())
