// The Today screen's arithmetic: the day ribbon, the agent floor's counts, the replay clock and the
// lanes' scales. Nothing here touches React, the network or the clock (`now` is passed in), so it is
// tested directly (e2e/today-logic.spec.ts).

import type { DayState, Lane, OrchestratorDecision, OrchestratorStatus, OrchestratorTrade, Playbook } from './api'

export const RIBBON_FROM = '08:30'
export const RIBBON_TO = '18:00'
export const NO_ENTRIES_AFTER = '14:45'
export type SessionShape = { opens: string; closes: string; kind?: 'regular' | 'special' }
export const REGULAR: SessionShape = { opens: '09:15', closes: '15:30', kind: 'regular' }

/** Minutes after midnight of "HH:MM" (or of the time in an ISO stamp). */
export function minutesOf(hhmm: string): number {
  const time = hhmm.includes('T') ? hhmm.slice(11, 16) : hhmm.slice(0, 5)
  const [h, m] = time.split(':').map(Number)
  return h * 60 + m
}

/** "9:15 AM" from minutes after midnight or "HH:MM". */
export function clock12(at: number | string): string {
  const total = typeof at === 'number' ? at : minutesOf(at)
  const h = Math.floor(total / 60)
  const m = total % 60
  return `${h % 12 || 12}:${String(m).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`
}

/** Where a time sits on the ribbon, 0 to 100. */
export function ribbonPct(at: number | string, from = RIBBON_FROM, to = RIBBON_TO): number {
  const m = typeof at === 'number' ? at : minutesOf(at)
  const a = minutesOf(from)
  const b = minutesOf(to)
  return Math.max(0, Math.min(100, ((m - a) / (b - a)) * 100))
}

export interface RibbonPhase {
  state: DayState
  label: string
  from: number
  to: number
}

const PHASE_LABEL: Record<DayState, string> = {
  pre_open: 'Pre-open',
  open: 'Session open',
  wind_down: 'Wind-down',
  post: 'After the close',
  off: 'Market shut',
}

/** The day's phases, as the backend works them out (src/orchestrator/states.py): a regular session
 * from its 08:30 pre-open to 18:00; a special one (Muhurat) with 45 minutes of pre-open, its last
 * quarter of an hour as the wind-down and an hour after it. The regular session when none is known. */
export function ribbonPhases(session: SessionShape | null = REGULAR): RibbonPhase[] {
  const s = session ?? REGULAR
  const opens = minutesOf(s.opens)
  const closes = minutesOf(s.closes)
  const special = s.kind === 'special'
  const pre = special ? opens - 45 : Math.min(minutesOf(RIBBON_FROM), opens)
  const cutoff = special ? Math.max(closes - 15, opens) : Math.min(Math.max(minutesOf(NO_ENTRIES_AFTER), opens), closes)
  const post = special ? closes + 60 : Math.max(minutesOf(RIBBON_TO), closes)
  const phases: RibbonPhase[] = [
    { state: 'pre_open', label: PHASE_LABEL.pre_open, from: pre, to: opens },
    { state: 'open', label: PHASE_LABEL.open, from: opens, to: cutoff },
    { state: 'wind_down', label: PHASE_LABEL.wind_down, from: cutoff, to: closes },
    { state: 'post', label: PHASE_LABEL.post, from: closes, to: post },
  ]
  return phases.filter((p) => p.to > p.from)
}

/** The ribbon's span: 8:30 AM to 6 PM, stretched to take in a session outside them. */
export function ribbonBounds(phases: RibbonPhase[]): { from: string; to: string } {
  const hhmm = (m: number) => `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`
  const from = Math.min(minutesOf(RIBBON_FROM), ...phases.map((p) => p.from))
  const to = Math.max(minutesOf(RIBBON_TO), ...phases.map((p) => p.to))
  return { from: hhmm(from), to: hhmm(to) }
}

/** The line under the state: how long until it changes, in words. */
export function untilWords(status: Pick<OrchestratorStatus, 'state' | 'until' | 'next_state'>, now: string): string {
  if (!status.until) return status.state === 'off' ? 'No session is known in the next two weeks.' : ''
  const minutes = Math.round((new Date(status.until).getTime() - new Date(now).getTime()) / 60_000)
  const sameDay = status.until.slice(0, 10) === now.slice(0, 10)
  const when = sameDay ? clock12(status.until) : `${new Date(status.until.slice(0, 10) + 'T00:00:00').toLocaleDateString('en-IN', { weekday: 'long', day: 'numeric', month: 'long' })}, ${clock12(status.until)}`
  const left = minutes < 60 ? `${Math.max(0, minutes)} min` : minutes < 24 * 60 ? `${Math.floor(minutes / 60)} h ${minutes % 60} min` : null
  const what =
    status.state === 'open' ? 'to the last entry' :
    status.state === 'pre_open' ? 'to the open' :
    status.state === 'wind_down' ? 'to the close' :
    status.state === 'post' ? 'until the day is wrapped up' :
    'to the next pre-open'
  return left ? `${left} ${what}, ${when}` : `Next: ${PHASE_LABEL[status.next_state ?? 'pre_open'].toLowerCase()} on ${when}`
}

export interface DayStrip {
  title: string
  /** What happens next, in a few words; empty when nothing is known. */
  next: string
  open: boolean
  phases: RibbonPhase[]
  /** Where the clock stands along the strip, 0 to 100; null outside the day's hours. */
  now: number | null
}

/** The top bar's strip: whether the market is open, what is next, and where the day stands. `isOpen` is
 * the exchange clock's own answer; null when it could not be read, which is said, never guessed. */
export function dayStrip(status: Pick<OrchestratorStatus, 'state' | 'until' | 'now' | 'session'> | null, isOpen: boolean | null, loading = false): DayStrip {
  const phases = ribbonPhases(status?.session ?? null)
  const from = phases[0].from
  const to = phases[phases.length - 1].to
  const minute = status ? minutesOf(status.now) : null
  const inDay = status !== null && status.state !== 'off' && minute !== null && minute >= from && minute <= to
  const now = inDay && minute !== null ? ((minute - from) / (to - from)) * 100 : null
  if (isOpen === null) return { title: loading ? 'Checking the market' : 'Market hours unknown', next: '', open: false, phases, now }
  if (isOpen) return { title: 'Market open', next: status?.session ? `Closes ${clock12(status.session.closes)}` : '', open: true, phases, now }
  if (status?.state === 'pre_open' && status.session) return { title: 'Pre-open', next: `Opens ${clock12(status.session.opens)}`, open: false, phases, now }
  // `until` is when the next pre-open begins, 45 minutes before the bell (backend/src/orchestrator/states.py).
  const next = status?.state === 'off' && status.until ? opensWords(status.until, status.now) : ''
  return { title: 'Market shut', next, open: false, phases, now }
}

const PRE_OPEN_MINUTES = 45

function opensWords(preOpen: string, now: string): string {
  const at = clock12(minutesOf(preOpen) + PRE_OPEN_MINUTES)
  if (preOpen.slice(0, 10) === now.slice(0, 10)) return `Opens ${at}`
  const day = new Date(`${preOpen.slice(0, 10)}T00:00:00Z`).toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' })
  return `Opens ${day.replace(',', '')}, ${at}`
}

// ---- what was watched, and what broke out

export interface Breakout {
  symbol: string
  side: 'buy' | 'sell'
  at: string
  price: number | null
}

export interface Floor {
  watched: string[]
  breakouts: Breakout[]
}

/** The stocks being watched and the ones that broke out, from the decisions so far (in either order). */
export function floorFrom(decisions: OrchestratorDecision[]): Floor {
  const ordered = [...decisions].sort((a, b) => (a.at < b.at ? -1 : a.at > b.at ? 1 : 0))
  const chosen = ordered.filter((d) => d.step === 'watchlist' && d.verdict === 'chosen').at(-1)
  const watched = Array.isArray(chosen?.details.symbols) ? (chosen.details.symbols as string[]) : []
  const seen = new Set<string>()
  const breakouts: Breakout[] = []
  for (const d of ordered) {
    if (d.verdict !== 'triggered' || !d.symbol || seen.has(d.symbol)) continue
    seen.add(d.symbol)
    const trigger = (d.details.trigger ?? {}) as { price?: number }
    breakouts.push({ symbol: d.symbol, side: d.details.side === 'sell' ? 'sell' : 'buy', at: d.at, price: trigger.price ?? null })
  }
  return { watched, breakouts }
}

// ---- the day's funnel: from every stock to the few that are traded

/** One setup the desk worked the odds of, and what they said. */
export interface OddsCheck {
  symbol: string
  playbook: Playbook | null
  at: string
  passed: boolean
  /** What a trade of it was expected to make after costs, in R; null when it could not be worked out. */
  afterCosts: number | null
  reason: string
}

export type FunnelStepId = 'scanned' | 'watched' | 'setups' | 'checked' | 'passed' | 'traded'
export interface FunnelStep {
  id: FunnelStepId
  label: string
  /** Null while it is not known. */
  count: number | null
  /** The agent whose job the step is. */
  agent: string
}

export interface Funnel {
  steps: FunnelStep[]
  /** Setups seen, by playbook, most first. */
  setups: { playbook: Playbook; count: number }[]
  checks: OddsCheck[]
  /** Setups that passed the odds and were stopped after them, with the reason. */
  stopped: { symbol: string; playbook: Playbook | null; at: string; reason: string }[]
  /** The least a setup had to be expected to make, as the desk's own words gave it; null if none did. */
  needs: number | null
  /** The check that came closest; null when none has a figure. */
  best: OddsCheck | null
}

const asPlaybook = (name: string | null): Playbook | null => (name !== null && name in PLAYBOOK_LABEL ? (name as Playbook) : null)

/** What a day's decisions (oldest or newest first) say about how its setups were narrowed down.
 * `listed` is how many stocks the F&O list holds, null while it is not known. */
export function funnelFrom(decisions: OrchestratorDecision[], floor: Floor, listed: number | null = null): Funnel {
  const ordered = [...decisions].sort((a, b) => (a.at < b.at ? -1 : a.at > b.at ? 1 : 0))
  // the last word on each stock and playbook at a step: a setup is weighed again if it is seen again
  const last = (step: string) => {
    const kept = new Map<string, OrchestratorDecision>()
    for (const d of ordered) if (d.step === step && d.symbol) kept.set(`${d.symbol}/${d.playbook}`, d)
    return kept
  }
  const seen = last('signal')
  const byPlaybook = new Map<Playbook, number>()
  for (const d of seen.values()) {
    const playbook = asPlaybook(d.playbook)
    if (playbook) byPlaybook.set(playbook, (byPlaybook.get(playbook) ?? 0) + 1)
  }
  const checks = [...last('odds').values()].map((d) => {
    const figure = d.details.avg_R_after_costs
    return {
      symbol: d.symbol as string,
      playbook: asPlaybook(d.playbook),
      at: d.at,
      passed: d.verdict === 'pass',
      afterCosts: typeof figure === 'number' && Number.isFinite(figure) ? figure : null,
      reason: d.reason,
    }
  })
  const traded = last('order')
  const filled = [...traded.values()].filter((d) => d.verdict === 'filled').length
  const after = ['size', 'instrument', 'risk', 'order'].flatMap((step) => [...last(step).entries()])
  const stopped = checks
    .filter((c) => c.passed && traded.get(`${c.symbol}/${c.playbook}`)?.verdict !== 'filled')
    .map((c) => {
      const why = after.filter(([key, d]) => key === `${c.symbol}/${c.playbook}` && d.verdict !== 'pass').at(-1)?.[1]
      return { symbol: c.symbol, playbook: c.playbook, at: c.at, reason: why?.reason ?? 'Not traded; no reason was written down.' }
    })
  const needs = ordered.map((d) => (d.step === 'odds' ? /([+-]?[\d.]+)R least average R/.exec(d.reason)?.[1] : undefined)).filter((x) => x !== undefined).at(-1)
  const known = checks.filter((c) => c.afterCosts !== null)
  return {
    steps: [
      { id: 'scanned', label: 'Scanned', count: floor.watched.length ? listed : 0, agent: 'screener-agent' },
      { id: 'watched', label: 'Watched', count: floor.watched.length, agent: 'screener-agent' },
      { id: 'setups', label: 'Setups', count: seen.size || floor.breakouts.length, agent: 'market-analyst' },
      { id: 'checked', label: 'Checked', count: checks.length, agent: 'backtesting-agent' },
      { id: 'passed', label: 'Passed', count: checks.filter((c) => c.passed).length, agent: 'risk-manager' },
      { id: 'traded', label: 'Traded', count: filled, agent: 'execution-agent' },
    ],
    setups: [...byPlaybook.entries()].map(([playbook, count]) => ({ playbook, count })).sort((a, b) => b.count - a.count),
    checks,
    stopped,
    needs: needs === undefined || !Number.isFinite(Number(needs)) ? null : Number(needs),
    best: known.length ? known.reduce((a, b) => ((b.afterCosts as number) > (a.afterCosts as number) ? b : a)) : null,
  }
}

/** The day before `day` that the exchange was open on, stepping over weekends and `shut` days; null if
 * none is found in three weeks. */
export function previousSession(day: string, shut: ReadonlySet<string>): string | null {
  const at = new Date(`${day}T00:00:00Z`)
  for (let i = 0; i < 21; i++) {
    at.setUTCDate(at.getUTCDate() - 1)
    const iso = at.toISOString().slice(0, 10)
    if (at.getUTCDay() !== 0 && at.getUTCDay() !== 6 && !shut.has(iso)) return iso
  }
  return null
}

/** What the agents said, newest first, with the same words from the same agent told once: a restart
 * repeats where the day stands, and six copies of it hide what happened. */
export function foldRepeats(decisions: OrchestratorDecision[]): { decision: OrchestratorDecision; times: number }[] {
  const out = new Map<string, { decision: OrchestratorDecision; times: number }>()
  for (const d of decisions) {
    const key = `${d.agent}|${d.reason}`
    const had = out.get(key)
    if (had) had.times += 1
    else out.set(key, { decision: d, times: 1 })
  }
  return [...out.values()]
}

/** `market-analyst` as a person would write it: `Market analyst`. */
export function agentName(agent: string | null): string {
  if (!agent) return 'A person'
  const words = agent.replace(/-agent$/, '').replace(/-/g, ' ')
  return words === 'ceo' ? 'CEO' : words[0].toUpperCase() + words.slice(1)
}

/** The same inside a sentence: `the market analyst`, `the backtesting agent`. */
export function agentRole(agent: string): string {
  const words = agent.replace(/-/g, ' ')
  return words === 'ceo agent' ? 'CEO agent' : words
}

/** Swarmed dots: each check at its figure along `width`, stacked where they would touch. */
export function swarm<T>(items: { item: T; x: number }[], floor: number, size = 12.5): { item: T; x: number; y: number }[] {
  const placed: { item: T; x: number; y: number }[] = []
  for (const { item, x } of [...items].sort((a, b) => a.x - b.x)) {
    let y = floor
    while (placed.some((p) => Math.hypot(p.x - x, p.y - y) < size)) y -= 1.5
    placed.push({ item, x, y })
  }
  return placed
}

/** The decisions a replay has reached by `minute` of its day. */
export function upTo(decisions: OrchestratorDecision[], minute: number): OrchestratorDecision[] {
  return decisions.filter((d) => minutesOf(d.at) <= minute)
}

/** A replay's state at `minute`, from the regular session's phases. */
export function stateAt(minute: number, session: SessionShape | null = REGULAR): DayState {
  const phase = ribbonPhases(session).find((p) => minute >= p.from && minute < p.to)
  return phase ? phase.state : 'off'
}

// ---- the lanes

/** A lane's price scale: its bars so far and its range, with a little room above and below. */
export function laneScale(lane: Lane, uptoMinute: number, levels: number[] = []): { lo: number; hi: number } {
  const prices = lane.bars.filter((b) => minutesOf(b[0]) + 5 <= uptoMinute).flatMap((b) => [b[2], b[3]])
  if (lane.opening_range) prices.push(...lane.opening_range)
  if (prices.length) prices.push(...levels)
  if (!prices.length) return { lo: 0, hi: 1 }
  const lo = Math.min(...prices)
  const hi = Math.max(...prices)
  const pad = (hi - lo || hi * 0.01 || 1) * 0.12
  return { lo: lo - pad, hi: hi + pad }
}

/** Where a price sits against the opening range: above, below or inside, and by how much. */
export function versusRange(price: number, range: [number, number] | null): { where: 'above' | 'below' | 'inside' | 'unknown'; pct: number } {
  if (!range) return { where: 'unknown', pct: 0 }
  const [lo, hi] = range
  if (price > hi) return { where: 'above', pct: (price / hi - 1) * 100 }
  if (price < lo) return { where: 'below', pct: (1 - price / lo) * 100 }
  return { where: 'inside', pct: 0 }
}

export function inr(x: number): string {
  return x.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

// ---- the playbooks' trades

/** Short enough for a table's column. */
export const PLAYBOOK_SHORT: Record<Playbook, string> = { orb: 'Opening range', ob_retest: 'Order block', sweep_reversal: 'Sweep' }
export const PLAYBOOK_LABEL: Record<Playbook, string> = {
  orb: 'Opening-range breakout',
  ob_retest: 'Order-block retest',
  sweep_reversal: 'Sweep reversal',
}

export const EXIT_WORDS = { stop: 'stopped out', target: 'hit its target', flat_by: 'out at 3:10 PM', session_end: 'out at the close' } as const

export interface TradeNow {
  trade: OrchestratorTrade
  open: boolean
  price: number // the underlying's: the exit price once closed, else the latest price known
  pnl: number | null // after costs once closed; before the exit's costs while open; null: not known yet
}

/** A trade as it stood at `minute` (a replay), or now (`minute` null): not yet taken is null. An
 * open trade is priced from its lane's last complete 5-minute close, else its own mark. */
export function tradeAt(trade: OrchestratorTrade, minute: number | null, lane?: Lane): TradeNow | null {
  if (minute !== null && minutesOf(trade.entry_at) > minute) return null
  const closed = trade.status === 'closed' && trade.exit_at !== null && (minute === null || minutesOf(trade.exit_at) <= minute)
  const sign = trade.side === 'buy' ? 1 : -1
  if (closed && trade.exit_price !== null) {
    return { trade, open: false, price: trade.exit_price, pnl: trade.net_pnl ?? (trade.exit_price - trade.entry_price) * trade.quantity * sign - trade.costs }
  }
  const lastBar = lane && minute !== null ? lane.bars.filter((b) => minutesOf(b[0]) + 5 <= minute).at(-1) : undefined
  const price = lastBar ? lastBar[4] : (trade.mark_price ?? trade.entry_price)
  if (trade.instrument === 'option') {
    // an option's value needs its model: known live from its mark, in a replay at its exit
    const pnl = minute === null && trade.mark_value !== null && trade.entry_value !== null
      ? (trade.mark_value - trade.entry_value) * trade.quantity - trade.costs
      : null
    return { trade, open: true, price, pnl }
  }
  // cash, or a future (its basis held for the day): the underlying's move
  return { trade, open: true, price, pnl: (price - trade.entry_price) * trade.quantity * sign - trade.costs }
}

/** Where a price sits on a trade's stop-to-target bar, 0 (the stop) to 100 (the target), either side. */
export function stopToTarget(trade: Pick<OrchestratorTrade, 'stop' | 'target'>, price: number): number {
  const span = trade.target - trade.stop
  if (!span) return 50
  return Math.max(0, Math.min(100, ((price - trade.stop) / span) * 100))
}

/** The day's trades at a moment: how many, won, open, and the net P&L (open ones marked). */
export function book(trades: (TradeNow | null)[]): { taken: number; open: number; won: number; net: number; unpriced: number } {
  const now = trades.filter((t): t is TradeNow => t !== null)
  return {
    taken: now.length,
    open: now.filter((t) => t.open).length,
    won: now.filter((t) => !t.open && (t.pnl ?? 0) > 0).length,
    net: now.reduce((sum, t) => sum + (t.pnl ?? 0), 0),
    unpriced: now.filter((t) => t.pnl === null).length,
  }
}

/** What a trade was made with, in words: "45 shares", "1 lot of 400 · INFY 29 Dec future". */
export function tradeWhat(t: Pick<OrchestratorTrade, 'instrument' | 'quantity' | 'lot_size' | 'contract' | 'side'>): string {
  if (t.instrument === 'equity') return `${t.quantity} shares`
  const lots = Math.round(t.quantity / Math.max(t.lot_size, 1))
  return `${lots} lot${lots === 1 ? '' : 's'} of ${t.lot_size} · ${t.contract ?? ''}`
}

// ---- the range radar

// the clock ring closes the spokes, and the names stand outside it, so neither runs into the other
export const RADAR = { mid: 145, half: 36, min: 32, max: 222, clock: 238, labels: 256 }

/** How far from the centre a price sits: the ring is the opening range (its inner edge the low, its
 * outer edge the high), so a breakout above lies outside the ring and one below inside its hole. */
export function radarRadius(price: number, range: [number, number] | null): number {
  if (!range) return RADAR.mid
  const [lo, hi] = range
  const half = (hi - lo) / 2 || 1
  const x = (price - (lo + hi) / 2) / half
  return Math.max(RADAR.min, Math.min(RADAR.max, RADAR.mid + x * RADAR.half))
}

/** Each spoke's angle, clockwise from twelve o'clock, in radians. */
export function radarAngle(i: number, n: number): number {
  return ((-90 + (360 / Math.max(n, 1)) * i) * Math.PI) / 180
}

/** How much of the session has passed, 0 to 1 (09:15 to 15:30). */
export function sessionDone(minute: number): number {
  return Math.max(0, Math.min(1, (minute - minutesOf('09:15')) / (minutesOf('15:30') - minutesOf('09:15'))))
}
