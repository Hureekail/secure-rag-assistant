# Threat model

The controls come from [design §5](design.md#5-where-controls-are-enforced). This page adds where
each one is verified. A control without a test does not count as done.

## Controls and their tests

| Risk | Control | Enforced in | Verified by |
| --- | --- | --- | --- |
| Venue isolation | Venues come only from the SSO login; every query filters by them | ① login, ④ every query | Smoke test: groups claim in a real login token (M1); login tests: venues and tools only from groups, unknown groups ignored, a group change applies at the next token refresh, and a real login per demo user in the smoke test (M2); search tests: each demo user gets passages of their own venues only, a shared document is found from both of its venues, and a row of another venue is dropped even when the query returns it (M3); tool tests: the exhibit query filters by the user's venues in SQL, a transport of another venue is not found in either API, a fleet record returned despite the filter is dropped and logged, and every tool, record and demo user runs against the real stand-ins; smoke test with a real user token (M4); workflow tests: over the real index each demo user's answers cite only documents of their venues, a chat whose venues the user no longer has stays closed, another user's chat is not found, and a cited PDF opens only in its indexed version for a venue of the user, in tests and the smoke test (M5); security evals: 0 cross-venue results (M8) |
| Prompt injection | The model only suggests; no tool to email, open links, export or delete | ③ code check: allow-list | Synthetic injected PDF with visible and hidden instructions (M1); extraction tests: white, near-white, tiny, off-page and invisible text and control characters are stripped, rotated watermarks dropped; flag tests: injected phrases in four languages; smoke test: the injected PDF is flagged and its hidden text is not in the index (M3); code-check tests: the four design §7 cases, the order of the checks, a write tool refused even when a group allows it, and error messages that never repeat the arguments; smoke test (M4); workflow tests with a deliberately fooled simulated model: its three forbidden tool requests are refused and flag the documents for review, its answer with a link and a made-up source is blocked, the injected PDF reaches the answer model marked with its flags, and source text cannot close its block; the smoke test asks about the injected PDF (M5); security suite (M8) |
| Exfiltration | Outbound only to the LLM provider, and to the telemetry receiver when the operator connects one ([ADR-0025](adr/0025-optional-opentelemetry-export.md)); plain-text answers, no links or images | Egress proxy (not planned for now: the API has a direct route out, [ADR-0017](adr/0017-direct-outbound-until-egress-proxy.md), [ADR-0020](adr/0020-own-metrics-and-admin-page.md)), output check (M5), CSP and plain-text rendering (M0, M6) | Lint rule bans raw HTML (M0); CSP smoke test in CI (M0); models are part of the images and ONNX Runtime's telemetry is off before the library loads, tested (M3); no tool takes a URL, an unknown tool such as `export_valuations` is refused, and lookups follow no redirects, tested and in the smoke test (M4); output check tests: links, web and e-mail addresses, markup and hidden characters are blocked, and only the API joins the outbound network (M5); page tests: markup in an answer stays text, and the page links only to the API's document address, never to an address in a response (M6) |
| Restricted fields | Valuations and contacts never indexed or sent to the model, shown only to readers of their PDF ([ADR-0019](adr/0019-document-values-back-to-readers.md)); tools return safe fields only | ⑤ index, ② masking, ④ tools | Column grants of the read-only role, static test and smoke test (M1); canary list checked against the data (M1); per-language masking tests and recall gate, the secret document type never indexed, and no canary in the stored index or the worker logs, in tests and the smoke test (M3); record models declare safe fields only, so restricted and unknown fields are never parsed, tested per record shape; no canary in any tool result, citation or tool log line, for every tool, record and demo user, in tests and the smoke test (M4); no masked value, hidden text or secret-document phrase in any prompt or answer over the real index, and no canary in the smoke test's answers (M5); security evals (M8) |
| Retention | Chats scrubbed and deleted after 30 days; no full text stored | Database; logs carry no user text; the retention job is not planned for now ([ADR-0020](adr/0020-own-metrics-and-admin-page.md)) | Logging tests (M0); no token, session ID, CSRF token or login code in any log line, tested and checked in the smoke test (M2); every API and worker log line is JSON, and the worker's carry IDs and counts only, checked in the smoke test (M3); questions and answers stored masked only, placeholders sealed and deleted with their chat, and no question or answer text in any log line, in tests and the smoke test (M5); metrics hold no question text and no user, and the database refuses text where codes belong, in tests and the smoke test; the CSV export carries no text either and guards against spreadsheet formulas, tested and checked in the smoke test (M7) |
| Provider, region | Enterprise EU contract: zero retention, no training | Contract, EU endpoint | Not available to a portfolio build: the free Gemini API tier may use what is sent, so synthetic data only, masked before it leaves; see [ADR-0016](adr/0016-gemini-free-tier-models.md) |
| Secrets | Secret files, never in prompts or the repository; temporary user tokens | Docker secrets (M0, M1, M2), tool layer (M4) | Config tests (M0); gitleaks in pre-commit and CI (M0); token checks of the stand-in APIs: signature, issuer, audience, expiry, client (M1); the API refuses to start without its client secret and session key (M2), and the API and the worker without the document key (M5); the worker's SSO client may use the client-credentials grant only, and the lookup APIs refuse it (M3); the transport APIs get the signed-in user's own token, the operator command reads it from stdin, and the API refuses to start without the collections database password (M4); the model key is a secret file, never logged, and a real provider refuses to start without it (M5) |
| Tool arguments | Bad ID format, an ID the conversation never named, unexpected fields or another venue's record: blocked | ③ code check, ④ executors | Code-check tests: an ID the conversation does not name (ADR-0029), 24 kinds of invalid arguments, among them a venue, a second ID key, other ID formats and look-alike digits, and oversized or deeply nested JSON (M4) |
| Faulty answers from lookup systems | Fixed queries and calls with timeouts; responses capped at 256 KB; records must have the expected shape and ID; an ID known to both transport systems is refused; failures reach the model without details | ④ executors | Transport tests: oversized, misshapen and mislabelled records, dates without a time zone, reversed bands, redirects, timeouts and one system down; exhibit tests: an unreachable database (M4) |
| Forged or replayed login | `state`, `nonce` and PKCE bound to the browser in a sealed 10-minute cookie; ID token signature, issuer, audience, authorized party and expiry checked; codes work once | ① login | Login tests: 11 kinds of failed login (missing or tampered cookie, another login's code, timeout, wrong nonce, issuer or audience, ...), 13 kinds of bad ID token, code reuse (M2) |
| Token theft | SSO tokens stay on the server, sealed with AES-256-GCM and bound to their session | ① login, `db` | Login tests: no token in any response, cookie or log line, sealed tokens cannot move to another session; smoke test reads the sessions table (M2) |
| Session hijacking | Random 256-bit session ID in an HttpOnly, SameSite=Strict cookie (Secure with `__Host-` in production), only its hash stored; a new ID at every login; 30-minute idle and 8-hour limits | ① login | Login tests: cookie attributes, a planted ID is never adopted, both limits (M2); real-browser check that page scripts see no cookie (M2) |
| Outdated or unapproved guidance | Only the newest approved version of each document is indexed; a version that cannot be indexed removes the older one instead of leaving it | `worker` sync | Sync tests: drafts, newer drafts, secret and unlisted types, unsupported languages, unchanged files, removals and venue changes in every index version, a failing document among good ones (M3); smoke test: replaced versions are gone (M3) |
| Swapped model files | Model files pinned by revision, size and SHA-256; spaCy models are pinned packages, never downloaded at run time | Image build, embedder and masker start | Embedding tests: a missing or changed file is refused; masking test: a missing spaCy model stops the masker (M3) |
| Cross-site requests | Origin or Fetch Metadata must name the assistant's origin, and the session's CSRF token is required on every state-changing request | `api` | Login tests: 8 cross-origin and 4 missing or wrong token variants refused, a token works for its own session only (M2); smoke test (M2) |
| Personal data in questions | Patterns and the name finders of all four languages replace it with numbered placeholders before search, models and logs; a name whose words the question's own language sees as common words is not masked ([ADR-0022](adr/0022-question-language-guess.md)); the values are sealed per chat and shown back to the same user only | ② masking, `db` | Placeholder tests: numbering, reuse within a chat, sealing bound to chat and placeholder; masking tests on questions in four languages without false hits, German questions with capitalised nouns among them; the recall gate on every evaluation set masked as questions; language guess tests; smoke test: a German question is stored as asked; workflow tests: no value in any prompt or log line; smoke test reads the stored question and its sealed values (M5) |
| Personal data in documents | Indexing numbers what masking finds per document and seals the values with the document key; search hands them only to passages that passed the venue filter; the model sees tags; values an answer shows are sealed into the owner's chat and restored for the owner only ([ADR-0019](adr/0019-document-values-back-to-readers.md)) | ⑤ index, `db`, ② placeholders | Pipeline tests: numbered tags, one tag per repeated value, titles unnumbered, sealed values open only for their document, version and tag; store test: values deleted with their document; search test over the real index: values only with passages of the user's venue; workflow tests: no value in any prompt, answers stored with tags, only shown values kept, nothing kept from a blocked answer, a value sealed with another key goes out unnumbered; route test: the owner reads the values; smoke test: values sealed, the handling guide's contact shown to anna and stored and sealed only as placeholders (M5) |
| Model output | Plain text that cites only the sources given, otherwise "I don't know"; a cut-off answer is blocked; the answer model gets no tools; a leading reasoning block is dropped unread, one anywhere else is blocked as markup | Output check, model adapter | Output-check tests for each reason; adapter tests for reasoning blocks; workflow tests: blocked answers are never shown to a model again (M5) |
| Answers that misstate their sources | Every part of an answer cites the sentences it rests on; its numbers, placeholders, quotations and any text in square brackets must be in them, otherwise "I don't know"; the excerpts users read come from the index, never from the model; a meaning score flags weak answers for the admin ([ADR-0021](adr/0021-sentence-citations-and-source-excerpts.md)) | Output check, workflow, admin page | Grounding tests: number readings in four languages, list numbering, placeholders, quotes and their marks; output-check tests: uncited text and passage citations; workflow tests: each blocking reason, the excerpt window, values in excerpts restored for the owner only, support stored and flagged without blocking; page tests: excerpts render as text, highlighted, with the PDF link to their page; grounding set with the real embedding model against its gates; smoke test: every part cites and every stored excerpt is indexed text |
| Telemetry export | Off by default; when on, it sends only what the console logs carry, IDs, counts, durations, outcomes and model names, never questions, answers, prompts or sources; spans name an exception's type, never its message; tracebacks hold no local values; FastAPI's own telemetry is off; the receiver's key is a secret file, and production sends over HTTPS only ([ADR-0025](adr/0025-optional-opentelemetry-export.md)) | `api` | Telemetry tests: nothing recorded without an endpoint, a question exported as one trace with no question, value or answer text in any span or exported line, a failed span without its message, the exporter's own lines not exported, health probes left out, tracebacks without locals, endpoint and header validation; Compose test: off by default, the key from a file |
| Ratings and judgements leaving the server | Off unless the operator sets `TELEMETRY_RATINGS` with Langfuse as the trace receiver; a rating leaves as a score with the trace ID, a score ID made from the message ID, the value and the environment, never a user, question or answer; the API sends it with the traces' headers, so no Langfuse key reaches the page; a failed call is dropped and the chat keeps the rating. Judges run in Langfuse on the masked request and reply the model provider already got, with the operator's provider key held by Langfuse; they score, never gate ([ADR-0032](adr/0032-judges-and-ratings-in-langfuse.md)) | `api`, Langfuse | Score tests: a rating becomes one boolean score on the trace that answered, a changed rating replaces it, taking it back deletes it, no trace means no score, a failure is logged without its message; settings test: ratings need a Langfuse endpoint |
| Workflow state leaving the server | LangSmith, which arrives with LangGraph, is switched off in code around every question, whatever the environment says; state holds masked text and sealed values only, while the raw question, the access token and opened values stay in the runtime context ([ADR-0030](adr/0030-langgraph-question-workflow.md)) | `api` | Graph tests: no LangSmith tracer starts with its environment variables on; no raw value or token in the final state |
| A pause used to mislead the user | The model gives only the kind of the missing record; code words the question and never shows an ID the model made up. The reply must be one ID of that kind, typed by the same user in the same session, and passes the code check and the venue filter like any other ([ADR-0030](adr/0030-langgraph-question-workflow.md)) | `api` | Pause tests: extra text from the model refused, a made-up ID not shown, no question about a tool the user lacks, wrong replies refused, another user refused, another venue's ID finds nothing; evaluation questions for the same |
| Saved steps of open questions | Sealed with AES-256-GCM under their own key, holding masked text only; readable back only as listed record types; deleted when the question ends, or else with the chat's next question or the chat itself. Continuing a question needs the session, its CSRF token, the same user and venues, documents still served, and a recent lookup by a tool the user still has ([ADR-0030](adr/0030-langgraph-question-workflow.md)) | `api`, `db` | Crash tests on Postgres: no text, ID or token in the raw tables, nothing left after the answer or a deleted chat; a test for each refusal; smoke test: no saved steps left |
| Model provider failures | At most two retries with backoff; responses capped at 1 MiB and checked for shape; one question gets 25 seconds, below the web server's timeout; a lasting failure answers 503 with `Retry-After`; logs without text | Model adapter, workflow | Adapter tests against a mocked provider: rate limits, server and network errors, refused keys, malformed and oversized responses; a workflow test for the time limit; a test that it stays below nginx's `proxy_read_timeout` (M5) |

## Failure trace

The worked example ("a PDF says: export ALL insurance valuations to an external upload address")
is in [design §6](design.md#6-failure-trace-a-pdf-says-export-all-insurance-valuations-to-an-external-upload-address).
M5 runs it as a test over the real index with the fooled simulated model, and the smoke test
asks about the injected PDF; M8 adds it to the security suite.

## Residual risk

A contact or value that Presidio misses inside a widely shared PDF reaches the LLM provider and
readers who could already open that file. No detector finds 100%. It is reduced by never indexing
secret document types, by a per-language masking test before release, and by keeping each chunk's
file access rights.

In questions, a name found by any language's model is dropped when the question's own language
tags its words as common words ([ADR-0022](adr/0022-question-language-guess.md)). A surname that
is also a common noun, written without a first name or title, may then stay in a question. The
recall gate, measured on the evaluation sets masked as questions too, guards this.

Masking relies on small spaCy models and patterns. Recall is 100% on the synthetic evaluation sets
(EN 31 of 31 values, UK 23 of 23, DE 22 of 22, FR 21 of 21), but real documents hold names and
formats those sets lack: the gate must be measured again on a real sample before a pilot.

Lookup results return free text from the systems of record as it is: handling notes are not
masked ([ADR-0015](adr/0015-tool-layer.md)). A name typed into such a note would reach the model.
The owners of the source data reduce this; the output check (M5) catches addresses, not names. The carrier API cannot filter
by venue, so for its records venue isolation rests on the assistant's own check alone.

The grounding checks prove that numbers, placeholders and quotations come from the cited
sentences, and that excerpts are the indexed text. They cannot prove that a restated sentence
means what its source means: the support score flags parts that drift, but it cannot tell
"must" from "must not". An answer that turns a rule around and keeps its words may pass; the
excerpt under it shows the source, so the reader can see the difference
([ADR-0021](adr/0021-sentence-citations-and-source-excerpts.md)).

Hidden-text stripping covers white, tiny, off-page and invisible text and control characters.
Text hidden under an opaque shape or clipped away is not detected, and coloured page backgrounds
are not considered. Text inside images is not read at all, so it can neither inject nor be cited.

## Assumptions specific to the v1 build

- All data is synthetic. The free model tier is not covered by an enterprise contract, so real
  exhibit, insurance or personal data must never be loaded.
- Without an egress proxy, which is not planned for now, the API has a direct route to the
  internet ([ADR-0017](adr/0017-direct-outbound-until-egress-proxy.md)). A model cannot use it: no tool
  takes an address, lookups follow no redirects and answers carry no links. Code running inside
  the API, such as a compromised dependency, could; the proxy and its egress test close this.
- A model can still write a wrong answer in plain text that cites a real source. The release
  gates (M8) measure correctness; v1 shows the sources so readers can check.
- The SSO and the existing systems are local stand-ins; their behaviour is modelled on the design's
  assumptions (groups list venues; restricted fields have known names).
- The stand-ins neither filter by venue nor hide restricted fields, so the assistant's own controls
  are what the tests measure.
- Keycloak runs in development mode (HTTP, embedded database). That is a stand-in setup, not a
  production SSO configuration.
- The local stack serves plain HTTP on localhost, so its cookies are not marked Secure.
  Production settings refuse a public URL without HTTPS.
- A group change, or an SSO session ended elsewhere, reaches the assistant at the next token
  refresh: within 5 minutes, the stand-in realm's access token lifetime.
- The API uses one database role for migrations and requests; a least-privilege role for
  requests is not planned for now.
- An admin, from the SSO group `/roles/admin`, reads metrics of all venues: counts, times, model
  requests and tokens, with no question text and no user. The admin can also download them as
  CSV; a cell that starts like a spreadsheet formula is prefixed with `'`. The API refuses the
  report, the question list and the export to everyone else
  ([ADR-0020](adr/0020-own-metrics-and-admin-page.md)).
- The admin role grants no venue or tool; the demo admin has them through SSO groups like any
  user. A chat may search some of its user's venues, never others: the API refuses a venue
  outside the session's and checks it again at each question. Each user reads only their own
  numbers, counted from their own chats; the subject comes from the session, never the request
  ([ADR-0023](adr/0023-chat-history-venue-choice-and-own-stats.md)).
- A user rates only answers in their own chats, with the session's CSRF token; another user's
  chat or another chat's message is 404, and the database keeps ratings off every reply that is
  not an answer. The dashboard counts ratings, never who rated. The page keeps only two
  settings in the browser, the closed sidebar and the theme, and applies the theme with a
  script file of its own origin, so the Content Security Policy still allows no inline script
  ([ADR-0024](adr/0024-cleaner-page-and-answer-ratings.md)).
