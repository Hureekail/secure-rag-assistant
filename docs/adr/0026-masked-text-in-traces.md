# 0026. Masked text in traces, when the operator turns it on

- Status: Accepted (amends [ADR-0025](0025-optional-opentelemetry-export.md): traces may carry
  text, but only masked text and only when turned on)
- Date: 2026-12-15

## Context

ADR-0025 lets the API send traces to a system its operator connects, with IDs, counts and
durations only. An AI observability tool such as Langfuse is most useful with the text of each
model call: what the model was given and what it answered. Without it, a wrong answer shows how
long each step took but not why the model answered as it did.

The owner pointed out that the remote model provider already receives text, and only masked
text: names, phone numbers, e-mail addresses and amounts become placeholders before anything
leaves the server (ADR-0019), and the provider's answer comes back with placeholders too. The
real values are filled in afterwards, for the chat's owner only. A second remote system that
gets exactly what the provider gets learns nothing the provider does not.

## Decision

A setting, `TELEMETRY_TEXT` (`APP_TELEMETRY_TEXT`), off by default, adds text to the traces:

- **The question span**: the masked question as its input, and as its output the outcome with
  the model's answer as written, citations and placeholders included, or the reason it was
  blocked. It also carries the chat ID as `session.id`, so a receiver groups a chat's turns.
- **Each model call span**: the messages of the request exactly as sent to the provider, with
  the names of the tools offered, as its input; the reply as the workflow got it, with any
  reasoning block already dropped and tool requests as the model wrote them, as its output.

The text goes in `langfuse.observation.input` and `langfuse.observation.output`, as JSON, where
Langfuse reads it; other receivers keep these as ordinary attributes. Spans still never carry an
exception message.

What never reaches a span: a value a placeholder stands for, the restored answer the user sees,
the user's name, the provider key and anything the provider was not sent. The rule for code is
simple: only what the model adapter sends or receives, and the masked question, may go in.

## Consequences

- Langfuse shows each question step by step with its prompts and replies, so a bad answer can be
  explained from its trace.
- With text on, the receiver holds the masked questions, the source passages and lookup results
  sent to the model, and the answers. Masking does not hide everything: place names, venue
  names, dates, exhibit titles and the guidance itself stay readable, as they do for the model
  provider. Whoever turns text on accepts that for the receiver they chose, and its retention.
- Off, nothing changes from ADR-0025.
- Tests check both: with text on, spans hold the masked question and no value from it; with text
  off, no span holds any text.
