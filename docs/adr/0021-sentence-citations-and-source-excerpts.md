# 0021. Sentence citations and source excerpts

- Status: Accepted, amended by [ADR-0031](0031-made-up-tags-in-answers.md): any text in square
  brackets must stand in its source
- Date: 2026-12-14

## Context

The output check made sure an answer was plain text and cited only sources it was given
([design §5](../design.md#5-where-controls-are-enforced)). It did not check that the answer said
what those sources say: a model could cite `[S1]` and still change a number or quote a sentence
that is not there. Users saw a list of sources under each answer, but not which part of a
passage a sentence came from, and had to open the PDF to compare.

The owner asked for two things. The server should prove that what is shown as source text is
the source text, in any of the four languages. And each part of an answer should show the exact
passage it rests on, in its original language, with a small link to open the file, instead of
one list of sources at the bottom.

## Decision

1. **The index keeps sentences.** Chunker version 2 stores, for each chunk, where each sentence
   starts and on which page (`sentence_starts`, `sentence_pages`). The text itself does not
   change. The new chunker version makes a new index version, which the worker builds next to
   the old one ([ADR-0013](0013-e5-small-int8-and-index-versions.md)).
2. **The model cites sentences, the server shows them.** Prompt v3 numbers the sentences of
   each passage, `[S1.1]`, `[S1.2]` and so on. The model must end every sentence and list item
   of its answer with the sentence IDs it rests on, restating or translating only what they say.
   Lookups are still cited as `[T1]`. The model never writes the excerpt: the server takes each
   cited sentence from the passage it retrieved, with one sentence on each side for context.
   An excerpt is therefore the indexed text by construction, whatever the model writes.
3. **The output check works part by part.** The answer is cut into parts at its citation
   groups. In sentence mode, any of these turns the whole answer into "I don't know":
   - `uncited_text`: text after the last citation, or a line inside a part that has none;
   - `passage_citation`: a bare `[S1]` where the passage has numbered sentences;
   - `number_not_in_source`: a number in a part that is in neither its cited text nor the
     question, read every way it may be written (decimal comma or point, thousands separators,
     date parts), with list numbering ignored;
   - `placeholder_not_in_source`: a placeholder such as `[PHONE_1]` that its cited text and the
     question do not hold;
   - `misquoted`: text in quotation marks, three words or more, that is not in the cited text
     word for word (case, spaces and the style of quotation marks aside).

   These reasons are not counted as suspicious, so they do not flag documents for review. The
   checks before them stay: plain text, known sources only.
4. **A meaning score is recorded, not enforced.** Each part that cites document sentences is
   embedded with the cited sentences by the local e5 model, both with the `query: ` prefix, and
   their cosine is its support. The lowest support of an answer is stored in the question's
   metrics; below `APP_SUPPORT_THRESHOLD` (0.84) the answer is marked `weak_support`. It is still
   shown. The admin page counts weak answers and shows each question's score. Answers that cite
   only lookups are not scored.
5. **The chat shows each part with its excerpt.** Parts in a row that cite the same passage or
   lookup are shown as one paragraph with one excerpt, so neighbouring sentences of a passage
   are not quoted twice; the checks still run on each part. Under each paragraph, a small
   "Original source text" label with an arrow leads to the excerpt: the cited sentences
   highlighted, their neighbours in grey, a gap mark where sentences were skipped, the document
   title, the page, the original language and an "Open PDF" link to that page. A flagged
   document is labelled "flagged for review". Sentences already shown above are only named
   again. Lookups show their system and record IDs as before.

## Consequences

- What a user reads as a quotation from a PDF comes from the index, never from the model. The
  smoke test compares every stored excerpt sentence with the indexed text.
- A model that drifts from its sources loses its answer more often: an unsourced number, a
  made-up quote or a closing sentence without a citation ends in "I don't know". This trades
  some helpfulness for exactness, as the design's "I don't know" rule asks.
- The support score cannot tell "must" from "must not" or one number from another; the number
  check covers numbers, and nothing covers negation. On the grounding set,
  [`evals/grounding/pairs.yaml`](../../evals/grounding/pairs.yaml), 0.84 puts 92% of supported
  parts (mostly translated) at or above it and 85% of parts that cite the wrong sentence below
  it. That is good enough to flag answers for a reviewer, not to block them. Its gates are in
  [`gates.yaml`](../../evals/gates.yaml) and run with the unit tests.
- Sentence vectors are not stored: the score embeds both sides with the local model when the
  answer is checked, so a new embedding model needs no new index for it. The prompt grows by
  the sentence IDs.
- Excerpts are stored with the message, masked, with the chat's placeholders. The values an
  excerpt shows are sealed into the chat like those of the answer
  ([ADR-0019](0019-document-values-back-to-readers.md)), so a neighbouring sentence can show a
  value the answer does not.
- Answers stored before this change keep their passage citations and show a link line instead
  of an excerpt. Prompts v1 and v2 still work and still cite passages.
