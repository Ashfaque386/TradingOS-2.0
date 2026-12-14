'use client'

import { useEffect, useMemo, useState } from 'react'
import { Pause, Play, RotateCcw } from 'lucide-react'
import { useAuth } from '@/components/auth/auth-provider'
import { usePreferences } from '@/components/providers/preferences-provider'
import { useConsoleState } from '@/components/shell/console-state'
import { EquityPanel } from '@/components/equity/equity-panel'
import { ErrorNotice } from '@/components/ui/error-notice'
import {
  type Lane,
  type OrchestratorDecision,
  type OrchestratorTrade,
  getLanes,
  getOrchestratorDecisions,
  getOrchestratorTrades,
  getLiveOrders,
  getOrchestratorStatus,
  getRecordedDays,
  getTodaysPaperPnl,
  getUnrealizedPaperPnl,
  replayRecordedDay,
  setOrchestrator,
} from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { can } from '@/lib/permissions'
import {
  REGULAR,
  clock12,
  floorFrom,
  minutesOf,
  stateAt,
  tradeAt,
  untilWords,
  upTo,
} from '@/lib/today'
import { usePolling } from '@/lib/use-polling'
import { AgentChatter } from './agent-chatter'
import { AgentFloor } from './agent-floor'
import { DayRibbon } from './day-ribbon'
import { LiveLanes } from './live-lanes'
import { RangeRadar } from './range-radar'
import { LiveOrders } from './live-orders'
import { TradesPanel } from './trades-panel'

const STATE_LABEL = { pre_open: 'Pre-open', open: 'Open', wind_down: 'Wind-down', post: 'After the close', off: 'Market shut' } as const
const REPLAY_FROM = minutesOf('09:15')
const REPLAY_TO = minutesOf('15:30')

interface Replay {
  day: string
  runId: string
  decisions: OrchestratorDecision[] // newest first
  trades: OrchestratorTrade[]
  lanes: Lane[]
  minute: number
  playing: boolean
}

function dayWords(day: string): string {
  return new Date(`${day}T00:00:00`).toLocaleDateString('en-IN', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' })
}

function rupees(x: number): string {
  return `${x >= 0 ? '+' : '-'}₹${Math.abs(x).toLocaleString('en-IN', { maximumFractionDigits: 0 })}`
}

export function TodayView() {
  const { role } = useAuth()
  const { reduceMotion } = usePreferences()
  const { marketHours, killSwitch } = useConsoleState()
  const mayControl = can(role, 'PUT /api/v1/orchestrator/control')
  const mayReplay = can(role, 'POST /api/v1/orchestrator/replays')
  const mayDecideLive = can(role, 'POST /api/v1/orchestrator/live-orders/{ticket_id}/approve')

  const status = usePolling(getOrchestratorStatus, { intervalMs: 5_000 })
  const live = usePolling(() => getOrchestratorDecisions({ limit: 200 }), { intervalMs: 5_000 })
  const liveTrades = usePolling(() => getOrchestratorTrades(), { intervalMs: 10_000 })
  const liveOrders = usePolling(() => getLiveOrders(), { intervalMs: 5_000 })
  const pnl = usePolling(getTodaysPaperPnl, { intervalMs: 20_000 })
  const unrealized = usePolling(getUnrealizedPaperPnl, { intervalMs: 20_000 })

  const [replay, setReplay] = useState<Replay | null>(null)
  const [speedMs, setSpeedMs] = useState(450)
  const [days, setDays] = useState<{ day: string; source: string }[] | null>(null)
  const [pickedDay, setPickedDay] = useState('')
  const [whatIf, setWhatIf] = useState<{ instrument: '' | 'cash' | 'futures' | 'options'; capital: string; maxLoss: string; maxPosition: string }>({ instrument: '', capital: '', maxLoss: '', maxPosition: '' })
  const [busy, setBusy] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

  // ---- live or replay: one set of inputs for every panel below
  const liveDecisions = useMemo(() => live.data ?? [], [live.data])
  const decisions = useMemo(
    () => (replay ? upTo(replay.decisions, replay.minute) : liveDecisions),
    [replay, liveDecisions],
  )
  const state = replay ? stateAt(replay.minute) : (status.data?.state ?? 'off')
  const floor = useMemo(() => floorFrom(decisions, state), [decisions, state])
  const nowMinute = replay ? replay.minute : status.data ? minutesOf(status.data.now) : null
  const session = replay ? REGULAR : (status.data?.session ?? (status.data?.state === 'off' ? null : REGULAR))

  const watchedKey = floor.watched.join(',')
  const lanesLive = usePolling(() => getLanes(watchedKey.split(',')), { intervalMs: 30_000, enabled: !replay && watchedKey !== '' })
  const lanes = useMemo(() => (replay ? replay.lanes : watchedKey ? (lanesLive.data?.lanes ?? []) : []), [replay, watchedKey, lanesLive.data])
  const trades = useMemo(() => (replay ? replay.trades : (liveTrades.data ?? [])), [replay, liveTrades.data])
  const playbooksOn = replay ? true : (status.data?.playbooks ?? false)
  const tradesNow = useMemo(() => {
    const byLane = new Map(lanes.map((l) => [l.symbol, l]))
    return trades.map((t) => tradeAt(t, replay ? replay.minute : null, byLane.get(t.symbol))).filter((t) => t !== null)
  }, [trades, lanes, replay])

  // the replay's clock: five minutes of session a step
  useEffect(() => {
    if (!replay?.playing) return
    const timer = setInterval(() => {
      setReplay((r) => {
        if (!r) return r
        const next = r.minute + 5
        return next > REPLAY_TO ? { ...r, minute: REPLAY_TO, playing: false } : { ...r, minute: next }
      })
    }, speedMs)
    return () => clearInterval(timer)
  }, [replay?.playing, speedMs])

  async function toggle(on: boolean) {
    setBusy('control')
    setActionError(null)
    try {
      await setOrchestrator(on)
      await Promise.all([status.refresh(), live.refresh()])
    } catch (err) {
      setActionError(messageOf(err, 'Could not turn the trading day on or off.'))
    } finally {
      setBusy(null)
    }
  }

  async function openReplay() {
    setActionError(null)
    try {
      const list = await getRecordedDays()
      setDays(list)
      setPickedDay(list[0]?.day ?? '')
    } catch (err) {
      setActionError(messageOf(err, 'Could not list the recorded sessions.'))
    }
  }

  async function startReplay() {
    if (!pickedDay) return
    setBusy('replay')
    setActionError(null)
    try {
      const run = await replayRecordedDay(pickedDay, 10, {
        ...(whatIf.instrument ? { instrument: whatIf.instrument } : {}),
        ...(Number(whatIf.capital) > 0 ? { capital: Number(whatIf.capital) } : {}),
        ...(Number(whatIf.maxLoss) > 0 ? { max_loss_per_trade: Number(whatIf.maxLoss) } : {}),
        ...(Number(whatIf.maxPosition) > 0 ? { max_position_pct: Math.min(100, Number(whatIf.maxPosition)) } : {}),
      })
      const [all, tradesForDay, lanesForDay] = await Promise.all([
        getOrchestratorDecisions({ runId: run.run_id, limit: 1000 }),
        getOrchestratorTrades({ runId: run.run_id }),
        run.watching.length ? getLanes(run.watching, run.day) : Promise.resolve({ lanes: [] as Lane[] }),
      ])
      setReplay({ day: run.day, runId: run.run_id, decisions: all, trades: tradesForDay, lanes: lanesForDay.lanes, minute: REPLAY_FROM, playing: !reduceMotion })
      setDays(null)
    } catch (err) {
      setActionError(messageOf(err, 'Could not replay that session.'))
    } finally {
      setBusy(null)
    }
  }

  const ks = [killSwitch.paper, killSwitch.live]
  const killSwitchTripped = ks.some((k) => k?.tripped)
  const killSwitchUnknown = !killSwitchTripped && ks.some((k) => k === null)
  const enabled = status.data?.enabled ?? false
  const until = !replay && status.data ? untilWords(status.data, status.data.now) : replay ? `${clock12(replay.minute)} in the replay` : ''

  return (
    <div className="today">
      <section className="today-head" aria-label="Where the day stands">
        <div>
          <p className="today-date">
            {replay
              ? `Replay of ${dayWords(replay.day)} · its trades are simulated and never count`
              : status.data
                ? `${dayWords(status.data.day)} · ${status.data.session?.name ?? (status.data.session ? 'NSE regular session' : 'no session today')}`
                : 'Reading the orchestrator…'}
          </p>
          <h1 className="today-state">
            {STATE_LABEL[state]}
            {until && <span className="today-until">{until}</span>}
          </h1>
        </div>
        <div className="today-controls">
          {!replay && (
            <div className="today-switch" role="group" aria-label="Run the trading day">
              <button type="button" aria-pressed={enabled} disabled={!mayControl || busy !== null} onClick={() => void toggle(true)}>On</button>
              <button type="button" aria-pressed={!enabled} disabled={!mayControl || busy !== null} onClick={() => void toggle(false)}>Off</button>
            </div>
          )}
          <span className="today-mode">{playbooksOn ? <>Trading on <b>paper</b></> : <>Playbooks <b>off</b>: watching only</>}</span>
          {!replay && mayReplay && days === null && (
            <button type="button" className="today-button" onClick={() => void openReplay()}>Replay a recorded day</button>
          )}
        </div>
        {!mayControl && !replay && (
          <p className="today-note">Only an administrator or a portfolio manager may turn the trading day on or off.</p>
        )}
        {!replay && status.data && !enabled && (
          <p className="today-note">The orchestrator is off: it keeps the clock but watches nothing. Turn it on to run the day.</p>
        )}
        {actionError && <ErrorNotice message={actionError} />}
        {status.error && <ErrorNotice message={`The orchestrator's status is not updating: ${status.error}`} onRetry={() => void status.refresh()} />}

        {days !== null && !replay && (
          <div className="today-replay-pick">
            {days.length === 0 ? (
              <p className="today-note">No recorded session is kept yet: the minute Screener keeps one each day it runs.</p>
            ) : (
              <>
                <label htmlFor="replay-day">Recorded session</label>
                <select id="replay-day" value={pickedDay} onChange={(e) => setPickedDay(e.target.value)}>
                  {days.map((d) => (
                    <option key={d.day} value={d.day}>{dayWords(d.day)} ({d.source})</option>
                  ))}
                </select>
                <label htmlFor="replay-instrument">Trade with</label>
                <select id="replay-instrument" value={whatIf.instrument} onChange={(e) => setWhatIf({ ...whatIf, instrument: e.target.value as typeof whatIf.instrument })}>
                  <option value="">the operating value</option>
                  <option value="cash">cash</option>
                  <option value="futures">futures (modelled)</option>
                  <option value="options">options (modelled)</option>
                </select>
                <label htmlFor="replay-capital">Capital, ₹</label>
                <input id="replay-capital" inputMode="numeric" placeholder="as set" value={whatIf.capital} onChange={(e) => setWhatIf({ ...whatIf, capital: e.target.value.replace(/[^0-9]/g, '') })} />
                <label htmlFor="replay-max-loss">Most a trade may lose, ₹</label>
                <input id="replay-max-loss" inputMode="numeric" placeholder="as set" value={whatIf.maxLoss} onChange={(e) => setWhatIf({ ...whatIf, maxLoss: e.target.value.replace(/[^0-9]/g, '') })} />
                <label htmlFor="replay-max-position">Largest position, % of capital</label>
                <input id="replay-max-position" inputMode="numeric" placeholder="as set" value={whatIf.maxPosition} onChange={(e) => setWhatIf({ ...whatIf, maxPosition: e.target.value.replace(/[^0-9]/g, '') })} />
                <button type="button" className="today-button today-button-primary" disabled={busy !== null} onClick={() => void startReplay()}>
                  {busy === 'replay' ? 'Replaying the day…' : 'Play it'}
                </button>
              </>
            )}
            <button type="button" className="today-button" onClick={() => setDays(null)}>Cancel</button>
          </div>
        )}

        {replay && (
          <div className="today-player">
            <button type="button" className="today-button" aria-label={replay.playing ? 'Pause the replay' : 'Play the replay'} onClick={() => setReplay({ ...replay, playing: !replay.playing, minute: replay.minute >= REPLAY_TO ? REPLAY_FROM : replay.minute })}>
              {replay.playing ? <Pause className="size-4" /> : <Play className="size-4" />}
            </button>
            <input
              type="range"
              aria-label="Time in the replayed session"
              min={REPLAY_FROM}
              max={REPLAY_TO}
              step={5}
              value={replay.minute}
              onChange={(e) => setReplay({ ...replay, minute: Number(e.target.value), playing: false })}
            />
            <span className="today-clock">{clock12(replay.minute)}</span>
            <select aria-label="Replay speed" value={speedMs} onChange={(e) => setSpeedMs(Number(e.target.value))}>
              <option value={900}>1×</option>
              <option value={450}>2×</option>
              <option value={220}>4×</option>
            </select>
            <button type="button" className="today-button" onClick={() => setReplay(null)}>
              <RotateCcw className="size-4" aria-hidden="true" /> Back to today
            </button>
          </div>
        )}

        <DayRibbon nowMinute={nowMinute} session={session} decisions={decisions} />
      </section>

      <div className="today-grid">
        <div className="today-main">
          <section aria-labelledby="floor-title">
            <h2 id="floor-title">The trading floor</h2>
            <p className="today-sub">Each step of a day trade is an agent&apos;s job, in order. A ring turns while an agent is working.</p>
            <AgentFloor floor={floor} playbooksOn={playbooksOn} />
          </section>
          <section aria-labelledby="lanes-title">
            <h2 id="lanes-title">Watching, live</h2>
            <p className="today-sub">
              {floor.watched.length
                ? 'The shaded band is each stock’s opening range, the line its price. A breakout is a match, not a buy.'
                : state === 'open' || state === 'wind_down'
                  ? 'The stocks to watch are chosen at 9:30 AM, once the opening range is set.'
                  : 'The orchestrator picks today’s stocks at 9:30 AM on a trading day.'}
            </p>
            {lanes.length > 0 && nowMinute !== null && (
              <LiveLanes lanes={lanes} uptoMinute={nowMinute} breakouts={floor.breakouts} trades={tradesNow} />
            )}
            {!replay && lanesLive.error && <ErrorNotice message={`The lanes are not updating: ${lanesLive.error}`} onRetry={() => void lanesLive.refresh()} />}
          </section>
        </div>
        <div className="today-side">
          {!replay && (status.data?.mode === 'live' || (liveOrders.data ?? []).length > 0) && (
            <section aria-labelledby="live-orders-title" className="today-live-orders">
              <h2 id="live-orders-title">Live orders</h2>
              <p className="today-sub">Each live entry waits for a yes that names it, unless live autonomy is on. Its exits go with that yes.</p>
              {liveOrders.error && <ErrorNotice message={`The live orders are not updating: ${liveOrders.error}`} onRetry={() => void liveOrders.refresh()} />}
              <LiveOrders orders={liveOrders.data ?? []} mayDecide={mayDecideLive} onChanged={() => void liveOrders.refresh()} />
            </section>
          )}
          <section aria-labelledby="trades-title">
            <h2 id="trades-title">{!replay && status.data?.mode === 'live' ? 'Trades' : 'Paper trades'}</h2>
            <p className="today-sub">Each trade&apos;s stop, entry and target, where its price is, and the odds it was taken on.</p>
            {!replay && liveTrades.error && <ErrorNotice message={`The trades are not updating: ${liveTrades.error}`} onRetry={() => void liveTrades.refresh()} />}
            <TradesPanel trades={trades} minute={replay ? replay.minute : null} lanes={lanes} playbooksOn={playbooksOn} />
          </section>
          <section aria-labelledby="radar-title">
            <h2 id="radar-title">Range radar</h2>
            <p className="today-sub">Each watched stock on its own spoke, against its opening range.</p>
            {lanes.length > 0 && nowMinute !== null ? (
              <RangeRadar lanes={lanes} uptoMinute={nowMinute} breakouts={floor.breakouts} />
            ) : (
              <p className="chatter-empty">The radar fills in once the stocks to watch are chosen, at 9:30 AM.</p>
            )}
          </section>
          <section aria-labelledby="chatter-title">
            <h2 id="chatter-title">Agent chatter</h2>
            <p className="today-sub">What each agent decided, and why. Newest first.</p>
            {!replay && live.error && <ErrorNotice message={`The decisions are not updating: ${live.error}`} onRetry={() => void live.refresh()} />}
            <AgentChatter decisions={decisions} reduceMotion={reduceMotion} />
          </section>
        </div>
      </div>

      <section className="today-safety" aria-label="Money and safety">
        <div>
          <span>Today&apos;s realized P&amp;L, before costs</span>
          <strong className={pnl.data ? (pnl.data.realized_pnl < 0 ? 'down' : pnl.data.realized_pnl > 0 ? 'up' : '') : ''}>
            {pnl.data ? rupees(pnl.data.realized_pnl) : '—'}
          </strong>
          {pnl.data && <small>{rupees(pnl.data.net_realized_pnl)} after ₹{pnl.data.costs_total.toFixed(0)} of costs · {pnl.data.fill_count} fills</small>}
        </div>
        <div>
          <span>Unrealized P&amp;L</span>
          <strong className={unrealized.data?.unrealized_pnl == null ? '' : unrealized.data.unrealized_pnl < 0 ? 'down' : unrealized.data.unrealized_pnl > 0 ? 'up' : ''}>
            {unrealized.data?.unrealized_pnl == null ? '—' : rupees(unrealized.data.unrealized_pnl)}
          </strong>
          {unrealized.data && <small>{unrealized.data.price_source === 'none' ? 'no price feed' : `priced from ${unrealized.data.price_source}`}</small>}
        </div>
        <div>
          <span>Kill switch</span>
          <strong className={killSwitchTripped ? 'down' : killSwitchUnknown ? 'warn' : 'up'}>
            {killSwitchTripped ? 'TRIPPED' : killSwitchUnknown ? 'UNKNOWN' : 'OFF · ARMED'}
          </strong>
          {(['paper', 'live'] as const).map((mode, i) =>
            ks[i]?.tripped ? <small key={mode}>{mode}: {ks[i]?.trip_reason ?? 'no reason recorded'}</small> : null,
          )}
          {killSwitchUnknown && <small>Could not read the {killSwitch.paper === null ? 'paper' : 'live'} kill switch</small>}
        </div>
        <div>
          <span>Market hours</span>
          <strong>{marketHours === null ? '—' : marketHours.is_open ? 'OPEN' : 'CLOSED'}</strong>
          <small>Live trading stays off until its own approvals are built.</small>
        </div>
      </section>

      <EquityPanel mode="paper" compact />
      <EquityPanel mode="live" compact />
    </div>
  )
}
