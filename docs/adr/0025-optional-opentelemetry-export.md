# 0025. An optional OpenTelemetry export of logs and traces

- Status: Accepted (amends [ADR-0020](0020-own-metrics-and-admin-page.md): a remote system may now
  receive logs and traces, if whoever runs the stack connects one), amended by
  [ADR-0026](0026-masked-text-in-traces.md): traces may carry masked text when turned on
- Date: 2026-12-15

## Context

Every service writes JSON log lines to its console, read with `docker compose logs`. They are
lost when the containers are removed, nothing caps their size, and nothing searches them. The
owner asked where logs should be kept and how to read them.

Several ways were compared: rotating Docker's log files with a log viewer, a log database such as
VictoriaLogs or Loki with Grafana in the stack, a page of logs inside the app backed by an
insert-only database, and a hosted service. Each one picks a log system for everyone who runs the
repository. Production teams usually have one already, and observability tools for AI apps, such
as Langfuse or Arize Phoenix, add a view of each question's steps and model calls.

ADR-0020 kept metrics in the app's own tables so that the API reaches only the model provider.
It stays in force for metrics and the dashboard.

## Decision

The API speaks OpenTelemetry, the open standard most log and tracing systems accept, and the
repository ships no log system of its own. The export is off by default. It turns on when
`OTEL_EXPORTER_OTLP_ENDPOINT` in `.env` names the base URL of an OTLP/HTTP receiver. Its headers,
usually the receiver's API key, are the secret file `secrets/telemetry_headers`, in the format of
`OTEL_EXPORTER_OTLP_HEADERS`, so the key never sits in the environment. In production the
endpoint must use HTTPS.

When it is on, the API sends:

- **Logs.** Every JSON line it writes to the console, with the same fields, except health probes
  and the exporter's own lines. The console output does not change.
- **Traces.** One per request, named after its route (`POST /api/chats/{chat_id}/messages`). A
  question adds a `question` span with its outcome, venues, times, passages, tool, support and
  token counts, a span for each step of the workflow, and a span per model call with its model,
  purpose, outcome, attempts and tokens, named with the OpenTelemetry conventions for AI calls
  (`gen_ai.*`). A log line written during a request carries the request's trace ID.

Only the API exports. The worker has no outbound network, and the questions run in the API.

What leaves is what the console logs already carry: IDs, counts, durations, outcomes and model
names. Our code sets every span attribute itself. Spans never record exception messages, which
may quote a value: a failure is marked with the exception's type only. Questions, answers,
prompts and source text never leave, unlike the default of most AI observability tools.

FastAPI 0.165 has OpenTelemetry built in. It records exception messages and the input of failed
validation, which can quote a question, so the app turns it off.

The export uses the official OpenTelemetry SDK and its OTLP/HTTP exporter. Spans and log lines
leave in batches from a background thread, so a slow or unreachable receiver never holds up an
answer; what is queued is sent when the API stops.

## Consequences

- Anyone who runs the repository can connect the system they already use, such as Grafana Cloud,
  Langfuse, Honeycomb, Datadog, New Relic or their own OpenTelemetry Collector, with one setting
  and one secret file, and no code changes. The README shows how.
- When the export is on, the API has a second outbound destination besides the model provider.
  With no egress proxy ([ADR-0017](0017-direct-outbound-until-egress-proxy.md)), nothing stops
  the API from reaching it, or any other host; whoever runs the stack chooses the receiver and
  agrees its terms.
- With the export off, logs stay in Docker as before: lost when the containers are removed. How
  long logs are kept and who may read them belongs to the connected system.
- An AI observability tool shows how a question ran, step by step, but never what it said.
- Writing the export into the logging setup found that tracebacks listed the values of local
  variables, which may hold a question. They no longer do, with or without the export.
