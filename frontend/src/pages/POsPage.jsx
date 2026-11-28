import { useEffect, useRef, useState } from "react";
import { confirmPO, discardPO, listEmailIngests, listPOs, pollInboxNow, uploadPO } from "../api.js";
import Button from "../components/Button.jsx";
import EmptyState from "../components/EmptyState.jsx";
import FlagChip from "../components/FlagChip.jsx";
import LoadingState from "../components/LoadingState.jsx";

const INGEST_STATUS_TONE = {
  PARSED: "success",
  PARSE_FAILED: "critical",
  NO_ATTACHMENT: "warning",
  RECEIVED: "warning",
};

function pollSummaryText(result) {
  if (result.messages_found === 0) return "No new emails in the inbox.";
  const parts = [`${result.messages_found} new email(s)`];
  parts.push(`${result.pos_created} draft PO(s) created`);
  if (result.routed_elsewhere > 0) parts.push(`${result.routed_elsewhere} routed to another store`);
  return `${parts.join(", ")}.`;
}

function InboxSection({ onIngested }) {
  const [ingests, setIngests] = useState([]);
  const [loading, setLoading] = useState(true);
  const [checking, setChecking] = useState(false);
  const [pollResult, setPollResult] = useState(null);
  const [pollError, setPollError] = useState(null);

  function loadIngests() {
    setLoading(true);
    return listEmailIngests()
      .then(setIngests)
      .finally(() => setLoading(false));
  }

  useEffect(() => {
    loadIngests();
  }, []);

  async function handleCheckInbox() {
    setChecking(true);
    setPollError(null);
    setPollResult(null);
    try {
      const result = await pollInboxNow();
      setPollResult(result);
      await loadIngests();
      // New emails can create draft POs, so the list above is stale too.
      if (result.pos_created > 0) onIngested?.();
    } catch (err) {
      setPollError(err.message);
    } finally {
      setChecking(false);
    }
  }

  return (
    <div style={{ marginTop: 24 }}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
        <h3 style={{ margin: 0 }}>Inbox</h3>
        <Button size="sm" onClick={handleCheckInbox} disabled={checking}>
          {checking ? "Checking..." : "Check inbox"}
        </Button>
      </div>

      {pollError && <p style={{ color: "var(--color-critical-border)", fontSize: "var(--font-size-sm)" }}>{pollError}</p>}
      {pollResult && (
        <div style={{ marginTop: 10, background: "var(--color-surface-muted)", padding: 8, borderRadius: "var(--radius-sm)" }}>
          {/* A reachable-but-empty inbox and an unreachable one are different
              outcomes and must not look the same to the supervisor. */}
          <p style={{ margin: 0, color: pollResult.error ? "var(--color-critical-border)" : undefined }}>
            {pollResult.error ?? pollSummaryText(pollResult)}
          </p>
        </div>
      )}

      {loading && <LoadingState label="Loading inbox..." />}
      {!loading && ingests.length === 0 && <EmptyState>No emails ingested yet.</EmptyState>}
      {!loading && ingests.length > 0 && (
        <table className="data-table">
          <thead>
            <tr>
              <th>Time</th>
              <th>From</th>
              <th>Subject</th>
              <th>Status</th>
              <th>PO</th>
            </tr>
          </thead>
          <tbody>
            {ingests.map((ing) => (
              <tr key={ing.id}>
                <td>{new Date(ing.received_at).toLocaleString()}</td>
                <td>{ing.from_addr}</td>
                <td>{ing.subject}</td>
                <td>
                  <span className={`badge badge--${INGEST_STATUS_TONE[ing.status] || "warning"}`}>{ing.status}</span>
                </td>
                <td>{ing.po_number ?? "-"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function LinesTable({ lines }) {
  return (
    <table className="data-table" style={{ marginTop: 8 }}>
      <thead>
        <tr>
          <th>Product text</th>
          <th>Matched</th>
          <th>Qty</th>
          <th>Flags</th>
        </tr>
      </thead>
      <tbody>
        {lines.map((line) => (
          <tr key={line.id}>
            <td>{line.raw_product_text ?? "-"}</td>
            <td style={{ color: line.matched_product ? "var(--color-success)" : "var(--color-warning)" }}>
              {line.matched_product ?? "UNMATCHED"}
            </td>
            <td>{line.expected_qty}</td>
            <td>
              {line.flags.map((f) => (
                <FlagChip key={f.code} flag={f} />
              ))}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function DraftCard({ po, canManage, onChanged }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function handleConfirm() {
    setBusy(true);
    setError(null);
    try {
      await confirmPO(po.id);
      onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDiscard() {
    setBusy(true);
    setError(null);
    try {
      await discardPO(po.id);
      onChanged();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="card">
      <strong>{po.po_number ?? "(no PO number)"}</strong> &mdash; {po.status} &middot; {po.document_type}
      <LinesTable lines={po.lines} />
      {po.lines.length === 0 && <p style={{ color: "var(--color-text-faint)", fontSize: "var(--font-size-sm)" }}>No lines parsed.</p>}
      {error && <p style={{ color: "var(--color-critical-border)", fontSize: "var(--font-size-sm)" }}>{error}</p>}
      {canManage && (
        <div style={{ marginTop: 8 }}>
          {po.status === "DRAFT" && (
            <Button size="sm" onClick={handleConfirm} disabled={busy} style={{ marginRight: 8 }}>
              Confirm
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={handleDiscard} disabled={busy}>
            Discard
          </Button>
        </div>
      )}
    </div>
  );
}

export default function POsPage({ canManage = true }) {
  const [drafts, setDrafts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [poNumber, setPoNumber] = useState("");
  const [supplierName, setSupplierName] = useState("");
  const [deliveryDate, setDeliveryDate] = useState("");
  const [uploading, setUploading] = useState(false);
  const [uploadResult, setUploadResult] = useState(null);
  const [uploadError, setUploadError] = useState(null);
  const fileInputRef = useRef(null);

  async function loadDrafts() {
    setLoading(true);
    try {
      const [draftPos, failedPos] = await Promise.all([listPOs("DRAFT"), listPOs("PARSE_FAILED")]);
      setDrafts([...draftPos, ...failedPos]);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadDrafts();
  }, []);

  async function handleUpload(e) {
    e.preventDefault();
    const file = fileInputRef.current?.files?.[0];
    if (!file) return;

    setUploading(true);
    setUploadError(null);
    setUploadResult(null);
    try {
      const result = await uploadPO(file, {
        po_number: poNumber || undefined,
        supplier_name: supplierName || undefined,
        expected_delivery_date: deliveryDate || undefined,
      });
      setUploadResult(result);
      setPoNumber("");
      setSupplierName("");
      setDeliveryDate("");
      if (fileInputRef.current) fileInputRef.current.value = "";
      await loadDrafts();
    } catch (err) {
      setUploadError(err.message);
    } finally {
      setUploading(false);
    }
  }

  return (
    <div>
      <h2>Documents</h2>

      {canManage ? (
        <form onSubmit={handleUpload} className="card">
          <strong style={{ display: "block", marginBottom: 8 }}>Upload document (CSV or PDF)</strong>
          <input ref={fileInputRef} type="file" accept=".csv,application/pdf" style={{ display: "block", marginBottom: 8 }} />
          <label style={{ display: "block", marginBottom: 6 }}>
            PO number (optional, required for CSV):{" "}
            <input type="text" value={poNumber} onChange={(e) => setPoNumber(e.target.value)} />
          </label>
          <label style={{ display: "block", marginBottom: 6 }}>
            Supplier name (optional):{" "}
            <input type="text" value={supplierName} onChange={(e) => setSupplierName(e.target.value)} />
          </label>
          <label style={{ display: "block", marginBottom: 6 }}>
            Delivery date (optional, DD/MM/YYYY):{" "}
            <input type="text" value={deliveryDate} onChange={(e) => setDeliveryDate(e.target.value)} />
          </label>
          <Button type="submit" variant="primary" disabled={uploading} style={{ marginTop: 6 }}>
            {uploading ? "Uploading..." : "Upload"}
          </Button>
          {uploadError && <p style={{ color: "var(--color-critical-border)" }}>{uploadError}</p>}
          {uploadResult && (
            <div style={{ marginTop: 10, background: "var(--color-surface-muted)", padding: 8, borderRadius: "var(--radius-sm)" }}>
              <p style={{ margin: 0 }}>
                Parsed as <strong>{uploadResult.status}</strong> ({uploadResult.po_number ?? "no PO number"}),{" "}
                {uploadResult.lines.length} line(s), {uploadResult.lines_skipped} skipped, confidence{" "}
                {(uploadResult.overall_confidence * 100).toFixed(0)}%.
              </p>
              {uploadResult.notes && (
                <p style={{ margin: "4px 0 0", fontSize: "var(--font-size-sm)", color: "var(--color-text-muted)" }}>
                  {uploadResult.notes}
                </p>
              )}
            </div>
          )}
        </form>
      ) : (
        <p style={{ color: "var(--color-text-muted)" }}>Only supervisors can upload, confirm, or discard purchase order documents.</p>
      )}

      <h3>Awaiting review ({drafts.length})</h3>
      {loading && <LoadingState label="Loading documents..." />}
      {!loading && drafts.length === 0 && <EmptyState>Nothing awaiting review.</EmptyState>}
      {drafts.map((po) => (
        <DraftCard key={po.id} po={po} canManage={canManage} onChanged={loadDrafts} />
      ))}

      {canManage && <InboxSection onIngested={loadDrafts} />}
    </div>
  );
}
