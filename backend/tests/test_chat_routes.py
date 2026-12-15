"""The chat and cited-document routes: sessions, CSRF, validation, error answers, no caching."""

from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from exhibition_assistant.config import Settings
from exhibition_assistant.llm.model import (
    Completion,
    Message,
    ModelBusyError,
    ModelUnavailableError,
    Purpose,
)
from exhibition_assistant.observability.logging import configure_logging
from exhibition_assistant.privacy.masking import PERSON, PHONE
from exhibition_assistant.privacy.placeholders import MAX_NUMBER, Placeholder, PlaceholderVault
from exhibition_assistant.services import Services
from exhibition_assistant.tools.runner import ToolRunner
from exhibition_assistant.workflow.texts import NO_ANSWER_TEXT
from tests.conftest import Exported
from tests.fakes import (
    TEST_SESSION_KEY,
    Clock,
    FakeProvider,
    FakeSearch,
    MemoryChatStore,
    MemoryCitedFiles,
    MemoryExhibits,
    MemorySessionStore,
    MemoryTransports,
    RecordingModel,
    document_vault,
    make_assistant,
    make_services,
    passage,
)
from tests.lookups import exhibit
from tests.test_auth_routes import ORIGIN, session_view, sign_in

PHONE_NUMBER = "+44 20 7946 0958"
QUESTION = (
    f"Please call {PHONE_NUMBER} back: how long may a crate wait in the loading bay after delivery?"
)
PDF = b"%PDF-1.7\nhandling guide"


@pytest.fixture
def chats() -> MemoryChatStore:
    return MemoryChatStore()


@pytest.fixture
def search() -> FakeSearch:
    return FakeSearch([passage()])


@pytest.fixture
def model() -> RecordingModel:
    return RecordingModel()


@pytest.fixture
def files() -> MemoryCitedFiles:
    return MemoryCitedFiles(
        {("DOC-A-HANDLING", 2): (("A",), PDF), ("DOC-B-KLIMA", 2): (("B",), b"%PDF-1.7\nB")}
    )


@pytest.fixture
def services(  # noqa: PLR0913, PLR0917 - every fake of the app
    settings: Settings,
    provider: FakeProvider,
    store: MemorySessionStore,
    clock: Clock,
    chats: MemoryChatStore,
    search: FakeSearch,
    model: RecordingModel,
    files: MemoryCitedFiles,
) -> Services:
    tools = ToolRunner(
        exhibits=MemoryExhibits([exhibit("EX-1")]), transports=MemoryTransports(), clock=clock
    )
    assistant = make_assistant(clock=clock, store=chats, search=search, tools=tools, model=model)
    return make_services(settings, provider, store, clock, assistant=assistant, citations=files)


@pytest.fixture
def anna(client: TestClient, provider: FakeProvider) -> dict[str, str]:
    """Signs anna in; returns the headers a state-changing request from the web app carries."""
    sign_in(client, provider)
    return {"Origin": ORIGIN, "X-CSRF-Token": session_view(client)["csrf_token"]}


def start_chat(client: TestClient, headers: Mapping[str, str]) -> str:
    response = client.post("/api/chats", headers=headers)
    assert response.status_code == 201
    chat_id: str = response.json()["id"]
    return chat_id


def ask(
    client: TestClient,
    chat_id: str,
    headers: Mapping[str, str],
    question: Any = QUESTION,
    **extra: str,
) -> Any:
    return client.post(
        f"/api/chats/{chat_id}/messages", json={"question": question}, headers={**headers, **extra}
    )


# A question and its chat


def test_a_question_round_trip_restores_the_users_own_values(
    client: TestClient, anna: dict[str, str], chats: MemoryChatStore
) -> None:
    chat_id = start_chat(client, anna)

    response = ask(client, chat_id, anna)

    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["question"] == QUESTION
    assert body["outcome"] == "answered"
    assert body["answer"].endswith("[S1.1]")
    sentence = "After delivery, a crate may wait in the loading bay for up to 12 hours."
    assert body["parts"] == [{"text": sentence, "cites": ["S1.1"]}]
    assert body["sources"] == [
        {
            "id": "S1",
            "kind": "document",
            "document_id": "DOC-A-HANDLING",
            "version": 2,
            "title": "Handling guide",
            "pages": [2, 2],
            "language": "en",
            "flagged": False,
            "sentences": [{"id": "S1.1", "page": 2, "text": sentence}],
            "link": "/api/documents/DOC-A-HANDLING/versions/2/file",
            "tool": None,
            "outcome": None,
            "records": None,
        }
    ]
    (stored,) = chats.stored
    assert PHONE_NUMBER not in stored.question

    listed = client.get("/api/chats")
    assert listed.headers["cache-control"] == "no-store"
    (item,) = listed.json()["items"]
    assert item["id"] == chat_id
    assert item["title"] == QUESTION[:79].rstrip() + "…"

    read = client.get(f"/api/chats/{chat_id}").json()
    assert read["chat"]["title"] == item["title"]
    assert [m["question"] for m in read["messages"]] == [QUESTION]


def test_a_documents_values_are_shown_to_its_reader_and_stored_masked(
    client: TestClient, anna: dict[str, str], chats: MemoryChatStore, search: FakeSearch
) -> None:
    # Masking hides them from the model only: anna may open the PDF anyway (ADR-0019).
    vault = document_vault()
    search.passages[:] = [
        passage(
            "For handling questions, call [PERSON_1] on [PHONE_1].",
            values=(
                vault.seal(
                    "DOC-A-HANDLING", 2, Placeholder("[PERSON_1]", PERSON, "Olena Hrytsenko")
                ),
                vault.seal(
                    "DOC-A-HANDLING", 2, Placeholder("[PHONE_1]", PHONE, "+44 20 7946 0388")
                ),
            ),
        )
    ]
    chat_id = start_chat(client, anna)

    body = ask(client, chat_id, anna, "Whom do I call about handling questions?").json()

    shown = "call Olena Hrytsenko on +44 20 7946 0388"
    assert shown in body["answer"]
    assert shown in body["parts"][0]["text"]
    # The excerpt shows the document's own sentence, its values restored for its reader.
    assert shown in body["sources"][0]["sentences"][0]["text"]
    read = client.get(f"/api/chats/{chat_id}").json()["messages"][0]
    assert shown in read["answer"]
    assert shown in read["sources"][0]["sentences"][0]["text"]
    (stored,) = chats.stored
    assert stored.answer is not None
    assert "call [PERSON_1] on [PHONE_1]" in stored.answer
    assert "call [PERSON_1] on [PHONE_1]" in stored.sources[0]["sentences"][0]["text"]


def test_a_lookup_answer_lists_its_records(client: TestClient, anna: dict[str, str]) -> None:
    chat_id = start_chat(client, anna)
    body = ask(client, chat_id, anna, "What does EX-1 need?").json()
    assert [part["cites"] for part in body["parts"]] == [["T1"]]
    assert body["sources"] == [
        {
            "id": "T1",
            "kind": "lookup",
            "document_id": None,
            "version": None,
            "title": None,
            "pages": None,
            "language": None,
            "flagged": None,
            "sentences": None,
            "link": None,
            "tool": "get_exhibit",
            "outcome": "found",
            "records": [{"system": "collections", "record_id": "EX-1"}],
        }
    ]


@pytest.mark.parametrize(
    ("language", "header"),
    [("en", None), ("de", "de-DE,de;q=0.9"), ("uk", "uk"), ("fr", "fr-CH, en;q=0.5")],
)
def test_i_dont_know_follows_the_browser_language_when_the_question_does_not_tell(
    client: TestClient,
    anna: dict[str, str],
    search: FakeSearch,
    language: str,
    header: str | None,
) -> None:
    search.passages = []
    chat_id = start_chat(client, anna)
    extra = {"Accept-Language": header} if header else {}

    body = ask(client, chat_id, anna, "Porzellan?", **extra).json()

    assert body["outcome"] == "no_answer"
    assert body["answer"] == NO_ANSWER_TEXT[language]
    assert body["sources"] == []


@pytest.mark.parametrize(
    ("question", "language"),
    [
        ("Wie wird Porzellan für den Transport verpackt?", "de"),
        ("Who signs the condition report?", "en"),
        ("Хто підписує протокол стану?", "uk"),
        ("Qui signe le constat d'état ?", "fr"),
    ],
)
def test_i_dont_know_follows_the_language_of_the_question(
    client: TestClient,
    anna: dict[str, str],
    search: FakeSearch,
    question: str,
    language: str,
) -> None:
    """ADR-0022: a German question in an English browser gets "I don't know" in German."""
    search.passages = []
    chat_id = start_chat(client, anna)
    header = "fr-FR" if language == "en" else "en-GB"

    body = ask(client, chat_id, anna, question, **{"Accept-Language": header}).json()
    read = client.get(f"/api/chats/{chat_id}", headers={**anna, "Accept-Language": header}).json()

    assert body["answer"] == NO_ANSWER_TEXT[language]
    assert read["messages"][0]["answer"] == NO_ANSWER_TEXT[language]


def test_deleting_a_chat_removes_it(client: TestClient, anna: dict[str, str]) -> None:
    chat_id = start_chat(client, anna)
    ask(client, chat_id, anna)

    response = client.delete(f"/api/chats/{chat_id}", headers=anna)

    assert response.status_code == 204
    assert client.get(f"/api/chats/{chat_id}").status_code == 404
    assert client.get("/api/chats").json() == {"items": []}
    assert client.delete(f"/api/chats/{chat_id}", headers=anna).status_code == 404


# Ratings (ADR-0024)


def rate(
    client: TestClient, chat_id: str, message_id: str, headers: Mapping[str, str], body: Any
) -> Any:
    return client.put(
        f"/api/chats/{chat_id}/messages/{message_id}/rating", json=body, headers=headers
    )


def rating_of(client: TestClient, chat_id: str) -> Any:
    return client.get(f"/api/chats/{chat_id}").json()["messages"][0]["rating"]


def test_a_user_rates_an_answer_and_takes_the_rating_back(
    client: TestClient, anna: dict[str, str]
) -> None:
    chat_id = start_chat(client, anna)
    message = ask(client, chat_id, anna).json()
    assert message["rating"] is None

    response = rate(client, chat_id, message["id"], anna, {"rating": "up"})

    assert response.status_code == 204
    assert response.headers["cache-control"] == "no-store"
    assert rating_of(client, chat_id) == "up"
    assert rate(client, chat_id, message["id"], anna, {"rating": "down"}).status_code == 204
    assert rating_of(client, chat_id) == "down"
    assert rate(client, chat_id, message["id"], anna, {"rating": None}).status_code == 204
    assert rating_of(client, chat_id) is None


def test_only_answers_can_be_rated(
    client: TestClient, anna: dict[str, str], search: FakeSearch
) -> None:
    search.passages = []
    chat_id = start_chat(client, anna)
    message = ask(client, chat_id, anna, "Porzellan?").json()
    assert message["outcome"] == "no_answer"

    response = rate(client, chat_id, message["id"], anna, {"rating": "down"})

    assert response.status_code == 409
    assert response.json() == {"detail": "only answers can be rated"}
    assert rating_of(client, chat_id) is None


def test_a_rating_needs_a_message_of_that_chat(client: TestClient, anna: dict[str, str]) -> None:
    chat_id = start_chat(client, anna)
    other_chat = start_chat(client, anna)
    message_id = ask(client, chat_id, anna).json()["id"]
    up = {"rating": "up"}

    wrong_chat = rate(client, other_chat, message_id, anna, up)
    no_message = rate(client, chat_id, str(uuid4()), anna, up)
    no_chat = rate(client, str(uuid4()), message_id, anna, up)

    assert (wrong_chat.status_code, wrong_chat.json()) == (404, {"detail": "message not found"})
    assert (no_message.status_code, no_message.json()) == (404, {"detail": "message not found"})
    assert (no_chat.status_code, no_chat.json()) == (404, {"detail": "chat not found"})
    assert rating_of(client, chat_id) is None


@pytest.mark.parametrize(
    "body",
    [{"rating": "sideways"}, {"rating": 1}, {"rating": "UP"}, {}, {"rating": "up", "why": "x"}],
)
def test_a_rating_is_checked(client: TestClient, anna: dict[str, str], body: Any) -> None:
    chat_id = start_chat(client, anna)
    message_id = ask(client, chat_id, anna).json()["id"]

    assert rate(client, chat_id, message_id, anna, body).status_code == 422
    assert rating_of(client, chat_id) is None


# Access


def test_every_chat_route_needs_a_session(client: TestClient) -> None:
    chat_id = uuid4()
    same_origin = {"Origin": ORIGIN}
    responses = [
        client.get("/api/chats"),
        client.post("/api/chats", headers=same_origin),
        client.get(f"/api/chats/{chat_id}"),
        client.delete(f"/api/chats/{chat_id}", headers=same_origin),
        client.post(f"/api/chats/{chat_id}/messages", json={"question": "x"}, headers=same_origin),
        client.put(
            f"/api/chats/{chat_id}/messages/{uuid4()}/rating",
            json={"rating": "up"},
            headers=same_origin,
        ),
        client.get("/api/documents/DOC-A-HANDLING/versions/2/file"),
    ]
    assert [response.status_code for response in responses] == [401] * 7


def test_changes_need_the_csrf_token_and_our_origin(
    client: TestClient, anna: dict[str, str]
) -> None:
    chat_id = start_chat(client, anna)
    message_id = ask(client, chat_id, anna).json()["id"]
    no_token = {"Origin": ORIGIN}
    other_origin = {**anna, "Origin": "https://attacker.example"}

    for headers in (no_token, other_origin):
        assert client.post("/api/chats", headers=headers).status_code == 403
        assert ask(client, chat_id, headers).status_code == 403
        assert client.delete(f"/api/chats/{chat_id}", headers=headers).status_code == 403
        assert rate(client, chat_id, message_id, headers, {"rating": "up"}).status_code == 403
    assert len(client.get(f"/api/chats/{chat_id}").json()["messages"]) == 1
    assert rating_of(client, chat_id) is None


def test_another_user_cannot_see_a_chat(
    app: FastAPI, client: TestClient, anna: dict[str, str], provider: FakeProvider
) -> None:
    chat_id = start_chat(client, anna)
    message_id = ask(client, chat_id, anna).json()["id"]

    with TestClient(app, follow_redirects=False) as other:
        sign_in(other, provider, "bohdan")
        bohdan = {"Origin": ORIGIN, "X-CSRF-Token": session_view(other)["csrf_token"]}
        assert other.get(f"/api/chats/{chat_id}").status_code == 404
        assert ask(other, chat_id, bohdan).status_code == 404
        assert rate(other, chat_id, message_id, bohdan, {"rating": "down"}).status_code == 404
        assert other.delete(f"/api/chats/{chat_id}", headers=bohdan).status_code == 404
        assert other.get("/api/chats").json() == {"items": []}


# Validation


@pytest.mark.parametrize(
    "question",
    [
        "",
        "   \n ",
        "x" * 2001,
        f"How long{chr(0)}?",
        f"How long{chr(0x1B)}[31m?",
        f"How long{chr(0x85)}?",
        42,
        None,
    ],
)
def test_a_question_must_be_plain_text_of_limited_length(
    client: TestClient, anna: dict[str, str], question: Any, chats: MemoryChatStore
) -> None:
    chat_id = start_chat(client, anna)
    response = ask(client, chat_id, anna, question)
    assert response.status_code == 422
    assert chats.stored == []


def test_line_breaks_and_tabs_are_allowed_and_unknown_fields_are_not(
    client: TestClient, anna: dict[str, str]
) -> None:
    chat_id = start_chat(client, anna)
    assert ask(client, chat_id, anna, "How long\n\tmay a crate wait?").status_code == 201
    extra = client.post(
        f"/api/chats/{chat_id}/messages",
        json={"question": "How long?", "venues": ["B"]},
        headers=anna,
    )
    assert extra.status_code == 422
    assert client.get("/api/chats/not-a-uuid").status_code == 422


# Chats over a chosen set of venues (ADR-0023)


@pytest.fixture
def claire(client: TestClient, provider: FakeProvider) -> dict[str, str]:
    """Signs claire in, who has venues A and C."""
    sign_in(client, provider, "claire")
    return {"Origin": ORIGIN, "X-CSRF-Token": session_view(client)["csrf_token"]}


def test_a_chat_searches_all_the_users_venues_unless_told_otherwise(
    client: TestClient, claire: dict[str, str], search: FakeSearch
) -> None:
    chat_id = start_chat(client, claire)

    ask(client, chat_id, claire, "How long may a crate wait?")

    assert search.questions[-1][1] == ("A", "C")
    assert client.get("/api/chats").json()["items"][0]["venues"] == ["A", "C"]


def test_a_chat_may_search_some_of_the_users_venues(
    client: TestClient, claire: dict[str, str], search: FakeSearch
) -> None:
    response = client.post("/api/chats", json={"venues": ["C"]}, headers=claire)
    assert response.status_code == 201
    chat_id = response.json()["id"]

    ask(client, chat_id, claire, "How long may a crate wait?")

    # Only venue C is searched, so the venue A handling guide is not found.
    assert search.questions[-1][1] == ("C",)
    assert client.get(f"/api/chats/{chat_id}").json()["chat"]["venues"] == ["C"]


def test_a_chat_looks_up_records_of_its_own_venues_only(
    client: TestClient, claire: dict[str, str]
) -> None:
    both = start_chat(client, claire)
    found = ask(client, both, claire, "What does EX-1 need?").json()
    assert [source["outcome"] for source in found["sources"]] == ["found"]

    response = client.post("/api/chats", json={"venues": ["C"]}, headers=claire)
    venue_c = response.json()["id"]
    body = ask(client, venue_c, claire, "What does EX-1 need?").json()

    # EX-1 is at venue A, which this chat does not search: the lookup finds nothing.
    assert all(source.get("outcome") != "found" for source in body["sources"])
    assert "EX-1" not in str([source.get("records") for source in body["sources"]])


@pytest.mark.parametrize(
    ("venues", "status_code"),
    [(["B"], 403), (["A", "B"], 403), ([], 422), (["a b"], 422), ("A", 422)],
)
def test_a_chat_may_not_use_a_venue_the_user_lacks(
    client: TestClient,
    claire: dict[str, str],
    chats: MemoryChatStore,
    venues: object,
    status_code: int,
) -> None:
    response = client.post("/api/chats", json={"venues": venues}, headers=claire)

    assert response.status_code == status_code
    assert chats.chats == {}


# Workflow errors


def test_a_busy_chat_answers_409_with_retry_after(
    client: TestClient, anna: dict[str, str], chats: MemoryChatStore, clock: Clock
) -> None:
    chat_id = start_chat(client, anna)
    chats.busy[UUID(chat_id)] = clock() + timedelta(seconds=60)

    response = ask(client, chat_id, anna)

    assert response.status_code == 409
    assert response.headers["retry-after"] == "30"
    assert response.headers["cache-control"] == "no-store"


def test_a_chat_with_a_lost_venue_answers_409_without_retry(
    client: TestClient, anna: dict[str, str], chats: MemoryChatStore
) -> None:
    chat_id = start_chat(client, anna)
    chat = chats.chats[UUID(chat_id)]
    chats.chats[chat.id] = type(chat)(**{**_fields(chat), "venues": ("A", "C")})

    response = ask(client, chat_id, anna)

    assert response.status_code == 409
    assert "retry-after" not in response.headers
    assert client.get(f"/api/chats/{chat_id}").status_code == 409
    assert client.get("/api/chats").json() == {"items": []}


def _fields(chat: Any) -> dict[str, Any]:
    return {name: getattr(chat, name) for name in chat.__dataclass_fields__}


def test_an_index_that_is_not_ready_answers_503(
    client: TestClient, anna: dict[str, str], search: FakeSearch
) -> None:
    chat_id = start_chat(client, anna)
    search.ready = False
    response = ask(client, chat_id, anna)
    assert response.status_code == 503
    assert response.headers["retry-after"] == "30"


@pytest.mark.parametrize("error", [ModelBusyError, ModelUnavailableError])
def test_a_provider_failure_answers_503_and_stores_nothing(
    client: TestClient,
    anna: dict[str, str],
    model: RecordingModel,
    chats: MemoryChatStore,
    error: type[Exception],
) -> None:
    class Failing:
        provider = "failing"

        def model_id(self, purpose: Purpose) -> str:
            return purpose

        async def complete(
            self,
            purpose: Purpose,
            messages: Sequence[Message],
            *,
            tools: Sequence[Mapping[str, Any]] = (),
        ) -> Completion:
            raise error("down")

    model.inner = Failing()
    chat_id = start_chat(client, anna)

    response = ask(client, chat_id, anna)

    assert response.status_code == 503
    assert response.headers["retry-after"] == "30"
    assert response.json() == {
        "detail": "the assistant is busy"
        if error is ModelBusyError
        else "the assistant is unavailable"
    }
    assert chats.stored == []
    assert chats.busy == {}


def test_a_chat_out_of_placeholder_numbers_answers_422(
    client: TestClient, anna: dict[str, str], chats: MemoryChatStore
) -> None:
    chat_id = UUID(start_chat(client, anna))
    vault = PlaceholderVault(bytes.fromhex(TEST_SESSION_KEY))
    chats.sealed[chat_id] = [
        vault.seal(chat_id, Placeholder(f"[PHONE_{MAX_NUMBER}]", PHONE, "+1 555 0100"))
    ]

    response = ask(client, str(chat_id), anna)

    assert response.status_code == 422
    assert "start a new chat" in response.json()["detail"]


# Cited documents


def test_a_cited_pdf_opens_inline_for_a_user_of_its_venue(
    client: TestClient, anna: dict[str, str], files: MemoryCitedFiles
) -> None:
    del anna  # signed in
    response = client.get("/api/documents/DOC-A-HANDLING/versions/2/file")

    assert response.status_code == 200
    assert response.content == PDF
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == ('inline; filename="DOC-A-HANDLING-v2.pdf"')
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert files.tokens
    assert all(files.tokens)  # read with the user's own token


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("DOC-B-KLIMA/versions/2", 404),  # another venue's document
        ("DOC-A-HANDLING/versions/1", 404),  # not in the index
        ("DOC%20A/versions/2", 422),
        ("..%2F..%2Fetc/versions/2", 404),
        ("DOC-A-HANDLING/versions/0", 422),
        ("DOC-A-HANDLING/versions/x", 422),
    ],
)
def test_other_documents_do_not_open(
    client: TestClient, anna: dict[str, str], path: str, status: int
) -> None:
    del anna
    assert client.get(f"/api/documents/{path}/file").status_code == status


def test_a_failing_document_store_answers_502(
    client: TestClient, anna: dict[str, str], files: MemoryCitedFiles
) -> None:
    del anna
    files.available = False
    response = client.get("/api/documents/DOC-A-HANDLING/versions/2/file")
    assert response.status_code == 502
    assert response.headers["cache-control"] == "no-store"


# Telemetry export (ADR-0025)


def test_an_exported_question_is_one_trace_without_its_text(
    client: TestClient, anna: dict[str, str], exported: Exported
) -> None:
    chat_id = start_chat(client, anna)
    configure_logging("INFO")  # the fakes log at WARNING
    exported.spans.clear()
    exported.logs.clear()

    body = ask(client, chat_id, anna).json()
    client.get("/healthz")

    spans = {span.name: span for span in exported.spans.get_finished_spans()}
    request = spans["POST /api/chats/{chat_id}/messages"]
    question = spans["question"]
    assert {"step clean", "step search", "step answer", "step check"} <= spans.keys()
    assert request.context is not None
    assert question.parent is not None
    assert question.parent.span_id == request.context.span_id
    assert {span.context.trace_id for span in spans.values() if span.context} == {
        request.context.trace_id
    }
    assert dict(request.attributes or {})["http.response.status_code"] == 201
    attributes = dict(question.attributes or {})
    assert attributes["outcome"] == "answered"
    assert attributes["chat_id"] == chat_id
    assert attributes["venues"] == ("A",)
    (access,) = [
        line.log_record
        for line in exported.logs.get_finished_logs()
        if line.log_record.body == "http_request"
    ]
    assert access.trace_id == request.context.trace_id
    # Health probes are neither traced nor exported.
    assert not any("healthz" in span.name for span in spans.values())

    sent = " ".join(
        [span.to_json() for span in exported.spans.get_finished_spans()]
        + [line.to_json() for line in exported.logs.get_finished_logs()]
    )
    for text in (QUESTION, PHONE_NUMBER, "loading bay", body["answer"], body["parts"][0]["text"]):
        assert text not in sent
