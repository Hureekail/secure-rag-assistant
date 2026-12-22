import json
import re
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from exhibition_assistant.config import Settings, load_settings
from exhibition_assistant.db import create_pool
from exhibition_assistant.llm.model import Message, ModelBusyError
from exhibition_assistant.llm.simulated import SimulatedModel
from exhibition_assistant.main import create_app
from exhibition_assistant.services import (
    Services,
    create_assistant,
    create_auth_service,
    create_model,
    create_tool_runner,
)
from exhibition_assistant.tools.exhibits import create_collections_pool
from exhibition_assistant.tools.runner import ToolRunner
from tests.fakes import (
    TEST_SESSION_KEY,
    Clock,
    FakeSearch,
    MemoryExhibits,
    MemorySessionStore,
    MemoryTransports,
    PatternFinder,
    make_settings,
    memory_checkpointer,
)


def test_secrets_are_read_from_files(tmp_path: Path) -> None:
    (tmp_path / "app_database_password").write_text("from-a-secret-file")
    (tmp_path / "app_oidc_client_secret").write_text("client-secret-from-a-file")
    (tmp_path / "app_session_key").write_text(TEST_SESSION_KEY + "\n")

    settings = load_settings(tmp_path)

    assert settings.database_password.get_secret_value() == "from-a-secret-file"
    assert settings.oidc_client_secret.get_secret_value() == "client-secret-from-a-file"
    assert settings.session_master_key() == bytes.fromhex(TEST_SESSION_KEY)


def test_secret_values_never_appear_in_repr(tmp_path: Path) -> None:
    (tmp_path / "app_database_password").write_text("from-a-secret-file")
    (tmp_path / "app_session_key").write_text(TEST_SESSION_KEY)

    settings = load_settings(tmp_path)

    for text in [repr(settings), str(settings.model_dump())]:
        assert "from-a-secret-file" not in text
        assert TEST_SESSION_KEY not in text


def test_missing_secrets_directory_falls_back_to_defaults(tmp_path: Path) -> None:
    settings = load_settings(tmp_path / "does-not-exist")

    assert settings.database_password.get_secret_value() == ""


def test_environment_variables_override_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_DATABASE_HOST", "db.internal")

    assert Settings().database_host == "db.internal"


@pytest.mark.parametrize(
    ("environment", "docs_status"),
    [("development", 200), ("test", 200), ("production", 404)],
)
def test_api_docs_are_hidden_in_production(
    services: Services, environment: str, docs_status: int
) -> None:
    settings = make_settings(
        environment=environment, public_url="https://assistant.example", cookie_secure=True
    )

    with TestClient(create_app(settings, services=services)) as client:
        assert client.get("/api/docs").status_code == docs_status
        assert client.get("/api/openapi.json").status_code == docs_status


@pytest.mark.parametrize(
    "overrides",
    [
        {"public_url": "http://assistant.example"},
        {"public_url": "https://assistant.example", "cookie_secure": False},
    ],
)
def test_production_needs_https_and_secure_cookies(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="production requires"):
        make_settings(environment="production", **overrides)


@pytest.mark.parametrize(
    "url",
    [
        "assistant.example",
        "ftp://assistant.example",
        "https://",
        "https://assistant.example/",
        "https://assistant.example/app",
        "https://assistant.example?next=/",
        "https://assistant.example#top",
    ],
)
def test_the_public_url_is_a_bare_origin(url: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(public_url=url)


@pytest.mark.parametrize("field", ["document_store_url", "fleet_api_url", "carrier_api_url"])
@pytest.mark.parametrize(
    "url", ["existing-api:8000", "http://existing-api:8000/", "http://existing-api:8000/v1?x=1"]
)
def test_the_urls_of_existing_systems_are_bare_http_urls(field: str, url: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(**{field: url})


@pytest.mark.parametrize("seconds", [0, -1, 31])
def test_the_lookup_timeout_is_bounded(seconds: float) -> None:
    with pytest.raises(ValidationError):
        make_settings(lookup_timeout_seconds=seconds)


def test_the_collections_password_is_read_from_its_file(tmp_path: Path) -> None:
    (tmp_path / "app_collections_db_password").write_text("from-a-file")

    assert load_settings(tmp_path).collections_db_password.get_secret_value() == "from-a-file"


def test_a_secret_document_type_can_never_be_indexed() -> None:
    with pytest.raises(ValidationError, match="secret document types cannot be indexed"):
        make_settings(indexed_document_types=["memo", "insurance_schedule"])


def test_the_ingestion_secret_is_read_from_its_file(tmp_path: Path) -> None:
    (tmp_path / "app_ingestion_client_secret").write_text("from-a-file")

    assert load_settings(tmp_path).ingestion_client_secret.get_secret_value() == "from-a-file"


def test_urls_and_cookie_names_follow_the_public_url() -> None:
    secure = make_settings(public_url="https://assistant.example:8443", cookie_secure=True)
    local = make_settings(public_url="http://localhost:8080", cookie_secure=False)

    assert secure.public_origin == "https://assistant.example:8443"
    assert secure.oidc_redirect_uri == "https://assistant.example:8443/api/auth/callback"
    assert (secure.session_cookie_name, secure.login_cookie_name) == (
        "__Host-assistant_session",
        "__Host-assistant_login",
    )
    assert (local.session_cookie_name, local.login_cookie_name) == (
        "assistant_session",
        "assistant_login",
    )


@pytest.mark.parametrize("key", ["", "00" * 31, "zz" * 32, "0" * 65, " "])
def test_a_missing_or_weak_session_key_is_refused(key: str) -> None:
    with pytest.raises(ValueError, match="session_key"):
        make_settings(session_key=key).session_master_key()


@pytest.mark.parametrize("key", ["", "00" * 31, "zz" * 32])
def test_a_missing_or_weak_document_key_is_refused(key: str) -> None:
    with pytest.raises(ValueError, match="document_key"):
        make_settings(document_key=key).document_master_key()


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"oidc_client_secret": ""}, RuntimeError),
        ({"session_key": ""}, ValueError),
    ],
)
def test_the_app_refuses_to_start_without_its_secrets(
    overrides: dict[str, Any], error: type[Exception]
) -> None:
    settings = make_settings(**overrides)

    with pytest.raises(error):
        create_auth_service(settings, http=httpx2.AsyncClient(), store=MemorySessionStore())


def test_the_assistant_refuses_to_start_without_the_document_key() -> None:
    settings = make_settings(document_key="")

    with pytest.raises(ValueError, match="document_key"):
        create_assistant(
            settings,
            pool=create_pool(settings),
            tools=ToolRunner(
                exhibits=MemoryExhibits(), transports=MemoryTransports(), clock=Clock()
            ),
            masker=PatternFinder(),
            search=FakeSearch(),
            model=SimulatedModel(),
            checkpointer=memory_checkpointer(),
        )


def test_the_tools_refuse_to_start_without_the_collections_password() -> None:
    settings = make_settings()
    pool = create_collections_pool(settings)

    with pytest.raises(RuntimeError, match="collections_db_password"):
        create_tool_runner(settings, http=httpx2.AsyncClient(), collections_pool=pool)


# Models (ADR-0016)


@pytest.mark.anyio
async def test_the_simulated_model_is_the_default_and_needs_no_key() -> None:
    settings = make_settings()
    async with httpx2.AsyncClient() as http:
        model = create_model(settings, http=http)
    assert settings.llm_provider == "simulated"
    assert isinstance(model, SimulatedModel)


@pytest.mark.anyio
async def test_a_real_provider_refuses_to_start_without_its_key() -> None:
    settings = make_settings(llm_provider="openai-compatible")
    async with httpx2.AsyncClient() as http:
        with pytest.raises(RuntimeError, match="llm_api_key is missing"):
            create_model(settings, http=http)


@pytest.mark.anyio
async def test_a_real_provider_reads_its_key_from_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "app_llm_api_key").write_text("test-provider-key\n")
    monkeypatch.setenv("APP_LLM_PROVIDER", "openai-compatible")
    monkeypatch.setenv("APP_LLM_ANSWER_MODEL", "gemma-4-31b-it")

    settings = load_settings(tmp_path)
    async with httpx2.AsyncClient() as http:
        model = create_model(settings, http=http)

    assert settings.llm_api_key.get_secret_value() == "test-provider-key"
    assert "test-provider-key" not in repr(settings)
    assert model.provider == "openai-compatible"
    assert model.model_id("tool_choice") == "gemini-3.5-flash-lite"  # the default
    assert model.model_id("answer") == "gemma-4-31b-it"  # set in the environment


@pytest.mark.parametrize(
    "url",
    [
        "http://generativelanguage.googleapis.com/v1beta/openai",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "https://generativelanguage.googleapis.com/v1beta/openai?key=x",
        "https://generativelanguage.googleapis.com/v1beta/openai#x",
        "https:///v1beta/openai",
        "ftp://models.example.test",
    ],
)
def test_the_provider_url_is_https_without_extras(url: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(llm_base_url=url)


@pytest.mark.parametrize(
    ("url", "valid"),
    [
        ("http://egress-proxy:3128", True),
        ("https://egress-proxy:3128/", True),
        ("socks5://egress-proxy:1080", False),
        ("http://egress-proxy:3128/path", False),
        ("egress-proxy:3128", False),
    ],
)
def test_the_model_proxy_is_a_bare_http_url(url: str, valid: bool) -> None:
    if valid:
        assert make_settings(llm_proxy_url=url).llm_proxy_url == url
    else:
        with pytest.raises(ValidationError):
            make_settings(llm_proxy_url=url)


@pytest.mark.parametrize("model_id", ["", "gemma 4", "-gemma", "../etc/passwd", "a" * 101])
def test_a_model_id_must_look_like_one(model_id: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(llm_answer_model=model_id)
    if model_id:
        with pytest.raises(ValidationError):
            make_settings(llm_answer_fallback_model=model_id)
    assert make_settings(llm_answer_model="models/gemma-4-31b-it").llm_answer_model


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("fallback", "asked"),
    [
        ("gemini-3.5-flash-lite", ["gemini-3.5-flash", "gemini-3.5-flash-lite"]),
        (None, ["gemini-3.5-flash"]),  # the default: none
    ],
)
async def test_a_fallback_answers_when_the_answer_model_is_used_up_if_one_is_set(
    fallback: str | None, asked: list[str]
) -> None:
    models: list[str] = []

    def provider(request: httpx2.Request) -> httpx2.Response:
        model = json.loads(request.content)["model"]
        models.append(model)
        if model == "gemini-3.5-flash":
            return httpx2.Response(429)  # its free requests for the day are used up
        return httpx2.Response(200, json={"choices": [{"message": {"content": "12 h [S1]"}}]})

    overrides: dict[str, Any] = {"llm_answer_model": "gemini-3.5-flash"}
    if fallback is not None:
        overrides["llm_answer_fallback_model"] = fallback
    settings = make_settings(
        llm_provider="openai-compatible",
        llm_api_key="test-provider-key",
        llm_max_retries=0,
        **overrides,
    )
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(provider)) as http:
        model = create_model(settings, http=http)
        if fallback is not None:
            assert (await model.complete("answer", [Message("user", "x")])).text == "12 h [S1]"
        else:
            with pytest.raises(ModelBusyError):
                await model.complete("answer", [Message("user", "x")])

    assert models == asked


def test_flash_lite_picks_tools_and_answers_by_default() -> None:
    settings = make_settings()

    assert (settings.llm_tool_model, settings.llm_answer_model) == (
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash-lite",
    )
    assert settings.llm_answer_fallback_model is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"prompt_version": "v9"},
        {"tool_retries": 3},
        {"retrieval_passages": 0},
        {"retrieval_passages": 21},
        {"chat_history_exchanges": 11},
        {"llm_timeout_seconds": 0},
        {"llm_timeout_seconds": 121},
        {"llm_reasoning_effort": "maximum"},
        {"answer_timeout_seconds": 0},
        {"answer_timeout_seconds": 121},
    ],
)
def test_workflow_limits_are_bounded(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        make_settings(**overrides)


def test_a_question_ends_before_the_web_server_gives_up() -> None:
    nginx = Path(__file__).resolve().parents[2] / "frontend" / "nginx" / "default.conf"
    api = re.search(r"location /api/ \{(?P<body>[^}]*)\}", nginx.read_text(encoding="utf-8"))
    assert api is not None
    read_timeout = re.search(r"proxy_read_timeout (\d+)s;", api["body"])
    assert read_timeout is not None

    budget = Settings.model_fields["answer_timeout_seconds"].default
    # Masking, search and storing the turn come on top of the model steps.
    assert budget + 3 <= int(read_timeout[1])
