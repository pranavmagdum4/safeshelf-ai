// Phase 24: renders a structured root-cause record - shared by the
// post-complaint affordance (WorklistPage) and the Supplier detail page.
// Deterministic by design (see app/root_cause.py) - the narrative is either
// the code-templated summary or, only when explicitly enabled, an LLM
// narration of the same facts. Either way this never shows anything not
// already present in the structured fields.
const CATEGORY_LABEL = {
  SUPPLIER_QUALITY: "Supplier quality issue",
  DOCUMENTATION_MISMATCH: "Documentation mismatch",
  EXTRACTION_QUALITY: "Extraction/scan quality issue",
  IN_STORE_HANDLING: "In-store handling issue",
  INSUFFICIENT_DATA: "Insufficient data to attribute",
};

const CATEGORY_TONE = {
  SUPPLIER_QUALITY: "critical",
  DOCUMENTATION_MISMATCH: "warning",
  EXTRACTION_QUALITY: "warning",
  IN_STORE_HANDLING: "warning",
  INSUFFICIENT_DATA: "success",
};

export default function RootCauseCard({ rootCause }) {
  if (!rootCause) return null;

  return (
    <div className="card" style={{ marginTop: 8 }}>
      <span className={`badge badge--${CATEGORY_TONE[rootCause.category] || "warning"}`}>
        {CATEGORY_LABEL[rootCause.category] || rootCause.category}
      </span>
      <p style={{ marginTop: 6, marginBottom: 4 }}>{rootCause.narrative}</p>
      <div style={{ fontSize: "var(--font-size-xs)", color: "var(--color-text-muted)" }}>
        {rootCause.narrative_is_llm_generated ? "AI-narrated from the structured analysis" : "Rule-based summary"}
        {rootCause.supplier_rejection_rate != null &&
          ` · Supplier rejection rate: ${Math.round(rootCause.supplier_rejection_rate * 100)}%`}
      </div>
    </div>
  );
}
