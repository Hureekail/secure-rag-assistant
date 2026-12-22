# 0004. No agent framework

- Status: Replaced by [ADR-0030](0030-langgraph-question-workflow.md)
- Date: 2026-11-23 (design), recorded 2026-12-03

## Context

Agent frameworks (Pydantic AI was considered) bring tool loops, memory and provider abstractions.
This system has one small, fixed workflow ([0001](0001-fixed-workflow-over-agent.md)).

## Decision

Plain Python and the provider's OpenAI-compatible API behind a thin interface of our own.

## Consequences

- Fewer dependencies and an explicit control flow that reviewers can read top to bottom.
- Structured-output parsing, retries and timeouts are ours to write and test.
