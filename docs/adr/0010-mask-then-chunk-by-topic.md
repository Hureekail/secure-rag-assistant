# 0010. Mask first, then chunk by topic

- Status: Accepted, amended by [ADR-0019](0019-document-values-back-to-readers.md): the masked
  values are kept sealed beside the index and shown to users who may open the document
- Date: 2026-12-03

## Context

Restricted data (personal contacts, insurance valuations) must never be stored in the index.
Page-sized chunks cut topics in half and mix unrelated ones, which hurts retrieval and citations.

## Decision

The ingestion pipeline runs in this order:

1. Extract text page by page, keeping layout (font size, colour, position).
2. Strip hidden text (white, tiny, off-page, zero-width characters) and flag the file.
3. Mask restricted data with Presidio (EN, UK, DE, FR) plus custom recognizers for valuations.
4. Split the masked text into chunks by topic: headings define sections; long sections split where
   the meaning shifts between sentences (semantic breakpoints); very short sections merge with a
   neighbour under the same heading.
5. Embed each chunk and store it with its heading path, page range, venue, document, version,
   approval and access tags.

## Consequences

- No chunk, embedding or log line ever holds restricted data, because masking happens first.
- Chunks follow the content, not the layout; citations point to a page range.
- Masking quality is a release gate, tested per language before release.
