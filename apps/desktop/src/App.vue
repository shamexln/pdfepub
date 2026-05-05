<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref, computed, watch } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { listen, type UnlistenFn } from '@tauri-apps/api/event'
import { open as openDialog } from '@tauri-apps/plugin-dialog'
import GlossaryPanel from './components/GlossaryPanel.vue'

interface ProgressEvent {
  job_id: string
  type: string
  stage: string
  stage_progress?: number
  stage_current?: number
  stage_total?: number
  overall_progress?: number
}

interface TranslateResult {
  job_id: string
  mono_pdf?: string | null
  dual_pdf?: string | null
  total_tokens: number
  prompt_tokens: number
  completion_tokens: number
  cache_hit_prompt_tokens: number
  cache_creation_prompt_tokens: number
  seconds: number
  provider: string
  model: string
}

// Rough USD pricing per 1M tokens (update as rates change).
interface Pricing {
  in: number
  out: number
  cachedRead?: number
  cachedWrite?: number
}
const MODEL_PRICING: Record<string, Pricing> = {
  // Claude pricing: cached read ~10%, cached write ~125%
  'claude-opus-4-7':     { in: 15,   out: 75,  cachedRead: 1.5,   cachedWrite: 18.75 },
  'claude-sonnet-4-6':   { in: 3,    out: 15,  cachedRead: 0.3,   cachedWrite: 3.75 },
  'claude-haiku-4-5':    { in: 0.8,  out: 4,   cachedRead: 0.08,  cachedWrite: 1 },
  // OpenAI via Gaia (approximate public gpt-5 tier pricing; cached read ~50%)
  'gpt-5.4':             { in: 2.5,  out: 10,  cachedRead: 1.25 },
  'gpt-4o':              { in: 2.5,  out: 10,  cachedRead: 1.25 },
  'gpt-4o-mini':         { in: 0.15, out: 0.6, cachedRead: 0.075 },
}

function priceFor(model: string): Pricing {
  const key = model.toLowerCase()
  for (const k of Object.keys(MODEL_PRICING)) {
    if (key === k || key.startsWith(k)) return MODEL_PRICING[k]
  }
  return { in: 0, out: 0 }
}

function estimateCost(r: TranslateResult): { actual: number; withoutCache: number; savedPct: number } {
  const p = priceFor(r.model)
  if (!p.in) return { actual: 0, withoutCache: 0, savedPct: 0 }
  // Anthropic reports input_tokens as the non-cached portion; full billed input =
  // prompt + cache_read + cache_write. OpenAI reports full input in prompt_tokens
  // and cached_tokens as a subset — we approximate here by assuming the server
  // reports shapes consistently via our translator counters.
  const read = r.cache_hit_prompt_tokens
  const write = r.cache_creation_prompt_tokens
  const fresh = r.prompt_tokens
  const out = r.completion_tokens

  const cachedReadRate = p.cachedRead ?? p.in * 0.5
  const cachedWriteRate = p.cachedWrite ?? p.in
  const actual =
    (fresh * p.in + read * cachedReadRate + write * cachedWriteRate + out * p.out) / 1e6
  const withoutCache = ((fresh + read + write) * p.in + out * p.out) / 1e6
  const savedPct = withoutCache > 0 ? ((withoutCache - actual) / withoutCache) * 100 : 0
  return { actual, withoutCache, savedPct }
}

const defaultPython = 'C:\\project\\pdfepub\\.venv-babeldoc\\Scripts\\python.exe'
const pythonPath = ref(defaultPython)

// Per-provider defaults — Draeger Gaia gateway routes, unified auth via GAIA_PAT.
// Switching the Provider dropdown auto-fills these fields.
type ReasoningLevel = 'none' | 'low' | 'medium' | 'high'
interface ProviderDefaults {
  model: string
  baseUrl: string
  apiKeyEnv: string
  reasoningEffort: ReasoningLevel
  thinking: boolean
}
const PROVIDER_DEFAULTS: Record<string, ProviderDefaults> = {
  openai: {
    model: 'gpt-5.4',
    baseUrl: 'https://api.gaia.draeger.net/api/providers/openai',
    apiKeyEnv: 'GAIA_PAT',
    reasoningEffort: 'medium',
    thinking: false,
  },
  anthropic: {
    model: 'claude-opus-4-7',
    baseUrl: 'https://api.gaia.draeger.net/api/providers/anthropic',
    apiKeyEnv: 'GAIA_PAT',
    reasoningEffort: 'none', // Anthropic uses `thinking`, not reasoning_effort
    thinking: false,
  },
}

const providers = ref<string[]>([])
const selectedProvider = ref('openai')
const model = ref(PROVIDER_DEFAULTS.openai.model)
const baseUrl = ref(PROVIDER_DEFAULTS.openai.baseUrl)
const apiKeyEnv = ref(PROVIDER_DEFAULTS.openai.apiKeyEnv)
const reasoningEffort = ref<ReasoningLevel>(PROVIDER_DEFAULTS.openai.reasoningEffort)
const thinking = ref(PROVIDER_DEFAULTS.openai.thinking)

watch(selectedProvider, (next, prev) => {
  if (next === prev) return
  const d = PROVIDER_DEFAULTS[next]
  if (!d) return
  model.value = d.model
  baseUrl.value = d.baseUrl
  apiKeyEnv.value = d.apiKeyEnv
  reasoningEffort.value = d.reasoningEffort
  thinking.value = d.thinking
})

const inputPath = ref('')
const outputDir = ref('')
const langIn = ref('en')
const langOut = ref('zh')
const pages = ref('1-3')
const qps = ref(2)
const keepWatermark = ref(false)

const sidecarReady = ref(false)
const starting = ref(false)
const translating = ref(false)
const cancelling = ref(false)
const currentJobId = ref('')
const showGlossary = ref(false)
const progress = ref(0)
const currentStage = ref('')
const logLines = ref<string[]>([])
const result = ref<TranslateResult | null>(null)
const errorMsg = ref('')

const canTranslate = computed(
  () =>
    sidecarReady.value &&
    !translating.value &&
    !!inputPath.value &&
    !!outputDir.value &&
    !!model.value,
)

let unlisteners: UnlistenFn[] = []

function normalizePages(raw: string): string | null {
  const s = raw.trim().toLowerCase()
  if (!s || s === 'all' || s === '*') return null
  return raw.trim()
}

function log(msg: string) {
  const t = new Date().toLocaleTimeString()
  logLines.value.unshift(`[${t}] ${msg}`)
  if (logLines.value.length > 100) logLines.value.length = 100
}

async function startSidecar() {
  if (sidecarReady.value || starting.value) return
  starting.value = true
  errorMsg.value = ''
  try {
    await invoke('sidecar_start', { pythonPath: pythonPath.value })
    const pong = await invoke<{ pong: boolean; version: string }>('rpc_ping')
    log(`sidecar ready: pdfepub_backend v${pong.version}`)
    const p = await invoke<{ providers: string[] }>('rpc_list_providers')
    providers.value = p.providers
    sidecarReady.value = true
  } catch (e) {
    errorMsg.value = `Failed to start sidecar: ${e}`
    log(errorMsg.value)
  } finally {
    starting.value = false
  }
}

async function pickInput() {
  const picked = await openDialog({
    multiple: false,
    directory: false,
    filters: [{ name: 'PDF', extensions: ['pdf'] }],
  })
  if (typeof picked === 'string') inputPath.value = picked
}

async function pickOutput() {
  const picked = await openDialog({ multiple: false, directory: true })
  if (typeof picked === 'string') outputDir.value = picked
}

function makeJobId(): string {
  return `job-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`
}

async function startTranslate() {
  if (!canTranslate.value) return
  translating.value = true
  cancelling.value = false
  progress.value = 0
  currentStage.value = ''
  result.value = null
  errorMsg.value = ''
  currentJobId.value = makeJobId()
  log(
    `translate ${inputPath.value} -> ${outputDir.value} ` +
    `(${selectedProvider.value}/${model.value}, job=${currentJobId.value})`,
  )
  try {
    const params = {
      job_id: currentJobId.value,
      input_path: inputPath.value,
      output_dir: outputDir.value,
      provider: selectedProvider.value,
      model: model.value,
      base_url: baseUrl.value || null,
      api_key_env: apiKeyEnv.value || null,
      lang_in: langIn.value,
      lang_out: langOut.value,
      pages: normalizePages(pages.value),
      qps: qps.value,
      reasoning_effort: reasoningEffort.value === 'none' ? null : reasoningEffort.value,
      thinking: thinking.value,
      keep_watermark: keepWatermark.value,
      ignore_cache: true,
    }
    const res = await invoke<TranslateResult>('rpc_translate', { params })
    result.value = res
    progress.value = 100
    log(`done in ${res.seconds.toFixed(1)}s, tokens=${res.total_tokens}`)
  } catch (e) {
    const msg = String(e)
    if (msg.includes('cancelled:')) {
      log(`cancelled (${currentJobId.value})`)
    } else {
      errorMsg.value = `Translate failed: ${e}`
      log(errorMsg.value)
    }
  } finally {
    translating.value = false
    cancelling.value = false
    currentJobId.value = ''
  }
}

async function cancelTranslate() {
  if (!translating.value || !currentJobId.value || cancelling.value) return
  cancelling.value = true
  log(`requesting cancel of ${currentJobId.value}...`)
  try {
    const res = await invoke<{ cancelled: boolean }>('rpc_cancel', {
      jobId: currentJobId.value,
    })
    if (!res.cancelled) {
      log('sidecar had no active job with that id')
      cancelling.value = false
    }
    // else: we stay in cancelling state until the main translate rpc resolves
  } catch (e) {
    log(`cancel rpc failed: ${e}`)
    cancelling.value = false
  }
}

onMounted(async () => {
  unlisteners.push(
    await listen<ProgressEvent>('sidecar://progress', (evt) => {
      const p = evt.payload
      if (typeof p.overall_progress === 'number') progress.value = p.overall_progress
      if (p.stage) currentStage.value = p.stage
    }),
  )
  unlisteners.push(
    await listen<string>('sidecar-log', (evt) => {
      log(`[py] ${evt.payload}`)
    }),
  )
})

onBeforeUnmount(async () => {
  for (const u of unlisteners) u()
  try {
    await invoke('sidecar_stop')
  } catch {}
})
</script>

<template>
  <main class="container">
    <header>
      <h1>pdfepub</h1>
      <p class="subtitle">bilingual PDF translation · BabelDOC core</p>
    </header>

    <section class="card">
      <h2>Sidecar</h2>
      <div class="row">
        <label>Python path</label>
        <input v-model="pythonPath" class="grow" />
        <button @click="startSidecar" :disabled="sidecarReady || starting">
          {{ sidecarReady ? 'ready' : starting ? 'starting…' : 'start' }}
        </button>
      </div>
    </section>

    <section class="card">
      <h2>Files</h2>
      <div class="row">
        <label>Input PDF</label>
        <input v-model="inputPath" class="grow" placeholder="pick or paste path" />
        <button @click="pickInput">browse</button>
      </div>
      <div class="row">
        <label>Output dir</label>
        <input v-model="outputDir" class="grow" placeholder="pick or paste path" />
        <button @click="pickOutput">browse</button>
      </div>
    </section>

    <section class="card">
      <h2>Provider</h2>
      <div class="row">
        <label>Provider</label>
        <select v-model="selectedProvider">
          <option v-for="p in providers" :key="p" :value="p">{{ p }}</option>
          <option v-if="!providers.length" value="openai">openai</option>
          <option v-if="!providers.length" value="anthropic">anthropic</option>
        </select>
        <label>Model</label>
        <input v-model="model" class="grow" />
      </div>
      <div class="row">
        <label>Base URL</label>
        <input v-model="baseUrl" class="grow" placeholder="leave blank for provider default" />
      </div>
      <div class="row">
        <label>API key env</label>
        <input v-model="apiKeyEnv" placeholder="GAIA_PAT / ANTHROPIC_API_KEY" />
        <label>Reasoning</label>
        <select v-model="reasoningEffort">
          <option>none</option>
          <option>low</option>
          <option>medium</option>
          <option>high</option>
        </select>
        <label title="Anthropic extended thinking">
          <input type="checkbox" v-model="thinking" /> thinking
        </label>
      </div>
    </section>

    <section class="card">
      <h2>Options</h2>
      <div class="row">
        <label>Lang in</label>
        <input v-model="langIn" style="width: 60px" />
        <label>Lang out</label>
        <input v-model="langOut" style="width: 60px" />
        <label>Pages</label>
        <input v-model="pages" placeholder="1-3,5 or blank" style="width: 120px" />
        <label>QPS</label>
        <input v-model.number="qps" type="number" min="1" max="20" style="width: 60px" />
        <label><input type="checkbox" v-model="keepWatermark" /> watermark</label>
      </div>
    </section>

    <section class="card action">
      <button class="primary" @click="startTranslate" :disabled="!canTranslate">
        {{ translating ? 'translating…' : 'Translate' }}
      </button>
      <button
        v-if="translating"
        class="danger"
        @click="cancelTranslate"
        :disabled="cancelling"
      >
        {{ cancelling ? 'cancelling…' : 'Cancel' }}
      </button>
      <div class="progress">
        <div class="bar" :class="{ cancelling }" :style="{ width: progress + '%' }" />
        <span class="label">
          {{ cancelling ? 'cancelling…' : currentStage }} {{ progress.toFixed(1) }}%
        </span>
      </div>
    </section>

    <section class="card">
      <h2 @click="showGlossary = !showGlossary" style="cursor: pointer; user-select: none">
        Glossary
        <span style="color: #9ca3af; font-weight: 400; font-size: 12px">
          — {{ showGlossary ? 'hide' : 'show' }} (applied automatically to {{ langIn }} → {{ langOut }})
        </span>
      </h2>
      <GlossaryPanel v-if="showGlossary" :ready="sidecarReady" :lang-in="langIn" :lang-out="langOut" />
    </section>

    <section v-if="result" class="card result">
      <h2>Result</h2>
      <dl>
        <dt>Mono PDF</dt><dd>{{ result.mono_pdf ?? '-' }}</dd>
        <dt>Dual PDF</dt><dd>{{ result.dual_pdf ?? '-' }}</dd>
        <dt>Elapsed</dt><dd>{{ result.seconds.toFixed(1) }}s</dd>
        <dt>Model</dt><dd>{{ result.provider }} / {{ result.model }}</dd>
        <dt>Tokens</dt>
        <dd>
          total <b>{{ result.total_tokens }}</b>
          · fresh-in {{ result.prompt_tokens }}
          · out {{ result.completion_tokens }}
          <span v-if="result.cache_hit_prompt_tokens || result.cache_creation_prompt_tokens"
                style="color: #047857">
            · cache read {{ result.cache_hit_prompt_tokens }} · cache write {{ result.cache_creation_prompt_tokens }}
          </span>
        </dd>
        <template v-if="priceFor(result.model).in">
          <dt>Cost</dt>
          <dd>
            actual <b>${{ estimateCost(result).actual.toFixed(4) }}</b>
            <span style="color: #6b7280"> (vs ${{ estimateCost(result).withoutCache.toFixed(4) }} without cache)</span>
            <span v-if="estimateCost(result).savedPct > 0.5" style="color: #047857; margin-left: 8px">
              saved {{ estimateCost(result).savedPct.toFixed(1) }}%
            </span>
          </dd>
        </template>
      </dl>
    </section>

    <section v-if="errorMsg" class="card error">{{ errorMsg }}</section>

    <section class="card log">
      <h2>Log</h2>
      <pre>{{ logLines.join('\n') }}</pre>
    </section>
  </main>
</template>

<style>
* { box-sizing: border-box; }
body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; background: #f6f7f9; color: #222; }
.container { max-width: 960px; margin: 0 auto; padding: 20px; }
header h1 { margin: 0 0 4px; font-size: 24px; }
.subtitle { margin: 0 0 16px; color: #666; font-size: 13px; }
.card { background: #fff; border: 1px solid #e5e7eb; border-radius: 8px; padding: 14px 18px; margin-bottom: 14px; }
.card h2 { margin: 0 0 10px; font-size: 14px; font-weight: 600; color: #374151; }
.row { display: flex; gap: 10px; align-items: center; margin-bottom: 8px; flex-wrap: wrap; }
.row label { font-size: 12px; color: #4b5563; min-width: 72px; }
.row input, .row select { padding: 5px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 13px; }
.grow { flex: 1; min-width: 200px; }
button { padding: 6px 14px; border: 1px solid #d1d5db; background: #fff; border-radius: 4px; cursor: pointer; font-size: 13px; }
button:hover:not(:disabled) { background: #f3f4f6; }
button:disabled { opacity: 0.5; cursor: not-allowed; }
button.primary { background: #2563eb; color: #fff; border-color: #2563eb; font-weight: 600; padding: 8px 20px; }
button.primary:hover:not(:disabled) { background: #1d4ed8; }
button.danger { background: #fff; color: #b91c1c; border-color: #fecaca; font-weight: 500; padding: 8px 14px; }
button.danger:hover:not(:disabled) { background: #fef2f2; border-color: #fca5a5; }
.action { display: flex; gap: 16px; align-items: center; }
.progress { flex: 1; position: relative; height: 22px; background: #e5e7eb; border-radius: 11px; overflow: hidden; }
.progress .bar { height: 100%; background: linear-gradient(90deg, #3b82f6, #2563eb); transition: width 0.2s ease; }
.progress .bar.cancelling { background: linear-gradient(90deg, #9ca3af, #6b7280); }
.progress .label { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; font-size: 11px; color: #111; font-weight: 500; }
.result dl { display: grid; grid-template-columns: 120px 1fr; gap: 4px 14px; margin: 0; font-size: 13px; }
.result dt { color: #6b7280; }
.result dd { margin: 0; word-break: break-all; }
.error { background: #fef2f2; border-color: #fecaca; color: #991b1b; font-size: 13px; }
.log pre { background: #0f172a; color: #cbd5e1; padding: 10px 12px; border-radius: 4px; max-height: 220px; overflow: auto; font-size: 12px; white-space: pre-wrap; margin: 0; }
</style>
