# Gemini live smoke test — 2026-11-28

A live check of the Gemini migration. Real label photos and one purchase-order PDF were sent through the production extraction code (`app.vlm`, `app.po_ingest`). The results then went through the same product/PO matching and `reconcile()` that `POST /api/scans` uses.

- **Model:** `gemini-3.8-flash` via the AI Studio API (google-genai 3.6.1), `thinking_level=low`, temperature 0, JSON mode with a Pydantic response schema
- **Review threshold:** `VLM_CONFIDENCE_THRESHOLD = 0.85` (unchanged)
- **Database:** local SQLite seeded with `app.seed` + `app.seed_demo` (PO-1001…PO-1004)
- **Tool:** `backend/scripts/smoke_gemini.py <file> --po <PO> [--mode label|multi|barcode]`

## Result

**9/9 matched the expected routing and flags.** All 8 photos (7 required plus 1 bonus) and the PDF matched. There is one caveat: run 5 routed correctly, but its extracted values were wrong (see Findings).

| # | File | PO | Expected (written before the run) | Actual status | Flags | Conf. | Expiry / batch / product extracted | Latency ms | Tokens in / out / thinking |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `smoke_fresh_milk_label.png` ¹ | PO-1001 | AUTO_APPROVED | AUTO_APPROVED | – | 1.00 | 2026-11-30 / AMLK261126 / Taaza Toned Milk | 113,328 ² | 1348 / 165 / 155 |
| 2 | `smoke_fresh_bread_label.png` ¹ | PO-1002 | AUTO_APPROVED | AUTO_APPROVED | – | 1.00 | 2026-11-30 / BRD261124 / Whole Wheat Bread | 84,494 ² | 1348 / 164 / 183 |
| 3 | Amulya carton, printed sticker (phone photo) | PO-1004 | NEEDS_REVIEW: EXPIRY_MISMATCH + INSUFFICIENT_SHELF_LIFE | NEEDS_REVIEW | INSUFFICIENT_SHELF_LIFE, EXPIRY_MISMATCH | 0.90 | 2027-03-17 / BDF0761 / AMULYA DAIRY WHITE POU (EAN 8901262090315) | 6,450 | 1348 / 218 / – |
| 4 | `real_juice_label.png` (seed) | PO-1003 | NEEDS_REVIEW: EXPIRY_MISMATCH + EXPIRED_ON_ARRIVAL + INSUFFICIENT_SHELF_LIFE | NEEDS_REVIEW | EXPIRED_ON_ARRIVAL, INSUFFICIENT_SHELF_LIFE, EXPIRY_MISMATCH | 0.99 | 2026-10-15 / RJC260418 / Real Mixed Fruit Juice 1L | 7,849 | 1324 / 150 / – |
| 5 | `smoke_blurred_dahi_label.png` ¹ | PO-1001 | NEEDS_REVIEW: LOW_CONFIDENCE | NEEDS_REVIEW | LOW_CONFIDENCE, EXPIRED_ON_ARRIVAL, INSUFFICIENT_SHELF_LIFE, EXPIRY_MISMATCH | 0.70 | **2024-07-09 / ADH240624** / Masti Dahi — wrong (truth: 2026-07-09 / ADHI260624) | 17,655 | 1324 / 154 / 235 |
| 6 | `pallet_photo.jpg` (seed, 4 cases) | PO-1001 | 4 cases kept; blank case LOW_CONFIDENCE + UNREADABLE_EXPIRY; all NEEDS_REVIEW | NEEDS_REVIEW ×4 | milk: EXPIRED_ON_ARRIVAL, INSUFFICIENT_SHELF_LIFE, EXPIRY_MISMATCH · bread, juice: NO_PO_MATCH, EXPIRED_ON_ARRIVAL, INSUFFICIENT_SHELF_LIFE · blank: LOW_CONFIDENCE, UNREADABLE_EXPIRY, NO_PO_MATCH | 0.99 / 0.99 / 0.00 / 0.99 | All 3 readable cases exact; blank case kept with nulls | 11,191 | 1482 / 819 / 336 |
| 7 | `gs1_barcode_photo.jpg` (seed) | PO-1003 | GTIN/batch/expiry exact at 0.95; NO_PO_MATCH only | NEEDS_REVIEW | NO_PO_MATCH | 0.95 ³ | 2026-12-31 / ABC123 / GTIN 00614141007349 | 15,832 | 1375 / 52 / 134 |
| 8 | Amulya carton, photo of a screen (moiré), bonus | PO-1004 | Same as #3 (previous model read it at 0.75) | NEEDS_REVIEW | INSUFFICIENT_SHELF_LIFE, EXPIRY_MISMATCH | 0.95 | 2027-03-17 / BDF0761 / AMULYA DAIRY WHITE POU | 8,935 | 1332 / 209 / 340 |
| P | `demo_po_4021_amul.pdf` | – | PO-4021, Amul Distribution, 2026-10-01, 4 lines (qty 240/120/36/48, cost 24.5/18/420/255), no batch/expiry | parsed (DRAFT) | – | 0.98 | 4/4 lines exact, 0 skipped, no invented batch/expiry | 6,266 | 893 / 449 / 281 |

¹ **Rendered for this test.** Every seed photo's printed expiry (June to October 2026) is now in the past, so none of them could auto-approve. The two "should approve" labels were rendered in the same plain style as the seed labels, using the seeded PO lines' own batch and dates. The blurred label is the seed dahi label with a Gaussian blur (radius 7): the layout is visible but the digits are illegible. All three live in `backend/uploads/smoke/` (gitignored).
² **Capacity, not model speed.** The API returned `503 UNAVAILABLE` ("high demand") during runs 1, 8 and P, and they were retried with backoff. Runs 1 and 2 also queued server-side. All other calls took 6–18 s.
³ The GS1 confidence is the fixed 0.95 that the deterministic parser assigns once AI (17) parses, not the model's own number. The per-field confidences are 0.0 on this path; that pre-dates the migration.

## Findings

### Is confidence calibrated against the 0.85 threshold?

In this small sample, broadly yes. It neither routes everything to review nor auto-approves anything it shouldn't. The scores fall into clear bands:

| Input | Overall confidence |
|---|---|
| Clean printed labels | 0.99–1.00 |
| Real carton photos | 0.90–0.95 |
| Heavily blurred label | 0.70 |
| Blank label | 0.00 |

The threshold separates those bands correctly. Nothing was auto-approved that shouldn't have been. All five deliberately bad cases were caught by the deterministic date rules. The blurred label and the blank pallet case also tripped LOW_CONFIDENCE. That is the design: the model's confidence is only one gate.

Two caveats:

1. **Wrong values at 0.65–0.75 field confidence on an illegible label (run 5).** Gemini did not answer "unreadable". It produced a plausible-looking but wrong year (2024 instead of 2026) and batch. LOW_CONFIDENCE still routed it to a human. But the reviewer sees those wrong values pre-filled, and UNREADABLE_EXPIRY didn't fire because a date came back. The safety net held, but the model is not abstaining the way the prompt asks it to.
2. **Real photos sit close to the line.** Gemini rated the moiré screen photo 0.95, where the previous model gave 0.75. The cleaner phone photo got 0.90. Both read correctly, but that is only 0.05–0.10 of headroom. A slightly worse real photo could land on either side of 0.85.

Nine images can't establish calibration. It needs a labelled set of real dock photos.

### Fix now vs. known limitation

**Fixed after this run** (see "Fixes applied" below):

- **Timeout and retries.** A slow call could block a scan for up to about 2 minutes (runs 1–2), and 3 of the 12 attempts hit 503.
- **Wrong values pre-filled on illegible labels** (run 5).

**Known limitations, not for tonight:**

- **Latency of 6–18 s per label even at `thinking_level=low`.** `low` is the lowest level `gemini-3.8-flash` accepts.
- **SKU_MISMATCH can't fire from `POST /api/scans`.** `_match_po_line` selects the PO line by the matched product, so the two always agree. This pre-dates the migration.
- **The GS1 path reports per-field confidence as 0.0.** This pre-dates the migration.
- **The seed photos' printed dates have gone stale**, so the demo scenario no longer contains a label that auto-approves.
- **AUTO_APPROVED scans never create a `Batch`.** Only a supervisor's approval (`actions.approve_scan`) creates one, so auto-approved stock never reaches the FEFO worklist. This pre-dates the migration.

## Fixes applied

### 1. Timeout, retries and a hard wall-clock deadline

Commits `661ff1f` and `e9fff65`.

- **Retries:** each Gemini call gets a 30 s HTTP timeout and up to 3 retries on 429/503, with exponential backoff and jitter (about 1–2 s, 2–4 s, 4–8 s). The SDK's own retries are switched off, so this is the only retry policy.
- **Deadline:** each attempt also runs under a hard 30 s wall-clock deadline.
- **Failure:** once retries are exhausted or the deadline passes, the call fails safely (`vlm_call_failed` → LOW_CONFIDENCE → human review).

Three things during the attempted re-run on the evening of 2026-11-28 led to the deadline:

- **504s:** case 3 got `504 DEADLINE_EXCEEDED` on all 5 attempts over about 13 minutes. The 30 s timeout is sent to the server as its deadline, so the server gave up at about 29 s each time. The same image took 6 s earlier in the evening.
- **Quota:** case 5 got `429 RESOURCE_EXHAUSTED` ("exceeded your current quota"). That is the free-tier daily quota, not a short rate limit, so retrying cannot help until it resets.
- **36-minute hang:** one call hung for 36 minutes despite the 30 s HTTP timeout. A stack sample showed it blocked in a TCP connect, with an IPv6 socket to Google's API stuck in `SYN_SENT`. Against an address that never answers, the SDK's timeout fired at exactly the configured value, so the hang came from something the HTTP timeout doesn't cover. Hence the deadline, which doesn't depend on the SDK's network layer. Tests simulate a call that never returns on the label, PDF and text-generation paths.

### 2. Field-confidence guard

**Problem (run 5).** On a heavily blurred label, Gemini didn't return null. It returned a plausible but wrong expiry (2024-07-09; truth 2026-07-09) and batch (ADH240624; truth ADHI260624), at 0.65–0.75 field confidence. LOW_CONFIDENCE still routed the scan to a human, but the review screen pre-filled those wrong values. A busy supervisor could have confirmed them.

**Fix.**

- **Prompt.** The label and pallet prompts now say: if a field is not clearly legible, return null; never infer or guess a year, date or batch.
- **Deterministic guard in code.** `vlm.apply_field_confidence_guard` checks expiry, mfg date, batch and product name. Any of them whose field confidence is below `FIELD_CONFIDENCE_MIN = 0.80` is stored as null and listed in `unverified_fields`. The model's original value is kept only in the raw model response (`ScanEvent.vlm_raw`), for audit. The GS1 path is exempt, because its values come from the deterministic barcode parser.
- **Review routing.** `reconcile()` raises LOW_CONFIDENCE whenever any field is unverified, even if overall confidence clears 0.85. A scan with one shaky field can never auto-approve. A blanked expiry also trips UNREADABLE_EXPIRY.
- **Review screen and approval.** The review screen shows unverified fields as empty with an "unverified" badge. Approve stays disabled until the supervisor types the expiry and batch from the physical label. The API enforces the same rule: approval returns 400 if an unverified expiry or batch isn't typed.

**Tests.** `backend/tests/test_field_confidence_guard.py`, 12 tests:

- **Run-5 replica:** `test_guard_run5_replica_blanks_wrong_values` feeds the exact run-5 confidences (0.75 / 0.75 / 0.65 / 0.80). It asserts that expiry, mfg and batch are blanked and marked unverified, and that the 0.80 product name is kept (the threshold is inclusive).
- **Raw value kept for audit:** `test_extract_label_applies_guard_and_raw_keeps_model_value` runs the same response through the real extraction path with a mocked client. The wrong values are gone from the extraction and remain only in the raw text.
- **End to end:** an API test creates the scan and checks that the stored fields are null. It then tries to approve without typing the fields (400) and with them typed (200).

**Live before/after: pending re-run (API quota exhausted 2026-11-28).**

| Case | Before (2026-11-28) | After |
|---|---|---|
| 5: blurred dahi label, PO-1001 | NEEDS_REVIEW · LOW_CONFIDENCE, EXPIRED_ON_ARRIVAL, INSUFFICIENT_SHELF_LIFE, EXPIRY_MISMATCH · 0.70 · pre-filled expiry 2024-07-09 / batch ADH240624 (both wrong) | Pending re-run |
| 3: Amulya carton photo, PO-1004 | NEEDS_REVIEW · INSUFFICIENT_SHELF_LIFE, EXPIRY_MISMATCH · 0.90 · all fields correct at ≥ 0.90 (nothing should be blanked) | Pending re-run |

## Latency and cost

- **Latency:** mean 30.2 s across all 9 calls, skewed by the congestion in runs 1–2. With those two excluded, mean 10.6 s and median 8.9 s (7 calls).
- **Tokens per single-label scan** (mean of the 8 image calls): about 1,360 input and 414 output including thinking. Image input was about 1,300–1,480 tokens whether the photo was 900 px or 4032 px.
- **Price:** Gemini 3.8 Flash on the paid Standard tier costs $0.75 per 1M input tokens and $3.75 per 1M output tokens (thinking included) through 2026-12-31. Both double from 2027-01-01 to $1.50 and $7.50. Source: [Gemini Developer API pricing](https://ai.google.dev/gemini-api/docs/pricing), checked 2026-11-28. There is also a free tier.

| Workload | per 1,000 at 2026 prices | per 1,000 at 2027 prices |
|---|---|---|
| Single-label scans (mean above) | **≈ $2.57** | ≈ $5.15 |
| Pallet photos (4 cases, run 6) | ≈ $5.44 | ≈ $10.89 |
| PO PDFs (1 page, run P) | ≈ $3.41 | ≈ $6.81 |

Failed 503 attempts returned no tokens and are assumed unbilled.

## Reproduce

```sh
cd backend
.venv/bin/python -m app.seed && .venv/bin/python -m app.seed_demo   # local SQLite only
.venv/bin/python scripts/smoke_gemini.py uploads/<label>.png --po PO-1001
.venv/bin/python scripts/smoke_gemini.py uploads/<pallet>.jpg --mode multi --po PO-1001
.venv/bin/python scripts/smoke_gemini.py uploads/<barcode>.jpg --mode barcode --po PO-1003
.venv/bin/python scripts/smoke_gemini.py uploads/pos/demo_po_4021_amul.pdf
```
