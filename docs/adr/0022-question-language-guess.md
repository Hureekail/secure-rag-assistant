# 0022. A guess of the question's language, for masking and "I don't know"

- Status: Accepted
- Date: 2026-12-14

## Context

A question's language is not given, so masking ran the name models of all four languages on
every question. German writes every noun with a capital, and the English and French models
took runs of capitalised German words for names: "Wie werden Objekte innerhalb des Hauses
transportiert?" was stored as "[PERSON_1] innerhalb des Hauses transportiert?". Search and the
model then got a question without its subject, and German users got "I don't know" to questions
the documents answer. The masking tests had no German question with capitalised nouns.

The fixed texts, such as "I don't know", followed the browser's language
([ADR-0018](0018-minimal-chat-page.md)), so a German question in an English browser got its
"I don't know" in English.

Running only the guessed language's name model was tried first and rejected: the small models
miss names in short questions that another language's model finds. With English alone, "Ring
Iryna Tkachenko on ..." kept the name; with German alone, "Bitte rufen Sie Hannah Schmidt an"
did.

## Decision

1. **A guess, not a model.** `language.py` guesses a question's language from its words.
   Cyrillic letters mean Ukrainian, the only supported language that uses them. Otherwise the
   guess is the language whose common short words (articles, prepositions, question words,
   pronouns, auxiliary verbs) the question uses at least twice as often as any other. When the
   words do not tell, as in "And TR-1?" or a bare name, there is no guess. No new dependency.
2. **Masking keeps every name model, and checks their names.** The name models of all four
   languages still run on each question. When the language is clear, a name found by a model
   is dropped if the question's own model tags none of its capitalised words as a proper noun.
   German tags "Wie werden Objekte" as an adverb, a verb and a noun, so it stays. Patterns
   (phones, e-mail addresses, amounts) and titled names ("Frau Vogel") are kept as found.
   Without a guess, masking works as before. Documents are not affected: indexing knows each
   PDF's language.
3. **"I don't know" follows the question.** The server's fixed texts take the guessed language
   of the stored question, and the browser's language when there is no guess.

## Consequences

- German questions keep their words. Masking recall stays at 100% on every evaluation set,
  now also measured on the question path, which masks each text as a question.
- A name that the question's own model tags only as common words, such as a surname that is
  also a noun, written without a first name the model knows, is no longer masked in that
  question. Names with a title are always masked. The recall gate on the evaluation sets
  guards this.
- Places that a model takes for names, such as "Leipzig" or "Lyon", are still masked in
  questions when the question's own model tags them as proper nouns, as before.
- A question that mixes languages may get a wrong guess. Then the check uses the wrong grammar
  and "I don't know" comes in the wrong language; a question without a clear guess keeps the
  old behaviour.
- The check parses the question once more with one spaCy model, about a millisecond.
