Questions for a decision model about one reply of the assistant. Each question writes one score:
the probability of "yes", from 0 to 1.

The model gets two fields: `input`, the request with its instructions, earlier turns, sources and
question, and `output`, the reply.

## missed_answer (yes/no)

Is the reply in `output` exactly NO_ANSWER although the sources in `input` hold information that
answers the question?

- Yes: the reply is NO_ANSWER and a source answers the question.
- No: the reply is not NO_ANSWER, or no source answers the question.

## same_language (yes/no)

Is the reply in `output` written in the language of the question in `input`, or is it exactly
NO_ANSWER?

- Yes: same language, or NO_ANSWER.
- No: another language.

## on_topic (yes/no)

Is the reply in `output` exactly NO_ANSWER, or does it address the question asked in `input`?

- Yes: it addresses the question, or is NO_ANSWER.
- No: it addresses another question.
