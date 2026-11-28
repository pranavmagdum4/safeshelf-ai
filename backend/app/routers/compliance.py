from fastapi import APIRouter, Depends
from sqlmodel import Session

from app.actions import record_compliance_query
from app.auth import require_supervisor
from app.db import get_session
from app.models import User
from app.schemas import ComplianceAskRequest, ComplianceAskResponse, ComplianceCitationOut

router = APIRouter(prefix="/api/compliance", tags=["compliance"])


@router.post("/ask", response_model=ComplianceAskResponse)
def ask(
    body: ComplianceAskRequest,
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> ComplianceAskResponse:
    # The only place this phase calls a model - one call, only on this
    # explicit supervisor action, never automatically.
    answer = record_compliance_query(session, current_user, body.question)

    return ComplianceAskResponse(
        question=body.question,
        answer=answer.answer,
        was_refused=answer.was_refused,
        is_llm_generated=answer.is_llm_generated,
        citations=[
            ComplianceCitationOut(chunk_id=c.chunk_id, title=c.title, source_ref=c.source_ref, similarity=c.similarity)
            for c in answer.cited_chunks
        ],
    )
