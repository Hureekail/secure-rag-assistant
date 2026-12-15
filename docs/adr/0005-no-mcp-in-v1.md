# 0005. No MCP in v1

- Status: Accepted
- Date: 2026-11-23 (design), recorded 2026-12-03

## Context

The Model Context Protocol lets external AI apps use tools. Here one assistant uses a few internal
tools through its own UI.

## Decision

No MCP server or client in v1. The tools are plain functions behind the code check.

## Consequences

- Less complexity and a smaller attack surface: external clients would bypass our UI guardrails
  (plain text, no links), and an unvetted third-party server could move data across.
- The tools can be wrapped later. If MCP is adopted, it runs as an internal server only, behind the
  SSO and the venue checks.
