import { getRejectionMemoBlob } from "./api.js";

// Triggers a browser "save file" for an already-fetched Blob (Phase 17).
// Used instead of pointing the browser at a URL directly, since the PDF
// endpoints require an Authorization header the browser won't send on its own.
export function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

// Shared by the Reports memos list and the post-reject affordance in
// ReviewPage, so both download a rejection memo the same way.
export async function downloadMemoForScan(scanId) {
  const blob = await getRejectionMemoBlob(scanId);
  downloadBlob(blob, `rejection-memo-scan-${scanId}.pdf`);
}
