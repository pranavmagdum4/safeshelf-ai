import { useState, useEffect } from "react";
import { createComplaint, decideDisposition, exportInspectionPack, getDispositions, getWorklist } from "../api.js";
import { downloadBlob } from "../download.js";
import Button from "../components/Button.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";
import LoadingState from "../components/LoadingState.jsx";
import RootCauseCard from "../components/RootCauseCard.jsx";

const RISK_META = {
  pull_now: { label: "PULL_NOW", tone: "critical" },
  watch: { label: "WATCH", tone: "warning" },
  ok: { label: "OK", tone: "success" },
};

// Phase 23: deterministic, not a model - see app/disposition.py. Recommend
// only - accepting/rejecting never executes a transfer, markdown, or
// write-off anywhere, and never reprices.
const ACTION_META = {
  PRIORITIZE_PICKING: { label: "Prioritize picking", tone: "warning" },
  RECOMMEND_MARKDOWN: { label: "Recommend markdown", tone: "warning" },
  RECOMMEND_TRANSFER: { label: "Recommend transfer", tone: "warning" },
  RECOMMEND_WRITE_OFF: { label: "Recommend write-off", tone: "critical" },
};

function DispositionRow({ item, canDecide, onDecided }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const action = ACTION_META[item.recommended_action] || { label: item.recommended_action, tone: "warning" };

  async function handleDecide(decision) {
    setBusy(true);
    setError(null);
    try {
      await decideDisposition(item.id, decision);
      onDecided();
    } catch (err) {
      setError(err.message || "Failed to record decision");
    } finally {
      setBusy(false);
    }
  }

  return (
    <tr>
      <td>{item.product_name}</td>
      <td>{item.batch_code}</td>
      <td>
        <span className={`badge badge--${action.tone}`}>{action.label}</span>
      </td>
      <td style={{ fontSize: "var(--font-size-sm)", maxWidth: 360 }}>{item.rationale}</td>
      <td>{item.markdown_floor != null ? `Rs.${item.markdown_floor.toFixed(2)}` : "-"}</td>
      <td>
        {item.status === "RECOMMENDED" ? (
          canDecide ? (
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              <Button size="sm" variant="success" onClick={() => handleDecide("accept")} disabled={busy}>
                Accept
              </Button>
              <Button size="sm" variant="danger" onClick={() => handleDecide("reject")} disabled={busy}>
                Reject
              </Button>
            </div>
          ) : (
            <span style={{ color: "var(--color-text-muted)", fontSize: "var(--font-size-sm)" }}>Pending decision</span>
          )
        ) : (
          <span className={`badge badge--${item.status === "ACCEPTED" ? "success" : "critical"}`}>
            {item.status} by {item.decided_by ?? "unknown"}
          </span>
        )}
        {error && <p style={{ color: "var(--color-critical-border)", fontSize: "var(--font-size-xs)" }}>{error}</p>}
      </td>
    </tr>
  );
}

function DispositionsSection({ canDecide }) {
  const [dispositions, setDispositions] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  function load() {
    setLoading(true);
    getDispositions()
      .then(setDispositions)
      .catch((err) => setError(err.message || "Failed to load recommended actions"))
      .finally(() => setLoading(false));
  }

  useEffect(load, []);

  return (
    <div style={{ marginBottom: 24 }}>
      <h2>Recommended Actions</h2>
      {loading && <LoadingState label="Loading recommended actions..." />}
      {!loading && error && <ErrorState>{error}</ErrorState>}
      {!loading && !error && dispositions.length === 0 && (
        <EmptyState>No at-risk batches right now - nothing needs a disposition decision.</EmptyState>
      )}
      {!loading && !error && dispositions.length > 0 && (
        <div style={{ overflowX: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>Product</th>
                <th>Batch</th>
                <th>Recommended</th>
                <th>Rationale</th>
                <th>Markdown Floor</th>
                <th>Decision</th>
              </tr>
            </thead>
            <tbody>
              {dispositions.map((item) => (
                <DispositionRow key={item.id} item={item} canDecide={canDecide} onDecided={load} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

const COMPLAINT_TYPES = ["EXPIRED_ON_DELIVERY", "SPOILED", "PACKAGING", "OTHER"];

// pull_now -> watch -> ok is already the overall FEFO priority order (each
// bucket is sorted server-side by remaining_life_days ascending), so a
// single combined table's row position doubles as the FEFO rank.
function flattenWorklist(worklist) {
  const combined = [
    ...worklist.pull_now.map((item) => ({ ...item, risk: "pull_now" })),
    ...worklist.watch.map((item) => ({ ...item, risk: "watch" })),
    ...worklist.ok.map((item) => ({ ...item, risk: "ok" })),
  ];
  return combined.map((item, index) => ({ ...item, fefoRank: index + 1 }));
}

function ComplaintSheet({ batchId, onClose, onLogged }) {
  const [complaintType, setComplaintType] = useState(COMPLAINT_TYPES[0]);
  const [notes, setNotes] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState(null);

  async function submit() {
    setSubmitting(true);
    setError(null);
    try {
      const result = await createComplaint({ batch_id: batchId, complaint_type: complaintType, notes: notes || null });
      onLogged(result.root_cause);
    } catch (err) {
      setError(err.message || "Failed to log complaint");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div style={{ padding: 10, background: "var(--color-surface-muted)", borderRadius: "var(--radius-sm)", minWidth: 200 }}>
      <label style={{ display: "block", marginBottom: 6 }}>
        Type:{" "}
        <select value={complaintType} onChange={(e) => setComplaintType(e.target.value)}>
          {COMPLAINT_TYPES.map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
      </label>
      <textarea
        placeholder="Notes (optional)"
        value={notes}
        onChange={(e) => setNotes(e.target.value)}
        rows={2}
        style={{ width: "100%", marginBottom: 6, boxSizing: "border-box" }}
      />
      {error && <p style={{ color: "var(--color-critical-border)", fontSize: "var(--font-size-sm)" }}>{error}</p>}
      <Button size="sm" onClick={submit} disabled={submitting} style={{ marginRight: 6 }}>
        {submitting ? "Submitting..." : "Submit"}
      </Button>
      <Button size="sm" variant="ghost" onClick={onClose} disabled={submitting}>
        Cancel
      </Button>
    </div>
  );
}

function WorklistRow({ item }) {
  const [sheetOpen, setSheetOpen] = useState(false);
  const [logged, setLogged] = useState(false);
  const [rootCause, setRootCause] = useState(null);
  const risk = RISK_META[item.risk];

  return (
    <>
      <tr>
        <td>{item.product_name}</td>
        <td>{item.product_sku}</td>
        <td>{item.batch_code}</td>
        <td>{item.printed_expiry}</td>
        <td>{item.remaining_life_days}</td>
        <td>{item.fefoRank}</td>
        <td>{item.unit_count}</td>
        <td>
          <span className={`badge badge--${risk.tone}`}>{risk.label}</span>
        </td>
        <td>
          {logged ? (
            <span style={{ color: "var(--color-success)", fontSize: "var(--font-size-sm)" }}>Logged</span>
          ) : sheetOpen ? (
            <ComplaintSheet
              batchId={item.batch_id}
              onClose={() => setSheetOpen(false)}
              onLogged={(loggedRootCause) => {
                setSheetOpen(false);
                setLogged(true);
                setRootCause(loggedRootCause);
              }}
            />
          ) : (
            <Button size="sm" variant="ghost" onClick={() => setSheetOpen(true)}>
              Log complaint
            </Button>
          )}
        </td>
      </tr>
      {rootCause && (
        <tr>
          <td colSpan={9} style={{ paddingTop: 0 }}>
            <RootCauseCard rootCause={rootCause} />
          </td>
        </tr>
      )}
    </>
  );
}

export default function WorklistPage({ canDecide = false }) {
  const [worklist, setWorklist] = useState(null);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState(null);

  useEffect(() => {
    getWorklist()
      .then(setWorklist)
      .finally(() => setLoading(false));
  }, []);

  if (loading) return <LoadingState label="Loading worklist..." />;
  if (!worklist) return <ErrorState>Could not load worklist.</ErrorState>;

  const rows = flattenWorklist(worklist);
  const searchLower = search.trim().toLowerCase();
  const visibleRows = searchLower
    ? rows.filter((r) =>
        [r.product_name, r.product_sku, r.batch_code].some((v) => v.toLowerCase().includes(searchLower))
      )
    : rows;

  async function handleExportFlagged() {
    if (visibleRows.length === 0) return;
    setExporting(true);
    setExportError(null);
    try {
      // Scopes the existing Phase 14 date-ranged export to whatever's
      // currently visible in the worklist, via the range its batches were
      // received in - genuine reuse, no new report logic.
      const dates = visibleRows.map((r) => r.received_date).sort();
      const dateFrom = dates[0];
      const dateTo = dates[dates.length - 1];
      const blob = await exportInspectionPack(dateFrom, dateTo);
      downloadBlob(blob, `fssai-flagged-items_${dateFrom}_${dateTo}.pdf`);
    } catch (err) {
      setExportError(err.message || "Export failed");
    } finally {
      setExporting(false);
    }
  }

  return (
    <div>
      <DispositionsSection canDecide={canDecide} />

      <h2>Worklist</h2>

      <div style={{ display: "flex", gap: 8, marginBottom: 12, flexWrap: "wrap", alignItems: "center" }}>
        <input
          type="text"
          placeholder="Search product, SKU, or batch..."
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          style={{ flex: "1 1 200px" }}
        />
        <Button size="sm" onClick={handleExportFlagged} disabled={exporting || visibleRows.length === 0}>
          {exporting ? "Exporting..." : "Export flagged items as PDF"}
        </Button>
      </div>
      {exportError && <p style={{ color: "var(--color-critical-border)" }}>{exportError}</p>}

      {visibleRows.length === 0 && <EmptyState>No batches match.</EmptyState>}
      {visibleRows.length > 0 && (
        <div style={{ overflowX: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>Product</th>
                <th>SKU</th>
                <th>Batch</th>
                <th>Expiry</th>
                {/* Named precisely: this is the stored figure with the
                    perishable haircut applied, NOT days to printed expiry -
                    the Dispatch Gate computes that one differently. */}
                <th>Effective remaining life</th>
                <th>FEFO Rank</th>
                <th>Qty</th>
                <th>Risk</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {visibleRows.map((item) => (
                <WorklistRow key={item.batch_id} item={item} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
