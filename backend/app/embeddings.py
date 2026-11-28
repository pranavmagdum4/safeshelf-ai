"""Local text embeddings (Phase 25) - zero API cost, no rate limit.

Runs entirely on-device via sentence-transformers - never calls any
external API, unlike app.llm_provider (which does call Claude, but only
for generation, and only on an explicit user action). Used both for
one-off corpus ingestion (see the seed script) and for embedding a
supervisor's question at ask-time; either way this never touches billing.

The model is loaded lazily and cached at module level: the small (~80MB)
weights download happens once, from Hugging Face, the first time this
process embeds anything, and are cached locally afterwards by
sentence-transformers/huggingface_hub - no repeated downloads.
"""

from typing import Optional

from sentence_transformers import SentenceTransformer

from app.config import settings

_model: Optional[SentenceTransformer] = None


def _get_model() -> SentenceTransformer:
    global _model
    if _model is None:
        _model = SentenceTransformer(settings.EMBEDDING_MODEL_NAME)
    return _model


def embed_text(text: str) -> list[float]:
    model = _get_model()
    vector = model.encode(text, normalize_embeddings=True)
    return vector.tolist()


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Both vectors are unit-length (normalize_embeddings=True at encode
    time), so cosine similarity is just their dot product - no separate
    norm division needed.
    """
    return sum(x * y for x, y in zip(a, b))
