import {
  Badge,
  Button,
  Codicon,
  COMPOSER_AREAS,
  ConfirmDialog,
  CopyButton,
  EmptyState,
  ErrorState,
  GlyphSpinner,
  Input,
  LogView,
  PALETTE_AREA,
  pluginSettingsHref,
  ROUTES_AREA,
  SearchField,
  SegmentedControl,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Separator,
  SIDEBAR_NAV_AREA,
  StatusDot,
  Tabs,
  TabsList,
  TabsTrigger,
  Textarea,
  Tip,
  atom,
  host,
  openPreview,
  useMutation,
  useQuery,
  useValue
} from '@hermes/plugin-sdk'
import { useEffect, useMemo, useState } from 'react'
import { Fragment, jsx, jsxs } from 'react/jsx-runtime'

const PLUGIN_ID = 'hindsight-daemon'
const VERSION = '__PLUGIN_VERSION__'
const ROUTE = '/hindsight'
const MUTED = { color: 'var(--ui-text-secondary)' }
const BORDER = { borderColor: 'var(--ui-stroke-secondary)' }
const SURFACE = { background: 'var(--ui-bg-secondary)', borderColor: 'var(--ui-stroke-secondary)' }
const PRESETS = [
  { value: 'hermes', label: 'Follow Hermes model (local-first)', description: 'Use the model Hermes last called - a /model switch inside a chat applies within about a minute.' },
  { value: 'ollama', label: 'Ollama (local :11434)', description: 'Local Ollama server on port 11434; the model list comes from Ollama itself.' },
  { value: 'unsloth', label: 'Unsloth Studio (local :8888)', description: 'Unsloth Studio gateway; the key is read from the unsloth provider entry in config.yaml.' },
  { value: 'lmstudio', label: 'LM Studio (local :1234)', description: 'LM Studio local server - load the model there and copy its model id.' },
  { value: 'llamacpp', label: 'llama.cpp (local GGUF server)', description: 'Hindsight downloads a GGUF model and runs its own llama.cpp server; no separate install needed.' },
  { value: 'litellm', label: 'LiteLLM proxy (local :4000)', description: 'Your own LiteLLM proxy - any model it routes to, spoken OpenAI-compatible.' },
  { value: 'custom', label: 'Custom OpenAI-compatible (local or remote)', description: 'Any OpenAI-compatible endpoint: base URL plus optional key env name.' },
  { value: 'openai', label: 'OpenAI API (optional cloud, gpt-6-luna)', description: 'OpenAI API with OPENAI_API_KEY in $HERMES_HOME/.env (default model: gpt-6-luna).' },
  { value: 'openai-responses', label: 'OpenAI Responses API (#3 reasoning + tools, gpt-6-luna)', description: 'OpenAI /v1/responses lane for reasoning models so reflect can combine reasoning effort with tool calls.' },
  { value: 'claude', label: 'Claude (optional Anthropic API key)', description: 'Anthropic API with a key from $HERMES_HOME/.env.' },
  { value: 'claude-code', label: 'Claude Code (optional subscription)', description: 'Rides your Claude Code subscription login - no API key.' },
  { value: 'openai-codex', label: 'OpenAI Codex CLI (optional subscription)', description: 'Rides your Codex CLI subscription login (gpt-5.6-luna).' },
  { value: 'antigravity', label: 'Antigravity / agy (optional subscription)', description: 'Hindsight 1.3.0 Antigravity subscription lane.' },
  { value: 'bedrock', label: 'AWS Bedrock (optional boto3 credentials)', description: 'AWS Bedrock - auth via your AWS credential chain (env vars, ~/.aws, instance role); no key in .env.' },
  { value: 'vertexai', label: 'Vertex AI (optional Google Cloud)', description: 'Google Vertex AI - auth via Application Default Credentials or a service-account key file.' }
]

function withQuery(path, params) {
  const search = new URLSearchParams()
  Object.entries(params || {}).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== '') search.set(k, String(v))
  })
  const q = search.toString()
  return q ? `${path}?${q}` : path
}

function createApi(ctx) {
  const call = (path, params, timeoutMs = 30_000) => ctx.rest(withQuery(path, params), { timeoutMs })
  return {
    status: () => call('/status', null, 30_000),
    ensure: () => call('/ensure', null, 240_000),
    daemon: action => call(`/daemon/${action}`, null, 240_000),
    models: params => call('/models', params, 15_000),
    applyModel: params => {
      // Unlike the generic call(), empty strings are sent: clearing e.g. the Vertex
      // service-account path must reach the backend as "" (=> reset to default).
      const search = new URLSearchParams()
      Object.entries(params || {}).forEach(([k, v]) => { if (v !== undefined && v !== null) search.set(k, String(v)) })
      return ctx.rest(`/model/apply?${search}`, { timeoutMs: 240_000 })
    },
    smokeModel: params => call('/model/smoke', params, 90_000),
    settings: params => {
      // Preserve empty strings so clearing an optional numeric/string knob (e.g. per-op concurrency
      // or token budget) reaches the backend as "" and resets to None/default.
      const search = new URLSearchParams()
      Object.entries(params || {}).forEach(([k, v]) => { if (v !== undefined && v !== null) search.set(k, String(v)) })
      return ctx.rest(`/settings?${search}`, { timeoutMs: 30_000 })
    },
    envSet: params => call('/env', params, 30_000),
    envCreate: () => call('/env/create', null, 1_800_000),
    uiStart: () => call('/ui/start', null, 240_000),
    uiStop: () => call('/ui/stop', null, 30_000),
    insights: params => call('/insights', params, 90_000),
    insightsDismissFailed: params => ctx.rest(withQuery('/insights/failed/dismiss', params), { method: 'POST', timeoutMs: 180_000 }),
    insightsRestoreFailed: params => ctx.rest(withQuery('/insights/failed/restore', params), { method: 'POST', timeoutMs: 30_000 }),
    usage: params => call('/usage', params, 30_000),
    traces: params => call('/traces', params, 30_000),
    logsClear: params => ctx.rest(withQuery('/logs/clear', params), { method: 'POST', timeoutMs: 30_000 }),
    insightAction: (kind, params) => ctx.rest(withQuery(`/insights/${kind}`, params), { method: 'POST', timeoutMs: 90_000 }),
    tasks: body => ctx.rest('/tasks', { method: 'POST', body, timeoutMs: 240_000 }),
    failover: body => ctx.rest('/failover', { method: 'POST', body, timeoutMs: 240_000 }),
    reembed: params => ctx.rest(withQuery('/reembed', params), { method: 'POST', timeoutMs: 1_800_000 }),
    bank: params => call('/bank', params, 30_000),
    bankSave: (body, params) => ctx.rest(withQuery('/bank', params), { method: 'POST', body, timeoutMs: 30_000 }),
    bankDryRun: (body, params) => ctx.rest(withQuery('/bank/dry-run', params), { method: 'POST', body, timeoutMs: 120_000 }),
    directive: (action, body, params) => ctx.rest(withQuery(`/bank/directives/${action}`, params), { method: 'POST', body, timeoutMs: 30_000 }),
    logs: params => call('/logs', params, 30_000),
    versions: () => call('/versions', null, 60_000),
    versionDiff: params => call('/versions/diff', params, 60_000),
    versionAction: (action, params) => ctx.rest(withQuery(`/versions/${action}`, params), { method: 'POST', timeoutMs: 1_800_000 }),
    memoryStatus: () => call('/memory/status', null, 15_000),
    memoryRetain: body => ctx.rest('/memory/retain', { method: 'POST', body, timeoutMs: 45_000 }),
    memoryRecall: body => ctx.rest('/memory/recall', { method: 'POST', body, timeoutMs: 100_000 })
  }
}

const OTHER = '__other__'

function modelOptions(groups, preset) {
  if (!groups) return []
  return (
    preset === 'ollama' ? groups.ollama
    : preset === 'unsloth' ? groups.unsloth
    : preset === 'lmstudio' ? groups.lmstudio
    : preset === 'litellm' ? groups.litellm
    : preset === 'custom' ? groups.custom
    : []
  ) || []
}

// Dropdown of the models Hermes knows for this source, with "Other…" for typing a name.
// Sources without a model list (Claude) stay a text field.
function ModelPicker({ options, value, onChange, placeholder }) {
  const [typing, setTyping] = useState(false)
  if (!options.length) return jsx(Input, { value, placeholder: placeholder || 'model name', onChange: e => onChange(e.target.value) })
  const listed = options.includes(value)
  const other = typing || (Boolean(value) && !listed)
  return jsxs(Fragment, {
    children: [
      jsx(NativeSelect, {
        value: other ? OTHER : value || '',
        onValueChange: v => {
          if (v === OTHER) { setTyping(true); if (listed) onChange('') } else { setTyping(false); onChange(v) }
        },
        options: [...options.map(m => ({ value: m, label: m })), { value: OTHER, label: 'Other (type a name)…' }]
      }),
      other ? jsx(Input, { value, placeholder: placeholder || 'model name', onChange: e => onChange(e.target.value) }) : null
    ]
  })
}

const FOLLOW = 'follow'
const TASK_SOURCES = [{ value: FOLLOW, label: 'Same as Memory LLM' }, ...PRESETS.filter(p => p.value !== 'hermes')]

function taskForm(rows) {
  return Object.fromEntries(rows.map(r => [r.task, { source: r.mode === 'pinned' ? r.preset : FOLLOW, model: r.model || '', base_url: r.base_url || '' }]))
}

function TaskLlmCard({ api, status, onDone }) {
  const rows = status?.task_llms || []
  const models = useQuery({ queryKey: [PLUGIN_ID, 'models'], queryFn: () => api.models(), staleTime: 5_000 })
  const groups = models.data?.groups || {}
  const [form, setForm] = useState(() => taskForm(rows))
  useEffect(() => { setForm(taskForm(rows)) }, [JSON.stringify(rows)])
  const save = useMutation({
    mutationFn: async () => {
      const body = Object.fromEntries(Object.entries(form).map(([task, f]) => [task,
        f.source === FOLLOW ? { mode: 'follow' } : { mode: 'pinned', preset: f.source, model: f.model, base_url: f.base_url }]))
      try { return await api.tasks(body) } finally { onDone() }
    }
  })
  const set = (task, patch) => setForm(prev => ({ ...prev, [task]: { ...prev[task], ...patch } }))
  const pinnedCount = rows.filter(r => r.mode === 'pinned').length

  return jsx(Card, {
    title: 'Per-task memory models',
    subtitle: 'Pin specific memory operations to a dedicated model or let them follow your primary Memory LLM.',
    icon: 'symbol-property',
    aside: jsxs('div', {
      className: 'flex flex-wrap items-center gap-1.5',
      children: [
        jsx(Tip, {
          label: 'Re-query live /v1/models catalogs from Unsloth Studio, Ollama, LM Studio, LiteLLM, and custom endpoints.',
          children: jsx(Button, {
            size: 'sm',
            variant: 'ghost',
            disabled: models.isFetching,
            onClick: () => models.refetch(),
            children: jsxs('span', {
              className: 'inline-flex items-center gap-1 text-xs',
              children: [
                models.isFetching ? jsx(GlyphSpinner, {}) : jsx(Codicon, { name: 'refresh', size: '0.75rem' }),
                'Refresh models'
              ]
            })
          })
        }),
        jsx(Badge, { variant: 'outline', children: pinnedCount ? `${pinnedCount} pinned` : 'All use Memory LLM' })
      ]
    }),
    children: jsxs(Fragment, {
      children: [
        jsx('p', {
          className: 'text-xs',
          style: MUTED,
          children: 'Each memory task uses the Memory LLM above unless you change it here, so when the Memory LLM follows the Hermes model, so do these. Pin a task to keep it on a steady model of its own.'
        }),
        ...rows.map(r => {
          const f = form[r.task] || { source: FOLLOW, model: '', base_url: '' }
          return jsxs('div', {
            className: 'flex flex-wrap items-end gap-3 border-t pt-3',
            style: BORDER,
            children: [
              jsxs('div', {
                className: 'min-w-[12rem] flex-1',
                children: [
                  jsx('div', { className: 'text-sm font-medium', children: r.task.replace(/_/g, ' ') }),
                  jsx('div', { className: 'text-xs', style: MUTED, children: r.label }),
                  jsx('div', { className: 'text-xs font-mono', style: MUTED, children: `now: ${r.uses}` })
                ]
              }),
              jsx(Field, { label: 'Source', hint: 'Follow = same model as the Memory LLM right now; pinned = always this preset, even when the Memory LLM changes.', children: jsx(NativeSelect, { value: f.source, onValueChange: v => set(r.task, { source: v }), options: TASK_SOURCES }) }),
              f.source !== FOLLOW ? jsx(Field, {
                label: 'Model',
                hint: 'Fixed model id this task always uses.',
                children: jsx(ModelPicker, { options: modelOptions(groups, f.source), value: f.model, onChange: m => set(r.task, { model: m }) })
              }) : null,
              ['ollama', 'unsloth', 'lmstudio', 'litellm', 'custom'].includes(f.source)
                ? jsx(Field, { label: 'Base URL (optional)', hint: 'Only for endpoints that need a custom address.', children: jsx(Input, { value: f.base_url, placeholder: f.source === 'unsloth' ? 'http://localhost:8888/v1' : f.source === 'lmstudio' ? 'http://localhost:1234/v1' : f.source === 'litellm' ? 'http://localhost:4000/v1' : 'http://localhost:11434', onChange: e => set(r.task, { base_url: e.target.value }) }) })
                : null
            ]
          }, r.task)
        }),
        jsx(Button, { disabled: save.isPending, onClick: () => save.mutate(), children: 'Save & restart daemon' }),
        jsx(ActionResult, { mutation: save })
      ]
    })
  })
}

const DISPOSITION = [
  ['disposition_skepticism', 'Skepticism', 'How much evidence reflect wants before believing something'],
  ['disposition_literalism', 'Literalism', 'How literally reflect reads questions and facts'],
  ['disposition_empathy', 'Empathy', 'How much reflect weighs feelings and context']
]
const DEFENSE_OPTIONS = [
  { value: 'off', label: 'Off', description: 'Store conversations as-is.' },
  { value: 'redact', label: 'Redact secrets (store with [REDACTED])', description: 'Replace detected secrets with [REDACTED] and store the rest.' },
  { value: 'block', label: 'Block (drop anything containing a secret)', description: 'Drop any conversation that contains a secret.' }
]
const LEVELS = [{ value: '', label: 'Default (3)', description: 'Hindsight default intensity (3).' }, ...[1, 2, 3, 4, 5].map(n => ({ value: String(n), label: String(n) }))]
const YES_NO = [{ value: 'true', label: 'On' }, { value: 'false', label: 'Off' }]
const TRI_BOOL = [
  { value: '', label: 'Default (inherit server)', description: 'Use Hindsight server default.' },
  { value: 'true', label: 'On', description: 'Explicitly enabled for this bank.' },
  { value: 'false', label: 'Off', description: 'Explicitly disabled for this bank.' }
]
const COMMON_DEFENSE_EXCLUDES = [
  { id: 'jwt', label: 'jwt (JSON Web Tokens)' },
  { id: 'credit_card', label: 'credit_card (Luhn numbers)' },
  { id: 'ssn_us', label: 'ssn_us (US SSN patterns)' },
  { id: 'db_url_postgres', label: 'db_url_postgres' },
  { id: 'db_url_mysql', label: 'db_url_mysql' },
  { id: 'db_url_mongodb', label: 'db_url_mongodb' },
  { id: 'private_key_pem', label: 'private_key_pem' },
  { id: 'github_token', label: 'github_token' },
  { id: 'openai_key', label: 'openai_key' },
  { id: 'anthropic_key', label: 'anthropic_key' },
  { id: 'hindsight_key', label: 'hindsight_key (1.3.2)' },
  { id: 'aws_access_key', label: 'aws_access_key' }
]

function BankCard({ api, running }) {
  const [bank, setBank] = useState('')
  const q = useQuery({ queryKey: [PLUGIN_ID, 'bank', bank], queryFn: () => api.bank({ bank: bank || undefined }), enabled: Boolean(running), refetchOnWindowFocus: false })
  const d = q.data
  const bankForm = data => data?.ok ? {
    ...data.values,
    memory_defense_action: data.memory_defense?.action || 'off',
    memory_defense_exclude: Array.isArray(data.memory_defense?.exclude) ? data.memory_defense.exclude : []
  } : {}
  const [form, setForm] = useState(() => bankForm(d))
  const [draft, setDraft] = useState({ name: '', content: '', priority: '0', tags: '' })
  const [confirmDelete, setConfirmDelete] = useState(null)
  const [showAllPatterns, setShowAllPatterns] = useState(false)
  const [showDryRun, setShowDryRun] = useState(false)
  const [sampleText, setSampleText] = useState('We switched our local Hindsight setup to hindsight-ai/hs-rerank-1 and configured Ollama on port 11434 as automatic failover when Unsloth Studio on port 8888 is offline.')
  const [sampleContext, setSampleContext] = useState('')
  useEffect(() => {
    if (!d?.banks?.length) return
    const preferred = d.banks.includes(d.bank_id) ? d.bank_id : d.banks[0]
    if (!d.banks.includes(bank)) setBank(preferred)
  }, [d?.banks?.join('|'), d?.bank_id, bank])
  useEffect(() => { if (d?.ok) setForm(bankForm(d)) }, [q.dataUpdatedAt])
  const save = useMutation({
    mutationFn: async () => {
      const base = bankForm(d)
      const body = {}
      Object.entries(form).forEach(([k, v]) => {
        if (k === 'memory_defense_action' || k === 'memory_defense_exclude') return
        if (String(v ?? '') !== String(base[k] ?? '')) body[k] = v
      })
      const curAction = form.memory_defense_action || 'off'
      const curExcl = [...(form.memory_defense_exclude || [])].sort()
      const baseExcl = [...(base.memory_defense_exclude || [])].sort()
      if (curAction !== base.memory_defense_action || JSON.stringify(curExcl) !== JSON.stringify(baseExcl)) {
        body.memory_defense = { action: curAction, exclude: curExcl }
      }
      const r = await api.bankSave(body, { bank: bank || undefined })
      await q.refetch()
      return r
    }
  })
  const dryRun = useMutation({
    mutationFn: async () => api.bankDryRun({
      content: sampleText,
      context: sampleContext || undefined,
      retain_mission: form.retain_mission ?? '',
      retain_extraction_mode: form.retain_extraction_mode || 'concise',
      retain_custom_instructions: form.retain_extraction_mode === 'custom' ? (form.retain_custom_instructions ?? '') : undefined,
      retain_chunk_size: form.retain_chunk_size || undefined
    }, { bank: bank || undefined })
  })
  const directive = useMutation({
    mutationFn: async ({ action, id, body }) => {
      const r = await api.directive(action, body || {}, { bank: bank || undefined, id })
      await q.refetch()
      if (action === 'create' && r?.ok !== false) setDraft({ name: '', content: '', priority: '0', tags: '' })
      return r
    }
  })
  const set = (key, value) => setForm(prev => ({ ...prev, [key]: value }))
  const toggleExclude = pattern => {
    const cur = new Set(form.memory_defense_exclude || [])
    if (cur.has(pattern)) cur.delete(pattern)
    else cur.add(pattern)
    set('memory_defense_exclude', [...cur].sort())
  }
  const overridden = new Set(d?.overridden || [])
  const label = (key, text) => overridden.has(key) ? `${text} · customised` : text
  const allPatterns = d?.defense_patterns || COMMON_DEFENSE_EXCLUDES.map(x => x.id)
  const excludedSet = new Set(form.memory_defense_exclude || [])

  return jsx(Card, {
    title: 'Bank behaviour & Memory Defense',
    subtitle: 'Configure missions, extraction rules, sensitive-data pattern exclusions, and scoped reflect directives.',
    icon: 'shield',
    aside: d?.banks?.length ? jsx(NativeSelect, {
      value: bank || d.bank_id,
      onValueChange: setBank,
      options: d.banks.map(id => ({ value: id, label: id }))
    }) : d?.bank_id ? jsx(Badge, { variant: 'outline', children: `bank: ${d.bank_id}` }) : null,
    children: !running ? jsx(EmptyState, { title: 'Start the daemon to edit bank settings.' })
      : q.isLoading ? jsx(GlyphSpinner, {})
      : q.error || d?.ok === false ? jsx(ErrorState, { title: 'Could not load bank settings', description: message(q.error) || d?.error })
      : jsxs(Fragment, {
        children: [
          jsxs('div', {
            className: 'space-y-3 rounded-md border p-3',
            style: BORDER,
            children: [
              jsxs('div', {
                className: 'flex flex-wrap items-center justify-between gap-2',
                children: [
                  jsx('h4', { className: 'text-sm font-semibold', children: label('memory_defense', 'Memory Defense (1.3.0+ pattern exclusions)') }),
                  excludedSet.size > 0 && form.memory_defense_action !== 'off'
                    ? jsx(Badge, { variant: 'outline', children: `${excludedSet.size} pattern${excludedSet.size === 1 ? '' : 's'} excluded` })
                    : null
                ]
              }),
              jsx(Field, { label: 'Secrets & personal data in conversations', hint: 'What to do when Memory Defense finds a secret in a stored conversation.', children: jsx(NativeSelect, { value: form.memory_defense_action || 'off', onValueChange: v => set('memory_defense_action', v), options: DEFENSE_OPTIONS }) }),
              jsx('p', {
                className: 'text-xs',
                style: MUTED,
                children: 'Screens every stored conversation for API keys (OpenAI, Anthropic, GitHub, AWS, Stripe, Slack, Hindsight…), database URLs with passwords, private keys, JWTs, card numbers and US SSNs. Applies to new conversations only.'
              }),
              form.memory_defense_action && form.memory_defense_action !== 'off' ? jsxs('div', {
                className: 'space-y-2 border-t pt-2',
                style: BORDER,
                children: [
                  jsxs('div', {
                    className: 'flex flex-wrap items-center justify-between gap-2',
                    children: [
                      jsx('span', { className: 'text-xs font-medium', style: MUTED, children: 'Pattern exclusions (click to skip noisy detectors while keeping Memory Defense active):' }),
                      jsx('button', {
                        type: 'button',
                        className: 'text-xs underline',
                        style: MUTED,
                        onClick: () => setShowAllPatterns(v => !v),
                        children: showAllPatterns ? 'Show common only' : `Show all ${allPatterns.length} detectors`
                      })
                    ]
                  }),
                  jsx('div', {
                    className: 'flex flex-wrap gap-1.5',
                    children: (showAllPatterns ? allPatterns.map(id => ({ id, label: id })) : COMMON_DEFENSE_EXCLUDES).map(item => {
                      const active = excludedSet.has(item.id)
                      return jsx('button', {
                        type: 'button',
                        onClick: () => toggleExclude(item.id),
                        className: 'rounded border px-2 py-0.5 text-xs font-mono transition-colors',
                        style: active
                          ? { borderColor: '#f59e0b', background: 'rgba(245, 158, 11, 0.14)', color: 'var(--ui-text-primary)' }
                          : { ...BORDER, ...MUTED },
                        title: active ? `Excluded from ${form.memory_defense_action} - click to re-enable detection` : `Active - click to exclude ${item.id} from ${form.memory_defense_action}`,
                        children: `${active ? '⊘ ' : ''}${item.label}`
                      }, item.id)
                    })
                  })
                ]
              }) : null
            ]
          }),
          jsxs('div', {
            className: 'grid gap-3 md:grid-cols-2',
            children: [
              jsx(Field, {
                label: label('reflect_mission', 'Reflect mission - who this memory serves and what matters'),
                hint: 'Guides how Hindsight reflects on stored memories when answering questions - e.g. your role, priorities, and what kind of answers matter most.',
                children: jsx(Textarea, { rows: 3, value: form.reflect_mission ?? '', onChange: e => set('reflect_mission', e.target.value), placeholder: 'e.g. A coding assistant for my projects; prefer concrete technical facts.' })
              }),
              jsx(Field, {
                label: label('retain_mission', 'Retain mission - what to extract from conversations'),
                hint: 'Guides the fact extractor during retain so it focuses on the facts, preferences, and project details you care about keeping.',
                children: jsx(Textarea, { rows: 3, value: form.retain_mission ?? '', onChange: e => set('retain_mission', e.target.value), placeholder: 'e.g. Focus on decisions, preferences, project setup and fixes.' })
              }),
              jsx(Field, {
                label: label('observations_mission', 'Observations mission - how facts are merged'),
                hint: 'Guides background consolidation when Hindsight merges individual raw facts into higher-level synthesized observations.',
                children: jsx(Textarea, { rows: 3, value: form.observations_mission ?? '', onChange: e => set('observations_mission', e.target.value) })
              }),
              jsxs('div', {
                className: 'space-y-3',
                children: [
                  jsx(Field, {
                    label: label('retain_extraction_mode', 'Extraction mode'),
                    hint: 'Concise extracts fewer, denser facts; verbose captures more detail; verbatim preserves exact wording; custom uses your own instructions below.',
                    children: jsx(NativeSelect, { value: form.retain_extraction_mode || 'concise', onValueChange: v => set('retain_extraction_mode', v), options: (d?.extraction_modes || []).map(m => ({ value: m, label: m })) })
                  }),
                  form.retain_extraction_mode === 'custom'
                    ? jsx(Field, {
                      label: label('retain_custom_instructions', 'Custom extraction instructions'),
                      hint: 'Custom prompt instructions used by the extractor when Extraction mode is set to "custom".',
                      children: jsx(Textarea, { rows: 3, value: form.retain_custom_instructions ?? '', onChange: e => set('retain_custom_instructions', e.target.value) })
                    })
                    : null,
                  jsx(Field, {
                    label: label('retain_chunk_size', 'Retain chunk size (chars)'),
                    hint: 'Maximum characters per chunk during fact extraction (200-32000; empty = server default 3000).',
                    children: jsx(Input, { type: 'number', min: 200, max: 32000, value: form.retain_chunk_size ?? '', placeholder: '3000 (default)', onChange: e => set('retain_chunk_size', e.target.value === '' ? null : Number(e.target.value)) })
                  }),
                  jsxs('div', {
                    className: 'grid grid-cols-1 gap-2 sm:grid-cols-2',
                    children: [
                      jsx(Field, {
                        label: label('retain_max_completion_tokens', 'Retain max output tokens (#10)'),
                        hint: 'Maximum completion tokens per retain extraction call (256-128000; empty = default 64000).',
                        children: jsx(Input, { type: 'number', min: 256, max: 128000, value: form.retain_max_completion_tokens ?? '', placeholder: '64000 (default)', onChange: e => set('retain_max_completion_tokens', e.target.value === '' ? null : Number(e.target.value)) })
                      }),
                      jsx(Field, {
                        label: label('consolidation_max_tokens', 'Consolidation max tokens (#10)'),
                        hint: 'Maximum output tokens when merging facts into observations (256-128000; empty = default 4096).',
                        children: jsx(Input, { type: 'number', min: 256, max: 128000, value: form.consolidation_max_tokens ?? '', placeholder: '4096 (default)', onChange: e => set('consolidation_max_tokens', e.target.value === '' ? null : Number(e.target.value)) })
                      })
                    ]
                  })
                ]
              })
            ]
          }),
          jsxs('div', {
            className: 'flex flex-wrap gap-3',
            children: [
              ...DISPOSITION.map(([key, text, help]) => jsx(Field, {
                label: label(key, `${text} (1-5)`),
                hint: `${help} (1 = lowest, 3 = Hindsight default, 5 = highest).`,
                children: jsxs(Fragment, {
                  children: [
                    jsx(NativeSelect, { value: form[key] == null ? '' : String(form[key]), onValueChange: v => set(key, v === '' ? null : Number(v)), options: LEVELS }),
                    jsx('span', { className: 'text-xs', style: MUTED, children: help })
                  ]
                })
              }, key)),
              jsx(Field, { label: label('enable_observations', 'Observations'), hint: 'Extract standalone observations from stored memories.', children: jsx(NativeSelect, { value: String(form.enable_observations ?? true), onValueChange: v => set('enable_observations', v === 'true'), options: YES_NO }) }),
              jsx(Field, { label: label('enable_auto_consolidation', 'Auto consolidation'), hint: 'Merge new facts into existing observations in the background.', children: jsx(NativeSelect, { value: String(form.enable_auto_consolidation ?? true), onValueChange: v => set('enable_auto_consolidation', v === 'true'), options: YES_NO }) })
            ]
          }),
          jsxs('div', {
            className: 'space-y-3 rounded-md border p-3',
            style: BORDER,
            children: [
              jsx('h4', { className: 'text-sm font-semibold', children: 'Per-bank recall & MCP overrides (1.2.1-1.3.0)' }),
              jsxs('div', {
                className: 'flex flex-wrap gap-3',
                children: [
                  jsx(Field, {
                    label: label('enable_reranking', 'Bank reranking override'),
                    hint: 'Override the server-wide reranking setting for this bank.',
                    children: jsx(NativeSelect, {
                      value: form.enable_reranking == null ? '' : String(form.enable_reranking),
                      onValueChange: v => set('enable_reranking', v === '' ? null : v === 'true'),
                      options: TRI_BOOL
                    })
                  }),
                  jsx(Field, {
                    label: label('recall_decision_model_prune', 'Decision-model recall prune (1.2.1)'),
                    hint: 'When a decision model (hs-decide-1-flash) is configured, drop irrelevant recall hits before returning.',
                    children: jsx(NativeSelect, {
                      value: form.recall_decision_model_prune == null ? '' : String(form.recall_decision_model_prune),
                      onValueChange: v => set('recall_decision_model_prune', v === '' ? null : v === 'true'),
                      options: TRI_BOOL
                    })
                  }),
                  jsx(Field, {
                    label: label('recall_decision_model_dedup', 'Decision-model recall dedup (1.2.1)'),
                    hint: 'When a decision model (hs-decide-1-flash) is configured, collapse near-duplicate recall hits.',
                    children: jsx(NativeSelect, {
                      value: form.recall_decision_model_dedup == null ? '' : String(form.recall_decision_model_dedup),
                      onValueChange: v => set('recall_decision_model_dedup', v === '' ? null : v === 'true'),
                      options: TRI_BOOL
                    })
                  })
                ]
              }),
              jsx(Field, {
                label: label('mcp_server_instructions', 'Per-bank MCP instructions (1.3.0)'),
                hint: 'Additional instructions returned to MCP clients when connected to this bank (up to 4,000 chars).',
                children: jsx(Textarea, {
                  rows: 2,
                  value: form.mcp_server_instructions ?? '',
                  onChange: e => set('mcp_server_instructions', e.target.value),
                  placeholder: 'Optional guidance exposed to MCP tools querying this bank…'
                })
              })
            ]
          }),
          jsx('p', { className: 'text-xs', style: MUTED, children: 'Missions and disposition shape reflect; extraction settings shape what gets stored. Clear a mission or pick "Default" to go back to Hindsight\'s default.' }),
          jsxs('div', {
            className: 'flex flex-wrap items-center gap-2',
            children: [
              jsx(Button, { disabled: save.isPending, onClick: () => save.mutate(), children: 'Save bank settings' }),
              jsx(Button, {
                variant: 'secondary',
                onClick: () => setShowDryRun(v => !v),
                children: showDryRun ? 'Hide extraction preview' : 'Preview extraction (dry run)'
              })
            ]
          }),
          jsx(ActionResult, { mutation: save }),

          showDryRun ? jsxs('div', {
            className: 'space-y-3 rounded-md border p-3',
            style: BORDER,
            children: [
              jsxs('div', {
                className: 'flex flex-wrap items-center justify-between gap-2',
                children: [
                  jsx('h4', { className: 'text-sm font-semibold', children: 'Dry-run fact extraction preview (no database write)' }),
                  jsx(Badge, { variant: 'muted', children: `mode: ${form.retain_extraction_mode || 'concise'}` })
                ]
              }),
              jsx('p', {
                className: 'text-xs',
                style: MUTED,
                children: 'Runs Hindsight\'s extraction pipeline against the sample below using your current (even unsaved) Retain Mission, Extraction Mode, Custom Instructions, and Chunk Size without saving anything to the bank.'
              }),
              jsx(Field, {
                label: 'Sample conversation or note',
                hint: 'Sample text sent to POST /memories/dry-run-extract to preview what facts, entities, and chunks your current settings extract without writing to the database.',
                children: jsx(Textarea, {
                  rows: 3,
                  value: sampleText,
                  onChange: e => setSampleText(e.target.value),
                  placeholder: 'Paste a message or conversation turn to test what facts Hindsight extracts…'
                })
              }),
              jsxs('div', {
                className: 'flex flex-wrap items-end gap-3',
                children: [
                  jsx(Field, {
                    label: 'Context label (optional)',
                    hint: 'Optional context metadata tag passed alongside the sample text during dry-run extraction.',
                    children: jsx(Input, { value: sampleContext, placeholder: 'e.g. coding session in hermes', onChange: e => setSampleContext(e.target.value) })
                  }),
                  jsx(Button, {
                    disabled: dryRun.isPending || !sampleText.trim(),
                    onClick: () => dryRun.mutate(),
                    children: dryRun.isPending ? 'Extracting…' : 'Run dry-run preview'
                  })
                ]
              }),
              dryRun.error || dryRun.data?.ok === false
                ? jsx(ErrorState, { title: 'Dry-run extraction failed', description: message(dryRun.error) || dryRun.data?.error })
                : null,
              dryRun.data?.ok ? jsxs('div', {
                className: 'space-y-2',
                children: [
                  jsxs('div', {
                    className: 'flex flex-wrap items-center gap-2 text-xs',
                    style: MUTED,
                    children: [
                      jsx(Badge, { variant: 'outline', children: `${(dryRun.data.facts || []).length} fact${(dryRun.data.facts || []).length === 1 ? '' : 's'}` }),
                      jsx(Badge, { variant: 'muted', children: `${(dryRun.data.chunks || []).length} chunk${(dryRun.data.chunks || []).length === 1 ? '' : 's'}` }),
                      dryRun.data.usage?.total_tokens != null
                        ? jsx('span', { children: `${dryRun.data.usage.input_tokens || 0} in / ${dryRun.data.usage.output_tokens || 0} out tokens` })
                        : null
                    ]
                  }),
                  !(dryRun.data.facts || []).length
                    ? jsx('p', { className: 'text-xs', style: MUTED, children: 'No facts were extracted from this sample.' })
                    : jsx('div', {
                      className: 'space-y-1.5',
                      children: (dryRun.data.facts || []).map((f, i) => jsxs('div', {
                        className: 'rounded border p-2 text-xs space-y-1',
                        style: BORDER,
                        children: [
                          jsxs('div', {
                            className: 'flex flex-wrap items-center gap-1.5',
                            children: [
                              f.fact_type ? jsx(Badge, { variant: 'outline', children: f.fact_type }) : null,
                              ...(f.entities || []).map(ent => jsx(Badge, { variant: 'muted', children: ent }, ent)),
                              f.occurred_start ? jsx('span', { className: 'font-mono opacity-75', style: MUTED, children: f.occurred_start }) : null
                            ]
                          }),
                          jsx('p', { className: 'whitespace-pre-wrap', children: f.fact_text || JSON.stringify(f) })
                        ]
                      }, i))
                    })
                ]
              }) : null
            ]
          }) : null,

          jsxs('div', {
            className: 'space-y-2 border-t pt-3',
            style: BORDER,
            children: [
              jsx('h4', { className: 'text-sm font-semibold', children: 'Directives - hard rules reflect must follow (1.3.2 scoped tags & priority)' }),
              jsx('p', { className: 'text-xs', style: MUTED, children: 'Directives with no tags apply to every reflect query (global). Directives with tags apply only when reflect matches those tags.' }),
              ...(d?.directives || []).map(x => jsxs('div', {
                className: 'flex flex-wrap items-start justify-between gap-2 rounded-md border px-3 py-2 text-sm',
                style: { ...BORDER, opacity: x.is_active ? 1 : 0.6 },
                children: [
                  jsxs('div', {
                    className: 'min-w-0 flex-1 space-y-1',
                    children: [
                      jsxs('div', {
                        className: 'flex flex-wrap items-center gap-1.5',
                        children: [
                          jsx('span', { className: 'font-medium', children: `${x.name}${x.is_active ? '' : ' (off)'}` }),
                          jsx(Badge, { variant: 'muted', children: `priority ${x.priority ?? 0}` }),
                          ...(x.tags?.length
                            ? x.tags.map(t => jsx(Badge, { variant: 'outline', children: `#${t}` }, t))
                            : [jsx(Badge, { variant: 'muted', children: 'global' }, '__global')])
                        ]
                      }),
                      jsx('div', { className: 'whitespace-pre-wrap', style: MUTED, children: x.content })
                    ]
                  }),
                  jsxs('div', {
                    className: 'flex gap-2',
                    children: [
                      jsx(Button, { disabled: directive.isPending, onClick: () => directive.mutate({ action: 'update', id: x.id, body: { is_active: !x.is_active } }), children: x.is_active ? 'Turn off' : 'Turn on' }),
                      jsx(Button, { disabled: directive.isPending, onClick: () => setConfirmDelete(x), children: 'Delete' })
                    ]
                  })
                ]
              }, x.id)),
              !(d?.directives || []).length ? jsx('p', { className: 'text-sm', style: MUTED, children: 'No directives yet.' }) : null,
              jsxs('div', {
                className: 'flex flex-wrap items-end gap-3',
                children: [
                  jsx(Field, {
                    label: 'Name',
                    hint: 'Short identifier for this directive (e.g. no-credentials, coding-style).',
                    children: jsx(Input, { value: draft.name, placeholder: 'e.g. no-credentials', onChange: e => setDraft({ ...draft, name: e.target.value }) })
                  }),
                  jsx(Field, {
                    label: 'Rule',
                    hint: 'The hard rule text injected into reflect prompts when this directive is active and matches the query tags.',
                    children: jsx(Input, { value: draft.content, placeholder: 'e.g. Never repeat API keys or passwords.', onChange: e => setDraft({ ...draft, content: e.target.value }) })
                  }),
                  jsx(Field, {
                    label: 'Scope tags (optional)',
                    hint: 'Comma-separated tags. Leave empty for a global directive injected into every reflect call.',
                    children: jsx(Input, { value: draft.tags, placeholder: 'global (or e.g. project:hermes, code)', onChange: e => setDraft({ ...draft, tags: e.target.value }) })
                  }),
                  jsx(Field, {
                    label: 'Priority',
                    hint: 'Higher priority directives are ordered first when injected into reflect.',
                    children: jsx(Input, { type: 'number', value: draft.priority, placeholder: '0', onChange: e => setDraft({ ...draft, priority: e.target.value }) })
                  }),
                  jsx(Button, {
                    disabled: directive.isPending || !draft.name.trim() || !draft.content.trim(),
                    onClick: () => directive.mutate({
                      action: 'create',
                      body: {
                        name: draft.name,
                        content: draft.content,
                        priority: Number(draft.priority) || 0,
                        tags: draft.tags ? draft.tags.split(',').map(t => t.trim()).filter(Boolean) : []
                      }
                    }),
                    children: 'Add directive'
                  })
                ]
              }),
              jsx(ActionResult, { mutation: directive }),
              jsx(ConfirmDialog, {
                open: Boolean(confirmDelete),
                onClose: () => setConfirmDelete(null),
                title: confirmDelete ? `Delete directive "${confirmDelete.name}"?` : 'Delete directive?',
                description: confirmDelete?.content || 'This hard rule will be removed from the memory bank.',
                confirmLabel: 'Delete',
                destructive: true,
                onConfirm: async () => {
                  if (!confirmDelete) return
                  const r = await directive.mutateAsync({ action: 'delete', id: confirmDelete.id })
                  if (r?.ok === false) throw new Error(r.error || 'Could not delete directive.')
                }
              })
            ]
          })
        ]
      })
  })
}

const LOG_LINES = [100, 200, 500, 1000].map(n => ({ value: String(n), label: `${n} lines` }))
const LOG_SOURCES = [{ value: 'daemon', label: 'Daemon log' }, { value: 'ui', label: 'UI log' }]
const CACHE_AFFINITY_OPTIONS = [
  { value: 'auto', label: 'Auto (match provider)', description: 'xAI gets its conversation-id header, OpenAI the cache-key header, everything else none.' },
  { value: 'none', label: 'None', description: 'No cache-affinity header is sent.' },
  { value: 'xai_conv_id', label: 'xAI conversation ID', description: 'Pins one xAI conversation id so repeated prompts reuse the prompt cache.' },
  { value: 'openai_prompt_cache_key', label: 'OpenAI prompt cache key', description: 'Sends the OpenAI prompt-cache-key header so similar prompts hit the cache.' }
]
const STRICT_SCHEMA_OPTIONS = [
  { value: '', label: 'Provider default', description: 'Hindsight decides per provider (recommended).' },
  { value: 'true', label: 'Enforce grammar', description: 'Force JSON-schema grammar on extraction calls - reliable, slower on some backends.' },
  { value: 'false', label: 'Off', description: 'Ask for JSON without grammar enforcement.' }
]
const RECENCY_DECAY_OPTIONS = [
  { value: 'linear', label: 'Linear decay (default)', description: 'Smooth linear decay across the configured window days (default 365d).' },
  { value: 'exponential', label: 'Exponential decay', description: 'Half-life exponential curve (default 90d half-life) favoring fresh context.' }
]
const KB_RERANK_OPTIONS = [
  { value: 'true', label: 'Enabled (1.3.0 default)', description: 'Rerank multimodal Knowledge Bank hits (PDFs, Office docs, images, audio/video).' },
  { value: 'false', label: 'Disabled', description: 'Skip cross-encoder reranking on Knowledge Bank document queries.' }
]

function LifecycleCard({ api, status, onDone }) {
  const s = status?.settings || {}
  const lifecycleForm = () => ({
    idle_shutdown_minutes: String(s.idle_shutdown_minutes ?? 60),
    stop_with_hermes: String(s.stop_with_hermes ?? true),
    llm_trace_retention_days: String(s.llm_trace_retention_days ?? 7),
    llm_max_concurrent: String(s.llm_max_concurrent ?? 2),
    retain_llm_max_concurrent: s.retain_llm_max_concurrent == null ? '' : String(s.retain_llm_max_concurrent),
    reflect_llm_max_concurrent: s.reflect_llm_max_concurrent == null ? '' : String(s.reflect_llm_max_concurrent),
    consolidation_llm_max_concurrent: s.consolidation_llm_max_concurrent == null ? '' : String(s.consolidation_llm_max_concurrent),
    mental_model_refresh_llm_max_concurrent: s.mental_model_refresh_llm_max_concurrent == null ? '' : String(s.mental_model_refresh_llm_max_concurrent),
    llm_timeout_seconds: String(s.llm_timeout_seconds ?? 300),
    llm_cache_affinity: s.llm_cache_affinity || 'auto',
    llm_strict_schema: s.llm_strict_schema == null || s.llm_strict_schema === '' ? '' : String(s.llm_strict_schema),
    retain_max_completion_tokens: s.retain_max_completion_tokens == null ? '' : String(s.retain_max_completion_tokens),
    consolidation_max_tokens: s.consolidation_max_tokens == null ? '' : String(s.consolidation_max_tokens),
    retain_chunk_context_tokens: s.retain_chunk_context_tokens == null ? '' : String(s.retain_chunk_context_tokens),
    recency_alpha: s.recency_alpha == null ? '' : String(s.recency_alpha),
    recency_decay_function: s.recency_decay_function || 'linear',
    recency_decay_halflife_days: s.recency_decay_halflife_days == null ? '' : String(s.recency_decay_halflife_days),
    recency_decay_linear_window_days: s.recency_decay_linear_window_days == null ? '' : String(s.recency_decay_linear_window_days),
    kb_enable_reranking: s.kb_enable_reranking === false ? 'false' : 'true',
    log_max_mb: String(s.log_max_mb ?? 10),
    log_backups: String(s.log_backups ?? 3)
  })
  const [form, setForm] = useState(lifecycleForm)
  const [source, setSource] = useState('daemon')
  const [lines, setLines] = useState('200')
  const [logFilter, setLogFilter] = useState('')
  const [confirmClear, setConfirmClear] = useState(false)
  useEffect(() => { setForm(lifecycleForm()) }, [
    s.idle_shutdown_minutes, s.stop_with_hermes, s.llm_trace_retention_days, s.llm_max_concurrent,
    s.retain_llm_max_concurrent, s.reflect_llm_max_concurrent, s.consolidation_llm_max_concurrent,
    s.mental_model_refresh_llm_max_concurrent, s.llm_timeout_seconds, s.llm_cache_affinity,
    s.llm_strict_schema, s.retain_max_completion_tokens, s.consolidation_max_tokens,
    s.retain_chunk_context_tokens, s.recency_alpha, s.recency_decay_function,
    s.recency_decay_halflife_days, s.recency_decay_linear_window_days, s.kb_enable_reranking,
    s.log_max_mb, s.log_backups
  ])
  const save = useMutation({ mutationFn: async () => { try { return await api.settings(form) } finally { onDone() } } })
  const saveAndRestart = useMutation({
    mutationFn: async () => {
      try {
        const res = await api.settings(form)
        if (res?.ok === false) return res
        if (status?.running) await api.daemon('restart')
        return res
      } finally {
        onDone()
      }
    }
  })
  const logs = useQuery({
    queryKey: [PLUGIN_ID, 'logs', source, lines],
    queryFn: () => api.logs({ source, lines }),
    refetchOnWindowFocus: false
  })
  const clear = useMutation({
    mutationFn: () => api.logsClear({ source }),
    onSuccess: () => { logs.refetch() }
  })
  const rawLogText = logs.data?.text || ''
  const visibleLogText = useMemo(() => {
    const q = logFilter.trim().toLowerCase()
    if (!q || !rawLogText) return rawLogText
    return rawLogText.split('\n').filter(line => line.toLowerCase().includes(q)).join('\n')
  }, [rawLogText, logFilter])
  const set = (key, value) => setForm(prev => ({ ...prev, [key]: value }))
  const num = (key, text, help, hint, inputProps) => jsx(Field, {
    label: text,
    hint,
    children: jsxs(Fragment, {
      children: [
        jsx(Input, { type: 'number', min: 0, ...(inputProps || {}), value: form[key] ?? '', onChange: e => set(key, e.target.value) }),
        help ? jsx('span', { className: 'text-xs', style: MUTED, children: help }) : null
      ]
    })
  })

  return jsx(Card, {
    title: 'Lifecycle, Concurrency & Retrieval Tuning',
    subtitle: 'Local GPU concurrency semaphores, recall recency curves, chunk context carry-over, and live log inspection.',
    icon: 'terminal',
    children: jsxs(Fragment, {
      children: [
        jsxs('div', {
          className: 'rounded-lg border p-3 space-y-2.5',
          style: { ...BORDER, background: 'var(--ui-bg-primary)' },
          children: [
            jsxs('div', {
              className: 'flex flex-wrap items-center justify-between gap-2',
              children: [
                jsxs('div', {
                  children: [
                    jsx('div', { className: 'text-xs font-semibold uppercase tracking-wider', style: MUTED, children: '1. Daemon Lifecycle & Gateway Defaults' }),
                    jsx('p', { className: 'text-xs', style: MUTED, children: 'Idle shutdown, trace retention, prompt caching, and log rotation.' })
                  ]
                }),
                jsx(Badge, { variant: 'outline', children: `Global cap: <=${form.llm_max_concurrent || 2} parallel calls` })
              ]
            }),
            jsxs('div', {
              className: 'flex flex-wrap items-start gap-3',
              children: [
                num('idle_shutdown_minutes', 'Stop after idle (minutes)', '0 keeps it running', 'Pause the daemon when no memory traffic happens for this long.'),
                jsx(Field, { label: 'Stop when Hermes closes', hint: 'Also stop the daemon (and memory) when the Hermes app exits.', children: jsx(NativeSelect, { value: form.stop_with_hermes || 'true', onValueChange: v => set('stop_with_hermes', v), options: YES_NO }) }),
                num('llm_trace_retention_days', 'Keep LLM call history (days)', 'feeds Memory health', 'Days of per-call request/response traces kept in the database before pruning.'),
                num('llm_timeout_seconds', 'Timeout per model call (s)', null, 'Give up on a model call that takes longer than this.'),
                jsx(Field, { label: 'Prompt cache pinning', hint: 'Header that nudges the provider to reuse its prompt cache across calls.', children: jsx(NativeSelect, { value: form.llm_cache_affinity || 'auto', onValueChange: v => set('llm_cache_affinity', v), options: CACHE_AFFINITY_OPTIONS }) }),
                jsx(Field, { label: 'Structured output grammar', hint: 'Force grammar-constrained JSON on extraction calls - reliable, slower on some backends.', children: jsx(NativeSelect, { value: form.llm_strict_schema == null || form.llm_strict_schema === '' ? '' : form.llm_strict_schema, onValueChange: v => set('llm_strict_schema', v), options: STRICT_SCHEMA_OPTIONS }) }),
                num('log_max_mb', 'Log size before rotating (MB)', null, 'Rotate the daemon log once it reaches this size.'),
                num('log_backups', 'Rotated logs to keep', null, 'How many old log files survive a rotation.')
              ]
            })
          ]
        }),
        jsxs('div', {
          className: 'rounded-lg border p-3 space-y-2.5',
          style: { ...BORDER, background: 'var(--ui-bg-primary)' },
          children: [
            jsxs('div', {
              className: 'flex flex-wrap items-center justify-between gap-2',
              children: [
                jsxs('div', {
                  children: [
                    jsx('div', { className: 'text-xs font-semibold uppercase tracking-wider', style: MUTED, children: '2. Local GPU & Per-Operation Concurrency Semaphores (1.3.x)' }),
                    jsx('p', { className: 'text-xs', style: MUTED, children: 'Cap background retain/consolidation slots so heavy indexing on a local GPU (Unsloth / Ollama) never starves live reflect queries.' })
                  ]
                }),
                jsx(Badge, { variant: 'muted', children: 'Local-first slot sharing' })
              ]
            }),
            jsxs('div', {
              className: 'flex flex-wrap items-start gap-3',
              children: [
                num('llm_max_concurrent', 'Global max parallel LLM calls', '1-2 protects a single local model server', 'Hindsight defaults to 32 - fine for hosted providers, fatal for one local model server.', { min: 1, max: 256 }),
                num('retain_llm_max_concurrent', 'Retain max concurrent', 'empty = use global cap (1 recommended locally)', 'HINDSIGHT_API_RETAIN_LLM_MAX_CONCURRENT: caps background fact extraction calls.', { min: 1, max: 256, placeholder: 'inherit global' }),
                num('reflect_llm_max_concurrent', 'Reflect max concurrent', 'empty = use global cap', 'HINDSIGHT_API_REFLECT_LLM_MAX_CONCURRENT: caps interactive reflect reasoning calls.', { min: 1, max: 256, placeholder: 'inherit global' }),
                num('consolidation_llm_max_concurrent', 'Consolidation max concurrent', 'empty = use global cap (1 recommended locally)', 'HINDSIGHT_API_CONSOLIDATION_LLM_MAX_CONCURRENT: caps background observation merging.', { min: 1, max: 256, placeholder: 'inherit global' }),
                num('mental_model_refresh_llm_max_concurrent', 'Mental model refresh concurrent', 'empty = use global cap', 'HINDSIGHT_API_MENTAL_MODEL_REFRESH_LLM_MAX_CONCURRENT: caps background mental-model synthesis.', { min: 1, max: 256, placeholder: 'inherit global' })
              ]
            })
          ]
        }),
        jsxs('div', {
          className: 'rounded-lg border p-3 space-y-2.5',
          style: { ...BORDER, background: 'var(--ui-bg-primary)' },
          children: [
            jsxs('div', {
              className: 'flex flex-wrap items-center justify-between gap-2',
              children: [
                jsxs('div', {
                  children: [
                    jsx('div', { className: 'text-xs font-semibold uppercase tracking-wider', style: MUTED, children: '3. Retrieval Recency Curve, Chunk Context & Token Budgets (1.3.0-1.3.2)' }),
                    jsx('p', { className: 'text-xs', style: MUTED, children: 'Tune how strongly recall favors recent memories, carry context across split conversation chunks, and control Knowledge Bank reranking.' })
                  ]
                }),
                jsx(Badge, { variant: 'outline', children: `Recency α=${form.recency_alpha === '' ? '0.2' : form.recency_alpha} · ${form.recency_decay_function || 'linear'}` })
              ]
            }),
            jsxs('div', {
              className: 'flex flex-wrap items-start gap-3',
              children: [
                num('recency_alpha', 'Recall recency weight α (0.0-1.0)', 'empty = 0.2 default (0 = pure semantic)', 'HINDSIGHT_API_RECENCY_ALPHA (1.3.0): how strongly recall boosts newer memories over older ones.', { min: 0, max: 1, step: '0.05', placeholder: '0.2' }),
                jsx(Field, {
                  label: 'Recency decay curve',
                  hint: 'HINDSIGHT_API_RECENCY_DECAY_FUNCTION: linear decay over window days vs. exponential half-life decay.',
                  children: jsx(NativeSelect, { value: form.recency_decay_function || 'linear', onValueChange: v => set('recency_decay_function', v), options: RECENCY_DECAY_OPTIONS })
                }),
                num('recency_decay_halflife_days', 'Exponential half-life (days)', 'empty = 90.0 default', 'HINDSIGHT_API_RECENCY_DECAY_HALFLIFE_DAYS: days until recency score halves when using exponential decay.', { min: 1, max: 3650, step: '1', placeholder: '90' }),
                num('recency_decay_linear_window_days', 'Linear window (days)', 'empty = 365.0 default', 'HINDSIGHT_API_RECENCY_DECAY_LINEAR_WINDOW_DAYS: horizon in days for linear recency decay.', { min: 1, max: 3650, step: '1', placeholder: '365' }),
                num('retain_chunk_context_tokens', 'Retain chunk context tokens (1.3.1)', 'empty = 0 default (e.g. 256-512)', 'HINDSIGHT_API_RETAIN_CHUNK_CONTEXT_TOKENS: carries N surrounding tokens across chunk boundaries so pronouns & topic context are preserved.', { min: 0, max: 32000, placeholder: '0' }),
                jsx(Field, {
                  label: 'Knowledge Banks reranking (1.3.0)',
                  hint: 'HINDSIGHT_API_KB_ENABLE_RERANKING: rerank multimodal document search results (PDFs, Office docs, images, audio/video).',
                  children: jsx(NativeSelect, { value: form.kb_enable_reranking || 'true', onValueChange: v => set('kb_enable_reranking', v), options: KB_RERANK_OPTIONS })
                }),
                num('retain_max_completion_tokens', 'Retain max output tokens (#10)', 'empty = 64000 default', 'Server-wide HINDSIGHT_API_RETAIN_MAX_COMPLETION_TOKENS cap for fact extraction calls.', { min: 256, max: 128000, placeholder: '64000' }),
                num('consolidation_max_tokens', 'Consolidation max tokens (#10)', 'empty = 4096 default', 'Server-wide HINDSIGHT_API_CONSOLIDATION_MAX_TOKENS cap when merging facts into observations.', { min: 256, max: 128000, placeholder: '4096' })
              ]
            })
          ]
        }),
        jsxs('div', {
          className: 'flex flex-wrap items-center gap-2',
          children: [
            jsx(Button, { disabled: save.isPending || saveAndRestart.isPending, onClick: () => save.mutate(), children: save.isPending ? 'Saving…' : 'Save settings' }),
            status?.running ? jsx(Button, {
              variant: 'secondary',
              disabled: save.isPending || saveAndRestart.isPending,
              onClick: () => saveAndRestart.mutate(),
              children: saveAndRestart.isPending ? 'Saving & restarting…' : 'Save & restart daemon'
            }) : null
          ]
        }),
        jsx(ActionResult, { mutation: saveAndRestart.data || saveAndRestart.error || saveAndRestart.isPending ? saveAndRestart : save }),
        jsxs('div', {
          className: 'space-y-2 border-t pt-3',
          style: BORDER,
          children: [
            jsxs('div', {
              className: 'flex flex-wrap items-end gap-3',
              children: [
                jsx(Field, {
                  label: 'Log',
                  hint: 'Choose between the Hindsight API daemon log (daemon.log) or the bundled Control Plane web UI log (ui.log).',
                  children: jsx(NativeSelect, { value: source, onValueChange: setSource, options: LOG_SOURCES })
                }),
                jsx(Field, {
                  label: 'Show',
                  hint: 'Number of tail lines loaded from the end of the selected log file.',
                  children: jsx(NativeSelect, { value: lines, onValueChange: setLines, options: LOG_LINES })
                }),
                jsx(SearchField, {
                  placeholder: 'Filter log lines…',
                  value: logFilter,
                  onChange: setLogFilter,
                  escapeClears: true,
                  containerClassName: 'min-w-[12rem] flex-1'
                }),
                jsx(CopyButton, {
                  text: visibleLogText || rawLogText,
                  disabled: !rawLogText,
                  buttonVariant: 'secondary',
                  label: 'Copy log'
                }),
                jsx(Button, {
                  variant: 'secondary',
                  disabled: clear.isPending,
                  onClick: () => setConfirmClear(true),
                  children: clear.isPending ? 'Clearing…' : 'Clear log'
                }),
                jsx(Button, { disabled: logs.isFetching, onClick: () => logs.refetch(), children: logs.isFetching ? 'Loading…' : 'Refresh' })
              ]
            }),
            logs.data?.path ? jsx('p', { className: 'text-xs font-mono', style: MUTED, children: `${logs.data.path} · ${bytes(logs.data.size_bytes)}` }) : null,
            logs.error || logs.data?.ok === false ? jsx(ErrorState, { title: 'Could not read log', description: message(logs.error) || logs.data?.error }) : null,
            clear.data?.ok === false ? jsx(ErrorState, { title: 'Could not clear log', description: (clear.data.errors || [clear.data.error]).join(' - ') }) : null,
            clear.data?.ok && clear.data.cleared ? jsx('p', { className: 'text-xs', style: { color: '#22c55e' }, children: 'Log cleared.' }) : null,
            jsx(LogView, {
              className: 'max-h-96',
              children: visibleLogText || (logs.isLoading ? 'Loading...' : logFilter.trim() && rawLogText ? 'No matching log lines.' : 'Log is empty.')
            }),
            jsx(ConfirmDialog, {
              open: confirmClear,
              onClose: () => setConfirmClear(false),
              title: `Clear ${source === 'ui' ? 'UI' : 'daemon'} log?`,
              description: 'Truncates the active log file and removes rotated backups.',
              confirmLabel: 'Clear log',
              destructive: true,
              onConfirm: async () => {
                const r = await clear.mutateAsync()
                if (r?.ok === false) throw new Error((r.errors || [r.error]).filter(Boolean).join(' - ') || 'Could not clear log.')
              }
            })
          ]
        })
      ]
    })
  })
}

const INSTALL_PROFILE_OPTIONS = [
  { id: 'full', value: 'full', label: 'Full (hindsight-all · local-first)' },
  { id: 'slim', value: 'slim', label: 'Slim (hindsight-api-slim)' }
]

function installProfileValue(value) {
  const selected = typeof value === 'string' ? value : value?.value ?? value?.id ?? value?.target?.value
  return selected === 'slim' ? 'slim' : 'full'
}

function VersionsCard({ api, onDone, openExternal }) {
  const v = useQuery({ queryKey: [PLUGIN_ID, 'versions'], queryFn: api.versions, staleTime: 300_000, refetchOnWindowFocus: false })
  const d = v.data
  const [target, setTarget] = useState(() => d?.latest || '')
  const [installProfile, setInstallProfile] = useState(() => installProfileValue(d?.install_profile))
  const [snapshot, setSnapshot] = useState(() => d?.snapshots?.[0]?.name || '')
  const [showDiff, setShowDiff] = useState(false)
  const [pendingConfirm, setPendingConfirm] = useState(null)
  useEffect(() => { if (d?.latest && !target) setTarget(d.latest) }, [d?.latest])
  useEffect(() => { if (d?.install_profile) setInstallProfile(installProfileValue(d.install_profile)) }, [d?.install_profile])
  useEffect(() => { if (d?.snapshots?.length && !snapshot) setSnapshot(d.snapshots[0].name) }, [d?.snapshots?.length])
  const diffQuery = useQuery({
    queryKey: [PLUGIN_ID, 'versions-diff', snapshot],
    queryFn: () => api.versionDiff({ snapshot }),
    enabled: Boolean(showDiff && snapshot),
    staleTime: 60_000,
    refetchOnWindowFocus: false
  })
  const act = useMutation({
    mutationFn: async fn => {
      try { return await fn() } finally {
        v.refetch()
        if (showDiff && snapshot) diffQuery.refetch()
        onDone()
      }
    }
  })
  const installed = d?.installed || {}
  const activeVersion = d?.installed_version || installed['hindsight-all'] || installed['hindsight-api-slim']
  const selectedInstallProfile = installProfile === 'slim' ? 'slim' : 'full'
  const isSameInstall = target === activeVersion && selectedInstallProfile === (d?.install_profile || 'full')
  const confirmRun = (title, description, confirmLabel, fn, destructive = false) =>
    setPendingConfirm({ title, description, confirmLabel, fn, destructive })
  const diffData = diffQuery.data

  return jsx(Card, {
    title: 'Versions & upgrades',
    subtitle: 'Switch between Full (local-first) and Slim profiles, upgrade Hindsight, or diff and roll back uv snapshots.',
    icon: 'package',
    aside: jsxs('div', {
      className: 'flex flex-wrap items-center gap-1.5',
      children: [
        d?.install_profile ? jsx(Badge, { variant: 'outline', children: d.install_profile === 'slim' ? 'slim profile' : 'full profile (local-first)' }) : null,
        d ? jsx(Badge, {
          variant: d.update_available ? 'outline' : 'muted',
          children: d.update_available ? `Update available: ${d.latest}` : d.latest ? 'Up to date' : 'Update check unavailable'
        }) : null
      ]
    }),
    children: v.isLoading ? jsx(GlyphSpinner, {}) : v.error ? jsx(ErrorState, { title: 'Could not check versions', description: message(v.error) }) : jsxs(Fragment, {
      children: [
        ...Object.entries(installed).map(([name, ver]) => jsx(Row, { label: name, value: ver || 'not installed' }, name)),
        jsx(Row, { label: 'Latest on PyPI', value: d?.latest || d?.pypi_error || '-' }),
        jsxs('div', {
          className: 'space-y-2 rounded-md border p-3',
          style: BORDER,
          children: [
            jsxs('div', {
              className: 'flex flex-wrap items-end gap-3',
              children: [
                jsx(Field, {
                  label: 'Install profile (#16)',
                  hint: 'Full (hindsight-all) includes local SentenceTransformers embeddings, local cross-encoder reranker (hs-rerank-1), and embedded pg0. Slim (hindsight-api-slim) omits heavy local ML dependencies.',
                  children: jsx(SegmentedControl, { value: selectedInstallProfile, onChange: value => setInstallProfile(installProfileValue(value)), options: INSTALL_PROFILE_OPTIONS, sizing: 'content' })
                }),
                jsx(Field, { label: 'Install version', hint: 'Hindsight version to install - the environment is snapshotted first and restored automatically if startup fails.', children: jsx(NativeSelect, { value: target || '', onValueChange: setTarget, options: (d?.available || []).map(x => ({ value: x, label: x === activeVersion ? `${x} (installed)` : x })) }) }),
                jsx(Button, {
                  disabled: act.isPending || !target || !d?.uv,
                  onClick: () => confirmRun(
                    `${isSameInstall ? 'Reinstall' : 'Install'} Hindsight ${target} (${selectedInstallProfile === 'slim' ? 'Slim' : 'Full'})?`,
                    selectedInstallProfile === 'slim'
                      ? 'Installs hindsight-api-slim (skips local torch/SentenceTransformers models). The daemon stops while packages are replaced and rolls back automatically if startup fails.'
                      : 'Installs hindsight-all (full local-first bundle with local embeddings, reranker, and pg0). The daemon stops while packages are replaced and rolls back automatically if startup fails.',
                    isSameInstall ? 'Reinstall' : 'Install',
                    () => api.versionAction('upgrade', { version: target, install_profile: selectedInstallProfile })
                  ),
                  children: isSameInstall ? 'Reinstall' : selectedInstallProfile !== (d?.install_profile || 'full') ? `Switch to ${selectedInstallProfile === 'slim' ? 'Slim' : 'Full'} (${target})` : 'Install'
                }),
                jsx(Button, { disabled: !d?.changelog, onClick: () => openExternal(d.changelog), children: 'Changelog' })
              ]
            }),
            jsx('p', {
              className: 'text-xs',
              style: MUTED,
              children: selectedInstallProfile === 'slim'
                ? 'Slim (hindsight-api-slim) is only for external DB/API setups - local in-process embeddings and rerankers require Full (hindsight-all).'
                : 'Full (hindsight-all) is recommended for your local-first setup: includes local embeddings, hs-rerank-1, text2date, and embedded pg0.'
            })
          ]
        }),
        d?.snapshots?.length ? jsxs('div', {
          className: 'space-y-3 rounded-md border p-3',
          style: BORDER,
          children: [
            jsxs('div', {
              className: 'flex flex-wrap items-end gap-3',
              children: [
                jsx(Field, { label: 'Roll back to snapshot', hint: 'Restore the exact package set captured before an install.', children: jsx(NativeSelect, { value: snapshot, onValueChange: setSnapshot, options: d.snapshots.map(x => ({ value: x.name, label: `${x.name.replace(/\.txt$/, '')}` })) }) }),
                jsx(Button, {
                  variant: 'secondary',
                  disabled: !snapshot || diffQuery.isFetching,
                  onClick: () => setShowDiff(prev => !prev),
                  children: showDiff ? 'Hide diff' : 'Compare with current env'
                }),
                jsx(Button, {
                  disabled: act.isPending || !snapshot,
                  onClick: () => confirmRun(
                    'Roll back Hindsight environment?',
                    `Restore the environment exactly as it was in ${snapshot}?`,
                    'Roll back',
                    () => api.versionAction('rollback', { snapshot }),
                    true
                  ),
                  children: 'Roll back'
                })
              ]
            }),
            showDiff ? (
              diffQuery.isLoading ? jsxs('div', { className: 'flex items-center gap-2 text-xs', style: MUTED, children: [jsx(GlyphSpinner, {}), 'Comparing snapshot against current environment…'] })
                : diffQuery.error || diffData?.ok === false ? jsx(ErrorState, { title: 'Could not compare snapshot', description: message(diffQuery.error) || diffData?.error })
                : diffData ? jsxs('div', {
                  className: 'space-y-2 border-t pt-2 text-xs',
                  style: BORDER,
                  children: [
                    jsxs('div', {
                      className: 'flex flex-wrap items-center gap-2',
                      children: [
                        jsx(Badge, { variant: 'outline', children: `${diffData.changed?.length || 0} version change${(diffData.changed?.length || 0) === 1 ? '' : 's'}` }),
                        jsx(Badge, { variant: 'muted', children: `${diffData.added?.length || 0} restored on rollback` }),
                        jsx(Badge, { variant: 'muted', children: `${diffData.removed?.length || 0} removed on rollback` }),
                        jsx('span', { style: MUTED, children: `· ${diffData.unchanged_count || 0} packages identical` })
                      ]
                    }),
                    !diffData.changed?.length && !diffData.added?.length && !diffData.removed?.length
                      ? jsx('p', { style: { color: '#22c55e' }, children: 'Current environment matches this snapshot exactly.' })
                      : jsx(LogView, {
                        className: 'max-h-56',
                        children: [
                          ...(diffData.changed || []).map(c => `~ ${c.package}: ${c.current}  →  ${c.snapshot} (snapshot)`),
                          ...(diffData.added || []).map(a => `+ ${a.package}==${a.snapshot} (reinstalled on rollback)`),
                          ...(diffData.removed || []).map(r => `- ${r.package}==${r.current} (removed on rollback)`)
                        ].join('\n')
                      })
                  ]
                }) : null
            ) : null
          ]
        }) : jsx('p', { className: 'text-xs', style: MUTED, children: 'A snapshot of the environment is saved before every install, so you can roll back.' }),
        jsx(Button, {
          disabled: act.isPending || !d?.uv,
          onClick: () => confirmRun(
            'Clean uv package cache?',
            'Prune unused entries from the uv package cache? Installed environments are not affected.',
            'Clean cache',
            () => api.versionAction('prune-cache')
          ),
          children: 'Clean uv cache'
        }),
        act.isPending ? jsx('p', { className: 'text-xs', style: MUTED, children: 'This can take a few minutes; memory is unavailable while the daemon is stopped.' }) : null,
        jsx(ActionResult, { mutation: act }),
        jsx(ConfirmDialog, {
          open: Boolean(pendingConfirm),
          onClose: () => setPendingConfirm(null),
          title: pendingConfirm?.title || 'Confirm action',
          description: pendingConfirm?.description,
          confirmLabel: pendingConfirm?.confirmLabel || 'Confirm',
          destructive: Boolean(pendingConfirm?.destructive),
          onConfirm: async () => {
            if (!pendingConfirm) return
            const r = await act.mutateAsync(pendingConfirm.fn)
            if (r?.ok === false) throw new Error(r.error || r.output || 'Action failed.')
          }
        })
      ]
    })
  })
}

function compact(n) {
  const v = Number(n) || 0
  return v >= 1e6 ? `${(v / 1e6).toFixed(1)}M` : v >= 1e3 ? `${(v / 1e3).toFixed(1)}k` : String(v)
}

function bytes(n) {
  if (n == null) return '-'
  const units = ['B', 'KB', 'MB', 'GB']
  let v = Number(n), i = 0
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++ }
  return `${v.toFixed(i ? 1 : 0)} ${units[i]}`
}

function ago(iso) {
  if (!iso) return 'never'
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000)
  if (s < 90) return 'just now'
  if (s < 5400) return `${Math.round(s / 60)} min ago`
  if (s < 129600) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} days ago`
}

function Tile({ label, value, detail, hint }) {
  const heading = jsx('span', {
    className: `text-[11px] font-medium uppercase tracking-wider${hint ? ' cursor-help underline decoration-dotted underline-offset-2' : ''}`,
    style: MUTED,
    children: hint ? `${label} ⓘ` : label
  })
  return jsxs('div', {
    className: 'flex min-w-[8rem] flex-1 flex-col justify-between gap-1 rounded-lg border px-3.5 py-2.5',
    style: SURFACE,
    children: [
      hint ? jsx(Tip, { label: hint, children: heading }) : heading,
      jsx('span', { className: 'text-xl font-semibold tracking-tight tabular-nums', children: value }),
      detail ? jsx('span', { className: 'text-[11px] truncate', style: MUTED, children: detail }) : null
    ]
  })
}

function windowLabel(days) {
  return days === 1 ? 'last 24 hours' : `last ${days || 7} days`
}

function ModelUsage({ llm }) {
  if (!llm?.by_model?.length) return jsx('p', { className: 'text-sm', style: MUTED, children: `No memory-LLM calls in the ${windowLabel(llm?.window_days)}.` })
  const head = ['Model', 'Calls', 'Errors', 'Avg time', 'Tokens in / out', 'Used for']
  return jsxs('div', {
    className: 'overflow-x-auto',
    children: [
      jsxs('table', {
        className: 'w-full text-sm',
        children: [
          jsx('thead', { children: jsx('tr', { children: head.map(h => jsx('th', { className: 'py-1 pr-4 text-left font-medium', style: MUTED, children: h }, h)) }) }),
          jsx('tbody', {
            children: llm.by_model.map(r => jsxs('tr', {
              className: 'border-t',
              style: BORDER,
              children: [
                jsx('td', { className: 'py-1 pr-4 font-mono break-all', children: `${r.provider}/${r.model}` }),
                jsx('td', { className: 'py-1 pr-4 tabular-nums', children: r.calls }),
                jsx('td', { className: 'py-1 pr-4 tabular-nums', style: r.errors ? { color: '#ef4444' } : undefined, children: r.errors }),
                jsx('td', { className: 'py-1 pr-4 tabular-nums', children: `${r.avg_seconds}s` }),
                jsx('td', { className: 'py-1 pr-4 tabular-nums', children: `${compact(r.input_tokens)} / ${compact(r.output_tokens)}` }),
                jsx('td', { className: 'py-1 pr-4', style: MUTED, children: Object.entries(r.operations || {}).map(([k, v]) => `${k} ${v}`).join(', ') })
              ]
            }, `${r.provider}/${r.model}`))
          })
        ]
      }),
      llm.sample && llm.sample.total > llm.sample.used
        ? jsx('p', { className: 'mt-1 text-xs', style: MUTED, children: `Per-model split covers the latest ${llm.sample.used} of ${llm.sample.total} calls.` })
        : null
    ]
  })
}

function ItemList({ title, items, render, actionLabel, onAction, pending, headerAction, onHeaderAction, headerPending }) {
  if (!items?.length) return null
  return jsxs('div', {
    className: 'space-y-2',
    children: [
      jsxs('div', {
        className: 'flex items-center justify-between gap-2',
        children: [
          jsx('h4', { className: 'text-sm font-semibold', children: title }),
          headerAction ? jsx(Button, { disabled: headerPending, onClick: onHeaderAction, children: headerAction }) : null
        ]
      }),
      ...items.map(item => jsxs('div', {
        className: 'flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm',
        style: BORDER,
        children: [
          jsx('div', { className: 'min-w-0 flex-1 break-all', children: render(item) }),
          jsx(Button, { disabled: pending, onClick: () => onAction(item), children: actionLabel })
        ]
      }, item.id))
    ]
  })
}

function HealthCard({ api, running }) {
  const [bank, setBank] = useState('')
  const insights = useQuery({
    queryKey: [PLUGIN_ID, 'insights', bank],
    queryFn: () => api.insights({ bank: bank || undefined }),
    enabled: Boolean(running),
    staleTime: 60_000,
    refetchOnWindowFocus: false
  })
  const action = useMutation({
    mutationFn: async ({ kind, id }) => {
      try { return await api.insightAction(kind, { id, bank: bank || undefined }) } finally { insights.refetch() }
    }
  })
  const dismissFailed = useMutation({
    mutationFn: async () => {
      try { return await api.insightsDismissFailed({ bank: bank || undefined }) } finally { insights.refetch() }
    }
  })
  const restoreFailed = useMutation({
    mutationFn: async () => {
      try { return await api.insightsRestoreFailed({ bank: bank || undefined }) } finally { insights.refetch() }
    }
  })
  const reload = () => api.insights({ bank: bank || undefined, refresh: true }).then(() => insights.refetch())
  const d = insights.data
  const b = d?.bank
  const db = d?.database
  useEffect(() => {
    if (!d?.banks?.length) return
    const preferred = d.banks.includes(d.bank_id) ? d.bank_id : d.banks[0]
    if (!d.banks.includes(bank)) setBank(preferred)
  }, [d?.banks?.join('|'), d?.bank_id, bank])

  return jsx(Card, {
    title: 'Memory health',
    subtitle: 'Knowledge graph node counts, embedded pg0 storage, and background job queues.',
    icon: 'pulse',
    aside: jsxs('div', {
      className: 'flex flex-wrap items-center gap-2',
      children: [
        d?.banks?.length ? jsx(NativeSelect, {
          value: bank || d.bank_id,
          onValueChange: setBank,
          options: d.banks.map(id => ({ value: id, label: id }))
        }) : d?.bank_id ? jsx(Badge, { variant: 'outline', children: `bank: ${d.bank_id}` }) : null,
        jsx(Button, { disabled: !running || insights.isFetching, onClick: () => void reload(), children: insights.isFetching ? 'Refreshing…' : 'Refresh' })
      ]
    }),
    children: !running
      ? jsx(EmptyState, { title: 'Start the daemon to see memory health.' })
      : insights.isLoading ? jsx(GlyphSpinner, {})
      : insights.error ? jsx(ErrorState, { title: 'Could not load memory health', description: message(insights.error) })
      : jsxs(Fragment, {
        children: [
          d?.warnings?.length ? jsx('div', {
            className: 'rounded-md border p-3 text-sm space-y-1',
            style: { ...BORDER, borderColor: '#f59e0b' },
            children: d.warnings.map((w, i) => jsx('p', { children: `⚠ ${w}` }, i))
          }) : null,
          b ? jsxs('div', {
            className: 'flex flex-wrap gap-2',
            children: [
              jsx(Tile, { label: 'World facts', value: compact(b.world_facts), hint: 'Objective facts extracted about projects, tools, people, and the world.' }),
              jsx(Tile, { label: 'Experiences', value: compact(b.experience_facts), hint: 'Episodic events, actions taken, and conversation experiences.' }),
              jsx(Tile, { label: 'Observations', value: compact(b.observations), hint: 'Consolidated summaries synthesized from multiple raw facts (each tracks its backing proof_count).' }),
              jsx(Tile, { label: 'Conversations stored', value: compact(b.documents), hint: 'Total source documents / conversation sessions retained in this bank.' }),
              jsx(Tile, { label: 'Links', value: compact(b.links), hint: 'Knowledge-graph edges connecting entities, facts, and observations.' })
            ]
          }) : null,
          b ? jsx(Row, { label: 'Last memory write', value: ago(b.last_memory_write_at) }) : null,
          b ? jsx(Row, { label: 'Last consolidation', value: ago(b.last_consolidated_at) }) : null,
          b ? jsx(Row, {
            label: 'Background jobs',
            value: `${b.pending_operations} pending · ${b.failed_operations} failed · ${b.pending_consolidation} awaiting consolidation`
          }) : null,
          jsx(Row, {
            label: 'Database',
            value: `${db?.status || 'unknown'}${db?.size_bytes != null ? ` · ${bytes(db.size_bytes)}` : ''}${db?.embedded_path ? ` · ${db.embedded_path}` : ''}`
          }),
          d?.llm ? jsxs('div', {
            className: 'space-y-2',
            children: [
              jsx('h4', { className: 'text-sm font-semibold', children: `Memory LLM, ${windowLabel(d.llm.window_days)}` }),
              jsx('p', {
                className: 'text-sm',
                style: MUTED,
                children: `${d.llm.calls} calls · ${compact(d.llm.input_tokens)} in / ${compact(d.llm.output_tokens)} out tokens · ${d.llm.errors} errors`
              }),
              jsx(ModelUsage, { llm: d.llm })
            ]
          }) : null,
          jsx(ItemList, {
            title: 'Failed background jobs',
            items: d?.failed_operations,
            actionLabel: 'Retry',
            pending: action.isPending || dismissFailed.isPending || restoreFailed.isPending,
            headerAction: 'Dismiss failed jobs',
            headerPending: dismissFailed.isPending || restoreFailed.isPending,
            onHeaderAction: () => dismissFailed.mutate(),
            onAction: op => action.mutate({ kind: 'retry', id: op.id }),
            render: op => `${op.operation_type} · ${ago(op.updated_at)} · ${op.error_message || 'no error message'}`
          }),
          jsx('p', {
            className: 'text-xs',
            style: MUTED,
            children: 'Dismissal only hides failed jobs in this Hermes profile; it does not delete Hindsight records or memories.'
          }),
          d?.dismissed_failed_count ? jsx(Button, {
            variant: 'secondary',
            disabled: restoreFailed.isPending || dismissFailed.isPending,
            onClick: () => restoreFailed.mutate(),
            children: restoreFailed.isPending ? 'Restoring…' : `Restore dismissed jobs (${d.dismissed_failed_count})`
          }) : null,
          jsx(ActionResult, { mutation: dismissFailed }),
          jsx(ActionResult, { mutation: restoreFailed }),
          jsx(ItemList, {
            title: 'Conversations with no extracted memories',
            items: d?.empty_documents?.items,
            actionLabel: 'Reprocess',
            pending: action.isPending,
            onAction: doc => action.mutate({ kind: 'reprocess', id: doc.id }),
            render: doc => `${doc.id} · ${compact(doc.text_length)} chars · ${ago(doc.updated_at)}`
          }),
          jsx(ActionResult, { mutation: action })
        ]
      })
  })
}

const EMBEDDING_PROVIDERS = [
  { value: 'local', label: 'Local (in-process · local-first)', description: 'Runs SentenceTransformers (BAAI/bge-small or hindsight-ai/hs-embed-1) in-process on this machine - free and private.' },
  { value: 'onnx', label: 'Local ONNX', description: 'ONNX runtime embeddings locally (CPU/GPU).' },
  { value: 'tei', label: 'Text Embeddings Inference (local/remote TEI)', description: 'A HuggingFace Text Embeddings Inference server URL.' },
  { value: 'litellm', label: 'LiteLLM proxy', description: 'Embeddings through your LiteLLM proxy.' },
  { value: 'openai', label: 'OpenAI-compatible API (optional)', description: 'OpenAI or any compatible embeddings endpoint (needs a key in .env).' }
]
const LOCAL_EMBEDDING_MODELS = [
  'BAAI/bge-small-en-v1.5',
  'hindsight-ai/hs-embed-1',
  'BAAI/bge-base-en-v1.5',
  'BAAI/bge-large-en-v1.5'
]
const RERANKER_PROVIDERS = [
  { value: 'local', label: 'Local (in-process · hs-rerank-1)', description: 'Local cross-encoder (hindsight-ai/hs-rerank-1 default in 1.2+) in-process - most accurate, multilingual.' },
  { value: 'onnx', label: 'Local ONNX', description: 'ONNX runtime reranker locally.' },
  { value: 'flashrank', label: 'FlashRank (light, CPU)', description: 'Tiny local CPU reranker - fast, slightly weaker ordering.' },
  { value: 'tei', label: 'Text Embeddings Inference', description: 'A HuggingFace TEI reranker endpoint.' },
  { value: 'litellm', label: 'LiteLLM', description: 'Reranker served through your LiteLLM proxy.' }
]
const LOCAL_RERANKER_MODELS = [
  'hindsight-ai/hs-rerank-1',
  'cross-encoder/ms-marco-MiniLM-L-6-v2',
  'cross-encoder/ms-marco-MiniLM-L-12-v2'
]
const QUERY_ANALYZERS = [
  { value: 'text2date', label: 'text2date (hs-date-1 · 1.3.1 default)', description: '16-language ~1ms local temporal query parser (hs-date-1) introduced in Hindsight 1.3.1.' },
  { value: 'dateparser', label: 'dateparser (legacy regex/rules)', description: 'Legacy rule-based dateparser engine.' }
]
const DECISION_PROVIDERS = [
  { value: 'none', label: 'None (decisions use the Memory LLM)', description: 'The Memory LLM decides what to store/consolidate itself (default).' },
  { value: 'hindsight', label: 'Hindsight System One (hs-decide-1-flash)', description: '0.8B decision model (hs-decide-1-flash) speaking the /v1/systemone protocol - local server or hosted.' },
  { value: 'typesafe', label: 'Typesafe (System One protocol)', description: 'Typesafe System One decision endpoint.' },
  { value: 'openai', label: 'OpenAI Decisions API (/v1/decisions)', description: 'OpenAI-compatible /v1/decisions endpoint (e.g. gpt-6-luna).' },
  { value: 'cloudflare', label: 'Cloudflare Workers AI', description: 'Cloudflare System One decision endpoint.' }
]
const RERANK_ENABLED = [
  { value: '', label: 'Hindsight default (on)', description: 'Reranking on - Hindsight default.' },
  { value: 'true', label: 'On', description: 'Reorder recall hits by relevance (better results, slower recall).' },
  { value: 'false', label: 'Off', description: 'Skip reranking - faster recall, worse ordering.' }
]
const YES_NO_OVERRIDE = [
  { value: 'false', label: 'No', description: 'Recall returns raw chunks, like the Hindsight default.' },
  { value: 'true', label: 'Yes', description: 'Recall prefers compact extracted observations over raw chunks.' }
]

function MemoryEnginesCard({ api, status, onDone }) {
  const s = status?.settings || {}
  const normalizeDecisionProvider = p => {
    if (!p || p === 'none') return 'none'
    if (['ollama', 'lmstudio', 'llamacpp', 'litellm', 'local'].includes(p)) return 'hindsight'
    return p
  }
  const engineForm = () => ({
    embedding_provider: s.embedding_provider || 'local',
    embedding_model: s.embedding_model || 'BAAI/bge-small-en-v1.5',
    embedding_base_url: s.embedding_base_url || '',
    embedding_key_env: s.embedding_key_env || '',
    reranker_provider: s.reranker_provider || 'local',
    reranker_model: s.reranker_model || 'hindsight-ai/hs-rerank-1',
    enable_reranking: s.enable_reranking == null || s.enable_reranking === '' ? '' : String(s.enable_reranking),
    query_analyzer: s.query_analyzer || 'text2date',
    recall_prefer_observations: String(!!s.recall_prefer_observations),
    decision_provider: normalizeDecisionProvider(s.decision_provider),
    decision_model: s.decision_model || (normalizeDecisionProvider(s.decision_provider) === 'hindsight' ? 'hs-decide-1-flash' : ''),
    decision_base_url: s.decision_base_url || '',
    decision_key_env: s.decision_key_env || ''
  })
  const [form, setForm] = useState(engineForm)
  const [confirmReembed, setConfirmReembed] = useState(false)
  useEffect(() => { setForm(engineForm()) }, [s.embedding_provider, s.embedding_model, s.embedding_base_url, s.embedding_key_env, s.reranker_provider, s.reranker_model, s.enable_reranking, s.query_analyzer, s.recall_prefer_observations, s.decision_provider, s.decision_model, s.decision_base_url, s.decision_key_env])
  const set = (key, value) => setForm(prev => ({ ...prev, [key]: value }))
  const apply = useMutation({ mutationFn: async () => { try { return await api.settings(form) } finally { onDone() } } })
  const reembed = useMutation({ mutationFn: async () => { try { return await api.reembed({ finish: true, batch_size: 100 }) } finally { onDone() } } })

  const embRemote = ['openai', 'litellm', 'tei'].includes(form.embedding_provider)
  const embLocal = ['local', 'onnx'].includes(form.embedding_provider)
  const rrLocal = ['local', 'onnx'].includes(form.reranker_provider)

  return jsx(Card, {
    title: 'Recall & decision engines (local-first · 1.2-1.3)',
    subtitle: 'In-process embeddings, hs-rerank-1 cross-encoder, text2date temporal parser, and hs-decide-1-flash.',
    icon: 'layers',
    aside: jsx(Badge, { variant: 'muted', children: 'Embeddings · hs-rerank-1 · text2date · hs-decide-1-flash' }),
    children: jsxs(Fragment, {
      children: [
        jsxs('div', {
          className: 'space-y-3',
          children: [
            jsxs('div', {
              className: 'flex flex-wrap items-center justify-between gap-2',
              children: [
                jsx('h4', { className: 'text-sm font-semibold', children: 'Embeddings (vectorizing memories) & Live Re-Embed (1.2.3+)' }),
                jsx(Button, {
                  variant: 'secondary',
                  disabled: reembed.isPending || apply.isPending,
                  onClick: () => setConfirmReembed(true),
                  children: reembed.isPending ? 'Re-embedding banks…' : 'Re-embed banks now'
                })
              ]
            }),
            jsx('p', {
              className: 'text-xs',
              style: MUTED,
              children: 'Local (default) runs SentenceTransformers (BAAI/bge-small-en-v1.5 or Hindsight\'s open hindsight-ai/hs-embed-1) in-process on this machine. If you switch embedding models, save settings first and click "Re-embed banks now" to run hindsight-admin reembed --all-schemas --finish in the background.'
            }),
            jsxs('div', {
              className: 'flex flex-wrap items-start gap-3',
              children: [
                jsx(Field, { label: 'Provider', hint: 'Where embeddings are computed. Local runs on-device without external API calls.', children: jsx(NativeSelect, { value: form.embedding_provider, onValueChange: v => set('embedding_provider', v), options: EMBEDDING_PROVIDERS }) }),
                jsx(Field, {
                  label: 'Model',
                  hint: 'Pick a local preset (BAAI/bge-small-en-v1.5 or hindsight-ai/hs-embed-1) or type any HuggingFace / provider model id.',
                  children: embLocal
                    ? jsx(ModelPicker, { options: LOCAL_EMBEDDING_MODELS, value: form.embedding_model, placeholder: 'BAAI/bge-small-en-v1.5', onChange: m => set('embedding_model', m) })
                    : jsx(Input, { value: form.embedding_model, placeholder: 'BAAI/bge-small-en-v1.5', onChange: e => set('embedding_model', e.target.value) })
                }),
                embRemote ? jsx(Field, { label: form.embedding_provider === 'tei' ? 'TEI URL' : 'Base URL', hint: 'Address of the embeddings server.', children: jsx(Input, { value: form.embedding_base_url, placeholder: form.embedding_provider === 'tei' ? 'http://localhost:8080' : 'http://localhost:11434/v1', onChange: e => set('embedding_base_url', e.target.value) }) }) : null,
                embRemote && form.embedding_provider !== 'tei' ? jsx(Field, { label: 'Key in .env (name)', hint: 'Name of the variable in $HERMES_HOME/.env that holds the key.', children: jsx(Input, { value: form.embedding_key_env, placeholder: 'EMBEDDINGS_API_KEY', onChange: e => set('embedding_key_env', e.target.value) }) }) : null
              ]
            }),
            jsx(ActionResult, { mutation: reembed }),
            jsx(ConfirmDialog, {
              open: confirmReembed,
              onClose: () => setConfirmReembed(false),
              title: `Re-embed all memory banks with ${form.embedding_model || 'BAAI/bge-small-en-v1.5'}?`,
              description: 'Runs `hindsight-admin reembed --all-schemas --finish` inside the isolated environment to rebuild every memory unit and mental model vector using the configured embedding model.',
              confirmLabel: 'Re-embed banks',
              onConfirm: async () => {
                const r = await reembed.mutateAsync()
                if (r?.ok === false) throw new Error(r.error || r.output || 'Re-embed failed.')
              }
            })
          ]
        }),
        jsx(Separator, {}),
        jsxs('div', {
          className: 'space-y-3',
          children: [
            jsx('h4', { className: 'text-sm font-semibold', children: 'Reranking (hindsight-ai/hs-rerank-1) & Temporal Query Parser (text2date)' }),
            jsxs('div', {
              className: 'flex flex-wrap items-start gap-3',
              children: [
                jsx(Field, { label: 'Reranking', hint: 'Reorders recall hits by relevance before they are returned.', children: jsx(NativeSelect, { value: form.enable_reranking, onValueChange: v => set('enable_reranking', v), options: RERANK_ENABLED }) }),
                jsx(Field, { label: 'Reranker provider', hint: 'What computes the relevance ordering.', children: jsx(NativeSelect, { value: form.reranker_provider, onValueChange: v => set('reranker_provider', v), options: RERANKER_PROVIDERS }) }),
                jsx(Field, {
                  label: 'Reranker model',
                  hint: 'Hindsight 1.2+ defaults to hindsight-ai/hs-rerank-1 (multilingual local cross-encoder).',
                  children: rrLocal
                    ? jsx(ModelPicker, { options: LOCAL_RERANKER_MODELS, value: form.reranker_model, placeholder: 'hindsight-ai/hs-rerank-1', onChange: m => set('reranker_model', m) })
                    : jsx(Input, { value: form.reranker_model, placeholder: 'hindsight-ai/hs-rerank-1', onChange: e => set('reranker_model', e.target.value) })
                }),
                jsx(Field, {
                  label: 'Temporal query analyzer (1.3.1)',
                  hint: 'text2date (hs-date-1) is Hindsight 1.3.1\'s 16-language ~1ms local date parser for recall queries.',
                  children: jsx(NativeSelect, { value: form.query_analyzer, onValueChange: v => set('query_analyzer', v), options: QUERY_ANALYZERS })
                })
              ]
            })
          ]
        }),
        jsx(Separator, {}),
        jsxs('div', {
          className: 'space-y-3',
          children: [
            jsx('h4', { className: 'text-sm font-semibold', children: 'Recall style' }),
            jsx(Field, {
              label: 'Prefer extracted observations',
              hint: 'Bias recall output toward compact extracted facts instead of raw conversation chunks.',
              children: jsxs(Fragment, {
                children: [
                  jsx(NativeSelect, { value: form.recall_prefer_observations, onValueChange: v => set('recall_prefer_observations', v), options: YES_NO_OVERRIDE }),
                  jsx('span', { className: 'text-xs', style: MUTED, children: 'Compact extracted facts instead of raw conversation chunks. Default mirrors Hindsight (off).' })
                ]
              })
            })
          ]
        }),
        jsx(Separator, {}),
        jsxs('div', {
          className: 'space-y-3',
          children: [
            jsx('h4', { className: 'text-sm font-semibold', children: 'Decision model (hs-decide-1-flash · 1.2.0+)' }),
            jsx('p', { className: 'text-xs', style: MUTED, children: 'Off by default - your primary Memory LLM handles consolidation and pruning decisions itself. Enable Hindsight System One (hs-decide-1-flash, 0.8B) if you run a dedicated System One / Decisions endpoint to offload recall prune/dedup, consolidation, and page refresh checks.' }),
            jsxs('div', {
              className: 'flex flex-wrap items-start gap-3',
              children: [
                jsx(Field, { label: 'Provider', hint: 'Dedicated decision model protocol (System One / OpenAI Decisions); None = the Memory LLM decides itself.', children: jsx(NativeSelect, {
                  value: form.decision_provider,
                  onValueChange: v => {
                    set('decision_provider', v)
                    if (v === 'hindsight' && !form.decision_model) set('decision_model', 'hs-decide-1-flash')
                    if (v === 'openai' && !form.decision_model) set('decision_model', 'gpt-6-luna')
                  },
                  options: DECISION_PROVIDERS
                }) }),
                form.decision_provider !== 'none' ? jsx(Field, { label: 'Model', hint: 'Decision model id (default: hs-decide-1-flash for System One, gpt-6-luna for OpenAI).', children: jsx(Input, { value: form.decision_model, placeholder: form.decision_provider === 'hindsight' ? 'hs-decide-1-flash' : 'gpt-6-luna', onChange: e => set('decision_model', e.target.value) }) }) : null,
                form.decision_provider !== 'none' ? jsx(Field, { label: 'Base URL (local or hosted endpoint)', hint: 'For a local hs-decide-1-flash server, enter its base URL (e.g. http://localhost:8090); leave empty for provider default.', children: jsx(Input, { value: form.decision_base_url, placeholder: 'http://localhost:8090 (or leave empty for default)', onChange: e => set('decision_base_url', e.target.value) }) }) : null,
                form.decision_provider !== 'none' ? jsx(Field, { label: 'Key in .env (optional for local)', hint: 'Name of the variable in $HERMES_HOME/.env that holds the API key (not needed for localhost).', children: jsx(Input, { value: form.decision_key_env, placeholder: 'DECISION_API_KEY (optional for localhost)', onChange: e => set('decision_key_env', e.target.value) }) }) : null
              ]
            })
          ]
        }),
        jsx(Button, { disabled: apply.isPending, onClick: () => apply.mutate(), children: apply.isPending ? 'Applying (restarting daemon)…' : 'Save & restart daemon' }),
        jsx(ActionResult, { mutation: apply })
      ]
    })
  })
}

const USAGE_PERIODS = [
  { id: '1d', value: '1d', label: 'Last 24 h' },
  { id: '7d', value: '7d', label: 'Last 7 days' },
  { id: '30d', value: '30d', label: 'Last 30 days' }
]
const TRACE_STATUS_FILTERS = [
  { id: '', value: '', label: 'All statuses' },
  { id: 'error', value: 'error', label: 'Errors only' },
  { id: 'success', value: 'success', label: 'Success' }
]
const TRACE_OP_FILTERS = [
  { value: '', label: 'All operations' },
  { value: 'retain', label: 'Retain (extraction)' },
  { value: 'recall', label: 'Recall (retrieval)' },
  { value: 'reflect', label: 'Reflect (reasoning)' },
  { value: 'consolidation', label: 'Consolidation' },
  { value: 'mental_model_refresh', label: 'Mental model refresh' }
]
const TRACE_TYPE_FILTERS = [
  { value: '', label: 'All call types' },
  { value: 'llm', label: 'LLM calls' },
  { value: 'embedding', label: 'Embeddings' },
  { value: 'rerank', label: 'Reranker' },
  { value: 'decision', label: 'Decision model' }
]

function formatDurationMs(ms) {
  if (ms == null || Number.isNaN(Number(ms))) return '-'
  const n = Number(ms)
  if (n < 1000) return `${Math.round(n)}ms`
  if (n < 60_000) return `${(n / 1000).toFixed(n < 10_000 ? 2 : 1)}s`
  return `${(n / 60_000).toFixed(1)}m`
}

function BreakdownSection({ title, hint, icon, rows, emptyLabel, onSelectOperation }) {
  const titleNode = jsxs('span', {
    className: `inline-flex items-center gap-1.5${hint ? ' cursor-help underline decoration-dotted underline-offset-2' : ''}`,
    children: [jsx(Codicon, { name: icon, size: '0.8rem' }), hint ? `${title} ⓘ` : title]
  })
  if (!rows || !rows.length) {
    return jsxs('div', {
      className: 'rounded-lg border p-3 space-y-1.5',
      style: { ...BORDER, background: 'var(--ui-bg-primary)' },
      children: [
        jsx('div', {
          className: 'flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider',
          style: MUTED,
          children: hint ? jsx(Tip, { label: hint, children: titleNode }) : titleNode
        }),
        jsx('p', { className: 'text-xs', style: MUTED, children: emptyLabel })
      ]
    })
  }
  return jsxs('div', {
    className: 'rounded-lg border p-3 space-y-2.5',
    style: { ...BORDER, background: 'var(--ui-bg-primary)' },
    children: [
      jsxs('div', {
        className: 'flex items-center justify-between gap-2 text-xs font-semibold uppercase tracking-wider',
        style: MUTED,
        children: [
          hint ? jsx(Tip, { label: hint, children: titleNode }) : titleNode,
          jsx('span', { className: 'font-mono text-[11px] font-normal', children: `${rows.length} bucket${rows.length === 1 ? '' : 's'}` })
        ]
      }),
      jsxs('div', {
        className: 'space-y-2',
        children: rows.map(row => {
          const barPct = Math.max(4, Math.min(100, row.token_share_pct > 0 ? row.token_share_pct : row.call_share_pct || 0))
          const barColor = row.errors > 0 ? '#ef4444' : '#10b981'
          return jsxs('div', {
            className: 'space-y-1 text-xs',
            children: [
              jsxs('div', {
                className: 'flex flex-wrap items-center justify-between gap-2',
                children: [
                  jsxs('div', {
                    className: 'flex items-center gap-1.5 min-w-0',
                    children: [
                      onSelectOperation
                        ? jsx('button', {
                          type: 'button',
                          onClick: () => onSelectOperation(row.key),
                          className: 'font-mono font-medium underline decoration-dotted underline-offset-2 hover: opacity-90 truncate',
                          title: `Filter traces by operation: ${row.key}`,
                          children: row.key
                        })
                        : jsx('span', { className: 'font-mono font-medium truncate', title: row.key, children: row.key }),
                      row.errors > 0 ? jsx(Badge, { variant: 'destructive', children: `${row.errors} err` }) : null
                    ]
                  }),
                  jsxs('div', {
                    className: 'flex flex-wrap items-center gap-2 font-mono text-[11px]',
                    style: MUTED,
                    children: [
                      jsx('span', { children: `${compact(row.calls)} call${row.calls === 1 ? '' : 's'} (${row.call_share_pct}%)` }),
                      row.tokens > 0 ? jsx('span', { children: `· ${compact(row.tokens)} tok (${row.token_share_pct}%)` }) : null,
                      row.duration_ms > 0 ? jsx('span', { children: `· Σ ${formatDurationMs(row.duration_ms)} (avg ${formatDurationMs(row.avg_duration_ms)})` }) : null
                    ]
                  })
                ]
              }),
              jsx('div', {
                className: 'h-1.5 w-full overflow-hidden rounded-full',
                style: { background: 'var(--ui-stroke-secondary)' },
                children: jsx('div', {
                  className: 'h-full rounded-full transition-all',
                  style: { width: `${barPct}%`, background: barColor }
                })
              })
            ]
          }, row.key)
        })
      })
    ]
  })
}

function UsageCard({ api, running, onDone }) {
  const [period, setPeriod] = useState('1d')
  const [expanded, setExpanded] = useState(null)
  const [traceStatus, setTraceStatus] = useState('')
  const [traceOp, setTraceOp] = useState('')
  const [traceCallType, setTraceCallType] = useState('')
  const [traceLinkFilter, setTraceLinkFilter] = useState('')
  const usage = useQuery({
    queryKey: [PLUGIN_ID, 'usage', period],
    queryFn: () => api.usage({ period }),
    enabled: !!running,
    staleTime: 30_000,
    retry: false
  })
  const traceParams = useMemo(() => {
    const p = { limit: 35 }
    if (traceStatus) p.status = traceStatus
    if (traceOp) p.operation = traceOp
    if (traceCallType) p.call_type = traceCallType
    const q = traceLinkFilter.trim()
    if (q) {
      if (q.startsWith('trace:')) p.trace_id = q.slice(6).trim()
      else if (q.startsWith('op:')) p.operation_id = q.slice(3).trim()
      else if (q.startsWith('doc:')) p.document_id = q.slice(4).trim()
      else p.document_id = q
    }
    return p
  }, [traceStatus, traceOp, traceCallType, traceLinkFilter])
  const traces = useQuery({
    queryKey: [PLUGIN_ID, 'traces', traceParams],
    queryFn: () => api.traces(traceParams),
    enabled: !!running,
    staleTime: 20_000,
    retry: false
  })
  const cache = useMutation({
    mutationFn: async mode => {
      const r = await api.settings({ llm_cache_affinity: mode })
      try { await api.daemon('restart') } catch { /* daemon may be stopped; applies next start */ }
      await usage.refetch()
      return r
    }
  })

  const u = usage.data
  const caps = u?.capabilities || {}
  const llm = u?.stats?.llm
  const cachedShare = llm && llm.input_tokens
    ? Math.round((100 * (llm.cached_tokens || 0)) / llm.input_tokens)
    : null
  const cacheName = { xai_conv_id: 'xAI conv ID', openai_prompt_cache_key: 'OpenAI cache key', none: 'not pinned' }[caps.cache_mode] || 'auto'
  const opCaps = [
    caps.retain_llm_max_concurrent ? `retain<=${caps.retain_llm_max_concurrent}` : null,
    caps.reflect_llm_max_concurrent ? `reflect<=${caps.reflect_llm_max_concurrent}` : null,
    caps.consolidation_llm_max_concurrent ? `consol<=${caps.consolidation_llm_max_concurrent}` : null
  ].filter(Boolean)
  const badges = [
    `Prompt cache: ${cacheName}${cachedShare != null && cachedShare > 0 ? ` · ${cachedShare}% cached` : ''}`,
    `Structured output: ${caps.llm_strict_schema == null ? 'provider default' : caps.llm_strict_schema ? 'grammar-enforced' : 'off'}`,
    `<=${caps.llm_max_concurrent ?? '-'} concurrent${opCaps.length ? ` (${opCaps.join(', ')})` : ''}`,
    `Recency α=${caps.recency_alpha ?? 0.2} (${caps.recency_decay_function || 'linear'})`,
    caps.retain_chunk_context_tokens ? `Chunk ctx: ${caps.retain_chunk_context_tokens} tok` : null,
    `${caps.llm_timeout_seconds ?? '-'}s timeout`
  ].filter(Boolean)
  const items = traces.data?.items || []
  const hasActiveFilters = Boolean(traceStatus || traceOp || traceCallType || traceLinkFilter.trim())

  return jsx(Card, {
    title: 'Model Usage, Operation Breakdown & Linked Traces',
    subtitle: 'Token accounting, split_by operation/model breakdowns (1.3.1), and 2-way linked request traces.',
    icon: 'graph',
    aside: jsx(Badge, { variant: running ? 'outline' : 'muted', children: running ? `${caps.llm_trace_retention_days ?? '-'}d trace history` : 'Daemon stopped' }),
    children: jsxs(Fragment, {
      children: [
        !running ? jsx(EmptyState, { title: 'Start the daemon to record model calls and traces.' })
          : jsxs(Fragment, {
            children: [
              jsxs('div', {
                className: 'flex flex-wrap items-end gap-3',
                children: [
                  jsx(Field, {
                    label: 'Period',
                    hint: 'Time window for aggregating call counts, tokens, latency, and split_by breakdowns.',
                    children: jsx(SegmentedControl, { value: period, onChange: setPeriod, options: USAGE_PERIODS, sizing: 'content' })
                  }),
                  jsx(Field, { label: 'Prompt cache', hint: 'Header that nudges the provider to reuse its prompt cache - same setting as Lifecycle "Prompt cache pinning".', children: jsx(NativeSelect, {
                    value: caps.cache_affinity || 'auto',
                    onValueChange: v => cache.mutate(v),
                    options: CACHE_AFFINITY_OPTIONS
                  }) }),
                  jsx('div', {
                    className: 'flex flex-wrap gap-1.5 pb-1',
                    children: badges.map(b => jsx(Badge, { variant: 'muted', children: b }, b))
                  })
                ]
              }),
              cache.error ? jsx(ErrorState, { title: 'Could not change prompt cache mode', description: message(cache.error) })
                : cache.data ? jsx(ActionResult, { mutation: cache }) : null,
              usage.isLoading ? jsxs('div', { className: 'flex items-center gap-2 text-sm', style: MUTED, children: [jsx(GlyphSpinner, {}), 'Loading stats…'] })
                : usage.error ? jsx(ErrorState, { title: 'Could not load usage', description: message(usage.error) })
                : u?.ok === false ? jsx(ErrorState, { title: 'Usage unavailable', description: u.error })
                : jsxs(Fragment, {
                  children: [
                    jsxs('div', {
                      className: 'grid grid-cols-2 gap-2 md:grid-cols-4',
                      children: [
                        jsx(Tile, {
                          label: 'LLM calls',
                          value: `${llm?.calls ?? 0}${llm?.error ? ` · ${llm.error} failed` : ''}`,
                          detail: llm?.duration_ms ? `Total LLM time: ${formatDurationMs(llm.duration_ms)}` : null,
                          hint: 'Total generative LLM requests made by Hindsight for retain, reflect, consolidation, and mental models in the selected period.'
                        }),
                        jsx(Tile, {
                          label: 'Input tokens',
                          value: compact(llm?.input_tokens),
                          hint: 'Total prompt tokens sent to the Memory LLM across all operations in this period.'
                        }),
                        jsx(Tile, {
                          label: 'Output tokens',
                          value: compact(llm?.output_tokens),
                          hint: 'Total completion tokens generated by the Memory LLM across all operations in this period.'
                        }),
                        jsx(Tile, {
                          label: 'Cached tokens',
                          value: `${compact(llm?.cached_tokens || 0)}${cachedShare != null ? ` (${cachedShare}%)` : ''}`,
                          hint: 'Prompt tokens served from the provider\'s KV/prompt cache instead of being re-prefilled.'
                        })
                      ]
                    }),
                    jsxs('p', {
                      className: 'text-xs',
                      style: MUTED,
                      children: [
                        'Embeddings: ', compact(u.stats?.embedding?.calls || 0), ' calls',
                        u.stats?.embedding?.duration_ms ? ` (${formatDurationMs(u.stats.embedding.duration_ms)})` : '',
                        ' · Reranker: ', compact(u.stats?.rerank?.calls || 0), ' calls',
                        u.stats?.rerank?.duration_ms ? ` (${formatDurationMs(u.stats.rerank.duration_ms)})` : '',
                        ' · Decision model: ', compact(u.stats?.decision?.calls || 0), ' calls'
                      ]
                    }),
                    jsxs('div', {
                      className: 'grid grid-cols-1 gap-3 md:grid-cols-2 pt-1',
                      children: [
                        jsx(BreakdownSection, {
                          title: 'By Operation (split_by=operation)',
                          hint: 'Hindsight 1.3.1 breakdown of calls, tokens, errors, and latency (Σ total / avg) by memory operation (retain, recall, reflect, consolidation). Click an operation name to filter the trace list below.',
                          icon: 'layers',
                          rows: u.by_operation || [],
                          emptyLabel: 'No operation breakdown recorded in this window.',
                          onSelectOperation: op => setTraceOp(prev => prev === op ? '' : op)
                        }),
                        jsx(BreakdownSection, {
                          title: 'By Model (split_by=model)',
                          hint: 'Hindsight 1.3.1 breakdown of calls, tokens, errors, and latency across every LLM, embedding model, and reranker used in this window.',
                          icon: 'hubot',
                          rows: u.by_model || [],
                          emptyLabel: 'No model breakdown recorded in this window.'
                        })
                      ]
                    })
                  ]
                }),
              jsx(Separator, {}),
              jsxs('div', {
                className: 'flex flex-wrap items-end justify-between gap-3',
                children: [
                  jsxs('div', {
                    children: [
                      jsx('h4', { className: 'text-sm font-semibold', children: 'Recent model & engine traces (2-way linked)' }),
                      jsx('p', { className: 'text-xs', style: MUTED, children: 'Filter by operation, status, call type, or linked trace:/doc:/op: ID. Click any row to inspect payload and span links.' })
                    ]
                  }),
                  jsxs('div', {
                    className: 'flex items-center gap-2',
                    children: [
                      traces.data?.total != null ? jsx(Badge, { variant: 'outline', children: `${items.length} of ${traces.data.total} traces` }) : null,
                      hasActiveFilters ? jsx(Button, {
                        size: 'sm',
                        variant: 'ghost',
                        onClick: () => { setTraceStatus(''); setTraceOp(''); setTraceCallType(''); setTraceLinkFilter('') },
                        children: 'Clear filters'
                      }) : null,
                      jsx(Button, {
                        size: 'sm',
                        variant: 'secondary',
                        disabled: traces.isFetching,
                        onClick: () => traces.refetch(),
                        children: traces.isFetching ? 'Refreshing…' : 'Refresh traces'
                      })
                    ]
                  })
                ]
              }),
              jsxs('div', {
                className: 'flex flex-wrap items-end gap-3 rounded-lg border p-2.5',
                style: { ...BORDER, background: 'var(--ui-bg-primary)' },
                children: [
                  jsx(Field, {
                    label: 'Status',
                    hint: 'Show all recorded calls, only failed calls (Errors only), or only successful calls.',
                    children: jsx(SegmentedControl, { value: traceStatus, onChange: setTraceStatus, options: TRACE_STATUS_FILTERS, sizing: 'content' })
                  }),
                  jsx(Field, {
                    label: 'Operation',
                    hint: 'Filter traces by the parent Hindsight operation (retain, recall, reflect, consolidation, mental_model_refresh).',
                    children: jsx(NativeSelect, { value: traceOp, onValueChange: setTraceOp, options: TRACE_OP_FILTERS })
                  }),
                  jsx(Field, {
                    label: 'Call type',
                    hint: 'Filter traces by engine component: generative LLM calls, embeddings, reranker, or decision model.',
                    children: jsx(NativeSelect, { value: traceCallType, onValueChange: setTraceCallType, options: TRACE_TYPE_FILTERS })
                  }),
                  jsx(Field, {
                    label: 'Document / Trace / Op ID filter',
                    hint: 'Type a document_id directly, or prefix with trace:<id> or op:<id> to filter linked spans.',
                    children: jsx(SearchField, {
                      placeholder: 'doc_id, trace:<id>, or op:<id>…',
                      value: traceLinkFilter,
                      onChange: setTraceLinkFilter,
                      escapeClears: true
                    })
                  })
                ]
              }),
              traces.isLoading ? jsxs('div', { className: 'flex items-center gap-2 text-sm', style: MUTED, children: [jsx(GlyphSpinner, {}), 'Loading traces…'] })
                : traces.error ? jsx(ErrorState, { title: 'Could not load traces', description: message(traces.error) })
                : items.length ? jsxs('ul', {
                  className: 'space-y-1',
                  children: items.map(it => jsxs('li', {
                    className: 'rounded border',
                    style: { ...BORDER, background: expanded === it.id ? 'var(--ui-bg-primary)' : 'transparent' },
                    children: [
                      jsxs('button', {
                        className: 'flex w-full flex-wrap items-center gap-2 rounded px-2.5 py-1.5 text-left text-xs hover:bg-(--chrome-action-hover)',
                        onClick: () => setExpanded(expanded === it.id ? null : it.id),
                        children: [
                          jsx(Dot, { state: it.status === 'success' ? 'ok' : it.status === 'error' ? 'down' : 'busy' }),
                          jsx('span', { style: MUTED, children: ago(it.started_at) }),
                          it.operation ? jsx(Badge, { variant: 'outline', children: it.operation }) : null,
                          jsx('span', { className: 'font-mono font-medium', children: it.scope }),
                          it.provider ? jsx('span', { className: 'font-mono text-[11px]', style: MUTED, children: it.provider }) : null,
                          it.model ? jsx('span', { className: 'font-mono overflow-hidden text-ellipsis', style: MUTED, children: it.model.split('/').pop() }) : null,
                          it.duration_ms != null ? jsx('span', { className: 'font-mono', style: MUTED, children: formatDurationMs(it.duration_ms) }) : null,
                          (it.input_tokens || it.output_tokens) != null
                            ? jsx('span', { className: 'font-mono', style: MUTED, children: `${compact(it.input_tokens || 0)}→${compact(it.output_tokens || 0)}${it.cached_tokens ? ` (${compact(it.cached_tokens)} cached)` : ''}` })
                            : it.input_count != null
                              ? jsx('span', { className: 'font-mono', style: MUTED, children: `${it.input_count} item${it.input_count === 1 ? '' : 's'}` })
                              : null,
                          it.document_id ? jsx('span', { className: 'font-mono text-[10px] opacity-80', style: MUTED, children: `doc:${String(it.document_id).slice(0, 12)}` }) : null,
                          it.trace_id ? jsx('span', { className: 'font-mono text-[10px] opacity-75', style: MUTED, children: `trace:${String(it.trace_id).slice(0, 8)}` }) : null,
                          it.status !== 'success' ? jsx('span', { style: { color: '#ef4444' }, children: it.status }) : null
                        ]
                      }),
                      expanded === it.id ? jsxs('div', {
                        className: 'space-y-2 border-t px-2.5 py-2 text-xs',
                        style: BORDER,
                        children: [
                          jsxs('div', {
                            className: 'flex flex-wrap items-center gap-2',
                            children: [
                              it.trace_id ? jsxs('span', {
                                className: 'inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[11px]',
                                style: BORDER,
                                children: [
                                  `trace_id: ${it.trace_id}`,
                                  jsx('button', {
                                    type: 'button',
                                    className: 'underline decoration-dotted ml-1 opacity-80 hover:opacity-100',
                                    onClick: () => setTraceLinkFilter(`trace:${it.trace_id}`),
                                    children: 'filter sibling spans'
                                  })
                                ]
                              }) : null,
                              it.span_id ? jsx('span', { className: 'rounded border px-1.5 py-0.5 font-mono text-[11px]', style: { ...BORDER, ...MUTED }, children: `span: ${it.span_id}` }) : null,
                              it.parent_span_id ? jsx('span', { className: 'rounded border px-1.5 py-0.5 font-mono text-[11px]', style: { ...BORDER, ...MUTED }, children: `parent: ${it.parent_span_id}` }) : null,
                              it.operation_id ? jsxs('span', {
                                className: 'inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[11px]',
                                style: BORDER,
                                children: [
                                  `op_id: ${it.operation_id}`,
                                  jsx('button', {
                                    type: 'button',
                                    className: 'underline decoration-dotted ml-1 opacity-80 hover:opacity-100',
                                    onClick: () => setTraceLinkFilter(`op:${it.operation_id}`),
                                    children: 'filter op'
                                  })
                                ]
                              }) : null,
                              it.document_id ? jsxs('span', {
                                className: 'inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[11px]',
                                style: BORDER,
                                children: [
                                  `doc_id: ${it.document_id}`,
                                  jsx('button', {
                                    type: 'button',
                                    className: 'underline decoration-dotted ml-1 opacity-80 hover:opacity-100',
                                    onClick: () => setTraceLinkFilter(`doc:${it.document_id}`),
                                    children: 'filter doc'
                                  })
                                ]
                              }) : null
                            ]
                          }),
                          jsx(LogView, {
                            className: 'max-h-48',
                            children: [
                              it.error_message && `error: ${it.error_message}`,
                              it.input_preview && `input: ${it.input_preview}`,
                              it.output_preview && `output: ${it.output_preview}`
                            ].filter(Boolean).join('\n\n') || 'No payload preview recorded.'
                          })
                        ]
                      }) : null
                    ]
                  }, it.id))
                }) : jsx(EmptyState, { title: hasActiveFilters ? 'No traces match the active filters.' : 'No traced calls yet for this bank.' }),
              jsx('p', { className: 'text-xs', style: MUTED, children: 'Rows are Hindsight\'s own model & engine calls for this bank; click any operation bar or trace badge to pivot across linked spans.' })
            ]
          })
      ]
    })
  })
}

function message(error) {
  if (!error) return ''
  return error instanceof Error ? error.message : String(error)
}

function Dot({ state }) {
  const tones = { ok: 'good', warn: 'warn', busy: 'muted', down: 'bad' }
  return jsx(StatusDot, { tone: tones[state] || 'bad', className: 'size-2' })
}

function Card({ title, subtitle, icon, aside, children }) {
  return jsxs('section', {
    className: 'rounded-lg border p-4 space-y-3.5 shadow-2xs',
    style: SURFACE,
    children: [
      jsxs('div', {
        className: 'flex flex-wrap items-start justify-between gap-2 pb-1',
        children: [
          jsxs('div', {
            className: 'space-y-0.5',
            children: [
              jsxs('div', {
                className: 'flex items-center gap-2',
                children: [
                  icon ? jsx(Codicon, { name: icon, size: '0.95rem', className: 'opacity-75' }) : null,
                  jsx('h3', { className: 'text-base font-semibold tracking-tight', children: title })
                ]
              }),
              subtitle ? jsx('p', { className: 'text-xs', style: MUTED, children: subtitle }) : null
            ]
          }),
          aside
        ]
      }),
      children
    ]
  })
}

function Row({ label, value }) {
  return jsxs('div', {
    className: 'flex flex-wrap items-baseline justify-between gap-2 border-b py-1.5 text-sm last:border-b-0',
    style: BORDER,
    children: [
      jsx('span', { className: 'min-w-[9rem] text-xs font-medium', style: MUTED, children: label }),
      jsx('span', { className: 'break-all font-mono text-xs', children: value ?? '-' })
    ]
  })
}

function Field({ label, hint, children }) {
  const heading = jsx('span', {
    className: 'text-xs font-medium',
    style: MUTED,
    children: hint ? jsx('span', { className: 'cursor-help underline decoration-dotted underline-offset-2', children: `${label} ⓘ` }) : label
  })
  return jsxs('label', {
    className: 'flex min-w-[12rem] flex-1 flex-col gap-1.5',
    children: [
      hint ? jsx(Tip, { label: hint, children: heading }) : heading,
      children
    ]
  })
}

function NativeSelect({ value, onValueChange, options }) {
  return jsxs(Select, {
    value: String(value),
    onValueChange,
    children: [
      jsx(SelectTrigger, { children: jsx(SelectValue, {}) }),
      jsx(SelectContent, {
        children: options.map(o => jsx(SelectItem, { value: String(o.value), title: o.description, children: o.label }, String(o.value)))
      })
    ]
  })
}

function ActionResult({ mutation }) {
  if (mutation.isPending) {
    return jsxs('div', { className: 'flex items-center gap-2 text-sm', style: MUTED, children: [jsx(GlyphSpinner, {}), 'Working…'] })
  }
  const data = mutation.data
  const error = mutation.error || (data && data.ok === false ? data.error || data.output : null)
  if (error) return jsx(ErrorState, { title: 'Action failed', description: message(error) })
  const notes = data?.notes || []
  return notes.length
    ? jsx('ul', { className: 'list-disc pl-5 text-sm', style: MUTED, children: notes.map((n, i) => jsx('li', { children: n }, i)) })
    : null
}

const FAILOVER_SOURCES = [
  { value: 'none', label: 'None (disabled)' },
  ...PRESETS.filter(p => p.value !== 'hermes')
]
const STRATEGY_MODES = [
  { value: 'failover', label: 'Failover (try primary first, then fallbacks in order)', description: 'Always uses your primary LLM unless it fails retries, then cools it down and uses Fallback #1.' },
  { value: 'round-robin', label: 'Round-robin (distribute calls across primary + fallbacks)', description: 'Rotates requests across primary and fallback LLMs, falling over on error.' }
]

function ModelCard({ api, status, onDone }) {
  const [preset, setPreset] = useState('hermes')
  const [model, setModel] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const models = useQuery({
    queryKey: [PLUGIN_ID, 'models'],
    queryFn: () => api.models(baseUrl && baseUrl.trim() ? { preset, base_url: baseUrl.trim() } : null),
    staleTime: 5_000
  })
  const [bedrockTier, setBedrockTier] = useState('')
  const [vaiProject, setVaiProject] = useState('')
  const [vaiRegion, setVaiRegion] = useState('')
  const [vaiSaKey, setVaiSaKey] = useState('')
  const [fallbacks, setFallbacks] = useState([
    { preset: 'none', model: '', base_url: '' },
    { preset: 'none', model: '', base_url: '' }
  ])
  const [strategyMode, setStrategyMode] = useState('failover')
  const [cooldownSec, setCooldownSec] = useState('30')
  const [initialised, setInitialised] = useState(false)

  useEffect(() => {
    if (initialised || !status) return
    const s = status.settings || {}
    if (!s.follow_hermes_model && s.override) {
      setPreset(s.override.preset || 'custom')
      setModel(s.override.model || '')
      setBaseUrl(s.override.base_url || '')
    }
    setBedrockTier(s.bedrock_service_tier || '')
    setVaiProject(s.vertexai_project_id || '')
    setVaiRegion(s.vertexai_region || '')
    setVaiSaKey(s.vertexai_service_account_key || '')
    const savedFb = Array.isArray(s.llm_fallbacks) ? s.llm_fallbacks : []
    setFallbacks([
      savedFb[0] ? { preset: savedFb[0].preset || 'ollama', model: savedFb[0].model || '', base_url: savedFb[0].base_url || '' } : { preset: 'none', model: '', base_url: '' },
      savedFb[1] ? { preset: savedFb[1].preset || 'ollama', model: savedFb[1].model || '', base_url: savedFb[1].base_url || '' } : { preset: 'none', model: '', base_url: '' }
    ])
    setStrategyMode(s.llm_strategy_mode || 'failover')
    setCooldownSec(String(s.llm_failover_cooldown_seconds ?? 30))
    setInitialised(true)
  }, [status, initialised])

  const apply = useMutation({
    mutationFn: async params => {
      try { return await api.applyModel(params) } finally { onDone() }
    }
  })
  const smoke = useMutation({
    mutationFn: async params => api.smokeModel(params)
  })
  const saveFailover = useMutation({
    mutationFn: async () => {
      const members = fallbacks
        .filter(f => f.preset && f.preset !== 'none' && f.model.trim())
        .map(f => ({ preset: f.preset, model: f.model.trim(), base_url: (f.base_url || '').trim() }))
      try {
        return await api.failover({
          members,
          mode: strategyMode,
          cooldown_seconds: Number(cooldownSec) || 30
        })
      } finally {
        onDone()
      }
    }
  })
  const setFb = (idx, patch) => setFallbacks(prev => prev.map((item, i) => i === idx ? { ...item, ...patch } : item))

  const groups = models.data?.groups || {}
  const liveCounts = models.data?.live_counts || {}
  const reachable = models.data?.reachable || {}
  const suggestions = modelOptions(groups, preset)
  const isBedrock = preset === 'bedrock'
  const isVai = preset === 'vertexai'
  const sel = status?.selection || {}
  const hs = status?.hindsight_llm || {}
  const fo = status?.llm_failover || {}

  return jsx(Card, {
    title: 'Memory LLM & Local-First Failover',
    subtitle: 'Primary memory model selection and automatic multi-LLM failover chain with 30s endpoint cooldown.',
    icon: 'hubot',
    aside: jsxs('div', {
      className: 'flex flex-wrap items-center gap-1.5',
      children: [
        jsx(Tip, {
          label: 'Query live /v1/models and /api/tags catalogs from Unsloth Studio (:8888), Ollama (:11434), LM Studio (:1234), LiteLLM (:4000), and custom endpoints, and sync new models into config.yaml.',
          children: jsx(Button, {
            size: 'sm',
            variant: 'ghost',
            disabled: models.isFetching,
            onClick: () => models.refetch(),
            children: jsxs('span', {
              className: 'inline-flex items-center gap-1 text-xs',
              children: [
                models.isFetching ? jsx(GlyphSpinner, {}) : jsx(Codicon, { name: 'refresh', size: '0.75rem' }),
                'Refresh models'
              ]
            })
          })
        }),
        preset !== 'hermes' && ['ollama', 'unsloth', 'lmstudio', 'litellm', 'custom'].includes(preset)
          ? jsx(Tip, {
            label: reachable[preset]
              ? `Live server catalog reachable for ${preset} (${liveCounts[preset] ?? 0} live models + ${suggestions.length} total options).`
              : `Using cached / config.yaml model list for ${preset} (${suggestions.length} models). Start the server and click Refresh models to discover new models.`,
            children: jsx(Badge, {
              variant: reachable[preset] ? 'outline' : 'muted',
              children: reachable[preset]
                ? `${liveCounts[preset] ?? suggestions.length} live · ${suggestions.length} total`
                : `${suggestions.length} cached`
            })
          })
          : null,
        fo.enabled ? jsx(Badge, { variant: 'outline', children: `${fo.members?.length || 0} fallback${(fo.members?.length || 0) === 1 ? '' : 's'} · ${fo.cooldown_seconds ?? 30}s cooldown` }) : null,
        jsx(Badge, { variant: status?.in_sync ? 'outline' : 'muted', children: status?.in_sync ? 'In sync' : 'Out of sync' })
      ]
    }),
    children: jsxs(Fragment, {
      children: [
        jsx(Row, { label: `Selected (${sel.source || '-'})`, value: `${sel.provider || '-'} · ${sel.model || '-'}` }),
        jsx(Row, { label: 'Hindsight uses', value: `${hs.llm_provider || '-'} · ${hs.llm_model || '-'}${hs.llm_base_url ? ` @ ${hs.llm_base_url}` : ''}` }),
        fo.enabled ? jsx(Row, {
          label: `Failover chain (${fo.mode || 'failover'})`,
          value: (fo.members || []).map((m, i) => `#${i + 1} ${m.provider}:${m.model}${m.resolved_base_url ? ` @ ${m.resolved_base_url}` : ''}`).join('  ->  ')
        }) : null,
        jsxs('div', {
          className: 'flex flex-wrap items-end gap-3',
          children: [
            jsx(Field, {
              label: 'Source',
              hint: 'Where the memory LLM comes from. "Follow Hermes model" tracks whatever Hermes last called - presets pin one provider.',
              children: jsx(NativeSelect, {
                value: preset,
                onValueChange: v => {
                  setPreset(v)
                  if (v !== 'hermes') void models.refetch()
                },
                options: PRESETS
              })
            }),
            preset !== 'hermes' ? jsx(Field, {
              label: 'Model',
              hint: 'Model id the provider expects - "Test connection" verifies it before applying.',
              children: jsxs(Fragment, {
                children: [
                  jsx(ModelPicker, {
                    options: suggestions,
                    value: model,
                    placeholder: preset === 'claude' ? 'e.g. a Claude model id'
                      : preset === 'openai' || preset === 'openai-responses' ? 'gpt-6-luna'
                      : preset === 'openai-codex' ? 'gpt-5.6-luna'
                      : preset === 'antigravity' ? 'gemini-3.8-flash-low'
                      : isBedrock ? 'anthropic.claude-3-5-sonnet-20241022-v2:0'
                      : isVai ? 'google/gemini-2.5-flash'
                      : 'model name',
                    onChange: setModel
                  })
                ]
              })
            }) : null,
            preset === 'ollama' || preset === 'unsloth' || preset === 'custom' || preset === 'lmstudio' || preset === 'llamacpp' || preset === 'litellm' || preset === 'openai' || preset === 'openai-responses' ? jsx(Field, {
              label: 'Base URL (optional)',
              hint: 'Override the server address; each preset already has its default.',
              children: jsx(Input, { value: baseUrl, placeholder: preset === 'lmstudio' ? 'http://localhost:1234' : preset === 'litellm' ? 'http://localhost:4000' : preset === 'llamacpp' ? 'not used - hindsight runs the server' : preset === 'unsloth' ? 'http://localhost:8888/v1' : preset === 'openai' || preset === 'openai-responses' ? 'https://api.openai.com/v1' : 'http://localhost:11434', onChange: e => setBaseUrl(e.target.value) })
            }) : null,
            preset === 'llamacpp' ? jsx('p', { className: 'text-xs', style: MUTED, children: 'Hindsight downloads the GGUF and spawns its own llama-server (HF model id in the model field, e.g. unsloth/gemma-3-1b-it-GGUF).' }) : null,
            isBedrock ? jsxs(Fragment, {
              children: [
                jsx(Field, { label: 'Service tier', hint: 'Bedrock pricing tier - flex is discounted and slower; priority/reserved need provisioned capacity.', children: jsx(NativeSelect, {
                  value: bedrockTier,
                  onValueChange: setBedrockTier,
                  options: [
                    { value: '', label: 'Standard (on-demand)' },
                    { value: 'flex', label: 'Flex (lower cost, slower)' },
                    { value: 'priority', label: 'Priority' },
                    { value: 'reserved', label: 'Reserved' }
                  ]
                }) }),
                jsx('p', { className: 'text-xs', style: MUTED, children: 'Auth uses your AWS credential chain (env vars, ~/.aws/credentials or an instance role) - no key in .env. Inference-profile ids like us.anthropic... work as-is; the bedrock/ prefix is added automatically.' })
              ]
            }) : null,
            isVai ? jsxs(Fragment, {
              children: [
                jsx(Field, { label: 'GCP project ID', hint: 'Required - the Google Cloud project that hosts the endpoint and pays for it.', children: jsx(Input, { value: vaiProject, placeholder: 'my-gcp-project', onChange: e => setVaiProject(e.target.value) }) }),
                jsx(Field, { label: 'Region', hint: 'GCP region for Vertex AI, e.g. us-central1 or europe-west4.', children: jsx(Input, { value: vaiRegion, placeholder: 'us-central1', onChange: e => setVaiRegion(e.target.value) }) }),
                jsx(Field, { label: 'Service account JSON (optional)', hint: 'Path to a service-account key file. Leave empty to use Application Default Credentials.', children: jsx(Input, { value: vaiSaKey, placeholder: 'C:\\keys\\sa.json - empty = Application Default Credentials', onChange: e => setVaiSaKey(e.target.value) }) }),
                jsx('p', { className: 'text-xs', style: MUTED, children: 'Auth is Application Default Credentials (gcloud auth application-default login) or the service-account file. The google/ prefix on the model id is optional.' })
              ]
            }) : null,
            jsx(Button, {
              disabled: apply.isPending || smoke.isPending || (preset !== 'hermes' && !model.trim()),
              onClick: () => apply.mutate({
                preset, model, base_url: baseUrl,
                ...(isBedrock ? { bedrock_service_tier: bedrockTier } : {}),
                ...(isVai ? { vertexai_project_id: vaiProject, vertexai_region: vaiRegion, vertexai_service_account_key: vaiSaKey } : {})
              }),
              children: 'Apply & restart daemon'
            }),
            jsx(Button, {
              variant: 'secondary',
              disabled: apply.isPending || smoke.isPending,
              onClick: () => smoke.mutate({ preset, model, base_url: baseUrl }),
              children: 'Test connection'
            })
          ]
        }),
        smoke.isPending ? jsxs('p', { className: 'flex items-center gap-2 text-sm', style: MUTED, children: [jsx(GlyphSpinner, {}), 'Testing connection…'] })
          : smoke.error ? jsx(ErrorState, { title: 'Connection test failed', description: message(smoke.error) })
          : smoke.data ? (
            smoke.data.skipped ? jsx('p', { className: 'text-sm', style: MUTED, children: `Skipped: ${smoke.data.detail || 'not applicable for this preset'}` })
              : smoke.data.ok ? jsx('p', { className: 'text-sm', style: { color: '#22c55e' }, children: `Connection OK${smoke.data.latency_ms ? ` · ${smoke.data.latency_ms}ms` : ''}${smoke.data.model ? ` · ${smoke.data.model}` : ''}` })
              : jsx(ErrorState, { title: 'Provider check failed', description: `${smoke.data.detail || 'No response'}${smoke.data.hint ? ` - ${smoke.data.hint}` : ''}` })
          ) : null,
        jsx('p', {
          className: 'text-xs',
          style: MUTED,
          children: 'With "Follow Hermes model" selected, Hindsight uses the model Hermes last called, including a /model or picker switch inside a chat (changing the default in settings also applies). The plugin checks every 60 seconds and restarts the daemon when it changes.'
        }),
        jsx(ActionResult, { mutation: apply }),

        jsxs('div', {
          className: 'space-y-3 rounded-md border p-3',
          style: BORDER,
          children: [
            jsxs('div', {
              className: 'flex flex-wrap items-center justify-between gap-2',
              children: [
                jsx('h4', { className: 'text-sm font-semibold', children: 'Multi-LLM Failover Chain (#7 · local-first resilience)' }),
                jsx(Badge, { variant: 'muted', children: 'HINDSIGHT_API_LLM_1..2 · 1.3.2 cooldown' })
              ]
            }),
            jsx('p', {
              className: 'text-xs',
              style: MUTED,
              children: 'When your primary local server (e.g. Unsloth Studio on :8888) is stopped or busy, Hindsight automatically puts the failed endpoint on cooldown and fails over to Fallback #1 (e.g. local Ollama on :11434 or LM Studio) so background retains and consolidation never stall.'
            }),
            ...fallbacks.map((fb, idx) => jsxs('div', {
              className: 'flex flex-wrap items-end gap-3 border-t pt-2',
              style: BORDER,
              children: [
                jsx(Field, {
                  label: `Fallback #${idx + 1} source`,
                  hint: idx === 0 ? 'First backup provider tried when the primary Memory LLM fails.' : 'Second backup provider tried if both primary and Fallback #1 fail.',
                  children: jsx(NativeSelect, { value: fb.preset, onValueChange: v => setFb(idx, { preset: v }), options: FAILOVER_SOURCES })
                }),
                fb.preset !== 'none' ? jsx(Field, {
                  label: `Fallback #${idx + 1} model`,
                  hint: 'Model id on this fallback provider.',
                  children: jsx(ModelPicker, {
                    options: modelOptions(groups, fb.preset),
                    value: fb.model,
                    placeholder: fb.preset === 'ollama' ? 'e.g. qwen3:8b' : fb.preset === 'unsloth' ? 'e.g. Qwen3-8B' : 'model name',
                    onChange: m => setFb(idx, { model: m })
                  })
                }) : null,
                fb.preset !== 'none' && ['ollama', 'unsloth', 'lmstudio', 'litellm', 'custom', 'openai', 'openai-responses'].includes(fb.preset) ? jsx(Field, {
                  label: 'Base URL (optional)',
                  hint: 'Leave empty to use the preset\'s default local port.',
                  children: jsx(Input, {
                    value: fb.base_url,
                    placeholder: fb.preset === 'ollama' ? 'http://localhost:11434' : fb.preset === 'unsloth' ? 'http://localhost:8888/v1' : fb.preset === 'lmstudio' ? 'http://localhost:1234/v1' : 'http://localhost:4000/v1',
                    onChange: e => setFb(idx, { base_url: e.target.value })
                  })
                }) : null,
                fb.preset !== 'none' ? jsx(Button, {
                  variant: 'secondary',
                  disabled: smoke.isPending || !fb.model.trim(),
                  onClick: () => smoke.mutate({ preset: fb.preset, model: fb.model, base_url: fb.base_url }),
                  children: 'Test fallback'
                }) : null
              ]
            }, idx)),
            jsxs('div', {
              className: 'flex flex-wrap items-end gap-3 border-t pt-2',
              style: BORDER,
              children: [
                jsx(Field, {
                  label: 'Routing strategy',
                  hint: 'Failover keeps all traffic on your primary LLM unless it errors; round-robin splits traffic across all healthy members.',
                  children: jsx(NativeSelect, { value: strategyMode, onValueChange: setStrategyMode, options: STRATEGY_MODES })
                }),
                jsx(Field, {
                  label: 'Cooldown (seconds)',
                  hint: 'How long a failed endpoint is deprioritized before Hindsight probes it again (doubles on repeat failure up to 3600s).',
                  children: jsx(Input, { type: 'number', min: 0, max: 3600, value: cooldownSec, onChange: e => setCooldownSec(e.target.value) })
                }),
                jsx(Button, {
                  disabled: saveFailover.isPending,
                  onClick: () => saveFailover.mutate(),
                  children: saveFailover.isPending ? 'Saving failover…' : 'Save failover & restart'
                })
              ]
            }),
            jsx(ActionResult, { mutation: saveFailover })
          ]
        })
      ]
    })
  })
}

function EnvCard({ api, status, onDone }) {
  const deps = status?.deps || {}
  const env = status?.env || deps.env || {}
  const [path, setPath] = useState('')
  const run = useMutation({ mutationFn: async fn => { try { return await fn() } finally { onDone() } } })

  useEffect(() => {
    if (!path && env.path) setPath(env.path)
  }, [env.path, path])

  const badge = deps.ok ? 'Ready' : env.exists ? 'Needs update' : 'Not created'

  return jsx(Card, {
    title: 'Isolated Hindsight environment',
    subtitle: 'Dedicated Python virtualenv where hindsight-api and its local ML packages run.',
    icon: 'folder-library',
    aside: jsx(Badge, { variant: deps.ok ? 'outline' : 'muted', children: badge }),
    children: jsxs(Fragment, {
      children: [
        jsx('p', {
          className: 'text-xs',
          style: MUTED,
          children: 'The daemon and UI run from this environment. The Hermes venv is never modified; Hermes only talks to the daemon over HTTP.'
        }),
        jsxs('div', {
          className: 'flex flex-wrap items-end gap-3',
          children: [
            jsx(Field, {
              label: 'Environment folder (venv or conda env)',
              hint: 'Isolated Python environment the daemon runs from - Hermes itself is never modified.',
              children: jsx(Input, { value: path, onChange: e => setPath(e.target.value) })
            }),
            jsx(Button, {
              disabled: run.isPending || !path.trim(),
              onClick: () => run.mutate(() => api.envSet({ path })),
              children: 'Save path'
            }),
            jsx(Button, {
              disabled: run.isPending,
              onClick: () => { setPath(''); run.mutate(() => api.envSet({ reset: true })) },
              children: 'Use default'
            })
          ]
        }),
        jsx(Row, { label: 'Python', value: env.python || 'not found' }),
        jsx(Row, { label: 'Prefix', value: deps.prefix }),
        jsx(Row, { label: 'hindsight-embed', value: deps.hindsight_embed || 'not found' }),
        jsx(Row, { label: 'hindsight-all', value: deps['hindsight-all'] }),
        jsx(Row, { label: 'fastmcp', value: `${deps.fastmcp || '-'} · server: ${deps.fastmcp_server ? 'yes' : 'no'}` }),
        jsx(Row, { label: 'Packages', value: (status?.settings?.packages || []).join(' ') }),
        jsx(Row, { label: 'Hermes hindsight_client', value: deps.hermes_client ? 'available' : 'missing' }),
        deps.fastmcp_error ? jsx('p', { className: 'text-xs font-mono', style: MUTED, children: deps.fastmcp_error }) : null,
        jsxs('div', {
          className: 'flex flex-wrap gap-2',
          children: [
            jsx(Button, {
              disabled: run.isPending,
              onClick: () => run.mutate(() => api.envCreate()),
              children: env.exists ? 'Update environment' : 'Create environment'
            }),
            jsx(Button, {
              disabled: run.isPending || !deps.ok,
              onClick: () => run.mutate(() => api.daemon('restart')),
              children: 'Restart daemon from this env'
            })
          ]
        }),
        jsx(ActionResult, { mutation: run })
      ]
    })
  })
}

const $activeTab = atom('overview')
const $includeMentalModels = atom(true)

const DASHBOARD_TABS = [
  { id: 'overview', label: 'Overview & Telemetry', icon: 'pulse' },
  { id: 'models', label: 'Models & Failover', icon: 'hubot' },
  { id: 'bank', label: 'Bank & Defense', icon: 'shield' },
  { id: 'runtime', label: 'Environment & Logs', icon: 'terminal' },
  { id: 'ui', label: 'Control Plane UI', icon: 'browser' }
]

function DaemonHeroBanner({ status: s, daemonState, act, onSwitchTab, compactMode = false }) {
  const running = Boolean(s?.daemon?.running)
  const hs = s?.hindsight_llm || {}
  const fo = s?.llm_failover || {}
  const deps = s?.deps || {}
  const activeVer = deps['hindsight-all'] || deps['hindsight-api-slim'] || deps['hindsight-api'] || '-'
  const statusLabel = !s ? 'Checking...' : running ? 'Online' : s?.daemon?.manually_stopped ? 'Stopped (manual)' : s?.daemon?.idle_stopped ? 'Paused (idle)' : 'Offline'

  return jsxs('section', {
    className: 'rounded-lg border p-4 space-y-3.5 shadow-2xs',
    style: {
      ...SURFACE,
      borderLeftWidth: '3px',
      borderLeftColor: running ? '#10b981' : daemonState === 'warn' ? '#f59e0b' : '#ef4444'
    },
    children: [
      jsxs('div', {
        className: 'flex flex-wrap items-start justify-between gap-3',
        children: [
          jsxs('div', {
            className: 'space-y-1',
            children: [
              jsxs('div', {
                className: 'flex flex-wrap items-center gap-2',
                children: [
                  jsx(Dot, { state: daemonState }),
                  jsx('h2', { className: 'text-lg font-semibold tracking-tight', children: 'Hindsight Memory Engine' }),
                  jsx(Badge, { variant: running ? 'outline' : 'muted', children: statusLabel }),
                  s?.mode ? jsx(Badge, { variant: 'outline', children: s.mode }) : null,
                  jsx(Badge, { variant: 'muted', children: `plugin v${VERSION}` }),
                  activeVer !== '-' ? jsx(Badge, { variant: 'muted', children: `hindsight ${activeVer}` }) : null
                ]
              }),
              jsx('p', {
                className: 'text-xs',
                style: MUTED,
                children: 'Local-first memory daemon running in an isolated Python environment with embedded pg0, local embeddings, hs-rerank-1, and automatic LLM failover.'
              })
            ]
          }),
          jsxs('div', {
            className: 'flex flex-wrap items-center gap-1.5',
            children: [
              jsx(Button, {
                size: 'sm',
                disabled: act.isPending,
                onClick: () => act.mutate(() => apiAction(act, 'start')),
                children: running ? 'Re-sync' : 'Start daemon'
              }),
              jsx(Button, {
                size: 'sm',
                variant: 'secondary',
                disabled: act.isPending || !running,
                onClick: () => act.mutate(() => apiAction(act, 'restart')),
                children: 'Restart'
              }),
              jsx(Button, {
                size: 'sm',
                variant: 'secondary',
                disabled: act.isPending || !running,
                onClick: () => act.mutate(() => apiAction(act, 'stop')),
                children: 'Stop'
              }),
              compactMode
                ? jsx(Button, {
                  size: 'sm',
                  variant: 'ghost',
                  onClick: () => host.navigate(ROUTE),
                  children: jsxs('span', { className: 'inline-flex items-center gap-1', children: [jsx(Codicon, { name: 'pulse', size: '0.8rem' }), 'Full dashboard'] })
                })
                : jsx(Button, {
                  size: 'sm',
                  variant: 'ghost',
                  onClick: () => host.navigate(pluginSettingsHref ? pluginSettingsHref(`${PLUGIN_ID}:main`) : '/settings?tab=plugins&plugin=hindsight-daemon:main'),
                  children: jsxs('span', { className: 'inline-flex items-center gap-1', children: [jsx(Codicon, { name: 'settings-gear', size: '0.8rem' }), 'Plugin settings'] })
                })
            ]
          })
        ]
      }),
      s ? jsxs('div', {
        className: 'grid grid-cols-2 gap-2.5 md:grid-cols-4',
        children: [
          jsx(Tile, {
            label: 'Daemon Endpoint',
            value: s.daemon?.url ? s.daemon.url.replace(/^https?:\/\//, '') : '127.0.0.1:9177',
            detail: `profile: ${s.profile || 'hermes'} · auto-start ${s.settings?.auto_start ? 'on' : 'off'}`,
            hint: 'Local HTTP address where the isolated hindsight-api server listens and the active Hindsight profile.'
          }),
          jsx(Tile, {
            label: 'Primary Memory LLM',
            value: hs.llm_model || 'Not set',
            detail: `${hs.llm_provider || 'local'}${s.in_sync ? ' · synced with Hermes' : ' · pinned override'}`,
            hint: 'Main LLM used for fact extraction (retain), observation consolidation, and reflect reasoning.'
          }),
          jsx(Tile, {
            label: 'Failover & Resilience',
            value: fo.enabled ? `${fo.members?.length || 0} fallback${(fo.members?.length || 0) === 1 ? '' : 's'}` : 'Single endpoint',
            detail: fo.enabled ? `${fo.mode || 'failover'} · ${fo.cooldown_seconds ?? 30}s cooldown` : 'Configure in Models & Failover',
            hint: 'Multi-LLM failover chain (HINDSIGHT_API_LLM_1..N_*). Automatically cools down a failed local server and routes to your backup provider.'
          }),
          jsx(Tile, {
            label: 'Retrieval Stack',
            value: s.settings?.reranker_model || 'hs-rerank-1',
            detail: `${s.settings?.embedding_provider || 'local'} embed · ${s.settings?.query_analyzer || 'text2date'} · α=${s.settings?.recency_alpha ?? 0.2}`,
            hint: 'Active cross-encoder reranker, embedding provider, temporal query analyzer (text2date), and recall recency weight (α).'
          })
        ]
      }) : null,
      s?.last_error ? jsx(ErrorState, { title: 'Last start error', description: s.last_error }) : null,
      jsx(ActionResult, { mutation: act }),
      !compactMode && s ? jsxs('details', {
        className: 'text-xs pt-1',
        children: [
          jsx('summary', {
            className: 'cursor-pointer select-none font-medium',
            style: MUTED,
            children: 'Paths, auto-start & connection details'
          }),
          jsxs('div', {
            className: 'mt-2 space-y-1 pt-2 border-t',
            style: BORDER,
            children: [
              jsx(Row, { label: 'Daemon URL', value: s.daemon?.url }),
              jsx(Row, { label: 'Hindsight profile', value: s.profile }),
              jsx(Row, { label: 'Config file', value: s.config_path }),
              jsx(Row, { label: 'Isolated venv', value: s.env?.path }),
              jsxs('div', {
                className: 'flex flex-wrap gap-2 pt-2',
                children: [
                  jsx(Button, {
                    size: 'sm',
                    variant: 'secondary',
                    disabled: act.isPending,
                    onClick: () => act.mutate(() => act.api.settings({ auto_start: !s.settings?.auto_start })),
                    children: s.settings?.auto_start ? 'Disable auto-start on boot' : 'Enable auto-start on boot'
                  }),
                  onSwitchTab ? jsx(Button, {
                    size: 'sm',
                    variant: 'ghost',
                    onClick: () => onSwitchTab('runtime'),
                    children: 'View daemon logs & environment'
                  }) : null
                ]
              })
            ]
          })
        ]
      }) : null
    ]
  })
}

function apiAction(act, action) {
  return act.api.daemon(action)
}

function ControlPlaneCard({ s, ui, act, url, openExternal, onStop }) {
  const [externalError, setExternalError] = useState('')
  const controlPlaneUrl = url || s?.ui?.url
  return jsx(Card, {
    title: 'Bundled Hindsight Control Plane UI',
    subtitle: 'Next.js control plane for browsing memory graphs, entities, documents, and pages. Opens in the Hermes Browser pane.',
    icon: 'browser',
    aside: jsxs('div', {
      className: 'flex items-center gap-1',
      children: [
        jsx(Badge, { variant: s?.ui?.running ? 'outline' : 'muted', children: s?.ui?.running ? controlPlaneUrl : 'Not running' }),
        s?.ui?.running && controlPlaneUrl ? jsx(CopyButton, {
          appearance: 'icon', text: controlPlaneUrl, title: 'Copy Control Plane URL'
        }) : null
      ]
    }),
    children: jsxs(Fragment, {
      children: [
        jsxs('div', {
          className: 'flex flex-wrap gap-2',
          children: [
            jsx(Button, { disabled: ui.isPending, onClick: () => ui.mutate(), children: s?.ui?.running ? 'Show in Hermes' : 'Start & show in Hermes' }),
            s?.ui?.running ? jsx(Button, {
              variant: 'secondary',
              onClick: async () => {
                setExternalError('')
                if (!await openExternal(controlPlaneUrl)) setExternalError('Hermes could not open the system browser. Copy the UI URL above and open it manually.')
              },
              children: 'Open in browser'
            }) : null,
            s?.ui?.running ? jsx(Button, {
              variant: 'secondary',
              onClick: () => { onStop?.(); act.mutate(() => act.api.uiStop()) },
              children: 'Stop UI'
            }) : null
          ]
        }),
        externalError ? jsx('p', { className: 'text-sm', style: { color: '#f59e0b' }, children: externalError }) : null,
        jsx(ActionResult, { mutation: ui }),
        s?.ui?.running ? null : jsx(EmptyState, { title: 'Start the control plane UI to inspect memory graphs, entity links, and observation trees.' })
      ]
    })
  })
}

function Page({ ctx }) {
  const api = useMemo(() => createApi(ctx), [ctx])
  const status = useQuery({ queryKey: [PLUGIN_ID, 'status'], queryFn: api.status, refetchInterval: 10_000 })
  const activeTab = useValue($activeTab)
  const [uiUrl, setUiUrl] = useState('')
  const refresh = () => status.refetch()
  const openExternal = url => ctx.os ? ctx.os.openExternal(url) : Promise.resolve(false)
  const act = useMutation({ mutationFn: async fn => { try { return await fn() } finally { refresh() } } })
  act.api = api
  const ui = useMutation({
    mutationFn: async () => {
      try {
        const r = await api.uiStart()
        if (r?.ok) {
          setUiUrl(r.url || '')
          $activeTab.set('ui')
          if (r.url) openPreview({ kind: 'url', label: 'Hindsight UI', source: r.url, url: r.url })
        }
        return r
      } finally { refresh() }
    }
  })

  const s = status.data
  const daemonState = !s ? 'busy' : s.daemon?.running ? 'ok' : s.managed ? 'down' : 'warn'

  return jsx('div', {
    className: 'h-full w-full overflow-y-auto',
    children: jsxs('main', {
      className: 'mx-auto flex w-full flex-col gap-4 p-4 pb-12',
      style: { maxWidth: '82rem' },
      children: [
        status.isLoading && !s ? jsx(GlyphSpinner, {}) : null,
        status.error ? jsx(ErrorState, { title: 'Backend unavailable', description: message(status.error) }) : null,
        s?.version && s.version !== VERSION ? jsx('div', {
          className: 'rounded-lg border p-3 text-xs',
          style: { ...BORDER, borderColor: '#f59e0b', background: 'rgba(245, 158, 11, 0.08)' },
          children: `This page is v${VERSION} but the running backend is v${s.version}. Run "hermes gateway restart", then reopen Hermes Desktop.`
        }) : null,
        s?.warnings?.length ? jsx('div', {
          className: 'rounded-lg border p-3 text-xs space-y-1',
          style: { ...BORDER, borderColor: '#f59e0b', background: 'rgba(245, 158, 11, 0.08)' },
          children: s.warnings.map((w, i) => jsx('p', { children: `Warning: ${w}` }, i))
        }) : null,

        jsx(DaemonHeroBanner, {
          status: s,
          daemonState,
          act,
          onSwitchTab: tab => $activeTab.set(tab)
        }),

        jsxs(Tabs, {
          value: activeTab,
          onValueChange: v => $activeTab.set(v),
          children: [
            jsx('div', {
              className: 'flex flex-wrap items-center justify-between gap-2',
              children: jsx(TabsList, {
                className: 'flex-wrap h-auto gap-1 p-1',
                children: DASHBOARD_TABS.map(t => jsx(TabsTrigger, {
                  value: t.id,
                  children: jsxs('span', {
                    className: 'inline-flex items-center gap-1.5',
                    children: [
                      jsx(Codicon, { name: t.icon, size: '0.85rem' }),
                      t.label
                    ]
                  })
                }, t.id))
              })
            }),

            activeTab === 'overview' && s ? jsxs('div', {
              className: 'flex flex-col gap-4 pt-2',
              children: [
                jsx(HealthCard, { api, running: s.daemon?.running }),
                jsx(UsageCard, { api, running: s.daemon?.running, onDone: refresh })
              ]
            }) : null,

            activeTab === 'models' && s ? jsxs('div', {
              className: 'flex flex-col gap-4 pt-2',
              children: [
                jsx(ModelCard, { api, status: s, onDone: refresh }),
                jsx(TaskLlmCard, { api, status: s, onDone: refresh }),
                jsx(MemoryEnginesCard, { api, status: s, onDone: refresh })
              ]
            }) : null,

            activeTab === 'bank' && s ? jsxs('div', {
              className: 'flex flex-col gap-4 pt-2',
              children: [
                jsx(BankCard, { api, running: s.daemon?.running })
              ]
            }) : null,

            activeTab === 'runtime' && s ? jsxs('div', {
              className: 'flex flex-col gap-4 pt-2',
              children: [
                jsx(LifecycleCard, { api, status: s, onDone: refresh }),
                jsx(VersionsCard, { api, onDone: refresh, openExternal }),
                jsx(EnvCard, { api, status: s, onDone: refresh })
              ]
            }) : null,

            activeTab === 'ui' && s ? jsxs('div', {
              className: 'flex flex-col gap-4 pt-2',
              children: [
                jsx(ControlPlaneCard, {
                  s, ui, act, url: uiUrl || s.ui?.url, openExternal,
                  onStop: () => setUiUrl('')
                })
              ]
            }) : null
          ]
        })
      ]
    })
  })
}

function SettingsSectionView({ ctx, section }) {
  const api = useMemo(() => createApi(ctx), [ctx])
  const openExternal = url => ctx.os ? ctx.os.openExternal(url) : Promise.resolve(false)
  const status = useQuery({ queryKey: [PLUGIN_ID, 'status'], queryFn: api.status, refetchInterval: 15_000 })
  const refresh = () => status.refetch()
  const act = useMutation({ mutationFn: async fn => { try { return await fn() } finally { refresh() } } })
  act.api = api
  const s = status.data
  const daemonState = !s ? 'busy' : s.daemon?.running ? 'ok' : s.managed ? 'down' : 'warn'

  if (status.isLoading && !s) return jsx(GlyphSpinner, {})
  if (status.error) return jsx(ErrorState, { title: 'Hindsight backend unavailable', description: message(status.error) })

  return jsxs('div', {
    className: 'flex flex-col gap-4 py-2',
    children: [
      jsx(DaemonHeroBanner, { status: s, daemonState, act, compactMode: true }),
      section === 'overview' && s ? jsxs(Fragment, {
        children: [
          jsx(ModelCard, { api, status: s, onDone: refresh }),
          jsx(HealthCard, { api, running: s.daemon?.running })
        ]
      }) : null,
      section === 'models' && s ? jsxs(Fragment, {
        children: [
          jsx(ModelCard, { api, status: s, onDone: refresh }),
          jsx(TaskLlmCard, { api, status: s, onDone: refresh }),
          jsx(MemoryEnginesCard, { api, status: s, onDone: refresh })
        ]
      }) : null,
      section === 'bank' && s ? jsx(BankCard, { api, running: s.daemon?.running }) : null,
      section === 'runtime' && s ? jsxs(Fragment, {
        children: [
          jsx(LifecycleCard, { api, status: s, onDone: refresh }),
          jsx(VersionsCard, { api, onDone: refresh, openExternal }),
          jsx(EnvCard, { api, status: s, onDone: refresh })
        ]
      }) : null
    ]
  })
}

const $composerActivity = atom(null)
let composerResetTimer = null

function setComposerActivity(next, ttlMs = 0) {
  if (composerResetTimer) {
    clearTimeout(composerResetTimer)
    composerResetTimer = null
  }
  $composerActivity.set(next)
  if (ttlMs > 0) {
    composerResetTimer = setTimeout(() => {
      composerResetTimer = null
      if ($composerActivity.get() === next) $composerActivity.set(null)
    }, ttlMs)
  }
}

async function rememberSelection(api, text) {
  const snippet = String(text || '').trim()
  if (!snippet) return
  setComposerActivity({ kind: 'saving', query: snippet })
  try {
    const r = await api.memoryRetain({ content: snippet, context: 'Saved from Hermes chat composer' })
    if (!r || r.ok === false) {
      const errMsg = r?.error || 'Could not queue memory retain.'
      setComposerActivity({ kind: 'error', message: errMsg }, 8_000)
      host.notifyError?.(new Error(`Hindsight: ${errMsg}`))
      return
    }
    setComposerActivity({ kind: 'saved', bank_id: r.bank_id || 'hermes', count: r.items_count || 1 }, 5_000)
    host.notify?.({ kind: 'success', message: `Queued in Hindsight (${r.bank_id || 'hermes'})` })
  } catch (error) {
    const errMsg = message(error) || 'Could not reach Hindsight.'
    setComposerActivity({ kind: 'error', message: errMsg }, 8_000)
    host.notifyError?.(error)
  }
}

async function recallSelection(api, text, includeMentalModels) {
  const query = String(text || '').trim()
  if (!query) return
  const withMm = includeMentalModels !== undefined ? Boolean(includeMentalModels) : Boolean($includeMentalModels.get())
  setComposerActivity({ kind: 'searching', query })
  try {
    const r = await api.memoryRecall({ query, limit: 4, include_mental_models: withMm })
    if (!r || r.ok === false) {
      const errMsg = r?.error || 'Could not search Hindsight.'
      setComposerActivity({ kind: 'error', message: errMsg }, 8_000)
      host.notifyError?.(new Error(`Hindsight: ${errMsg}`))
      return
    }
    setComposerActivity({
      kind: 'results',
      bank_id: r.bank_id || 'hermes',
      query: r.query || query,
      results: r.results || [],
      mental_models: r.mental_models || []
    })
  } catch (error) {
    const errMsg = message(error) || 'Could not search Hindsight.'
    setComposerActivity({ kind: 'error', message: errMsg }, 8_000)
    host.notifyError?.(error)
  }
}

function factTypeBadgeStyle(type) {
  if (type === 'observation') {
    return { borderColor: 'rgba(16, 185, 129, 0.45)', background: 'rgba(16, 185, 129, 0.12)', color: 'var(--ui-text-primary)' }
  }
  if (type === 'experience') {
    return { borderColor: 'rgba(59, 130, 246, 0.45)', background: 'rgba(59, 130, 246, 0.12)', color: 'var(--ui-text-primary)' }
  }
  return { borderColor: 'var(--ui-stroke-secondary)', background: 'transparent', color: 'var(--ui-text-secondary)' }
}

function ComposerMemoryBar({ ctx }) {
  const api = useMemo(() => createApi(ctx), [ctx])
  const activity = useValue($composerActivity)
  const includeMm = useValue($includeMentalModels)
  const status = useQuery({
    queryKey: [PLUGIN_ID, 'memory-status'],
    queryFn: api.memoryStatus,
    refetchInterval: 30_000,
    staleTime: 15_000,
    retry: false
  })
  const st = status.data
  const running = Boolean(st?.running)

  if (!activity && !st) return null

  const toggleMentalModels = () => {
    const next = !includeMm
    $includeMentalModels.set(next)
    if (activity?.kind === 'results' && activity.query) {
      void recallSelection(api, activity.query, next)
    }
  }

  return jsxs('div', {
    className: 'flex flex-col gap-1.5 text-xs',
    children: [
      jsxs('div', {
        className: 'flex flex-wrap items-center justify-between gap-2 px-1',
        children: [
          jsxs('div', {
            className: 'flex flex-wrap items-center gap-1.5',
            children: [
              jsxs('button', {
                type: 'button',
                onClick: () => host.navigate(ROUTE),
                className: 'inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 transition-colors hover:bg-(--chrome-action-hover)',
                style: MUTED,
                children: [
                  jsx(StatusDot, { tone: running ? 'good' : 'muted' }),
                  jsx('span', { className: 'font-medium', children: 'Hindsight' }),
                  running && st?.memories != null ? jsx('span', { className: 'tabular-nums opacity-80', children: `· ${compact(st.memories)} memories` }) : null,
                  running && st?.pending_operations > 0 ? jsx('span', { className: 'tabular-nums opacity-80', children: `· ${st.pending_operations} indexing` }) : null,
                  !running ? jsx('span', { className: 'opacity-70', children: '· offline' }) : null
                ]
              }),
              jsx(Tip, {
                label: 'Include Hindsight 1.3.2 hybrid search (BM25 + vector) over synthesized mental models when searching from the composer.',
                children: jsxs('button', {
                  type: 'button',
                  onClick: toggleMentalModels,
                  className: 'inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] transition-colors hover:bg-(--chrome-action-hover)',
                  style: includeMm
                    ? { borderColor: 'rgba(16, 185, 129, 0.45)', background: 'rgba(16, 185, 129, 0.1)', color: 'var(--ui-text-primary)' }
                    : { ...BORDER, ...MUTED },
                  children: [
                    jsx(Codicon, { name: 'lightbulb', size: '0.7rem' }),
                    jsx('span', { children: includeMm ? 'Mental models: on' : 'Mental models: off' })
                  ]
                })
              })
            ]
          }),
          activity ? jsxs('div', {
            className: 'flex items-center gap-2',
            style: MUTED,
            children: [
              activity.kind === 'saving' ? jsxs('span', { className: 'inline-flex items-center gap-1.5', children: [jsx(GlyphSpinner, {}), 'Remembering selection...'] }) : null,
              activity.kind === 'saved' ? jsx('span', { style: { color: '#22c55e' }, children: `Saved to ${activity.bank_id}` }) : null,
              activity.kind === 'searching' ? jsxs('span', { className: 'inline-flex items-center gap-1.5', children: [jsx(GlyphSpinner, {}), 'Searching Hindsight...'] }) : null,
              activity.kind === 'error' ? jsx('span', { style: { color: '#ef4444' }, children: activity.message }) : null,
              jsx('button', {
                type: 'button',
                onClick: () => setComposerActivity(null),
                className: 'rounded px-1 py-0.5 hover:bg-(--chrome-action-hover)',
                'aria-label': 'Dismiss Hindsight status',
                children: jsx(Codicon, { name: 'close', size: '0.75rem' })
              })
            ]
          }) : null
        ]
      }),
      activity?.kind === 'results' ? jsxs('div', {
        className: 'rounded-lg border p-2.5 space-y-2.5 bg-background/95 shadow-sm',
        style: SURFACE,
        children: [
          jsxs('div', {
            className: 'flex flex-wrap items-center justify-between gap-2',
            children: [
              jsxs('div', {
                className: 'flex flex-wrap items-center gap-1.5 min-w-0',
                children: [
                  jsx(Codicon, { name: 'search', size: '0.8rem', className: 'opacity-75' }),
                  jsx('span', {
                    className: 'font-medium truncate',
                    children: `Hindsight recall for "${activity.query.length > 54 ? `${activity.query.slice(0, 54)}...` : activity.query}"`
                  }),
                  jsx(Badge, { variant: 'outline', children: `${activity.results.length} memor${activity.results.length === 1 ? 'y' : 'ies'}` }),
                  activity.mental_models?.length ? jsx(Badge, { variant: 'outline', children: `${activity.mental_models.length} mental model${activity.mental_models.length === 1 ? '' : 's'}` }) : null
                ]
              }),
              jsx(Button, {
                size: 'sm',
                variant: 'ghost',
                onClick: () => setComposerActivity(null),
                children: 'Close'
              })
            ]
          }),
          activity.results.length === 0 && !(activity.mental_models?.length)
            ? jsx('p', { style: MUTED, children: 'No matching memories or mental models found in this bank.' })
            : jsxs('div', {
              className: 'space-y-2 max-h-64 overflow-y-auto pr-0.5',
              children: [
                activity.mental_models?.length ? jsxs('div', {
                  className: 'space-y-1.5',
                  children: [
                    jsxs('div', {
                      className: 'flex items-center gap-1.5 text-[11px] font-medium uppercase tracking-wider',
                      style: MUTED,
                      children: [
                        jsx(Codicon, { name: 'lightbulb', size: '0.75rem' }),
                        jsx('span', { children: 'Synthesized Mental Models (1.3.2 hybrid search)' })
                      ]
                    }),
                    ...activity.mental_models.map((mm, idx) => jsxs('div', {
                      className: 'flex items-start justify-between gap-2 rounded-md border px-2.5 py-2',
                      style: { ...BORDER, borderLeftWidth: '3px', borderLeftColor: '#10b981' },
                      children: [
                        jsxs('div', {
                          className: 'min-w-0 flex-1 space-y-1',
                          children: [
                            jsxs('div', {
                              className: 'flex flex-wrap items-center gap-1.5',
                              children: [
                                jsx('span', { className: 'font-semibold text-foreground', children: mm.name }),
                                jsx(Badge, { variant: 'outline', children: 'mental model' }),
                                mm.score != null ? jsx('span', { className: 'font-mono text-[10px] opacity-75', style: MUTED, children: `RRF ${(Number(mm.score) * 100).toFixed(0)}%` }) : null,
                                mm.updated_at ? jsx('span', { className: 'text-[10px] opacity-75', style: MUTED, children: ago(mm.updated_at) }) : null
                              ]
                            }),
                            mm.source_query ? jsx('p', { className: 'text-[11px] italic', style: MUTED, children: mm.source_query }) : null,
                            jsx('p', { className: 'whitespace-pre-wrap break-words text-foreground', children: mm.snippet })
                          ]
                        }),
                        jsxs('div', {
                          className: 'flex shrink-0 items-center gap-1',
                          children: [
                            jsx(CopyButton, { appearance: 'icon', text: mm.snippet, title: 'Copy mental model' }),
                            jsx(Button, {
                              size: 'sm',
                              variant: 'secondary',
                              onClick: () => { void host.composer?.insertText?.(null, `### ${mm.name}\n${mm.snippet}`, { mode: 'block' }) },
                              children: 'Insert'
                            })
                          ]
                        })
                      ]
                    }, mm.id || `mm-${idx}`))
                  ]
                }) : null,

                activity.results.length ? jsxs('ul', {
                  className: 'space-y-1.5',
                  children: activity.results.map((hit, idx) => {
                    const proofCount = hit.proof_count ?? hit.source_fact_count
                    const hasProof = hit.type === 'observation' && proofCount != null && Number(proofCount) > 0
                    return jsxs('li', {
                      className: 'flex items-start justify-between gap-2 rounded-md border px-2.5 py-2',
                      style: BORDER,
                      children: [
                        jsxs('div', {
                          className: 'min-w-0 flex-1 space-y-1',
                          children: [
                            jsxs('div', {
                              className: 'flex flex-wrap items-center gap-1.5',
                              children: [
                                hit.type ? jsx(Tip, {
                                  label: hit.type === 'observation'
                                    ? 'Consolidated observation synthesized from multiple raw facts.'
                                    : hit.type === 'experience'
                                      ? 'Episodic experience or action recorded from a conversation.'
                                      : 'Objective world/project fact extracted from a conversation.',
                                  children: jsx('span', {
                                    className: 'inline-flex items-center rounded border px-1.5 py-0.2 text-[10px] font-medium cursor-help',
                                    style: factTypeBadgeStyle(hit.type),
                                    children: hit.type
                                  })
                                }) : null,
                                hasProof ? jsx(Tip, {
                                  label: `Hindsight 1.3.1 proof_count: this consolidated observation is backed by ${proofCount} underlying raw fact${Number(proofCount) === 1 ? '' : 's'}.`,
                                  children: jsx('span', {
                                    className: 'inline-flex items-center gap-1 rounded border px-1.5 py-0.2 text-[10px] font-medium cursor-help',
                                    style: { borderColor: 'rgba(16, 185, 129, 0.35)', color: 'var(--ui-text-primary)' },
                                    children: `backed by ${proofCount} fact${Number(proofCount) === 1 ? '' : 's'}`
                                  })
                                }) : null,
                                ...(hit.entities || []).slice(0, 3).map(ent => jsx(Badge, { variant: 'muted', children: ent }, ent)),
                                ...(hit.tags || []).slice(0, 2).map(t => jsx(Badge, { variant: 'outline', children: `#${t}` }, t)),
                                hit.mentioned_at ? jsx('span', { className: 'text-[10px] opacity-75', style: MUTED, children: ago(hit.mentioned_at) }) : null
                              ]
                            }),
                            jsx('p', { className: 'whitespace-pre-wrap break-words text-foreground', children: hit.text }),
                            hit.context ? jsx('p', {
                              className: 'text-[11px]',
                              style: MUTED,
                              children: hit.context
                            }) : null
                          ]
                        }),
                        jsxs('div', {
                          className: 'flex shrink-0 items-center gap-1',
                          children: [
                            jsx(CopyButton, { appearance: 'icon', text: hit.text, title: 'Copy memory' }),
                            jsx(Button, {
                              size: 'sm',
                              variant: 'secondary',
                              onClick: () => { void host.composer?.insertText?.(null, hit.text, { mode: 'block' }) },
                              children: 'Insert'
                            })
                          ]
                        })
                      ]
                    }, hit.id || idx)
                  })
                }) : null
              ]
            })
        ]
      }) : null
    ]
  })
}

function bootstrap(ctx) {
  const api = createApi(ctx)
  const g = globalThis
  if (g.__hindsightDaemonTimer) {
    clearInterval(g.__hindsightDaemonTimer)
    delete g.__hindsightDaemonTimer
  }
  const tick = async first => {
    try {
      const r = await api.ensure()
      if (first && r && r.ok === false && r.error) host.notifyError?.(new Error(`Hindsight: ${r.error}`))
    } catch (error) {
      if (first) host.notifyError?.(error)
    }
  }
  const scheduleTimeout = ctx.setTimeout ? ctx.setTimeout.bind(ctx) : (fn, ms) => { const id = setTimeout(fn, ms); return () => clearTimeout(id) }
  const scheduleInterval = ctx.setInterval ? ctx.setInterval.bind(ctx) : (fn, ms) => { const id = setInterval(fn, ms); return () => clearInterval(id) }
  const stopTimeout = scheduleTimeout(() => tick(true), 4_000)
  const stopInterval = scheduleInterval(() => tick(false), 60_000)
  ctx.onDispose?.(() => {
    stopTimeout?.()
    stopInterval?.()
    if (composerResetTimer) {
      clearTimeout(composerResetTimer)
      composerResetTimer = null
    }
  })
}

function register(ctx) {
  const api = createApi(ctx)
  ctx.register({ id: 'page', area: ROUTES_AREA, data: { path: ROUTE }, render: () => jsx(Page, { ctx }) })
  ctx.register({ id: 'nav', area: SIDEBAR_NAV_AREA, data: { path: ROUTE, label: 'Hindsight', codicon: 'pulse' } })
  ctx.registerSettingsPage?.({
    id: 'main',
    title: 'Hindsight Daemon',
    icon: 'pulse',
    order: 20,
    render: () => jsx(SettingsSectionView, { ctx, section: 'overview' }),
    children: [
      { id: 'models', title: 'Models & Failover', render: () => jsx(SettingsSectionView, { ctx, section: 'models' }) },
      { id: 'bank', title: 'Bank & Memory Defense', render: () => jsx(SettingsSectionView, { ctx, section: 'bank' }) },
      { id: 'runtime', title: 'Environment & Upgrades', render: () => jsx(SettingsSectionView, { ctx, section: 'runtime' }) }
    ]
  })
  ctx.register({
    id: 'open',
    area: PALETTE_AREA,
    data: { id: `${PLUGIN_ID}.open`, label: 'Hindsight: Open Dashboard', keywords: ['hindsight', 'memory', 'daemon'], run: () => host.navigate(ROUTE) }
  })
  ctx.register({
    id: 'settings',
    area: PALETTE_AREA,
    data: {
      id: `${PLUGIN_ID}.settings`,
      label: 'Hindsight: Open Plugin Settings',
      keywords: ['hindsight', 'settings', 'failover', 'defense'],
      run: () => host.navigate(pluginSettingsHref ? pluginSettingsHref(`${PLUGIN_ID}:main`) : '/settings?tab=plugins&plugin=hindsight-daemon:main')
    }
  })
  ctx.register({
    id: 'restart',
    area: PALETTE_AREA,
    data: {
      id: `${PLUGIN_ID}.restart`,
      label: 'Hindsight: Restart daemon (re-sync model)',
      keywords: ['hindsight', 'restart', 'model'],
      run: () => api.daemon('restart').catch(e => host.notifyError?.(e))
    }
  })
  ctx.register({
    id: 'composer-context-menu',
    area: COMPOSER_AREAS.contextMenu,
    data: {
      items: ({ selection, word }) => {
        const target = (selection || word || '').trim()
        if (!target) return []
        return [
          {
            label: 'Remember this in Hindsight',
            onSelect: () => { void rememberSelection(api, target) }
          },
          {
            label: 'Search Hindsight for this',
            onSelect: () => { void recallSelection(api, target) }
          }
        ]
      }
    }
  })
  ctx.register({
    id: 'composer-bar',
    area: COMPOSER_AREAS.underside,
    render: () => jsx(ComposerMemoryBar, { ctx })
  })
  bootstrap(ctx)
}

export default { id: PLUGIN_ID, name: 'Hindsight Daemon', version: VERSION, register }
