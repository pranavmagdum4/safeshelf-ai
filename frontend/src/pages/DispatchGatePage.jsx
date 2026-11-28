import { useEffect, useState } from "react";
import { checkDispatch, getWorklist } from "../api.js";
import Button from "../components/Button.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";
import LoadingState from "../components/LoadingState.jsx";
import StatCard from "../components/StatCard.jsx";

// Blocked must be unmistakable, so it gets the full critical card treatment
// (red ground + border), not just a chip.
const DECISION_STYLE = {
  BLOCKED: { card: "card--critical", badge: "badge--critical", label: "BLOCKED" },
  REVIEW: { card: "card--warning", badge: "badge--warning", label: "NEEDS REVIEW" },
  ELIGIBLE: { card: "card--success", badge: "badge--success", label: "ELIGIBLE" },
};

// Problems first - a picker should never have to scroll past passing stock to
// find the case that cannot go out.
const DECISION_ORDER = { BLOCKED: 0, REVIEW: 1, ELIGIBLE: 2 };

function DispatchRow({ row }) {
  const style = DECISION_STYLE[row.decision] || DECISION_STYLE.REVIEW;
  const days = row.remaining_days;

  return (
    <div className={`card ${style.card}`}>
      <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
        <div>
          <span className={`badge ${style.badge}`}>{style.label}</span>{" "}
          <strong>{row.product_name ?? "Unknown product"}</strong>{" "}
          <span style={{ color: "var(--color-text-muted)" }}>&middot; {row.batch_code}</span>
        </div>
        <div style={{ textAlign: "right" }}>
          <div style={{ fontSize: "var(--font-size-lg)", fontWeight: 600 }}>
            {/* Named precisely: computed from printed_expiry, unlike the
                Worklist's effective-remaining-life figure. */}
            {days < 0 ? `${Math.abs(days)} days past printed expiry` : `${days} days to printed expiry`}
          </div>
          <div style={{ fontSize: "var(--font-size-xs)", color: "var(--color-text-muted)" }}>
            expires {row.printed_expiry}
            {row.remaining_pct != null && ` · ${(row.remaining_pct * 100).toFixed(1)}% of shelf life`}
          </div>
        </div>
      </div>

      {/* The reason string already names the real numbers - show it verbatim
          rather than re-deriving a second explanation in the UI. */}
      <p style={{ margin: "8px 0 0", fontSize: "var(--font-size-sm)" }}>{row.reason}</p>

      <p style={{ margin: "6px 0 0", fontSize: "var(--font-size-xs)", color: "var(--color-text-faint)" }}>
        {row.product_sku ?? "no SKU"} &middot; rule {row.rule_version}
      </p>
    </div>
  );
}

export default function DispatchGatePage() {
  const [rows, setRows] = useState([]);
  const [notFound, setNotFound] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  async function load() {
    setLoading(true);
    setError(null);
    try {
      // Reuses the existing worklist endpoint as the source of active
      // batches, rather than adding a second list endpoint for the same rows.
      const worklist = await getWorklist();
      const ids = [...worklist.pull_now, ...worklist.watch, ...worklist.ok].map((b) => b.batch_id);

      if (ids.length === 0) {
        setRows([]);
        setNotFound([]);
        return;
      }

      const result = await checkDispatch(ids);
      const sorted = [...result.results].sort(
        (a, b) =>
          (DECISION_ORDER[a.decision] ?? 9) - (DECISION_ORDER[b.decision] ?? 9) ||
          a.remaining_days - b.remaining_days
      );
      setRows(sorted);
      setNotFound(result.not_found ?? []);
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
  }, []);

  const counts = rows.reduce(
    (acc, r) => ({ ...acc, [r.decision]: (acc[r.decision] || 0) + 1 }),
    { BLOCKED: 0, REVIEW: 0, ELIGIBLE: 0 }
  );

  return (
    <div>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
        <h2 style={{ margin: 0 }}>Dispatch Gate</h2>
        <Button size="sm" onClick={load} disabled={loading}>
          {loading ? "Checking..." : "Re-check"}
        </Button>
      </div>
      <p style={{ color: "var(--color-text-muted)", fontSize: "var(--font-size-sm)", marginTop: 4 }}>
        FSSAI e-commerce rule: at least 30% of shelf life remaining, or at least 45 days before expiry.
      </p>

      <div className="stat-grid" style={{ display: "grid", gridTemplateColumns: "repeat(3, minmax(0, 1fr))", gap: 12, margin: "12px 0" }}>
        <StatCard label="Blocked" value={counts.BLOCKED} tone={counts.BLOCKED > 0 ? "critical" : undefined} />
        <StatCard label="Needs review" value={counts.REVIEW} tone={counts.REVIEW > 0 ? "warning" : undefined} />
        <StatCard label="Eligible" value={counts.ELIGIBLE} tone={counts.ELIGIBLE > 0 ? "success" : undefined} />
      </div>

      {error && <ErrorState>{error}</ErrorState>}
      {loading && <LoadingState label="Checking dispatch eligibility..." />}
      {!loading && !error && rows.length === 0 && <EmptyState>No active batches to check.</EmptyState>}

      {!loading && !error && rows.map((row) => <DispatchRow key={row.batch_id} row={row} />)}

      {notFound.length > 0 && (
        <p style={{ fontSize: "var(--font-size-xs)", color: "var(--color-text-muted)", marginTop: 8 }}>
          {notFound.length} batch id(s) could not be checked in this store.
        </p>
      )}
    </div>
  );
}
