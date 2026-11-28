import { useEffect, useState } from "react";
import { getScan, listPOs, listScans, reviewScan } from "../api.js";
import { downloadMemoForScan } from "../download.js";
import AuthedImage from "../components/AuthedImage.jsx";
import Button from "../components/Button.jsx";
import EmptyState from "../components/EmptyState.jsx";
import LoadingState from "../components/LoadingState.jsx";

// Friendly labels for the category chips - the raw codes are still what's
// stored/audited, this is presentation only.
const FLAG_LABELS = {
  LOW_CONFIDENCE: "Low confidence",
  EXPIRED_ON_ARRIVAL: "Expired on arrival",
  INSUFFICIENT_SHELF_LIFE: "Short shelf-life at receipt",
  SKU_MISMATCH: "SKU mismatch",
  EXPIRY_MISMATCH: "Expiry mismatch",
  SHELF_LIFE_INCONSISTENT: "Shelf-life inconsistent",
  SUPPLIER_ANOMALY: "Supplier anomaly",
  NO_PO_MATCH: "No PO match",
  UNREADABLE_EXPIRY: "Unreadable label",
  UNMATCHED_PRODUCT: "Unmatched product",
  MANUAL_ENTRY: "Manual entry",
};

const STATUS_LABEL = { APPROVED: "Approved", REJECTED: "Rejected" };

function worstSeverity(flags) {
  if (flags.some((f) => f.severity === "critical")) return "critical";
  if (flags.length > 0) return "warning";
  return null;
}

function PriorityBadge({ flags }) {
  const severity = worstSeverity(flags);
  if (!severity) return null;
  return <span className={`badge badge--${severity}`}>{severity === "critical" ? "Critical" : "Warning"}</span>;
}

// Fields the backend's confidence guard blanked: shown empty, must be typed.
function ExtractedValue({ value, field, unverified }) {
  if (unverified.includes(field)) {
    return (
      <span className="badge badge--warning" title="Low model confidence - read it from the physical label and type it below">
        unverified
      </span>
    );
  }
  return value ?? "-";
}

function FlagDetailRow({ flag }) {
  return (
    <div style={{ fontSize: "var(--font-size-sm)", marginBottom: 4 }}>
      <span className={`badge badge--${flag.severity}`}>{FLAG_LABELS[flag.code] || flag.code}</span>{" "}
      <span style={{ color: "var(--color-text-muted)" }}>{flag.detail}</span>
    </div>
  );
}

function ScanListItem({ scan, onClick }) {
  return (
    <li onClick={onClick} className="card card--clickable">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8 }}>
        <div>
          <strong>#{scan.id}</strong> {scan.matched_product ?? "unmatched product"}{" "}
          {scan.matched_po_number ? `(${scan.matched_po_number})` : ""}
        </div>
        <PriorityBadge flags={scan.flags} />
      </div>
      <div style={{ marginTop: 6 }}>
        {scan.flags.map((f) => (
          <FlagDetailRow key={f.code} flag={f} />
        ))}
      </div>
      {scan.status !== "NEEDS_REVIEW" && (
        <div style={{ fontSize: "var(--font-size-xs)", color: "var(--color-text-muted)", marginTop: 4 }}>
          {STATUS_LABEL[scan.status] || scan.status}
        </div>
      )}
    </li>
  );
}

export default function ReviewPage({ onCountChange, canReview = true }) {
  const [allScans, setAllScans] = useState([]);
  const [loading, setLoading] = useState(true);
  const [tab, setTab] = useState("active");
  const [severityFilter, setSeverityFilter] = useState("all");
  const [selectedId, setSelectedId] = useState(null);
  const [detail, setDetail] = useState(null);
  const [unitCount, setUnitCount] = useState(1);
  const [correctedExpiry, setCorrectedExpiry] = useState("");
  const [correctedBatch, setCorrectedBatch] = useState("");
  const [actionMessage, setActionMessage] = useState("");
  const [pos, setPos] = useState([]);
  const [matchPoId, setMatchPoId] = useState("");
  const [matchLineId, setMatchLineId] = useState("");

  // Post-reject memo affordance (Phase 17): set only when the last decision
  // was a reject, so its memo (always generated on reject - see Phase 15)
  // can be downloaded or its link copied right away. Also reused (Phase 19)
  // to re-download a memo from any historical rejection's detail view.
  const [rejectedMemoScanId, setRejectedMemoScanId] = useState(null);
  const [memoBusy, setMemoBusy] = useState(false);
  const [memoError, setMemoError] = useState(null);
  const [memoLinkCopied, setMemoLinkCopied] = useState(false);

  async function loadQueue() {
    setLoading(true);
    try {
      // Fetch every status once - Active/History and the severity filter are
      // all client-side slices of the same list, so no new backend params
      // were needed for this phase.
      const data = await listScans();
      setAllScans(data);
      onCountChange?.(data.filter((s) => s.status === "NEEDS_REVIEW").length);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadQueue();
    listPOs()
      .then(setPos)
      .catch(() => setPos([]));
  }, []);

  async function openScan(id) {
    setSelectedId(id);
    setActionMessage("");
    setMatchPoId("");
    setMatchLineId("");
    const data = await getScan(id);
    setDetail(data);
    setUnitCount(data.expected?.qty ?? 1);
    setCorrectedExpiry(data.extracted.expiry ?? "");
    setCorrectedBatch(data.extracted.batch ?? "");
  }

  function closeDetail() {
    setSelectedId(null);
    setDetail(null);
  }

  async function handleReview(decision) {
    if (!selectedId) return;
    const payload = {
      decision,
      unit_count: Number(unitCount) || 0,
      corrected_expiry: correctedExpiry || null,
      corrected_batch: correctedBatch || null,
      po_line_id: matchLineId ? Number(matchLineId) : null,
    };
    const result = await reviewScan(selectedId, payload);
    closeDetail();
    await loadQueue();
    // Escalating isn't terminal - the scan stays NEEDS_REVIEW, so the
    // status-echo message used for approve/reject would read as a no-op.
    setActionMessage(
      decision === "escalate" ? `Scan #${result.scan_id} escalated for senior review` : `Scan #${result.scan_id} -> ${result.status}`
    );
    setMemoError(null);
    setMemoLinkCopied(false);
    setRejectedMemoScanId(decision === "reject" ? result.scan_id : null);
  }

  async function handleDownloadMemoFor(scanId) {
    setMemoBusy(true);
    setMemoError(null);
    try {
      await downloadMemoForScan(scanId);
    } catch (err) {
      setMemoError(err.message || "Download failed");
    } finally {
      setMemoBusy(false);
    }
  }

  async function handleCopyMemoLink() {
    const link = `${window.location.origin}/api/scans/${rejectedMemoScanId}/rejection-memo.pdf`;
    try {
      await navigator.clipboard.writeText(link);
      setMemoLinkCopied(true);
    } catch {
      setMemoError("Could not copy link");
    }
  }

  if (loading) return <LoadingState label="Loading review queue..." />;

  if (selectedId && detail) {
    const flags = detail.flags || [];
    const isUnmatched = !detail.matched_product || !detail.matched_po_number;
    const hasMatch = Boolean(detail.matched_product) || Boolean(matchLineId);
    const selectedPo = pos.find((po) => String(po.id) === String(matchPoId));
    const isDecided = detail.status === "APPROVED" || detail.status === "REJECTED";
    const unverified = detail.extracted.unverified || [];
    const missingTyped = [
      unverified.includes("expiry") && !correctedExpiry ? "expiry" : null,
      unverified.includes("batch") && !correctedBatch ? "batch" : null,
    ].filter(Boolean);

    return (
      <div>
        <Button variant="ghost" size="sm" onClick={closeDetail}>
          &larr; Back to queue
        </Button>
        <h2>Scan #{detail.id}</h2>

        <AuthedImage
          scanId={detail.id}
          alt="scanned label"
          style={{ maxWidth: "100%", maxHeight: 300, display: "block", marginBottom: 12, borderRadius: "var(--radius-md)" }}
        />

        <div>
          {flags.map((f) => (
            <FlagDetailRow key={f.code} flag={f} />
          ))}
        </div>
        {flags.length === 0 && <p style={{ color: "var(--color-success)" }}>No flags.</p>}

        <table className="data-table" style={{ marginTop: 12 }}>
          <thead>
            <tr>
              <th></th>
              <th>Extracted</th>
              <th>Expected (PO)</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>Product</td>
              <td>
                {detail.matched_product ?? "unmatched"}
                {unverified.includes("sku_text") && (
                  <>
                    {" "}
                    <ExtractedValue field="sku_text" unverified={unverified} />
                  </>
                )}
              </td>
              <td>{detail.matched_po_number ?? "-"}</td>
            </tr>
            <tr>
              <td>Batch</td>
              <td><ExtractedValue value={detail.extracted.batch} field="batch" unverified={unverified} /></td>
              <td>{detail.expected?.batch ?? "-"}</td>
            </tr>
            <tr>
              <td>Mfg date</td>
              <td><ExtractedValue value={detail.extracted.mfg} field="mfg" unverified={unverified} /></td>
              <td>{detail.expected?.mfg ?? "-"}</td>
            </tr>
            <tr>
              <td>Expiry date</td>
              <td><ExtractedValue value={detail.extracted.expiry} field="expiry" unverified={unverified} /></td>
              <td>{detail.expected?.expiry ?? "-"}</td>
            </tr>
            <tr>
              <td>Qty</td>
              <td>-</td>
              <td>{detail.expected?.qty ?? "-"}</td>
            </tr>
          </tbody>
        </table>

        <p>
          Confidence: {(detail.vlm_confidence * 100).toFixed(0)}%
          {detail.remaining_pct != null && ` · Remaining shelf life: ${(detail.remaining_pct * 100).toFixed(0)}%`}
        </p>

        <details style={{ marginBottom: 12 }}>
          <summary>Raw VLM response</summary>
          <pre style={{ whiteSpace: "pre-wrap", fontSize: "var(--font-size-xs)", background: "var(--color-surface-muted)", padding: 8 }}>
            {detail.vlm_raw}
          </pre>
        </details>

        {!isDecided && (
          <>
            <div className={`card ${isUnmatched && !matchLineId ? "card--warning" : ""}`}>
              <strong style={{ display: "block", marginBottom: 6 }}>Product / PO match</strong>
              {isUnmatched && (
                <p style={{ fontSize: "var(--font-size-sm)", color: "var(--color-warning)", marginTop: 0 }}>
                  The scan couldn't auto-match a product/PO. Pick the correct PO and line below before approving.
                </p>
              )}
              <label style={{ display: "block", marginBottom: 6 }}>
                PO:{" "}
                <select
                  value={matchPoId}
                  onChange={(e) => {
                    setMatchPoId(e.target.value);
                    setMatchLineId("");
                  }}
                >
                  <option value="">
                    {detail.matched_po_number ? `Keep current (${detail.matched_po_number})` : "-- select PO --"}
                  </option>
                  {pos.map((po) => (
                    <option key={po.id} value={po.id}>
                      {po.po_number}
                    </option>
                  ))}
                </select>
              </label>
              {selectedPo && (
                <label style={{ display: "block", marginBottom: 6 }}>
                  Line / product:{" "}
                  <select
                    value={matchLineId}
                    onChange={(e) => {
                      setMatchLineId(e.target.value);
                      const line = selectedPo.lines.find((l) => String(l.id) === e.target.value);
                      if (line) setUnitCount(line.expected_qty);
                    }}
                  >
                    <option value="">-- select line --</option>
                    {selectedPo.lines.map((line) => (
                      <option key={line.id} value={line.id}>
                        {line.product_sku} — {line.product_name}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>

            <div style={{ marginTop: 8 }}>
              <label style={{ display: "block", marginBottom: 6 }}>
                Unit count:{" "}
                <input type="number" value={unitCount} onChange={(e) => setUnitCount(e.target.value)} />
              </label>
              <label style={{ display: "block", marginBottom: 6 }}>
                {unverified.includes("expiry") ? "Expiry (unverified - type from label, required):" : "Corrected expiry:"}{" "}
                <input
                  type="date"
                  required={unverified.includes("expiry")}
                  value={correctedExpiry ?? ""}
                  onChange={(e) => setCorrectedExpiry(e.target.value)}
                />
              </label>
              <label style={{ display: "block", marginBottom: 6 }}>
                {unverified.includes("batch") ? "Batch (unverified - type from label, required):" : "Corrected batch:"}{" "}
                <input
                  type="text"
                  required={unverified.includes("batch")}
                  value={correctedBatch ?? ""}
                  onChange={(e) => setCorrectedBatch(e.target.value)}
                />
              </label>
            </div>

            {canReview && missingTyped.length > 0 && (
              <p style={{ color: "var(--color-critical-border)", fontSize: "var(--font-size-sm)" }}>
                Type the unverified {missingTyped.join(" and ")} from the physical label before approving.
              </p>
            )}

            {canReview && !hasMatch && (
              <p style={{ color: "var(--color-critical-border)", fontSize: "var(--font-size-sm)" }}>
                Select a product/PO match above before approving.
              </p>
            )}

            {canReview ? (
              <div style={{ marginTop: 16, display: "flex", gap: 8, flexWrap: "wrap" }}>
                <Button variant="success" onClick={() => handleReview("approve")} disabled={!hasMatch || missingTyped.length > 0}>
                  Approve
                </Button>
                <Button variant="danger" onClick={() => handleReview("reject")}>
                  Reject
                </Button>
                {/* Escalate isn't terminal - no product/PO match required,
                    the scan stays NEEDS_REVIEW (Phase 22). */}
                <Button variant="ghost" onClick={() => handleReview("escalate")}>
                  Escalate
                </Button>
              </div>
            ) : (
              <p style={{ marginTop: 16, color: "var(--color-text-muted)", fontSize: "var(--font-size-sm)" }}>
                Only supervisors can approve or reject. Ask a supervisor to complete this review.
              </p>
            )}
          </>
        )}

        {isDecided && (
          <div className={`card ${detail.status === "REJECTED" ? "card--critical" : "card--success"}`} style={{ marginTop: 16 }}>
            <strong>{STATUS_LABEL[detail.status]}</strong> by {detail.reviewed_by ?? "unknown"}
            {detail.review_notes && (
              <div style={{ fontSize: "var(--font-size-sm)", marginTop: 4 }}>Notes: {detail.review_notes}</div>
            )}
            {detail.status === "REJECTED" && (
              <div style={{ marginTop: 8 }}>
                <Button size="sm" onClick={() => handleDownloadMemoFor(detail.id)} disabled={memoBusy}>
                  {memoBusy ? "Downloading..." : "Download rejection memo"}
                </Button>
                {memoError && (
                  <p style={{ color: "var(--color-critical-border)", fontSize: "var(--font-size-sm)" }}>{memoError}</p>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    );
  }

  const activeScans = allScans.filter((s) => s.status === "NEEDS_REVIEW");
  const historyScans = allScans.filter((s) => s.status === "APPROVED" || s.status === "REJECTED");
  const visibleScans = (tab === "active" ? activeScans : historyScans).filter(
    (s) => severityFilter === "all" || worstSeverity(s.flags) === severityFilter
  );

  return (
    <div>
      <h2>Review Queue</h2>
      {actionMessage && <p style={{ color: "var(--color-success)" }}>{actionMessage}</p>}

      {rejectedMemoScanId && (
        <div className="card card--warning">
          <strong>Rejection memo ready</strong> for scan #{rejectedMemoScanId}
          <div style={{ marginTop: 8 }}>
            <Button size="sm" onClick={() => handleDownloadMemoFor(rejectedMemoScanId)} disabled={memoBusy} style={{ marginRight: 8 }}>
              {memoBusy ? "Downloading..." : "Download"}
            </Button>
            <Button size="sm" variant="ghost" onClick={handleCopyMemoLink}>
              {memoLinkCopied ? "Link copied!" : "Copy link"}
            </Button>
          </div>
          {memoError && <p style={{ color: "var(--color-critical-border)", fontSize: "var(--font-size-sm)" }}>{memoError}</p>}
        </div>
      )}

      <div style={{ display: "flex", gap: 8, marginBottom: 12, flexWrap: "wrap", alignItems: "center" }}>
        <Button variant={tab === "active" ? "primary" : "ghost"} size="sm" onClick={() => setTab("active")}>
          Active ({activeScans.length})
        </Button>
        <Button variant={tab === "history" ? "primary" : "ghost"} size="sm" onClick={() => setTab("history")}>
          History ({historyScans.length})
        </Button>
        <select
          value={severityFilter}
          onChange={(e) => setSeverityFilter(e.target.value)}
          style={{ marginLeft: "auto" }}
        >
          <option value="all">All severities</option>
          <option value="critical">Critical only</option>
          <option value="warning">Warning only</option>
        </select>
      </div>

      {visibleScans.length === 0 && (
        <EmptyState>{tab === "active" ? "Nothing needs review." : "No history yet."}</EmptyState>
      )}
      <ul style={{ listStyle: "none", padding: 0 }}>
        {visibleScans.map((scan) => (
          <ScanListItem key={scan.id} scan={scan} onClick={() => openScan(scan.id)} />
        ))}
      </ul>
    </div>
  );
}
