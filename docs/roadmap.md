# Roadmap

Each milestone ends with every check passing locally and in CI.

| | Milestone | Scope | Status |
| --- | --- | --- | --- |
| M0 | Foundations | Repository layout, backend and frontend scaffolds, Compose skeleton, CI, secret scanning, docs and decision records | Done |
| M1 | Existing-system stand-ins | Keycloak realm with demo users; exhibits database with a read-only role; transport and other lookup APIs in varied record shapes; document store with versions and approval status; synthetic PDF generator (EN/UK/DE/FR, several layouts, versions, conflicting documents, a secret document type, an injected PDF, canary values); stack smoke test | Done |
| M2 | Login | OIDC login through the backend, server-side sessions, venues and tools from SSO groups, CSRF protection | Done |
| M3 | Ingestion | PDF extraction, hidden-text stripping, injection flags, Presidio masking with valuation recognizers, topic chunking, local embeddings, pgvector, newest-approved selection, index versions | Done |
| M4 | Tools | Tool registry, strict argument schemas, the code check, read-only executors (SQL and REST), safe-field filters per record shape, calculations | Done |
| M5 | Workflow | Input cleaning and placeholders, retrieval, tool choice, answer writing, output check, sources and "I don't know"; values masked in PDFs shown to their readers ([ADR-0019](adr/0019-document-values-back-to-readers.md)); adapter for the Gemini API (Gemini Flash-Lite and Flash, with Flash-Lite as answer fallback; Gemma 4 also works) and simulated model | Done |
| M6 | Web app | Login and a minimal chat page: the latest chat or a new one, plain-text answers with source links, English labels, component tests; no thumbs-down and no browser tests ([ADR-0018](adr/0018-minimal-chat-page.md)) | Done |
| M7 | Metrics | Step times, outcomes, "I don't know" rate, model requests and tokens per question in Postgres; a full-width admin page in the web app for a `/roles/admin` SSO group, with filters, charts, a paged question list and a CSV export; Gemini Flash rests after a 429 until Google's wait has passed ([ADR-0020](adr/0020-own-metrics-and-admin-page.md)) | Done |
| M7+ | Source excerpts | Sentence offsets in the index, sentence citations (prompt v3), per-part checks of numbers, placeholders and quotes, exact excerpts with page links under each part of an answer, a support score on the admin page, a grounding evaluation set ([ADR-0021](adr/0021-sentence-citations-and-source-excerpts.md)) | Done |
| M7+ | Chat list and own numbers | A sidebar with the user's chats, "My stats" and, for admins, the dashboard, each page at its own address; admins with venues through SSO groups, who start chats over chosen venues; each user's own questions, "I don't know" rate, answer times and tokens from their chats ([ADR-0023](adr/0023-chat-history-venue-choice-and-own-stats.md)) | Done |
| M7+ | Cleaner page and ratings | A sidebar that closes to a rail of icons and opens as a drawer on phones, the account and "Sign out" at its bottom; admins choose venues under the question box; icon buttons with tooltips; light and dark themes and the Inter typeface; copy, thumb up and thumb down under each answer, counted on the dashboard ([ADR-0024](adr/0024-cleaner-page-and-answer-ratings.md)) | Done |
| M7+ | Optional log and trace export | Logs and one trace per request, with spans per workflow step and model call, sent over OpenTelemetry to a system the operator connects; off by default, no user text ([ADR-0025](adr/0025-optional-opentelemetry-export.md)) | Done |
| v2 | LangGraph | Questions as a graph with saved, sealed steps: PDF search beside the lookup, questions that continue after a restart, live progress on the page, a pause that asks for a missing ID (prompt v5); the worker's sync as a graph that indexes several documents at once ([ADR-0030](adr/0030-langgraph-question-workflow.md)) | Done |
| v2 | Judges and ratings in Langfuse | A user's thumbs up or down as a score on the answer's trace, two model judges on every written answer as signals beside the code scores, a review queue and a dashboard; optional, off by default ([ADR-0032](adr/0032-judges-and-ratings-in-langfuse.md)) | Done |
| M8 | Release gates | Evaluation sets in four languages, gate runner on [`evals/gates.yaml`](../evals/gates.yaml), security suite in CI, demo walkthrough | Not planned for now |

On 2026-12-13 the owner narrowed the remaining work to the metrics and the admin page. Not
planned for now: the egress proxy ([ADR-0017](adr/0017-direct-outbound-until-egress-proxy.md)
stays in force), a Grafana dashboard, the daily budget alert, a 30-day retention job, the
rollback runbook and M8.

## Definition of done for v1

`make up` starts everything. Demo users log in, ask in English, Ukrainian, German or French, and
get answers with sources from their own venues only. The security gates pass at 100% in CI, and an
evaluation report shows the correctness, cost and latency gates. The last two wait for M8.
