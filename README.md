# pdfepub

Obsidian-style desktop application for bilingual PDF translation. Wraps the
open-source [BabelDOC](https://github.com/funstory-ai/BabelDOC) PDF pipeline
with a Tauri (Rust) + Vue 3 desktop shell, an independent Python sidecar, a
multi-provider LLM layer (OpenAI-compatible and Anthropic), a SQLite-backed
glossary / translation-memory store, and (optional) Anthropic prompt caching.

Output per translation:

- `*.zh.mono.pdf` — translated-only PDF (keeps the original page geometry).
- `*.zh.dual.pdf` — side-by-side bilingual PDF (original page + translated
  page, alternating).

A reference target of "46-page medical standard → bilingual PDF in under a
minute, with a 100 %-consistent term table across the whole document" was
used to drive the design.

## Repository layout

```
pdfepub/
├── apps/
│   └── desktop/                # Tauri v2 desktop app (Rust + Vue 3)
│       ├── src/                # Vue 3 + Vite frontend
│       │   ├── App.vue
│       │   └── components/
│       │       └── GlossaryPanel.vue
│       └── src-tauri/          # Rust side
│           ├── src/
│           │   ├── lib.rs
│           │   ├── sidecar.rs  # manages the Python sidecar + JSON-RPC
│           │   └── commands.rs
│           ├── Cargo.toml
│           └── tauri.conf.json
├── packages/
│   ├── backend/                # Python package, installable via uv pip -e
│   │   ├── src/pdfepub_backend/
│   │   │   ├── cli.py                 # `python -m pdfepub_backend ...`
│   │   │   ├── rpc/server.py          # stdio JSON-RPC 2.0 server
│   │   │   ├── providers/             # LLMProvider abstraction + registry
│   │   │   │   ├── base.py
│   │   │   │   ├── openai_provider.py
│   │   │   │   └── anthropic_provider.py
│   │   │   ├── translate/
│   │   │   │   └── babeldoc_adapter.py  # wraps BabelDOC's async_translate
│   │   │   └── storage/
│   │   │       ├── db.py              # SQLite schema (terms, tm, documents)
│   │   │       └── glossary.py        # CRUD + CSV import/export
│   │   ├── scripts/
│   │   │   ├── sidecar_entry.py       # PyInstaller entry point
│   │   │   └── pdfepub-sidecar.spec   # PyInstaller build spec
│   │   └── pyproject.toml
│   └── shared-schema/
│       └── schema/rpc-methods.json    # JSON-RPC contract between UI and sidecar
├── docs/
│   ├── decision-babeldoc.md           # Phase A evaluation of BabelDOC
│   ├── architecture.md                # system architecture / data flow
│   └── roadmap.md                     # milestone status + remaining work
├── .env.example
├── .gitignore
└── README.md
```

## Quick start (development)

Prerequisites: Windows 10/11, Visual Studio 2022 with the "Desktop development
with C++" workload (MSVC), Git Bash. The build scripts auto-install uv, Rust
and Node-side toolchains if missing.

```bash
# 1. Python backend — install uv, create a 3.11 venv, install BabelDOC + our backend
pip install --user uv
python -m uv venv .venv-babeldoc --python 3.11
python -m uv pip install --python .venv-babeldoc/Scripts/python.exe babeldoc
python -m uv pip install --python .venv-babeldoc/Scripts/python.exe -e packages/backend
.venv-babeldoc/Scripts/babeldoc.exe --warmup     # downloads ~120 MB of fonts + layout model

# 2. Frontend — Vue 3 + Vite
cd apps/desktop
npm install

# 3. Run the whole thing (Tauri auto-starts the Python sidecar)
npm run tauri dev
```

The Tauri window opens on port 5173 (Vite HMR) and the Rust shell spawns the
sidecar via stdio JSON-RPC.

## CLI usage (no UI, for scripting)

```bash
.venv-babeldoc/Scripts/python.exe -m pdfepub_backend translate \
    input.pdf ./out \
    --provider openai \
    --model gpt-5.4 \
    --base-url https://api.gaia.draeger.net/api/providers/openai \
    --api-key-env GAIA_PAT \
    --pages 1-3 \
    --reasoning-effort medium
```

## Provider support

Switchable at runtime via `providers/base.py::ProviderRegistry`:

| Provider key | Via                               | Key env var (default)  | Notes |
|--------------|-----------------------------------|------------------------|-------|
| `openai`     | OpenAI-compatible endpoint        | `GAIA_PAT`             | Works with the official API, Azure OpenAI, and corporate gateways such as Draeger Gaia. Reasoning models (`o1*`, `o3*`, `gpt-5*`) are handled by `ReasoningOpenAITranslator` which auto-switches to `max_completion_tokens` and top-level `reasoning_effort`. |
| `anthropic`  | `api.anthropic.com` or a gateway  | `ANTHROPIC_API_KEY`    | Layered `cache_control` on the system prompt (1 392 tokens, cached in full) plus the BabelDOC preamble prefix. When `base_url` is set, the SDK is switched to `auth_token=` (Bearer) to be compatible with gateways that reject the native `x-api-key` header. |

## License

(private — internal Draeger project)
