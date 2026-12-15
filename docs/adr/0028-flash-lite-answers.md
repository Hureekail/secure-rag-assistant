# 0028. Gemini Flash-Lite writes the answers; no fallback by default

- Status: Accepted (amends [ADR-0016](0016-gemini-free-tier-models.md) and
  [ADR-0020](0020-own-metrics-and-admin-page.md))
- Date: 2026-12-15

## Context

The first run of the answer evaluation with the real model ([ADR-0027](0027-langfuse-evaluation-runner.md))
showed Gemini Flash taking 15 to 25 seconds per answer. A question has 25 seconds in all, tool
choice included, so Flash was cancelled before the fallback, Flash-Lite, could start, and the
user got "unavailable". Flash's free tier also allows only 20 requests a day, so most answers
already came from Flash-Lite. Flash-Lite answered in under a second in earlier runs (ADR-0020),
and in the owner's use it has not run out of free requests.

## Decision

The owner chose Gemini Flash-Lite (`gemini-3.5-flash-lite`) for answers as well as tool choice.
No fallback model is set by default. The fallback, and the rest after a rate limit (ADR-0020),
stay in the code: setting `LLM_ANSWER_MODEL` and `LLM_ANSWER_FALLBACK_MODEL` brings back Flash
with Flash-Lite behind it.

## Consequences

- Answers come within the question's time budget, and one model's quota serves the whole
  question.
- Flash-Lite writes weaker answers than Flash. It sometimes answered in the language of the
  sources rather than the question, which prompt v2's reminder addresses (ADR-0016); the answer
  evaluation measures whether quality holds.
- The admin page still lists Flash's daily limit of 20 (`APP_LLM_DAILY_REQUEST_LIMITS`), with no
  requests against it, until that setting names Flash-Lite's limit.
