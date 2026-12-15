"""Run the eval sets: ``uv run python -m evals [set ...] [options]`` in /backend (ADR-0027).

The answers set calls the real model provider unless ``--simulated`` is given: its key is
APP_LLM_API_KEY or secrets/llm_api_key, and APP_LLM_TOOL_MODEL, APP_LLM_ANSWER_MODEL,
APP_LLM_ANSWER_FALLBACK_MODEL and APP_PROMPT_VERSION choose other models or prompts. Results go
to Langfuse when LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set (or the files of the same
names in lower case under /secrets); LANGFUSE_BASE_URL picks the region or a self-hosted
instance. A missed gate ends the run with exit code 1.
"""

import argparse
import logging
import os
import sys
from pathlib import Path

from opentelemetry.sdk.trace import TracerProvider

from evals import report, runner, sets
from evals.world import EVALS, World, embedding_model, model_settings, world
from exhibition_assistant.observability import telemetry
from exhibition_assistant.privacy.masking import Masker

DEFAULT_PAUSE = 4.0  # seconds between questions: Flash-Lite refuses ~24 calls in 30 seconds


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    chosen = arguments.sets or list(sets.SETS)
    unknown = sorted(set(chosen) - set(sets.SETS))
    if unknown:
        sys.exit(f"unknown sets {unknown}; known: {', '.join(sets.SETS)}")
    simulated = arguments.simulated or "answers" not in chosen
    api_key = "" if simulated else runner.secret("APP_LLM_API_KEY") or runner.secret("LLM_API_KEY")
    if not simulated and not api_key:
        sys.exit("no model key: set APP_LLM_API_KEY, fill secrets/llm_api_key or pass --simulated")
    settings = model_settings(
        simulated=simulated,
        api_key=api_key,
        llm_tool_model=os.environ.get("APP_LLM_TOOL_MODEL", ""),
        llm_answer_model=os.environ.get("APP_LLM_ANSWER_MODEL", ""),
        llm_answer_fallback_model=os.environ.get("APP_LLM_ANSWER_FALLBACK_MODEL", ""),
        prompt_version=os.environ.get("APP_PROMPT_VERSION", ""),
    )
    provider = TracerProvider()
    client = runner.langfuse_client(provider)
    telemetry.trace_into(provider, text=runner.enabled(client))
    pause = arguments.pause
    if pause is None:
        pause = 0.0 if simulated else DEFAULT_PAUSE

    masker, embedder = Masker(), embedding_model()
    loop = runner.Loop()
    results = []
    try:
        context = world(settings, masker, embedder)
        built: World = loop.run(context.__aenter__())
        try:
            models = built.models
            name = arguments.run_name or runner.run_name(models)
            plans = runner.plans(built, pause=pause)
            venues = {user: built.venues(user) for user in ("anna", "bohdan", "claire")}
            for set_name in chosen:
                items = sets.items(set_name, venues)[: arguments.limit]
                logging.info("%s: %d items", set_name, len(items))
                results.append(
                    runner.run_set(
                        set_name,
                        items,
                        plans[set_name],
                        client=client,
                        loop=loop,
                        run_name=name,
                        models=models,
                    )
                )
        finally:
            loop.run(context.__aexit__(None, None, None))
    finally:
        loop.close()
        client.flush()
        telemetry.uninstall()
        provider.shutdown()

    langfuse = runner.enabled(client)
    path = report.write(results, arguments.report_dir, langfuse=langfuse)
    summary = report.as_markdown(results, langfuse=langfuse)
    print(summary)  # noqa: T201 - the command's output
    if step_summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(step_summary).open("a", encoding="utf-8") as file:
            file.write(summary)
    logging.info("report: %s", path)
    return 0 if all(result.passed for result in results) else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m evals", description=__doc__)
    parser.add_argument("sets", nargs="*", help=f"any of {', '.join(sets.SETS)}; default: all")
    parser.add_argument("--simulated", action="store_true", help="the simulated model, no key")
    parser.add_argument("--limit", type=int, default=None, help="the first N items of each set")
    parser.add_argument("--pause", type=float, default=None, help="seconds between questions")
    parser.add_argument("--run-name", default=None, help="default: the time and answer model")
    parser.add_argument(
        "--report-dir", type=Path, default=EVALS / "reports", help="default: evals/reports"
    )
    return parser


if __name__ == "__main__":
    sys.exit(main())
