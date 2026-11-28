import { useState } from "react";
import { askCompliance } from "../api.js";
import Button from "../components/Button.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";

// Phase 25: RAG-grounded FSSAI/Legal Metrology compliance Q&A. Advisory
// only - answers are grounded in a small, hand-curated, real, cited
// corpus (see backend/app/seed_fssai_corpus.py); the model call only ever
// fires when a supervisor clicks "Ask" below - never automatically, never
// on page load, never repeated.
export default function CompliancePage() {
  const [question, setQuestion] = useState("");
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState(null);
  const [history, setHistory] = useState([]);

  async function handleAsk() {
    const trimmed = question.trim();
    if (!trimmed) return;
    setAsking(true);
    setError(null);
    try {
      const result = await askCompliance(trimmed);
      setHistory((prev) => [{ ...result, askedQuestion: trimmed }, ...prev]);
      setQuestion("");
    } catch (err) {
      setError(err.message || "Failed to get an answer");
    } finally {
      setAsking(false);
    }
  }

  return (
    <div>
      <h2>Compliance</h2>
      <p style={{ color: "var(--color-text-muted)", fontSize: "var(--font-size-sm)" }}>
        Ask a question grounded in a curated FSSAI / Legal Metrology compliance corpus. Advisory only
        - this never auto-enforces or auto-rejects anything, and it refuses rather than guesses when
        the corpus doesn't cover your question.
      </p>

      <div style={{ display: "flex", gap: 8, marginBottom: 12, flexWrap: "wrap", alignItems: "flex-start" }}>
        <textarea
          placeholder="e.g. What has to be declared on a food package label?"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          rows={2}
          style={{ flex: "1 1 260px", boxSizing: "border-box" }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              handleAsk();
            }
          }}
        />
        <Button onClick={handleAsk} disabled={asking || !question.trim()}>
          {asking ? "Asking..." : "Ask"}
        </Button>
      </div>

      {error && <ErrorState>{error}</ErrorState>}

      {history.length === 0 && !error && (
        <EmptyState>Ask a question above to get a grounded, cited answer.</EmptyState>
      )}

      <ul style={{ listStyle: "none", padding: 0 }}>
        {history.map((item, i) => (
          <li key={i} className={`card ${item.was_refused ? "card--warning" : ""}`} style={{ marginBottom: 12 }}>
            <strong>{item.askedQuestion}</strong>
            <p style={{ marginTop: 8, marginBottom: 8, whiteSpace: "pre-wrap" }}>{item.answer}</p>

            <div style={{ fontSize: "var(--font-size-xs)", color: "var(--color-text-muted)", marginBottom: 8 }}>
              {item.was_refused
                ? "Refused - not grounded in the corpus"
                : item.is_llm_generated
                  ? "AI-narrated, grounded in the cited sources below"
                  : "Model unavailable - showing matched sources for manual review"}
            </div>

            {item.citations.length > 0 && (
              <div>
                <strong style={{ fontSize: "var(--font-size-sm)" }}>Sources</strong>
                <ol style={{ margin: "4px 0 0", paddingLeft: 20, fontSize: "var(--font-size-sm)" }}>
                  {item.citations.map((c) => (
                    <li key={c.chunk_id}>
                      {c.title} — <span style={{ color: "var(--color-text-muted)" }}>{c.source_ref}</span>
                    </li>
                  ))}
                </ol>
              </div>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
