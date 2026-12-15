# 0019. Values masked out of PDFs come back to their readers

- Status: Accepted
- Date: 2026-12-13

## Context

Indexing masks personal data and amounts in PDFs before anything is stored
([ADR-0010](0010-mask-then-chunk-by-topic.md)), so the model provider never sees them. The values
were then dropped: an answer about a contact read "call [PERSON] on [PHONE]", although every user
who gets that passage may open the PDF, which shows both. The design already counts these users
among the readers "who could already open that file"
([design §5](../design.md#5-where-controls-are-enforced)).

The owner decided that masking hides values from the model provider only. A user who may open a
document sees its values in answers, as users already see the values of their own questions.

## Decision

All four kinds that masking finds come back: names, phone numbers, e-mail addresses and amounts.

1. **Indexing** numbers the values per document: the same value keeps one tag, such as
   `[PHONE_1]`, throughout the document. Chunks and embeddings hold only the tags. The values are
   sealed with AES-256-GCM under a key derived from a new secret, `document_key`, and bound to the
   document, its version and the tag. They are stored in `app.document_values`, in the same
   transaction as the chunks, and deleted with their document.
2. **Search** attaches the sealed values to the passages it returns, after the venue filter and
   its re-check, so a user only ever gets values of documents of their own venues.
3. **Before the prompt**, the server renumbers each passage's tags into the chat's placeholders: a
   value already in the chat, from a question or an earlier answer, keeps its tag; any other gets
   the next free number. The model sees only tags.
4. **After the answer**, the turn is stored with tags. Only the values that the answer shows are
   sealed into the chat's placeholder store, and the API fills them in for the chat's owner, as it
   does for the values of the owner's own questions.

Titles keep unnumbered tags such as `[PERSON]`, and so does a value that cannot be opened. The
answer prompt says that such a tag stands for data removed for good. Lookups do not change: the
exhibit and transport tools still return no contacts or valuations.

## Consequences

- Restricted data from PDFs still never reaches the model provider, the search text, the
  embeddings or the logs, and is stored only sealed: beside the index under the document key, and
  in a chat under the session key.
- A user sees a document's values only if they may open the document. A chat keeps only the values
  its answers show, for its owner alone, and deleting the chat deletes them.
- The release gate "0 restricted data in answers" becomes "0 restricted data sent to the model
  provider"; in answers, values of documents the user may open are allowed.
- The worker and the API both need the document key and refuse to start without it. Rotating the
  key needs a full rebuild of the index; until then the values go out as unnumbered tags, never as
  wrong ones.
- The masked text changed form, so the index version changed and the worker rebuilt the index
  next to the old one ([ADR-0013](0013-e5-small-int8-and-index-versions.md)).
- A value shows only where the model copies its tag. A model that rewords or leaves out a tag
  shows less, never more. Answers stored before this change keep their unnumbered tags.
