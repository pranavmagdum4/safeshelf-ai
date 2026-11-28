# CLAUDE.md — SafeShelf AI (public portfolio edition)

## What this is

SafeShelf AI is a receiving-gate assistant for dark stores and grocery warehouses. A worker photographs a case label at the dock. A vision model **extracts** expiry, batch, product and barcode. Deterministic code then **reconciles** those fields against the purchase order, the product master and today's date. Any discrepancy goes to a human Review Queue. Approved stock is tracked FEFO (first-expiry-first-out). Rejections produce a PDF memo. Every state change is written to an audit trail.

This repo is a public portfolio rework of a solo project originally pitched to Zepto. The current goal is to move model access to **Gemini (google-genai SDK, AI Studio for dev, Vertex AI option)** and present the project cleanly. The original docs live in `docs/original/` for reference only. They describe a Windows/Claude setup that no longer matches this repo exactly.

## Hard rules

1. **Never touch the SOURCE folder:** `/Users/pranav/Developer/SafeShelf AI - Zepto Submission/Safe Shelf AI`. It is read-only reference. No writes, no git commands, no running seeds or tests from inside it.
2. **Never commit `.env` or keys.** Config comes from env only. New vars go in `backend/.env.example` with dummy values. Never print API keys, `DATABASE_URL` passwords or `JWT_SECRET` in output or logs. Service-account JSON files never enter the repo.
3. **Mismatch logic stays deterministic in code. The model only extracts.** The model returns fields plus self-reported confidence and nothing else. Every flag, threshold, status, FEFO bucket, disposition and dispatch decision lives in plain Python (`reconciliation.py`, `prediction.py`, `disposition.py`, `dispatch.py`). Never ask a model whether something is a mismatch or safe.
4. **Degrade, never crash.** Any model, network, parse, truncation or safety-block failure returns a confidence-0.0 empty extraction with a diagnostic note (`vlm_call_failed`, `response_truncated_at_max_tokens`, `parse_failed`). That trips `LOW_CONFIDENCE`, so the item routes to a human. Never invent data.
5. **Human-in-the-loop.** The system recommends and a person decides. No auto-reject, no auto-repricing, no autonomous dispatch.
6. **One vendor seam.** Model and key selection lives in `app/llm_provider.py` (plus the extraction helpers it exposes). Feature modules never import a vendor SDK directly.
7. Thresholds are named settings in `app/config.py`, not magic numbers. Flag codes live only in the `FlagCode` enum in `reconciliation.py`.
8. Keep changes small and reviewable. Each change is a clean diff on top of the baseline commit. Commit only when asked.

## Layout

```
backend/            FastAPI + SQLModel (Python)
  app/main.py       app + router registration; /api/health
  app/vlm.py        label / pallet / GS1-barcode extraction (model call #1-3)
  app/po_ingest.py  PO/invoice/challan parsing: CSV locally, PDF via model (call #4)
  app/llm_provider.py  generate_text() for RAG + root-cause narration (call #5)
  app/reconciliation.py  pure reconcile(): 11 flag codes -> AUTO_APPROVED | NEEDS_REVIEW
  app/prediction.py      remaining-life + FEFO buckets (PULL_NOW/WATCH/OK)
  app/actions.py         the single audited action layer (approve/reject/escalate, ...)
  app/compliance.py + embeddings.py  RAG over 8 FSSAI chunks, local sentence-transformers
  app/gs1.py        pure GS1-128 parser (AI 01/17/10)
  routers/          thin HTTP layer; auth + store scoping, then calls actions/engines
  tests/            pytest (unit tests + TestClient against DATABASE_URL)
frontend/           React 18 + Vite (plain fetch via src/api.js, no router/state libs)
docs/original/      original Zepto-era docs (reference; contains internal-only material)
```

Request flow: `POST /api/scans` (photo + optional PO) → `vlm.extract_*` → `_match_product` / `_match_po_line` → `reconcile()` → `ScanEvent` (AUTO_APPROVED or NEEDS_REVIEW) → supervisor `POST /api/scans/{id}/review` → `actions.approve_scan / reject_scan / escalate_scan` → Batch + AuditEvent, or a rejection memo PDF.

**Contract the model must satisfy:** `vlm.VLMExtraction` (product_name, brand, batch_or_lot, manufacturing_date, expiry_or_use_by_date [ISO dates], net_quantity, barcode_digits, field_confidence{4 floats}, overall_confidence, notes, case_position) plus the raw response text. `po_ingest.StructuredExtraction` is the equivalent for documents. Downstream code depends only on these shapes, never on a vendor's response envelope.

## Run it (macOS / zsh)

Backend:
```sh
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
# until requirements are pinned: sqlmodel>=0.0.45 rejects the naive datetimes the models use
.venv/bin/pip install "sqlmodel==0.0.44"
cp .env.example .env        # fill in DATABASE_URL, JWT_SECRET, model keys
.venv/bin/python -m app.seed   # demo stores/users/products/POs
.venv/bin/uvicorn app.main:app --reload --port 8000
```
Demo logins after seeding: `super1` / `demo1234` (supervisor) and `worker1` / `demo1234` (worker).

DB: PostgreSQL is the intended target. For a quick local smoke test, `DATABASE_URL=sqlite:///./local_smoke.db` works (create_all, no migrations). **Tests write to whatever `DATABASE_URL` points at.** Never point them at a database you care about.

Tests: `cd backend && .venv/bin/python -m pytest -q`

Frontend:
```sh
cd frontend
npm install
npm run dev      # http://localhost:5173, proxies /api -> localhost:8000
npm run build
```

Restart uvicorn before manually verifying a backend change, because stale processes give false results. Don't start two instances against one SQLite file: they race on `create_all`.

## Known state / gotchas

- `requirements.txt` is unpinned. Current SQLModel (0.0.45+) breaks seeding and inserts. Pin it.
- Developed on Python 3.12. Also verified working on 3.14 with the sqlmodel pin.
- `datetime.utcnow()` is used throughout and is deprecated (warnings only).
- `seed_demo.py` / `seed_demo_scenario.py` reference specific photos in `backend/uploads/`. That folder exists locally only and is gitignored.
- The embeddings model (~80 MB) downloads on the first compliance question. It has no fallback.
- No Dockerfile, CI or deploy config yet.
