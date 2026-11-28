"""Root-cause LLM narration (Phase 24) - optional, separated add-on.

Thin glue between app/root_cause.py's structured RootCauseRecord and
app/llm_provider.py's generic "give me text for a prompt" - this is the
only place that knows both domains. root_cause.py never imports this
module, and never calls llm_provider itself.

narrate_root_cause() is always safe to call: it checks
ROOT_CAUSE_NARRATION_ENABLED itself and degrades to the record's own
code-templated `summary` on the flag being off, a missing key, a model
failure, or a rate limit - callers never need their own fallback branch.
"""

from app.config import settings
from app.llm_provider import GenerationUnavailable, generate_text
from app.root_cause import RootCauseRecord

_PROMPT_TEMPLATE = """You are writing a one-paragraph, plain-English root-cause summary for a
retail dark-store receiving team, based on a structured analysis that has already been computed
by rules (not by you). Do not invent any fact, number, or name not given below - just narrate
these findings clearly and concisely, in one paragraph, for a non-technical store supervisor.

Trigger: {trigger}
Supplier: {supplier_name}
Product: {product_name}
Likely cause category: {category}
Contributing flags: {flags}
Supplier's recent rejection rate at this store: {rejection_rate}
Supplier's average remaining shelf life at receipt: {avg_remaining_pct}

Plain-English summary:"""


def _prompt_for(record: RootCauseRecord) -> str:
    flags = ", ".join(f.get("code", "") for f in record.contributing_flags) or "none recorded"
    rejection_rate = (
        f"{record.supplier_rejection_rate * 100:.0f}%" if record.supplier_rejection_rate is not None else "unknown"
    )
    avg_remaining_pct = (
        f"{record.supplier_avg_remaining_pct_at_receipt * 100:.0f}%"
        if record.supplier_avg_remaining_pct_at_receipt is not None
        else "unknown"
    )
    return _PROMPT_TEMPLATE.format(
        trigger=record.trigger,
        supplier_name=record.supplier_name,
        product_name=record.product_name or "(not applicable - supplier-wide analysis)",
        category=record.category.value,
        flags=flags,
        rejection_rate=rejection_rate,
        avg_remaining_pct=avg_remaining_pct,
    )


def narrate_root_cause(record: RootCauseRecord) -> tuple[str, bool]:
    """Returns (text, is_llm_generated). Always returns a usable string -
    the record's own `summary` when narration is disabled or unavailable
    for any reason.
    """
    if not settings.ROOT_CAUSE_NARRATION_ENABLED:
        return record.summary, False

    try:
        text = generate_text(_prompt_for(record))
        return text, True
    except GenerationUnavailable:
        return record.summary, False
