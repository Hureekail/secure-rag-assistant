# 0009. Local multilingual embeddings

- Status: Accepted
- Date: 2026-12-03

## Context

The design does not name an embedding model. Documents and questions come in English, Ukrainian,
German and French, and a question in one language must find guidance written in another. Topic
chunking ([0010](0010-mask-then-chunk-by-topic.md)) also embeds every sentence during ingestion.

## Decision

Run a multilingual embedding model locally on CPU inside our images, with a pinned version. The
exact model is chosen in milestone M3 by retrieval quality on the synthetic four-language set.

## Consequences

- Free and offline, no rate limits during ingestion, and no outbound connection beyond the LLM
  provider.
- The same vectors regardless of which LLM provider is configured.
- Larger images and CPU time at ingestion. Changing the model means re-indexing into a new index
  version, which also gives a clean rollback path.
