# Architecture decision records

One file per decision: context, decision, consequences. Records 0001 to 0005 restate decisions from
the original [design](../design.md); 0006 onwards were made while building v1.

| # | Decision | Status |
| --- | --- | --- |
| [0001](0001-fixed-workflow-over-agent.md) | A fixed workflow, not an autonomous agent | Accepted |
| [0002](0002-rag-for-pdfs-live-tools-for-records.md) | RAG for handling PDFs, live read-only tools for records | Accepted |
| [0003](0003-controls-in-code-not-prompts.md) | Security controls live in code and infrastructure, never in prompts | Accepted |
| [0004](0004-no-agent-framework.md) | No agent framework | Replaced by 0030 |
| [0005](0005-no-mcp-in-v1.md) | No MCP in v1 | Accepted |
| [0006](0006-no-per-tool-approval-click.md) | No per-tool approval click | Accepted |
| [0007](0007-pdf-search-outside-tool-choice.md) | PDF search runs outside the model's tool choice | Accepted |
| [0008](0008-llm-provider.md) | Free GitHub Models for real runs, a simulated model for tests | Superseded by 0016 |
| [0009](0009-local-multilingual-embeddings.md) | Local multilingual embeddings | Accepted |
| [0010](0010-mask-then-chunk-by-topic.md) | Mask first, then chunk by topic | Accepted, amended by 0019 |
| [0011](0011-mock-systems-varied-record-shapes.md) | Stand-in lookup APIs with varied record shapes | Accepted |
| [0012](0012-login-through-the-backend.md) | Login through the backend, with server-side sessions | Accepted |
| [0013](0013-e5-small-int8-and-index-versions.md) | multilingual-e5-small in int8, and versioned search indexes | Accepted |
| [0014](0014-newest-approved-and-fail-closed.md) | Index only the newest approved version, and fail closed | Accepted |
| [0015](0015-tool-layer.md) | The tool layer: a registry, the code check, and read-only lookups by ID | Accepted, amended by 0029 |
| [0016](0016-gemini-free-tier-models.md) | The Gemini API free tier: Gemini Flash-Lite picks tools, Gemini Flash answers with Flash-Lite as fallback; a simulated model for tests | Accepted, amended by 0028 and 0029 |
| [0017](0017-direct-outbound-until-egress-proxy.md) | Direct outbound access for the API until the egress proxy (M7) | Accepted, interim |
| [0018](0018-minimal-chat-page.md) | A minimal chat page for v1: English labels, no thumbs-down, no browser tests | Accepted, amended by 0022, 0023 and 0024 |
| [0019](0019-document-values-back-to-readers.md) | Values masked out of PDFs come back to their readers | Accepted |
| [0020](0020-own-metrics-and-admin-page.md) | Own metrics tables and an admin page; Gemini Flash rests after its quota runs out | Accepted, amended by 0023, 0024, 0025 and 0028 |
| [0021](0021-sentence-citations-and-source-excerpts.md) | Sentence citations: the server shows the exact source sentences under each part of an answer and checks numbers, placeholders and quotes against them | Accepted, amended by 0031 |
| [0022](0022-question-language-guess.md) | A guess of the question's language from its common words: masking drops names that the question's own grammar sees as common words, and "I don't know" follows the question | Accepted |
| [0023](0023-chat-history-venue-choice-and-own-stats.md) | A chat list beside the chat, admins who chat over chosen venues, and each user's own numbers from their chats | Accepted, amended by 0024 |
| [0024](0024-cleaner-page-and-answer-ratings.md) | A cleaner page: a sidebar that closes to a rail, venues chosen under the question box, icon buttons, a light and dark theme, and thumbs up or down on answers | Accepted, amended by 0032 |
| [0025](0025-optional-opentelemetry-export.md) | An optional OpenTelemetry export of logs and traces to a system of the operator's choice, without any user text | Accepted, amended by 0026 |
| [0026](0026-masked-text-in-traces.md) | Masked text in traces, when the operator turns it on: what the model provider gets, nothing more | Accepted |
| [0027](0027-langfuse-evaluation-runner.md) | An evaluation runner with Langfuse experiments: whole answers from the real model, scored by code, started by hand | Accepted, amended by 0032 |
| [0028](0028-flash-lite-answers.md) | Gemini Flash-Lite writes the answers; no fallback by default | Accepted |
| [0029](0029-fixes-from-the-first-answer-evaluation.md) | Fixes from the first answer evaluation: no answer from a missing record, only IDs the conversation names, prompt v4, thought signatures, a shorter tool-choice timeout | Accepted |
| [0030](0030-langgraph-question-workflow.md) | Questions and indexing on LangGraph: fixed graphs, the PDF search beside the lookup, a pause for a missing ID, LangSmith off | Accepted |
| [0031](0031-made-up-tags-in-answers.md) | Made-up tags in answers about records: any bracketed text must stand in its source, clearer rules in prompt v5 | Accepted |
| [0032](0032-judges-and-ratings-in-langfuse.md) | Model judges and user ratings in Langfuse: live traces, ratings as scores, two judges as signals, a review queue | Accepted |
