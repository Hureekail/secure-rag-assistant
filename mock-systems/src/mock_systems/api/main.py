"""Application factory: ``uvicorn mock_systems.api.main:create_app --factory``."""

from fastapi import FastAPI

from mock_systems import __version__
from mock_systems.api import routes
from mock_systems.api.auth import TokenVerifier
from mock_systems.api.data import MockData, load_data
from mock_systems.api.settings import Settings


def create_app(
    settings: Settings | None = None,
    *,
    verifier: TokenVerifier | None = None,
    data: MockData | None = None,
) -> FastAPI:
    settings = settings or Settings()
    app = FastAPI(
        title="Existing systems (stand-ins)",
        version=__version__,
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )
    app.state.settings = settings
    app.state.verifier = verifier or TokenVerifier.from_jwks_url(
        issuer=settings.jwt_issuer, audience=settings.jwt_audience, jwks_url=settings.jwks_url
    )
    app.state.data = data or load_data(settings.documents_dir)
    for router in (routes.health, routes.fleet, routes.carrier, routes.documents):
        app.include_router(router)
    return app
