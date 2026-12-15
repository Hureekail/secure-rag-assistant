"""The Compose file keeps every service but the API away from the internet (ADR-0017)."""

from pathlib import Path
from typing import Any

import yaml

COMPOSE = Path(__file__).resolve().parents[2] / "compose.yaml"


def compose() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    return loaded


def networks_of(service: dict[str, Any]) -> set[str]:
    return set(service.get("networks") or ["default"])


def test_only_the_api_has_a_way_out() -> None:
    config = compose()
    networks = config["networks"]

    joined = {name: networks_of(service) for name, service in config["services"].items()}

    assert networks["internal"] == {"internal": True}
    assert not (networks["outbound"] or {}).get("internal")
    assert [name for name, nets in joined.items() if "outbound" in nets] == ["api"]
    assert all("default" not in nets for nets in joined.values())  # no implicit network
    assert {name for name, nets in joined.items() if "edge" in nets} == {"web", "keycloak"}


def test_the_api_starts_with_the_simulated_model_and_reads_the_key_from_a_file() -> None:
    api = compose()["services"]["api"]

    assert api["environment"]["APP_LLM_PROVIDER"] == "${LLM_PROVIDER:-simulated}"
    assert {"source": "llm_api_key", "target": "app_llm_api_key"} in api["secrets"]
    assert not any("KEY" in name for name in api["environment"])  # keys never in the environment


def test_the_telemetry_export_is_off_by_default_and_its_key_is_a_file() -> None:
    api = compose()["services"]["api"]

    assert api["environment"]["APP_TELEMETRY_ENDPOINT"] == "${OTEL_EXPORTER_OTLP_ENDPOINT:-}"
    assert {"source": "telemetry_headers", "target": "app_telemetry_headers"} in api["secrets"]
