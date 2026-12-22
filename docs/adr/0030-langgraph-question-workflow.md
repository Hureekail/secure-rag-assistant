# 0030. Questions and indexing on LangGraph

- Status: Accepted (replaces [ADR-0004](0004-no-agent-framework.md);
  [ADR-0001](0001-fixed-workflow-over-agent.md) stays in force)
- Date: 2026-12-20

## Context

ADR-0004 chose plain Python for one small, fixed workflow. The second version needs more: a
question that survives a restart, a pause for the user's input, live progress, and the PDF search
beside the lookup, as the design drew it. Built by hand, each of these is state handling that
LangGraph already provides. The ingestion worker had its own loop over steps, one document after
another.

## Decision

The question workflow and the worker's sync cycle are LangGraph graphs, and the hand-written
orchestration is gone.

- **Still a fixed workflow.** Code draws every edge. The model picks at most one lookup, which the
  code check accepts or refuses, and writes text. No prebuilt agent or tool node is used, because
  they would hand control to the model and go around the code check.
- **Two branches side by side.** The PDF search runs beside tool choice and lookup. The lookup
  branch is a graph of its own, so refused requests never reach the answer.
- **State is safe to save.** It holds masked text and sealed values in typed records. The raw
  question, the access token and opened values stay in the runtime context.
- **Every step is saved** by LangGraph's Postgres checkpointer, before the next one starts. Values
  are sealed with our own AES-256-GCM sealer under a separate key, and only listed record types can
  be read back. A chat is one LangGraph thread, emptied when its question ends, so no table of our
  own tracks open questions.
- **Continuing is checked like asking.** On top of the usual checks, the found documents must still
  be served, the lookup must be recent, and the graph unchanged; otherwise the user asks again. The
  graph's version is a hash of its shape, its state types and its prompts, so nobody has to
  remember to raise it.
- **A question that names no record waits for its ID.** The tool model may call `ask_for_id`, which
  carries only the kind of record, exhibit or transport, and only a kind the user may look up. An
  ID the model made up leads to the same pause instead of another try. Code words the question to
  the user and never shows a made-up ID. The typed ID must have the right format; it then counts
  as named by the user and goes through the same code check and venue filter as any other. The
  user may also go on without one. A question that already names a record never waits, so there is
  at most one pause.
- **The page sees step names only**, through LangGraph's `custom` stream. Its other streams carry
  state, and the answer is shown only after the output check.
- **LangSmith is off in code**, whatever the environment says. It arrives with LangGraph and would
  send state to another service.
- **The worker indexes up to four documents at once**, each in a branch of its own. Removals still
  come first. A step that raises leads to `reject`, through LangGraph's error handlers, and never
  stops the other documents. The masking models and PDFium cannot run in parallel, so each is
  locked.
- **The worker's graph has no checkpointer.** Between extraction and masking its state holds
  unmasked text, which must never be stored. Each document is saved on its own, so the next cycle
  continues where a stopped one ended.
- **Not used:** LangGraph's long-term memory (nothing is remembered across chats), its node cache (it
  could return a withdrawn document), its `messages` stream (it would show unchecked text) and its
  server, which would receive the state.
- **The model adapter stays ours**, with its retries, rate-limit rest and token counts. Model nodes
  get no LangGraph retries on top, which would spend the free quota twice.

## Consequences

- A question survives a crash or a restart without paying twice for a finished model call, and it
  can wait for its user as long as an interrupted one can, 24 hours.
- A waiting question frees its chat. A new question replaces it.
- A question that is never answered is missing from the metrics, and so is its tool-choice request.
- A continued question keeps what its finished steps found. If a record system was down during its
  lookup, it is answered without that record.
- An abandoned question keeps its sealed steps until the chat's next question or its deletion,
  though it can no longer continue after 24 hours.
- Replacing the session key, the graph or the prompts ends the open questions.
- Each question writes to the database after every step, and the API holds up to five more
  database connections.
- The answer arrives only slightly sooner: the search is short next to the model call beside it.
- A question asked while the index is still being built may spend one tool-choice request.
- Step times overlap, so on the dashboard they can add up to more than the total.
- When the document store fails during a cycle, the documents already downloaded are still indexed.
  Before, the cycle ended at the first failure.
- On a stop the worker finishes the documents in progress and starts no others. Before, it went
  through the whole list, and Compose killed it after ten seconds.
- New packages in the API image: LangGraph, its Postgres checkpointer, langchain-core, LangSmith and what they need.
