# 0008. Free GitHub Models for real runs, a simulated model for tests

- Status: Superseded by [ADR-0016](0016-gemini-free-tier-models.md)
- Date: 2026-12-03

## Context

The proposal names gpt-6-luna (tool choice) and gpt-6.1-sol (answers) from one EU-hosted provider
under an enterprise contract with zero retention. A portfolio build has no paid keys and no such
contract, and no key may ever be committed.

## Decision

- One OpenAI-compatible client behind our own interface, with model IDs pinned in config: a small
  model picks tools, a larger one writes answers.
- Real runs use the free GitHub Models tier. Locally the key is a personal token in a git-ignored
  `.env`; in GitHub Actions the built-in `GITHUB_TOKEN` with `permissions: models: read` is used,
  so the repository stores no secret at all.
- A deterministic simulated model runs unit tests, the security suite and keyless demos. A
  "fooled" variant always tries forbidden tools and arguments.
- Switching to the design's provider, or to another OpenAI-compatible one, is a config change.

## Consequences

- Deviation from the EU region and the zero-retention contract: acceptable only because all data
  is synthetic. A production rollout needs the contract from [design §5](../design.md#5-where-controls-are-enforced).
- Free-tier limits (requests per day, tokens per request) cap the evaluation set size and the
  context budget per question; the eval runner throttles and resumes.
- Cost gates are computed from token counts and a price table in config.
