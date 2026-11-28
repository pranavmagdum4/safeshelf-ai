import { useEffect, useState } from "react";
import { getAuditLog } from "../api.js";
import Button from "../components/Button.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";
import LoadingState from "../components/LoadingState.jsx";

// Full audit trail (ad-hoc follow-up after Phase 25) - unlike the
// Dashboard's "Recent Staff Actions" (a curated recent-N feed), this reads
// every AuditEntityType, including compliance questions asked, and
// supports filtering + pagination over the complete history.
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
  COMPLIANCE_QUERY_ASKED: "Compliance question asked",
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
  COMPLIANCE_QUERY_ASKED: "success",
};

const ENTITY_TYPES = ["SCAN", "PO", "DISPOSITION", "SUPPLIER", "COMPLIANCE_QUERY"];
const PAGE_SIZE = 50;

export default function AuditLogPage() {
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState(null);
  const [entityType, setEntityType] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");

  function load(offset) {
    const setBusy = offset === 0 ? setLoading : setLoadingMore;
    setBusy(true);
    setError(null);
    getAuditLog({ limit: PAGE_SIZE, offset, entityType: entityType || undefined, dateFrom: dateFrom || undefined, dateTo: dateTo || undefined })
      .then((data) => {
        setItems((prev) => (offset === 0 ? data.items : [...prev, ...data.items]));
        setTotal(data.total);
      })
      .catch((err) => setError(err.message || "Failed to load audit log"))
      .finally(() => setBusy(false));
  }

  useEffect(() => {
    load(0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [entityType, dateFrom, dateTo]);

  const canLoadMore = items.length < total;

  return (
    <div>
      <h2>Audit Log</h2>
      <p style={{ color: "var(--color-text-muted)", fontSize: "var(--font-size-sm)" }}>
        The complete, tamper-evident trail of every state change and compliance question in this
        store - who did what, when, and why.
      </p>

      <div style={{ display: "flex", gap: 8, marginBottom: 12, flexWrap: "wrap", alignItems: "center" }}>
        <select value={entityType} onChange={(e) => setEntityType(e.target.value)}>
          <option value="">All types</option>
          {ENTITY_TYPES.map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
        <label style={{ fontSize: "var(--font-size-sm)" }}>
          From <input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
        </label>
        <label style={{ fontSize: "var(--font-size-sm)" }}>
          To <input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
        </label>
      </div>

      {loading && <LoadingState label="Loading audit log..." />}
      {!loading && error && <ErrorState>{error}</ErrorState>}
      {!loading && !error && items.length === 0 && <EmptyState>No audit events match these filters.</EmptyState>}

      {!loading && !error && items.length > 0 && (
        <>
          <div style={{ overflowX: "auto" }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>When</th>
                  <th>Actor</th>
                  <th>Action</th>
                  <th>Entity</th>
                  <th>Details</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr key={item.id}>
                    <td>{new Date(item.when).toLocaleString()}</td>
                    <td>{item.actor_type === "HUMAN" ? item.actor_name : `System${item.emitted_by ? ` (${item.emitted_by})` : ""}`}</td>
                    <td>
                      <span className={`badge badge--${ACTION_TONE[item.action] || "warning"}`}>
                        {ACTION_LABEL[item.action] || item.action}
                      </span>
                    </td>
                    <td>
                      {item.entity_type} #{item.entity_id}
                    </td>
                    <td style={{ fontSize: "var(--font-size-sm)" }}>
                      {item.product && <div>{item.product}</div>}
                      {item.key_flag && <div>{item.key_flag}</div>}
                      {item.rationale && <div style={{ color: "var(--color-text-muted)" }}>"{item.rationale}"</div>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div style={{ marginTop: 12, display: "flex", alignItems: "center", gap: 12 }}>
            <span style={{ fontSize: "var(--font-size-sm)", color: "var(--color-text-muted)" }}>
              Showing {items.length} of {total}
            </span>
            {canLoadMore && (
              <Button size="sm" variant="ghost" onClick={() => load(items.length)} disabled={loadingMore}>
                {loadingMore ? "Loading..." : "Load more"}
              </Button>
            )}
          </div>
        </>
      )}
    </div>
  );
}
