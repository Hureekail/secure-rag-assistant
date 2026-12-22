# Model judges in Langfuse

Judges score answers that have no answer key: live questions from museum staff, and evaluation
runs as a second opinion beside the code scores ([ADR-0032](../../docs/adr/0032-judges-and-ratings-in-langfuse.md)).
They run on Langfuse's servers; this folder keeps their prompts under review, so a change to a
judge is a change to the repository first, then an update in Langfuse, by hand or through its API
(`/api/public/v2/evaluators`).

They are signals, never release gates: a judge is a model and varies from run to run. The gates in
`../gates.yaml` stay with code.

| Evaluator in Langfuse | Kind | Model | Prompt | Scores |
| --- | --- | --- | --- | --- |
| `grounded` | LLM-as-a-judge, with reasoning | `gemini-3.1-flash-lite` | [grounded.md](grounded.md) | `grounded`: 0, 0.5 or 1 |
| `answer-checks` | decision model, yes/no | `gemini-decision-1` | [answer-checks.md](answer-checks.md) | `missed_answer`, `same_language`, `on_topic`: P(yes) |

One rule, "every written answer", runs both on **observations**, not traces: the generations whose
metadata has `attributes.purpose` = `answer`, in the environments `development` (the app) and
`sdk-experiment` (evaluation runs, as Langfuse labels them), every one (sampling 100 %). A trace's top level is the web request and holds no text, and a question that
waited for an ID spans two requests; the answer generation holds the whole request, with its
sources, and the reply. Variables: `{{input}}` is the observation's input, `{{output}}` its
output.

A judge sees the masked request and reply as the model provider got them (ADR-0026): never a
value a placeholder stands for.

Each judgement is one more request to the model provider, on the app's key; free quotas count per
model, so the judges do not use up those of the answer model. The free tier takes 15 requests a
minute for `gemini-3.1-flash-lite`: judging many past answers at once goes over it, and Langfuse
retries the rest later. To pause the judges, turn the rule off in Langfuse.
