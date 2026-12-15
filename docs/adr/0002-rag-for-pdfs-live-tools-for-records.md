# 0002. RAG for handling PDFs, live read-only tools for records

- Status: Accepted
- Date: 2026-11-23 (design), recorded 2026-12-03

## Context

Handling knowledge lives in long, mixed-language PDFs. Exhibit and transport data lives in existing
systems and changes often. Sending whole PDFs to the model would raise latency and cost.

## Decision

- PDFs are indexed: masked, split into chunks and stored in pgvector with venue, version and access
  tags. Only the relevant chunks of the user's venues reach the model.
- Exhibit and transport records are never indexed. Read-only tools fetch them live, with fixed
  queries filtered by the user's venues.

## Consequences

- Answers always use current records, and the index never holds valuations or contacts from them.
- The index needs a sync process and versioning (newest approved version only).
- Retrieval quality becomes a release gate (answers with a valid source ≥ 95%).
