import asyncio
import email
import imaplib
import logging
import mimetypes
import os
import uuid
from email.message import Message
from typing import Optional

from sqlmodel import Session, select

from app.config import settings
from app.db import engine
from app.models import EmailIngest, EmailIngestStatus, POSource, Store
from app.po_ingest import POConflictError, create_draft_po, parse_po_document

logger = logging.getLogger("email_poller")

EMAIL_UPLOAD_DIR = os.path.join("uploads", "email")


def resolve_store_for_subject(session: Session, subject: str) -> Optional[Store]:
    """If the subject contains a known store code, route there; else fall
    back to config's DEFAULT_STORE_CODE. Returns None only if even the
    default store can't be found (a config problem, not a normal outcome).
    """
    subject_lower = (subject or "").lower()
    for store in session.exec(select(Store)).all():
        if store.code.lower() in subject_lower:
            return store
    return session.exec(select(Store).where(Store.code == settings.DEFAULT_STORE_CODE)).first()


def process_email(
    session: Session,
    from_addr: str,
    subject: str,
    attachment_filename: Optional[str],
    attachment_bytes: Optional[bytes],
) -> EmailIngest:
    """The single pipeline shared by the real IMAP poller and
    POST /api/email/simulate - identical behavior regardless of where the
    message came from. Never raises: any failure lands as a PARSE_FAILED
    (or NO_ATTACHMENT) EmailIngest row, never a crash.
    """
    ingest = EmailIngest(
        from_addr=from_addr,
        subject=subject,
        attachment_filename=attachment_filename,
        status=EmailIngestStatus.RECEIVED,
    )
    session.add(ingest)
    session.flush()

    store = resolve_store_for_subject(session, subject)
    ingest.store_id = store.id if store else None

    if not attachment_bytes or not attachment_filename:
        ingest.status = EmailIngestStatus.NO_ATTACHMENT
        session.add(ingest)
        session.commit()
        session.refresh(ingest)
        return ingest

    os.makedirs(EMAIL_UPLOAD_DIR, exist_ok=True)
    saved_name = f"{uuid.uuid4().hex}_{attachment_filename}"
    saved_path = os.path.join(EMAIL_UPLOAD_DIR, saved_name)
    with open(saved_path, "wb") as f:
        f.write(attachment_bytes)
    ingest.attachment_path = saved_path

    if store is None:
        ingest.status = EmailIngestStatus.PARSE_FAILED
        ingest.error = f"no store resolved (DEFAULT_STORE_CODE={settings.DEFAULT_STORE_CODE!r} not found)"
        session.add(ingest)
        session.commit()
        session.refresh(ingest)
        return ingest

    media_type, _ = mimetypes.guess_type(attachment_filename)
    parsed = parse_po_document(attachment_bytes, media_type or "", attachment_filename)

    try:
        po = create_draft_po(
            session,
            parsed,
            store_id=store.id,
            source=POSource.EMAIL,
            source_file_path=saved_path,
        )
    except POConflictError as exc:
        ingest.status = EmailIngestStatus.PARSE_FAILED
        ingest.error = str(exc)
        session.add(ingest)
        session.commit()
        session.refresh(ingest)
        return ingest

    ingest.po_id = po.id
    ingest.status = EmailIngestStatus.PARSE_FAILED if parsed.parse_failed else EmailIngestStatus.PARSED
    if parsed.parse_failed:
        ingest.error = parsed.notes
    session.add(ingest)
    session.commit()
    session.refresh(ingest)
    return ingest


def _first_pdf_or_csv_attachment(msg: Message) -> tuple[Optional[str], Optional[bytes]]:
    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        filename = part.get_filename()
        if not filename:
            continue
        lower = filename.lower()
        if lower.endswith(".pdf") or lower.endswith(".csv"):
            return filename, part.get_payload(decode=True)
    return None, None


def poll_once() -> list[int]:
    """Connects to IMAP, processes UNSEEN messages, marks them seen. Runs in
    a worker thread (see poll_loop) since imaplib is blocking. Any failure
    here is caught by poll_loop - this function itself may raise, but never
    corrupts state (each message is processed in its own DB session/commit).

    Returns the EmailIngest row ids created this cycle - an empty list when
    the inbox had nothing UNSEEN. poll_loop ignores the return value; the
    manual POST /api/email/poll-now endpoint uses it to tell the supervisor
    what the fetch actually found, without re-querying blindly by timestamp.
    """
    ingest_ids: list[int] = []
    mail = imaplib.IMAP4_SSL(settings.IMAP_HOST)
    try:
        mail.login(settings.IMAP_USER, settings.IMAP_PASSWORD)
        mail.select("INBOX")
        _, data = mail.search(None, "UNSEEN")
        for num in data[0].split():
            _, msg_data = mail.fetch(num, "(RFC822)")
            raw = msg_data[0][1]
            msg = email.message_from_bytes(raw)
            from_addr = msg.get("From", "")
            subject = msg.get("Subject", "")
            filename, attachment_bytes = _first_pdf_or_csv_attachment(msg)
            with Session(engine) as session:
                ingest = process_email(session, from_addr, subject, filename, attachment_bytes)
                ingest_ids.append(ingest.id)
            mail.store(num, "+FLAGS", "\\Seen")
    finally:
        try:
            mail.logout()
        except Exception:
            pass
    return ingest_ids


async def poll_loop() -> None:
    """Background task started from main.py's lifespan only when
    EMAIL_POLL_ENABLED is true. Never propagates an exception - a failed
    poll cycle is logged and retried next cycle, never crashes the app.
    """
    while True:
        try:
            await asyncio.to_thread(poll_once)
        except Exception:
            logger.exception("email poll cycle failed")
        await asyncio.sleep(settings.EMAIL_POLL_SECONDS)
