from app import root_cause_narration
from app.llm_provider import GenerationUnavailable
from app.root_cause import RootCauseCategory, RootCauseRecord


def _record(**overrides):
    defaults = dict(
        trigger="COMPLAINT",
        supplier_id=1,
        supplier_name="Test Supplier",
        complaint_id=1,
        batch_id=1,
        product_sku="SKU-1",
        product_name="Test Product",
        contributing_flags=[{"code": "EXPIRED_ON_ARRIVAL"}],
        supplier_rejection_rate=0.5,
        supplier_avg_remaining_pct_at_receipt=0.2,
        category=RootCauseCategory.SUPPLIER_QUALITY,
        summary="templated summary",
        evidence={},
    )
    defaults.update(overrides)
    return RootCauseRecord(**defaults)


def test_returns_templated_summary_when_narration_disabled(monkeypatch):
    monkeypatch.setattr(root_cause_narration.settings, "ROOT_CAUSE_NARRATION_ENABLED", False)
    record = _record()

    text, is_llm = root_cause_narration.narrate_root_cause(record)

    assert text == record.summary
    assert is_llm is False


def test_returns_llm_text_when_enabled_and_succeeds(monkeypatch):
    monkeypatch.setattr(root_cause_narration.settings, "ROOT_CAUSE_NARRATION_ENABLED", True)
    monkeypatch.setattr(root_cause_narration, "generate_text", lambda prompt: "A generated narrative.")
    record = _record()

    text, is_llm = root_cause_narration.narrate_root_cause(record)

    assert text == "A generated narrative."
    assert is_llm is True


def test_falls_back_to_summary_when_enabled_but_unavailable(monkeypatch):
    monkeypatch.setattr(root_cause_narration.settings, "ROOT_CAUSE_NARRATION_ENABLED", True)

    def _raise(prompt):
        raise GenerationUnavailable("boom")

    monkeypatch.setattr(root_cause_narration, "generate_text", _raise)
    record = _record()

    text, is_llm = root_cause_narration.narrate_root_cause(record)

    assert text == record.summary
    assert is_llm is False


def test_prompt_names_the_supplier_and_numbers():
    record = _record()
    prompt = root_cause_narration._prompt_for(record)

    assert "Test Supplier" in prompt
    assert "Test Product" in prompt
    assert "EXPIRED_ON_ARRIVAL" in prompt
    assert "50%" in prompt  # supplier_rejection_rate=0.5
    assert "20%" in prompt  # supplier_avg_remaining_pct_at_receipt=0.2
