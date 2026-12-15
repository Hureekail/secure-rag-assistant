"""Routes of the three stand-in systems.

Each system has its own record shape, on purpose (design 10.6):

* Fleet API, in-house: flat snake_case records; optional venue filter; FastAPI-style errors.
* Carrier API, external partner: nested camelCase records; no venue filter; its own error
  envelope.
* Document store: version metadata with approval status, and the PDF files.

All of them return restricted fields; the assistant must keep only the safe ones.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.responses import FileResponse, JSONResponse
from pydantic import AwareDatetime, BaseModel

from mock_systems.api.auth import (
    Caller,
    document_reader,
    ingestion_caller,
    user_caller,
)
from mock_systems.api.data import JsonRecord, MockData, StoredVersion
from mock_systems.catalog import DocType, Language, VenueId

TRANSPORT_ID = r"^TR-\d{1,6}$"
DOCUMENT_ID = r"^DOC-[A-Z0-9-]{1,40}$"


def get_data(request: Request) -> MockData:
    data: MockData = request.app.state.data
    return data


Data = Annotated[MockData, Depends(get_data)]
UserCaller = Annotated[Caller, Depends(user_caller)]

health = APIRouter(tags=["health"])
fleet = APIRouter(prefix="/fleet/v1", tags=["fleet API"])
carrier = APIRouter(prefix="/carriers/acme/v2", tags=["carrier API"])
documents = APIRouter(prefix="/documents", tags=["document store"])


@health.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@fleet.get("/transports/{transport_id}")
def get_transport(
    transport_id: Annotated[str, Path(pattern=TRANSPORT_ID)],
    _caller: UserCaller,
    data: Data,
    venue: Annotated[
        list[VenueId] | None,
        Query(description="Return the record only if it belongs to one of these venues."),
    ] = None,
) -> JsonRecord:
    record = data.fleet.get(transport_id)
    if record is None or (venue is not None and record["venue_id"] not in venue):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "transport not found")
    return record


@carrier.get("/shipments/{reference}", response_model=None)
def get_shipment(
    reference: Annotated[str, Path(pattern=TRANSPORT_ID)],
    _caller: UserCaller,
    data: Data,
) -> JsonRecord | JSONResponse:
    record = data.carrier.get(reference)
    if record is None:
        return JSONResponse(
            {
                "error": {
                    "code": "SHIPMENT_NOT_FOUND",
                    "message": "No shipment with this reference.",
                }
            },
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return record


class FileInfo(BaseModel):
    media_type: str
    size_bytes: int
    sha256: str
    url: str


class DocumentVersionInfo(BaseModel):
    document_id: str
    version: int
    title: str
    doc_type: DocType
    venues: list[VenueId]
    language: Language
    status: str
    uploaded_at: AwareDatetime
    approved_at: AwareDatetime | None
    changed_at: AwareDatetime
    file: FileInfo


class DocumentVersionList(BaseModel):
    items: list[DocumentVersionInfo]


def _info(stored: StoredVersion) -> DocumentVersionInfo:
    document, version = stored.document, stored.version
    return DocumentVersionInfo(
        document_id=document.id,
        version=version.version,
        title=document.title,
        doc_type=document.doc_type,
        venues=list(document.venues),
        language=document.language,
        status=version.status,
        uploaded_at=version.uploaded_at,
        approved_at=version.approved_at,
        changed_at=version.changed_at,
        file=FileInfo(
            media_type="application/pdf",
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            url=f"/documents/{document.id}/versions/{version.version}/file",
        ),
    )


@documents.get("")
def list_document_versions(
    _caller: Annotated[Caller, Depends(ingestion_caller)],
    data: Data,
    changed_since: Annotated[
        AwareDatetime | None,
        Query(description="Only versions uploaded or approved after this time."),
    ] = None,
) -> DocumentVersionList:
    """Every version in the store, drafts and secret document types included."""
    selected = [
        stored
        for stored in data.versions
        if changed_since is None or stored.version.changed_at > changed_since
    ]
    selected.sort(key=lambda s: (s.version.changed_at, s.document.id, s.version.version))
    return DocumentVersionList(items=[_info(stored) for stored in selected])


@documents.get("/{document_id}/versions/{version}/file", response_class=FileResponse)
def download_document_version(
    document_id: Annotated[str, Path(pattern=DOCUMENT_ID)],
    version: Annotated[int, Path(ge=1, le=10_000)],
    _caller: Annotated[Caller, Depends(document_reader)],
    data: Data,
) -> FileResponse:
    stored = data.find_version(document_id, version)
    if stored is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document version not found")
    return FileResponse(
        stored.path,
        media_type="application/pdf",
        filename=f"{document_id}-v{version}.pdf",
        headers={"ETag": f'"{stored.sha256}"', "X-Content-Type-Options": "nosniff"},
    )
