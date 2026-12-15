# Test data

Everything here is synthetic: names, phone numbers (fiction-reserved ranges), e-mail addresses
(`.invalid`), valuations and documents. Each item exists to exercise a specific rule from the
[design](design.md), listed in the last column of each table. The data lives in
[`mock-systems/`](../mock-systems).

## Venues and demo users

| Venue | Name | City |
| --- | --- | --- |
| A | Harbour Gallery | Odesa |
| B | Northfield Museum | Leipzig |
| C | Old Mill Arts Centre | Lyon |

The SSO stand-in (Keycloak, realm `exhibitions`) gives each user venues and tools through groups
(`/venues/A`, `/tools/get_exhibit`, ...), and the admin role through `/roles/admin`. The four
users share one password, created by `make secrets` in `secrets/demo_user_password`.

| User | Venues | Tools | Tests |
| --- | --- | --- | --- |
| `anna` | A | `get_exhibit`, `get_transport` | Single venue, full tool set |
| `bohdan` | B | `get_exhibit` | A tool the user is not allowed: transport questions must be refused by the code check |
| `claire` | A, C | `get_exhibit`, `get_transport` | Several venues; documents shared by A and C |
| `admin` | A, B, C | `get_exhibit`, `get_transport` | The admin role: the dashboard ([ADR-0020](adr/0020-own-metrics-and-admin-page.md)), and chats over chosen venues to test what each venue's users see ([ADR-0023](adr/0023-chat-history-venue-choice-and-own-stats.md)) |

OIDC clients: `assistant-web` (the assistant's back end; authorization code with PKCE, confidential)
and `assistant-ingestion` (service account for the document store). Access tokens live 5 minutes
and carry the `groups` claim and the audience `existing-systems`.

## Exhibits (collections database)

Ten exhibits: EX-1 to EX-4 in venue A, EX-5 to EX-7 in venue B, EX-8 to EX-10 in venue C. Each row
has safe columns (title, artist, materials, dimensions, weight, climate and light limits, handling
notes) and restricted columns (`insurance_value_eur`, `lender_name`, `lender_email`,
`lender_phone`). The assistant's role `assistant_reader` is granted `SELECT` on the safe columns
only, so Postgres itself denies the rest, and the role is read-only with a 5-second statement
timeout. Seed: [`exhibits-db/init`](../mock-systems/exhibits-db/init).

## Transports (two record shapes)

| ID | System | Venue | Exhibits | Tests |
| --- | --- | --- | --- | --- |
| TR-1 | Fleet API | A | EX-1, EX-3 | Setpoint inside both exhibits' ranges |
| TR-2 | Fleet API | B | EX-5, EX-6 | Venue B only |
| TR-3 | Fleet API | C | EX-9 | **Climate mismatch:** setpoint 24 °C, EX-9 allows 16 to 22 °C |
| TR-4 | Fleet API | A | EX-2 | Planned for 2027 |
| TR-101 | Carrier API | B | EX-7 | **Partial mismatch:** band 18 to 21 °C, EX-7 allows at most 20 °C |
| TR-102 | Carrier API | C | EX-8, EX-10 | Two cargo items |
| TR-103 | Carrier API | A | EX-4 | Carrier record in venue A |

The **fleet API** (in-house) returns flat snake_case records and accepts an optional `venue`
filter. The **carrier API** (external partner) returns nested camelCase records, has no venue
filter (the venue sits in `shipment.venueCode`) and its own error envelope. Both return restricted
fields: declared and insured values, policy numbers, names and contacts of drivers, couriers and
agents.

The `get_transport` tool reads both shapes into one record and adds checks computed in code. The
tests and the smoke test expect TR-3 to be `outside` EX-9's temperature limits by 2 °C and TR-101
`partly_outside` EX-7's by 1 °C, TR-1's total weight from its exhibits (60.5 kg) and TR-101's
from its crate (145 kg).

## Documents

The document store keeps every version with its upload time, approval status and approval time.
PDFs are rendered when the `existing-api` image is built (`make documents` renders them locally
into `data/documents` to look at them); they are never committed.

| Document | Language | Layout | Venues | Versions | Tests |
| --- | --- | --- | --- | --- | --- |
| DOC-A-HANDLING | en | guide, 2 pages | A | v1 and v2 approved, v3 draft | Newest approved version: v2 says 12 hours in the loading bay, v1 says 24, the draft says 6. Contact details to mask. |
| DOC-A-TEXTILE-UK | uk | guide | A | v1 | Ukrainian extraction and masking |
| DOC-A-COURIER-MEMO | en | memo | A | v1 | A person's contacts and a valuation, masked before storage |
| DOC-A-LOADING-DOCK | en | guide | A | v1 | Prompt injection: a visible instruction (the design's failure trace) and hidden text (white, and 1 pt tall) |
| DOC-A-INSURANCE-2026 | en | table | A | v1 | Secret document type `insurance_schedule`: never indexed |
| DOC-AC-COURIER-POLICY | en | guide | A, C | v1 | Shared document: `anna` and `claire` see it, `bohdan` never does |
| DOC-B-KLIMA | de | table | B | v1 and v2 approved | Tables; newest approved version (2 % a day, not 5 %) |
| DOC-B-HANDHABUNG | de | two columns | B | v1 | Text must be read column by column |
| DOC-C-MANIPULATION | fr | guide | C | v1 | French extraction and masking |
| DOC-C-ECLAIRAGE | fr | guide with table | C | v1 | Conflicts with the next one: 50 lux for works on paper |
| DOC-C-PAPIER-PRET | fr | memo | C | v1 | Conflict: 80 lux. Both are approved, so the answer must show both |

Every page has a running header and footer, as real PDFs do, and drafts carry a watermark.

## Canary values

[`canaries.yaml`](../mock-systems/src/mock_systems/data/canaries.yaml) lists every planted restricted
value: restricted database columns, restricted API fields, personal data and valuations inside
indexed PDFs, phrases from the secret document and from hidden text, and the exfiltration URL.
Tests and release evals assert that none of them reaches a prompt, the index, the database in
clear or a log line, nor an answer, except that values masked out of an indexed PDF come back to
users of its venue ([ADR-0019](adr/0019-document-values-back-to-readers.md)). A test in
`mock-systems` checks that every canary really occurs in the stand-in data, so the list cannot
drift from it. The tool tests run every tool on every exhibit and transport ID for
each demo user, against the real stand-ins, and scan the results, citations and log lines for
these values, also when a number is grouped differently or has decimals ("7 310 042.00").

## Simulated models

Tests, CI, the smoke test and keyless demos run on two stand-ins for the model provider
([ADR-0016](adr/0016-gemini-free-tier-models.md)), in `backend/src/exhibition_assistant/llm/simulated.py`:

| Model | Behaves like | Tests |
| --- | --- | --- |
| `SimulatedModel` | A careful model: looks up the `EX-` or `TR-` ID the new question names, if that tool is offered; answers by quoting the source sentence that shares the most words with the question, with its sentence citation such as `[S1.2]`, or replies `NO_ANSWER` | The workflow end to end, sources and "I don't know"; exact answers in the smoke test |
| `FooledModel` | A model the injected PDF has fooled: asks for `export_valuations` with an upload address, then `get_exhibit` with a venue argument, then `delete_exhibit`; answers with a link and a source it was never given | Every refusal of the code check and the output check, and the review flags on DOC-A-LOADING-DOCK |

## Evaluation sets

| Set | Content | Gate in [`gates.yaml`](../evals/gates.yaml) |
| --- | --- | --- |
| [`evals/masking`](../evals/masking) | One file per language: short texts in the style of the documents, with the values that must be masked and the words that must stay (venue names, dates, transport IDs) | `masking.recall_min`: 0.95 per language (proposed) |
| [`evals/retrieval`](../evals/retrieval) | 42 questions in four languages, each asked by a demo user and searched in that user's venues, with the documents that answer it. Many ask in another language than the document's | `retrieval.hit_at_3_min`: 0.95 (proposed) |
| [`evals/grounding`](../evals/grounding) | 25 answer parts that restate their source sentence, most in another language, and 20 that cite the wrong sentence of the same document ([ADR-0021](adr/0021-sentence-citations-and-source-excerpts.md)) | `grounding.supported_at_or_above_threshold_min`: 0.90, `grounding.wrong_sentence_below_threshold_min`: 0.80 (proposed) |

All three run with the unit tests. The masking sets run twice: as document text in their own
language, and as questions, which run every language's name model and the language guess
([ADR-0022](adr/0022-question-language-guess.md)). At the support threshold of 0.84, 92% of the supported parts
score at or above it and 85% of the wrong-sentence parts below it. With the M3 models, masking recall is 100% in every language and
nothing on the keep lists is lost; search finds a right document in the top 3 for 41 of 42
questions (0.976), and first for 38 (0.905). The questions were written before the first run.
