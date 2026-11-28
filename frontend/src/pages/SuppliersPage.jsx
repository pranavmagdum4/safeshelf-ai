import { useEffect, useState } from "react";
import { getSupplierDetail, getSupplierScorecard } from "../api.js";
import AuthedImage from "../components/AuthedImage.jsx";
import Button from "../components/Button.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";
import FlagChip from "../components/FlagChip.jsx";
import LoadingState from "../components/LoadingState.jsx";
import RootCauseCard from "../components/RootCauseCard.jsx";
import StatCard from "../components/StatCard.jsx";

function rejectionTone(rate) {
  if (rate == null) return undefined;
  if (rate > 0.2) return "critical";
  if (rate > 0) return "warning";
  return "success";
}

function SupplierDetailView({ supplierId, onBack }) {
  const [detail, setDetail] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    getSupplierDetail(supplierId)
      .then((d) => {
        if (!cancelled) setDetail(d);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || "Failed to load supplier");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [supplierId]);

  return (
    <div>
      <Button variant="ghost" size="sm" onClick={onBack}>
        &larr; Back to scorecard
      </Button>

      {loading && <LoadingState label="Loading supplier..." />}
      {!loading && error && <ErrorState>{error}</ErrorState>}
      {!loading && !error && detail && (
        <>
          <h2>
            {detail.supplier_name} ({detail.supplier_code})
          </h2>

          <div className="stat-grid">
            <StatCard label="Scan Volume" value={detail.scan_volume} />
            <StatCard
              label="Rejection Rate"
              value={detail.rejection_rate != null ? `${Math.round(detail.rejection_rate * 100)}%` : "no data"}
              tone={rejectionTone(detail.rejection_rate)}
            />
            <StatCard
              label="Avg Shelf-life at Receipt"
              value={
                detail.avg_remaining_pct_at_receipt != null
                  ? `${Math.round(detail.avg_remaining_pct_at_receipt * 100)}%`
                  : "no data"
              }
            />
            <StatCard label="Top Reason" value={detail.top_rejection_reasons[0]?.code ?? "none"} />
          </div>

          {detail.root_cause && (
            <>
              <h3>Root-cause analysis</h3>
              <RootCauseCard rootCause={detail.root_cause} />
            </>
          )}

          <h3>Flagged / rejected receipts</h3>
          {detail.flagged_receipts.length === 0 ? (
            <EmptyState>No flagged or rejected receipts.</EmptyState>
          ) : (
            <ul style={{ listStyle: "none", padding: 0 }}>
              {detail.flagged_receipts.map((r) => (
                <li key={r.scan_id} className="card" style={{ display: "flex", gap: 12 }}>
                  <AuthedImage
                    scanId={r.scan_id}
                    alt="scan evidence"
                    style={{ width: 56, height: 56, objectFit: "cover", borderRadius: "var(--radius-sm)", flexShrink: 0 }}
                  />
                  <div>
                    <span className={`badge ${r.status === "REJECTED" ? "badge--critical" : "badge--warning"}`}>
                      {r.status}
                    </span>{" "}
                    <strong>{r.product ?? "unmatched product"}</strong>
                    <div style={{ fontSize: "var(--font-size-sm)", color: "var(--color-text-muted)" }}>
                      {new Date(r.created_at).toLocaleString()}
                    </div>
                    <div style={{ marginTop: 4 }}>
                      {r.flags.map((f) => (
                        <FlagChip key={f.code} flag={f} />
                      ))}
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}

const SORT_OPTIONS = {
  rejection_rate: (a, b) => (b.rejection_rate ?? -1) - (a.rejection_rate ?? -1),
  scan_volume: (a, b) => b.scan_volume - a.scan_volume,
  avg_shelf_life: (a, b) => (b.avg_remaining_pct_at_receipt ?? -1) - (a.avg_remaining_pct_at_receipt ?? -1),
  supplier_name: (a, b) => a.supplier_name.localeCompare(b.supplier_name),
};

export default function SuppliersPage() {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [sortKey, setSortKey] = useState("rejection_rate");
  const [selectedSupplierId, setSelectedSupplierId] = useState(null);

  useEffect(() => {
    getSupplierScorecard()
      .then(setRows)
      .catch((err) => setError(err.message || "Failed to load supplier scorecard"))
      .finally(() => setLoading(false));
  }, []);

  if (selectedSupplierId) {
    return <SupplierDetailView supplierId={selectedSupplierId} onBack={() => setSelectedSupplierId(null)} />;
  }

  if (loading) return <LoadingState label="Loading supplier scorecard..." />;
  if (error) return <ErrorState>{error}</ErrorState>;

  return (
    <div>
      <h2>Suppliers</h2>
      {rows.length === 0 ? (
        <EmptyState>No supplier activity yet.</EmptyState>
      ) : (
        <>
          <label style={{ display: "block", marginBottom: 12 }}>
            Sort by:{" "}
            <select value={sortKey} onChange={(e) => setSortKey(e.target.value)}>
              <option value="rejection_rate">Rejection rate (worst first)</option>
              <option value="scan_volume">Scan volume</option>
              <option value="avg_shelf_life">Avg shelf-life at receipt</option>
              <option value="supplier_name">Name</option>
            </select>
          </label>

          <div style={{ overflowX: "auto" }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>Supplier</th>
                  <th>Scans</th>
                  <th>Rejection %</th>
                  <th>Avg Shelf-life at Receipt</th>
                  <th>Top Reason</th>
                </tr>
              </thead>
              <tbody>
                {[...rows].sort(SORT_OPTIONS[sortKey]).map((r) => (
                  <tr key={r.supplier_id} onClick={() => setSelectedSupplierId(r.supplier_id)} style={{ cursor: "pointer" }}>
                    <td>
                      {r.supplier_name} ({r.supplier_code})
                    </td>
                    <td>{r.scan_volume}</td>
                    <td>
                      {r.rejection_rate != null ? (
                        <span className={`badge badge--${rejectionTone(r.rejection_rate)}`}>
                          {Math.round(r.rejection_rate * 100)}%
                        </span>
                      ) : (
                        "no data"
                      )}
                    </td>
                    <td>
                      {r.avg_remaining_pct_at_receipt != null
                        ? `${Math.round(r.avg_remaining_pct_at_receipt * 100)}%`
                        : "-"}
                    </td>
                    <td>{r.top_rejection_reasons[0]?.code ?? "-"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
