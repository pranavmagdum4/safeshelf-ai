import { useEffect, useState } from "react";
import { getDashboardSummary, getRecentActions } from "../api.js";
import AuthedImage from "../components/AuthedImage.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";
import LoadingState from "../components/LoadingState.jsx";
import StatCard from "../components/StatCard.jsx";

// Phase 22/23: the feed reads from AuditEvent, so its "action" values are
// the audit action strings (SCAN_APPROVED, PO_CONFIRMED, DISPOSITION_..., ...),
// not the old ScanStatus values - and it's no longer scan-only.
const ACTION_LABEL = {
  SCAN_AUTO_APPROVED: "Auto-approved",
  SCAN_APPROVED: "Approved",
  SCAN_REJECTED: "Rejected",
  SCAN_ESCALATED: "Escalated",
  PO_CONFIRMED: "PO confirmed",
  DISPOSITION_RECOMMENDED: "Disposition recommended",
  DISPOSITION_ACCEPTED: "Disposition accepted",
  DISPOSITION_REJECTED: "Disposition rejected",
  SUPPLIER_ROOT_CAUSE_COMPUTED: "Root-cause analysis",
};

const ACTION_TONE = {
  SCAN_AUTO_APPROVED: "success",
  SCAN_APPROVED: "success",
  SCAN_REJECTED: "critical",
  SCAN_ESCALATED: "warning",
  PO_CONFIRMED: "success",
  DISPOSITION_RECOMMENDED: "warning",
  DISPOSITION_ACCEPTED: "success",
  DISPOSITION_REJECTED: "critical",
  SUPPLIER_ROOT_CAUSE_COMPUTED: "warning",
};

const ENTITY_BADGE_LABEL = { PO: "PO", DISPOSITION: "REC", SUPPLIER: "R/C" };

export default function DashboardPage() {
  const [summary, setSummary] = useState(null);
  const [summaryLoading, setSummaryLoading] = useState(true);
  const [summaryError, setSummaryError] = useState(null);

  const [actions, setActions] = useState([]);
  const [actionsLoading, setActionsLoading] = useState(true);
  const [actionsError, setActionsError] = useState(null);

  useEffect(() => {
    getDashboardSummary()
      .then(setSummary)
      .catch((err) => setSummaryError(err.message || "Failed to load dashboard"))
      .finally(() => setSummaryLoading(false));

    getRecentActions(20, 0)
      .then(setActions)
      .catch((err) => setActionsError(err.message || "Failed to load recent actions"))
      .finally(() => setActionsLoading(false));
  }, []);

  return (
    <div>
      <h2>Dashboard</h2>

      {summaryLoading && <LoadingState label="Loading dashboard..." />}
      {!summaryLoading && summaryError && <ErrorState>{summaryError}</ErrorState>}
      {!summaryLoading && summary && (
        <>
          <div className="stat-grid">
            <StatCard label="Cases Scanned Today" value={summary.cases_scanned_today} />
            <StatCard
              label="Compliance Flags"
              value={summary.compliance_flags_today}
              tone={summary.compliance_flags_delta > 0 ? "warning" : "success"}
              delta={summary.compliance_flags_delta}
              deltaLabel="vs yesterday"
            />
            <StatCard
              label="Pending Human Review"
              value={summary.pending_human_review}
              tone={summary.pending_human_review > 0 ? "warning" : "success"}
            />
            <StatCard
              label="Near-Expiry Batches"
              value={summary.near_expiry_batches}
              tone={summary.near_expiry_batches > 0 ? "warning" : "success"}
            />
          </div>

          <div className="quality-strip">
            <div className="quality-stat">
              Avg extraction confidence:{" "}
              <strong>
                {summary.avg_vlm_confidence != null ? `${(summary.avg_vlm_confidence * 100).toFixed(0)}%` : "no data yet"}
              </strong>
            </div>
            <div className="quality-stat">
              Auto-approved without review:{" "}
              <strong>
                {summary.auto_approved_pct != null ? `${(summary.auto_approved_pct * 100).toFixed(0)}%` : "no data yet"}
              </strong>
            </div>
          </div>
        </>
      )}

      <h3>Recent Staff Actions</h3>
      {actionsLoading && <LoadingState label="Loading recent actions..." />}
      {!actionsLoading && actionsError && <ErrorState>{actionsError}</ErrorState>}
      {!actionsLoading && !actionsError && actions.length === 0 && <EmptyState>No actions yet.</EmptyState>}
      {!actionsLoading && !actionsError && actions.length > 0 && (
        <ul style={{ listStyle: "none", padding: 0 }}>
          {actions.map((a, i) => (
            <li key={`${a.entity_type}-${a.entity_id}-${i}`} className="card" style={{ display: "flex", gap: 12, alignItems: "flex-start" }}>
              {a.entity_type === "SCAN" ? (
                <AuthedImage
                  scanId={a.entity_id}
                  alt="scan evidence"
                  style={{ width: 56, height: 56, objectFit: "cover", borderRadius: "var(--radius-sm)", flexShrink: 0 }}
                />
              ) : (
                <div
                  style={{
                    width: 56, height: 56, borderRadius: "var(--radius-sm)", flexShrink: 0,
                    background: "var(--color-surface-muted)", display: "flex", alignItems: "center",
                    justifyContent: "center", fontSize: "var(--font-size-xs)", color: "var(--color-text-muted)",
                  }}
                >
                  {ENTITY_BADGE_LABEL[a.entity_type] || a.entity_type}
                </div>
              )}
              <div>
                <span className={`badge badge--${ACTION_TONE[a.action] || "warning"}`}>
                  {ACTION_LABEL[a.action] || a.action}
                </span>{" "}
                <strong>
                  {a.entity_type === "SCAN" && (a.product ?? "unmatched product")}
                  {a.entity_type === "PO" && `Purchase Order #${a.entity_id}`}
                  {a.entity_type === "DISPOSITION" && `Disposition #${a.entity_id}`}
                  {a.entity_type === "SUPPLIER" && `Supplier #${a.entity_id}`}
                </strong>
                <div style={{ fontSize: "var(--font-size-sm)", color: "var(--color-text-muted)" }}>
                  {a.actor_type === "HUMAN" ? a.actor_name : "System"} &middot; {new Date(a.when).toLocaleString()}
                  {a.key_flag && ` · ${a.key_flag}`}
                  {a.rationale && ` · "${a.rationale}"`}
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
