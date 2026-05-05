# pdfepub — Roadmap and status

Updated **2026-05-05**.

## Done — M0 through M4+

| M | Deliverable | Status | Verification |
|---|-------------|--------|--------------|
| M0 | Phase A evaluation of BabelDOC | ✅ | [`decision-babeldoc.md`](decision-babeldoc.md). Scored 4/5 on layout + translation. |
| M1 | Python backend skeleton + CLI (`python -m pdfepub_backend translate ...`) | ✅ | `ReasoningOpenAITranslator` subclass replaced all ad-hoc venv patches. |
| M2 | Tauri v2 + Vue 3 desktop GUI + stdio JSON-RPC sidecar | ✅ | End-to-end translate of ANSI/AAMI EC57 pages 1-3 in ~52 s through GUI. |
| M3 | Glossary / TM SQLite store + auto-apply + CRUD UI | ✅ | Draeger term 9/9 consistent, septa 3/3 consistent vs mixed before. |
| M4 | Anthropic prompt caching layered system prompt + cost panel | ✅ code | Code correct; caveat: Draeger Gaia's Anthropic proxy strips `cache_control`, so savings only visible via direct `api.anthropic.com`. |
| M4+ | Cancel button (200 ms watchdog) | ✅ | Verified sub-second cancellation on a 40-page Go PDF stuck in ONNX layout. |
| M4+ | Single-instance lockout (`tauri-plugin-single-instance`) | ✅ code | Second launch refocuses the first window. |
| M4+ | `RunEvent::ExitRequested/Exit` hook reaps Python child | ✅ code | No more 2 GB orphan Python sidecars when user closes the window. |

## In progress — M5 (packaging)

| Step | What | Status |
|------|------|--------|
| S1 | PyInstaller + entry script (`scripts/sidecar_entry.py`) | ✅ done |
| S2 | Build `pdfepub-sidecar.exe` (onedir, ~464 MB) | ✅ done |
| S3 | Standalone RPC smoke test | ✅ done (ping + list_providers) |
| S3a | Real translate through the packaged exe | ✅ works, but first pass exposed mp.Process timeouts |
| S3b | **`_InlineProcess` patch** for frozen-mode multiprocessing | ✅ code written; rebuild queued, performance reverification pending |
| S4 | Tauri `externalBin` config + `sidecar.rs` switch to bundled binary for release builds (keep dev path using `python -m pdfepub_backend`) | ⬜ not started |
| S5 | Offline assets strategy — ship empty, first launch calls `babeldoc --warmup` with a progress screen (alt: bundle the 119 MB into the MSI) | ⬜ not started |
| S6 | `tauri.conf.json` bundle section: `targets: ["msi"]`, product metadata, icon | ⬜ partial (identifier + name set, icons from scaffold) |
| S7 | `npm run tauri build` → installable `.msi`, smoke-test on a clean profile | ⬜ not started |

### S3b remaining verification

The frozen exe translated 1 page of ANSI/AAMI EC57 successfully even without
the patch — BabelDOC's timeout fallback works — but wasted ~6 minutes on
Process.start timeouts. After the `_InlineProcess` patch, the expected
behaviour is:

- Same API calls and tokens as dev mode (10/10 successful).
- End-to-end wall-clock similar to dev mode (~30 s for 1 page at
  `reasoning=low`), not 7 minutes.
- No `Font subsetting timeout after 60 seconds` warnings.

This is the next step when M5 resumes.

## Not yet started — beyond M5

### Near-term product hygiene
- **True cancel of in-flight ONNX inference.** Current watchdog aborts
  BabelDOC's pipeline within 1 s but a single page in ONNX layout can still
  finish before the cancel propagates. Requires either batching layout to
  smaller calls or wrapping the ONNX session in a cancellable task.
- **Cover-page text-box consolidation.** BabelDOC's paragraph merger keeps
  "American / National / Standard" as three separate text boxes on the
  ANSI EC57 cover, producing "American / 国家 / 标准" (mostly correct but
  awkward). Either pre-merge short-line paragraphs more aggressively or
  post-process the output PDF.
- **Cancel UX: disable it once fully completed.** Right now the Cancel
  button hides on the `done` event; add a "stopping…" substate to avoid
  the brief flash after click.
- **Input validation of `pages` string** against BabelDOC's accepted shape
  (`1-3,5,7-`) — currently BabelDOC only rejects on translate.

### Format expansion
- **`.docx` adapter**. Same architecture as `babeldoc_adapter.py` but using
  `python-docx`. Approach: walk the paragraph / table / text-node tree,
  extract text-only, batch-translate through an `LLMProvider`, write back
  to `<w:t>` nodes. Preserves formatting by not touching XML structure.
  Estimated effort: 1-2 weeks. Bilingual output: each paragraph duplicated
  (original + translated) so reviewers can read side-by-side.
- **`.xlsx` adapter** via `openpyxl`. Only string cells, sheet names,
  defined names, comments. Skip formulas / numbers / dates. Estimated
  effort: 3-5 days. Bilingual output: second sheet with translated values
  keyed by original.
- **`.pptx` adapter** via `python-pptx`. Estimated 1 week. Bilingual:
  duplicate slide with translated text.
- **Dispatch layer** — rename `translate/babeldoc_adapter.py` semantics so
  the RPC `translate` handler picks an adapter by file extension.

### Quality / reliability
- **Prompt-cache A/B fixture**. Now that M4 code is in place, having a
  repeatable A/B test (same document, cache on vs off, both against a real
  Anthropic key) would catch regressions. Requires a personal Anthropic
  key because Gaia strips `cache_control`.
- **Cost tracker database.** The `documents` SQLite table exists but isn't
  populated. Recording every run's model / tokens / cost would power a
  history view and cumulative budget display.
- **Glossary auto-extraction UX.** BabelDOC has
  `--auto-extract-glossary`; expose it as a "Generate terms from this
  document" button that populates the user's glossary after review.
- **TM (`tm_entries` table) integration.** Currently only the schema
  exists. Next step: on every translate, hash each paragraph and skip the
  API call when the hash is already in `tm_entries` with the same
  (source_lang, target_lang, provider). Potential savings: high on second
  run of the same document.

### Distribution & operations
- **Code signing.** Without an EV certificate, Windows SmartScreen flags
  the `.msi` on first install. Buying a cert and wiring it into
  `tauri.conf.json` would be the final polish step for an actual rollout.
- **Auto-update.** Tauri v2 has an updater plugin. Useful once the product
  is in use on multiple desktops; until then it's overhead.
- **Observability.** No telemetry today. Minimum viable: anonymised error
  counts + performance histograms exported to a CSV locally, reviewed on
  demand.
- **Headless mode.** The PyInstaller exe already runs headless via its
  JSON-RPC interface; but there's no user-facing "batch translate this
  folder" CLI that bypasses the desktop shell. Trivial to add once M5 is
  done.

### Known open items from the session
1. M5 S3b not re-verified after the `_InlineProcess` patch — we queued the
   rebuild + timing test but didn't record the final number.
2. `tauri.conf.json` bundle targets still default (`"all"`) — M5 S6 needs
   to narrow to `["msi"]` and set a proper icon.
3. The packaged sidecar is 464 MB onedir. Some candidates for pruning:
   opencv-python (we also pull opencv-python-headless), scikit-image,
   scipy, unused MKL DLLs. Easy wins of ~100-150 MB.
4. Cargo first-time build on this machine took **34 min** (cargo check)
   and **1 min** incremental (`tauri dev`). Caching a warmed target
   directory would speed up new-laptop onboarding.
5. Gaia Anthropic proxy behavior (strips cache_control, requires Bearer
   auth, no `/models` listing) is documented in the Gaia reference memory
   but not in this repo's docs. If this project leaves Draeger, that
   proxy-specific knowledge should move into `decision-babeldoc.md`.

## Decision log

Concrete choices made during the session that shape future work:

- **Wrap, don't rewrite.** BabelDOC's pipeline (pymupdf parsing, DocLayout
  YOLO, layout-preserving rendering) is the hard part and already solved.
- **uv over pip** for Python package management on Windows (native
  dependency resolution is much more reliable).
- **Python 3.11, not 3.13.** 3.13 is too new for some of BabelDOC's native
  extensions to reliably have wheels.
- **Tauri v2 over v1.** v2 plugin ecosystem (single-instance, dialog) is
  where active development is.
- **Vue 3 + Vite** (rather than Svelte / React) — user preference; Vue's
  reactivity is a natural fit for this small form.
- **Stdio JSON-RPC** over local HTTP — avoids port races and OS firewall
  prompts; the LSP Content-Length framing is a well-understood wire
  format.
- **gpt-5.4 default** (via Gaia) for speed + cost; `claude-opus-4-7`
  available for term-sensitive passages.
- **Glossary stored in SQLite** even though BabelDOC consumes CSV —
  materialise-on-demand keeps the source of truth in one place while still
  reusing BabelDOC's Hyperscan matcher.
- **Prompt caching layered, not flat.** System-prompt block + BabelDOC
  preamble prefix block = two `cache_control` breakpoints, each stable
  across batches of the same document.
