# 0003. Security controls live in code and infrastructure, never in prompts

- Status: Accepted
- Date: 2026-11-23 (design), recorded 2026-12-03

## Context

Model output is untrusted: any document the model reads can contain instructions. A control that
only a prompt enforces fails as soon as the model is fooled.

## Decision

Venue access, restricted fields, which tools exist, outbound network access and approvals are
decided by code, infrastructure or a person, never by the model. Prompts describe the task; they
are not part of the security boundary.

## Consequences

- Every control in [design §5](../design.md#5-where-controls-are-enforced) has a code or
  infrastructure enforcement point and a test ([threat model](../threat-model.md)).
- The security suite runs against a deliberately fooled simulated model: the gates must hold even
  when the model does exactly what an attacker wants.
