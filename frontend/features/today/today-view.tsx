'use client'

import { useMemo, useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { usePreferences } from '@/components/shell/preferences-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Pair, Pairs } from '@/components/ui/figures'
import { Empty, Panel } from '@/components/ui/panel'
import { Switch } from '@/components/ui/switch'
import {
  type ReplayWhatIf,
  getFoUniverse,
  getHolidays,
  getLanes,
  getLiveOrders,
  getMacroCalendar,
  getOrchestratorDecisions,
  getOrchestratorStatus,
  getOrchestratorTrades,
  getRecordedDays,
  setOrchestrator,
} from '@/lib/api'
import { comingUp, holidayOn, shutDays } from '@/lib/coming-up'
import { messageOf } from '@/lib/errors'
import { dayLong, dayNamed } from '@/lib/format'
import { can } from '@/lib/permissions'
import { REGULAR, clock12, dayStrip, floorFrom, funnelFrom, minutesOf, previousSession, stateAt, tradeAt, untilWords, upTo } from '@/lib/today'
import { usePolling } from '@/lib/use-polling'
import { useQuery } from '@/lib/use-query'
import { AgentFeed } from './agent-feed'
import { DayFunnel } from './day-funnel'
import { DayRibbon } from './day-ribbon'
import { EquityPanel } from './equity-panel'
import { LiveOrders } from './live-orders'
import { MoneyPanel } from './money-panel'
import { type Replay, ReplayPicker, ReplayPlayer, runReplay } from './replay'
import { TradesPanel } from './trades-panel'
import { WatchedStocks } from './watched-stocks'

const STATE_LABEL = { pre_open: 'Pre-open', open: 'Market open', wind_down: 'Winding down', post: 'After the close', off: 'Market shut' } as const
const CLOSE = minutesOf('15:30')

export function TodayView() {
  const { role } = useAuth()
  const { reduceMotion } = usePreferences()
  const mayControl = can(role, 'PUT /api/v1/orchestrator/control')
  const mayReplay = can(role, 'POST /api/v1/orchestrator/replays')
  const mayDecideLive = can(role, 'POST /api/v1/orchestrator/live-orders/{ticket_id}/approve')

  const status = usePolling(getOrchestratorStatus, { intervalMs: 5_000 })
  const live = usePolling(() => getOrchestratorDecisions({ limit: 1000 }), { intervalMs: 5_000 })
  const liveTrades = usePolling(() => getOrchestratorTrades(), { intervalMs: 10_000 })
  const liveOrders = usePolling(() => getLiveOrders(), { intervalMs: 5_000 })
  const list = useQuery('fo-universe', getFoUniverse).data
  const today = status.data?.day ?? null
  const calendar = usePolling(async () => {
    const year = Number(today!.slice(0, 4))
    const [thisYear, nextYear, macro] = await Promise.allSettled([getHolidays(year), getHolidays(year + 1), getMacroCalendar()])
    const known = <T,>(r: PromiseSettledResult<T>) => (r.status === 'fulfilled' ? r.value : null)
    return { holidays: [known(thisYear), known(nextYear)], macro: known(macro) }
  }, { intervalMs: 3_600_000, enabled: today !== null })

  const [replay, setReplay] = useState<Replay | null>(null)
  const [days, setDays] = useState<{ day: string; source: string }[] | null>(null)
  const [busy, setBusy] = useState<'control' | 'replay' | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

  // ---- which day the panels show: a replay, today, or (with the market shut and nothing watched
  // today) the last session, said as such
  const todays = useMemo(() => live.data ?? [], [live.data])
  const inSession = status.data?.state === 'open' || status.data?.state === 'wind_down'
  const nothingToday = live.data !== null && !floorFrom(todays).watched.length && status.data !== null && !inSession
  const holidays = calendar.data?.holidays ?? null
  const last = !replay && nothingToday && holidays && today ? previousSession(today, shutDays(holidays)) : null
  const lastDay = usePolling(async () => {
    const [decisions, trades] = await Promise.all([getOrchestratorDecisions({ day: last!, limit: 1000 }), getOrchestratorTrades({ day: last! })])
    return { day: last!, decisions, trades }
  }, { intervalMs: 3_600_000, enabled: last !== null })
  const shownLast = last !== null && lastDay.data?.day === last && floorFrom(lastDay.data.decisions).watched.length > 0 ? lastDay.data : null

  const decisions = useMemo(
    () => (replay ? upTo(replay.decisions, replay.minute) : (shownLast?.decisions ?? todays)),
    [replay, shownLast, todays],
  )
  const state = replay ? stateAt(replay.minute) : (status.data?.state ?? 'off')
  const floor = useMemo(() => floorFrom(decisions), [decisions])
  const funnel = useMemo(() => funnelFrom(decisions, floor, list?.stocks), [decisions, floor, list])
  const nowMinute = replay ? replay.minute : status.data ? minutesOf(status.data.now) : null
  const panelMinute = replay ? replay.minute : shownLast ? CLOSE : nowMinute
  const session = replay ? REGULAR : (status.data?.session ?? (status.data?.state === 'off' ? null : REGULAR))

  const watchedKey = floor.watched.join(',')
  const laneDay = shownLast?.day
  const laneKey = `${laneDay ?? ''}:${watchedKey}`
  const lanesLive = usePolling(async () => ({ key: laneKey, lanes: (await getLanes(watchedKey.split(','), laneDay)).lanes }), { intervalMs: laneDay ? 3_600_000 : 30_000, enabled: !replay && watchedKey !== '' })
  const lanes = useMemo(() => (replay ? replay.lanes : lanesLive.data?.key === laneKey ? lanesLive.data.lanes : []), [replay, laneKey, lanesLive.data])
  const trades = useMemo(() => (replay ? replay.trades : (shownLast?.trades ?? liveTrades.data ?? [])), [replay, shownLast, liveTrades.data])
  const playbooksOn = replay ? true : (status.data?.playbooks ?? false)
  const tradesNow = useMemo(() => {
    const byLane = new Map(lanes.map((l) => [l.symbol, l]))
    return trades.map((t) => tradeAt(t, replay ? replay.minute : null, byLane.get(t.symbol))).filter((t) => t !== null)
  }, [trades, lanes, replay])

  async function toggle(on: boolean) {
    setBusy('control')
    setActionError(null)
    try {
      await setOrchestrator(on)
      await Promise.all([status.refresh(), live.refresh()])
    } catch (err) {
      setActionError(messageOf(err, 'Could not turn the trading desk on or off.'))
    } finally {
      setBusy(null)
    }
  }

  async function openReplay() {
    setActionError(null)
    try {
      setDays(await getRecordedDays())
    } catch (err) {
      setActionError(messageOf(err, 'Could not list the recorded sessions.'))
    }
  }

  async function startReplay(day: string, whatIf: ReplayWhatIf) {
    setBusy('replay')
    setActionError(null)
    try {
      setReplay(await runReplay(day, whatIf, !reduceMotion))
      setDays(null)
    } catch (err) {
      setActionError(messageOf(err, 'Could not replay that session.'))
    } finally {
      setBusy(null)
    }
  }

  const enabled = status.data?.enabled ?? false
  const isLive = status.data?.mode === 'live'
  const shut = today && holidays && status.data?.state === 'off' ? holidayOn(today, holidays) : null
  const until = replay
    ? `${clock12(replay.minute)} in the replay`
    : status.data
      ? status.data.state === 'off' ? dayStrip(status.data, false).next : untilWords(status.data, status.data.now)
      : ''
  const next = today && calendar.data ? comingUp(today, calendar.data.holidays, calendar.data.macro) : null

  return (
    <div className="view">
      <section className="today-head" aria-label="Where the day stands">
        <div className="today-state">
          <p>
            {replay
              ? `Replay of ${dayLong(replay.day)}. Its trades are simulated and never count.`
              : status.data
                ? `${dayLong(status.data.day)}${status.data.session?.name ? `, ${status.data.session.name}` : shut ? `, ${shut}` : ''}`
                : 'Reading the trading desk…'}
          </p>
          <h1>{STATE_LABEL[state]}{until && <span>{until}</span>}</h1>
        </div>
        {!replay && (
          <div className="today-controls">
            <span className="today-desk">Trading desk <Switch label="Run the trading desk" checked={enabled} disabled={!mayControl || !status.data} busy={busy === 'control'} onChange={(on) => void toggle(on)} /></span>
            <span className={`tag ${!playbooksOn ? '' : isLive ? 'tag-warn' : 'tag-accent'}`}>{!playbooksOn ? 'Watching only' : isLive ? 'Live money' : 'On paper'}</span>
            {mayReplay && days === null && <button type="button" className="btn" onClick={() => void openReplay()}>Replay a day</button>}
          </div>
        )}
      </section>

      {!mayControl && !replay && <p className="note">Only an administrator or a portfolio manager may turn the trading desk on or off.</p>}
      {!replay && status.data && !enabled && <p className="note">The trading desk is off: it keeps the clock but watches nothing. Turn it on to run the day.</p>}
      {!replay && isLive && playbooksOn && <p className="note">Live: each entry waits for your yes, unless live autonomy is on.</p>}
      {actionError && <ErrorNotice message={actionError} />}
      {status.error && <ErrorNotice message={`The trading desk's status is not updating: ${status.error}`} onRetry={() => void status.refresh()} />}
      {days !== null && !replay && <ReplayPicker days={days} busy={busy === 'replay'} onPlay={(day, whatIf) => void startReplay(day, whatIf)} onCancel={() => setDays(null)} />}
      {replay && <ReplayPlayer replay={replay} onChange={setReplay} onClose={() => setReplay(null)} />}

      <DayRibbon nowMinute={shownLast ? null : nowMinute} session={session} decisions={decisions} />

      {shownLast && <p className="today-which" role="status">Nothing to watch today, so this is the last session: <b>{dayLong(shownLast.day)}</b>.</p>}

      <div className="cols">
        <div className="stack">
          <DayFunnel funnel={funnel} list={list} watched={floor.watched} breakouts={floor.breakouts} playbooksOn={playbooksOn} running={!shownLast && state !== 'off' && state !== 'post'} />
          {tradesNow.length > 0 && (
            <Panel title={shownLast ? `Trades of ${dayNamed(shownLast.day)}` : isLive && !replay ? 'Today’s trades' : 'Paper trades'} note="Each one between its stop and its target, and the odds it was taken on.">
              {!replay && liveTrades.error && <ErrorNotice message={`The trades are not updating: ${liveTrades.error}`} onRetry={() => void liveTrades.refresh()} />}
              <TradesPanel trades={trades} minute={replay ? replay.minute : null} lanes={lanes} />
            </Panel>
          )}
          <WatchedStocks lanes={panelMinute === null ? [] : lanes} uptoMinute={panelMinute ?? 0} breakouts={floor.breakouts} trades={tradesNow}>
            {!lanes.length && (!lanesLive.error || shownLast) && (
              <Empty>
                {shownLast && lanesLive.error ? 'No prices were kept for that session.'
                  : floor.watched.length ? 'Reading their prices…'
                  : state === 'open' || state === 'wind_down' ? 'The stocks to watch are chosen at 9:30 AM, once the opening range is set.'
                    : 'The desk picks the day’s stocks at 9:30 AM on a trading day.'}
              </Empty>
            )}
            {!replay && !shownLast && lanesLive.error && <ErrorNotice message={`The prices are not updating: ${lanesLive.error}`} onRetry={() => void lanesLive.refresh()} />}
          </WatchedStocks>
        </div>
        <div className="stack">
          {!replay && (isLive || (liveOrders.data ?? []).length > 0) && (
            <Panel title="Live orders" note="Each live entry waits for a yes that names it, unless live autonomy is on. Its exits go with that yes." className="panel-asks">
              {liveOrders.error && <ErrorNotice message={`The live orders are not updating: ${liveOrders.error}`} onRetry={() => void liveOrders.refresh()} />}
              <LiveOrders orders={liveOrders.data ?? []} mayDecide={mayDecideLive} onChanged={() => void liveOrders.refresh()} />
            </Panel>
          )}
          <MoneyPanel today={today} />
          <Panel title="Coming up">
            {calendar.error && <ErrorNotice message={`The calendars could not be read: ${calendar.error}`} onRetry={() => void calendar.refresh()} />}
            {!next ? !calendar.error && <Empty role="status">Reading the calendars…</Empty> : next.length === 0 ? <Empty>No holiday or economic date is on the calendars.</Empty> : (
              <Pairs>{next.map((c) => <Pair key={`${c.day}${c.what}`} name={dayNamed(c.day)}>{c.what}</Pair>)}</Pairs>
            )}
          </Panel>
          <Panel title="What the agents said" note="Newest first. Repeats are folded together.">
            {!replay && live.error && <ErrorNotice message={`The decisions are not updating: ${live.error}`} onRetry={() => void live.refresh()} />}
            <AgentFeed decisions={shownLast ? [...todays, ...decisions] : decisions} today={replay ? replay.day : today} reduceMotion={reduceMotion} />
          </Panel>
        </div>
      </div>

      <EquityPanel />
    </div>
  )
}
