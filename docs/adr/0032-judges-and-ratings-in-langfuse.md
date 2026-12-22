# 0032. Model judges and user ratings in Langfuse

- Status: Accepted (amends [ADR-0027](0027-langfuse-evaluation-runner.md): models may judge
  answers in Langfuse, as signals beside the code scores, never as gates; amends
  [ADR-0024](0024-cleaner-page-and-answer-ratings.md): a rating may also reach Langfuse)
- Date: 2026-12-21

## Context

Langfuse held evaluation runs only: 38 questions with an answer key, scored by code. Live
answers did not reach it, because the trace export of ADR-0025 was off, and nothing scored
them: a real question has no answer key. The users' thumbs up and down stayed in the app's
database, counted on the admin page, with no link to the steps and model calls of the answer.

The owner asked for Langfuse set up as it is meant to be used: live answers traced, a judge
model scoring their quality, user feedback beside them, and a way to review the bad ones.

## Decision

1. **Live traces go to Langfuse** with masked text, as ADR-0025 and ADR-0026 allow, in the
   environment `development`. Langfuse labels the answers of evaluation runs `sdk-experiment`.
2. **Ratings become scores.** With `TELEMETRY_RATINGS=true` and Langfuse as the trace receiver,
   a thumbs up or down becomes the boolean score `user_rating` (1 or 0) on the trace that
   answered: rating again replaces it, taking it back deletes it. Each turn keeps its trace ID
   for this (migration 0009). The API sends it, not the browser, so no Langfuse key reaches the
   page, with the same headers as the traces. A score holds the trace ID, a score ID made from
   the message ID, the value and the environment: no user, question or answer. A failed call is
   logged and dropped; the chat keeps the rating whatever happens.
3. **Two judges in Langfuse**, run by Langfuse on its servers, on every answer generation
   (metadata `attributes.purpose` = `answer`) in `development` and `sdk-experiment`:
   - `grounded`: an LLM-as-a-judge with written reasoning scores whether the reply's
     statements are in its sources (0, 0.5 or 1);
   - `answer-checks`: a decision model answers yes/no questions, each a score from 0 to 1:
     `missed_answer` (NO_ANSWER although the sources answer), `same_language` and `on_topic`.
   They judge the generation, not the trace: the trace's top level is the web request, with no
   text, while the generation holds the request with its sources, and the reply. Their prompts
   live in `evals/judges/`, so a change to a judge is reviewed like code.
4. **The judges use the app's Gemini key** through a Langfuse connection to Google AI Studio,
   on the owner's decision for this demo system: `gemini-3.1-flash-lite` for `grounded`, so the
   judge is not the model that writes the answers, and `gemini-decision-1` for the checks. The
   connection lists its models by name: Langfuse's default list holds models the free tier refuses,
   and then does not save. A judge sees what the model provider already got, masked.
5. **Judges are signals, not gates.** The release gates stay with code (ADR-0027). How
   they compared with the code scores is below.
6. **Review in Langfuse**: score configs for every score above and for a reviewer's verdict, a
   queue for answers a user or judge flagged, and a dashboard of the scores over time. An answer
   that turns out wrong becomes a question in `evals/answers/questions.yaml`, so every later
   run checks it.

## How the judges compared

On 2026-12-22 they were run on 42 stored answers: 38 from the evaluation run `answer-fix-real-2`
and 4 live ones. `answer-checks` judged all 42. `grounded` had judged 37 when this was written; the
free tier's limit per minute delayed the rest.

- `missed_answer`: 0.86 for the one known missed answer (the bronze horse's temperature, asked
  after another topic), at most 0.31 for the 10 other refusals and at most 0.08 for the 31 written
  answers. 0.5 separates them, but on a single real miss.
- `same_language` and `on_topic`: 0.91 or more everywhere. No wrong-language or off-topic reply
  was among them, so nothing shows yet that they catch one.
- `grounded`: 1 for 36 of 37. The other is the same missed answer, scored 0 although the prompt
  gives every refusal 1, with a reason that says all statements are supported: a mistake of the
  judge, so read the reply before believing a single low score. The code scores have no
  measure of their own for invented statements, so six falsified replies were given to the same
  model and prompt outside Langfuse: five wrong ones scored 0, and a right one with an invented
  detail 0.5.
- `uk-ask-exhibit-weight`, which the code scores mark wrong, gets no warning (0.09): the assistant
  should have asked for the exhibit's ID, and no judge checks that.

## Consequences

- Langfuse shows each live answer with its steps, prompts, replies, judge scores with reasons
  and the user's rating, and can filter, queue and chart them.
- Every answer costs two more requests to the model provider: one for `grounded`, one for the
  checks. Free quotas count per model, so they leave the answer model's alone; turning the rule
  off in Langfuse stops them.
- Langfuse Cloud holds the Gemini key of the connection, and every trace of the API, not only
  questions: sign-ins and chat lists are traces too, without text.
- A rating made while traces were not exported has no trace and stays in the chat only.
