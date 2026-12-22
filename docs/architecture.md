# Architecture

How the [design](design.md) maps onto services and code. Items marked with a milestone
(for example *M7*) are planned; see the [roadmap](roadmap.md).

## Services

All services run in Docker Compose ([`compose.yaml`](../compose.yaml)) on an `internal` network with
no route to the internet. Only the two services a browser must reach are published, on localhost:
`web` and `keycloak` (the login page). The `api` also joins `outbound` to reach the model
provider; that network is a plain route out
([ADR-0017](adr/0017-direct-outbound-until-egress-proxy.md)), and an egress proxy is not planned
for now ([ADR-0020](adr/0020-own-metrics-and-admin-page.md)).

| Service | Role | Since |
| --- | --- | --- |
| `web` | nginx: serves the React app, proxies `/api`, sets a strict Content Security Policy | M0 |
| `api` | FastAPI: login, the question workflow, tool checks, sources, metrics | M0 |
| `migrate` | One-shot: applies the database migrations, then exits; the API starts after it | M2 |
| `db` | Postgres 18 + pgvector: index and sealed document values, chats, placeholders, flags, metrics | M0 |
| `keycloak` | Stand-in for the existing SSO; groups give venues, tools and the admin role | M1 |
| `existing-sql` | Stand-in exhibits database; the assistant gets a read-only role | M1 |
| `existing-api` | Stand-in transport and lookup APIs (varied record shapes) and the document store | M1 |
| `worker` | Ingestion: keeps the search index in step with the document store. No outbound access | M3 |
| `egress-proxy` | The only way out, and only to the configured LLM host; until then the `api` has a direct route | Not planned for now |

## Stand-ins for the existing systems (M1)

The design reads systems that already exist. The build simulates them with synthetic data
([ADR-0011](adr/0011-mock-systems-varied-record-shapes.md), [test data](test-data.md)):

- **SSO:** Keycloak in development mode, realm `exhibitions`. Groups give venues, tools and the
  admin role; the
  `groups` claim and the audience `existing-systems` are added by client mappers.
- **Collections database:** Postgres with restricted columns next to safe ones. The assistant's
  role has column-level `SELECT` on the safe columns only, is read-only and has a statement
  timeout.
- **Lookup APIs and document store** (`existing-api`, FastAPI): every request needs an access
  token from the SSO (RS256 against the realm's keys, issuer, audience, expiry), and each
  endpoint accepts only certain clients.

| Endpoint | Record shape | Accepted client |
| --- | --- | --- |
| `GET /fleet/v1/transports/{id}` | Flat, snake_case; optional `venue` filter | `assistant-web`, with the user's token |
| `GET /carriers/acme/v2/shipments/{ref}` | Nested, camelCase; own error envelope | `assistant-web`, with the user's token |
| `GET /documents?changed_since=` | Versions with status, upload and approval times, venues, type, SHA-256 | `assistant-ingestion` |
| `GET /documents/{id}/versions/{n}/file` | PDF | `assistant-ingestion`, and `assistant-web` for citations |

Like legacy systems, the stand-ins return restricted fields and do not filter by venue (the fleet
filter is optional). That is deliberate: the assistant's own venue filter and safe-field
allow-lists are what the tests measure. [`scripts/smoke-test.sh`](../scripts/smoke-test.sh)
checks the whole chain against the running stack, including a real login with PKCE.

## Login and sessions (M2)

The backend runs the login, so tokens never reach the browser
([ADR-0012](adr/0012-login-through-the-backend.md)).

```mermaid
sequenceDiagram
    autonumber
    actor U as Browser
    participant A as api
    participant K as SSO
    participant D as db
    U->>A: GET /api/auth/login
    A-->>U: redirect to the SSO, with PKCE challenge, state and nonce;<br/>sealed login cookie (10 minutes)
    U->>K: sign in
    K-->>U: redirect to /api/auth/callback with a one-time code
    U->>A: code and state, with the login cookie
    A->>K: code, PKCE verifier, client secret (server to server)
    K-->>A: ID, access and refresh tokens
    A->>A: check the ID token; groups give venues and tools
    A->>D: session: ID hash, venues, tools, CSRF token, sealed tokens
    A-->>U: session cookie (HttpOnly, SameSite=Strict), redirect to /
    U->>A: GET /api/auth/session
    A-->>U: user name, venues, tools, CSRF token
```

- Every request loads the session by the hash of its cookie. When the access token has expired,
  the backend refreshes it at the SSO and reads venues and tools again from the new ID token.
- Sessions end after 30 idle minutes, after 8 hours, at logout, or when the SSO refuses a
  refresh. Logout also ends the SSO session, server to server.
- State-changing requests need the assistant's own origin and the session's CSRF token in the
  `X-CSRF-Token` header.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/auth/login` | Redirects to the SSO; on an SSO outage, back to `/?login=unavailable` |
| `GET /api/auth/callback` | Finishes the login; on failure, back to `/?login=failed` |
| `GET /api/auth/session` | The signed-in user's name, venues, tools, roles and CSRF token, or `{"authenticated": false}` |
| `POST /api/auth/logout` | Ends the session here and at the SSO |

## One question, end to end

```mermaid
sequenceDiagram
    autonumber
    actor U as Staff user
    participant W as web
    participant A as api
    participant I as Search index
    participant S as Small model
    participant T as Lookup systems
    participant L as Larger model
    U->>W: question
    W->>A: question, with session cookie
    A->>A: ① session gives venues and allowed tools
    A->>A: ② Presidio replaces personal data with placeholders
    A->>I: embed and search (user's venues, newest approved)
    I-->>A: topic chunks, with their values sealed
    A->>A: document tags to chat placeholders (values stay here)
    A->>S: cleaned question, history, allowed tools
    S-->>A: tool request, "which record?", or none
    opt the question names no ID
        A-->>U: which exhibit or transport?
        U->>A: its ID, or go on without it
    end
    A->>A: ③ code check (exists, read-only, allowed, arguments)
    A->>T: ④ fixed query, venue from the session
    T-->>A: record
    A->>A: drop restricted fields, add calculations
    A->>L: chunks as numbered sentences, record, history
    L-->>A: answer with sentence IDs, or "unknown"
    A->>A: output check per part, support score, then restore placeholders for this user only
    A-->>W: plain-text answer parts with the cited sentences from the index
    W-->>U: each part with its source excerpt and a link to the page
```

A rejected tool request goes back to the small model as an error, at most twice; it is
logged, counted, and the documents in the conversation are flagged for review.

## Ingestion (M3)

The `worker` keeps the search index in step with the document store
([ADR-0010](adr/0010-mask-then-chunk-by-topic.md), [ADR-0014](adr/0014-newest-approved-and-fail-closed.md)).
Every 60 seconds it lists the store with its own service account and compares the listing with
the index:

1. Of each document, only the newest approved version is wanted. Drafts, secret types (insurance
   schedules), types not on the indexed list and languages without a masking model never are.
2. Withdrawn documents are removed and venue changes applied, in every index version.
3. New and changed files are downloaded and checked against the listing: size, SHA-256, PDF.
4. Text is extracted page by page with its layout (pdfplumber): headings by font size and weight,
   two columns read in order, table rows labelled with their column headers. Running headers,
   footers and rotated watermarks are dropped.
5. Text a reader cannot see is stripped: white or almost white, smaller than 4 pt, off the page,
   drawn invisible, or zero-width and bidirectional control characters. The document is flagged
   `hidden_text_removed`.
6. Instruction-like text (in four languages) and links are flagged (`instruction_like_text`,
   `external_link`). The flags travel with each chunk, and the workflow marks those sources for
   the answer model.
7. Presidio, with the spaCy model of each language and our own patterns, replaces names, phone
   numbers, e-mail addresses and currency amounts with numbered tags such as `[PERSON_1]` or
   `[AMOUNT_2]`; a value keeps its tag throughout the document. The values are sealed with
   AES-256-GCM under the document key, bound to the document, its version and the tag, and
   kept for the document's readers
   ([ADR-0019](adr/0019-document-values-back-to-readers.md)). Titles get unnumbered tags such
   as `[PERSON]`. Places, venue names, dates and links stay readable.
8. The masked text is split by topic: sections by heading, long sections at the sentence where
   the meaning shifts most (at most 320 tokens), very short sections merged with a neighbour.
   Each chunk keeps its heading path and page range, and where each of its sentences starts
   and on which page (chunker version 2,
   [ADR-0021](adr/0021-sentence-citations-and-source-excerpts.md)).
9. Each chunk is embedded with its title and headings (multilingual-e5-small, int8, on CPU) and
   stored in the worker's index version with the sealed values, one transaction per document
   ([ADR-0013](adr/0013-e5-small-int8-and-index-versions.md)).

The steps are nodes of two LangGraph graphs in `ingestion/graph.py`
([ADR-0030](adr/0030-langgraph-question-workflow.md)). A cycle starts one branch per new or changed
document, at most four at a time:

```mermaid
graph TD;
	__start__([<p>__start__</p>]):::first
	list_versions(list_versions)
	restrict(restrict)
	index_document(index_document)
	mark_ready(mark_ready)
	__end__([<p>__end__</p>]):::last
	__start__ --> list_versions;
	index_document --> mark_ready;
	list_versions --> restrict;
	restrict -.-> index_document;
	restrict -.-> mark_ready;
	mark_ready --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

`index_document` is a graph of its own that takes one document through the steps above:
`download`, `extract`, `mask`, `chunk`, `embed`, `save`. A step that raises leads to `reject`, which
removes the older version. When the store cannot be reached, the document waits for the next cycle
and the others go on.

The masking models run one document at a time. The graph has no checkpointer, because between
`extract` and `mask` its state holds unmasked text. On a stop signal the documents
in progress are finished, and the next cycle indexes the others.

After its first full sync the worker marks its index version ready. A document that fails is
logged with the reason only and tried again when its file changes, and its older version is
removed rather than kept. An outage of the store or the SSO postpones the cycle.
The worker touches a heartbeat file after every step and while it waits; its health check fails
when the file is older than 5 minutes.

## Search (M3)

`retrieval/` embeds the question and asks pgvector for the nearest chunks of the serving index
version, filtered by the user's venues in the same query. HNSW iterative scans (`strict_order`)
keep scanning until enough chunks of those venues are found, and return them strictly by
distance. Code then checks the venues of every row again, and drops and logs any row of another
venue. Each result carries what a citation needs: document, version, title, approval time,
heading path, page range and flags. An index version that is not ready yet is refused.

## Tools (M4)

`tools/` turns a tool request of the model into a lookup, or into an error the model can act on
([ADR-0015](adr/0015-tool-layer.md)). v1 has two tools, both read-only and by ID only:

| Tool | Argument | Reads | Computed in code |
| --- | --- | --- | --- |
| `get_exhibit` | `id`: `EX-<number>` | The collections database, as the read-only role | Nothing |
| `get_transport` | `id`: `TR-<number>` | The fleet and carrier APIs at once, with the user's own token; the limits of the exhibits it carries | Climate fit per exhibit, days until departure, hours in transit, total weight |

1. The model is offered only the tools the user may use, as strict JSON schemas without a venue.
2. The code check takes the request as untrusted text, in the design's order: the tool exists,
   is read-only, is allowed, its arguments are exactly one valid ID, and that ID is named in the
   question or the chat's earlier exchanges
   ([ADR-0029](adr/0029-fixes-from-the-first-answer-evaluation.md)). A rejected request goes
   back as an error that never repeats the arguments.
3. The executor runs a fixed query or call with the venues of the login: in the SQL `WHERE`
   clause, as the fleet API's filter, and checked again in code for every record. A record of
   another venue is simply not found.
4. Each record shape is read through a model of its safe fields, so restricted and unknown fields
   are never parsed. Both transport shapes become one record.
5. The result is JSON for the model, plus its sources (system, record ID, venue) for citations.

A failed lookup tells the model `unavailable`, `invalid_record` or `ambiguous`, never why. Logs
name the tool, the outcome and the duration, never arguments or results.
`python -m exhibition_assistant.tools check` checks the guard rails of each lookup system from
inside the API container, and `call` runs one request as the assistant would.

## Workflow (M5)

`workflow/` answers one question at a time per chat, as the sequence above shows
([ADR-0001](adr/0001-fixed-workflow-over-agent.md), [ADR-0016](adr/0016-gemini-free-tier-models.md)).
The steps are the nodes of a LangGraph graph in `workflow/graph/`
([ADR-0030](adr/0030-langgraph-question-workflow.md)). LangGraph draws this diagram from the code,
and a test keeps the two in step; a dotted line is a choice made while running:

```mermaid
graph TD;
	__start__([<p>__start__</p>]):::first
	clean(clean)
	search(search)
	gather(gather)
	answer(answer)
	check(check)
	store(store)
	__end__([<p>__end__</p>]):::last
	__start__ --> clean;
	answer --> check;
	check --> store;
	choose_lookup\3a__end__ --> gather;
	clean --> choose_lookup\3a__start__;
	clean --> search;
	gather -.-> answer;
	gather -.-> store;
	search --> gather;
	store --> __end__;
	subgraph choose_lookup
	choose_lookup\3a__start__(<p>__start__</p>)
	choose_lookup\3atool_choice(tool_choice)
	choose_lookup\3alookup(lookup)
	choose_lookup\3aask_id(ask_id)
	choose_lookup\3a__end__(<p>__end__</p>)
	choose_lookup\3a__start__ --> choose_lookup\3atool_choice;
	choose_lookup\3aask_id -.-> choose_lookup\3a__end__;
	choose_lookup\3aask_id -.-> choose_lookup\3alookup;
	choose_lookup\3alookup -.-> choose_lookup\3a__end__;
	choose_lookup\3alookup -.-> choose_lookup\3aask_id;
	choose_lookup\3alookup -.-> choose_lookup\3atool_choice;
	choose_lookup\3atool_choice -.-> choose_lookup\3a__end__;
	choose_lookup\3atool_choice -.-> choose_lookup\3aask_id;
	choose_lookup\3atool_choice -.-> choose_lookup\3alookup;
	end
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

After the question is cleaned, the PDF search and the lookup branch run side by side; `gather`
waits for both. If one of them fails, the other is cancelled and the question fails. Nodes pass
each other a typed state of masked text and sealed values. The raw question, the access token and
opened values stay in the runtime context, which LangGraph never saves.

**Interrupted questions.** The state is saved after every step, sealed with AES-256-GCM, in the
Postgres schema `graph`. A chat is one LangGraph thread, which holds the question being answered.
On a stop signal the API lets each question finish its current step and answers 503; after a restart
the user can continue it. After a crash that is possible once the chat's claim has run out, at
most three minutes later. Finished steps are not repeated, so a paid model call is not either. A
question continues only if all of this holds, otherwise it must be asked again:

- the user owns the chat and still has all its venues;
- it is less than 24 hours old, and the graph, its state and its prompts have not changed;
- every document it found is still indexed, in that version and for those venues;
- its lookup, if it has one, is at most five minutes old and of a tool the user still has.

Saved steps are deleted when the question ends, when it is discarded or replaced by a new one, and
with their chat. An abandoned question keeps its sealed steps until then. A crash before the
question is cleaned leaves nothing to continue.

**Questions that wait for an ID.** "What temperature does the bronze horse need?" is about one
record, but the lookups take only IDs. The tool model then calls `ask_for_id` with the kind of
record, or makes up an ID that the code check refuses; either way the `ask_id` node pauses the
graph with LangGraph's `interrupt`. The user reads a fixed text in the language of the question and
types the ID, or goes on without it. Code checks the format; a wrong one gets 422 and the question
keeps waiting. The ID is added to the stored question and counts as named by the user. The normal
code check and venue filter still decide, so an ID of another venue finds nothing. The PDF search is
not repeated, the time spent waiting is not counted, and the rules above for interrupted questions
apply.

**Live progress.** With `Accept: text/event-stream`, asking and continuing answer with server-sent
events instead of JSON. Each node announces its step through LangGraph's `custom` stream:

| Event | Data |
| --- | --- |
| `step` | The name of a step as it starts, such as `"search"`; never what it found |
| `message` | The answer, the same as the JSON answer |
| `input_required` | The question that waits: its ID, its text and what to ask the user; as JSON, answered with 202 |
| `error` | `status`, `detail` and `retry_after`, as in the JSON error answers |

The answer is not streamed as it is written, because nobody may see it before the output check. A
question refused before its first step gets an ordinary error answer. The question runs in a task
of its own: closing the page does not stop it, and a shutdown waits for it.


1. **Clean the question** (`clean`). Presidio's patterns and the name finders of all four languages run on
   every question. When the question's language is clear from its common words, a name that
   its own language's model tags without a proper noun is dropped, so German nouns are not
   taken for names ([ADR-0022](adr/0022-question-language-guess.md)). Each value becomes a numbered
   placeholder, such as `[PHONE_1]`; the same value keeps its placeholder within a chat. The
   real values are sealed with AES-256-GCM, bound to the chat and the placeholder, and stored in
   `chat_placeholders`.
2. **Search** (`search`). Code always searches the PDFs of the user's venues with the cleaned question: five
   passages, numbered `S1` to `S5`, each cut into its indexed sentences, `S1.1`, `S1.2` and so
   on, with their pages ([ADR-0021](adr/0021-sentence-citations-and-source-excerpts.md)). Each
   passage brings the sealed values of its tags. The
   server renumbers the tags into the chat's placeholders, so a value already in the chat keeps
   its tag, and the model sees only tags ([ADR-0019](adr/0019-document-values-back-to-readers.md)).
3. **Tool choice and lookup** (`choose_lookup`, a graph of its own). If the user may use any tool, the tool model sees the cleaned question, the
   last three exchanges, the allowed tools and, if the question names no ID, `ask_for_id`. One request runs through the code check of M4; a
   refused one goes back as an error, at most twice, and flags the retrieved documents for
   review. A lookup result becomes source `T1`.
4. **Answer** (`answer`). The answer model gets no tools: only the numbered sources, each in its own block
   whose markers are neutralised in source text, with flags such as `instruction_like_text`
   shown. A passage shows one numbered sentence per line. The model ends every sentence of its
   answer with the sentence IDs it rests on, such as `[S1.2]`, or `[T1]` for a lookup, or
   replies `NO_ANSWER`. Without any source `gather` skips it.
5. **Output check** (`check`). An answer must be plain text without links, web or e-mail addresses,
   markup or hidden characters, and must cite only sources it was given. The answer is then cut
   into parts at its citations: every part must cite, and its numbers, placeholders, any
   other text in square brackets and quotations of three words or more must be in its cited
   sentences, its lookup result or the question
   ([ADR-0031](adr/0031-made-up-tags-in-answers.md)). An answer that cites only a lookup that found nothing is stored as "I don't know"
   (ADR-0029). Anything else is stored as blocked, and a suspicious block flags the documents for
   review. Each part that cites sentences is then scored against them with the local embedding
   model; the lowest score is stored, and an answer below `APP_SUPPORT_THRESHOLD` (0.84) is
   marked as weakly supported, not blocked.
6. **Store and show** (`store`). The turn is stored masked: question, answer, cited sources, outcome,
   tool counts, models, prompt version, tokens and duration. A cited passage keeps only its
   cited sentences and one neighbour on each side, taken from the index, never from the
   answer. Placeholders are restored only in what the same user reads; a document's values are
   kept in the chat only when its answer or an excerpt shows them. "I don't know" and other fixed texts follow the
   question's language when it is clear, otherwise the browser's; model answers follow the
   question's.

A chat remembers its venues: when the user has lost one of them, its history stays closed. A
second question while one is being answered is refused (409). Tool choice, lookup, answer and
output check get 25 seconds together, below the web server's 30-second timeout; the search and
saving the answer get 10 seconds each, and one more try after a lost database connection. A question that runs past
them, an unavailable or rate-limited model, or an index still being built answers 503 with
`Retry-After`. Logs carry outcomes,
counts and durations, never questions, answers or source text.

| Endpoint | Purpose |
| --- | --- |
| `POST /api/chats` | Starts a chat (CSRF) |
| `GET /api/chats` | The user's chats with venues they still have, newest first, titled by their first question |
| `GET /api/chats/{id}` | One chat with its messages |
| `DELETE /api/chats/{id}` | Deletes a chat, its messages and placeholders (CSRF) |
| `POST /api/chats/{id}/messages` | Asks a question: at most 2,000 characters of plain text; answers with JSON or events (CSRF) |
| `POST /api/chats/{id}/runs/{run_id}/resume` | Continues an open question, which `GET /api/chats/{id}` returns as `open_question`, with `{"record_id": "EX-1"}` if it waits for one, or `null` to go on without; 404 if there is none, 409 if it must be asked again, 422 for a wrong ID; JSON or events (CSRF) |
| `DELETE /api/chats/{id}/runs/{run_id}` | Discards an open question (CSRF) |
| `PUT /api/chats/{id}/messages/{message_id}/rating` | Rates an answer `{"rating": "up"}`, `"down"` or `null` to take it back; only answers, else 409 (CSRF) |
| `GET /api/documents/{id}/versions/{v}/file` | Opens a cited PDF: only the indexed version, only for a venue of the user, read with the user's token and checked against the indexed SHA-256 |

The model client ([ADR-0016](adr/0016-gemini-free-tier-models.md)) defaults to a simulated
model, which needs no key and makes no outbound connection. A "fooled" variant asks for
forbidden tools and writes links and made-up sources; the tests run every control against it.
By default one model, Gemini Flash-Lite, picks tools and writes answers, with no fallback
([ADR-0028](adr/0028-flash-lite-answers.md)): a failed request is retried a few times within the
question's time, and when the retries run out the question fails, as `ModelBusyError` after a
429. With `LLM_ANSWER_FALLBACK_MODEL` set, a failed answer request goes to the fallback model at
once instead; the stored message names the model that answered. Then, after a 429, the answer
model rests until the wait the provider names has passed (Google sends it as `retryDelay` in
the error body), and answers go straight to the fallback; tool choice runs as before. A tool-choice attempt gets 8
seconds before it is sent again; a tool call goes back to the model with the provider data it
came with, such as Gemini 3's thought signature, which the API requires (ADR-0029). Gemma 4, still one setting away, writes its reasoning in front of each answer, as
`<thought>…</thought>`, and the API cannot turn that off: the adapter drops such a leading block
unread.

## Web app (M6)

One page, served by nginx from the same origin as the API ([ADR-0018](adr/0018-minimal-chat-page.md)):

- It checks the session (`GET /api/auth/session`) and offers **Sign in**, or the signed-in
  pages beside a sidebar ([ADR-0023](adr/0023-chat-history-venue-choice-and-own-stats.md)):
  a chat (`/` new, `/chats/<id>` stored), **My stats** (`/stats`) and, for admins only, the
  **Dashboard** (`/dashboard`). Each page has its address and follows the browser's history;
  nginx answers every path with the app. Users without a venue get no chat.
- While a question runs, the page names the step it is at. A question cut off by a restart shows
  "Continue" and "Discard"; one that waits for an ID shows a box for it and "Go on without it". A new
  question replaces either.
- The sidebar lists the user's chats, grouped by when they last changed, from `GET /api/chats`;
  **New chat** starts over, and the first question creates the chat, which then takes its own
  address. At its bottom sit the account, the light and dark switch and **Sign out**. It closes
  to a rail of icons, a choice the browser keeps; on narrow screens it is a drawer opened from
  each page's top bar ([ADR-0024](adr/0024-cleaner-page-and-answer-ratings.md)). Buttons that
  show only an icon carry a label for screen readers and a tooltip. Requests that change state
  carry the CSRF token.
- An admin chooses the venues of a new chat in a "Venues" menu under the question box (all
  checked at first); the API keeps only venues of the user's own, and the chat keeps its venues.
- Answers and questions render as text nodes, never as HTML. Each part of an answer shows the
  sources it cites: the exact sentences of a PDF, highlighted, with their neighbours, page and
  original language, a "flagged for review" label where it applies, and an "Open PDF" link to
  that page in a new tab; a lookup shows its system and record IDs. Parts in a row that cite
  the same passage or lookup are joined into one paragraph with one excerpt. The page links only to the
  API's document address ([ADR-0021](adr/0021-sentence-citations-and-source-excerpts.md)).
- While an answer is written, the question box is locked and the page counts the seconds. An
  error keeps the question in the box; a refused session sends the page back to its session
  check.
- Under each answer, the user copies it or rates it with a thumb up or down; the rating shows at
  once and is taken back if the API does not save it.
- The page follows the system's light or dark setting until the user picks one. The Inter
  typeface and the icons are bundled with the page, so it loads only from its own origin.
- Labels are English. Fixed answers follow the question's language, or the browser's
  `Accept-Language` when the question does not make it clear.

**My stats** shows the user's own questions by outcome per hour or day, the "I don't know"
rate, answer times (average and 95th percentile) and tokens, from `GET /api/me/stats?days=7`.
The API counts the user's stored chat messages, never the metrics tables, which hold no user.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/chats` | The user's chats with their titles and venues, newest first |
| `POST /api/chats` | A new chat; an optional `{"venues": [...]}` narrows it to some of the user's venues (else 403) |
| `GET /api/me/stats?days=7` | The signed-in user's own numbers for the last 1 to 90 days, never cached |

Component tests (Vitest, Testing Library) run the page against a fake back end. There are no
browser tests.

## Metrics and admin page (M7)

Each question leaves a row in `app.question_metrics`, and each model request one in
`app.model_calls` ([ADR-0020](adr/0020-own-metrics-and-admin-page.md)). They hold codes, counts,
times in milliseconds and tokens, never question or answer text, and never the user. The
workflow times its steps (clean, search, tool choice, lookup, answer, check, store), and as search
and tool choice overlap, they can add up to more than the total; the model
adapters note each request, including those skipped while a model rests. Saving is best-effort:
a database error is logged and the answer still goes out. A question that fails is saved too,
with a reason code such as `model_busy`. An interrupted question is saved once, when it ends, with
the steps and requests from before the interruption; one that is discarded or expires is not saved.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/admin/metrics?days=7&venue=A&outcome=failed` | The report for the last 1 to 90 days, optionally for one venue or outcome |
| `GET /api/admin/questions?days=7&sort=newest&page=1&page_size=25` | The questions those filters select, a page at a time (at most 100), newest, oldest, slowest, fastest or most tokens first |
| `GET /api/admin/questions.csv?days=7` | The same questions as a CSV download, oldest first, at most 10,000 rows |

All three take the same filters, answer only users with the `admin` role (`/roles/admin` group),
else 403, and send `Cache-Control: no-store`.

The report counts outcomes and the "I don't know" rate (no answer, or blocked by the output
check, as a share of replies) in total and per hour (last 24 hours) or day, the average and
95th percentile of each step, the same per venue, the reason codes of blocked and failed
questions, model requests, 429s, skipped requests, fallback answers and tokens per day and model,
answers with weak support, the ten slowest questions, and how many answers in the range were
rated helpful or not, counted from the chats under the same venue filter
([ADR-0024](adr/0024-cleaner-page-and-answer-ratings.md)). Each question carries its support
score. Each model's requests since midnight Pacific time, against
`APP_LLM_DAILY_REQUEST_LIMITS`, ignore the filters: the quota is the whole deployment's.

The dashboard page uses the width beside the sidebar and has three tabs: Overview, Questions and
Models. Charts are drawn in SVG and HTML by the app itself, with a legend, values on hover and
focus, and a table of the same numbers.

## Backend modules

`backend/src/exhibition_assistant/`

| Module | Responsibility | Since |
| --- | --- | --- |
| `main.py`, `config.py`, `db.py` | App factory, settings and secrets, database connection pool | M0 |
| `services.py` | Long-lived services built at startup: connection pools, HTTP clients, login service, tool runner, model client, assistant | M2, M4, M5 |
| `migrate.py`, `migrations/` | Alembic migrations, then LangGraph's own checkpoint tables, applied by the `migrate` service | M2 |
| `api/progress.py` | A question's steps and answer as server-sent events, in a task that outlives the request | v2 |
| `shutdown.py` | Tells the assistant about a stop signal before the web server acts on it | v2 |
| `observability/` | JSON logs without user text, request IDs, the optional OpenTelemetry export of logs and traces ([ADR-0025](adr/0025-optional-opentelemetry-export.md)), answer ratings as Langfuse scores ([ADR-0032](adr/0032-judges-and-ratings-in-langfuse.md)) | M0, M7+ |
| `api/` | Health probes, chats and questions, cited PDFs, admin metrics, the user's own numbers | M0, M5, M7 |
| `auth/` | OIDC login (backend-for-frontend), sealed tokens, server-side sessions, CSRF checks, groups to venues, tools and roles | M2, M7 |
| `privacy/` | Presidio masking (EN/UK/DE/FR), numbered placeholders and their sealed store | M3, M5 |
| `embedding.py` | Local embedding model on ONNX Runtime, checked against its manifest | M3 |
| `ingestion/` | Worker loop and health check, the sync's LangGraph graph and its rules, document store client, extraction, hidden text, flags, topic chunking, index store | M3 |
| `retrieval/` | Venue-filtered vector search over the serving index version | M3 |
| `tools/` | Tool registry and strict argument schemas, the code check, read-only lookups of exhibits and transports, safe record shapes, calculations, operator commands | M4 |
| `llm/` | Model interface, adapter for OpenAI-compatible APIs (the Gemini API) with a rest after 429, simulated and fooled models, versioned prompts, records of each model request | M5, M7 |
| `workflow/` | Chats and questions: the assistant, the question's LangGraph graph (`graph/`), sources, chat store, output check, cited files, fixed texts, step times, the metrics store and each user's numbers from their chats | M5, M7 |

## Technology

| Area | Choice |
| --- | --- |
| Backend | Python 3.13, FastAPI, Pydantic Settings, psycopg 3 with a connection pool, structlog; httpx2, PyJWT and cryptography for the login; Alembic with SQLAlchemy for migrations only; uv for dependencies |
| Questions and indexing | LangGraph 1.3, for questions with its Postgres checkpointer ([ADR-0030](adr/0030-langgraph-question-workflow.md)); LangSmith, which comes with it, is off |
| Frontend | React 19, TypeScript 6, Vite 8, Vitest, ESLint 10; lucide-react icons and the Inter typeface, bundled; plain CSS with light and dark tokens; pnpm with a pinned Node 24 runtime |
| Data | Postgres 18 with pgvector |
| Edge | nginx (unprivileged image) |
| Quality | Ruff (including security rules), mypy strict, pytest (with a throwaway Postgres container for database tests), gitleaks, Dependabot |
| Stand-ins | Keycloak 26 (development mode), FastAPI with PyJWT, ReportLab for the PDFs, pdfplumber in tests |
| Ingestion and search | pdfplumber and pypdfium2; Presidio 2.2 with the small spaCy models (en, uk, de, fr); multilingual-e5-small (int8) on ONNX Runtime with Hugging Face tokenizers; pgvector HNSW |
| Models | The Gemini API free tier through its OpenAI-compatible endpoint: `gemini-3.5-flash-lite` picks tools and writes answers ([ADR-0028](adr/0028-flash-lite-answers.md)); a simulated model by default |
| Metrics | Own Postgres tables and an admin page in the web app; no monitoring service ([ADR-0020](adr/0020-own-metrics-and-admin-page.md)) |

## Hardening already in place

- Containers run read-only, as non-root users, with all Linux capabilities dropped and no
  privilege escalation (the database keeps the capabilities Postgres needs).
- Secrets are files under `/run/secrets`, created locally by `make secrets` and never committed.
  Keycloak reads its secrets from those files at start, so they appear neither in `compose.yaml`
  nor in `docker inspect`.
- The assistant's database role cannot read restricted columns: Postgres denies them, whatever
  the query.
- The browser may only load code, styles, images and connections from its own origin.
- Tokens never reach the browser. Sessions store only a hash of their ID, and the SSO tokens
  sealed with AES-256-GCM; the session cookie is HttpOnly and SameSite=Strict.
- The API refuses to start without its OIDC client secret, session key and document key, and in
  production without an HTTPS public URL and Secure cookies.
- Logs never contain request bodies, query strings, tokens or session IDs: nginx writes a JSON
  access log with the path only, and the HTTP client's per-request log lines are off. Every line
  from the API and the worker is JSON, library output included; the worker logs IDs and counts,
  never document text. Tracebacks leave out the values of local variables.
- Logs and traces can be sent to an OpenTelemetry system the operator connects; the export is
  off by default and carries the same fields as the logs, never user text
  ([ADR-0025](adr/0025-optional-opentelemetry-export.md)), unless masked text is turned on
  ([ADR-0026](adr/0026-masked-text-in-traces.md)). With Langfuse as the receiver, a rating can
  follow as a score holding the trace ID and the value only, and judges in Langfuse score the
  masked answers ([ADR-0032](adr/0032-judges-and-ratings-in-langfuse.md)).
- The ingestion worker has its own SSO client, limited to the client-credentials grant; the
  document store accepts it for listings and files only, and the lookup APIs refuse it.
- Model files are pinned by revision, size and SHA-256, and checked when the image is built and
  again whenever the embedder loads them. The spaCy models are pinned packages, and nothing is
  downloaded at run time.
- ONNX Runtime's usage telemetry is switched off, in code and in the image.
- Tool requests are untrusted input: only registered read-only tools run, with exactly one valid
  ID and the venues of the login. Lookups use fixed queries and calls, the user's own token for
  the APIs, timeouts, a 256 KB response cap and no redirects. The API refuses to start without
  the read-only role's password.
- nginx asks Docker's DNS for the API's address every 10 seconds, so the web app keeps working
  when the API container is replaced.
