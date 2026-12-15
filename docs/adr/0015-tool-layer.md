# 0015. The tool layer: a registry, the code check, and read-only lookups by ID

- Status: Accepted, amended by [ADR-0029](0029-fixes-from-the-first-answer-evaluation.md): the
  code check also requires an ID the conversation names
- Date: 2026-12-12

## Context

The design lets the small model suggest a lookup, never run one (§2, checkpoints ③ and ④).
Code decides whether the suggestion runs, and the venues always come from the login. v1 has two
tools, `get_exhibit` and `get_transport`, and the systems behind them already exist: the
collections database stores insurance values and lender contacts next to the safe columns, and
both transport APIs return declared values, policy numbers and the names and phone numbers of
drivers, couriers and agents. The in-house fleet API can filter by venue; the carrier's API
cannot. A model that read a planted instruction in a document may ask for anything, so every
tool request is untrusted input.

## Decision

- **A registry, with strict schemas.** A tool exists only if it is registered, with a strict
  argument model: exactly the named fields, exact types, and formats (`EX-<number>`,
  `TR-<number>`). No tool takes a venue. The model is offered only the tools the user may use,
  as strict JSON schemas generated from the same models. The SSO groups map only to registered
  tools, and the runner refuses to start if a registered tool has no executor.
- **The code check, in the design's order:** the tool exists, is read-only, is allowed for this
  user, and gets valid arguments. Arguments arrive as JSON text and are parsed strictly: one
  object of at most 1 KB, no duplicate keys, no `NaN`. A rejected request goes back to the model
  as an error that says what is expected; it repeats a tool name only when it is a plain
  identifier, and never repeats the arguments.
- **Lookups by ID only.** Users ask about an exhibit or a transport by its ID; there is no
  search by title in v1.
- **Read-only executors.**
  - *Exhibits:* one fixed, parameterised query with the columns named and the user's venues in
    the `WHERE` clause, as a role that may select the safe columns only. The connection also
    asks for read-only transactions and a five-second statement timeout itself.
  - *Transports:* both APIs are asked at once, with the signed-in user's own access token. The
    fleet API gets the venue filter, and code checks the venue of every record from either
    system; a record of another venue is simply not found. An ID that both systems know is
    refused as ambiguous rather than guessed. Responses are capped at 256 KB, redirects are not
    followed, and every call has a timeout.
- **Safe fields per record shape.** Each source is read through a model that declares its safe
  fields only, so restricted and unknown fields are never even parsed. Both transport shapes
  become one record: a fleet setpoint becomes a range of one value, a carrier band stays a
  range. A record that does not have the expected shape, or answers for another ID, fails the
  lookup.
- **Calculations in code.** A transport comes with checks the model does not compute: for each
  exhibit whether the transport's temperature and humidity stay within the exhibit's limits
  (`within`, `partly_outside`, `outside`, and by how much), the days until departure in UTC
  calendar days, the hours in transit, and the total weight (of the crates when the carrier
  lists them, otherwise of the exhibits, with a flag when one is missing).
- **Exhibit limits for the checks.** The transport tool reads the limits of the exhibits it
  carries even when the user may not use `get_exhibit`, for exhibits of the user's venues only,
  and returns the limits without the rest of the exhibit record.
- **No masking of looked-up text.** Lookup results hold allow-listed fields of the systems of
  record. Free text among them, such as handling notes, is returned as it is, without Presidio.
- **Failures say what happened, not why.** A failed lookup reaches the model as one of
  `unavailable`, `invalid_record` or `ambiguous`, with a fixed message. Upstream error text,
  status codes and record contents stay out of it.
- **Logs without content.** `tool_rejected` names the reason and a registered tool, if any;
  `tool_finished` the tool, outcome, number of sources and duration; `venue_filter_violation`
  a record a system returned despite the filter. Arguments and results are never logged.
- **Operator commands.** `python -m exhibition_assistant.tools check` checks each lookup
  system's guard rails from inside the API container; `call` runs one request as the assistant
  would, with the user's token read from stdin. The smoke test uses both.

## Consequences

- A fooled model can at most ask for a record by ID, for the user's own venues, through a fixed
  query or call. The tests replay the design's four examples (§7) and scan every tool, record
  and demo user for the planted restricted values, in results, citations and logs.
- The carrier API relies on the check in code alone for venues, as the design expects of an
  external system without a filter.
- Users must know IDs. A search by title would be a new tool with its own query and tests.
- Handling notes could name a person if someone typed one in. That is a residual risk, left to
  the output check (M5) and to the owners of the source data.
- Adding a tool takes a registry entry, an argument model, an executor, a record model with its
  safe fields, and tests, including the canary scan.
- The API opens a second, small connection pool (up to four connections) to the collections
  database. It starts without the lookup systems; a lookup then reports its system as
  unavailable.

## Alternatives considered

- **A generic SQL or HTTP tool.** Rejected: the model would choose the query.
- **Venue as an argument, checked against the session.** Rejected by the design: the venue comes
  from the login and from nowhere else.
- **Removing restricted fields after parsing.** Rejected: a deny-list misses new fields; an
  allow-list of declared fields cannot.
- **Masking free text with Presidio.** Not chosen for v1: the fields are allow-listed, and
  masking would cost latency and alter object names and places.
