"""The optional OpenTelemetry export (ADR-0025): off by default, and IDs and counts only."""

import json
import logging
import sys
from typing import Any

import pytest
import structlog
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError

from exhibition_assistant.llm.calls import ModelCall, note_model_call
from exhibition_assistant.observability import telemetry
from exhibition_assistant.observability.logging import configure_logging
from tests.conftest import Exported
from tests.fakes import make_settings


def test_nothing_is_exported_without_an_endpoint() -> None:
    assert telemetry.configure_telemetry(None, "", environment="test") is None

    with telemetry.span("question") as current:
        assert not current.is_recording()


@pytest.mark.parametrize("logs", [True, False])
def test_an_endpoint_starts_the_export_and_shutting_down_ends_it(logs: bool) -> None:
    # Nothing is recorded here, so shutting down sends nothing anywhere.
    started = telemetry.configure_telemetry(
        "https://otlp.example/otlp/", "authorization=Bearer%20key", environment="test", logs=logs
    )
    assert started is not None
    telemetry.uninstall()

    with telemetry.span("question") as current:
        assert not current.is_recording()


def test_traces_can_be_sent_without_logs() -> None:
    spans = InMemorySpanExporter()
    telemetry.install(spans, None, environment="test", batch=False)
    try:
        configure_logging("INFO")
        with telemetry.span("question"):
            structlog.get_logger("test").warning("metrics_not_saved")
    finally:
        telemetry.uninstall()

    assert [span.name for span in spans.get_finished_spans()] == ["question"]


@pytest.mark.parametrize(
    ("endpoint", "url"),
    [
        ("https://otlp.example", "https://otlp.example/v1/traces"),
        ("https://otlp.example/otlp/", "https://otlp.example/otlp/v1/traces"),
    ],
)
def test_signal_urls_follow_the_otlp_endpoint_rule(endpoint: str, url: str) -> None:
    assert telemetry.signal_url(endpoint, "traces") == url


def test_headers_use_the_otlp_format() -> None:
    parsed = telemetry.parse_headers(" Authorization=Basic%20YWJj%3D , x-scope-orgid=42,")

    assert parsed == {"authorization": "Basic YWJj=", "x-scope-orgid": "42"}
    assert telemetry.parse_headers("") == {}


def test_a_header_without_a_value_is_refused() -> None:
    with pytest.raises(ValueError, match="key=value"):
        telemetry.parse_headers("Authorization")


@pytest.mark.parametrize("endpoint", ["", "  "])
def test_an_empty_endpoint_means_off(endpoint: str) -> None:
    assert make_settings(telemetry_endpoint=endpoint).telemetry_endpoint is None


@pytest.mark.parametrize(
    "endpoint",
    [
        "otlp.example",
        "ftp://otlp.example",
        "https://otlp.example?key=1",
        "https://u:p@otlp.example",
    ],
)
def test_an_endpoint_must_be_a_plain_http_url(endpoint: str) -> None:
    with pytest.raises(ValidationError, match="telemetry_endpoint"):
        make_settings(telemetry_endpoint=endpoint)


def test_production_exports_over_https_only() -> None:
    production: dict[str, Any] = {
        "environment": "production",
        "public_url": "https://assistant.example",
        "cookie_secure": True,
    }
    with pytest.raises(ValidationError, match="https only"):
        make_settings(telemetry_endpoint="http://otlp.example", **production)

    settings = make_settings(telemetry_endpoint="https://otlp.example", **production)
    assert settings.telemetry_endpoint == "https://otlp.example"


def test_a_model_call_is_a_span_under_its_step(exported: Exported) -> None:
    with telemetry.span("step answer"):
        note_model_call(
            ModelCall(
                purpose="answer",
                model="model-a",
                outcome="ok",
                attempts=1,
                duration_ms=250.0,
                input_tokens=120,
                output_tokens=30,
            )
        )

    call, step = exported.spans.get_finished_spans()
    assert call.name == "chat model-a"
    assert call.parent is not None
    assert step.context is not None
    assert call.parent.span_id == step.context.span_id
    assert call.end_time is not None
    assert call.start_time is not None
    assert call.end_time - call.start_time == 250_000_000
    assert dict(call.attributes or {}) == {
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "model-a",
        "gen_ai.usage.input_tokens": 120,
        "gen_ai.usage.output_tokens": 30,
        "purpose": "answer",
        "outcome": "ok",
        "attempts": 1,
        "fallback": False,
    }


def test_a_failed_span_keeps_no_exception_message(exported: Exported) -> None:
    message = "the crate of Olena Hrytsenko"
    with pytest.raises(RuntimeError), telemetry.span("question"):
        raise RuntimeError(message)

    (failed,) = exported.spans.get_finished_spans()
    assert not failed.status.is_ok
    assert dict(failed.attributes or {}) == {"error.type": "RuntimeError"}
    assert "Olena" not in failed.to_json()


def test_log_lines_are_exported_with_their_fields(exported: Exported) -> None:
    configure_logging("INFO")

    with telemetry.span("question") as current:
        structlog.get_logger("test").warning(
            "metrics_not_saved", error="TimeoutError", count=3, venues=["A", "B"], extra={"a": 1}
        )

    (line,) = exported.logs.get_finished_logs()
    record = line.log_record
    assert record.body == "metrics_not_saved"
    assert record.severity_text == "WARNING"
    assert dict(record.attributes or {}) == {
        "error": "TimeoutError",
        "count": 3,
        "venues": ("A", "B"),
        "extra": '{"a": 1}',
    }
    # The line belongs to the trace it was written in.
    assert record.trace_id == current.get_span_context().trace_id


def test_library_lines_are_exported_but_the_exporters_own_are_not(exported: Exported) -> None:
    configure_logging("INFO")
    (handler,) = logging.getLogger().handlers

    for name in ("some.library", "opentelemetry.exporter.otlp"):
        handler.emit(logging.LogRecord(name, logging.WARNING, __file__, 1, "failed", (), None))

    (line,) = exported.logs.get_finished_logs()
    assert dict(line.log_record.attributes or {})["logger"] == "some.library"


def test_tracebacks_leave_out_local_values() -> None:
    configure_logging("INFO")
    (handler,) = logging.getLogger().handlers
    question = "how long may the crate of Olena Hrytsenko wait?"
    try:
        raise RuntimeError(len(question))
    except RuntimeError:
        record = logging.LogRecord("uvicorn.error", logging.ERROR, __file__, 1, "x", (), None)
        record.exc_info = sys.exc_info()

    written = handler.format(record)

    assert "Olena" not in written
    assert json.loads(written)["exception"][0]["exc_type"] == "RuntimeError"
