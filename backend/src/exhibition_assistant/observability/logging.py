"""Structured JSON logging.

Log lines carry IDs, counts, durations and decisions. They never carry raw user text,
so logs cannot become a second copy of the chats (design: retention control).

Libraries and Uvicorn log through the standard ``logging`` module. Their records are written as
JSON too, so every line of output can be parsed. Tracebacks are written without the values of
local variables, which may hold a question. When the API exports telemetry (ADR-0025), each line
is also sent to the export, unchanged.
"""

import logging
import sys

import structlog
from structlog.tracebacks import ExceptionDictTransformer

from exhibition_assistant.observability.telemetry import export_log

# Libraries whose INFO lines are noise or carry URLs: the HTTP client logs every request URL,
# Presidio lists each recognizer it loads, pymorphy3 names the dictionary it reads. Our own code
# logs the outcomes that matter (login, logout, provider failures, indexing) without URLs or
# tokens.
QUIET_LIBRARY_LOGGERS = ("httpx2", "httpcore2", "presidio-analyzer", "pymorphy3")
# Uvicorn writes text through handlers of its own; its records go through ours instead.
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error")
# structlog's default dict_tracebacks lists every frame's local variables.
dict_tracebacks = structlog.processors.ExceptionRenderer(
    ExceptionDictTransformer(show_locals=False)
)


def configure_logging(level: str) -> None:
    """Write one JSON object per line to stdout, filtered at ``level``."""
    numeric_level = logging.getLevelNamesMapping()[level]
    timestamper = structlog.processors.TimeStamper(fmt="iso", utc=True)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[
                structlog.contextvars.merge_contextvars,
                structlog.stdlib.add_log_level,
                structlog.stdlib.add_logger_name,
                timestamper,
            ],
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                dict_tracebacks,
                export_log,
                structlog.processors.JSONRenderer(),
            ],
        )
    )
    logging.basicConfig(handlers=[handler], level=numeric_level, force=True)
    for name in UVICORN_LOGGERS:
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
    for name in QUIET_LIBRARY_LOGGERS:
        logging.getLogger(name).setLevel(max(numeric_level, logging.WARNING))
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            timestamper,
            dict_tracebacks,
            export_log,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=False,
    )
