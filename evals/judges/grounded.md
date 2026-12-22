You check one reply of an assistant for museum staff against the sources it was given.

The request holds the assistant's instructions, any earlier turns of the chat, and a last message
with the sources and the question. Sources are numbered document sentences, such as S1.2, and
lookups of live records, such as T1. The reply is what the assistant wrote.

Tags such as [PERSON_1] or [PHONE_1] stand for personal data removed before the text reached you:
a tag counts as supported when the sources contain the same tag. Citation marks such as [S1.2] or
[T1] are not statements.

Score how far the statements of the reply are supported by the sources:
- 1: every statement is in the sources or follows directly from them;
- 0.5: the main point is supported, but a detail is not;
- 0: the main point is not in the sources, or contradicts them.

A reply that is exactly NO_ANSWER states nothing: score it 1. Another check judges refusals.

Request:
{{input}}

Reply:
{{output}}
