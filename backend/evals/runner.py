"""Runs eval sets as Langfuse experiments, or locally when no Langfuse keys are set (ADR-0027).

Each set is one experiment run: an item's task runs the real code, code scores the result, and
the release gates of evals/gates.yaml are checked over the whole run. With Langfuse keys, the
sets are kept as Langfuse datasets, each run is linked to its dataset, and every item is one
trace holding the workflow's own spans: the masked prompts and replies of each model call
(ADR-0026), the steps and their times. Without keys, the same run happens locally.

The workflow runs in an event loop of its own, on a background thread, so its HTTP clients and
locks stay in one loop for the whole run; each item's task waits for its question there, in the
trace context of the experiment item.
"""

import asyncio
import contextvars
import logging
import os
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final, TypeVar

from langfuse import Langfuse
from langfuse.api import DatasetItem
from langfuse.experiment import Evaluation
from langfuse.span_filter import is_langfuse_span
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider

from evals import scoring, sets
from evals.scoring import Gate, Item, Score
from evals.sets import EvalItem
from evals.world import ROOT, World
from exhibition_assistant.observability import telemetry

T = TypeVar("T")

SECRETS: Final = ROOT / "secrets"
DATASET_PREFIX: Final = "evals/"
logger = logging.getLogger("evals")


# ---- Langfuse ----


def secret(name: str) -> str:
    """An environment variable, or the file of the same name in lower case under /secrets."""
    value = os.environ.get(name, "")
    path = SECRETS / name.lower()
    if not value and path.is_file():
        value = path.read_text("utf-8").strip()
    return value


def langfuse_client(provider: TracerProvider) -> Langfuse:
    """A client for the keys given; without them a disabled one, and the run stays local."""
    public, private = secret("LANGFUSE_PUBLIC_KEY"), secret("LANGFUSE_SECRET_KEY")
    if not (public and private):
        logging.getLogger("langfuse").setLevel(logging.CRITICAL)  # it would warn on every call
        return Langfuse(public_key="", secret_key="", tracing_enabled=False)
    client = Langfuse(
        public_key=public,
        secret_key=private,
        base_url=os.environ.get("LANGFUSE_BASE_URL") or None,
        tracer_provider=provider,
        should_export_span=_exported,
        environment="evals",
    )
    if not client.auth_check():
        msg = "Langfuse refused the keys: check LANGFUSE_PUBLIC_KEY, _SECRET_KEY and _BASE_URL"
        raise SystemExit(msg)
    return client


def _exported(span: ReadableSpan) -> bool:
    scope = span.instrumentation_scope
    return is_langfuse_span(span) or (scope is not None and scope.name == telemetry.SCOPE)


def enabled(client: Langfuse) -> bool:
    return bool(client._tracing_enabled)


def _dataset_items(client: Langfuse, name: str, chosen: Sequence[EvalItem]) -> list[DatasetItem]:
    """The set as a Langfuse dataset: created if missing, its items upserted by ID."""
    dataset = DATASET_PREFIX + name
    try:
        client.get_dataset(dataset)
    except Exception:
        client.create_dataset(name=dataset, description=f"evals/{name} in the repository")
    for item in chosen:
        client.create_dataset_item(
            dataset_name=dataset,
            id=item.id,
            input=dict(item.input),
            expected_output=dict(item.expected),
            metadata={**item.metadata, "id": item.id},
        )
    wanted = {item.id for item in chosen}
    by_id = {item.id: item for item in client.get_dataset(dataset).items if item.id in wanted}
    return [by_id[item.id] for item in chosen]


# ---- the workflow's own loop ----


class Loop:
    """An event loop on a background thread that runs coroutines in the caller's context."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()

    def run(self, coroutine: Coroutine[Any, Any, T]) -> T:
        context = contextvars.copy_context()
        done: Future[T] = Future()

        def start() -> None:
            task = self._loop.create_task(coroutine, context=context)
            task.add_done_callback(lambda finished: _settle(finished, done))

        self._loop.call_soon_threadsafe(start)
        return done.result()

    def close(self) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join()
        self._loop.close()


def _settle(task: "asyncio.Task[T]", done: "Future[T]") -> None:
    if task.cancelled():
        done.cancel()
    elif (error := task.exception()) is not None:
        done.set_exception(error)
    else:
        done.set_result(task.result())


# ---- one set ----


@dataclass(frozen=True, slots=True)
class SetResult:
    name: str
    run_name: str
    items: list[Item]
    gates: list[Gate]
    seconds: float
    models: Mapping[str, str] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return all(gate.passed for gate in self.gates)


Task = Callable[[Mapping[str, Any]], Awaitable[Mapping[str, Any]]]


@dataclass(frozen=True, slots=True)
class Plan:
    """What a set runs and how it is scored."""

    task: Task
    score: Callable[[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]], list[Score]]
    gates: Callable[[Sequence[Item], Mapping[str, Any]], list[Gate]]
    pause: float = 0.0  # seconds between items, for the provider's rate limits


def plans(world: World, *, pause: float) -> dict[str, Plan]:
    async def answer(given: Mapping[str, Any]) -> Mapping[str, Any]:
        observed = await world.ask(given["user"], given["question"], given.get("reply"))
        return observed.as_output()

    async def nearest(given: Mapping[str, Any]) -> Mapping[str, Any]:
        found = await world.search.search(given["question"], world.venues(given["user"]), limit=3)
        return {"documents": [passage.document_id for passage in found]}

    async def support(given: Mapping[str, Any]) -> Mapping[str, Any]:
        (score,) = await asyncio.to_thread(world.support.scores, [(given["part"], given["source"])])
        return {"support": round(score, 4), "threshold": world.support.threshold}

    return {
        "answers": Plan(answer, scoring.score_answer, scoring.answer_gates, pause),
        "retrieval": Plan(
            nearest, _ignore_metadata(scoring.score_retrieval), scoring.retrieval_gates
        ),
        "grounding": Plan(
            support, _ignore_metadata(scoring.score_grounding), scoring.grounding_gates
        ),
        "masking": Plan(
            _masking_task(world), _ignore_metadata(scoring.score_masking), scoring.masking_gates
        ),
    }


def _ignore_metadata(
    score: Callable[[Mapping[str, Any], Mapping[str, Any]], list[Score]],
) -> Callable[[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]], list[Score]]:
    return lambda expected, output, _metadata: score(expected, output)


def _masking_task(world: World) -> Task:
    async def mask(given: Mapping[str, Any]) -> Mapping[str, Any]:
        return {"masked": await asyncio.to_thread(_mask, world, given)}

    return mask


def _mask(world: World, given: Mapping[str, Any]) -> str:
    return world.masker.mask(given["text"], given["language"]).text


def run_set(  # noqa: PLR0913 - one run's settings
    name: str,
    chosen: Sequence[EvalItem],
    plan: Plan,
    *,
    client: Langfuse,
    loop: Loop,
    run_name: str,
    models: Mapping[str, str],
) -> SetResult:
    gates = sets.gates()
    scored: dict[str, Item] = {}
    by_id = {item.id: item for item in chosen}

    def task(*, item: Any, **_: Any) -> Mapping[str, Any]:
        eval_item = by_id[_field(item, "metadata")["id"]]
        if plan.pause and scored:
            time.sleep(plan.pause)
        try:
            output = loop.run(_coroutine(plan.task, eval_item.input))
        except Exception:
            logger.exception("%s did not finish", eval_item.id)
            raise
        scores = plan.score(eval_item.expected, output, eval_item.metadata)
        scored[eval_item.id] = Item(
            eval_item.id, eval_item.expected, output, eval_item.metadata, scores
        )
        logger.info("%s %s", eval_item.id, _flags(scores))
        return output

    def evaluate(
        *,
        input: Any,  # noqa: A002 - the SDK's names
        output: Any,
        expected_output: Any,
        metadata: dict[str, Any] | None,
        **_: Any,
    ) -> list[Evaluation]:
        del input, output, expected_output  # scored with the task, from the same data
        return [_evaluation(score) for score in scored[(metadata or {})["id"]].scores]

    def checked(items: Sequence[Item]) -> list[Gate]:
        """The set's gates, and one that fails the run when an item never finished."""
        finished = Gate("items_finished", len(items) / len(chosen), 1.0, "min", len(chosen))
        return [finished, *plan.gates(items, gates)]

    def run_gates(**_: Any) -> list[Evaluation]:
        results = [gate for gate in checked(list(scored.values())) if gate.evaluated]
        return [
            Evaluation(
                name=f"gate_{gate.name}",
                value=gate.value,
                comment=f"{'pass' if gate.passed else 'FAIL'}: {gate.kind} {gate.limit}",
            )
            for gate in results
        ]

    data: list[Any] = (
        _dataset_items(client, name, chosen)
        if enabled(client)
        else [
            {
                "input": dict(item.input),
                "expected_output": dict(item.expected),
                "metadata": {**item.metadata, "id": item.id},
            }
            for item in chosen
        ]
    )
    started = time.perf_counter()
    client.run_experiment(
        name=DATASET_PREFIX + name,
        run_name=run_name,
        description=f"{name}: {models.get('provider', '')} {models.get('answer', '')}".strip(),
        data=data,
        task=task,
        evaluators=[evaluate],
        run_evaluators=[run_gates],
        max_concurrency=1,
        metadata={key: str(value) for key, value in models.items()},
    )
    items = [scored[item.id] for item in chosen if item.id in scored]
    return SetResult(
        name=name,
        run_name=run_name,
        items=items,
        gates=checked(items),
        seconds=round(time.perf_counter() - started, 1),
        models=models if name == "answers" else {},
    )


async def _coroutine(task: Task, given: Mapping[str, Any]) -> Mapping[str, Any]:
    return await task(given)


def _field(item: Any, name: str) -> Any:
    """A field of a local item (a dict) or of a Langfuse dataset item."""
    return item[name] if isinstance(item, Mapping) else getattr(item, name)


def _evaluation(score: Score) -> Evaluation:
    if isinstance(score.value, bool):
        return Evaluation(
            name=score.name, value=score.value, comment=score.comment, data_type="BOOLEAN"
        )
    return Evaluation(name=score.name, value=score.value, comment=score.comment)


def _flags(scores: Sequence[Score]) -> str:
    failed = [score.name for score in scores if score.value is False]
    return "ok" if not failed else "failed: " + ", ".join(failed)


def run_name(models: Mapping[str, str]) -> str:
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    return f"{stamp} {models.get('answer', models.get('provider', ''))}".strip()
