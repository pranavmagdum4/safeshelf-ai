# SafeShelf AI (Demo)

**A receiving-gate assistant for quick-commerce dark stores: Gemini reads expiry and batch from a case photo, deterministic code checks it against the purchase order, and anything doubtful goes to a person.**

Solo project, originally built as a product submission to Zepto; rebuilt on Gemini. This is not affiliated with, endorsed by, or piloted at any company.

## The problem

A dark store receives dozens of supplier cases per delivery, and the dock worker has minutes to check them. Today that check is manual: read the printed expiry and batch, compare them with the PO, judge whether enough shelf life is left, and type it all in. It is slow and inconsistent, and it is where expired or short-dated stock enters the network.

The rule that matters is FSSAI's e-commerce delivery requirement: food must reach the customer with **at least 30% of its shelf life left, or at least 45 days before expiry**. Stock accepted too close to that line cannot legally be sold online. A miss means one of three things: write-offs, short-dated product reaching customers (refunds, complaints, regulatory exposure), or a batch nobody can trace when a complaint arrives.

## How it works

1. **Capture.** The worker photographs the case label (or a pallet of cases, or a GS1-128 barcode) and picks the PO.
2. **Extract (Gemini).** `gemini-3.8-flash` returns structured fields (product, batch, mfg and expiry dates, barcode) plus its own per-field confidence. It is constrained by a Pydantic response schema. Fields below 0.80 confidence are blanked and marked *unverified*.
3. **Reconcile (plain Python).** `reconcile()` checks the fields against the PO, the product master and today's date. It can raise 11 flags: expired on arrival, insufficient shelf life, expiry vs PO mismatch, SKU mismatch, low confidence, unreadable expiry, and others. No flags means auto-approve; any flag means human review.
4. **Review.** A supervisor sees the photo, the flags, and the extracted vs expected values, then approves, rejects (which generates a rejection-memo PDF) or escalates.
5. **Track.** Approved stock becomes a batch on a FEFO (first-expiry-first-out) worklist, with pull/markdown/transfer recommendations and a dispatch gate. Every state change is written to an audit trail.

```mermaid
flowchart LR
    A[Case photo / PO PDF] --> B["llm_provider.py<br/>Gemini · JSON schema<br/>30 s deadline · retry 429/503"]
    B --> C["vlm.py<br/>validate + field guard<br/>(confidence < 0.80 → blank)"]
    C --> D["reconcile()<br/>11 deterministic flags"]
    D -->|no flags| E[Auto-approved<br/>+ audit event]
    D -->|any flag| F[Review queue<br/>supervisor decides]
    F -->|approve| G[Batch → FEFO worklist<br/>dispositions · dispatch gate]
    F -->|reject| H[Rejection memo PDF]
    E & F & G & H --> I[(Audit trail)]
```

There is a step-by-step sequence diagram of one scan, including the retry and review paths, in [docs/architecture.md](docs/architecture.md).

## Design decisions

| Decision | Alternatives considered | Why |
|---|---|---|
| **The model extracts; code decides.** Gemini returns fields + confidence only. Every flag, threshold and status is plain Python. | Ask the model "is this acceptable?"; let an agent approve stock | Compliance decisions have to be explainable, testable and stable across model versions. The 11 flags have unit tests; a prompt does not. |
| **Structured output with Pydantic schemas.** JSON mode with a `response_schema`, re-validated in code. | Free-text JSON parsing; regex over prose | The contract is typed. A malformed date fails validation and goes to review instead of becoming a wrong date. |
| **Any flag routes to a human; never auto-reject.** | Auto-reject on critical flags | A wrong rejection costs a supplier relationship. The system recommends and a person decides. |
| **One provider seam.** Only `llm_provider.py` imports a vendor SDK. | SDK calls inside each feature | The move from Claude to Gemini touched the provider, the schemas and config. Reconciliation, FEFO, the review flow and the UI were unchanged. `LLM_PROVIDER=anthropic` still works. |
| **Low-confidence fields are blanked, not pre-filled.** | Pre-fill and let the reviewer correct | In live testing, a blurred label produced a plausible but wrong year and batch at about 0.7 confidence. A pre-filled guess gets rubber-stamped; a blank field gets read from the physical label. |
| **AI Studio for development, Vertex AI for production.** | One or the other | AI Studio is an API key and zero setup. Vertex AI adds IAM, VPC-SC, regional data residency and quota management. Switching is configuration only (`GOOGLE_GENAI_USE_VERTEXAI=true` + ADC). |

## Results: 9-case live smoke test (2026-11-28)

This is a **smoke test, not an evaluation**: 9 inputs, run once. The inputs were:

- 3 test images rendered or modified for this run: two labels carrying today's PO-line dates, and one deliberately blurred label
- 3 pre-existing synthetic seed images: a label, the pallet grid and the GS1 barcode
- 2 real phone photos of the same carton
- 1 generated PO PDF

The full method, pre-registered expectations and raw numbers are in [docs/results/gemini-smoke-2026-11-28.md](docs/results/gemini-smoke-2026-11-28.md).

| # | Input | Expected | Actual | Conf. | Latency |
|---|---|---|---|---|---|
| 1 | Milk label (rendered), PO-1001 | Auto-approve | ✅ Auto-approved | 1.00 | † |
| 2 | Bread label (rendered), PO-1002 | Auto-approve | ✅ Auto-approved | 1.00 | † |
| 3 | Real carton photo, PO-1004 | Expiry mismatch + short shelf life | ✅ Both flags | 0.90 | 6.5 s |
| 4 | Juice label (seed), PO-1003 | Expired + mismatch | ✅ Expired, short shelf life, mismatch | 0.99 | 7.8 s |
| 5 | Blurred label (modified), PO-1001 | Low confidence → review | ✅ Review, but wrong values pre-filled → fixed by the field guard; live re-run **pending** | 0.70 | 17.7 s |
| 6 | Pallet, 4 cases incl. one blank | 4 cases, blank one flagged | ✅ 4 cases, blank kept at 0.00 | 0.99 / 0.00 | 11.2 s |
| 7 | GS1 barcode (seed) | Exact GTIN / expiry / batch | ✅ Exact, deterministic parser | 0.95 | 15.8 s |
| 8 | Real carton, photo of a screen | Same as #3 | ✅ Both flags | 0.95 | 8.9 s |
| P | PO PDF, 4 lines | All lines, no invented batch or expiry | ✅ 4/4 exact | 0.98 | 6.3 s |

- **Routing:** 9/9 matched the expected routing and flags.
- **Latency:** median 8.9 s, mean 10.6 s, excluding runs 1–2 (†), which queued during API overload (84–113 s).
- **Cost:** about **$2.57 per 1,000 single-label scans**. That is roughly 1,360 input and 414 output tokens per scan, at $0.75 / $3.75 per 1M tokens on the [Gemini 3.8 Flash paid tier, as listed on 2026-11-28](https://ai.google.dev/gemini-api/docs/pricing). The listed prices double on 2027-01-01, to about $5.15 per 1,000.
- **Field-guard re-run:** the live before/after for cases 5 and 3 after the field-guard fix is **pending re-run**, because the free-tier quota was exhausted on 2026-11-28. The fix is covered by unit tests that replay run 5 exactly.

## Known limitations and next steps

- **Latency.** 6–18 s per label is too slow for a dock. Next: try `gemini-3.5-flash-lite` (minimal thinking) on the same set, and consider batch extraction per pallet.
- **Calibration is unproven.** Nine images can't validate the 0.85 / 0.80 thresholds. Next: a labelled set of a few hundred real dock photos, measuring the auto-approve false-accept rate and the review rate per threshold.
- **AUTO_APPROVED scans never create a `Batch`.** Only a supervisor's approval does, so auto-approved stock doesn't reach the FEFO worklist yet.
- **`SKU_MISMATCH` can't fire from the scan endpoint.** The PO line is looked up by the matched product, so the two always agree.
- **Stale seed data.** The seed label images carry fixed 2026 dates and have expired, so the demo needs freshly dated labels to show an auto-approval.
- **API resilience.** On 2026-11-28 the API returned 503/504 and a quota 429, and one call hung for 36 minutes. Calls now have retries and a hard 30 s deadline that fails safely to review. Production would use Vertex AI with provisioned quota.

## Run locally

Requires Python 3.12+ and Node 18+. SQLite needs no database server.

```sh
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env
#   set DATABASE_URL=sqlite:///./local.db, JWT_SECRET=<any string>, GEMINI_API_KEY=<AI Studio key>
.venv/bin/python -m app.seed && .venv/bin/python -m app.seed_demo
.venv/bin/uvicorn app.main:app --port 8000

cd ../frontend && npm install && npm run dev     # http://localhost:5173
```

- **Logins:** `super1` / `demo1234` (supervisor) and `worker1` / `demo1234` (worker).
- **Tests:** `cd backend && .venv/bin/python -m pytest -q` (280 tests, no network calls; they write to whatever `DATABASE_URL` points at).
- **One live extraction:** `.venv/bin/python scripts/smoke_gemini.py <photo> --po PO-1001`.
- **Vertex AI:** set `GOOGLE_GENAI_USE_VERTEXAI=true`, `GOOGLE_CLOUD_PROJECT` and `GOOGLE_CLOUD_LOCATION`, and run `gcloud auth application-default login`.

## Tech stack

| Layer | Stack |
|---|---|
| Model | Gemini 3.8 Flash via `google-genai` (AI Studio or Vertex AI); Claude kept as an alternate provider |
| Backend | Python, FastAPI, SQLModel/Pydantic, PostgreSQL (SQLite for local), ReportLab (PDF memos and inspection packs) |
| Compliance Q&A | RAG over FSSAI excerpts with local `sentence-transformers` embeddings |
| Frontend | React 18 + Vite |
| Tests | pytest, 280 tests; model calls mocked |

## Screenshots

**Review queue.** Every flagged scan, with the deterministic reason for each flag.

![Review queue with three flagged scans](docs/screenshots/02-review-queue.png)

**Review detail: low-confidence fields blanked, not pre-filled.** The blurred-label case from the smoke test. Expiry, mfg date and batch are shown as *unverified*, and Approve stays disabled until the supervisor types them from the physical label. *Gemini's recorded response from the 28 Nov run, replayed through the real pipeline.*

![Review detail of scan #42 with unverified badges and Approve disabled](docs/screenshots/03-review-unverified.png)

_Scan (auto-approved) and FEFO worklist screenshots to follow._

## Demo video

_Link to be added._
