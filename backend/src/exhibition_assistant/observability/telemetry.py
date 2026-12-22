"""Optional export of logs and traces over OpenTelemetry (ADR-0025).

Off unless an OTLP endpoint is configured; then nothing changes but that the API also sends its
log lines and one trace per request to that endpoint, so whoever runs the stack can connect the
log or tracing system of their choice. The console logs stay as they are.

What leaves is what the console logs already carry: IDs, counts, durations, outcomes and model
names. Our code sets every span attribute itself, and spans never record exception messages,
which may quote a value. Questions, answers, prompts and sources leave only when ``text`` is on
(ADR-0026), and then only as the model provider gets them: masked, before any placeholder is
filled in again.
"""

import json
import logging
import time
from collections.abc import Iterator, Mapping, MutableMapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import unquote

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.logs import Logger, SeverityNumber
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import (
    BatchLogRecordProcessor,
    LogRecordExporter,
    SimpleLogRecordProcessor,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.trace import NoOpTracer, Span, StatusCode, Tracer
from opentelemetry.util.types import AttributeValue

from exhibition_assistant import __version__

SCOPE: Final = "exhibition_assistant"
SERVICE_NAME: Final = "exhibition-assistant-api"
EXPORT_TIMEOUT_SECONDS: Final = 10.0
# Health probes run every few seconds; exporting them would bury everything else.
UNTRACED_PATHS: Final = frozenset({"/healthz", "/readyz"})
# The exporter's own records would loop: a failed export logs, the log is exported, and so on.
_OWN_LOGGERS: Final = ("opentelemetry",)
_SEVERITY: Final[Mapping[str, SeverityNumber]] = {
    "debug": SeverityNumber.DEBUG,
    "info": SeverityNumber.INFO,
    "warning": SeverityNumber.WARN,
    "warn": SeverityNumber.WARN,
    "error": SeverityNumber.ERROR,
    "exception": SeverityNumber.ERROR,
    "critical": SeverityNumber.FATAL,
}
# Fields every exported line carries in its own place, not as attributes.
_RECORD_FIELDS: Final = frozenset({"event", "level", "timestamp"})
# Where Langfuse reads an observation's input and output; other receivers keep them as attributes.
INPUT: Final = "langfuse.observation.input"
OUTPUT: Final = "langfuse.observation.output"

_tracer: Tracer = NoOpTracer()
_emitter: Logger | None = None
_installed: "Telemetry | None" = None
_text = False


@dataclass(frozen=True, slots=True)
class Telemetry:
    """The providers of a running export; shut them down to send what is left."""

    tracer_provider: TracerProvider
    logger_provider: LoggerProvider

    def shutdown(self) -> None:
        self.tracer_provider.shutdown()
        self.logger_provider.shutdown()


def configure_telemetry(
    endpoint: str | None,
    headers: str,
    *,
    environment: str,
    logs: bool = True,
    text: bool = False,
) -> Telemetry | None:
    """Start the export to ``endpoint``, the base URL of an OTLP/HTTP receiver, if one is set.

    ``headers`` uses the format of ``OTEL_EXPORTER_OTLP_HEADERS``: ``key=value`` pairs separated
    by commas, values URL-encoded. Most services put their API key there. ``logs`` off sends
    traces only, for receivers that take no logs. ``text`` on adds the masked text of questions,
    prompts and answers to the spans (ADR-0026).
    """
    if not endpoint:
        return None
    sent = parse_headers(headers)
    return install(
        OTLPSpanExporter(
            endpoint=signal_url(endpoint, "traces"), headers=sent, timeout=EXPORT_TIMEOUT_SECONDS
        ),
        OTLPLogExporter(
            endpoint=signal_url(endpoint, "logs"), headers=sent, timeout=EXPORT_TIMEOUT_SECONDS
        )
        if logs
        else None,
        environment=environment,
        text=text,
    )


def install(
    spans: SpanExporter,
    logs: LogRecordExporter | None,
    *,
    environment: str,
    batch: bool = True,
    text: bool = False,
) -> Telemetry:
    """Send spans and log lines to these exporters; tests pass in-memory ones, unbatched."""
    global _tracer, _emitter, _installed, _text  # noqa: PLW0603 - one export per process
    uninstall()
    resource = Resource.create(
        {
            "service.name": SERVICE_NAME,
            "service.version": __version__,
            "deployment.environment.name": environment,
        }
    )
    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(
        BatchSpanProcessor(spans) if batch else SimpleSpanProcessor(spans)
    )
    logger_provider = LoggerProvider(resource=resource)
    if logs is not None:
        logger_provider.add_log_record_processor(
            BatchLogRecordProcessor(logs) if batch else SimpleLogRecordProcessor(logs)
        )
    _tracer = tracer_provider.get_tracer(SCOPE, __version__)
    _emitter = logger_provider.get_logger(SCOPE, __version__) if logs is not None else None
    _installed = Telemetry(tracer_provider, logger_provider)
    _text = text
    return _installed


def trace_into(provider: TracerProvider, *, text: bool) -> None:
    """Create spans with a provider someone else runs and exports, such as the eval runner's."""
    global _tracer, _text  # noqa: PLW0603 - one export per process
    uninstall()
    _tracer = provider.get_tracer(SCOPE, __version__)
    _text = text


def uninstall() -> None:
    """Stop the export, sending what is left; spans and exported logs become no-ops again."""
    global _tracer, _emitter, _installed, _text
    if _installed is not None:
        _installed.shutdown()
    _tracer, _emitter, _installed, _text = NoOpTracer(), None, None, False


def text_enabled() -> bool:
    """Whether spans carry masked text (ADR-0026); callers skip building it otherwise."""
    return _text


def text(*, given: Any = None, returned: Any = None) -> dict[str, AttributeValue]:
    """Input and output attributes for masked text, or none while text is off (ADR-0026).

    Pass only what the model provider gets or gave: masked, placeholders not filled in.
    """
    if not _text:
        return {}
    attributes: dict[str, AttributeValue] = {}
    if given is not None:
        attributes[INPUT] = _json(given)
    if returned is not None:
        attributes[OUTPUT] = _json(returned)
    return attributes


def signal_url(endpoint: str, signal: str) -> str:
    """The URL of one signal under a base endpoint, as OTEL_EXPORTER_OTLP_ENDPOINT defines it."""
    return f"{endpoint.rstrip('/')}/v1/{signal}"


def parse_headers(value: str) -> dict[str, str]:
    """Parse ``key=value,key2=value2`` with URL-encoded values; refuse a pair without ``=``."""
    headers: dict[str, str] = {}
    for pair in value.strip().split(","):
        if not pair.strip():
            continue
        key, separator, item = pair.partition("=")
        if not separator or not key.strip():
            msg = "telemetry headers must be key=value pairs separated by commas"
            raise ValueError(msg)
        headers[unquote(key.strip()).lower()] = unquote(item.strip())
    return headers


@contextmanager
def span(name: str, attributes: Mapping[str, AttributeValue] | None = None) -> Iterator[Span]:
    """A span under the current one. A failure marks it as an error, naming only its type:
    the OpenTelemetry default would copy the exception's message, which may quote a value."""
    with _tracer.start_as_current_span(
        name, attributes=attributes, record_exception=False, set_status_on_exception=False
    ) as current:
        try:
            yield current
        except BaseException as error:
            current.set_status(StatusCode.ERROR)
            current.set_attribute("error.type", type(error).__name__)
            raise


def trace_id() -> str | None:
    """The ID of the current trace as receivers show it, or ``None`` while nothing is exported."""
    context = trace.get_current_span().get_span_context()
    return trace.format_trace_id(context.trace_id) if context.is_valid else None


def annotate(attributes: Mapping[str, AttributeValue | None]) -> None:
    """Add attributes to the current span; ``None`` values are left out."""
    trace.get_current_span().set_attributes(
        {key: value for key, value in attributes.items() if value is not None}
    )


def finished_span(
    name: str, duration_ms: float, attributes: Mapping[str, AttributeValue | None]
) -> None:
    """A span for work that just ended and took ``duration_ms``, under the current span."""
    ended = time.time_ns()
    _tracer.start_span(
        name,
        start_time=ended - round(duration_ms * 1_000_000),
        attributes={key: value for key, value in attributes.items() if value is not None},
    ).end(end_time=ended)


def export_log(
    _logger: object, method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """A structlog processor: send the line to the export too, then pass it on unchanged."""
    emitter = _emitter
    if emitter is None:
        return event_dict
    name = event_dict.get("logger")
    if isinstance(name, str) and name.startswith(_OWN_LOGGERS):
        return event_dict
    if event_dict.get("event") == "http_request" and event_dict.get("path") in UNTRACED_PATHS:
        return event_dict
    level = str(event_dict.get("level", method)).lower()
    emitter.emit(
        body=str(event_dict.get("event", "")),
        severity_number=_SEVERITY.get(level, SeverityNumber.INFO),
        severity_text=level.upper(),
        attributes={
            key: _attribute(value)
            for key, value in event_dict.items()
            if key not in _RECORD_FIELDS and value is not None
        },
    )
    return event_dict


def _json(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)


def _attribute(value: Any) -> AttributeValue:
    """Primitive values and lists of one primitive type pass; anything else becomes JSON."""
    if isinstance(value, str | bool | int | float):
        return value
    if isinstance(value, Sequence) and value and not isinstance(value, bytes):
        kinds = {type(item) for item in value}
        if len(kinds) == 1 and kinds <= {str, bool, int, float}:
            return list(value)
    return json.dumps(value, default=str, ensure_ascii=False)


logging.getLogger("opentelemetry").setLevel(logging.WARNING)
