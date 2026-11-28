import { useEffect, useState } from "react";
import { getScanQuality } from "../api.js";
import Button from "../components/Button.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";
import LoadingState from "../components/LoadingState.jsx";
import StatCard from "../components/StatCard.jsx";

function ConfidenceHistogram({ distribution }) {
  const maxCount = Math.max(1, ...distribution.map((b) => b.count));
  return (
    <div>
      {distribution.map((b) => (
        <div key={b.range_label} style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
          <span style={{ width: 64, fontSize: "var(--font-size-sm)", color: "var(--color-text-muted)", flexShrink: 0 }}>
            {b.range_label}
          </span>
          <div
            style={{
              flex: 1,
              background: "var(--color-surface-muted)",
              borderRadius: "var(--radius-sm)",
              height: 16,
              overflow: "hidden",
            }}
          >
            <div
              style={{ width: `${(b.count / maxCount) * 100}%`, background: "var(--color-primary)", height: "100%" }}
            />
          </div>
          <span style={{ width: 28, textAlign: "right", fontSize: "var(--font-size-sm)" }}>{b.count}</span>
        </div>
      ))}
    </div>
  );
}

function FailureReasonRow({ reason, maxCount }) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
      <span
        className={`badge ${reason.kind === "entry_method" ? "badge--warning" : "badge--critical"}`}
        style={{ flexShrink: 0, minWidth: 160 }}
      >
        {reason.label}
      </span>
      <div
        style={{
          flex: 1,
          background: "var(--color-surface-muted)",
          borderRadius: "var(--radius-sm)",
          height: 12,
          overflow: "hidden",
        }}
      >
        <div
          style={{ width: `${(reason.count / maxCount) * 100}%`, background: "var(--color-critical-border)", height: "100%" }}
        />
      </div>
      <span style={{ width: 28, textAlign: "right", fontSize: "var(--font-size-sm)" }}>{reason.count}</span>
    </div>
  );
}

export default function AnalyticsPage() {
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    getScanQuality(dateFrom || undefined, dateTo || undefined)
      .then((result) => {
        if (!cancelled) setData(result);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || "Failed to load scan quality analytics");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [dateFrom, dateTo]);

  return (
    <div>
      <h2>Scan Quality</h2>

      <div style={{ display: "flex", gap: 12, marginBottom: 16, flexWrap: "wrap", alignItems: "center" }}>
        <label>
          From: <input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
        </label>
        <label>
          To: <input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
        </label>
        {(dateFrom || dateTo) && (
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              setDateFrom("");
              setDateTo("");
            }}
          >
            Clear (all-time)
          </Button>
        )}
      </div>

      {loading && <LoadingState label="Loading scan quality..." />}
      {!loading && error && <ErrorState>{error}</ErrorState>}
      {!loading && !error && data && data.total_scans === 0 && <EmptyState>No scans in this range yet.</EmptyState>}
      {!loading && !error && data && data.total_scans > 0 && (
        <>
          <div className="stat-grid">
            <StatCard label="Total Scans" value={data.total_scans} />
            <StatCard label="Auto-approved" value={`${Math.round(data.auto_approved_pct * 100)}%`} tone="success" />
            <StatCard label="Human-reviewed" value={`${Math.round(data.human_reviewed_pct * 100)}%`} />
            <StatCard
              label="Pending review"
              value={`${Math.round(data.pending_pct * 100)}%`}
              tone={data.pending_pct > 0 ? "warning" : "success"}
            />
          </div>

          <h3>Extraction confidence distribution</h3>
          <ConfidenceHistogram distribution={data.confidence_distribution} />

          <h3 style={{ marginTop: 20 }}>Top failure reasons</h3>
          {data.top_failure_reasons.length === 0 ? (
            <EmptyState>No flags or fallback entries recorded.</EmptyState>
          ) : (
            <div>
              {data.top_failure_reasons.map((r) => (
                <FailureReasonRow key={`${r.kind}-${r.code}`} reason={r} maxCount={data.top_failure_reasons[0].count} />
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
