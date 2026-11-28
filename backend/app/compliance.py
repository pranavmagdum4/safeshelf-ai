"""RAG-grounded FSSAI Compliance Layer (Phase 25).

Retrieval is pure/DB-read-only (brute-force cosine similarity over the
FssaiChunk corpus - see app/models.py for why this isn't a native pgvector
column). Generation is the only step that calls a model, and only through
app.llm_provider, and only when this module's top-level function is
actually invoked - which only happens when a supervisor explicitly asks a
question (see app/actions.py's record_compliance_query). Nothing here runs
automatically, on a schedule, or at startup.

Advisory only - this informs a human; it never auto-enforces or
auto-rejects anything. Refuses/defers rather than fabricates a regulation
when the corpus doesn't support an answer (SPEC.md's explicit requirement)
- both when nothing scores above the similarity floor, and when the model
call itself is unavailable for any reason.

SPEC.md's own framing: "the hard part is sourcing accurate regulatory
text, not the RAG plumbing" - the corpus (see the one-off seed script) is
deliberately small and hand-curated with a real source_ref per chunk,
never a bulk scrape.
"""

from dataclasses import dataclass

from sqlmodel import Session, select

from app.config import settings
from app.embeddings import cosine_similarity, embed_text
from app.llm_provider import GenerationUnavailable, generate_text
from app.models import FssaiChunk

REFUSAL_TEXT = (
    "The compliance corpus doesn't contain anything that grounds an answer to this question, so I "
    "can't answer confidently rather than guess. Please check with FSSAI/Legal Metrology directly, "
    "or consider adding a relevant, correctly-cited provision to the corpus."
)

_UNAVAILABLE_TEXT = (
    "The compliance corpus has potentially relevant material for this question, but the answer "
    "couldn't be generated right now (model unavailable) - see the source excerpts below for manual review."
)


@dataclass
class RetrievedChunk:
    chunk_id: int
    title: str
    source_ref: str
    chunk_text: str
    similarity: float


@dataclass
class ComplianceAnswer:
    question: str
    answer: str
    cited_chunks: list[RetrievedChunk]
    was_refused: bool
    is_llm_generated: bool


def retrieve_top_k(session: Session, question: str, k: int = None) -> list[RetrievedChunk]:
    """Brute-force cosine similarity over the whole (deliberately small)
    corpus - correct and fast enough at this scale, no ANN index needed.
    """
    k = k or settings.RAG_TOP_K
    question_embedding = embed_text(question)

    chunks = session.exec(select(FssaiChunk)).all()
    scored = [
        RetrievedChunk(
            chunk_id=chunk.id,
            title=chunk.title,
            source_ref=chunk.source_ref,
            chunk_text=chunk.chunk_text,
            similarity=cosine_similarity(question_embedding, chunk.embedding),
        )
        for chunk in chunks
    ]
    scored.sort(key=lambda r: r.similarity, reverse=True)
    return scored[:k]


def _grounded_prompt(question: str, chunks: list[RetrievedChunk]) -> str:
    context = "\n\n".join(f"[{i + 1}] {c.title} ({c.source_ref}):\n{c.chunk_text}" for i, c in enumerate(chunks))
    return (
        "You are a compliance assistant for an Indian retail dark-store receiving team. Answer the "
        "supervisor's question STRICTLY using only the numbered source excerpts below - never use "
        "outside knowledge, and never state or imply a regulation, rule, section number, or fact that "
        "is not present in these excerpts. If the excerpts don't actually answer the question, say so "
        "plainly instead of guessing. Cite the excerpt number(s) you used inline, e.g. \"[1]\".\n\n"
        f"Source excerpts:\n{context}\n\n"
        f"Question: {question}\n\n"
        "Answer (cite sources inline as [1], [2], etc.):"
    )


def ask_compliance_question(session: Session, question: str) -> ComplianceAnswer:
    chunks = retrieve_top_k(session, question)

    if not chunks or chunks[0].similarity < settings.RAG_MIN_SIMILARITY:
        return ComplianceAnswer(
            question=question, answer=REFUSAL_TEXT, cited_chunks=[], was_refused=True, is_llm_generated=False
        )

    try:
        # Tight prompt: only the top-k retrieved chunks go to the model,
        # never the whole corpus.
        text = generate_text(_grounded_prompt(question, chunks), max_tokens=512)
        return ComplianceAnswer(question=question, answer=text, cited_chunks=chunks, was_refused=False, is_llm_generated=True)
    except GenerationUnavailable:
        return ComplianceAnswer(
            question=question, answer=_UNAVAILABLE_TEXT, cited_chunks=chunks, was_refused=False, is_llm_generated=False
        )
