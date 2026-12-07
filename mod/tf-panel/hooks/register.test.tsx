import { expect, test } from 'claude-code/testing'
import type { TestBody } from 'claude-code/testing'

const BAND = {
  plugin: 'tf-panel',
  component: 'AbovePrompt',
  requestId: 'band',
  props: { hasSurvey: false, isCollapsed: false, isWorking: false, maxRows: 6, bodyColumns: 100, scroll: { offset: 0, bodyRows: 6 }, view: {} },
} as const

const PANE = {
  plugin: 'tf-panel',
  component: 'Pane',
  requestId: 'tf-panel',
  props: { title: 'Task-Flow', isFocused: false, bodyColumns: 60, placement: 'dock', scroll: { offset: 0, bodyRows: 30 }, view: {} },
} as const

const STATE = {
  version: '2.0.0',
  profile: 'max',
  limits: { seven_day: { percent: 37, age_min: 1, per_hour: 2, hours_left: 31 } },
  project: { id: 'p1', name: 'Demo', status: 'active', priority: 'mid', path: 'C:/demo' },
  queue: [{ id: 1, title: 'First task', level: 'normal', status: 'active', percent: 40, phase: 1, phases: 2 }],
  task: { id: 1, title: 'First task', status: 'active', progress: { done: 2, total: 5, percent: 40, phase: 1, phases: 2 }, next: '1.3 Check' },
  questions: [{ id: 7, text: 'Which option?', options: ['A', 'B'], age_min: 3, model_can_decide: true }],
  backups: { installed: true, alive: true, registered: true, last: '05.12 13:00' },
  events: [],
  last_event: 5,
}

const CONFIG = {
  profile: 'max',
  profiles: { max: 'Max', economy: 'Economy' },
  models: ['haiku', 'sonnet', 'opus', 'fable'],
  efforts: ['low', 'medium', 'high', 'xhigh', 'max'],
  role_titles: { architect: 'Architect' },
  orchestrator: { model: 'opus', effort: 'high' },
  roles: { architect: { model: 'fable', effort: 'high' } },
  ladder: [{ model: 'haiku', effort: null }, { model: 'sonnet', effort: 'medium' }],
  start_policy: { low: 'haiku', mid: 'sonnet:medium' },
}

const USAGE = {
  calibrated: true, total: { cost: 10, percent: 1.5, input: 1000, output: 100 },
  by_role: [{ key: 'executor', cost: 10, percent: 1.5, input: 1000, output: 100, rows: 2 }],
  by_model: [{ key: 'haiku', cost: 10, percent: 1.5, input: 1000, output: 100, rows: 2 }],
  by_task: [{ key: 1, title: 'First task', cost: 10, percent: 1.5, input: 1000, output: 100, rows: 2 }],
  by_project: [], limits: {},
  routing: { tickets: 2, executor_attempts: 2, steps: 1, escalated_steps: 1, wasted_percent: 0.2, total_percent: 1.5, saved_vs_strong_percent: 0.9,
    cells: [{ class: 'low', model: 'haiku', n: 2, ok: 1, percent: 0.4 }], roles: [],
    policy: { risk: 'opus:high · review at once', low: 'haiku · review at the end of the phase', mid: 'sonnet:medium · review at the end of the phase', high: 'opus:high · review at the end of the phase' } },
  switches: [{ id: 3, ts: 1780000000, kind: 'agent.planned', data: { role: 'executor', model: 'haiku', step: '1.1', reason: 'cheap and usually copes' } }],
  ledger: {
    source: 'chat logs', days: 7,
    by_model: [{ key: 'opus', calls: 120, output: 340000, weighted: 9000, share: 60, percent: null }, { key: 'sonnet', calls: 80, output: 90000, weighted: 6000, share: 40, percent: null }],
    by_role: [{ key: 'orchestrator', calls: 100, output: 200000, weighted: 7000, share: 46.7, percent: null }, { key: 'executor', calls: 100, output: 230000, weighted: 8000, share: 53.3, percent: null }],
    by_day: [{ key: '2026-12-05', calls: 50, output: 100000, weighted: 5000, share: 33.3, percent: null }, { key: '2026-12-06', calls: 150, output: 330000, weighted: 10000, share: 66.7, percent: null }],
    orchestrator_share: 46.7, total: { weighted: 15000, output: 430000, percent: null }, percent_note: 'no data',
  },
}

const WATCH = { on: false, last: null, minutes_ago: null, interventions: 0, interval: 10, prompt: 'Turn on the Task-Flow watchman…', stop_prompt: 'Turn off the Task-Flow watchman…' }

type Sent = { url: string; method: string; body: string }

/** What a test may change in the world, and where it collects what the mod did. */
type Extra = {
  usage?: unknown
  /** The `/agents` answer, or one made from the request's query. */
  agents?: unknown | ((q: URLSearchParams) => unknown)
  watch?: unknown
  /** What stands in the prompt box. */
  draft?: string
  /** While `on`, the dispatcher answers every call with an error. */
  down?: { on: boolean }
  listed?: unknown[]
  filled?: string[]
  toasts?: string[]
}

/** The engine and the dispatcher, as the mod meets them. */
function world(on: Parameters<TestBody>[1], sent: Sent[], submitted: string[], state: Record<string, unknown> = STATE, extra: Extra = {}) {
  on('command.register', () => ({ value: { command: 'tf' } }))
  on('clock.every', () => ({ deny: 'no timers in a test' }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.cwd', () => ({ value: 'C:/demo' }))
  on('session.id', () => ({ value: 's1' }))
  on('session.usage', () => ({
    value: { startedAt: 0, context: { tokens: 50000, window: 400000, percent: 12 }, rateLimits: [{ kind: 'seven_day', percentUsed: 37 }] },
  }))
  on('env.get', (_, e) => ({ value: e.name === 'USERPROFILE' ? 'C:/Users/t' : undefined }))
  on('fs.read', (_, e) => (String(e.path).endsWith('token') ? { value: 'secret' } : { deny: 'missing' }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('ui.panes', () => ({ value: [] }))
  on('ui.toast', (_, e) => {
    extra.toasts?.push(e.text)

    return { value: undefined }
  })
  on('agent.list', () => ({ value: (extra.listed ?? []) as never }))
  on('session.messages', () => ({
    value: [{ role: 'assistant' as const, text: '', toolUses: [{ tool_use_id: 'u1', tool: 'Edit', input: { file_path: 'C:/demo/src/app.ts' } }] }],
  }))
  on('prompt.read', () => ({ value: { text: extra.draft ?? 'make a button', cursor: 0 } }))
  on('prompt.fill', (_, e) => {
    extra.filled?.push(e.text)

    return { isFilled: true }
  })
  on('prompt.submit', (_, e) => {
    submitted.push(e.text)

    return { text: e.text }
  })
  on('http.fetch', (_, e) => {
    sent.push({ url: e.url, method: e.init?.method ?? 'GET', body: typeof e.init?.body === 'string' ? e.init.body : '' })
    const url = new URL(e.url)
    const path = url.pathname
    if (extra.down?.on) {
      return { value: { status: 500, ok: false, headers: {}, text: JSON.stringify({ error: 'The dispatcher returned an error' }) } }
    }
    const agents = typeof extra.agents === 'function' ? (extra.agents as (q: URLSearchParams) => unknown)(url.searchParams) : extra.agents
    const data =
      path === '/state' ? state :
      path === '/config' ? CONFIG :
      path === '/projects' ? { projects: [{ id: 'p1', name: 'Demo', path: 'C:/demo', status: 'active', priority: 'mid', working: false, exists: true }] } :
      path === '/usage' ? extra.usage ?? USAGE :
      path === '/agents' ? agents ?? { agents: [], active: [], now: [], history: [] } :
      path === '/watch' ? extra.watch ?? WATCH :
      { ok: true, context: { tokens: 50000, floor: 0, threshold: 600000, limit: 600000, window: 400000, level: 'green', fill: 0.083, bloated: false } }

    return { value: { status: 200, ok: true, headers: {}, text: JSON.stringify(data) } }
  })
}

test('idle band: a mode button sends the draft under its mode mark', async ($, on) => {
  const sent: Sent[] = []
  const submitted: string[] = []
  world(on, sent, submitted)
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  const ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect((await ui.find({ type: 'Text', text: /Demo/ }))?.text).toBe('Demo')
  expect(await ui.find({ type: 'Text', text: /Week 37%/ })).toBeTruthy()
  await ui.press({ key: 'dev' })
  expect(submitted).toEqual(['[mode: development]\nmake a button'])
  await ui.unmount()
})

test('working band: an addendum goes to the dispatcher, a stop too', async ($, on) => {
  const sent: Sent[] = []
  const submitted: string[] = []
  world(on, sent, submitted)
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...BAND, surface, props: { ...BAND.props, isWorking: true } })
    await ui.press({ key: 'add' })
    await ui.press({ key: 'stop' })
    await ui.unmount()
  }
  const inbox = sent.filter(s => new URL(s.url).pathname === '/inbox')
  expect(inbox.length).toBe(2)
  expect(JSON.parse(inbox[0]?.body ?? '{}')).toEqual({ path: 'C:/demo', text: 'make a button', force: false })
  expect(sent.filter(s => new URL(s.url).pathname === '/stop').length).toBe(2)
  expect(submitted).toEqual([])
})

test('the pane draws every tab', async ($, on) => {
  const sent: Sent[] = []
  world(on, sent, [])
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    expect(await ui.find({ type: 'Text', text: /Backup guard is running/ })).toBeTruthy()
    for (const tab of ['agents', 'usage', 'models', 'projects', 'questions', 'home'] as const) {
      await ui.press({ key: `tab-${tab}` })
      expect(await ui.find({ type: 'Button', key: `tab-${tab}` })).toBeTruthy()
    }
    await ui.press({ key: 'tab-usage' })
    expect(await ui.find({ type: 'Text', text: /Model table/ })).toBeTruthy()
    await ui.press({ key: 'tab-questions' })
    expect(await ui.find({ type: 'Text', text: /Which option/ })).toBeTruthy()
    await ui.press({ key: 'q7-o0' })
    await ui.press({ key: 'tab-home' })
    await ui.unmount()
  }
  const answers = sent.filter(s => new URL(s.url).pathname === '/answer')
  expect(JSON.parse(answers[0]?.body ?? '{}')).toEqual({ id: 7, text: 'A' })
})

test('the band says honestly what goes on: agents in the background, a stall, the 600k mark', async ($, on) => {
  const sent: Sent[] = []
  const state: Record<string, unknown> = { ...STATE, activity: { kind: 'background', text: 'working in background — agent: executor 1.2', minutes: 4 } }
  world(on, sent, [], state)
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  // the turn is over, but an agent works: the chat is busy, the working buttons stay
  let ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /Agents working in background \(4 min\): agent: executor 1\.2/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', key: 'add' })).toBeTruthy()
  expect(await ui.find({ type: 'Button', key: 'dev' })).toBeFalsy()
  expect(await ui.find({ type: 'Text', text: /Context .* 50k of 600k/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /new chat/ })).toBeFalsy()
  await ui.unmount()

  // it stopped with work left: said in words, and the way out is one button away
  state.activity = { kind: 'stalled', text: 'stopped though work remains', minutes: 1 }
  state.last_event = 6
  ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  await ui.press({ key: 'pane' })
  await ui.unmount()
  ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /Stopped though work remains — press "Continue"/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', key: 'go' })).toBeTruthy()
  await ui.unmount()
})

test('busy without a live turn: the working buttons stay, "Stop now" raises the stop flag', async ($, on) => {
  const sent: Sent[] = []
  const submitted: string[] = []
  const toasts: string[] = []
  // the hooks' last word is "done", but the store says an agent works: busy wins
  const state: Record<string, unknown> = {
    ...STATE, busy: true, busy_why: 'agent executor', activity: { kind: 'done', text: 'all done', minutes: 3 },
  }
  world(on, sent, submitted, state, { toasts })
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  const ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /● Agents working in background: agent: executor/ })).toBeTruthy()
  for (const key of ['add', 'force', 'stop', 'kill']) {
    expect(await ui.find({ type: 'Button', key })).toBeTruthy()
  }
  expect(await ui.find({ type: 'Button', key: 'dev' })).toBeFalsy()
  await ui.press({ key: 'kill' })
  await ui.unmount()

  const stops = sent.filter(s => new URL(s.url).pathname === '/stop')
  expect(stops.length).toBe(1)
  expect(JSON.parse(stops[0]?.body ?? '{}')).toEqual({ path: 'C:/demo', force: true })
  expect(toasts.some(t => /agents finish their current action, no new ones start/.test(t))).toBe(true)
  expect(submitted).toEqual([])
})

test('questions: the count from the dispatcher, every option, and an answer from the prompt box', async ($, on) => {
  const sent: Sent[] = []
  const filled: string[] = []
  const state: Record<string, unknown> = {
    ...STATE,
    questions_count: 2,
    questions: [
      { id: 7, text: 'Which option?', options: ['A', 'B'], age_min: 3, model_can_decide: true },
      { id: 8, text: 'Where to save?', options: ['in the project folder', 'next to it'], age_min: 1, model_can_decide: false },
    ],
  }
  world(on, sent, [], state, { filled })
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  const band = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect((await band.find({ type: 'Button', key: 'q' }))?.text).toBe('Questions (2)')
  expect(await band.find({ type: 'Text', text: /Waiting for answers: 2/ })).toBeTruthy()
  await band.unmount()

  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab-questions' })
  for (const key of ['q7-o0', 'q7-o1', 'q8-o0', 'q8-o1', 'q7-box', 'q8-box']) {
    expect(await ui.find({ type: 'Button', key })).toBeTruthy()
  }
  await ui.press({ key: 'q8-o1' })
  await ui.press({ key: 'q7-box' })
  await ui.unmount()

  const answers = sent.filter(s => new URL(s.url).pathname === '/answer').map(s => JSON.parse(s.body) as unknown)
  expect(answers).toEqual([{ id: 8, text: 'next to it' }, { id: 7, text: 'make a button' }])
  expect(filled).toEqual([''])
})

test('the "Usage" tab: real limits, who spends from the ledger, tasks as an estimate, no money', async ($, on) => {
  const sent: Sent[] = []
  world(on, sent, [])
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab-usage' })
  for (const text of [
    /^Week 37%$/,
    /^5 hours: no data$/,
    /Who spends \(share of the project's usage over 7 days\)/,
    /^opus: 60% · calls 120 · 340k response tokens$/,
    /^Executor: 53\.3% · calls 100 · 230k response tokens$/,
    /^Orchestrator \(the chat itself\): 46\.7%$/,
    /^06\.12: 66\.7% · calls 150 · 330k response tokens$/,
    /^First task: ≈1\.5% of the week, estimate$/,
  ]) {
    expect(await ui.find({ type: 'Text', text })).toBeTruthy()
  }
  expect((await ui.find({ type: 'Text', text: /Model table/ }))?.text).toBe(
    'Model table: simple → haiku · review at the end of the phase, medium → sonnet:medium · review at the end of the phase, ' +
      'complex → opus:high · review at the end of the phase, risky → opus:high · review at once',
  )
  const texts = (await ui.findAll({ type: 'Text' })).map(t => t.text ?? '')
  expect(texts.some(t => /[Ss]aved|wasted|\$|dollar|ruble/.test(t))).toBe(false)
  await ui.unmount()
})

test('the "Usage" tab says "no data" where nothing is known', async ($, on) => {
  const sent: Sent[] = []
  const state: Record<string, unknown> = {
    ...STATE,
    limits: { ...STATE.limits, five_hour: { percent: 12, resets_at: '2026-12-06T18:00:00Z', age_min: 1, per_hour: 0, hours_left: null } },
  }
  const usage = {
    ...USAGE,
    ledger: { error: 'FileNotFoundError: no logs' },
    by_task: [{ key: 1, title: 'First task', cost: 10, percent: null, input: 1000, output: 100, rows: 2 }],
  }
  world(on, sent, [], state, { usage })
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab-usage' })
  expect(await ui.find({ type: 'Text', text: /^5 hours 12% \(resets .+\)$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^First task: no data$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^no data$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^Orchestrator \(the chat itself\)/ })).toBeFalsy()
  await ui.unmount()
})

const NOW_AGENT = {
  ticket: 11, role: 'executor', model: 'sonnet:medium', effort: 'medium', status: 'open', result: 'working', live: true, step: '1.2 Make a button',
  task_id: 1, project: 'Demo', class: 'mid', agent_id: 'a1', note: null, tokens: null, calls: 7, cost: 3, minutes: 4.2, at: '06.12 14:05', day: '2026-12-06',
}
const DONE_AGENT = {
  ...NOW_AGENT, ticket: 10, role: 'reviewer', model: 'opus:high', effort: 'high', status: 'pass', result: 'accepted', live: false, step: '1.1 Check',
  agent_id: 'a0', tokens: 52000, calls: 12, minutes: 6, at: '06.12 13:40',
}

test('the "Agents" tab: who works now with live tokens and the last action, the history, filters as query parameters', async ($, on) => {
  const sent: Sent[] = []
  const listed = [{
    id: 'a1', description: 'executor 1.2', type: 'taskflow:tf-executor', status: 'running', kind: 'local_agent', taskStatus: 'running',
    label: 'executor 1.2', startTime: 1, cwd: 'C:/demo', model: 'claude-sonnet', tokenCount: 23456, tokenSamples: [23456], hasRow: true,
  }]
  world(on, sent, [], STATE, { listed, agents: { agents: [NOW_AGENT, DONE_AGENT], active: [NOW_AGENT], now: [NOW_AGENT], history: [DONE_AGENT] } })
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab-agents' })
  expect(await ui.find({ type: 'Text', text: /^Working now: 1$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^● Executor · sonnet · medium — 1\.2 Make a button$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^working 4 min · calls 7 · 23k tokens · last: edited files \(app\.ts\)$/ })).toBeTruthy()
  expect(
    await ui.find({ type: 'Text', text: /^06\.12 13:40 · Reviewer · opus · high · 1\.1 Check · Demo · 6 min · calls 12 · 52k tokens — accepted$/ }),
  ).toBeTruthy()

  const lastAgents = () => new URL(sent.filter(s => new URL(s.url).pathname === '/agents').pop()?.url ?? 'http://x/').searchParams
  expect(lastAgents().get('all')).toBeNull()
  await ui.press({ key: 'f-scope-all' })
  expect(lastAgents().get('all')).toBe('1')
  await ui.press({ key: 'f-model-opus' })
  expect(lastAgents().get('model')).toBe('opus')
  await ui.press({ key: 'f-day-today' })
  expect(lastAgents().get('day')).toMatch(/^\d{4}-\d{2}-\d{2}$/)
  await ui.press({ key: 'f-task-current' })
  expect(lastAgents().get('task')).toBe('1')
  expect(lastAgents().get('path')).toBe('C:/demo')
  await ui.press({ key: 'f-model-all' })
  expect(lastAgents().get('model')).toBeNull()
  expect(lastAgents().get('all')).toBe('1')
  await ui.unmount()
})

test('"Watchman" off: the button puts the on-text into the prompt box and does not send it', async ($, on) => {
  const sent: Sent[] = []
  const submitted: string[] = []
  const filled: string[] = []
  const toasts: string[] = []
  world(on, sent, submitted, STATE, { filled, toasts, draft: '' })
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  const band = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect((await band.find({ type: 'Button', key: 'watch' }))?.text).toBe('Watchman')
  await band.press({ key: 'watch' })
  await band.unmount()
  expect(sent.some(s => new URL(s.url).pathname === '/watch' && s.method === 'GET')).toBe(true)
  expect(filled).toEqual([WATCH.prompt])
  expect(toasts).toContain('Add your wishes (if any) and send it — the watchman turns on')
  expect(submitted).toEqual([])

  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /^Watchman is off$/ })).toBeTruthy()
  await ui.unmount()
})

test('"Watchman" on: its state on the band and the overview, the button puts the off-text in', async ($, on) => {
  const sent: Sent[] = []
  const filled: string[] = []
  const toasts: string[] = []
  const watch = { on: true, last: '14:05', minutes_ago: 3, interventions: 2, interval: 10 }
  const state: Record<string, unknown> = {
    ...STATE,
    watch,
    flags: [{ code: 'quiet', text: 'quiet for 25 min though work remains' }],
    limit_wait: { percent: 100, until: '18:00', until_ts: 9999999999, ts: 1 },
  }
  world(on, sent, [], state, { filled, toasts, draft: '', watch: { ...WATCH, ...watch } })
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  for (const isWorking of [false, true]) {
    const band = await $.ui.mount({ ...BAND, surface: 'desktop', props: { ...BAND.props, isWorking } })
    expect((await band.find({ type: 'Button', key: 'watch' }))?.text).toBe('Watchman: on · stepped in 2')
    await band.unmount()
  }
  const band = await $.ui.mount({ ...BAND, surface: 'desktop' })
  await band.press({ key: 'watch' })
  await band.unmount()
  expect(filled).toEqual([WATCH.stop_prompt])
  expect(toasts.some(t => /watchman turns off/.test(t))).toBe(true)

  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /^Watchman: on, last check 14:05, interventions 2$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^Noticed: quiet for 25 min though work remains$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^Waiting for the limit reset until 18:00$/ })).toBeTruthy()
  await ui.unmount()
})

test('the dispatcher falls silent: its stale "busy" is not believed, the idle buttons come back', async ($, on) => {
  const sent: Sent[] = []
  const down = { on: false }
  const state: Record<string, unknown> = {
    ...STATE, busy: true, busy_why: 'agent executor', activity: { kind: 'background', text: 'working in background — agent: executor 1.2', minutes: 4 },
  }
  world(on, sent, [], state, { down })
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  let ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect(await ui.find({ type: 'Button', key: 'add' })).toBeTruthy()
  down.on = true
  await ui.press({ key: 'pane' }) // the refresh meets the error
  await ui.unmount()

  ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /No connection to the dispatcher/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', key: 'dev' })).toBeTruthy()
  expect(await ui.find({ type: 'Button', key: 'go' })).toBeTruthy()
  expect(await ui.find({ type: 'Button', key: 'add' })).toBeFalsy()
  await ui.unmount()

  // a turn the app itself shows still gives the working buttons
  ui = await $.ui.mount({ ...BAND, surface: 'desktop', props: { ...BAND.props, isWorking: true } })
  expect(await ui.find({ type: 'Button', key: 'add' })).toBeTruthy()
  await ui.unmount()
})

test('busy: false from a 2.1 dispatcher outweighs the hooks\' old "background" and "working"', async ($, on) => {
  const sent: Sent[] = []
  const state: Record<string, unknown> = {
    ...STATE, busy: false, busy_why: '', activity: { kind: 'background', text: 'working in background — agent: executor 1.2', minutes: 4 },
  }
  world(on, sent, [], state)
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  let ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /^Idle$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', key: 'dev' })).toBeTruthy()
  expect(await ui.find({ type: 'Button', key: 'add' })).toBeFalsy()
  state.activity = { kind: 'working', text: 'orchestrator is working', minutes: 1 }
  await ui.press({ key: 'pane' })
  await ui.unmount()

  ui = await $.ui.mount({ ...BAND, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /Interrupted/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', key: 'go' })).toBeTruthy()
  expect(await ui.find({ type: 'Button', key: 'add' })).toBeFalsy()
  await ui.unmount()
})

test('a filter by model hides tickets, so no agent is called "no assignment" then', async ($, on) => {
  const sent: Sent[] = []
  const running = { kind: 'local_agent', taskStatus: 'running', status: 'running', startTime: 1, cwd: 'C:/demo', tokenSamples: [1000], hasRow: true }
  const listed = [
    { ...running, id: 'a1', description: 'executor 1.2', type: 'taskflow:tf-executor', label: 'executor 1.2', model: 'claude-sonnet', tokenCount: 1000 },
    { ...running, id: 'a2', description: 'code search', type: 'Explore', label: 'code search', model: 'claude-haiku', tokenCount: 1000 },
  ]
  const agents = (q: URLSearchParams) =>
    q.get('model') === 'opus'
      ? { agents: [], active: [], now: [], history: [] }
      : { agents: [NOW_AGENT], active: [NOW_AGENT], now: [NOW_AGENT], history: [] }
  world(on, sent, [], STATE, { listed, agents })
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'tab-agents' })
  expect((await ui.findAll({ type: 'Text', text: /no Task-Flow assignment/ })).length).toBe(1)
  await ui.press({ key: 'f-model-opus' })
  expect(await ui.find({ type: 'Text', text: /no Task-Flow assignment/ })).toBeFalsy()
  await ui.press({ key: 'f-model-all' })
  expect((await ui.findAll({ type: 'Text', text: /no Task-Flow assignment/ })).length).toBe(1)
  await ui.unmount()
})

test('"Watchman" keeps the owner\'s draft: its text goes after it, past an empty line', async ($, on) => {
  const sent: Sent[] = []
  const filled: string[] = []
  const toasts: string[] = []
  world(on, sent, [], STATE, { filled, toasts, draft: 'my thoughts on the task' })
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  const band = await $.ui.mount({ ...BAND, surface: 'desktop' })
  await band.press({ key: 'watch' })
  await band.unmount()
  expect(filled).toEqual([`my thoughts on the task\n\n${WATCH.prompt}`])
  expect(toasts.some(t => /Your text in the prompt box is kept/.test(t) && /watchman turns on/.test(t))).toBe(true)
})

test('"Stop now" mid-turn the mod did not see start: the stop flag, and Esc for the turn', async ($, on) => {
  const sent: Sent[] = []
  const toasts: string[] = []
  world(on, sent, [], STATE, { toasts })
  await $.session.start({ cwd: 'C:/demo', surface: 'desktop', isInteractive: true })

  // the app shows a turn, but the mod loaded in its middle: it holds no turn id
  const band = await $.ui.mount({ ...BAND, surface: 'desktop', props: { ...BAND.props, isWorking: true } })
  await band.press({ key: 'kill' })
  await band.unmount()
  expect(sent.filter(s => new URL(s.url).pathname === '/stop').map(s => JSON.parse(s.body) as unknown)).toEqual([{ path: 'C:/demo', force: true }])
  expect(toasts.some(t => /If Claude is still working, press Esc/.test(t))).toBe(true)
  expect(toasts.some(t => /[Nn]othing to interrupt/.test(t))).toBe(false)
})
