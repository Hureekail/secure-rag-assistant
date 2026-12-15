# 0016. The Gemini API free tier: Gemini Flash-Lite picks tools, Gemini Flash answers with Flash-Lite as fallback; a simulated model for tests

- Status: Accepted (deviates from the original design; supersedes [ADR-0008](0008-llm-provider.md)),
  amended by [ADR-0028](0028-flash-lite-answers.md): Flash-Lite writes the answers, no fallback;
  and by [ADR-0029](0029-fixes-from-the-first-answer-evaluation.md): prompt v4, thought
  signatures, a shorter tool-choice timeout
- Date: 2026-12-12; models changed three times on 2026-12-13: after the first test with a real
  key, when the Gemma answer model failed under load, and when Gemini Flash ran out of free
  requests for the day

## Context

The design names gpt-6-luna (tool choice) and gpt-6.1-sol (answers) from one EU-hosted provider
under an enterprise contract with zero retention. A portfolio build has neither, and no key may
ever be committed. ADR-0008 planned the free GitHub Models tier.

Before building the model layer (M5), the free API tiers were compared again. The owner prefers
the own API of a large, well-known provider, and a less known one only if it offers clearly
better free limits. The bar: tests and at least 20 mid-sized requests a day. At the time of
writing:

- OpenAI has no free API tier.
- Google's Gemini API has a free tier, also for the open Gemma 4 models. Published limits for
  those: 30 requests a minute, 14,400 a day and 16,000 input tokens a minute, per project. For
  the Gemini models, the documentation points to each project's limits in AI Studio.
- OpenRouter's free models allow 50 requests a day without bought credit.
- Mistral's free plan has no API access.

The first plan used two Gemma 4 models: `gemma-4-26b-a4b-it` for tool choice and
`gemma-4-31b-it` for answers. A test with a real key on 2026-12-13, through the whole workflow
and directly against the endpoint, found:

- Gemma 4 writes its reasoning in front of every answer, as `<thought>…</thought>`. The API
  refuses every switch for it with 400: `reasoning_effort`, a thinking budget and a thinking
  level. The output check blocked every answer as markup, although the text after the block was
  right and cited correctly.
- `gemma-4-31b-it` took 8 to 32 seconds per answer, past the web server's 30-second
  `proxy_read_timeout`. The browser got a 504, and the chat stayed busy until the API finished.
- For the same prompt, `gemma-4-26b-a4b-it` answered in about 6 seconds and
  `gemini-3.5-flash-lite` in under a second, without a reasoning block. All three answers were
  right.
- Gemma sometimes answers 503 ("high demand") on the free tier.
- Keys created in AI Studio since May 2026 are a new type, auth keys. They work on the
  compatible endpoint as `Authorization: Bearer`.

The second plan kept `gemma-4-26b-a4b-it` for answers, for their quality. Used through the web
app the same day, it failed 6 of 13 questions: 4 times Google answered 503 ("high demand")
three times in a row, and twice the answer ran past the 25-second budget. The answers that
came took 11 seconds at the median. A comparison with the same real-sized prompt and no
retries, six calls per model:

- `gemini-3.5-flash`: 6 of 6 in 1.6 to 7.1 seconds, right, in the question's language, with
  citations. Through the whole app, 12 of 12 questions got a reply: 9 right answers and 3
  correct "I don't know"s, 2 seconds to 22 seconds, one after two retries.
- `gemini-3.5-flash-lite`: 6 of 6 in about half a second, but one English question got a
  German answer without a citation.
- `gemma-4-26b-a4b-it`: 5 of 6 in 8 to 16 seconds; one 503.
- `gemini-3-flash` and `gemini-2.5-flash` are not served to this key (404). The key cannot
  list models (403), so candidates were tried by name.

The third plan answered with `gemini-3.5-flash` alone. The same afternoon its free tier ran out:
AI Studio shows 20 requests a day for it on this project, and the tests above had used them.
From then on every answer failed with 429 until midnight Pacific time. `gemini-3.5-flash-lite`
has far more requests a day (more than 100 that day without a daily limit in sight) but a
tighter limit a minute: a burst of about 24 calls in 30 seconds got 429s, which ended within
two minutes. Through the whole app, Flash-Lite with prompt v1 gave 9 right replies to 13
questions. It answered two English questions in German, and once gave an answer without a
citation, which the output check blocked. The thirteenth, a German question, was broken before
it reached the model: the French name finder took its first words for a person's name, so
masking replaced them. That is a masking issue, not a model one.

Flash-Lite's language slips were tested with four of those questions and five passages from
the German documents, each run two or three times with no retries:

- Prompt v1: 3 of 6 answers to English questions came in German.
- The rules rewritten (prompt v2, system part): 1 of 6.
- The same, with the language rule repeated after the question: 0 of 9. A German question still
  got German answers, and every answer cited its sources.

With prompt v2 and the fallback in place, the whole app was asked 16 questions while Flash was
used up, so Flash-Lite wrote every answer. All 16 got a reply in 1.1 to 1.6 seconds, each in the
language of the question: 12 right answers and 2 correct "I don't know"s. The other 2
"I don't know"s came from steps before the model: search found nothing for a Ukrainian
question, and masking broke the German question above.

## Decision

- Real runs call Google's Gemini API through its OpenAI-compatible endpoint
  (`https://generativelanguage.googleapis.com/v1beta/openai`). One adapter for OpenAI-compatible
  chat completions sits behind our own model interface, so another provider is a config change
  (base URL, key, model IDs).
- Two models, both pinned in config, each one setting away from a change (`LLM_TOOL_MODEL`,
  `LLM_ANSWER_MODEL`):
  - Tool choice: `gemini-3.5-flash-lite`. It runs once per question, plus at most two retries
    after a refused request, and answers in about a second.
  - Answers: `gemini-3.5-flash`, the larger Flash model. It was available when Gemma was not,
    answers in a few seconds, and keeps to the question's language and its sources better
    than Flash-Lite.
  - Answer fallback: `gemini-3.5-flash-lite` (`LLM_ANSWER_FALLBACK_MODEL`; empty turns it off).
    When the answer model fails, for any reason, the fallback gets the same request at once,
    with the usual retries. The main model is not retried first: a retry can wait up to
    10 seconds, and one question gets 25. The stored message names the model that wrote the
    answer, and the logs mark the fallback's calls.
- Gemma 4 stays supported, one setting away. Its reasoning block is handled in the adapter,
  which drops a reasoning block at the start of a reply unread: it is never checked,
  shown, stored or logged. A block anywhere else stays in the text, and the output check blocks
  it as markup. A block that never closes counts as a cut-off answer.
- One question gets 25 seconds for tool choice, lookup and answer together
  (`APP_ANSWER_TIMEOUT_SECONDS`), below the web server's 30-second timeout. Past that, the user
  gets "the assistant is unavailable" (503 with `Retry-After`), nothing is stored, and the chat
  is free again.
- The key is the owner's own, in the git-ignored `secrets/llm_api_key`, mounted as the Docker
  secret `app_llm_api_key`. It never enters the repository, a log or a prompt. CI needs no key.
- The simulated model is the default (`LLM_PROVIDER=simulated`). It runs the unit tests, CI, the
  smoke test and keyless demos, and nothing leaves the machine. A "fooled" variant asks for
  forbidden tools and arguments and answers with a link and a made-up source; every control must
  hold against it.
- What the adapter sends and accepts:
  - Temperature 0, an output-token cap for each purpose, and tools only on the tool-choice call.
    The answer model is refused tools in code.
  - At most two retries on 429 and 5xx, with backoff and `Retry-After` capped at 10 seconds.
  - Responses are capped at 1 MiB and must have the expected shape.
  - Logs name the purpose, model, outcome, attempts, duration and token counts, never text or
    arguments.
- Prompts are versioned files (`llm/prompts/v1/`, `v2/`), and the prompt version, provider and
  model IDs are stored with every answer. Prompt v2 is the default: its answer rules say more
  plainly to translate from the sources and to cite after every sentence, and a reminder after
  the question repeats the language rule. Small models follow the end of a request best.

## Consequences

- Google may use what is sent on the free tier to improve its products. This is acceptable only
  because all data is synthetic and questions are masked before they leave. A production rollout
  needs a paid tier with no such use, or the contract from
  [design §5](../design.md#5-where-controls-are-enforced): EU region, zero retention.
- Free-tier limits apply per project, and the daily limit resets at midnight Pacific time. A rate
  limit that outlasts the retries becomes "the assistant is busy" (503 with `Retry-After`). The
  evaluation runner (M8) has to throttle.
- Gemini Flash covers about 20 questions a day, then Flash-Lite writes the answers until
  midnight Pacific time. Each of those answers first gets a quick 429 from Flash. Flash-Lite is
  fast but weaker: with prompt v2 it kept to the question's language in the tests, but it may
  still miss an answer that Flash would give. The stored model ID shows which one answered.
- The fallback covers errors and refusals, not slowness: an answer model that takes too long
  still runs into the 25-second limit.
- The free limits of the Gemini models are not published; AI Studio shows each project's
  limits on its rate-limit page. If one runs short, `LLM_ANSWER_MODEL=gemma-4-26b-a4b-it` or
  `LLM_TOOL_MODEL=gemma-4-26b-a4b-it` moves that call to Gemma, which has published free
  limits but often answers 503 ("high demand").
- A hard question can still take about 20 seconds: one with two conflicting documents did in
  the test. The latency gate (M8) measures this against "95% within 10 seconds".
- With Gemma, dropping the reasoning block also drops a signal: an injected source that steers
  only the reasoning leaves no trace for the review queue. The answer after the block is still
  checked in full, so nothing from the reasoning reaches the user.
- `LLM_REASONING_EFFORT` is sent with both calls and stays unset: Gemma refuses every value, and
  `gemini-3.5-flash-lite` refuses `none`.
- A slow provider costs the user at most 25 seconds before a clear "try again", instead of a
  gateway error and a chat that stays busy.
- The free tier costs nothing. Token counts are still stored with every answer, for the daily
  budget alert in M7.
