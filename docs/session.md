# pdfepub — Session Log (2026-05-05)

> Chronological narrative of the design + build session that produced
> this repo. Complements [`architecture.md`](architecture.md) (structural)
> and [`roadmap.md`](roadmap.md) (status). Read this when you want to
> understand *why* specific decisions were made — it includes the failed
> attempts and the errors that taught us the right shape.

## 0. Starting point

- Brief from user: *"想做一个软件或者插件，obsidian 类似的 PDF 原文翻译"* —
  an Obsidian-style desktop experience for translating PDFs while
  preserving the original layout.
- Working directory `c:/project/pdfepub/` was empty except for one test
  PDF: `ANSI_AAMI EC57_2012 2.pdf` (a 46-page medical standard). No git
  repo, no code, no tooling.
- Constraints collected through `AskUserQuestion` over the first ~5
  turns:
  - **Form:** desktop app + plugin-like experience (not necessarily an
    actual Obsidian plugin).
  - **Output:** bilingual PDF (side-by-side or alternating pages).
  - **Translation engine:** Claude + OpenAI API (company has
    subscriptions). Later refined: Draeger's "Gaia" corporate gateway
    speaks the OpenAI protocol and also fronts Anthropic.
  - **Tech stack:** Python for the translation pipeline, Rust + Tauri
    for the desktop shell. Vue 3 for the frontend (chosen later).
  - **Must-haves:** formula preservation, figure/table layout
    preservation, glossary/TM, prompt caching.

## 1. Phase A — evaluating BabelDOC (M0)

### 1.1 Why not build from scratch

Researching the space uncovered two mature open-source projects:
[BabelDOC](https://github.com/funstory-ai/BabelDOC) and
[PDFMathTranslate](https://github.com/Byaidu/PDFMathTranslate). Both
already solve the hard parts (pymupdf parsing, layout detection, font
subsetting, bilingual rendering). Rewriting is ~10× the code for
marginal gain.

The user agreed to the strategy "先跑 BabelDOC 观察效果，再决定" (try it,
then decide).

### 1.2 Environment setup

Findings at setup time:
- Python 3.13 already installed at
  `C:\Users\admin\AppData\Local\Programs\Python\Python313`. BabelDOC's
  native deps (onnxruntime, pymupdf, opencv, shapely, hyperscan) may
  lack 3.13 wheels, so we used **uv** to create a Python 3.11 venv.
- Installed `uv` via `pip install --user uv` → `uv.exe` at
  `C:\Users\admin\AppData\Roaming\Python\Python313\Scripts\uv.exe`.
- Created `.venv-babeldoc/` on Python 3.11.15 via `uv venv`, then
  `uv pip install babeldoc` into it (~119 MB of deps).
- Downloaded BabelDOC's asset pack (DocLayout-YOLO ONNX model, 12 CJK
  fonts, CMaps, ~120 MB) via `babeldoc.exe --warmup`. One of the four
  mirrors (GitHub / HuggingFace / hf-mirror / ModelScope) is racing for
  the download; GitHub + HuggingFace fail behind our corporate
  firewall, hf-mirror / modelscope succeed, so warmup completes.

### 1.3 Reading BabelDOC's source for the R1 risk

The highest pre-work risk was "can we inject our own LLM provider into
BabelDOC without forking?". Spike:

- `babeldoc/translator/translator.py` — there is a clean
  `BaseTranslator(ABC)` with `do_translate()` + `do_llm_translate()`.
  Subclassing gets us into the pipeline.
- `babeldoc/translator/__init__.py` is empty — the concrete
  `OpenAITranslator` ships inside `translator.py` hardcoded.
- `babeldoc/glossary.py` — 214 lines, uses Intel Hyperscan for matching.
  Consumes a CSV shape `source,target,tgt_lng`. **We can reuse this
  verbatim** by materialising our SQLite term table to a temp CSV per
  run.
- `babeldoc/format/pdf/high_level.py` exposes `async_translate(config)`
  — an async generator yielding progress events. We don't need to shell
  out to the CLI.
- `babeldoc/format/pdf/translation_config.py::TranslationConfig`
  accepts `translator: BaseTranslator` directly.

**R1 verdict: low risk. Wrap, don't rewrite.**

### 1.4 First real translation (and first failures)

Command for first attempt:

```bash
babeldoc.exe --files "ANSI_AAMI EC57_2012 2.pdf" \
  --openai --openai-base-url https://api.gaia.draeger.net/api/providers/openai \
  --openai-api-key "$GAIA_PAT" --openai-model gpt-5.4 \
  --lang-in en --lang-out zh --pages 1-3 --qps 2 \
  --no-auto-extract-glossary
```

Result: **38 / 38 translation calls failed**, fallback to
passthrough:

```
Translation completed. Total: 38, Successful: 0, Fallback: 38
Total tokens: 0
```

Stderr revealed the cause:

```
Unsupported parameter: 'max_tokens' is not supported with this model.
Use 'max_completion_tokens' instead.
```

Quick fix (*temporary, inside `.venv-babeldoc`*):

```python
# babeldoc/translator/translator.py line 318:
- max_tokens=2048,
+ max_completion_tokens=2048,
```

And `--no-send-temperature` because gpt-5.4 also rejects `temperature`.
Second run succeeded: 3 pages in 43.3 s, 9 917 tokens.

### 1.5 Reasoning effort A/B

User asked to "加入 `model_reasoning_effort = 'high'`". BabelDOC's CLI
has `--openai-reasoning <level>`, but its implementation is wrong for
Gaia — it sets `extra_body["reasoning"] = {"effort": level}` which the
API rejects with *"unexpected keyword argument 'reasoning'"*.

Probing with `httpx.post(...)` directly showed that Gaia/Azure accept
**top-level `reasoning_effort="high"`**. Patched translator.py
accordingly.

Running pages 1-3 with `reasoning=high` vs without:

| | No reasoning | reasoning=high |
|---|---|---|
| Prompt tokens | 7 513 | 7 513 |
| Completion tokens | 2 404 | 11 910 (includes reasoning) |
| **Total** | 9 917 | **19 423 (2.0×)** |
| Draeger consistency | 页 1 "德尔格" / 页 3 "Draeger" ❌ | **全文一致 "德尔格"** ✅ |

Decision: Opus 4.7 as quality ceiling, gpt-5.4+medium as default, rely
on glossary (M3) for consistency rather than paying the reasoning
premium every run.

### 1.6 Decision document

Wrote [`decision-babeldoc.md`](decision-babeldoc.md):

- Scoring matrix weighted `layout × formula × Claude-adapt-cost`
  (average 4.0 / 5.0, above the 3.5 threshold).
- Documented the 3 real product problems the test exposed:
  1. Text-box fragmentation on the cover ("American / 国家的 / 标准"
     instead of "美国国家标准").
  2. Term inconsistency ("Draeger" vs "德尔格" in the same document).
  3. Watermark "本文档由 funstory.ai … BabelDOC 翻译" added to mono PDF
     by default — fix with `--watermark-output-mode=no_watermark`.
- Filed the two BabelDOC patches as **temporary**, to be replaced by
  our own subclass.

## 2. M1 — Backend skeleton + CLI

### 2.1 Package structure

Created `packages/backend/` with:

```
src/pdfepub_backend/
├── providers/ {base.py, openai_provider.py, anthropic_provider.py}
├── translate/babeldoc_adapter.py
├── storage/db.py
├── rpc/server.py               (added in M2)
├── cli.py
├── __main__.py
└── __init__.py
```

Also `pyproject.toml` with hatchling build backend, installable via
`uv pip install -e`.

### 2.2 `ReasoningOpenAITranslator`

Subclasses BabelDOC's `OpenAITranslator`. Detects `o1*`, `o3*`, `o4*`,
`gpt-5*` by model name prefix and:

- Switches `max_tokens=N` → `max_completion_tokens=N`.
- Passes `reasoning_effort="medium"` (or whatever user set) as a
  **top-level** kwarg, not in `extra_body`.
- Silently drops `temperature` (reasoning models reject it).

Overrides `do_translate()` and `do_llm_translate()` to do this; the
inherited cache-tracking (`prompt_cache_hit_tokens` and
`prompt_tokens_details.cached_tokens`) stays intact.

### 2.3 `AnthropicTranslator`

Net-new class inheriting directly from `babeldoc…BaseTranslator`. First
version was minimal — system prompt as a string, single content block,
no cache markers. Beefed up later in M4.

### 2.4 `BabelDOC adapter`

Rather than shell out to `babeldoc.exe`, call the Python API directly:

```python
translator = build_translator(provider_config)
set_translate_rate_limiter(qps)
doc_layout_model = DocLayoutModel.load_onnx()
config = TranslationConfig(translator=translator, input_file=..., ...)
async for event in async_translate(config):
    if event["type"] == "finish":
        result = event["translate_result"]
        break
    if event["type"] == "error":
        raise RuntimeError(...)
await gen.aclose()
```

**First bug: missing `break` on finish.** The initial version iterated
until the generator naturally ended, but BabelDOC's internal callback
generator doesn't close on its own — the outer loop hung after 100%
progress. Fix: explicit `break` on the finish event + `try/finally`
with `gen.aclose()`.

### 2.5 Reverted the venv patches

After the subclass worked, reverted the two temporary `max_tokens` →
`max_completion_tokens` edits and the `extra_body["reasoning"]` tweak
inside `.venv-babeldoc/Lib/site-packages/babeldoc/translator/translator.py`.
Our subclass now owns all Gaia / reasoning-model compatibility.

### 2.6 End-to-end verified

```
python -m pdfepub_backend translate "ANSI_AAMI EC57_2012 2.pdf" ./out \
    --provider openai --model gpt-5.4 \
    --base-url https://api.gaia.draeger.net/api/providers/openai \
    --api-key-env GAIA_PAT --pages 1-3 --reasoning-effort medium
```

Output: Elapsed 80 s, 15 300 tokens, 37/38 segments successful. Mono
and dual PDFs produced correctly.

## 3. M2 — Tauri v2 + Vue 3 + JSON-RPC

### 3.1 Tooling install

- **Rust**: not installed. Used `winget install Rustlang.Rustup --silent`.
  First attempt failed (winget's silent mode returned but the stable
  toolchain manifest was broken). Recovered with
  `rustup toolchain uninstall stable && rustup toolchain install stable`.
  Result: rustc 1.95.0 on MSVC target.
- **Visual Studio Build Tools**: already had VS 2022 Community with
  C++ workload at `C:\Program Files\Microsoft Visual Studio\2022\Community`,
  including MSVC 14.16 / 14.29 / 14.41. No separate install needed.
- **Node.js**: v22.13.1 already installed.

### 3.2 Vue 3 + Vite scaffold

```bash
cd apps
npm create vite@latest desktop -- --template vue-ts --yes
cd desktop
npm install
# add Tauri packages:
npm install --save-dev @tauri-apps/cli@latest
npm install @tauri-apps/api@latest @tauri-apps/plugin-dialog@latest \
            @tauri-apps/plugin-shell@latest
# bug: `npm run tauri dev` failed with "Missing script: tauri"
#      — the scaffold didn't add it. Manually added:
#      "scripts": { ..., "tauri": "tauri" }
npx --yes @tauri-apps/cli@latest init --ci --app-name pdfepub ...
```

### 3.3 JSON-RPC protocol

Wrote [`packages/shared-schema/schema/rpc-methods.json`](../packages/shared-schema/schema/rpc-methods.json)
— the single source of truth. Methods: `ping`, `list_providers`,
`translate`, `cancel`, `glossary_list`, `glossary_upsert`,
`glossary_delete`, `glossary_import_csv`. Notifications: `progress`,
`log`. Framing: LSP-style `Content-Length: N\r\n\r\n` prefix.

### 3.4 Python sidecar

`packages/backend/src/pdfepub_backend/rpc/server.py` implements the
stdio server. First version was single-threaded:

```python
def serve(self):
    while True:
        frame = self.codec.read()
        msg = json.loads(frame.payload.decode())
        self._dispatch(msg)          # BLOCKS here during translate
```

This caused the **cancel-while-translating bug** discovered in M4+ —
see §5.5 below. The M4+ fix: dispatch each request on its own worker
thread, write-lock the codec so replies stay well-framed under
concurrency.

### 3.5 Rust sidecar manager

`apps/desktop/src-tauri/src/sidecar.rs`:

- Spawns `python -m pdfepub_backend rpc` with `CREATE_NO_WINDOW` flag.
- Reads stdout line-by-line to pick up headers, then exact-bytes for
  the JSON payload.
- Demultiplexes: response if `id` present, notification if `method`
  present. Responses resolve a `oneshot::Sender` keyed by id.
  Notifications forwarded to Tauri events under the channel
  `sidecar://<method>`.
- Stderr tee'd to log + `sidecar-log` Tauri event.

### 3.6 First cargo build

`cargo check` first time: **34 minutes, 0 errors** (1 benign warning —
`CommandExt` import fires rustc's unused-import false-positive for
trait methods; silenced with `#[allow(unused_imports)]`).

Incremental `cargo run` in `tauri dev` mode: **1 min 3 s** for the
second run. Noticeably the warm cache persists across the whole
session now.

### 3.7 First GUI translate

Procedure:

1. `npm run tauri dev` opens the window.
2. Click **start** → sidecar spawns, `ping` succeeds.
3. Pick the ANSI PDF, pick output dir.
4. Click **Translate** → 51.9 s for pages 1-3, 10 444 tokens.

**Bug discovered**: `pages="all"` field (user-entered) produced
`invalid literal for int() with base 10: 'all'` because BabelDOC
parses pages with `int()`. Fix: frontend `normalizePages()` maps
`""`, `"all"`, `"*"` → `null`.

## 4. M3 — Glossary / Translation Memory

### 4.1 SQLite schema

Already wrote the three tables in `storage/db.py` back in M1 but
didn't use them. Now populated:

- `terms(id, source_text, target_text, source_lang, target_lang,
  case_sensitive, scope, notes, timestamps)` with UNIQUE constraint
  on `(source_text, source_lang, target_lang, scope)` for clean
  upserts.
- `tm_entries(id, source_hash, source_text, target_text, …)` — ready
  for future translation-memory reuse, not populated yet.
- `documents(id, input_path, output_path, provider, model, status,
  total_tokens, total_cost_usd, created_at)` — scaffolded, not
  populated yet.

Data dir: `~/.pdfepub/pdfepub.db` (override with `PDFEPUB_DATA_DIR`).

### 4.2 Glossary service

`storage/glossary.py`:

- `list_terms(source_lang, target_lang, scope)` — basic filter.
- `upsert_term(term)` — UPSERT on the unique index.
- `delete_term(id)`.
- `import_csv(path, source_lang, target_lang, scope)` — accepts a
  CSV with `source,target[,notes]` columns.
- `export_to_babeldoc_csv(dest, ...)` — writes a CSV in BabelDOC's
  shape (`source,target,tgt_lng`).
- `materialise_for_translate(source_lang, target_lang)` → temp CSV
  path or None. This is the bridge: every translate call lazily
  materialises the active term set for BabelDOC to consume via
  `--glossary-files` (programmatically, via `TranslationConfig.glossaries`
  argument).

### 4.3 RPC methods + generic `rpc_call`

Added four glossary RPC handlers on the sidecar. Rather than write four
matching Tauri commands, introduced a generic
`rpc_call(method, params)` on the Rust side — the Vue frontend can
reach any JSON-RPC method without adding a specific Rust handler for
each. Simplifies future extensions.

### 4.4 Glossary UI

`components/GlossaryPanel.vue` as a separate SFC, collapsible card in
`App.vue`. Features: filter search, add/edit/delete form, CSV import
via `@tauri-apps/plugin-dialog` file picker.

### 4.5 E2E verification

Populated the DB with two terms:
- `Draeger → Draeger` (keep original; company name).
- `septa → 隔片`.

Translated ANSI pages 1-3 *without* reasoning_effort to isolate the
glossary's effect:

| Metric | No glossary | With glossary |
|---|---|---|
| Draeger occurrences | 页 1 "德尔格" / 页 3 "Draeger" (mixed) | **9 / 9 "Draeger"** |
| septa occurrences | 页 1 "隔片" / 页 3 "septa" (mixed) | **3 / 3 "隔片"** |
| Tokens | 10 444 | **15 300 (+47 %)** — glossary inflates system prompt |
| Time | 51.9 s | ~80 s |

Even "e-NORM septa R2" was correctly split into "e-NORM 隔片 R2".
Hyperscan honors word boundaries.

The 47 % token cost is exactly why M4's prompt caching is worth doing.

## 5. M4 and M4+ — caching, cancel, single-instance

### 5.1 Anthropic prompt caching design

Goal: make the glossary-induced +47 % tokens disappear on repeated
runs by caching the static prefix.

Spec for Anthropic cache breakpoints:

```
Layer 1: system prompt (translation rules)       ← cache_control #1
Layer 2: language pair + domain hints            ← cache_control #2
Layer 3: glossary table + doc metadata           ← cache_control #3
Layer 4: current batch's paragraphs              ← not cached
```

Minimum cache block size is 1 024 tokens for Sonnet/Opus. Initial
`_SYSTEM_PROMPT_TEMPLATE` was 846 tokens — below threshold. Beefed up
to **1 392 tokens** (added placeholder rules, tag protection,
terminology consistency block, style guide). Verified via tiktoken
`cl100k_base` tokenizer.

Second breakpoint: split the BabelDOC-generated prompt on the sentinel
`## Here is the input:` (BabelDOC emits this literally before the
batch payload). Prefix cached, suffix not. Per-batch cache hits
possible if glossary matches stay stable across batches.

### 5.2 The Gaia / Anthropic auth adventure

User chose "path A" (Gaia's Anthropic proxy, since corporate
billing covers it). First translate through Anthropic hit 401 Invalid
API key — we hadn't yet learned about Gaia's auth scheme.

Debugging with `httpx.post()` directly on
`https://api.gaia.draeger.net/api/providers/anthropic/v1/messages`:

| Auth header | Result |
|---|---|
| `x-api-key: $GAIA_PAT` (Anthropic default) | 401 Invalid API key |
| `Authorization: Bearer $GAIA_PAT` (OpenAI-style) | **200 OK** |
| Both simultaneously | 401 |

**Fix**: `anthropic.Anthropic(auth_token=..., base_url=...)` uses
Bearer; `anthropic.Anthropic(api_key=..., base_url=...)` uses
`x-api-key`. Our translator now conditionally picks one based on
whether `base_url` is set.

### 5.3 The Gaia / prompt caching disappointment

Tested two identical `cache_control`-tagged calls against Gaia's
Anthropic proxy:

```
call 1: in=2240 out=10 cache_read=0 cache_write=0
call 2: in=2243 out=10 cache_read=0 cache_write=0
```

Conclusion: **Gaia strips `cache_control` before forwarding to
Anthropic** (or the response strips the cache stats on the way back).
Savings only show up against `api.anthropic.com` directly with a
personal Anthropic key.

The code is correct regardless. The UI cost panel honestly reports
"saved 0.0 %" when cache_read+write are both zero, which is what the
user would see under Gaia. This is documented in both roadmap.md and
the session memory.

### 5.4 UI cost panel

Added model price table (Opus 4.7: $15 / $75 per 1M in/out; Sonnet
4.6: $3 / $15; gpt-5.4 approximate $2.5 / $10). Compute:

```
actual = (fresh_in × price_in + cache_read × 0.1×price_in
        + cache_write × 1.25×price_in + out × price_out) / 1e6
without_cache = ((fresh_in + cache_read + cache_write) × price_in
               + out × price_out) / 1e6
saved_pct = (without_cache - actual) / without_cache × 100
```

Shown in the Result panel only when a price is known for the model.

### 5.5 Cancel — the journey

User asked for a Cancel button. This exposed three successive bugs.

**Version 1** (naive): add cancel_event to TranslateOptions, check it
in the `async for event in gen:` loop. Works only when BabelDOC is
emitting events — during the "Parse Page Layout" stage a single page
of ONNX inference can block for 30-60 s without any event. User waited
**13 minutes** for cancel to land.

**Version 2** (watchdog task): spawn an asyncio task that polls
`cancel_event.is_set()` every 200 ms and calls `gen.aclose()`.
Crashed with:

```
RuntimeError: aclose(): asynchronous generator is already running
```

Python forbids closing a generator while a concurrent task is still
awaiting a yield from it.

**Version 3** (task cancel): wrap the consumption loop in its own
`asyncio.Task`; the watchdog calls `consume_task.cancel()` instead of
touching the generator. `task.cancel()` injects `CancelledError` at
the next `await` point, which BabelDOC's `async_translate` catches and
uses to set its internal `cancel_event`, which in turn triggers its
executor thread to unwind. Verified on the 40-page Go programming
PDF:

```
15:05:06  requesting cancel of job-mosa9t6z-al2ap5...
15:05:06  Waiting for translation to finish...        ← CancelledError caught
15:05:06  Stage Parse Page Layout completed 8/40      ← pipeline halted
15:05:06  cleanup temp files
15:05:06  cancelled (job-mosa9t6z-al2ap5)             ← UI notified
```

All inside a single second.

### 5.6 Thread-safe RPC dispatch

Cancel RPC couldn't reach the sidecar while translate was running
(single-threaded dispatch blocked inside `translate()`). Fix: spawn
each RPC request on a daemon thread, synchronise writes via the
`FrameCodec`'s existing lock.

### 5.7 Single-instance lockout

User asked: "不允许再次启动，不管是带 GUI 还是不带". Added
`tauri-plugin-single-instance` (~2 minutes of incremental cargo
rebuild). Second launches now invoke the callback which focuses the
existing window and exit immediately. Cross-platform named mutex
under the hood.

### 5.8 Sidecar cleanup on exit

We'd seen orphan Python processes holding 2+ GB of memory after a
tauri dev session died. Added `RunEvent::ExitRequested / Exit`
handler that calls `Sidecar::shutdown()` (kills the child, closes
stdin). Tested: window close → Python child dies within a second.

## 6. M5 — PyInstaller packaging (spike)

### 6.1 Goal

End-user install path: one `.msi` double-click, no Python / Rust /
Node required. Tauri's `externalBin` mechanism bundles the Python
sidecar as a resource alongside `pdfepub-desktop.exe`.

### 6.2 Spike setup

- Installed PyInstaller 6.20.0 in the venv via
  `UV_HTTP_TIMEOUT=300 uv pip install pyinstaller`. First attempt
  failed at 30 s default timeout; corporate network slows things down.
- Wrote `scripts/sidecar_entry.py` — the entry script that becomes
  `pdfepub-sidecar.exe`. Calls `multiprocessing.freeze_support()`,
  sets `PDFEPUB_BUNDLE_DIR`, invokes `cli_main(["rpc"])`.
- Wrote `scripts/pdfepub-sidecar.spec` with:
  - `collect_submodules()` for dynamic-import heavy packages
    (babeldoc, tiktoken, tiktoken_ext, anthropic, openai, peewee,
    bitstring).
  - `collect_all()` for C-extension deps (onnxruntime, pymupdf,
    hyperscan, opencv_python_headless, shapely, skimage, cv2).
  - excludes for tkinter, matplotlib, IPython, pytest, pandas
    clipboard.

### 6.3 First build — basic RPC worked

```
$VENV_PY -m PyInstaller scripts/pdfepub-sidecar.spec --clean --noconfirm
```

Result: 464 MB `dist/pdfepub-sidecar/` onedir. Smoke test:

```python
# pinged the exe via stdin/stdout frames:
resp: {"jsonrpc":"2.0","id":1,"result":{"pong":true,"version":"0.1.0"}}
resp: {"jsonrpc":"2.0","id":2,"result":{"providers":["anthropic","openai"]}}
```

One hidden-import miss: `bitstring.bitstore_bitarray`. bitstring picks
its backend via `importlib.import_module()` at runtime, which
PyInstaller's static analysis can't follow. Added to the spec and
rebuilt.

### 6.4 Second build — real translate exposed the R3 pain point

Ran an actual translate on ANSI page 1. Translation itself worked
(10/10 LLM calls succeeded), but:

```
[15:31:12] Translation completed. Total: 10, Successful: 10, Fallback: 0
[15:32:14] WARNING Font subsetting timeout after 60 seconds, terminating
[15:34:15] WARNING PDF save with clean=True timeout after 120 seconds
[15:34:15] INFO    Falling back to save with clean=False
[15:36:15] WARNING PDF save with clean=True timeout after 120 seconds
[15:38:17] INFO    cleanup temp files
finish translate: cost: 319.8 s
TOTAL ELAPSED: 440 s (for 1 page — should be 30 s)
```

**Root cause**: BabelDOC uses `multiprocessing.Process(target=...)`
for font subsetting and PDF save. On Windows, `spawn` start method
re-launches `sys.executable` with special flags. In a PyInstaller
frozen build, `sys.executable` = our `pdfepub-sidecar.exe`, so the
spawn child becomes another JSON-RPC server waiting on stdin.
BabelDOC's parent side waits for `process.join(timeout=60)`, times
out, falls back to in-process work. **Total dead time per document:
~6 minutes.**

### 6.5 Fix: the `_InlineProcess` patch

Added to `sidecar_entry.py`:

```python
class _InlineProcess:
    """Replaces multiprocessing.Process in frozen mode. Runs the pickled
    target synchronously — BabelDOC's workers only do PyMuPDF work, so
    inline execution is safe and skips the 6 min spawn dead time."""
    def __init__(self, target, args=(), kwargs=None, **_):
        self._target, self._args, self._kwargs = target, args or (), kwargs or {}
        self._exitcode = None
    def start(self):
        try:
            self._target(*self._args, **self._kwargs)
            self._exitcode = 0
        except SystemExit as e:
            self._exitcode = e.code if isinstance(e.code, int) else 1
        except Exception:
            self._exitcode = 1
    def is_alive(self):     return self._exitcode is None
    def join(self, t=None): return
    def terminate(self):    return
    def kill(self):         return
    @property
    def exitcode(self):     return self._exitcode

def _patch_babeldoc_multiprocessing():
    from babeldoc.format.pdf.document_il.backend import pdf_creater as _pc
    _pc.Process = _InlineProcess

def _configure_runtime():
    if getattr(sys, "frozen", False):
        os.environ.setdefault("PDFEPUB_BUNDLE_DIR",
            getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)))
        _patch_babeldoc_multiprocessing()
```

Rebuilt. **Performance reverification was interrupted** (the user
stopped the background task to work on docs). This is the one loose
end from the session — the code is in place, the rebuild succeeded,
but we never recorded the final end-to-end time. Expected: ~30 s for
1 page, matching dev mode.

### 6.6 M5 remaining work

Documented in [`roadmap.md`](roadmap.md) §M5 as steps S3b-S7:

- S3b: re-run the 1-page translate against the patched exe and
  confirm the 6-min timeouts are gone.
- S4: wire `tauri.conf.json` to use `pdfepub-sidecar.exe` as
  externalBin in release builds while keeping the `python -m
  pdfepub_backend rpc` path for dev.
- S5: decide on an offline-assets strategy (bundle 119 MB vs
  first-run download with progress screen).
- S6: set `bundle.targets = ["msi"]`, proper icon, product metadata.
- S7: `npm run tauri build`, install the resulting MSI on a clean
  profile, translate ANSI once.

## 7. Documentation + git

Final session actions (after user asked):

1. Expanded `.gitignore` to cover `packages/backend/{build,dist}`,
   `apps/desktop/{node_modules,dist}`, `src-tauri/{target,gen}`,
   root-level `/*.pdf`, `out-*/`.
2. Wrote [`README.md`](../README.md) — product overview, layout,
   quickstart, CLI, provider table.
3. Wrote [`architecture.md`](architecture.md) — topology diagram,
   request lifecycle, module map, decision log.
4. Wrote [`roadmap.md`](roadmap.md) — M0-M4+ done, M5 in progress,
   future docx/xlsx/quality/distribution items.
5. Wrote this file.
6. `git init` on `master` (no config written — commit author supplied
   via `git -c user.name=... -c user.email=...`).
7. Pushed 69 files to `git@github.com:shamexln/pdfepub.git` (SSH auth
   already configured, confirmed with `Hi shamexln!`).

## 8. Key learnings for the next person touching this codebase

1. **Gaia's Anthropic proxy**: requires Bearer auth, strips
   cache_control. If you need real Anthropic caching, go direct with a
   personal key.
2. **Reasoning models (gpt-5.4, o1, o3)**: different parameter names
   (`max_completion_tokens` not `max_tokens`), no temperature,
   reasoning_effort at top level. Our `ReasoningOpenAITranslator`
   handles this by prefix match — extend `_REASONING_MODEL_PREFIXES`
   when new model families appear.
3. **PyInstaller + multiprocessing on Windows**: if the app calls
   `mp.Process(target=...)`, the spawn child becomes another copy of
   your frozen exe. Either wrap entry with `freeze_support()` *first*
   (PyInstaller's runtime hook does this automatically), or if the
   target does trivial work, monkey-patch `Process` with an inline
   runner. See `sidecar_entry._InlineProcess`.
4. **Async generator cancel in Python**: you **cannot** call
   `gen.aclose()` from a different task while another task is
   `await`-ing a yield from the same generator ("generator already
   running"). Use `task.cancel()` on the consuming task instead.
5. **Glossary is leverage**: a 2-entry glossary produced the same term
   consistency gain that `reasoning_effort=high` did, at a fraction of
   the cost. Always recommend users populate the glossary before
   reaching for reasoning.
6. **BabelDOC's pipeline**: the relevant hooks for us are
   `async_translate(config)` (events), `TranslationConfig(translator=
   ...)` (inject provider), `Glossary.from_csv(...)` (term tables),
   `BaseTranslator.do_translate / do_llm_translate` (provider API).
   Everything else can stay untouched.
7. **Cargo first-build is 34 minutes but incremental is 60 seconds**
   on this hardware. Warm target dir is worth preserving.
8. **Tauri v2 single-instance plugin** is a 5-line addition; there's
   no reason a production Tauri app shouldn't have it.
