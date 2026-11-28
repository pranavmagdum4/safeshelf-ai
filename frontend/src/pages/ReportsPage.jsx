import { useEffect, useState } from "react";
import { exportInspectionPack, getRangeSummary, listMemos } from "../api.js";
import { downloadBlob, downloadMemoForScan } from "../download.js";
import Button from "../components/Button.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";
import LoadingState from "../components/LoadingState.jsx";

function isoDaysAgo(days) {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toISOString().slice(0, 10);
}

export default function ReportsPage() {
  const [dateFrom, setDateFrom] = useState(isoDaysAgo(7));
  const [dateTo, setDateTo] = useState(isoDaysAgo(0));
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState(null);

  const [rangeSummary, setRangeSummary] = useState(null);
  const [rangeSummaryLoading, setRangeSummaryLoading] = useState(false);

  const [memos, setMemos] = useState([]);
  const [memosLoading, setMemosLoading] = useState(true);
  const [memosError, setMemosError] = useState(null);
  const [downloadingId, setDownloadingId] = useState(null);
  const [rowError, setRowError] = useState(null);

  useEffect(() => {
    loadMemos();
  }, []);

  // Cheap preview of what the selected range contains, before exporting -
  // reuses the same summary Phase 14's inspection pack already computes.
  useEffect(() => {
    if (!dateFrom || !dateTo || dateFrom > dateTo) {
      setRangeSummary(null);
      return;
    }
    let cancelled = false;
    setRangeSummaryLoading(true);
    getRangeSummary(dateFrom, dateTo)
      .then((data) => {
        if (!cancelled) setRangeSummary(data);
      })
      .catch(() => {
        if (!cancelled) setRangeSummary(null);
      })
      .finally(() => {
        if (!cancelled) setRangeSummaryLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [dateFrom, dateTo]);

  async function loadMemos() {
    setMemosLoading(true);
    setMemosError(null);
    try {
      setMemos(await listMemos());
    } catch (err) {
      setMemosError(err.message || "Failed to load memos");
    } finally {
      setMemosLoading(false);
    }
  }

  async function handleExport() {
    setExporting(true);
    setExportError(null);
    try {
      const blob = await exportInspectionPack(dateFrom, dateTo);
      downloadBlob(blob, `fssai-inspection-pack_${dateFrom}_${dateTo}.pdf`);
    } catch (err) {
      setExportError(err.message || "Export failed");
    } finally {
      setExporting(false);
    }
  }

  async function handleDownloadMemo(id) {
    setDownloadingId(id);
    setRowError(null);
    try {
      await downloadMemoForScan(id);
    } catch (err) {
      setRowError(err.message || "Download failed");
    } finally {
      setDownloadingId(null);
    }
  }

  return (
    <div>
      <h2>Reports</h2>

      <div className="card">
        <strong style={{ display: "block", marginBottom: 8 }}>FSSAI Inspection Pack</strong>
        <label style={{ display: "block", marginBottom: 6 }}>
          From:{" "}
          <input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
        </label>
        <label style={{ display: "block", marginBottom: 6 }}>
          To:{" "}
          <input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
        </label>
        {rangeSummaryLoading && (
          <p style={{ fontSize: "var(--font-size-sm)", color: "var(--color-text-muted)" }}>Checking range...</p>
        )}
        {!rangeSummaryLoading && rangeSummary && (
          <p style={{ fontSize: "var(--font-size-sm)", color: "var(--color-text-muted)" }}>
            This range contains <strong>{rangeSummary.total_scans}</strong> scan
            {rangeSummary.total_scans === 1 ? "" : "s"} and{" "}
            <strong>{Object.values(rangeSummary.flag_counts).reduce((a, b) => a + b, 0)}</strong> compliance flag
            {Object.values(rangeSummary.flag_counts).reduce((a, b) => a + b, 0) === 1 ? "" : "s"}.
          </p>
        )}
        <Button variant="primary" onClick={handleExport} disabled={exporting || !dateFrom || !dateTo}>
          {exporting ? "Exporting..." : "Export FSSAI Inspection Pack"}
        </Button>
        {exportError && <p style={{ color: "var(--color-critical-border)" }}>{exportError}</p>}
      </div>

      <h3>Rejection memos</h3>
      {memosLoading && <LoadingState label="Loading memos..." />}
      {!memosLoading && memosError && <ErrorState>{memosError}</ErrorState>}
      {!memosLoading && !memosError && memos.length === 0 && <EmptyState>No rejection memos yet.</EmptyState>}
      {!memosLoading && !memosError && memos.length > 0 && (
        <>
          {rowError && <p style={{ color: "var(--color-critical-border)" }}>{rowError}</p>}
          <table className="data-table">
            <thead>
              <tr>
                <th>Date</th>
                <th>Supplier</th>
                <th>Product</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {memos.map((memo) => (
                <tr key={memo.id}>
                  <td>{memo.date}</td>
                  <td>{memo.supplier ?? "-"}</td>
                  <td>{memo.product ?? "-"}</td>
                  <td>
                    <Button size="sm" onClick={() => handleDownloadMemo(memo.id)} disabled={downloadingId === memo.id}>
                      {downloadingId === memo.id ? "Downloading..." : "Download"}
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}
