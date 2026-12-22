# 0031. Made-up tags in answers about records

- Status: Accepted (amends [ADR-0021](0021-sentence-citations-and-source-excerpts.md))
- Date: 2026-12-20

## Context

Trying the pause for a missing ID ([ADR-0030](0030-langgraph-question-workflow.md)) by hand showed
answers that failed although the lookup had found the record. Gemini Flash-Lite with prompt v4 made
two mistakes, on the code before ADR-0030 as well:

- It wrote a tag where a number belongs: "The embroidered towel EX-2 weighs [PHONE_1] kg". The prompt
  said that placeholders "stand for personal data and amounts", and the model took any number for
  one. The output check blocked known tags, so the user read "I don't know". It looked only for the
  tags masking writes, so one answer with `[PAR_NUM] kg` passed.
- It replied `NO_ANSWER` when the question called the exhibit by another name next to its ID, as in
  "the bronze horse EX-3".

Five of ten such questions failed. The evaluation missed this: its questions named records by their
ID alone.

## Decision

- **Any text in square brackets must stand in the sources its part cites**, or in the question.
  Otherwise the answer is blocked, as for a wrong number.
- **Prompt v5 limits tags to what a source holds**: the model copies a tag only from the source it
  cites, and writes everything else as it stands.
- **Prompt v5 says what a found lookup is**: the live record of the exhibit or transport the question
  names by its ID, whatever name the question uses for it.
- **Four questions of this kind join the evaluation set.**

## Consequences

- With the same sources and the same model, the five failing questions went from 0 of 15 answers to
  15 of 15.
- A source's own text in square brackets may be repeated only as written. An answer that translates
  it is blocked.
