# Architecture: one scan, end to end

This traces what happens when a dock worker photographs a case label. The rule the design is built around: **the model only extracts; plain Python decides.** Every flag, threshold and status comes from deterministic code. Every failure lands in a human review queue instead of crashing or guessing.

## Sequence

```mermaid
sequenceDiagram
    autonumber
    actor W as Dock worker
    participant UI as React app
    participant API as FastAPI<br/>POST /api/scans
    participant V as vlm.py<br/>(prompts + wire schemas)
    participant P as llm_provider.py<br/>(the only vendor seam)
    participant G as Gemini 3.8 Flash<br/>(AI Studio / Vertex AI)
    participant R as reconcile()<br/>(pure Python)
    participant DB as PostgreSQL
    actor S as Supervisor

    W->>UI: Photo of case label + PO number
    UI->>API: multipart upload (JWT, store-scoped)
    API->>V: extract_label(image)
    V->>P: extract_structured(image, prompt, Pydantic schema)

    loop up to 1 + 3 attempts
        P->>G: generate_content (JSON mode, response_schema,<br/>temperature 0, thinking low, 30 s timeout)
        alt 429 rate limit / 503 overloaded
            G-->>P: error
            P->>P: wait 2^n s with jitter (about 1-2, 2-4, 4-8 s)
        else answer, timeout, or other error
            G-->>P: JSON / error
        end
    end

    alt call failed, truncated, safety-blocked, or invalid JSON
        P-->>V: None + failure note
        V-->>API: empty extraction, confidence 0.0, every field unverified
    else valid JSON
        P-->>V: parsed wire object (+ latency, tokens logged)
        V->>V: validate into VLMExtraction<br/>field guard: confidence < 0.80 -> null + "unverified"
        V-->>API: extraction + raw model text
    end

    API->>DB: match product (barcode / name) and PO line
    API->>R: reconcile(extraction, PO line, product, today)
    R-->>API: flags (11 codes) + AUTO_APPROVED or NEEDS_REVIEW
    API->>DB: ScanEvent (extracted fields, unverified list, flags, raw model text)

    alt no flags
        API->>DB: AuditEvent SCAN_AUTO_APPROVED
        API-->>UI: green: approved
    else any flag (never auto-rejected)
        API-->>UI: amber/red: sent to review
        S->>UI: open Review Queue item
        UI->>API: GET /api/scans/{id}
        Note over UI,S: unverified fields shown empty;<br/>Approve disabled until typed from the physical label
        S->>API: approve / reject / escalate
        API->>DB: Batch (FEFO-tracked) or rejection memo PDF + AuditEvent
    end
```

## What decides what

| Concern | Where | Deterministic? |
|---|---|---|
| Reading the label (fields + self-reported confidence) | Gemini via `llm_provider.extract_structured` | No, the only model step |
| Output shape | Pydantic wire schemas passed as `response_schema`, re-validated in code | Yes |
| Retry / timeout policy | `llm_provider._with_retries` (429/503 only, 3 retries, 30 s timeout) | Yes |
| Hiding low-confidence values from the reviewer | `vlm.apply_field_confidence_guard` (`FIELD_CONFIDENCE_MIN = 0.80`) | Yes |
| GS1 barcode parsing | `gs1.parse_gs1` (the model only transcribes the printed text) | Yes |
| Flags, thresholds, status | `reconciliation.reconcile` (`VLM_CONFIDENCE_THRESHOLD = 0.85`, FSSAI 30 %, ±2-day expiry tolerance) | Yes |
| Approve / reject / escalate | A supervisor, through `actions.py` (the single audited action layer) | Human |
| FEFO buckets, dispositions, dispatch gate | `prediction.py`, `disposition.py`, `dispatch.py` | Yes |

## Failure behaviour

Every failure produces a confidence-0.0 extraction with a diagnostic note. That trips `LOW_CONFIDENCE`, so the case goes to a person.

| Failure | Note recorded | Result |
|---|---|---|
| Network error, auth error, timeout, or 429/503 after 3 retries | `vlm_call_failed` | Review |
| Output cut off at `max_output_tokens` | `response_truncated_at_max_tokens` | Review |
| Safety block, empty reply, invalid JSON, or impossible date | `parse_failed` | Review |
| Field read with confidence < 0.80 | field blanked, `unverified` | Review; the supervisor must type it |

## Switching providers

`LLM_PROVIDER=gemini` (the default) or `anthropic`. Feature modules call only `extract_structured()` and `generate_text()`. Moving from Claude to Gemini changed `llm_provider.py`, the wire schemas in `vlm.py` / `po_ingest.py`, and config. Nothing in reconciliation, actions, FEFO or the UI changed.

Vertex AI is a configuration switch (`GOOGLE_GENAI_USE_VERTEXAI=true`, plus project, location and Application Default Credentials). No code changes are needed.
