'use client'

import { useEffect, useMemo, useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Meter, Stat, Stats } from '@/components/ui/figures'
import { PageHeader } from '@/components/ui/page-header'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { Segments } from '@/components/ui/segments'
import { LiveOrders } from '@/features/today/live-orders'
import { type OrchestratorTrade, type TradeMode, getJournal, getLiveOrders } from '@/lib/api'
import { todayInIndia } from '@/lib/dates'
import { dayMonth, dayNamed, many, profit, results, rupees, tone } from '@/lib/format'
import { PERIODS, type Period, byDay, equityCurve, periodStart, rMultiple, split, totals } from '@/lib/journal'
import { can } from '@/lib/permissions'
import { EXIT_WORDS, PLAYBOOK_LABEL, PLAYBOOK_SHORT, clock12, tradeAt } from '@/lib/today'
import { usePolling } from '@/lib/use-polling'
import { ProfitCalendar } from './profit-calendar'
import { ProfitChart } from './profit-chart'
import { TradeDetail } from './trade-detail'

const MODES = [{ id: 'paper', label: 'Paper' }, { id: 'live', label: 'Live' }] as const
const ENDED = [{ id: 'all', label: 'All' }, { id: 'won', label: 'Won' }, { id: 'lost', label: 'Lost' }] as const
const INSTRUMENT: Record<string, string> = { equity: 'Shares', future: 'Futures', option: 'Options' }
const NO_TRADES: OrchestratorTrade[] = []

// The desk's trades over a period, on paper or live (one pipeline, two modes): what they made, day by
// day and trade by trade, and why each was taken. Replays are never counted here.
export function JournalView() {
  const { role } = useAuth()
  const [mode, setMode] = useState<TradeMode>('paper')
  const [period, setPeriod] = useState<Period>('30d')
  const [day, setDay] = useState<string | null>(null)
  const today = todayInIndia(new Date())
  const since = periodStart(period, today)
  const journal = usePolling(() => getJournal(since, today, mode), { intervalMs: 30_000 })
  const liveOrders = usePolling(() => getLiveOrders(), { intervalMs: 10_000, enabled: mode === 'live' })
  // a new mode or period is asked for at once, not at the next poll
  const refresh = journal.refresh
  useEffect(() => {
    void refresh()
  }, [mode, since, refresh])

  const trades = journal.data ?? NO_TRADES
  const sum = useMemo(() => totals(trades), [trades])
  const days = useMemo(() => byDay(trades), [trades])
  const curve = useMemo(() => equityCurve(trades), [trades])

  return (
    <div className="view">
      <PageHeader
        title="Trades"
        actions={
          <>
            <Segments label="Paper or live" value={mode} options={MODES} onChange={(m) => { setMode(m); setDay(null) }} />
            <Segments label="Period" value={period} options={PERIODS} onChange={(p) => { setPeriod(p); setDay(null) }} />
          </>
        }
      />

      {journal.error && <ErrorNotice message={`The trades are not loading: ${journal.error}`} onRetry={() => void journal.refresh()} />}

      {mode === 'live' && (
        <Panel title="Today’s live orders" className="panel-asks">
          {liveOrders.error && <ErrorNotice message={`The live orders are not loading: ${liveOrders.error}`} onRetry={() => void liveOrders.refresh()} />}
          <LiveOrders orders={liveOrders.data ?? []} mayDecide={can(role, 'POST /api/v1/orchestrator/live-orders/{ticket_id}/approve')} onChanged={() => void liveOrders.refresh()} />
        </Panel>
      )}

      <Stats label="Totals for the period">
        <Stat lead label={`Net after costs, ${mode === 'live' ? 'live' : 'paper'}`} tone={tone(sum.net)}>{journal.data ? profit(sum.net) : '—'}</Stat>
        <Stat label={sum.open ? `closed, ${sum.open} open` : sum.trades === 1 ? 'trade' : 'trades'}>{sum.trades}</Stat>
        <Stat label={sum.trades ? `won (${sum.won} of ${sum.trades})` : 'won'}>{sum.winRate === null ? '—' : `${Math.round(sum.winRate * 100)}%`}</Stat>
        <Stat label="average result" tone={tone(sum.avgR)}>{results(sum.avgR)}</Stat>
        <Stat label="a trade, on average" tone={tone(sum.expectancy)}>{profit(sum.expectancy)}</Stat>
        <Stat label="paid in costs">{rupees(sum.costs)}</Stat>
      </Stats>

      <div className="cols cols-even">
        <Panel title="Running profit" note="After costs, trade by trade."><ProfitChart points={curve} height={330} /></Panel>
        <ProfitCalendar key={since} days={days} from={since} to={today} picked={day} onPick={setDay} />
      </div>

      <div className="cols">
        <EveryTrade key={mode} trades={trades} loading={!journal.data} mode={mode} day={day} onEveryDay={() => setDay(null)} />
        <div className="stack">
          <Panel title="By playbook"><Shares rows={split(trades, (t) => t.playbook)} name={(k) => PLAYBOOK_LABEL[k as keyof typeof PLAYBOOK_LABEL] ?? k} /></Panel>
          <Panel title="By instrument"><Shares rows={split(trades, (t) => t.instrument)} name={(k) => INSTRUMENT[k] ?? k} /></Panel>
        </div>
      </div>
    </div>
  )
}

function EveryTrade({ trades, loading, mode, day, onEveryDay }: { trades: OrchestratorTrade[]; loading: boolean; mode: TradeMode; day: string | null; onEveryDay: () => void }) {
  const [ended, setEnded] = useState<(typeof ENDED)[number]['id']>('all')
  const [open, setOpen] = useState<string | null>(null)
  const shown = trades.filter((t) => (day === null || t.day === day) && (ended === 'all' || (t.net_pnl !== null && t.net_pnl > 0 === (ended === 'won'))))
  const picked = shown.find((t) => t.id === open)
  return (
    <Panel
      title={day ? `Trades of ${dayNamed(day)}` : 'Every trade'}
      note="Pick one to see its chart and why it was taken."
      actions={
        <div className="panel-actions">
          {day && <button type="button" className="btn btn-small" onClick={onEveryDay}>Every day</button>}
          {trades.length > 0 && <Segments calm label="How they ended" value={ended} options={ENDED} onChange={setEnded} />}
        </div>
      }
    >
      {picked && <TradeDetail key={picked.id} trade={picked} onClose={() => setOpen(null)} />}
      {shown.length === 0 ? (
        <Empty role="status">
          {loading ? 'Loading the trades…'
            : trades.length ? 'No trade matches.'
              : mode === 'paper' ? 'No paper trade in this period. The desk trades only while “Trade the playbooks on paper” is on.'
                : 'No live trade in this period. Live trading starts when “Trade on” is set to live.'}
        </Empty>
      ) : (
        <ScrollBox label="Trades" tall>
          <table className="data-table trade-table">
            <thead>
              <tr>
                <th scope="col">When</th>
                <th scope="col">Stock</th>
                <th scope="col" className="wide-only">Playbook</th>
                <th scope="col" className="wide-only room-only">How it ended</th>
                <th scope="col" className="num wide-only">Result</th>
                <th scope="col" className="num">Profit</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((t) => {
                const made = tradeAt(t, null)?.pnl ?? null
                const pick = () => setOpen(open === t.id ? null : t.id)
                return (
                  <tr key={t.id} className="row-pick" data-picked={open === t.id || undefined} onClick={pick}>
                    <td>{dayMonth(t.day)}, {clock12(t.entry_at)}</td>
                    <th scope="row">
                      <button type="button" aria-expanded={open === t.id} onClick={(e) => { e.stopPropagation(); pick() }}>{t.symbol}</button>{' '}
                      <span className={`tag tag-small ${t.side === 'buy' ? 'tag-up' : 'tag-down'}`}>{t.side === 'buy' ? 'Long' : 'Short'}</span>
                    </th>
                    <td className="wide-only">{PLAYBOOK_SHORT[t.playbook]}</td>
                    <td className="wide-only room-only cap">{t.status === 'open' ? 'Still open' : EXIT_WORDS[t.exit_reason ?? 'session_end']}</td>
                    <td className="num wide-only">{results(rMultiple(t))}</td>
                    <td className={`num ${tone(made)}`}><b>{profit(made)}</b></td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </ScrollBox>
      )}
    </Panel>
  )
}

/** What each part of the trades made, longest bar for the largest either way. */
function Shares({ rows, name }: { rows: ReturnType<typeof split>; name: (key: string) => string }) {
  if (!rows.length) return <Empty>Nothing closed in this period.</Empty>
  const most = Math.max(...rows.map((r) => Math.abs(r.net)), 1)
  return (
    <ul className="shares">
      {rows.map((r) => (
        <li key={r.key}>
          <div><b>{name(r.key)}</b><b className={tone(r.net)}>{profit(r.net)}</b></div>
          <Meter share={Math.abs(r.net) / most} tone={tone(r.net)} />
          <p>{r.won} of {many(r.trades, 'trade')} won{r.avgR !== null && `, ${results(r.avgR)} on average`}</p>
        </li>
      ))}
    </ul>
  )
}
