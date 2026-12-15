# 0013. multilingual-e5-small in int8, and versioned search indexes

- Status: Accepted
- Date: 2026-12-03

## Context

[0009](0009-local-multilingual-embeddings.md) left the embedding model open until M3. The
model must cover English, Ukrainian, German and French and match a question in one language to
guidance in another. It runs on CPU inside our images, at ingestion and for every question.
The design asks for the smallest models that do the job, and for index versions that can be
switched back ([design §8](../design.md#8-release-gates-monitoring-and-rollback)).

Changing the extractor, the masking rules, the chunker or the model changes what is stored. Mixing
chunks built in different ways in one index would make search results depend on when a document
was last indexed, and would leave no clean way back.

## Decision

**Model.** [intfloat/multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small)
(MIT, 384 dimensions, about 100 languages), in the int8 ONNX export of the model repository, run
with ONNX Runtime and the Hugging Face `tokenizers` library. No PyTorch, and no
`trust_remote_code`.

- Pinned by repository revision, file size and SHA-256 in `backend/models.toml`. The image
  downloads the files at build time and checks them; the embedder checks them again at start,
  so a swapped file stops the process.
- Each text is embedded on its own call. The int8 model quantises activations with one range
  per call, so in a batch a text's vector depended on its neighbours (cosine similarity down to
  0.992). Alone it always gets the same vector, at almost the same speed on a CPU (3.2 instead
  of 2.9 ms per text).
- E5 prefixes ("query: ", "passage: "), mean pooling and unit length, so the cosine similarity
  is a dot product.
- ONNX Runtime's usage telemetry is switched off before the library loads, in code and in the
  image.

**Index versions.** Each index version is named `ix-` plus the first 12 hex digits of the
SHA-256 of what built it: the extractor version, the masking rules and model versions, the
chunker settings and the embedding model files. Every chunk belongs to one index version.

- The worker builds the index version its own code computes, next to any older one, and marks it
  ready after its first full sync. Search uses the index version its own code computes, and
  refuses one that is not ready yet.
- Removals and venue changes are applied to every index version, so an older one kept for
  rollback never shows a withdrawn document or shows one to the wrong venue
  ([0014](0014-newest-approved-and-fail-closed.md)).
- Rolling back means deploying the previous image: its index version is still in the database,
  and its worker catches up on the files that changed in between.

## Consequences

- Search quality on the synthetic set: hit@3 = 0.976 and hit@1 = 0.905 over 42 questions in four
  languages, against a proposed gate of 0.95 (`evals/retrieval`). The questions were written
  before the first run and not tuned to it.
- The model files add about 135 MB to the backend image. Without a GPU, ingestion of the
  synthetic store takes about 2 seconds.
- The vector column is fixed at 384 dimensions; a model of another size needs a migration.
- A deploy that changes the index version needs the new worker to finish a full sync before the
  new API can answer. The rollout order (worker first, then the API) belongs to the rollback
  runbook in M7.
- Old index versions stay until they are deleted by hand; a clean-up job is left for later.
- A larger model (e5-base, float32) is the first thing to try if the retrieval gate fails on
  real documents. It is a new index version, built next to this one.
