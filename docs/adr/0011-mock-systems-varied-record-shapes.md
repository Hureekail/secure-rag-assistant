# 0011. Stand-in lookup APIs with varied record shapes

- Status: Accepted
- Date: 2026-12-03

## Context

The existing SSO, document store, exhibits database and transport APIs are not available to a
portfolio build. The design assumes that restricted fields in REST responses have known names;
a single tidy record shape would not test that assumption.

## Decision

Simulate the existing systems as separate services with synthetic data. Exhibits live in a
read-only SQL database; transports and other lookups come from REST endpoints in several record
templates (flat and nested, with different field names for valuations and contacts). Every
template keeps its restricted fields, so filtering can be proven. Records are read live by tools
and never indexed.

## Consequences

- Each record shape has its own safe-field allow-list and tests; a new shape needs both.
- Canary values planted in restricted fields let tests prove they never reach a prompt or answer.
