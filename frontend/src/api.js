const BASE_URL = import.meta.env.VITE_API_BASE_URL || "/api";

let authToken = localStorage.getItem("authToken") || null;
let onUnauthorized = () => {};

export function setAuthToken(token) {
  authToken = token;
  if (token) {
    localStorage.setItem("authToken", token);
  } else {
    localStorage.removeItem("authToken");
  }
}

export function getAuthToken() {
  return authToken;
}

export function setUnauthorizedHandler(fn) {
  onUnauthorized = fn;
}

async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (authToken) headers.Authorization = `Bearer ${authToken}`;
  const res = await fetch(`${BASE_URL}${path}`, { ...options, headers });
  if (res.status === 401) {
    onUnauthorized();
  }
  return res;
}

export async function getHealth() {
  const res = await apiFetch("/health");
  if (!res.ok) throw new Error(`health check failed: ${res.status}`);
  return res.json();
}

export async function login(username, password) {
  const res = await apiFetch("/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  if (!res.ok) throw new Error(res.status === 401 ? "Invalid username or password" : `login failed: ${res.status}`);
  return res.json();
}

export async function getMe() {
  const res = await apiFetch("/me");
  if (!res.ok) throw new Error(`get me failed: ${res.status}`);
  return res.json();
}

export async function listScans(status) {
  const path = status ? `/scans?status=${encodeURIComponent(status)}` : "/scans";
  const res = await apiFetch(path);
  if (!res.ok) throw new Error(`list scans failed: ${res.status}`);
  return res.json();
}

export async function getScan(id) {
  const res = await apiFetch(`/scans/${id}`);
  if (!res.ok) throw new Error(`get scan failed: ${res.status}`);
  return res.json();
}

export async function reviewScan(id, payload) {
  const res = await apiFetch(`/scans/${id}/review`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`review scan failed: ${res.status}`);
  return res.json();
}

export async function getWorklist() {
  const res = await apiFetch("/worklist");
  if (!res.ok) throw new Error(`get worklist failed: ${res.status}`);
  return res.json();
}

export async function listPOs(status) {
  const path = status ? `/pos?status=${encodeURIComponent(status)}` : "/pos";
  const res = await apiFetch(path);
  if (!res.ok) throw new Error(`list POs failed: ${res.status}`);
  return res.json();
}

export async function uploadPO(file, fields = {}) {
  const form = new FormData();
  form.append("file", file);
  if (fields.po_number) form.append("po_number", fields.po_number);
  if (fields.supplier_name) form.append("supplier_name", fields.supplier_name);
  if (fields.expected_delivery_date) form.append("expected_delivery_date", fields.expected_delivery_date);
  const res = await apiFetch("/pos/upload", { method: "POST", body: form });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `upload failed: ${res.status}`);
  }
  return res.json();
}

export async function confirmPO(id) {
  const res = await apiFetch(`/pos/${id}/confirm`, { method: "POST" });
  if (!res.ok) throw new Error(`confirm failed: ${res.status}`);
  return res.json();
}

export async function discardPO(id) {
  const res = await apiFetch(`/pos/${id}`, { method: "DELETE" });
  if (!res.ok) throw new Error(`discard failed: ${res.status}`);
  return res.json();
}

export async function createScan(file, poNumber, mode, entryFields) {
  const form = new FormData();
  form.append("image", file);
  if (poNumber) form.append("po_number", poNumber);
  if (mode) form.append("mode", mode);
  if (entryFields?.entry_method) form.append("entry_method", entryFields.entry_method);
  if (entryFields?.manual_expiry) form.append("manual_expiry", entryFields.manual_expiry);
  if (entryFields?.manual_mfg) form.append("manual_mfg", entryFields.manual_mfg);
  if (entryFields?.manual_batch) form.append("manual_batch", entryFields.manual_batch);
  if (entryFields?.manual_sku_text) form.append("manual_sku_text", entryFields.manual_sku_text);
  const res = await apiFetch("/scans", { method: "POST", body: form });
  if (!res.ok) throw new Error(`scan failed: ${res.status}`);
  return res.json();
}

export async function listEmailIngests() {
  const res = await apiFetch("/email-ingests");
  if (!res.ok) throw new Error(`list email ingests failed: ${res.status}`);
  return res.json();
}

// Manual inbox fetch. Works regardless of EMAIL_POLL_ENABLED (that flag only
// governs the background scheduler), and returns 200 with `error` set when the
// mailbox is unreachable - so a failed check is rendered, not thrown.
export async function pollInboxNow() {
  const res = await apiFetch("/email/poll-now", { method: "POST" });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `check inbox failed: ${res.status}`);
  }
  return res.json();
}

// Phase D2a: complaint provenance + quarantine. Supervisor-only endpoints.
export async function listComplaints() {
  const res = await apiFetch("/complaints");
  if (!res.ok) throw new Error(`list complaints failed: ${res.status}`);
  return res.json();
}

export async function getComplaintProvenance(complaintId) {
  const res = await apiFetch(`/complaints/${complaintId}/provenance`);
  if (!res.ok) throw new Error(`provenance failed: ${res.status}`);
  return res.json();
}

export async function quarantineComplaintBatch(complaintId) {
  const res = await apiFetch(`/complaints/${complaintId}/quarantine`, { method: "POST" });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `quarantine failed: ${res.status}`);
  }
  return res.json();
}

// Phase D2b: releasing held stock requires a written reason - the backend
// refuses a blank one with a 400, and the UI must not let it get that far.
export async function releaseBatchFromQuarantine(batchId, reason) {
  const res = await apiFetch(`/batches/${batchId}/unquarantine`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reason }),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `release failed: ${res.status}`);
  }
  return res.json();
}

export async function createComplaint(payload) {
  const res = await apiFetch("/complaints", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`create complaint failed: ${res.status}`);
  return res.json();
}

// Downloads are SUPERVISOR-auth-gated, so these fetch the PDF through the
// same authed apiFetch (Authorization header) and hand back a Blob - the
// caller opens/saves it, rather than the browser navigating to a protected
// URL directly (Phase 17).
export async function exportInspectionPack(dateFrom, dateTo) {
  const params = new URLSearchParams({ date_from: dateFrom, date_to: dateTo });
  const res = await apiFetch(`/reports/inspection-pack?${params.toString()}`);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `export failed: ${res.status}`);
  }
  return res.blob();
}

export async function getDashboardSummary() {
  const res = await apiFetch("/dashboard/summary");
  if (!res.ok) throw new Error(`dashboard summary failed: ${res.status}`);
  return res.json();
}

export async function getRecentActions(limit = 20, offset = 0) {
  const params = new URLSearchParams({ limit, offset });
  const res = await apiFetch(`/dashboard/recent-actions?${params.toString()}`);
  if (!res.ok) throw new Error(`recent actions failed: ${res.status}`);
  return res.json();
}

export async function getScanQuality(dateFrom, dateTo) {
  const params = new URLSearchParams();
  if (dateFrom) params.set("date_from", dateFrom);
  if (dateTo) params.set("date_to", dateTo);
  const query = params.toString();
  const res = await apiFetch(`/analytics/scan-quality${query ? `?${query}` : ""}`);
  if (!res.ok) throw new Error(`scan quality failed: ${res.status}`);
  return res.json();
}

export async function getSupplierScorecard() {
  const res = await apiFetch("/analytics/suppliers");
  if (!res.ok) throw new Error(`supplier scorecard failed: ${res.status}`);
  return res.json();
}

export async function getSupplierDetail(supplierId) {
  const res = await apiFetch(`/analytics/suppliers/${supplierId}`);
  if (!res.ok) throw new Error(`supplier detail failed: ${res.status}`);
  return res.json();
}

export async function getRangeSummary(dateFrom, dateTo) {
  const params = new URLSearchParams({ date_from: dateFrom, date_to: dateTo });
  const res = await apiFetch(`/reports/inspection-pack/summary?${params.toString()}`);
  if (!res.ok) throw new Error(`range summary failed: ${res.status}`);
  return res.json();
}

export async function listMemos() {
  const res = await apiFetch("/memos");
  if (!res.ok) throw new Error(`list memos failed: ${res.status}`);
  return res.json();
}

export async function getRejectionMemoBlob(scanId) {
  const res = await apiFetch(`/scans/${scanId}/rejection-memo.pdf`);
  if (!res.ok) throw new Error(`get rejection memo failed: ${res.status}`);
  return res.blob();
}

// Evidence photos are auth-gated (Phase 22) - no more raw <img src="/uploads/...">.
export async function getScanImageBlob(scanId) {
  const res = await apiFetch(`/scans/${scanId}/image`);
  if (!res.ok) throw new Error(`get scan image failed: ${res.status}`);
  return res.blob();
}

// Phase D1: FSSAI dispatch-eligibility gate. Any authenticated user may call
// it - a picker needs the answer as much as a supervisor does.
export async function checkDispatch(batchIds) {
  const res = await apiFetch("/dispatch/check", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ batch_ids: batchIds }),
  });
  if (!res.ok) throw new Error(`dispatch check failed: ${res.status}`);
  return res.json();
}

export async function getDispositions() {
  const res = await apiFetch("/dispositions");
  if (!res.ok) throw new Error(`get dispositions failed: ${res.status}`);
  return res.json();
}

export async function decideDisposition(id, decision, notes) {
  const res = await apiFetch(`/dispositions/${id}/decide`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ decision, notes: notes || null }),
  });
  if (!res.ok) throw new Error(`decide disposition failed: ${res.status}`);
  return res.json();
}

// Phase 25: the only place that fires a model call - only when a
// supervisor explicitly clicks "Ask", never automatically.
export async function askCompliance(question) {
  const res = await apiFetch("/compliance/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question }),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `ask failed: ${res.status}`);
  }
  return res.json();
}

export async function getAuditLog({ limit = 50, offset = 0, entityType, dateFrom, dateTo } = {}) {
  const params = new URLSearchParams({ limit, offset });
  if (entityType) params.set("entity_type", entityType);
  if (dateFrom) params.set("date_from", dateFrom);
  if (dateTo) params.set("date_to", dateTo);
  const res = await apiFetch(`/audit-log?${params.toString()}`);
  if (!res.ok) throw new Error(`get audit log failed: ${res.status}`);
  return res.json();
}
