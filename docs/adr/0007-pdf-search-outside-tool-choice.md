# 0007. PDF search runs outside the model's tool choice

- Status: Accepted (clarifies the original design)
- Date: 2026-12-03

## Context

In the proposal's diagram, PDF search sat inside the read-only tool box, which could be read as
"the model decides whether and how to search".

## Decision

Search is a fixed step in code. For every question, the cleaned input is embedded and the index is
searched within the user's venues, newest approved version and active index version only. The small
model chooses only among the REST lookup tools, or none, and never sees PDF text.

## Consequences

- Retrieval is deterministic and always venue-filtered; the model cannot skip or redirect it.
- Text injected into a PDF reaches only the answer-writing model, which has no tools.
- Every question pays for one embedding and one vector search, both local and cheap.
