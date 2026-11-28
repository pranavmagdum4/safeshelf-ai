import { useEffect, useRef, useState } from "react";
import { createScan, listPOs } from "../api.js";
import Button from "../components/Button.jsx";
import FlagChip from "../components/FlagChip.jsx";

function ConfidenceMeter({ value }) {
  const pct = Math.round((value ?? 0) * 100);
  const tone = pct >= 85 ? "success" : pct >= 50 ? "warning" : "critical";
  return (
    <div style={{ marginBottom: 10 }}>
      <div style={{ fontSize: "var(--font-size-sm)", marginBottom: 2 }}>Confidence: {pct}%</div>
      <div style={{ background: "var(--color-surface-muted)", borderRadius: "var(--radius-sm)", height: 8, overflow: "hidden" }}>
        <div className={`meter-fill meter-fill--${tone}`} style={{ width: `${pct}%`, height: "100%" }} />
      </div>
    </div>
  );
}

function ResultBanner({ result, onNavigateToReview }) {
  const flags = result.flags || [];
  const hasCritical = flags.some((f) => f.severity === "critical");

  if (result.status === "AUTO_APPROVED") {
    return (
      <div className="card card--success" style={{ borderWidth: 2 }}>
        <strong style={{ color: "var(--color-success)", fontSize: "var(--font-size-lg)" }}>
          &#10003; Approved &rarr; batch ready
        </strong>
      </div>
    );
  }

  const criticalCodes = flags.filter((f) => f.severity === "critical").map((f) => f.code);
  return (
    <div className={`card ${hasCritical ? "card--critical" : "card--warning"}`} style={{ borderWidth: 2 }}>
      {hasCritical && (
        <div style={{ color: "var(--color-critical)", fontSize: "var(--font-size-xl)", fontWeight: "bold", marginBottom: 6 }}>
          &#9888; {criticalCodes.join(" &middot; ")}
        </div>
      )}
      <div style={{ color: hasCritical ? "var(--color-critical)" : "var(--color-warning)", fontWeight: "bold", marginBottom: 8 }}>
        Sent to review
      </div>
      {onNavigateToReview && <Button onClick={onNavigateToReview}>Open review queue</Button>}
    </div>
  );
}

function MultiResult({ group, onNavigateToReview }) {
  const { summary, results } = group;
  return (
    <div>
      <div className={`card ${summary.needs_review > 0 ? "card--warning" : "card--success"}`} style={{ borderWidth: 2, fontWeight: "bold" }}>
        {summary.total} case{summary.total === 1 ? "" : "s"}: {summary.auto_approved} approved, {summary.needs_review}{" "}
        review
        {summary.needs_review > 0 && onNavigateToReview && (
          <div style={{ marginTop: 8 }}>
            <Button onClick={onNavigateToReview}>Open review queue</Button>
          </div>
        )}
      </div>

      {results.map((r) => {
        const hasCritical = r.flags.some((f) => f.severity === "critical");
        const tone = r.status === "AUTO_APPROVED" ? "success" : hasCritical ? "critical" : "warning";
        return (
          <div key={r.id} className={`card card--${tone}`}>
            <strong>Case: {r.case_position ?? "unknown position"}</strong>{" "}
            <span style={{ color: `var(--color-${tone})`, fontWeight: "bold" }}>&mdash; {r.status}</span>
            <div style={{ fontSize: "var(--font-size-sm)", color: "var(--color-text-muted)", marginTop: 4 }}>
              {r.matched_product ?? "unmatched"} &middot; confidence {(r.vlm_confidence * 100).toFixed(0)}% &middot; expiry{" "}
              {r.extracted.expiry ?? "-"}
            </div>
            <div style={{ marginTop: 6 }}>
              {r.flags.map((f) => (
                <FlagChip key={f.code} flag={f} />
              ))}
            </div>
          </div>
        );
      })}
    </div>
  );
}

const LADDER_RUNGS = [
  { key: "BARCODE_GS1", label: "Scan case barcode (GS1)" },
  { key: "INNER_UNIT", label: "Photograph one inner unit" },
  { key: "MANUAL", label: "Enter manually" },
];

function FallbackLadder({ onPickRung, onCancel, showManualForm, manualFields, onManualFieldChange, onManualSubmit }) {
  return (
    <div className="card" style={{ borderWidth: 2, borderColor: "var(--color-primary)" }}>
      <strong style={{ display: "block", marginBottom: 8 }}>No expiry on this case? Try another way:</strong>

      {!showManualForm && (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {LADDER_RUNGS.map((rung, idx) => (
            <Button key={rung.key} variant="ghost" onClick={() => onPickRung(rung.key)} style={{ justifyContent: "flex-start" }}>
              {idx + 1}. {rung.label}
            </Button>
          ))}
          <Button variant="ghost" size="sm" onClick={onCancel}>
            Cancel
          </Button>
        </div>
      )}

      {showManualForm && (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <label>
            Expiry date{" "}
            <input
              type="date"
              value={manualFields.expiry}
              onChange={(e) => onManualFieldChange("expiry", e.target.value)}
            />
          </label>
          <label>
            Mfg date{" "}
            <input type="date" value={manualFields.mfg} onChange={(e) => onManualFieldChange("mfg", e.target.value)} />
          </label>
          <label>
            Batch/lot{" "}
            <input
              type="text"
              value={manualFields.batch}
              onChange={(e) => onManualFieldChange("batch", e.target.value)}
            />
          </label>
          <label>
            Product/SKU text{" "}
            <input
              type="text"
              value={manualFields.skuText}
              onChange={(e) => onManualFieldChange("skuText", e.target.value)}
            />
          </label>
          <Button onClick={onManualSubmit}>&#128247; Capture photo &amp; submit</Button>
          <Button variant="ghost" size="sm" onClick={onCancel}>
            Cancel
          </Button>
        </div>
      )}
    </div>
  );
}

export default function ScanPage({ onNavigateToReview }) {
  const [pos, setPos] = useState([]);
  const [poNumber, setPoNumber] = useState("");
  const [scanMode, setScanMode] = useState("single");
  const [previewUrl, setPreviewUrl] = useState(null);
  const [scanning, setScanning] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const fileInputRef = useRef(null);

  // No-label fallback ladder (Phase 13): GS1 barcode -> inner-unit photo ->
  // manual entry. pendingEntryMethod tags the NEXT file selection so the
  // same hidden file input can serve every rung as well as the normal
  // single-case capture flow (pendingEntryMethod null = ordinary VLM_LABEL).
  const [showLadder, setShowLadder] = useState(false);
  const [pendingEntryMethod, setPendingEntryMethod] = useState(null);
  const [manualFields, setManualFields] = useState({ expiry: "", mfg: "", batch: "", skuText: "" });

  useEffect(() => {
    listPOs()
      .then(setPos)
      .catch(() => setPos([]));
  }, []);

  useEffect(() => {
    return () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    };
  }, [previewUrl]);

  async function handleFileChange(e) {
    const file = e.target.files?.[0];
    if (!file) return;

    setError(null);
    setResult(null);
    const url = URL.createObjectURL(file);
    setPreviewUrl(url);
    setScanning(true);

    const entryMethod = pendingEntryMethod;
    const entryFields = entryMethod
      ? {
          entry_method: entryMethod,
          ...(entryMethod === "MANUAL"
            ? {
                manual_expiry: manualFields.expiry || undefined,
                manual_mfg: manualFields.mfg || undefined,
                manual_batch: manualFields.batch || undefined,
                manual_sku_text: manualFields.skuText || undefined,
              }
            : {}),
        }
      : undefined;
    // Fallback-ladder rungs are always single-case, regardless of the
    // Single/Pallet toggle above.
    const mode = entryMethod ? "single" : scanMode;

    try {
      const data = await createScan(file, poNumber || undefined, mode, entryFields);
      setResult(data);
    } catch (err) {
      setError(err.message || "Scan failed");
    } finally {
      setScanning(false);
      e.target.value = "";
      setPendingEntryMethod(null);
      setShowLadder(false);
      setManualFields({ expiry: "", mfg: "", batch: "", skuText: "" });
    }
  }

  function reset() {
    setResult(null);
    setError(null);
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    setPreviewUrl(null);
  }

  function pickLadderRung(rungKey) {
    if (rungKey === "MANUAL") {
      setPendingEntryMethod("MANUAL");
      return;
    }
    setPendingEntryMethod(rungKey);
    setShowLadder(false);
    fileInputRef.current?.click();
  }

  function submitManualEntry() {
    fileInputRef.current?.click();
  }

  function cancelLadder() {
    setShowLadder(false);
    setPendingEntryMethod(null);
    setManualFields({ expiry: "", mfg: "", batch: "", skuText: "" });
  }

  const isMultiResult = result && Array.isArray(result.results);
  const showUnreadableExpiryPrompt =
    result && !isMultiResult && !showLadder && result.flags.some((f) => f.code === "UNREADABLE_EXPIRY");

  return (
    <div>
      <h2>Scan</h2>

      <div style={{ marginBottom: 12 }}>
        <label style={{ marginRight: 16 }}>
          <input
            type="radio"
            name="scanMode"
            value="single"
            checked={scanMode === "single"}
            onChange={() => setScanMode("single")}
          />{" "}
          Single case
        </label>
        <label>
          <input
            type="radio"
            name="scanMode"
            value="multi"
            checked={scanMode === "multi"}
            onChange={() => setScanMode("multi")}
          />{" "}
          Pallet
        </label>
      </div>

      {pos.length > 0 && (
        <label style={{ display: "block", marginBottom: 12 }}>
          PO (optional):{" "}
          <select value={poNumber} onChange={(e) => setPoNumber(e.target.value)}>
            <option value="">No PO / auto-detect</option>
            {pos.map((po) => (
              <option key={po.id} value={po.po_number}>
                {po.po_number}
              </option>
            ))}
          </select>
        </label>
      )}

      <input
        ref={fileInputRef}
        type="file"
        accept="image/*"
        capture="environment"
        onChange={handleFileChange}
        style={{ display: "none" }}
      />
      <Button variant="primary" block onClick={() => fileInputRef.current?.click()} disabled={scanning} style={{ fontSize: "var(--font-size-lg)", padding: "18px 0", marginBottom: 16 }}>
        {scanning ? "Scanning..." : "\u{1F4F7} Capture label"}
      </Button>

      {!showLadder && !scanning && (
        <button
          onClick={() => setShowLadder(true)}
          style={{ background: "none", border: "none", color: "var(--color-primary)", padding: "4px 0", marginBottom: 16, textDecoration: "underline", cursor: "pointer" }}
        >
          No expiry on case? Try another way &rarr;
        </button>
      )}

      {showLadder && (
        <FallbackLadder
          onPickRung={pickLadderRung}
          onCancel={cancelLadder}
          showManualForm={pendingEntryMethod === "MANUAL"}
          manualFields={manualFields}
          onManualFieldChange={(field, value) => setManualFields((prev) => ({ ...prev, [field]: value }))}
          onManualSubmit={submitManualEntry}
        />
      )}

      {error && <p style={{ color: "var(--color-critical-border)" }}>{error}</p>}

      {previewUrl && (
        <img
          src={previewUrl}
          alt="captured label"
          style={{ maxWidth: "100%", maxHeight: 260, display: "block", marginBottom: 16, borderRadius: "var(--radius-md)" }}
        />
      )}

      {result && isMultiResult && (
        <div>
          <MultiResult group={result} onNavigateToReview={onNavigateToReview} />
          <Button onClick={reset} style={{ marginTop: 8 }}>
            Scan another
          </Button>
        </div>
      )}

      {result && !isMultiResult && (
        <div>
          <ResultBanner result={result} onNavigateToReview={onNavigateToReview} />

          {showUnreadableExpiryPrompt && (
            <button
              onClick={() => setShowLadder(true)}
              className="card card--warning"
              style={{
                width: "100%",
                border: "1px solid var(--color-warning-border)",
                color: "var(--color-warning)",
                fontWeight: "bold",
                cursor: "pointer",
                textAlign: "center",
              }}
            >
              No expiry read on this case &mdash; try another way &rarr;
            </button>
          )}

          <ConfidenceMeter value={result.vlm_confidence} />

          <div style={{ marginBottom: 10 }}>
            {result.flags.length > 0 ? (
              result.flags.map((f) => <FlagChip key={f.code} flag={f} />)
            ) : (
              <span className="badge badge--success">Clean</span>
            )}
          </div>

          <table className="data-table">
            <tbody>
              <tr>
                <td style={{ color: "var(--color-text-muted)" }}>Product</td>
                <td>{result.matched_product ?? "unmatched"}</td>
              </tr>
              <tr>
                <td style={{ color: "var(--color-text-muted)" }}>PO</td>
                <td>{result.matched_po_number ?? "-"}</td>
              </tr>
              <tr>
                <td style={{ color: "var(--color-text-muted)" }}>Batch</td>
                <td>{result.extracted.batch ?? "-"}</td>
              </tr>
              <tr>
                <td style={{ color: "var(--color-text-muted)" }}>Mfg date</td>
                <td>{result.extracted.mfg ?? "-"}</td>
              </tr>
              <tr>
                <td style={{ color: "var(--color-text-muted)" }}>Expiry date</td>
                <td>{result.extracted.expiry ?? "-"}</td>
              </tr>
              <tr>
                <td style={{ color: "var(--color-text-muted)" }}>SKU text</td>
                <td>{result.extracted.sku_text ?? "-"}</td>
              </tr>
              {result.entry_method && result.entry_method !== "VLM_LABEL" && (
                <tr>
                  <td style={{ color: "var(--color-text-muted)" }}>Entry method</td>
                  <td>{result.entry_method}</td>
                </tr>
              )}
            </tbody>
          </table>

          <Button onClick={reset} style={{ marginTop: 16 }}>
            Scan another
          </Button>
        </div>
      )}
    </div>
  );
}
