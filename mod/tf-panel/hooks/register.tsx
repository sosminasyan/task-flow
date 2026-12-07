// Task-Flow panel: the owner's hands on the system inside Claude Desktop.
//
// Above the prompt: mode buttons (Development / Continue / Spec / Plan / Audit / Discussion while idle,
// Add / Urgent / Stop / Stop now while Claude or its background agents work), "Watchman",
// the context bar and the weekly limit.
// Beside the chat: a pane with tabs — Overview, Agents, Usage, Models, Projects, Questions.
//
// The mod holds no logic of its own: it reads and writes through the local dispatcher
// (127.0.0.1, token from ~/.taskflow/token). If the dispatcher is down the buttons still work —
// they fall back to plain prompts the plugin's hooks understand.
import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type {
  AgentFilters, Bar, Form, Ledger, LedgerRow, Live, LiveAgent, LogRow, Slot, Snap, Tab, TfAgent, TfConfig, TfEvent, TfProject, TfState,
  TfUsage, TfWatch, View,
} from '../types'

type E = EngineInterface

const PANE = 'tf-panel'
/** The context mark (owner's rule): past it the work goes on, the owner is only reminded. */
const MARK = 600000
const TITLE = 'Task-Flow'

const EMPTY_SNAP: Snap = {
  ok: false, error: '', state: {}, usage: null, config: null, agents: [], agentsNow: [], agentsHistory: [], projects: [],
}
const NO_FILTERS: AgentFilters = { scope: 'here', model: 'all', day: 'all', task: 'all' }
const snapA = atom({ plugin: 'tf-panel', key: 'snap' } as const, EMPTY_SNAP, { shape: 'snap-2' })
const barA = atom(
  { plugin: 'tf-panel', key: 'bar' } as const,
  { level: '', fill: 0, tokens: 0, threshold: 0, week: null, five: null, weekReset: null, fiveReset: null } as Bar,
  { shape: 'bar-2' },
)
const viewA = atom({ plugin: 'tf-panel', key: 'view' } as const, { tab: 'home', agent: '', busy: '', filters: NO_FILTERS } as View, { shape: 'view-2' })
const liveA = atom({ plugin: 'tf-panel', key: 'live' } as const, { turnId: '', isWorking: false, agents: [], log: [], logOf: '' } as Live, { shape: 'live-2' })
const formA = atom({ plugin: 'tf-panel', key: 'form' } as const, { name: '', path: '', about: '' } as Form, { shape: 'form-1' })

// ---------- talking to the dispatcher ----------
let base = 'http://127.0.0.1:47610'
let token = ''
let cwd = ''
let sid = ''
let lastEvent = 0
let lastStateJson = ''
let lastSampleKey = ''
let tick = 0

const enc = encodeURIComponent
const msg = (err: unknown): string => (err instanceof Error ? err.message : String(err))

async function ids($: E): Promise<void> {
  if (!cwd) {
    cwd = await $.session.cwd()
  }
  if (!sid) {
    sid = await $.session.id()
  }
}

async function connect($: E): Promise<void> {
  if (token) {
    return
  }
  const home =
    (await $.env.get('TASKFLOW_HOME')) ||
    `${(await $.env.get('USERPROFILE')) || (await $.env.get('HOME')) || ''}/.taskflow`
  try {
    const cfg = JSON.parse(await $.fs.read(`${home}/config.json`)) as { dispatcher?: { port?: number } }
    if (typeof cfg.dispatcher?.port === 'number') {
      base = `http://127.0.0.1:${cfg.dispatcher.port}`
    }
  } catch {
    // no config file: the default port
  }
  try {
    token = (await $.fs.read(`${home}/token`)).trim()
  } catch {
    throw new Error('The dispatcher has not run yet (no key file). It starts by itself when a chat with the task-flow plugin opens.')
  }
}

async function api<T>($: E, path: string, body?: unknown): Promise<T> {
  await connect($)
  let res
  try {
    res = await $.http.fetch(base + path, {
      method: body === undefined ? 'GET' : 'POST',
      headers: { 'X-TF-Token': token, 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
      timeoutMs: 8000,
    })
  } catch {
    throw new Error('The dispatcher is not responding')
  }
  let data: { error?: string } = {}
  try {
    data = JSON.parse(res.text) as { error?: string }
  } catch {
    // not JSON: handled by the status below
  }
  if (!res.ok) {
    if (res.status === 403) {
      token = '' // the key changed: read it again next time
    }
    throw new Error(data.error || `The dispatcher returned error ${res.status}`)
  }
  return data as T
}

const here = (): string => `path=${enc(cwd)}`

async function refresh($: E): Promise<void> {
  await ids($)
  try {
    const st = await api<TfState>($, `/state?${here()}&session=${enc(sid)}&after=${lastEvent}&client=mod`)
    const events = st.events ?? []
    lastEvent = events[events.length - 1]?.id ?? st.last_event ?? lastEvent
    await announce($, events)
    const { events: _events, last_event: _last, ...rest } = st
    const json = JSON.stringify(rest)
    if (json !== lastStateJson) {
      lastStateJson = json
      await update($, snapA, s => ({ ...s, ok: true, error: '', state: rest }))
    }
  } catch (err) {
    lastStateJson = ''
    const text = msg(err)
    await update($, snapA, s => (s.ok || s.error !== text ? { ...s, ok: false, error: text } : s))
  }
}

async function refreshTab($: E, tab: Tab): Promise<void> {
  await ids($)
  try {
    if (tab === 'usage') {
      const usage = await api<TfUsage>($, `/usage?${here()}`)
      await update($, snapA, s => ({ ...s, usage }))
    } else if (tab === 'models') {
      const config = await api<TfConfig>($, '/config')
      await update($, snapA, s => ({ ...s, config }))
    } else if (tab === 'projects') {
      const { projects } = await api<{ projects: TfProject[] }>($, '/projects')
      await update($, snapA, s => ({ ...s, projects }))
    } else if (tab === 'agents') {
      await refreshAgents($)
    }
  } catch {
    // the state call already says the dispatcher is down
  }
}

const today = (): string => {
  const d = new Date()

  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

/** The "Agents" tab's filters as the dispatcher's query parameters. */
function agentsQuery(f: AgentFilters, taskId: number | undefined): string {
  let q = `/agents?${here()}&limit=40`
  if (f.scope === 'all') {
    q += '&all=1'
  }
  if (f.model !== 'all') {
    q += `&model=${f.model}`
  }
  if (f.day === 'today') {
    q += `&day=${today()}`
  }
  if (f.task === 'current' && taskId) {
    q += `&task=${taskId}`
  }

  return q
}

type AgentsReply = { agents?: TfAgent[]; active?: TfAgent[]; now?: TfAgent[]; history?: TfAgent[] }

/** An agent's last step in words: its last tool and what it touched, else the start of its last line. */
function lastAction(got: readonly { role: string; text: string; toolUses: readonly { tool: string; input: Record<string, unknown> }[] }[]): string {
  const m = [...got].reverse().find(x => x.role === 'assistant')
  if (!m) {
    return ''
  }
  const t = m.toolUses[m.toolUses.length - 1]
  if (t) {
    const raw = t.input.file_path ?? t.input.path ?? t.input.pattern ?? t.input.command ?? t.input.query ?? t.input.url
    const what = typeof raw === 'string' ? cut(raw.split(/[\\/]/).pop() || raw, 40) : ''

    return `${toolWords([t.tool])}${what ? ` (${what})` : ''}`
  }

  return cut(m.text.trim().split('\n')[0] ?? '', 80)
}

async function refreshAgents($: E): Promise<void> {
  const view = await read($, viewA)
  const filters = view.filters ?? NO_FILTERS
  let got: AgentsReply | null = null
  try {
    got = await api<AgentsReply>($, agentsQuery(filters, (await read($, snapA)).state.task?.id))
  } catch {
    // tickets are optional: the app's own list still shows
  }
  const listed = await $.agent.list()
  const mine: LiveAgent[] = listed
    .slice()
    .sort((a, b) => b.startTime - a.startTime)
    .slice(0, 12)
    .map(a => ({
      id: a.id,
      label: (a.description || a.label || a.type).slice(0, 60),
      type: a.type,
      model: a.model ?? '',
      effort: a.effort === undefined ? '' : String(a.effort),
      status: a.taskStatus,
      tokens: a.tokenCount,
      started: a.startTime,
      last: '',
    }))
  for (const a of mine) {
    if (a.status !== 'running') {
      continue
    }
    try {
      const last = await $.session.messages({ agentId: a.id, last: 3 })
      a.last = Array.isArray(last) ? lastAction(last) : ''
    } catch {
      // its messages are not readable now: no last action shown
    }
  }
  const chosen = mine.find(a => a.id === view.agent) ?? mine[0]
  let log: LogRow[] = []
  if (chosen) {
    try {
      const got = await $.session.messages({ agentId: chosen.id, last: 14 })
      if (Array.isArray(got)) {
        log = got.map(m => {
          const text = m.text.trim().slice(0, 1800)
          const did = toolWords(m.toolUses.map(t => t.tool))
          if (m.role !== 'assistant') {
            return { who: 'Task for the agent', text: cut(taskWords(text), 500) }
          }

          return { who: 'Agent', text: cut(text, 700) + (did ? `${text ? '\n' : ''}(${did})` : '') }
        }).filter(r => r.text)
      }
    } catch {
      log = [{ who: 'Task-Flow', text: 'This agent\'s messages are not available right now.' }]
    }
  }
  const next = { agents: mine, log, logOf: chosen?.id ?? '' }
  if (got) {
    const all = got.agents ?? []
    const reply = got
    await update($, snapA, s => ({
      ...s,
      agents: all,
      agentsNow: reply.now ?? reply.active ?? all.filter(t => t.live),
      agentsHistory: reply.history ?? all.filter(t => t.status !== 'open'),
    }))
  }
  await update($, liveA, l =>
    JSON.stringify({ agents: l.agents, log: l.log, logOf: l.logOf }) === JSON.stringify(next) ? l : { ...l, ...next },
  )
}

/** One notification per event, even with several chats open: the first chat to claim it tells. */
async function announce($: E, events: readonly TfEvent[]): Promise<void> {
  for (const ev of events) {
    let text = ''
    if (ev.kind === 'question.new') {
      text = `Your answer is needed: ${String(ev.data.text ?? '')}`
    } else if (ev.kind === 'context.red') {
      text = 'Chat context is over 600k. Work goes on; start a new chat whenever convenient for you.'
    } else if (ev.kind === 'stalled') {
      text = 'The orchestrator stopped though work remains. Open the chat and press "Continue".'
    } else if (ev.kind === 'task.done') {
      text = `Task done: ${String(ev.data.title ?? '')}`
    }
    if (!text) {
      continue
    }
    try {
      const seen = await $.store.get('announced', { isVersioned: true })
      if (typeof seen.value === 'number' && seen.value >= ev.id) {
        continue
      }
      const claim = await $.store.set('announced', ev.id, { ifVersion: seen.version })
      if (!claim.isSet) {
        continue
      }
    } catch {
      // no shared store: tell anyway
    }
    $.ui.toast(text)
    void $.ui.notify(text, { title: TITLE, key: `tf-${ev.id}` }).catch(() => undefined)
  }
}

/** Tell the dispatcher what the app measures: real limits and how full the context is. */
async function sample($: E): Promise<void> {
  await ids($)
  const u = await $.session.usage()
  const week = u.rateLimits.find(r => r.kind === 'seven_day')
  const five = u.rateLimits.find(r => r.kind === 'five_hour')
  const tokens = u.context.tokens ?? Math.round(((u.context.percent ?? 0) / 100) * u.context.window)
  const key = `${tokens}|${week?.percentUsed}|${five?.percentUsed}`
  if (key === lastSampleKey) {
    return
  }
  lastSampleKey = key
  let ctx: TfState['context']
  try {
    const out = await api<{ context?: TfState['context'] }>($, '/sample', {
      path: cwd,
      session: sid,
      context_tokens: tokens,
      window: u.context.window,
      limits: u.rateLimits.map(r => ({ kind: r.kind, percent: r.percentUsed, resets_at: r.resetsAt ?? null })),
    })
    ctx = out.context
  } catch {
    // dispatcher down: draw from what the app says alone
  }
  const next: Bar = {
    level: ctx?.level ?? (tokens >= MARK ? 'red' : tokens >= MARK * 0.8 ? 'yellow' : 'green'),
    fill: ctx?.fill ?? Math.min(1, tokens / MARK),
    tokens,
    threshold: ctx?.threshold ?? MARK,
    week: week?.percentUsed ?? null,
    five: five?.percentUsed ?? null,
    weekReset: week?.resetsAt ?? null,
    fiveReset: five?.resetsAt ?? null,
  }
  await update($, barA, () => next)
}

// ---------- what the buttons do ----------
function guard($: E, work: () => Promise<void>): () => Promise<void> {
  return async () => {
    try {
      await work()
    } catch (err) {
      $.ui.toast(`Task-Flow: ${msg(err)}`)
    }
  }
}

/** Idle: send the draft under a mode mark the plugin's hooks read. */
async function sendMode($: E, mode: string, isTextNeeded: boolean): Promise<void> {
  const draft = (await $.prompt.read()).text.trim()
  if (!draft && isTextNeeded) {
    $.ui.toast(`Write a message in the prompt box first, then press "${mode}".`)
    return
  }
  // The send is not awaited: it may settle only when the turn does. The draft is cleared
  // after the send is on its way, so a refused clear never loses the message.
  void $.prompt
    .submit({
      text: `[mode: ${mode}]${draft ? `\n${draft}` : ''}`,
      asUser: true,
      consent: `Mode button "${mode}" pressed`,
    })
    .catch(err => $.ui.toast(`Task-Flow: could not send — ${msg(err)}`))
  await clearDraft($)
}

async function clearDraft($: E): Promise<void> {
  try {
    await $.prompt.fill({ text: '' })
  } catch {
    // the draft stays in the box: nothing is lost
  }
}

/** Working: an addendum goes to the inbox; the hooks hand it to the orchestrator at its next step. */
async function sendAddendum($: E, isForce: boolean): Promise<void> {
  const draft = (await $.prompt.read()).text.trim()
  if (!draft) {
    $.ui.toast('Write the addendum in the prompt box first.')
    return
  }
  await ids($)
  try {
    await api($, '/inbox', { path: cwd, text: draft, force: isForce })
  } catch {
    // dispatcher down: straight into the running turn
    void $.prompt
      .submit({ text: `[mode: ${isForce ? 'force-addendum' : 'addendum'}]\n${draft}`, asUser: true, wait: false })
      .catch(err => $.ui.toast(`Task-Flow: could not send — ${msg(err)}`))
  }
  await clearDraft($)
  $.ui.toast(
    isForce
      ? 'Urgent addendum sent: the orchestrator gets it right after the current action.'
      : 'Addendum accepted: the orchestrator takes it into account at its next step; the work is not interrupted.',
  )
}

async function softStop($: E): Promise<void> {
  await ids($)
  try {
    await api($, '/stop', { path: cwd })
  } catch {
    void $.prompt
      .submit({
        text: 'STOP from the owner: finish the current step, make a save point, report briefly and stop.',
        asUser: true,
        wait: false,
      })
      .catch(() => undefined)
  }
  $.ui.toast('Stop: the orchestrator finishes the current step, saves its state and stops.')
}

async function hardStop($: E): Promise<void> {
  const live = await read($, liveA)
  if (!live.turnId) {
    // no turn the mod knows of (agents in the background, or the mod loaded mid-turn): raise the stop flag —
    // agents finish their action and no new ones start; a turn the mod cannot see is stopped with Esc
    await ids($)
    try {
      await api($, '/stop', { path: cwd, force: true })
    } catch {
      $.ui.toast('Nothing to stop right now. If Claude is still working, press Esc.')
      return
    }
    $.ui.toast('Stop accepted: agents finish their current action, no new ones start. If Claude is still working, press Esc.')
    return
  }
  await $.turn.abort({ turnId: live.turnId })
  await update($, liveA, l => ({ ...l, isWorking: false, turnId: '' }))
  $.ui.toast('Stopped at once. The work up to the last save point is intact; "Continue" picks up where it stopped.')
}

/** "Watchman": put the on (or off) text into the prompt box; the owner adds his wishes and sends it himself. */
async function toggleWatch($: E): Promise<void> {
  const w = await api<TfWatch>($, '/watch')
  const text = w.on ? w.stop_prompt : w.prompt
  if (!text) {
    throw new Error('the dispatcher gave no text for the watchman')
  }
  // the owner's draft is never lost: the watchdog's text goes after it, past an empty line
  let draft = ''
  let isRead = true
  try {
    draft = (await $.prompt.read()).text.trimEnd()
  } catch {
    isRead = false // the box cannot be read: add after whatever is there, never over it
  }
  const filled = isRead
    ? await $.prompt.fill({ text: draft.trim() ? `${draft}\n\n${text}` : text })
    : await $.prompt.fill({ text: `\n\n${text}`, mode: 'append' })
  if (!filled.isFilled) {
    $.ui.toast('Could not put the text into the prompt box.')
    return
  }
  const kept = draft.trim() ? 'Your text in the prompt box is kept; the watchman text is added after it. ' : ''
  $.ui.toast(kept + (w.on ? 'Send this message — the watchman turns off.' : 'Add your wishes (if any) and send it — the watchman turns on'))
}

/** "Answer from the prompt box": the draft in the prompt box answers the question. */
async function answerFromBox($: E, id: number): Promise<void> {
  const draft = (await $.prompt.read()).text.trim()
  if (!draft) {
    $.ui.toast('The prompt box is empty: write your answer there or press one of the options.')
    return
  }
  await api($, '/answer', { id, text: draft })
  await clearDraft($)
  await refresh($)
  $.ui.toast('Answer passed to the orchestrator.')
}

async function openPane($: E, tab?: Tab): Promise<void> {
  if (tab) {
    await update($, viewA, v => ({ ...v, tab }))
  }
  await $.ui.open({ id: PANE, title: TITLE })
  const view = await read($, viewA)
  void refresh($)
  void refreshTab($, view.tab)
}

async function setConfig($: E, body: Record<string, unknown>): Promise<void> {
  const config = await api<TfConfig>($, '/config', body)
  await update($, snapA, s => ({ ...s, config }))
  $.ui.toast('Task-Flow: model settings saved; they apply from the next assignment.')
}

// ---------- drawing helpers ----------
const cut = (s: string, n: number): string => (s.length > n ? `${s.slice(0, n - 1)}…` : s)
const slotName = (s: Slot | undefined): string => (s ? s.model + (s.effort ? ` · ${s.effort}` : '') : '—')
const LEVEL_COLOR = { green: 'success', yellow: 'warning', red: 'error', '': 'inactive' } as const
const CLASS_TITLE: Record<string, string> = {
  low: 'simple', mid: 'medium', high: 'complex', risk: 'risky',
  'low!': 'simple, risky', 'mid!': 'medium, risky', 'high!': 'complex, risky',
}
/** The model table's rows in the owner's order. */
const POLICY_ORDER = ['low', 'mid', 'high', 'risk']
/** Tokens in short: 12k. */
const kTok = (n: number): string => (n < 1000 ? String(Math.round(n)) : `${Math.round(n / 1000)}k`)
/** "opus:high" → "opus · high"; the effort added when the slot does not carry it. */
const modelName = (t: { model: string; effort?: string | null }): string =>
  t.model.includes(':') ? t.model.replace(':', ' · ') : t.model + (t.effort ? ` · ${t.effort}` : '')
const shareText = (n: number | null | undefined): string => (n === null || n === undefined ? 'no data' : `${n}%`)
/** An ISO time as the owner reads it: "14:05" today, "08.12 14:05" another day. */
function when(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) {
    return iso
  }
  const hm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  const n = new Date()
  const same = d.getDate() === n.getDate() && d.getMonth() === n.getMonth() && d.getFullYear() === n.getFullYear()

  return same ? hm : `${String(d.getDate()).padStart(2, '0')}.${String(d.getMonth() + 1).padStart(2, '0')} ${hm}`
}
/** "2026-12-06" → "06.12" */
const dayName = (key: string): string => (/^\d{4}-\d{2}-\d{2}$/.test(key) ? `${key.slice(8, 10)}.${key.slice(5, 7)}` : key)
function ledgerOf(u: TfUsage | null): Ledger | null {
  const l = u?.ledger
  if (!l || l.error !== undefined || !Array.isArray((l as Ledger).by_model)) {
    return null
  }

  return l as Ledger
}
const watchLabel = (st: TfState): string =>
  st.watch?.on ? `Watchman: on${st.watch.interventions > 0 ? ` · stepped in ${st.watch.interventions}` : ''}` : 'Watchman'
const watchLine = (st: TfState): string =>
  st.watch?.on
    ? `Watchman: on, last check ${st.watch.last ?? '—'}, interventions ${st.watch.interventions}`
    : 'Watchman is off'
const waitLine = (lw: NonNullable<TfState['limit_wait']>): string =>
  lw.until ? `Waiting for the limit reset until ${lw.until}` : 'Waiting for the 5-hour limit reset'
const STATUS_TITLE: Record<string, string> = {
  open: 'working', pass: 'accepted', fail: 'failed', late_fail: 'defect found later', cancelled: 'cancelled',
  running: 'working', completed: 'finished', failed: 'error', killed: 'stopped', pending: 'pending', paused: 'paused',
  active: 'in progress', queue: 'queued', waiting: 'waiting for you', finished: 'finished',
}
const ROLE_TITLE: Record<string, string> = {
  executor: 'Executor', architect: 'Architect', arbiter: 'Arbiter', critic: 'Critic', reviewer: 'Reviewer',
  final_reviewer: 'Final review', summarizer: 'Summary', analyst: 'Analyst', scout: 'Scout',
  orchestrator: 'Orchestrator', researcher: 'Researcher', observer: 'Observer',
}
/** What each helper is for, in the owner's words. */
const ROLE_DOES: Record<string, string> = {
  executor: 'does a plan step', architect: 'designs the structure', arbiter: 'settles a disputed question', critic: 'looks for a better solution',
  reviewer: 'checks the work done', final_reviewer: 'checks the whole task', summarizer: 'summarizes your message',
  analyst: 'looks at which models cope', scout: 'searches the project code',
  researcher: 'searches the internet', observer: 'looks from the side, only when the script noticed something wrong',
}
const TOOL_DOES: Record<string, string> = {
  Read: 'read files', Grep: 'searched the code', Glob: 'searched the code', Bash: 'ran commands', PowerShell: 'ran commands',
  Edit: 'edited files', Write: 'edited files', MultiEdit: 'edited files', NotebookEdit: 'edited files',
  WebSearch: 'searched the internet', WebFetch: 'read web pages', Agent: 'called a helper', Task: 'called a helper',
}
const toolWords = (names: readonly string[]): string =>
  [...new Set(names.map(n => TOOL_DOES[n] ?? (n.includes('tf_') ? 'updated tasks' : 'used tools')))].join(', ')

/** The task text an agent got: drop the ticket line and keep what a person would call "the task". */
function taskWords(text: string): string {
  const lines = text.split('\n').map(l => l.trim()).filter(l => l !== '' && !l.startsWith('TF-TICKET'))
  const stop = lines.findIndex(l => l.startsWith('Context (collected by script'))

  return (stop >= 0 ? lines.slice(0, stop) : lines).slice(0, 6).join('\n')
}

type Now = { text: string; color?: 'success' | 'warning' | 'error'; isBusy: boolean }

/** One honest line: what the chat is doing right now. Silent does not mean dead — agents may work in the background. */
function nowLine(st: TfState, isTurnLive: boolean, isStale = false): Now {
  const a = st.activity
  if (isTurnLive) {
    return { text: '● Orchestrator is working', color: 'success', isBusy: true }
  }
  if (isStale) {
    // the dispatcher does not answer: what it said last may be long over — believe only the app's own turn
    return { text: 'No connection to the dispatcher — cannot see what the agents are doing', color: 'warning', isBusy: false }
  }
  if (st.busy === true) {
    // the store says work goes on behind a silent chat: agents with tickets, or background work the hooks saw
    const why = (st.busy_why ?? '')
      .replace('working in background — ', '')
      .replace(/^agent ([a-z_]+)$/, (_m: string, role: string) => `agent: ${(ROLE_TITLE[role] ?? role).toLowerCase()}`)
    if (why.startsWith('orchestrator') || (!why && (a?.kind === 'working' || a?.kind === 'blocked'))) {
      return { text: `● ${why ? `Orchestrator${why.slice('orchestrator'.length)}` : 'Orchestrator is working'}`, color: 'success', isBusy: true }
    }
    const ago = a && a.kind === 'background' && a.minutes >= 1 ? ` (${Math.round(a.minutes)} min)` : ''

    return { text: `● Agents working in background${ago}${why ? `: ${cut(why, 70)}` : ''}`, color: 'success', isBusy: true }
  }
  if (!a) {
    return { text: 'Idle', isBusy: false }
  }
  const ago = a.minutes >= 1 ? ` (${Math.round(a.minutes)} min)` : ''
  // a 2.1 dispatcher sent busy: false — nothing runs, whatever the hooks said last; the activity decides only for an older one
  const isOld = st.busy === undefined
  if (a.kind === 'background') {
    if (!isOld) {
      return { text: 'Idle', isBusy: false }
    }
    return { text: `● Agents working in background${ago}: ${cut(a.text.replace('working in background — ', ''), 70)}`, color: 'success', isBusy: true }
  }
  if (a.kind === 'stalled') {
    return { text: '■ Stopped though work remains — press "Continue"', color: 'error', isBusy: false }
  }
  if (a.kind === 'owner') {
    return { text: `Waiting for you — ${cut(a.text.replace('waiting for you: ', ''), 70)}`, color: 'warning', isBusy: false }
  }
  if (a.kind === 'owner_stop') {
    return { text: 'Stopped with the "Stop" button. "Continue" goes on', color: 'warning', isBusy: false }
  }
  if (a.kind === 'done') {
    return { text: '✓ All done, the queue is empty', color: 'success', isBusy: false }
  }
  if (a.kind === 'working' || a.kind === 'blocked') {
    // the hooks saw work, the app shows no live turn: it was interrupted, or the turn is just changing hands
    return isOld && a.minutes < 2
      ? { text: '● Orchestrator is working', color: 'success', isBusy: true }
      : { text: 'Interrupted. "Continue" goes on', color: 'warning', isBusy: false }
  }

  return { text: 'Idle', isBusy: false }
}

const TABS: readonly { id: Tab; label: string }[] = [
  { id: 'home', label: 'Overview' },
  { id: 'agents', label: 'Agents' },
  { id: 'usage', label: 'Usage' },
  { id: 'models', label: 'Models' },
  { id: 'projects', label: 'Projects' },
  { id: 'questions', label: 'Questions' },
]

function meter(fill: number): string {
  const on = Math.max(0, Math.min(10, Math.round(fill * 10)))
  return '▰'.repeat(on) + '▱'.repeat(10 - on)
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    cwd = ''
    sid = ''
    await $.command.register({ name: 'tf', description: 'Task-Flow: open the panel (agents, usage, models, projects, questions)' })
    $.clock.every(5000, () => {
      tick += 1
      void (async () => {
        await refresh($)
        if (tick % 2 === 0) {
          await sample($).catch(() => undefined)
        }
        if (tick % 3 === 0) {
          const panes = await $.ui.panes()
          if (panes.some(p => p.id === PANE)) {
            await refreshTab($, (await read($, viewA)).tab)
          }
        }
      })().catch(() => undefined)
    })
    void refresh($).catch(() => undefined)
    void sample($).catch(() => undefined)

    return next(e)
  })

  on('command.run', { command: 'tf' }, async $ => {
    await openPane($)

    return { text: 'Task-Flow panel opened.' }
  })

  on('turn.start', async ($, e, next) => {
    if (e.agentId === undefined) {
      await update($, liveA, l => ({ ...l, isWorking: true, turnId: e.turnId }))
    }

    return next(e)
  })

  on('turn.complete', async ($, e, next) => {
    if (e.agentId === undefined) {
      await update($, liveA, l => ({ ...l, isWorking: false, turnId: '' }))
      void sample($).catch(() => undefined)
      void refresh($).catch(() => undefined)
    }

    return next(e)
  })

  on('session.measure', ($, e, next) => {
    void sample($).catch(() => undefined)

    return next(e)
  })

  // ---------- the band above the prompt ----------
  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.props.hasSurvey) {
      return next(e)
    }
    const { Box, Text, Button } = $.ui.resolve(e)
    const snap = await read($, snapA)
    const bar = await read($, barA)
    const live = await read($, liveA)
    const st = snap.state
    const isTurnLive = e.props.isWorking || live.isWorking
    // the dispatcher is down: its last word is stale, only the app's own turn counts
    const isStale = !snap.ok && snap.error !== ''
    const now = nowLine(st, isTurnLive, isStale)
    // working: a live turn, or the store says agents work in the background, or (older dispatcher) the hooks' last word
    const isWorking = isStale ? isTurnLive : isTurnLive || st.busy === true || now.isBusy
    const questions = st.questions_count ?? st.questions?.length ?? 0
    const watch = <Button key="watch" label={watchLabel(st)} onPress={guard($, () => toggleWatch($))} />
    const week = bar.week ?? st.limits?.seven_day?.percent ?? null
    const task = st.task
    const color = LEVEL_COLOR[bar.level]

    const status = (
      <Box flexDirection="row" flexWrap="wrap" columnGap="lg" rowGap="xs">
        <Text bold>{st.project?.name ?? TITLE}</Text>
        {task && (
          <Text>
            {cut(task.title, 44)} · {task.progress.percent}%
          </Text>
        )}
        <Text color={now.color}>{now.text}</Text>
        {bar.level !== '' && (
          <Text color={color}>
            Context {meter(bar.fill)} {Math.round(bar.tokens / 1000)}k of {Math.round(bar.threshold / 1000)}k
            {bar.level === 'red' ? ' — a lot, but work goes on' : ''}
          </Text>
        )}
        {week !== null && <Text color={week >= 90 ? 'error' : week >= 70 ? 'warning' : undefined}>Week {Math.round(week)}%</Text>}
        {questions > 0 && <Text color="warning">Waiting for answers: {questions}</Text>}
        {st.stop === true && <Text color="warning">Stop accepted</Text>}
        {st.limit_wait && <Text color="warning">{waitLine(st.limit_wait)}</Text>}
        {!snap.ok && snap.error !== '' && <Text dimColor>{cut(snap.error, 60)}</Text>}
      </Box>
    )

    if (e.props.isCollapsed) {
      return status
    }

    return (
      <Box flexDirection="column">
        {status}
        {isWorking ? (
          <Box flexDirection="row" flexWrap="wrap" gap="md">
            <Button key="add" label="Add" variant="primary" onPress={guard($, () => sendAddendum($, false))} />
            <Button key="force" label="Urgent" onPress={guard($, () => sendAddendum($, true))} />
            <Button key="stop" label="Stop" onPress={guard($, () => softStop($))} />
            <Button key="kill" label="Stop now" onPress={guard($, () => hardStop($))} />
            <Button key="pane" label="Panel" onPress={guard($, () => openPane($))} />
            {questions > 0 && <Button key="q" label={`Questions (${questions})`} onPress={guard($, () => openPane($, 'questions'))} />}
            {watch}
          </Box>
        ) : (
          <Box flexDirection="row" flexWrap="wrap" gap="md">
            <Button key="dev" label="Development" variant="primary" onPress={guard($, () => sendMode($, 'development', true))} />
            <Button key="go" label="Continue" onPress={guard($, () => sendMode($, 'continue', false))} />
            <Button key="spec" label="Spec / Plan" onPress={guard($, () => sendMode($, 'spec', true))} />
            <Button key="audit" label="Audit" onPress={guard($, () => sendMode($, 'audit', true))} />
            <Button key="talk" label="Discussion" onPress={guard($, () => sendMode($, 'discussion', true))} />
            <Button key="proj" label="Projects" onPress={guard($, () => openPane($, 'projects'))} />
            <Button key="pane" label="Panel" onPress={guard($, () => openPane($))} />
            {questions > 0 && <Button key="q" label={`Questions (${questions})`} onPress={guard($, () => openPane($, 'questions'))} />}
            {watch}
          </Box>
        )}
      </Box>
    )
  })

  // ---------- the pane ----------
  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button, Input, Select, Progress } = $.ui.resolve(e)
    const snap = await read($, snapA)
    const bar = await read($, barA)
    const view = await read($, viewA)
    const live = await read($, liveA)
    const form = await read($, formA)
    const st = snap.state
    const questions = st.questions ?? []
    const asked = st.questions_count ?? questions.length

    const go = (tab: Tab) =>
      guard($, async () => {
        await update($, viewA, v => ({ ...v, tab }))
        await refreshTab($, tab)
      })

    const tabs = (
      <Box flexDirection="row" flexWrap="wrap" gap="md">
        {TABS.map(t => (
          <Button
            key={`tab-${t.id}`}
            label={t.id === 'questions' && asked > 0 ? `${t.label} (${asked})` : t.label}
            variant={view.tab === t.id ? 'primary' : 'secondary'}
            onPress={go(t.id)}
          />
        ))}
      </Box>
    )

    const down = !snap.ok && snap.error !== '' && (
      <Text color="warning">
        {snap.error}. Mode buttons work without the dispatcher too; the numbers appear when it answers.
      </Text>
    )

    let body
    if (view.tab === 'home') {
      const task = st.task
      const week = st.limits?.seven_day
      const five = st.limits?.five_hour
      const b = st.backups
      body = (
        <Box flexDirection="column" rowGap="lg">
          <Box flexDirection="column">
            <Text bold>{st.project ? st.project.name : 'This folder is not a Task-Flow project yet'}</Text>
            {st.project ? (
              <Text dimColor>
                {STATUS_TITLE[st.project.status] ?? st.project.status} · priority {st.project.priority} · model profile: {st.profile ?? '—'}
              </Text>
            ) : (
              <Text dimColor>Write a task and press "Development" — the project memory is created by itself.</Text>
            )}
          </Box>
          <Box flexDirection="column">
            <Text bold>Now</Text>
            <Text color={nowLine(st, live.isWorking, !snap.ok && snap.error !== '').color}>
              {nowLine(st, live.isWorking, !snap.ok && snap.error !== '').text}
            </Text>
            {(st.flags ?? []).map(fl => (
              <Text color="warning">Noticed: {fl.text}</Text>
            ))}
            {st.limit_wait && <Text color="warning">{waitLine(st.limit_wait)}</Text>}
          </Box>
          <Box flexDirection="column">
            <Text bold>Watchman</Text>
            <Text color={st.watch?.on ? 'success' : undefined}>{watchLine(st)}</Text>
            <Text dimColor>
              Every {st.watch?.interval ?? 10} min the watchman checks whether the work has stopped, and continues it by itself.
            </Text>
            <Box flexDirection="row" gap="md">
              <Button
                key="watch-home"
                label={st.watch?.on ? 'Turn off the watchman' : 'Turn on the watchman'}
                onPress={guard($, () => toggleWatch($))}
              />
            </Box>
          </Box>
          {task && (
            <Box flexDirection="column">
              <Progress
                label={cut(task.title, 60)}
                value={task.progress.done}
                max={Math.max(1, task.progress.total)}
                valueText={`${task.progress.percent}% · phase ${task.progress.phase} of ${task.progress.phases}`}
              />
              {task.next !== '' && <Text dimColor>Next: {cut(task.next, 90)}</Text>}
            </Box>
          )}
          {(st.queue?.length ?? 0) > 0 && (
            <Box flexDirection="column">
              <Text bold>Queue</Text>
              {(st.queue ?? []).slice(0, 8).map((q, i) => (
                <Text dimColor={q.status !== 'active'}>
                  {i + 1}. {cut(q.title, 60)} — {STATUS_TITLE[q.status] ?? q.status}, {q.percent}%
                  {q.wait_reason ? ` (${cut(q.wait_reason, 40)})` : ''}
                </Text>
              ))}
              {(st.inbox_pending ?? 0) > 0 && <Text dimColor>Addenda waiting for delivery: {st.inbox_pending}</Text>}
            </Box>
          )}
          <Box flexDirection="column">
            <Text bold>Context of this chat</Text>
            <Progress
              label={bar.level === 'red' ? 'Past the mark — work goes on' : bar.level === 'yellow' ? 'Close to the mark' : 'Plenty of room'}
              value={Math.round(bar.fill * 100)}
              max={100}
              valueText={`${Math.round(bar.tokens / 1000)}k of ${Math.round(bar.threshold / 1000)}k`}
              color={LEVEL_COLOR[bar.level]}
            />
            <Text dimColor>
              The 600k mark is only a reminder: work does not stop because of the context. Start a new chat whenever convenient for you.
            </Text>
            <Box flexDirection="row" gap="md">
              <Button
                key="compact"
                label="Compact context"
                onPress={guard($, async () => {
                  $.ui.toast('Task-Flow: compacting the context…')
                  await $.session.compact()
                })}
              />
              <Button key="reload" label="Refresh" onPress={guard($, async () => { await refresh($); await sample($) })} />
            </Box>
          </Box>
          <Box flexDirection="column">
            <Text bold>Subscription limits</Text>
            <Text>
              Week: {week ? `${Math.round(week.percent)}%` : bar.week !== null ? `${Math.round(bar.week)}%` : 'no data'}
              {week && week.per_hour > 0 ? ` · ${week.per_hour}% used per hour` : ''}
              {week && week.hours_left !== null ? ` · lasts ≈${week.hours_left} h` : ''}
            </Text>
            <Text dimColor>
              5 hours: {five ? `${Math.round(five.percent)}%` : bar.five !== null ? `${Math.round(bar.five)}%` : 'no data'}
            </Text>
          </Box>
          <Box flexDirection="column">
            <Text bold>Backups</Text>
            {!b || !b.installed ? (
              <Text color="warning">Backup guard is not installed (run guard/install.ps1).</Text>
            ) : (
              <Text color={b.alive && !b.error ? 'success' : 'error'}>
                {b.alive ? 'Backup guard is running' : 'Backup guard is not responding!'}
                {b.registered ? (b.last ? ` · last snapshot ${b.last}` : ' · no snapshots yet') : ' · project not protected yet'}
                {b.error ? ` · error: ${cut(b.error, 60)}` : ''}
              </Text>
            )}
          </Box>
        </Box>
      )
    } else if (view.tab === 'agents') {
      const f = view.filters ?? NO_FILTERS
      const chosen = live.agents.find(a => a.id === live.logOf)
      const ticketOf = (id: string) => snap.agentsNow.find(t => t.agent_id === id) ?? snap.agents.find(t => t.agent_id === id)
      const roleOf = (type: string) => type.replace('taskflow:tf-', '').replace('final-reviewer', 'final_reviewer')
      const appOf = (id: string | null) => (id ? live.agents.find(a => a.id === id) : undefined)
      const ticketed = new Set(snap.agentsNow.map(t => t.agent_id ?? ''))
      // a filter by model, day or task hides tickets: an agent missing from the list may still have one, so "no Task-Flow assignment" is not said then
      const isNarrowed = f.model !== 'all' || f.day !== 'all' || f.task !== 'all'
      const loose = isNarrowed ? [] : live.agents.filter(a => a.status === 'running' && !ticketed.has(a.id))
      const filter = (group: keyof AgentFilters, value: string, label: string) => (
        <Button
          key={`f-${group}-${value}`}
          label={label}
          variant={f[group] === value ? 'primary' : 'secondary'}
          onPress={guard($, async () => {
            await update($, viewA, v => ({ ...v, filters: { ...(v.filters ?? NO_FILTERS), [group]: value } as AgentFilters }))
            await refreshAgents($)
          })}
        />
      )
      const counts = (calls: number | null | undefined, tokens: number | null | undefined) =>
        `${calls !== null && calls !== undefined ? ` · calls ${calls}` : ''}${tokens !== null && tokens !== undefined ? ` · ${kTok(tokens)} tokens` : ''}`
      body = (
        <Box flexDirection="column" rowGap="lg">
          <Box flexDirection="column">
            <Box flexDirection="row" flexWrap="wrap" gap="md">
              {filter('scope', 'here', 'this project')}
              {filter('scope', 'all', 'all projects')}
            </Box>
            <Box flexDirection="row" flexWrap="wrap" gap="md">
              {filter('model', 'all', 'all models')}
              {filter('model', 'sonnet', 'sonnet')}
              {filter('model', 'opus', 'opus')}
              {filter('model', 'haiku', 'haiku')}
            </Box>
            <Box flexDirection="row" flexWrap="wrap" gap="md">
              {filter('day', 'all', 'all days')}
              {filter('day', 'today', 'today')}
              {filter('task', 'all', 'all tasks')}
              {filter('task', 'current', 'current task')}
            </Box>
            {f.task === 'current' && !st.task && <Text dimColor>No current task — showing all.</Text>}
          </Box>
          <Box flexDirection="column">
            <Text bold>{snap.agentsNow.length + loose.length > 0 ? `Working now: ${snap.agentsNow.length + loose.length}` : 'No agents are working now'}</Text>
            {snap.agentsNow.map(t => {
              const a = appOf(t.agent_id)

              return (
                <Box flexDirection="column">
                  <Text color="success">
                    ● {ROLE_TITLE[t.role] ?? t.role} · {modelName(t)} — {t.step ? cut(t.step, 60) : (ROLE_DOES[t.role] ?? 'working')}
                  </Text>
                  <Text dimColor>
                    working {Math.round(t.minutes)} min{counts(t.calls, a ? a.tokens : t.tokens)}
                    {a?.last ? ` · last: ${a.last}` : ''}
                  </Text>
                </Box>
              )
            })}
            {loose.map(a => (
              <Box flexDirection="column">
                <Text color="success">
                  ● {ROLE_TITLE[roleOf(a.type)] ?? cut(a.label, 50)}{a.model ? ` · ${a.model}${a.effort ? ` · ${a.effort}` : ''}` : ''} (no Task-Flow assignment)
                </Text>
                <Text dimColor>
                  {counts(null, a.tokens).replace(/^ · /, '')}
                  {a.last ? ` · last: ${a.last}` : ''}
                </Text>
              </Box>
            ))}
            <Text dimColor>Agents are the orchestrator's helpers. This is view only; to tell them something, use the "Add" and "Stop" buttons.</Text>
          </Box>
          {live.agents.length > 0 && (
            <Box flexDirection="column">
              <Text bold>Agents of this chat — press one to see what it did</Text>
              <Box flexDirection="row" flexWrap="wrap" gap="md">
                {live.agents.map(a => {
                  const t = ticketOf(a.id)
                  const role = t ? t.role : roleOf(a.type)
                  const name = `${ROLE_TITLE[role] ?? role}${t?.step ? ` · ${t.step.split(' ')[0]}` : ''}${t?.model ?? a.model ? ` · ${t?.model ?? a.model}` : ''}`

                  return (
                    <Button
                      key={`ag-${a.id}`}
                      label={`${a.status === 'running' ? '● ' : ''}${cut(name, 28)}`}
                      variant={a.id === live.logOf ? 'primary' : 'secondary'}
                      onPress={guard($, async () => {
                        await update($, viewA, v => ({ ...v, agent: a.id }))
                        await refreshAgents($)
                      })}
                    />
                  )
                })}
              </Box>
            </Box>
          )}
          {chosen && (
            <Box flexDirection="column">
              <Text bold>
                {ROLE_TITLE[ticketOf(chosen.id)?.role ?? roleOf(chosen.type)] ?? chosen.label} — {STATUS_TITLE[chosen.status] ?? chosen.status}
              </Text>
              <Text dimColor>
                {ROLE_DOES[ticketOf(chosen.id)?.role ?? roleOf(chosen.type)] ?? cut(chosen.label, 60)}
                {ticketOf(chosen.id)?.step ? `: ${cut(ticketOf(chosen.id)?.step ?? '', 60)}` : ''} · spent {kTok(chosen.tokens)} tokens
              </Text>
              {live.log.length === 0 && <Text dimColor>It has not written anything yet.</Text>}
              {live.log.map(r => (
                <Box flexDirection="column" marginTop="md">
                  <Text bold dimColor>{r.who}</Text>
                  <Text>{r.text}</Text>
                </Box>
              ))}
            </Box>
          )}
          <Box flexDirection="column">
            <Text bold>History (latest first)</Text>
            {snap.agentsHistory.length === 0 && <Text dimColor>Empty so far.</Text>}
            {snap.agentsHistory.slice(0, 25).map(t => (
              <Text color={t.status === 'fail' || t.status === 'late_fail' ? 'warning' : undefined}>
                {t.at} · {ROLE_TITLE[t.role] ?? t.role} · {modelName(t)} · {t.step ? cut(t.step, 44) : (ROLE_DOES[t.role] ?? 'assignment')}
                {t.project ? ` · ${t.project}` : ''} · {Math.round(t.minutes)} min{counts(t.calls, t.tokens)} — {t.result ?? STATUS_TITLE[t.status] ?? t.status}
              </Text>
            ))}
          </Box>
        </Box>
      )
    } else if (view.tab === 'usage') {
      const u = snap.usage
      const led = ledgerOf(u)
      const weekPct = bar.week ?? st.limits?.seven_day?.percent ?? u?.limits?.seven_day?.percent ?? null
      const weekReset = bar.weekReset ?? st.limits?.seven_day?.resets_at ?? u?.limits?.seven_day?.resets_at ?? null
      const fivePct = bar.five ?? st.limits?.five_hour?.percent ?? u?.limits?.five_hour?.percent ?? null
      const fiveReset = bar.fiveReset ?? st.limits?.five_hour?.resets_at ?? u?.limits?.five_hour?.resets_at ?? null
      const ledgerRow = (r: LedgerRow, name: string) => (
        <Text>
          {name}: {shareText(r.share)} · calls {r.calls} · {kTok(r.output)} response tokens
        </Text>
      )
      const policy = u ? Object.entries(u.routing.policy).sort(([a], [b]) => (POLICY_ORDER.indexOf(a) + 1 || 99) - (POLICY_ORDER.indexOf(b) + 1 || 99)) : []
      body = (
        <Box flexDirection="column" rowGap="lg">
          <Box flexDirection="column">
            <Text bold>Subscription limits (from the app)</Text>
            <Text color={weekPct !== null && weekPct >= 90 ? 'error' : weekPct !== null && weekPct >= 70 ? 'warning' : undefined}>
              {weekPct !== null ? `Week ${Math.round(weekPct)}%${weekReset ? ` (resets ${when(weekReset)})` : ''}` : 'Week: no data'}
            </Text>
            <Text>
              {fivePct !== null ? `5 hours ${Math.round(fivePct)}%${fiveReset ? ` (resets ${when(fiveReset)})` : ''}` : '5 hours: no data'}
            </Text>
            {st.limit_wait && <Text color="warning">{waitLine(st.limit_wait)}</Text>}
          </Box>
          {!u ? (
            <Text dimColor>Loading…</Text>
          ) : (
            <Box flexDirection="column" rowGap="lg">
              <Box flexDirection="column">
                <Text bold>Who spends (share of the project's usage over {led?.days ?? 7} days)</Text>
                {!led ? (
                  <Text dimColor>no data</Text>
                ) : (
                  <Box flexDirection="column">
                    <Text dimColor>Share is the part of all of this project's usage; counted from the chat logs, each model reply once.</Text>
                    <Text bold>By model</Text>
                    {led.by_model.length === 0 && <Text dimColor>no data</Text>}
                    {led.by_model.map(r => ledgerRow(r, r.key))}
                    <Text bold>By role</Text>
                    {led.by_role.length === 0 && <Text dimColor>no data</Text>}
                    {led.by_role.map(r => ledgerRow(r, ROLE_TITLE[r.key] ?? r.key))}
                    <Text>Orchestrator (the chat itself): {shareText(led.orchestrator_share)}</Text>
                    <Text bold>By day</Text>
                    {led.by_day.length === 0 && <Text dimColor>no data</Text>}
                    {led.by_day.map(r => ledgerRow(r, dayName(r.key)))}
                  </Box>
                )}
              </Box>
              <Box flexDirection="column">
                <Text bold>By task</Text>
                {u.by_task.length === 0 && <Text dimColor>no data</Text>}
                {u.by_task.slice(0, 10).map(r => (
                  <Text>
                    {cut(r.title ?? String(r.key ?? ''), 50)}: {r.percent !== null && r.percent !== undefined ? `≈${r.percent}% of the week, estimate` : 'no data'}
                  </Text>
                ))}
              </Box>
              {policy.length > 0 && (
                <Text>Model table: {policy.map(([cls, slot]) => `${CLASS_TITLE[cls] ?? cls} → ${slot}`).join(', ')}</Text>
              )}
              <Box flexDirection="column">
                <Text bold>Log: who, when and why</Text>
                {u.switches.length === 0 && <Text dimColor>Empty so far.</Text>}
                {u.switches.slice(-15).reverse().map(ev => (
                  <Text dimColor>{describe(ev)}</Text>
                ))}
              </Box>
            </Box>
          )}
        </Box>
      )
    } else if (view.tab === 'models') {
      const c = snap.config
      const effortOptions = (c?.efforts ?? []).map(v => ({ value: v, label: v }))
      const slotRow = (key: string, title: string, slot: Slot, save: (s: Slot) => Promise<void>) => (
        <Box flexDirection="column" marginTop="md">
          <Text>{title}</Text>
          <Box flexDirection="row" gap="md">
            <Select
              key={`m-${key}`}
              label="model"
              options={(c?.models ?? []).map(v => ({ value: v, label: v }))}
              value={slot.model}
              onSelect={v => void guard($, () => save({ model: v, effort: slot.effort }))()}
            />
            <Select
              key={`e-${key}`}
              label="effort"
              options={[{ value: '-', label: 'default' }, ...effortOptions]}
              value={slot.effort ?? '-'}
              onSelect={v => void guard($, () => save({ model: slot.model, effort: v === '-' ? null : v }))()}
            />
          </Box>
        </Box>
      )
      body = !c ? (
        <Text dimColor>Loading…</Text>
      ) : (
        <Box flexDirection="column" rowGap="lg">
          <Box flexDirection="column">
            <Text bold>Profile</Text>
            <Select
              key="profile"
              label="model set"
              options={Object.entries(c.profiles).map(([value, label]) => ({ value, label }))}
              value={c.profile}
              onSelect={v => void guard($, () => setConfig($, { profile: v }))()}
            />
            <Text dimColor>"Economy" is for those without a Max subscription: no Fable, strong roles on Opus. Any role can be changed below.</Text>
          </Box>
          <Box flexDirection="column">
            <Text bold>Executor model ladder</Text>
            <Text dimColor>
              A step first goes to the cheapest suitable model; if it fails once, the step moves one rung up.
            </Text>
            {c.ladder.map((slot, i) =>
              slotRow(`l${i}`, `Rung ${i + 1}`, slot, s => setConfig($, { ladder: c.ladder.map((old, j) => (j === i ? s : old)) })),
            )}
            <Box flexDirection="row" gap="md" marginTop="md">
              <Button
                key="rung-add"
                label="+ rung"
                onPress={guard($, () => setConfig($, { ladder: [...c.ladder, c.ladder[c.ladder.length - 1]] }))}
              />
              {c.ladder.length > 1 && (
                <Button key="rung-del" label="remove last" onPress={guard($, () => setConfig($, { ladder: c.ladder.slice(0, -1) }))} />
              )}
            </Box>
          </Box>
          <Box flexDirection="column">
            <Text bold>Roles</Text>
            {Object.entries(c.roles).map(([role, slot]) =>
              slotRow(`r-${role}`, c.role_titles[role] ?? role, slot, s => setConfig($, { role, model: s.model, effort: s.effort })),
            )}
            {slotRow('r-orchestrator', 'Orchestrator (tip: the model of the chat itself is chosen in the app)', c.orchestrator, s =>
              setConfig($, { role: 'orchestrator', model: s.model, effort: s.effort }),
            )}
          </Box>
          <Box flexDirection="column">
            <Text bold>Which rung we start from now</Text>
            {Object.entries(c.start_policy).map(([cls, model]) => (
              <Text dimColor>
                Tasks ({CLASS_TITLE[cls] ?? cls}): {model}
              </Text>
            ))}
          </Box>
        </Box>
      )
    } else if (view.tab === 'projects') {
      const setForm = (key: keyof Form) => (value: string) => void update($, formA, f => ({ ...f, [key]: value }))
      const setProject = (id: string, body: Record<string, unknown>) =>
        guard($, async () => {
          await api($, '/project', { project: id, ...body })
          await refreshTab($, 'projects')
          await refresh($)
        })
      body = (
        <Box flexDirection="column" rowGap="lg">
          {snap.projects.length === 0 && <Text dimColor>No projects yet.</Text>}
          {snap.projects.map(p => (
            <Box flexDirection="column">
              <Text bold dimColor={p.status === 'finished'}>
                {p.working ? '● ' : ''}
                {p.name} — {STATUS_TITLE[p.status] ?? p.status}
                {p.exists ? '' : ' (folder not found)'}
              </Text>
              <Text dimColor>{p.path}</Text>
              <Box flexDirection="row" gap="md">
                <Select
                  key={`prio-${p.id}`}
                  label="priority"
                  options={[{ value: 'low', label: 'low' }, { value: 'mid', label: 'medium' }, { value: 'high', label: 'high' }]}
                  value={p.priority}
                  onSelect={v => void setProject(p.id, { priority: v })()}
                />
                {p.status === 'finished' ? (
                  <Button key={`open-${p.id}`} label="Back to work" onPress={setProject(p.id, { status: 'active' })} />
                ) : (
                  <Button key={`fin-${p.id}`} label="Finish project" onPress={setProject(p.id, { status: 'finished' })} />
                )}
              </Box>
            </Box>
          ))}
          <Box flexDirection="column">
            <Text bold>New project</Text>
            <Input key="np-name" label="Name" value={form.name} onInput={setForm('name')} onSubmit={setForm('name')} />
            <Input key="np-path" label="Folder (full path)" placeholder="C:\Projects\MyProject" value={form.path} onInput={setForm('path')} onSubmit={setForm('path')} />
            <Input key="np-about" label="What the project is about (1–2 lines)" value={form.about} onInput={setForm('about')} onSubmit={setForm('about')} />
            <Button
              key="np-create"
              label="Create project"
              variant="primary"
              onPress={guard($, async () => {
                const f = await read($, formA)
                const made = await api<{ backup: boolean }>($, '/project/new', f)
                await update($, formA, () => ({ name: '', path: '', about: '' }))
                await refreshTab($, 'projects')
                $.ui.toast(
                  `Project created: memory, git${made.backup ? ', backups connected' : ' (backup guard not installed — no backups yet)'}. Open a chat in this folder.`,
                )
              })}
            />
            <Text dimColor>Creates the memory folder and git, and puts the project under the backup guard's protection.</Text>
          </Box>
        </Box>
      )
    } else {
      const reply = (id: number, text: string) =>
        guard($, async () => {
          if (!text.trim()) {
            return
          }
          await api($, '/answer', { id, text })
          await refresh($)
          $.ui.toast('Answer passed to the orchestrator.')
        })
      body = (
        <Box flexDirection="column" rowGap="lg">
          {questions.length === 0 && <Text dimColor>No questions. When the agents need your decision, the question appears here and a notification arrives.</Text>}
          {questions.length > 0 && (
            <Text dimColor>Press an option, or write your own answer in the field, or in the prompt box and press "Answer from the prompt box".</Text>
          )}
          {questions.map(q => (
            <Box flexDirection="column">
              <Text bold>{q.text}</Text>
              <Text dimColor>
                Waiting {q.age_min} min
                {q.model_can_decide ? ' · without an answer in 30 minutes the arbiter decides' : ' · only you can decide'}
              </Text>
              <Box flexDirection="row" flexWrap="wrap" gap="md">
                {(q.options ?? []).map((o, i) => (
                  <Button key={`q${q.id}-o${i}`} label={cut(o, 40)} variant={i === 0 ? 'primary' : 'secondary'} onPress={reply(q.id, o)} />
                ))}
                <Button key={`q${q.id}-box`} label="Answer from the prompt box" onPress={guard($, () => answerFromBox($, q.id))} />
              </Box>
              <Input key={`q${q.id}-own`} label="Your answer" submitLabel="Answer" onSubmit={v => void reply(q.id, v)()} />
            </Box>
          ))}
        </Box>
      )
    }

    return (
      <Box flexDirection="column" rowGap="lg">
        {tabs}
        {down}
        {body}
      </Box>
    )
  })
}

function describe(ev: TfEvent): string {
  const d = ev.data
  const when = new Date(ev.ts * 1000)
  const at = `${String(when.getDate()).padStart(2, '0')}.${String(when.getMonth() + 1).padStart(2, '0')} ${String(when.getHours()).padStart(2, '0')}:${String(when.getMinutes()).padStart(2, '0')}`
  const role = ROLE_TITLE[String(d.role ?? '')] ?? String(d.role ?? '')
  if (ev.kind === 'agent.planned') {
    return `${at} · ${role} → ${String(d.model ?? '')}${d.step ? ` · step ${String(d.step)}` : ''}${d.reason ? ` · ${cut(String(d.reason), 90)}` : ''}`
  }
  if (ev.kind === 'agent.result') {
    return `${at} · ${role} (${String(d.model ?? '')}): ${STATUS_TITLE[String(d.outcome ?? '')] ?? String(d.outcome ?? '')}${d.note ? ` · ${cut(String(d.note), 80)}` : ''}`
  }
  if (ev.kind === 'agent.blamed') {
    return `${at} · defect found later in ${String(d.model ?? '')}: ${cut(String(d.note ?? ''), 80)}`
  }

  return `${at} · model settings changed`
}
