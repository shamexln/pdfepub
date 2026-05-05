<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { open as openDialog } from '@tauri-apps/plugin-dialog'

interface Term {
  id: number | null
  source_text: string
  target_text: string
  source_lang: string
  target_lang: string
  case_sensitive: boolean
  scope: string
  notes: string | null
  created_at?: string | null
  updated_at?: string | null
}

const props = defineProps<{ ready: boolean; langIn: string; langOut: string }>()

const terms = ref<Term[]>([])
const filter = ref('')
const loading = ref(false)
const editing = ref<Term | null>(null)
const statusMsg = ref('')
const errorMsg = ref('')

function emptyTerm(): Term {
  return {
    id: null,
    source_text: '',
    target_text: '',
    source_lang: props.langIn,
    target_lang: props.langOut,
    case_sensitive: false,
    scope: 'global',
    notes: null,
  }
}

const filtered = computed(() => {
  const q = filter.value.trim().toLowerCase()
  if (!q) return terms.value
  return terms.value.filter(
    (t) =>
      t.source_text.toLowerCase().includes(q) ||
      t.target_text.toLowerCase().includes(q),
  )
})

async function rpc(method: string, params: unknown): Promise<any> {
  return await invoke('rpc_call', { method, params })
}

async function refresh() {
  if (!props.ready) return
  loading.value = true
  errorMsg.value = ''
  try {
    const res = await rpc('glossary_list', {
      source_lang: props.langIn,
      target_lang: props.langOut,
    })
    terms.value = res.terms
  } catch (e) {
    errorMsg.value = `list failed: ${e}`
  } finally {
    loading.value = false
  }
}

function startAdd() {
  editing.value = emptyTerm()
}

function startEdit(t: Term) {
  editing.value = { ...t }
}

async function save() {
  if (!editing.value) return
  const t = editing.value
  if (!t.source_text.trim() || !t.target_text.trim()) {
    errorMsg.value = 'source and target are required'
    return
  }
  try {
    const res = await rpc('glossary_upsert', t)
    statusMsg.value = `saved: ${res.term.source_text} → ${res.term.target_text}`
    editing.value = null
    await refresh()
  } catch (e) {
    errorMsg.value = `save failed: ${e}`
  }
}

async function remove(t: Term) {
  if (t.id == null) return
  if (!confirm(`Delete "${t.source_text}" → "${t.target_text}" ?`)) return
  try {
    await rpc('glossary_delete', { id: t.id })
    statusMsg.value = `deleted: ${t.source_text}`
    await refresh()
  } catch (e) {
    errorMsg.value = `delete failed: ${e}`
  }
}

async function importCsv() {
  const picked = await openDialog({
    multiple: false,
    directory: false,
    filters: [{ name: 'CSV', extensions: ['csv'] }],
  })
  if (typeof picked !== 'string') return
  try {
    const res = await rpc('glossary_import_csv', {
      path: picked,
      source_lang: props.langIn,
      target_lang: props.langOut,
      scope: 'global',
    })
    statusMsg.value = `imported ${res.imported} rows from CSV`
    await refresh()
  } catch (e) {
    errorMsg.value = `import failed: ${e}`
  }
}

onMounted(refresh)
defineExpose({ refresh })
</script>

<template>
  <div class="glossary">
    <div class="toolbar">
      <input v-model="filter" placeholder="filter…" class="grow" />
      <button @click="refresh" :disabled="!ready || loading">
        {{ loading ? '…' : 'refresh' }}
      </button>
      <button @click="startAdd" :disabled="!ready">+ add</button>
      <button @click="importCsv" :disabled="!ready">import CSV</button>
    </div>

    <div v-if="statusMsg" class="status">{{ statusMsg }}</div>
    <div v-if="errorMsg" class="err">{{ errorMsg }}</div>

    <table v-if="filtered.length" class="tbl">
      <thead>
        <tr>
          <th>source</th>
          <th>target</th>
          <th>scope</th>
          <th>notes</th>
          <th></th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="t in filtered" :key="t.id ?? t.source_text">
          <td>{{ t.source_text }}</td>
          <td>{{ t.target_text }}</td>
          <td class="mono">{{ t.scope }}</td>
          <td class="notes">{{ t.notes ?? '' }}</td>
          <td class="row-actions">
            <button @click="startEdit(t)">edit</button>
            <button @click="remove(t)">delete</button>
          </td>
        </tr>
      </tbody>
    </table>
    <div v-else class="empty">
      No terms yet for {{ langIn }} → {{ langOut }}. Add one or import a CSV.
    </div>

    <div v-if="editing" class="editor">
      <h3>{{ editing.id ? 'Edit term' : 'New term' }}</h3>
      <div class="row">
        <label>source</label>
        <input v-model="editing.source_text" class="grow" placeholder="e.g. Draeger" />
        <label>target</label>
        <input v-model="editing.target_text" class="grow" placeholder="e.g. Draeger (keep) / 德尔格" />
      </div>
      <div class="row">
        <label>source_lang</label>
        <input v-model="editing.source_lang" style="width: 70px" />
        <label>target_lang</label>
        <input v-model="editing.target_lang" style="width: 70px" />
        <label>scope</label>
        <input v-model="editing.scope" style="width: 120px" />
        <label><input type="checkbox" v-model="editing.case_sensitive" /> case</label>
      </div>
      <div class="row">
        <label>notes</label>
        <input v-model="editing.notes" class="grow" placeholder="optional" />
      </div>
      <div class="row" style="justify-content: flex-end">
        <button @click="editing = null">cancel</button>
        <button class="primary" @click="save">save</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.glossary { font-size: 13px; }
.toolbar { display: flex; gap: 8px; margin-bottom: 10px; align-items: center; }
.toolbar .grow { flex: 1; padding: 5px 8px; border: 1px solid #d1d5db; border-radius: 4px; }
.tbl { width: 100%; border-collapse: collapse; font-size: 12.5px; }
.tbl th, .tbl td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #f1f3f5; }
.tbl th { color: #6b7280; font-weight: 600; font-size: 11px; text-transform: uppercase; background: #fafbfc; position: sticky; top: 0; }
.tbl tbody tr:hover { background: #f8fafc; }
.mono { font-family: ui-monospace, Consolas, monospace; color: #6b7280; }
.notes { color: #6b7280; max-width: 240px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row-actions { text-align: right; white-space: nowrap; }
.row-actions button { margin-left: 6px; padding: 3px 8px; font-size: 11px; }
.empty { padding: 14px; text-align: center; color: #9ca3af; background: #fafbfc; border-radius: 4px; font-size: 12px; }
.editor { margin-top: 12px; padding: 12px 14px; background: #f9fafb; border: 1px solid #e5e7eb; border-radius: 6px; }
.editor h3 { margin: 0 0 8px; font-size: 13px; color: #374151; }
.editor .row { display: flex; gap: 8px; align-items: center; margin-bottom: 6px; flex-wrap: wrap; }
.editor .row label { font-size: 11px; color: #4b5563; min-width: 72px; }
.editor .row input[type='text'], .editor .row input:not([type]) { padding: 4px 8px; border: 1px solid #d1d5db; border-radius: 4px; font-size: 12.5px; }
.editor .row .grow { flex: 1; min-width: 140px; }
.editor button.primary { background: #2563eb; color: #fff; border-color: #2563eb; }
.status { padding: 6px 10px; background: #ecfdf5; color: #065f46; border-radius: 4px; font-size: 12px; margin-bottom: 8px; }
.err { padding: 6px 10px; background: #fef2f2; color: #991b1b; border-radius: 4px; font-size: 12px; margin-bottom: 8px; }
</style>
