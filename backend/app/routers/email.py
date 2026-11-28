from typing import Optional

from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlmodel import Session, select

from app.auth import require_supervisor
from app.db import get_session
from app.email_poller import poll_once, process_email
from app.models import EmailIngest, PurchaseOrder, User
from app.schemas import EmailIngestOut, EmailPollResponse

router = APIRouter(tags=["email"])


def _ingest_out(ingest: EmailIngest, session: Session) -> EmailIngestOut:
    po_number = None
    if ingest.po_id is not None:
        po = session.get(PurchaseOrder, ingest.po_id)
        po_number = po.po_number if po else None
    return EmailIngestOut(
        id=ingest.id,
        received_at=ingest.received_at,
        from_addr=ingest.from_addr,
        subject=ingest.subject,
        attachment_filename=ingest.attachment_filename,
        status=ingest.status,
        po_id=ingest.po_id,
        po_number=po_number,
        error=ingest.error,
    )


@router.post("/api/email/simulate", response_model=EmailIngestOut)
async def simulate_email(
    from_addr: str = Form(...),
    subject: str = Form(...),
    file: Optional[UploadFile] = File(default=None),
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> EmailIngestOut:
    """Runs the identical pipeline a real forwarded email would (store
    routing -> parse -> product match -> DRAFT PO), without touching IMAP.
    This is the path both the demo and the automated tests use - see
    SPEC.md Phase 11.
    """
    attachment_bytes = await file.read() if file is not None else None
    attachment_filename = file.filename if file is not None else None

    ingest = process_email(session, from_addr, subject, attachment_filename, attachment_bytes)
    return _ingest_out(ingest, session)


@router.post("/api/email/poll-now", response_model=EmailPollResponse)
def poll_now(
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> EmailPollResponse:
    """Manual, on-demand inbox fetch (demo-critical: the background poller is
    normally left off).

    Deliberately does NOT consult EMAIL_POLL_ENABLED. That flag governs
    whether the *background scheduler* is started in main.py's lifespan - it
    was never a switch on whether a supervisor may check the mailbox by
    hand, and gating this on it would make the button dead exactly when it's
    most needed.

    Runs the identical pipeline the background poller runs - poll_once() ->
    process_email() -> create_draft_po() - so this is not a second ingestion
    path with its own behaviour; every state change happens in the same place
    it already did.

    Degrades instead of 500ing: an unreachable or mis-credentialed mailbox
    comes back as a 200 with `error` set, so the UI can say what went wrong.
    """
    try:
        # Blocking imaplib call. Acceptable here (unlike the background loop,
        # which offloads to a thread) because this is an explicit, one-shot,
        # human-triggered request that the caller is already waiting on.
        ingest_ids = poll_once()
    except Exception as exc:
        return EmailPollResponse(
            messages_found=0,
            ingests=[],
            pos_created=0,
            error=f"could not check the inbox: {exc}",
        )

    rows: list[EmailIngestOut] = []
    routed_elsewhere = 0
    for ingest_id in ingest_ids:
        ingest = session.get(EmailIngest, ingest_id)
        if ingest is None:
            continue
        if ingest.store_id != current_user.store_id:
            routed_elsewhere += 1
            continue
        rows.append(_ingest_out(ingest, session))

    return EmailPollResponse(
        messages_found=len(ingest_ids),
        ingests=rows,
        pos_created=sum(1 for row in rows if row.po_id is not None),
        routed_elsewhere=routed_elsewhere,
    )


@router.get("/api/email-ingests", response_model=list[EmailIngestOut])
def list_email_ingests(
    current_user: User = Depends(require_supervisor),
    session: Session = Depends(get_session),
) -> list[EmailIngestOut]:
    ingests = session.exec(
        select(EmailIngest)
        .where(EmailIngest.store_id == current_user.store_id)
        .order_by(EmailIngest.received_at.desc())
    ).all()
    return [_ingest_out(ingest, session) for ingest in ingests]
