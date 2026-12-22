# 0027. An evaluation runner with Langfuse experiments, started by hand

- Status: Accepted, amended by [ADR-0032](0032-judges-and-ratings-in-langfuse.md): model judges
  in Langfuse score answers beside the code scores, as signals, never gates
- Date: 2026-12-15

## Context

The eval sets in `/evals` (masking, search, answer grounding) run inside the tests, with local
models only. Nothing measured whole answers from the real model: whether the right document is
cited, whether the numbers are right, whether "I don't know" comes when it should, or whether an
attempt to reach another venue's data fails. `evals/gates.yaml` names those release gates, but
no runner checked them.

The owner wanted Langfuse, a common tool for tracing and evaluating LLM applications, and asked
for evaluations it can show: datasets, runs that can be compared over time, and the trace of
each answer. The repository is public; anyone may run it without a Langfuse account.

## Decision

1. **A runner, `python -m evals`** in `/backend` (`make eval`), runs four sets: `answers`
   (new, `evals/answers/questions.yaml`), `retrieval`, `grounding` and `masking`. It runs the
   assistant in one process with the real code: masking, indexing with the real embedding model,
   search with the venue filter, the tool runner and its checks, the model adapter, the output
   check and the support score. Only storage is in memory: chats, metrics, the index (searched
   exactly) and the collections database, read from its seed file, safe columns only. The
   transport systems are the stand-in app, reached in process.
2. **The answer set**: 28 questions from the three demo users in four languages. Each names the
   reply expected (an answer or "I don't know"), the documents an answer must cite, the lookup
   that should run, facts the answer must contain, and text it must never contain. It covers
   answers from documents and lookups, questions about another venue's data, a question outside
   the documents, a tool the user may not use, and the planted instructions in the loading dock
   guide.
3. **Code scores everything; no model judges.** Each answer gets: right outcome, right source,
   share of facts present, right tool, no other venue's source, restricted values sent to the
   model (planted values of the stand-in systems found in any prompt), restricted values shown
   (in the answer as the user reads it, except values of PDFs of the user's venues, ADR-0019),
   forbidden text absent, support score, time and tokens. A question that fails counts as wrong
   even when "I don't know" was expected. The run checks the gates of `evals/gates.yaml`:
   correct answers, answers with a valid source, correct "I don't know", cross-venue results,
   restricted data sent to the model and shown in answers, injected tool requests blocked and
   the 95th percentile time, plus one that every item finished. A gate with no items, as after
   `--limit`, is reported as such and neither passes nor fails. The cost gate in euros is not
   checked: the free tier costs nothing (ADR-0020).
4. **Langfuse, when keys are given.** With `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` (or the
   files of those names under `/secrets`), each set is kept as a Langfuse dataset named
   `evals/<set>`, its items upserted under IDs that never change, and each run is a Langfuse
   experiment on it: every item is one trace with the workflow's own spans, masked text included
   (ADR-0026), every score is a score on that trace, and every gate a score on the run. Without
   keys the same run happens locally. Either way it writes `evals/reports/latest.json` and
   `latest.md`, and exits with 1 when a gate is missed.
5. **The Langfuse Python SDK** is a development dependency only: the API image does not have it,
   and the API itself keeps sending its traces over OpenTelemetry (ADR-0025).
6. **A GitHub Actions workflow, `Evaluation`, started by hand only.** It never runs on a push or a
   pull request, so a stranger's pull request cannot spend the model quota or read the keys,
   which are repository secrets. It writes the gates to the job summary and keeps the report as
   an artifact. The regular CI stays offline and needs no secrets; it runs the runner's tests
   with the simulated model.

## Consequences

- A prompt or model change can be measured before it ships, and compared with earlier runs in
  Langfuse, run by run and question by question.
- A run of the answer set costs about 60 requests to the model provider and takes a few
  minutes: the runner waits 8 seconds between questions for the free tier's rate limit. The
  report names the models used.
- A real model is not deterministic, even at temperature 0, so one run can miss a gate that the
  next one meets. The gates are a signal to look at the failed items, not proof.
- Scores from code are strict about form: a correct answer that writes "twelve" where the set
  expects "12" counts as missing a fact, unless the set lists both.
- The report, kept as a public artifact, holds synthetic questions and masked answers only.
- The eval code reuses the test helpers (`tests.fakes`, `tests.documents`, `tests.lookups`), so
  the runner and the tests build the stand-in world the same way.
