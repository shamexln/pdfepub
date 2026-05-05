# pdfepub — Architecture

> Audience: engineers extending the codebase. For a user-facing overview see
> [`../README.md`](../README.md). For milestone status and pending work see
> [`roadmap.md`](roadmap.md).

## Design goals

1. Ship a desktop app end users can double-click-install (`.msi`) without
   having to install Python, Rust, or Node themselves.
2. Reuse BabelDOC's PDF-layout pipeline unchanged; add only the cross-cutting
   concerns (UI, glossary/TM, provider switching, prompt caching) around it.
3. Stay honest about cost. The UI surfaces `fresh-input / cache-read /
   cache-write / output` tokens separately and computes "what this run cost"
   vs "what it would have cost without caching".
4. Honor user interruptions: `Cancel` button aborts an in-flight translation
   within < 1 second even during ONNX-heavy stages.
5. Single-instance: double-clicking the installed app twice focuses the
   existing window rather than spawning a second process.

## High-level topology

```
┌────────────────────────────────────────────────────────────────────────┐
│  Tauri window (pdfepub-desktop.exe)                                    │
│                                                                        │
│   ┌─────────────────────────────┐         ┌────────────────────────┐   │
│   │  Vue 3 frontend             │ invoke  │  Rust core             │   │
│   │  • file picker / form       │────────▶│  • Sidecar manager     │   │
│   │  • progress bar, cancel btn │◀──event─│  • JSON-RPC client     │   │
│   │  • glossary CRUD panel      │         │  • dialog plugin       │   │
│   │  • cost panel               │         │  • single-instance lock│   │
│   └─────────────────────────────┘         └─────────┬──────────────┘   │
│                                                     │                  │
│   ┌─────────────────────────────────────────────────┴──────────────┐   │
│   │  Python sidecar (pdfepub-sidecar.exe in release, `python -m   │   │
│   │  pdfepub_backend rpc` in dev)                                  │   │
│   │  • JSON-RPC 2.0 over stdio (LSP Content-Length framing)        │   │
│   │  • per-request worker thread → cancel RPC stays responsive     │   │
│   │  • active-job registry keyed by job_id                         │   │
│   └─────────────────────────┬──────────────────────────────────────┘   │
│                             │                                          │
│   ┌─────────────────────────┴──────────────────────────────────────┐   │
│   │                       backend business layer                   │   │
│   │  providers/        translate/              storage/            │   │
│   │    ├─ base.py       └─ babeldoc_adapter.py  ├─ db.py (sqlite)  │   │
│   │    ├─ openai_pro…      wraps BabelDOC       ├─ glossary.py     │   │
│   │    │  (reasoning       async_translate,     │  (CRUD + csv)    │   │
│   │    │   model params)   watchdog cancel      └─ mat → csv for   │   │
│   │    └─ anthropic_pro…                           BabelDOC        │   │
│   │       (cache_control,                                          │   │
│   │        x-api-key vs                                            │   │
│   │        Bearer)                                                 │   │
│   └─────────────────────────┬──────────────────────────────────────┘   │
│                             │                                          │
│   ┌─────────────────────────┴──────────────────────────────────────┐   │
│   │                          BabelDOC                              │   │
│   │  • pymupdf (text + page geometry extraction)                   │   │
│   │  • DocLayout-YOLO ONNX (layout detection)                      │   │
│   │  • RapidOCR (table text detection, optional)                   │   │
│   │  • translator interface → our LLMProvider implementations      │   │
│   │  • glossary via Intel Hyperscan (reused for our term table)    │   │
│   └────────────────────────────────────────────────────────────────┘   │
└────────────────────────────────────────────────────────────────────────┘
                                     │
                                     ▼
                          LLM API (Anthropic / OpenAI / Gaia / …)
```

## Request lifecycle — `translate`

1. **UI** generates a `job_id` (`job-${now}-${rand}`), invokes
   `rpc_translate({ params })` on the Rust core.
2. **Rust core** sends a JSON-RPC request over stdin, keeps a pending map
   of `id → oneshot::Sender`, demultiplexes responses vs. notifications on
   stdout. See
   [`apps/desktop/src-tauri/src/sidecar.rs`](../apps/desktop/src-tauri/src/sidecar.rs).
3. **Sidecar main loop** reads the frame, spawns a **worker thread** for the
   handler (so cancel RPCs arriving later don't block behind translate) — see
   [`packages/backend/src/pdfepub_backend/rpc/server.py`](../packages/backend/src/pdfepub_backend/rpc/server.py).
4. The translate handler:
   - Registers the job: `server.register_job(job_id)` → `threading.Event`
   - Builds a `ProviderConfig`, calls `build_translator(cfg)` which
     instantiates `ReasoningOpenAITranslator` or `AnthropicTranslator`
   - Materialises the active glossary to a temp CSV
     (`glossary.materialise_for_translate`)
   - Calls `translate_pdf(translator, options, progress_cb)` — see
     [`babeldoc_adapter.py`](../packages/backend/src/pdfepub_backend/translate/babeldoc_adapter.py)
5. **`translate_pdf`** runs BabelDOC's `async_translate` inside a consumer
   task; a watchdog task polls `options.cancel_event` every 200 ms and, on
   cancel, calls `consume_task.cancel()` — the `CancelledError` injects into
   BabelDOC's `async_translate` which sets its internal `cancel_event` and
   unwinds the executor thread. This makes cancel ≤ 1 s responsive even
   inside an ONNX-bound stage.
6. **Progress events** from BabelDOC are forwarded as JSON-RPC
   notifications: `{"jsonrpc":"2.0","method":"progress","params":{...}}`.
   Rust core re-emits them as Tauri events on the channel
   `sidecar://progress`; Vue listens and updates the progress bar.
7. On success the handler responds with `{mono_pdf, dual_pdf, tokens,
   cache_read, cache_write, seconds, provider, model}`.
8. On cancel the handler raises `CancelledTranslation` which the dispatch
   layer maps to a JSON-RPC error with message `"cancelled: ..."`. The UI
   detects the substring and degrades the error silently to a log line.

## Module boundaries

### Rust (`apps/desktop/src-tauri`)
- **`sidecar.rs`** — owns the `Child` (tokio::process::Child) and a stdin
  handle; the stdout reader demultiplexes RPC responses (matched by `id`)
  and notifications (forwarded to the frontend). Write lock keeps concurrent
  RPCs well-framed.
- **`commands.rs`** — Tauri-invokable commands that forward to the sidecar:
  `sidecar_start / sidecar_stop / rpc_ping / rpc_list_providers /
  rpc_translate / rpc_cancel / rpc_call` (generic dispatcher the frontend
  uses for glossary).
- **`lib.rs`** — wires `tauri-plugin-single-instance` (second launch refocuses
  first window), `tauri-plugin-dialog`, and a `RunEvent::ExitRequested/Exit`
  hook that calls `Sidecar::shutdown()` so the Python child is reaped when
  the window closes.

### Python backend (`packages/backend/src/pdfepub_backend`)
- **`rpc/server.py`** — stdio JSON-RPC 2.0 server with LSP-style
  `Content-Length` framing. Per-request threading (so cancel co-exists with
  translate). Job registry (`register_job / request_cancel / finish_job`).
- **`providers/base.py`** — `ProviderConfig` dataclass + `ProviderRegistry`
  factory. Lazy-registers the built-ins to avoid circular imports.
- **`providers/openai_provider.py`** — `ReasoningOpenAITranslator` subclasses
  BabelDOC's `OpenAITranslator` and detects `o1* / o3* / o4* / gpt-5*`
  models to:
  - swap `max_tokens=N` → `max_completion_tokens=N`,
  - skip `temperature` (reasoning models reject it),
  - send `reasoning_effort` at the **top level**, not inside `extra_body`.
- **`providers/anthropic_provider.py`** — `AnthropicTranslator` inherits the
  BabelDOC `BaseTranslator` ABC. System prompt is ~1 392 tokens (above the
  1 024-token Sonnet/Opus cache minimum) with detailed placeholder + glossary
  rules. `system=[{type:"text", text, cache_control:{type:"ephemeral"}}]`
  caches the whole block. The incoming BabelDOC prompt is split at the
  marker `## Here is the input:` and the preamble is cached as a second
  content block, giving partial-reuse across batches. When `base_url` is
  non-empty the SDK is switched to `auth_token=` (Bearer) so corporate
  gateways that reject `x-api-key` work (Draeger Gaia being one).
- **`translate/babeldoc_adapter.py`** — Python entry point. Wraps
  BabelDOC's `async_translate`, installs a cancel watchdog, threads the
  progress callback through, returns a `TranslateResult` with separate
  counters for `prompt / completion / cache_hit / cache_creation`.
- **`storage/db.py`** — SQLite bootstrap. Schema lives under
  `~/.pdfepub/pdfepub.db` (override with `PDFEPUB_DATA_DIR`). Tables:
  `terms` (glossary), `tm_entries` (translation memory, FTS5-ready), and
  `documents` (per-run metadata).
- **`storage/glossary.py`** — CRUD on `terms`, CSV import in
  BabelDOC-compatible shape (`source, target, tgt_lng`), plus
  `materialise_for_translate()` which writes the active term set to a
  temp CSV per translate call so BabelDOC's `Glossary.from_csv` can consume
  it.
- **`cli.py`** — argparse subcommands (`translate`, `init-db`,
  `list-providers`, `rpc`). The `rpc` subcommand is the one the desktop
  shell spawns.
- **`scripts/sidecar_entry.py`** — PyInstaller entry. Calls
  `multiprocessing.freeze_support()`, sets `PDFEPUB_BUNDLE_DIR`, and in
  frozen mode **monkey-patches `babeldoc.format.pdf.document_il.backend.
  pdf_creater.Process`** with an `_InlineProcess` that runs the pickled
  target synchronously. Reason: BabelDOC spawns mp.Process for font
  subsetting and PDF save with clean=True; on Windows PyInstaller the
  Process.start → sys.executable re-launches our exe which becomes another
  RPC server waiting on stdin, timing out after 60-120 s and wasting up
  to 6 minutes per document. The font-subset worker does only PyMuPDF
  work, so running it inline is both correct and faster.

### Frontend (`apps/desktop/src`)
- **`App.vue`** — single-file UI for provider/model/file/options, progress
  bar, Cancel button, result panel with cost estimate, and a collapsible
  glossary section. Auto-fills provider defaults (Gaia routes, GAIA_PAT
  env var) when the Provider dropdown changes.
- **`components/GlossaryPanel.vue`** — table + add/edit/delete form + CSV
  import. Uses the generic `rpc_call(method, params)` Tauri command rather
  than a per-method wrapper.

### Shared schema (`packages/shared-schema/schema/rpc-methods.json`)
The source of truth for the wire protocol. Methods: `ping`,
`list_providers`, `translate`, `cancel`, `glossary_list`,
`glossary_upsert`, `glossary_delete`, `glossary_import_csv`.
Notifications: `progress`, `log`.

## Key decisions logged

| Decision | Why | Where it's implemented |
|----------|-----|------------------------|
| Wrap BabelDOC rather than rewrite | Phase A scored 4/5 on translation + layout; rewrite would be ~10× more code for marginal gain | [`decision-babeldoc.md`](decision-babeldoc.md) |
| stdio JSON-RPC rather than local HTTP | No port conflicts, no auth, process lifecycle binds cleanly | `rpc/server.py`, `sidecar.rs` |
| Per-request worker threads on sidecar | Allow cancel to arrive and run while translate is blocked inside BabelDOC | `RpcServer._dispatch` |
| Cancel via `task.cancel()`, not `gen.aclose()` | `aclose()` from another task raises "generator already running" when the consumer task is awaiting a yield | `babeldoc_adapter.translate_pdf` |
| Client-generated `job_id` | UI can start & cancel before the server has responded with a generated id | `startTranslate()` in App.vue |
| `auth_token=` for Anthropic behind a gateway | Gateway expects `Authorization: Bearer …`; the SDK default is `x-api-key` | `AnthropicTranslator.__init__` |
| Beefy 1 392-token system prompt | Needs to clear Sonnet/Opus 1 024-token cache minimum | `_SYSTEM_PROMPT_TEMPLATE` |
| Inline-process patch for BabelDOC in frozen mode | PyInstaller's spawn path re-launches the sidecar; BabelDOC's built-in timeout fallback takes 6 min of dead time | `sidecar_entry._InlineProcess` |
| Lazy asset download | BabelDOC fonts + ONNX are 119 MB; bundling them balloons the MSI. First-run uses `babeldoc --warmup` | Planned (see roadmap) |

## Testing surface

Because the project is not a library, there are no unit tests. Regression
coverage is via scripted end-to-end runs on the ANSI/AAMI EC57 sample:

- Pages 1-3 at reasoning=medium, with and without glossary — verifies the
  term-consistency improvement (Draeger 9/9 with glossary vs mixed
  "德尔格 / Draeger" without).
- Cancel mid-run on a 40-page Go programming PDF — verifies the watchdog
  fires within 1 s even during the Parse Page Layout (ONNX) stage.
- Packaged-sidecar run on the same ANSI sample — verifies the frozen exe
  produces byte-equivalent output (after the `_InlineProcess` patch).
