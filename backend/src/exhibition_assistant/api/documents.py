"""Cited PDFs: the link in an answer's source list opens the file, venue checked again."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request, Response

from exhibition_assistant.auth.dependencies import require_session
from exhibition_assistant.auth.service import Session
from exhibition_assistant.ingestion.source import DOCUMENT_ID_PATTERN
from exhibition_assistant.workflow.citations import CitedFileReader


def get_cited_files(request: Request) -> CitedFileReader:
    files: CitedFileReader = request.app.state.services.citations
    return files


router = APIRouter(prefix="/api/documents", tags=["documents"])


@router.get(
    "/{document_id}/versions/{version}/file",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}, "description": "The cited PDF"}},
)
async def cited_file(
    document_id: Annotated[str, Path(pattern=DOCUMENT_ID_PATTERN)],
    version: Annotated[int, Path(ge=1, le=10_000)],
    session: Annotated[Session, Depends(require_session)],
    files: Annotated[CitedFileReader, Depends(get_cited_files)],
) -> Response:
    cited = await files.read(
        document_id, version, venues=session.venues, token=session.access_token
    )
    return Response(
        cited.content,
        media_type="application/pdf",
        headers={
            # The ID is checked against DOCUMENT_ID_PATTERN, so the name needs no quoting.
            "Content-Disposition": f'inline; filename="{cited.filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
