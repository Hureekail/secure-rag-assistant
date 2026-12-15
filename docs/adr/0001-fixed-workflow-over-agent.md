# 0001. A fixed workflow, not an autonomous agent

- Status: Accepted
- Date: 2026-11-23 (design), recorded 2026-12-03

## Context

Answering a staff question always takes the same steps: understand the question, look up data,
write the answer (and, from v1.1, optionally prepare a draft). The alternative considered was an
agent that plans its own steps and writes its own SQL with full database access. One malicious PDF
could then steer it into reading insurance valuations or another venue's data, and only the prompt
would stand in the way.

## Decision

Code runs a fixed workflow. The model makes bounded suggestions inside it: pick at most one tool
from the user's allow-list, and write the answer from the data code hands it. Every query is fixed
and parameterised.

## Consequences

- Latency, cost and behaviour are predictable and testable step by step.
- A question that needs two lookups (an exhibit and its transport) takes two turns.
- Injected text can change what the model writes, but not what the system does.
