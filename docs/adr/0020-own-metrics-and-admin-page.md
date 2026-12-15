# 0020. Own metrics tables and an admin page; Gemini Flash rests after its quota runs out

- Status: Accepted (narrows the original design's monitoring, section 8), amended by
  [ADR-0023](0023-chat-history-venue-choice-and-own-stats.md): the admin also has venues and chats;
  by [ADR-0024](0024-cleaner-page-and-answer-ratings.md): the dashboard counts answer ratings;
  and by [ADR-0025](0025-optional-opentelemetry-export.md): logs and traces may be exported to a
  system the operator connects
- Date: 2026-12-13

## Context

The owner asked for a dashboard for an admin user: how long each step of a question takes, the
"I don't know" rate, and how many model requests and tokens each question uses. They also asked
why one question made four requests to the model provider.

The logs showed three requests per question, not four:

1. Tool choice on Gemini Flash-Lite, about 0.5 seconds.
2. The answer on Gemini Flash, refused at once with 429: the free tier allows 20 Flash requests
   a day per project, and they were used up. Google's error body says when to come back, as a
   `google.rpc.RetryInfo` `retryDelay` such as `46774s`, about 13 hours. It sends no
   `Retry-After` header.
3. The answer on the fallback, Gemini Flash-Lite, about 0.7 seconds.

Before the fallback was added, a 429 from Flash was retried twice, which made four. A refused tool
request still adds one: the model is asked again.

Free remote options were compared: Grafana Cloud's free tier, New Relic's free tier and a
self-hosted Grafana stack. Each needs a new outbound destination or new services to run, and
the API may only reach the model provider ([ADR-0017](0017-direct-outbound-until-egress-proxy.md)).
The owner chose an own, simple store and page instead, and token usage instead of money: the
free tier costs nothing, and a paid-tier price would only be a guess.

The owner also narrowed the remaining work. The egress proxy, the daily budget alert, the
retention job, the rollback runbook and the release-gate milestone are not planned for now.

## Decision

1. **Two tables in Postgres**, added by migration 0005:
   - `app.question_metrics`: one row per question, with its venues, outcome (answered, no
     answer, blocked or failed), a short reason code, the time of each step in milliseconds, the
     total time, the number of passages, the lookup tool used and the tokens.
   - `app.model_calls`: one row per model request of a question: purpose, model, outcome, HTTP
     status, attempts, duration, tokens and whether the fallback answered.

   The rows hold codes, counts and durations only: no question or answer text, no user. The
   database checks the codes, so text cannot land in them by mistake.
2. **The steps timed** are those of a question: clean (masking and history), search, tool choice,
   lookup, answer, check and store, plus the total. A question that fails is saved too, with the
   steps it reached. Saving metrics never costs an answer: a failure is logged and skipped.
3. **The admin page** is part of the existing web app and uses the full width of the window. One
   row of filters scopes everything below it: the last 24 hours (by the hour) or 7, 30 or 90
   days (by the day), a venue and an outcome. Three tabs:
   - *Overview*: totals, the "I don't know" rate, average and 95th percentile time, tokens;
     questions per hour or day by outcome; the time of each step; today's requests against each
     model's free daily limit (the free tier's day starts at midnight Pacific time); questions
     by venue; why questions were blocked or failed; and the slowest questions.
   - *Questions*: every question the filters select, page by page, newest, oldest, slowest,
     fastest or most tokens first. A row opens its step times and its model calls in order.
   - *Models*: requests, 429s, skipped requests, fallback answers and tokens per model and per
     day.

   The charts are small SVG and HTML drawings in the app, no chart library. Each has a legend,
   values on hover and keyboard focus, and the same numbers in a table. The page can refresh
   itself every 30 seconds. A CSV export (`GET /api/admin/questions.csv`) holds the same columns
   as the question list: codes, counts and times, no text. A cell that a spreadsheet would read
   as a formula is prefixed with `'`.
4. **The "I don't know" rate** is the share of replies that told the user "I don't know": the
   model said so, or the output check blocked the answer. Failed questions got no reply and are
   counted apart.
5. **Admins come from the SSO**, as venues and tools do: a `/roles/admin` group gives the
   `admin` role, kept in the session. The demo realm has a new user, `admin`, in that group only:
   no venues, no tools, so no chat. The admin endpoints answer 403 to everyone else.
6. **Gemini Flash rests after a 429.** The adapter reads the wait from the `Retry-After` header
   or from Google's `retryDelay`, and sends answers straight to the fallback until that time has
   passed (one minute when no wait is given, at most 24 hours). Tool choice still runs for every
   question. A wait longer than 10 seconds is not retried within the question. Skipped requests
   are recorded with the outcome `skipped`, so the page shows them.
7. **Daily limits are a setting**: `APP_LLM_DAILY_REQUEST_LIMITS`, a JSON object of model and
   requests a day, by default 20 for `gemini-3.5-flash`. The page counts requests, so retries
   count, as they do for Google.

## Consequences

- The question from the owner has its answer on the page: each question's model calls are
  listed, with the outcome of each.
- While Flash has no free requests left, a question makes two model requests instead of three,
  and skips a refused request that took about 0.1 seconds.
- No new service, outbound destination or dependency. The metrics live in the assistant's
  database. They have no retention job yet and grow by one small row per question and one per
  model request.
- Money is not shown. Moving to a paid tier would need prices per model and a budget alert,
  which section 8 of the design still lists.
- The page counts the requests this deployment made. Other users of the same Google project
  share its quota, so the provider may refuse before the page shows 20 of 20.
- An admin sees counts across all venues but no text and no user, and has no chat.
