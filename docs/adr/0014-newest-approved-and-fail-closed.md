# 0014. Index only the newest approved version, and fail closed

- Status: Accepted
- Date: 2026-12-03

## Context

The design answers from the newest approved version of each document, and never from secret
document types such as insurance schedules. The document store holds every version with its
status, type, language and venues, and documents change while the assistant runs: new versions
are approved, documents are withdrawn, venues are reassigned. The worker must also cope with a
broken file or an unknown language without exposing anything it cannot handle.

## Decision

On every cycle, the worker compares the store with the index and changes only what differs.

- **Newest approved only.** Of each document, only the newest approved version is indexed. A
  newer draft does not replace it. Re-running on an unchanged file changes nothing.
- **Allow-list and deny-list.** Only listed document types are indexed. Secret types are never
  indexed, even if they are also listed: the settings refuse to start with such an overlap, and
  the worker checks again.
- **Fail closed.** A document in a language without a masking model is not indexed. If the
  newest approved version cannot be indexed (a broken PDF, a SHA-256 or size mismatch, no
  text), the older version is removed rather than kept, because an answer from outdated
  guidance is worse than none.
- **Everywhere at once.** Withdrawn documents are removed, and venue changes applied, in every
  index version, including older ones kept for rollback.
- **One bad document never stops the others.** Its failure is logged with the reason and the
  error type only, and it is tried again when its file changes or after a restart. An outage of
  the store or the SSO postpones the whole cycle instead, without removing anything.

## Consequences

- An approved change reaches answers within one cycle (60 seconds by default); a withdrawal or a
  venue change too, in every index version.
- A document that keeps failing is missing from answers until it is fixed, rather than served in
  an older version. The `document_rejected` and `document_failed` log events show which one.
- A new document type is not searchable until it is added to the list: a deliberate decision for
  each type, not a default.
