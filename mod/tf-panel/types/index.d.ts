export type Tab = 'home' | 'agents' | 'usage' | 'models' | 'projects' | 'questions'

export type Slot = { model: string; effort: string | null }

export type Limit = {
  percent: number
  resets_at?: string | null
  age_min: number
  per_hour: number
  hours_left: number | null
}

export type CtxState = {
  tokens: number
  floor: number
  threshold: number
  limit?: number
  window: number
  level: 'green' | 'yellow' | 'red'
  fill: number
  bloated: boolean
  changed?: boolean
}

export type QueueItem = {
  id: number
  title: string
  level: string
  status: string
  percent: number
  phase: number
  phases: number
  wait_reason?: string | null
}

export type Question = { id: number; text: string; options: string[]; age_min: number; model_can_decide: boolean }

export type TfEvent = { id: number; ts: number; kind: string; data: Record<string, unknown> }

/** The watchdog (a scheduled task that lifts stopped projects): on or off, the last check, how often it stepped in. */
export type WatchState = {
  on: boolean
  last: string | null
  minutes_ago: number | null
  interventions: number
  interval: number
}

/** `GET /watch`: the state plus the texts the "Watchman" button puts into the prompt box. */
export type TfWatch = WatchState & { prompt: string; stop_prompt: string }

/** A sign of trouble the script observer saw. */
export type Flag = { code: string; text: string }

/** The 5-hour limit is spent: work waits for its reset. */
export type LimitWait = { percent: number; until: string | null; until_ts: number | null; ts: number }

export type TfState = {
  version?: string
  profile?: string
  limits?: { five_hour?: Limit; seven_day?: Limit }
  project?: { id: string; name: string; status: string; priority: string; path: string } | null
  queue?: QueueItem[]
  progress?: number
  task?: {
    id: number
    title: string
    status: string
    progress: { done: number; total: number; percent: number; phase: number; phases: number }
    next: string
  }
  working?: boolean
  /** What the chat is doing, as the plugin's hooks last saw it. */
  activity?: { kind: string; text: string; minutes: number } | null
  stop?: boolean
  /** True while a turn runs, agents with tickets are alive, or background work was seen (from the store, not the chat). */
  busy?: boolean
  /** What keeps it busy, in words. */
  busy_why?: string
  /** Signs of trouble from the script observer. */
  flags?: Flag[]
  limit_wait?: LimitWait | null
  watch?: WatchState
  questions_count?: number
  questions?: Question[]
  inbox_pending?: number
  context?: CtxState
  backups?: {
    installed: boolean
    alive: boolean
    registered?: boolean
    last?: string | null
    files?: number | null
    complete?: boolean | null
    error?: string | null
  }
  events?: TfEvent[]
  last_event?: number
}

export type UsageRow = { key: string | number | null; title?: string; cost: number; percent: number | null; input: number; output: number; rows: number }

/** One line of the ledger: a model, a role or a day; `share` is % of the project's spending (from the chats' transcripts). */
export type LedgerRow = { key: string; calls: number; output: number; weighted: number; share: number | null; percent: number | null }

export type Ledger = {
  source: string
  days: number
  by_model: LedgerRow[]
  by_role: LedgerRow[]
  by_day: LedgerRow[]
  orchestrator_share: number | null
  total: { weighted: number; output: number; percent: number | null }
  percent_note: string
  error?: undefined
}

export type TfUsage = {
  /** Shares from the chats' transcripts; `{ error }` when they could not be read. */
  ledger?: Ledger | { error: string }
  calibrated: boolean
  total: { cost: number; percent: number | null; input: number; output: number }
  by_role: UsageRow[]
  by_model: UsageRow[]
  by_task: UsageRow[]
  by_project: UsageRow[]
  limits: { five_hour?: Limit; seven_day?: Limit }
  routing: {
    tickets: number
    executor_attempts: number
    steps: number
    escalated_steps: number
    wasted_percent: number | null
    total_percent: number | null
    saved_vs_strong_percent: number | null
    cells: { class: string; model: string; n: number; ok: number; percent: number | null }[]
    roles: { role: string; calls: number; percent: number | null }[]
    /** The model table: low / mid / high / risk → "sonnet:medium · review at the end of the phase". */
    policy: Record<string, string>
  }
  switches: TfEvent[]
}

export type TfConfig = {
  profile: string
  profiles: Record<string, string>
  models: string[]
  efforts: string[]
  role_titles: Record<string, string>
  orchestrator: Slot
  roles: Record<string, Slot>
  ladder: Slot[]
  start_policy: Record<string, string>
}

/** One ticket as `GET /agents` lists it. */
export type TfAgent = {
  ticket: string | number
  role: string
  /** e.g. "opus:high" */
  model: string
  effort?: string | null
  status: string
  /** The result in Russian. */
  result?: string
  /** Works right now (open ticket, its agent not done). */
  live?: boolean
  /** "1.2 title" */
  step: string
  task_id?: number | null
  /** The project's name. */
  project?: string
  class: string
  agent_id: string | null
  note: string | null
  tokens: number | null
  calls?: number | null
  cost?: number
  minutes: number
  /** "06.12 14:05" */
  at: string
  /** "2026-12-06" */
  day?: string
}

/** The "Agents" tab's filters, passed to `GET /agents` as query parameters. */
export type AgentFilters = {
  scope: 'here' | 'all'
  model: 'all' | 'sonnet' | 'opus' | 'haiku'
  day: 'all' | 'today'
  task: 'all' | 'current'
}

export type TfProject = { id: string; name: string; path: string; status: string; priority: string; working: boolean; exists: boolean }

export type LiveAgent = {
  id: string
  label: string
  type: string
  model: string
  effort: string
  status: string
  tokens: number
  /** When it started, ms since the epoch. */
  started: number
  /** Its last action in words, when known. */
  last: string
}

export type LogRow = { who: string; text: string }

/** What the dispatcher last told us, and whether it answers at all. */
export type Snap = {
  ok: boolean
  error: string
  state: TfState
  usage: TfUsage | null
  config: TfConfig | null
  agents: TfAgent[]
  /** Tickets whose agents work now. */
  agentsNow: TfAgent[]
  /** Finished runs. */
  agentsHistory: TfAgent[]
  projects: TfProject[]
}

/** The context bar and the limits, as the app itself measures them. */
export type Bar = {
  level: '' | 'green' | 'yellow' | 'red'
  fill: number
  tokens: number
  threshold: number
  week: number | null
  five: number | null
  /** When each window resets, ISO 8601, as the app says. */
  weekReset: string | null
  fiveReset: string | null
}

export type View = { tab: Tab; agent: string; busy: string; filters: AgentFilters }

export type Live = { turnId: string; isWorking: boolean; agents: LiveAgent[]; log: LogRow[]; logOf: string }

export type Form = { name: string; path: string; about: string }

declare module 'claude-code' {
  interface PluginState {
    'tf-panel': {
      snap: Shaped<Snap>
      bar: Shaped<Bar>
      view: Shaped<View>
      live: Shaped<Live>
      form: Shaped<Form>
    }
  }
}
