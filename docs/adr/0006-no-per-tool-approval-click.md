# 0006. No per-tool approval click

- Status: Accepted (changes the original design)
- Date: 2026-12-03

## Context

The proposal asked the user to click "accept" before any tool ran, even a read
([design §2 and §6](../design.md)). In v1 every tool is read-only, the venue comes from the login,
and the server checks that the tool exists, that the user may use it and that its arguments are
valid. Results contain safe fields only.

## Decision

Remove the click. Read-only tools run as soon as the code check passes.

## Consequences

- One fewer round trip per question; the code check and the allow-list carry the security
  guarantees, as they already did.
- Human approval stays where it adds a real control: the v1.1 draft workflow, where a manager (not
  the requester) approves any transport request.
