from fastapi import FastAPI
from fastapi.testclient import TestClient

from exhibition_assistant.api.health import DatabaseProbe, get_database_probe


def _probe_returning(result: bool) -> DatabaseProbe:
    async def probe() -> bool:
        return result

    return probe


def test_liveness_answers_without_touching_the_database(app: FastAPI, client: TestClient) -> None:
    def failing_probe() -> DatabaseProbe:
        raise AssertionError("liveness must not check the database")

    app.dependency_overrides[get_database_probe] = failing_probe

    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_is_ok_when_the_database_answers(app: FastAPI, client: TestClient) -> None:
    app.dependency_overrides[get_database_probe] = lambda: _probe_returning(True)

    response = client.get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_is_503_when_the_database_is_down(app: FastAPI, client: TestClient) -> None:
    app.dependency_overrides[get_database_probe] = lambda: _probe_returning(False)

    response = client.get("/readyz")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
