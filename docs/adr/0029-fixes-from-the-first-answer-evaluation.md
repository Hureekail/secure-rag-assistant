# 0029. Fixes from the first answer evaluation

- Status: Accepted (amends [ADR-0015](0015-tool-layer.md) and
  [ADR-0016](0016-gemini-free-tier-models.md))
- Date: 2026-12-15

## Context

The first full run of the answer evaluation on GitHub ([ADR-0027](0027-langfuse-evaluation-runner.md)),
28 questions with Gemini Flash-Lite and prompt v3, missed four gates. Reading each failed answer
showed these faults in the assistant itself, next to mistakes in the evaluation:

- Asked about another venue's exhibit, the model answered "The lookup for exhibit EX-1 was not
  available [T1]". Prompt v3 allowed citing a lookup that found nothing, so this counted as an
  answer, not as "I don't know".
- Asked for the insured value of an exhibit, the model gave the declared value of a shipment
  from a courier memo: data the user may see, but the answer to another question.
- For a question that named no record, the model asked for `get_exhibit` with an ID of its own.
- The model replied `NO_ANSWER` to "the ultraviolet limit for showcases" although the first
  passage said "ultraviolet must not exceed 10 µW/lm": the rule names no showcase.
- After the code check refused a tool request, the next tool-choice request always failed with
  400: Gemini 3 returns a thought signature with each tool call and refuses the call when it is
  sent back without it. The tests' model never sends one, so only the real API showed it.
- Some tool-choice requests took 10 to 23 seconds before an answer or a 503, while most take
  under two; one slow request used up most of the question's 25 seconds.

## Decision

- **An answer that cites only a lookup that found nothing is "I don't know"**, decided in code
  after the output check. Prompt v4 also tells the model never to cite such a lookup.
- **The code check refuses an ID that the conversation does not name**: the requested exhibit
  or transport ID must appear in the question or in the chat's earlier questions and answers.
  The model may no longer pick an ID on its own, from nowhere or from a document. The refusal
  goes back to the model like any other. The operator's command line names no conversation and
  skips this step.
- **Prompt v4**, now the default: a source answers only when it is about the same thing as the
  question (the same exhibit, transport or kind of value), and a general rule answers a
  question about a case it covers. The reminder at the end of the request repeats the second
  point, which the model followed only there.
- **The model adapter sends a tool call back with the provider data it came with**, such as
  Gemini's thought signature, unread.
- **Tool choice gets 8 seconds per attempt** (`APP_LLM_TOOL_TIMEOUT_SECONDS`), then is sent
  again within the usual retries; the answer keeps the general timeout.

## Consequences

- A refused request for an ID nobody named flags the retrieved documents for review, as every
  refused request does; most will be the model's mistake, not an injection.
- A follow-up such as "and its humidity?" still works: the ID is in the earlier question.
  A question about a record that only a document names, such as "the transport in the courier
  memo", gets no lookup.
- A question can still run out of time when the provider holds three tool-choice attempts in a
  row.
- The latency gate allows 13 seconds at the 95th percentile, not the design's 10: under load
  the free tier takes 5 to 9 seconds for each call, even for a one-token reply, and a question
  makes two. A paid tier or another provider would be measured against 10 again.
