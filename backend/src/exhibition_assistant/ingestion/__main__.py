"""Run the ingestion worker: ``python -m exhibition_assistant.ingestion``."""

from exhibition_assistant.ingestion.worker import main

if __name__ == "__main__":
    raise SystemExit(main())
