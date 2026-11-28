import { useEffect, useState } from "react";
import {
  getComplaintProvenance,
  listComplaints,
  quarantineComplaintBatch,
  releaseBatchFromQuarantine,
} from "../api.js";
import Button from "../components/Button.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";
import LoadingState from "../components/LoadingState.jsx";

// Event types grouped by what they mean to an investigator, so the timeline
// reads at a glance instead of as a wall of identical rows.
const EVENT_TONE = {
  RECONCILIATION_FLAG: "critical",
  NOT_RECORDED: "warning",
  DISPATCH_ELIGIBILITY: "info",
  COMPLAINT_LOGGED: "critical",
  AUDIT_EVENT: "muted",
};

const EVENT_LABEL = {
  SUPPLIER_PO: "Supplier / PO",
  DOCUMENT_SOURCE: "Document source",
  SCAN_RECEIVED: "Scanned at receiving",
  RECEIPT_VALIDATION: "Receipt validation",
  RECONCILIATION_FLAG: "Flag raised",
  SCAN_REVIEWED: "Review decision",
  BATCH_CREATED: "Batch accepted",
  DISPOSITION_RECOMMENDED: "Disposition recommended",
  DISPOSITION_DECIDED: "Disposition decided",
  COMPLAINT_LOGGED: "Complaint logged",
  AUDIT_EVENT: "Audit event",
  DISPATCH_ELIGIBILITY: "Dispatch eligibility (now)",
  NOT_RECORDED: "Not recorded",
};

const DOT_COLOR = {
  critical: "var(--color-critical-border)",
  warning: "var(--color-warning-border)",
  info: "var(--color-success-border)",
  muted: "var(--color-text-faint)",
};

function TimelineEntry({ entry, isLast }) {
  const tone = EVENT_TONE[entry.event_type] || "muted";

  return (
    <li style={{ display: "flex", gap: 12, listStyle: "none" }}>
      {/* Rail: dot plus the connecting line, drawn with borders so no new
          dependency is needed for the timeline look. */}
      <div style={{ display: "flex", flexDirection: "column", alignItems: "center", flexShrink: 0 }}>
        <span
          style={{
            width: 12, height: 12, borderRadius: "50%", marginTop: 5,
            background: DOT_COLOR[tone], flexShrink: 0,
          }}
        />
        {!isLast && <span style={{ flex: 1, width: 2, background: "var(--color-border)", minHeight: 18 }} />}
      </div>

      <div style={{ paddingBottom: 18, minWidth: 0 }}>
        <div style={{ display: "flex", gap: 8, alignItems: "baseline", flexWrap: "wrap" }}>
          <strong style={{ fontSize: "var(--font-size-sm)" }}>
            {EVENT_LABEL[entry.event_type] || entry.event_type}
          </strong>
          <span style={{ fontSize: "var(--font-size-xs)", color: "var(--color-text-muted)" }}>
            {new Date(entry.at).toLocaleString()}
          </span>
          {entry.actor && (
            <span className="badge badge--success" style={{ fontSize: "var(--font-size-xs)" }}>
              {entry.actor}
            </span>
          )}
        </div>
        <p
          style={{
            margin: "2px 0 0",
            fontSize: "var(--font-size-sm)",
            color: tone === "muted" ? "var(--color-text-muted)" : undefined,
            wordBreak: "break-word",
          }}
        >
          {entry.description}
        </p>
      </div>
    </li>
  );
}

function QuarantineBanner({ data, onQuarantine, onRelease, busy, error }) {
  const [confirming, setConfirming] = useState(false);
  const [releasing, setReleasing] = useState(false);
  const [reason, setReason] = useState("");

  // Mirrors the backend rule: a whitespace-only justification is not a
  // justification. Disabling the button keeps the UI from ever sending
  // something the action layer will refuse with a 400.
  const reasonIsValid = reason.trim().length > 0;

  if (data.quarantined) {
    return (
      <div className="card card--critical">
        <strong>&#9888; QUARANTINED</strong>
        <p style={{ margin: "4px 0 0", fontSize: "var(--font-size-sm)" }}>
          Batch {data.batch_code} is on hold as a product-safety issue. It is excluded from the FEFO
          worklist and blocked at the dispatch gate, so it cannot be picked or sent to a customer.
        </p>
        <p style={{ margin: "6px 0 0", fontSize: "var(--font-size-xs)", color: "var(--color-text-muted)" }}>
          Dispatch gate: {data.dispatch_decision} &middot; {data.dispatch_reason}
        </p>

        {error && <p style={{ color: "var(--color-critical-border)", fontSize: "var(--font-size-sm)" }}>{error}</p>}

        {!releasing ? (
          <Button size="sm" onClick={() => setReleasing(true)} disabled={busy} style={{ marginTop: 8 }}>
            Release from quarantine
          </Button>
        ) : (
          <div style={{ marginTop: 8 }}>
            <label style={{ display: "block", fontSize: "var(--font-size-sm)", marginBottom: 4 }}>
              Reason for release (required &mdash; recorded against your name in the audit trail):
            </label>
            <textarea
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              rows={2}
              placeholder="e.g. Supplier provided a clean certificate of analysis; batch re-inspected and found sound."
              style={{ width: "100%", maxWidth: "100%", boxSizing: "border-box", marginBottom: 6 }}
            />
            <Button
              size="sm"
              variant="primary"
              onClick={() => onRelease(reason)}
              disabled={busy || !reasonIsValid}
              style={{ marginRight: 8 }}
            >
              {busy ? "Releasing..." : "Confirm release"}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setReleasing(false);
                setReason("");
              }}
              disabled={busy}
            >
              Cancel
            </Button>
            {!reasonIsValid && (
              <p style={{ margin: "6px 0 0", fontSize: "var(--font-size-xs)", color: "var(--color-text-muted)" }}>
                A written reason is required before this batch can be released.
              </p>
            )}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="card card--warning">
      <strong>Not quarantined</strong>
      <p style={{ margin: "4px 0 0", fontSize: "var(--font-size-sm)" }}>
        Batch {data.batch_code} is still in normal circulation. Dispatch gate currently says{" "}
        <strong>{data.dispatch_decision}</strong>.
      </p>
      {error && <p style={{ color: "var(--color-critical-border)", fontSize: "var(--font-size-sm)" }}>{error}</p>}

      {!confirming ? (
        <Button size="sm" onClick={() => setConfirming(true)} disabled={busy} style={{ marginTop: 8 }}>
          Quarantine this batch
        </Button>
      ) : (
        <div style={{ marginTop: 8 }}>
          {/* Confirmation step: quarantining pulls stock out of circulation,
              so it should not be a single stray click. */}
          <p style={{ margin: "0 0 6px", fontSize: "var(--font-size-sm)" }}>
            Resolve this complaint as a product-safety issue and hold batch {data.batch_code}? It will be
            removed from the worklist and blocked at dispatch.
          </p>
          <Button size="sm" variant="primary" onClick={onQuarantine} disabled={busy} style={{ marginRight: 8 }}>
            {busy ? "Quarantining..." : "Yes, quarantine"}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setConfirming(false)} disabled={busy}>
            Cancel
          </Button>
        </div>
      )}
    </div>
  );
}

export default function RootCausePage() {
  const [complaints, setComplaints] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [data, setData] = useState(null);
  const [loadingList, setLoadingList] = useState(true);
  const [loadingProv, setLoadingProv] = useState(false);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [quarantineError, setQuarantineError] = useState(null);

  useEffect(() => {
    listComplaints()
      .then((rows) => {
        setComplaints(rows);
        if (rows.length > 0) setSelectedId(rows[0].id);
      })
      .catch((err) => setError(err.message))
      .finally(() => setLoadingList(false));
  }, []);

  async function loadProvenance(id) {
    if (id == null) return;
    setLoadingProv(true);
    setError(null);
    setQuarantineError(null);
    try {
      setData(await getComplaintProvenance(id));
    } catch (err) {
      setError(err.message);
      setData(null);
    } finally {
      setLoadingProv(false);
    }
  }

  useEffect(() => {
    loadProvenance(selectedId);
  }, [selectedId]);

  async function handleQuarantine() {
    setBusy(true);
    setQuarantineError(null);
    try {
      await quarantineComplaintBatch(selectedId);
      await loadProvenance(selectedId);
      // The list carries a quarantined flag per row, so refresh it too.
      setComplaints(await listComplaints());
    } catch (err) {
      setQuarantineError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleRelease(reason) {
    setBusy(true);
    setQuarantineError(null);
    try {
      await releaseBatchFromQuarantine(data.batch_id, reason);
      await loadProvenance(selectedId);
      setComplaints(await listComplaints());
    } catch (err) {
      setQuarantineError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <h2>Root Cause</h2>
      <p style={{ color: "var(--color-text-muted)", fontSize: "var(--font-size-sm)", marginTop: 4 }}>
        Every complaint opens its full chain &mdash; supplier, document, receipt check, review, disposition
        and audit trail. A complaint cannot be closed without seeing what caused it.
      </p>

      {loadingList && <LoadingState label="Loading complaints..." />}
      {!loadingList && complaints.length === 0 && <EmptyState>No complaints logged yet.</EmptyState>}

      {complaints.length > 0 && (
        <label style={{ display: "block", margin: "12px 0" }}>
          Complaint:{" "}
          <select
            value={selectedId ?? ""}
            onChange={(e) => setSelectedId(Number(e.target.value))}
            style={{ maxWidth: "100%" }}
          >
            {complaints.map((c) => (
              <option key={c.id} value={c.id}>
                #{c.id} &middot; {c.complaint_type} &middot; {c.product_name ?? "unknown product"} (
                {c.batch_code}){c.quarantined ? " - QUARANTINED" : ""}
              </option>
            ))}
          </select>
        </label>
      )}

      {error && <ErrorState>{error}</ErrorState>}
      {loadingProv && <LoadingState label="Assembling provenance..." />}

      {!loadingProv && data && (
        <>
          <QuarantineBanner
            data={data}
            onQuarantine={handleQuarantine}
            onRelease={handleRelease}
            busy={busy}
            error={quarantineError}
          />

          <div className="card" style={{ marginTop: 12 }}>
            <strong>{data.product_name ?? "Unknown product"}</strong>{" "}
            <span style={{ color: "var(--color-text-muted)" }}>
              &middot; {data.batch_code} &middot; {data.supplier_name ?? "unrecorded supplier"}
            </span>
            <p style={{ margin: "4px 0 0", fontSize: "var(--font-size-sm)", color: "var(--color-text-muted)" }}>
              Complaint #{data.complaint_id} &middot; {data.complaint_type} &middot; {data.timeline.length} events
            </p>
          </div>

          <h3 style={{ marginTop: 18 }}>Provenance timeline</h3>
          <ul style={{ margin: 0, padding: 0 }}>
            {data.timeline.map((entry, i) => (
              <TimelineEntry
                key={`${entry.event_type}-${entry.at}-${i}`}
                entry={entry}
                isLast={i === data.timeline.length - 1}
              />
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
