'use client'

import { useEffect, useMemo, useState } from 'react'
import { PageHeader } from '@/components/ui/page-header'
import { ErrorNotice } from '@/components/ui/error-notice'
import { LiveLanes } from '@/features/today/live-lanes'
import {
  type Lane,
  type OrchestratorDecision,
  type OrchestratorTrade,
  type TradeMode,
  getJournal,
  getLiveOrders,
  getLanes,
  getOrchestratorDecisions,
  getOrchestratorReports,
} from '@/lib/api'
import {
  PERIODS,
  type Period,
  byDay,
  calendarMonths,
  equityCurve,
  intensity,
  periodStart,
  rMultiple,
  split,
  totals,
} from '@/lib/journal'
import { EXIT_WORDS, PLAYBOOK_LABEL, clock12, inr, minutesOf, tradeAt, tradeWhat } from '@/lib/today'
import { usePolling } from '@/lib/use-polling'
import { LiveOrders } from '@/features/today/live-orders'
import { useAuth } from '@/components/shell/auth-provider'
import { can } from '@/lib/permissions'

function rupees(x: number): string {
  return `${x > 0 ? '+' : x < 0 ? '−' : ''}₹${Math.abs(x).toLocaleString('en-IN', { maximumFractionDigits: 0 })}`
}

function tone(x: number | null): string {
  return x === null || x === 0 ? '' : x > 0 ? 'up' : 'down'
}

function istToday(): string {
  return new Date(Date.now() + 5.5 * 3600_000).toISOString().slice(0, 10)
}

const INSTRUMENT_LABEL: Record<string, string> = { equity: 'Cash', future: 'Futures', option: 'Options' }

// The playbooks' trades over a period, paper or live (one pipeline, two modes): what they made, day
// by day and trade by trade, and why. Live also shows the day's live orders.
export function JournalView() {
  const { role } = useAuth()
  const mayDecideLive = can(role, 'POST /api/v1/orchestrator/live-orders/{ticket_id}/approve')
  const [mode, setMode] = useState<TradeMode>('paper')
  const [period, setPeriod] = useState<Period>('30d')
  const [pickedDay, setPickedDay] = useState<string | null>(null)
  const [open, setOpen] = useState<OrchestratorTrade | null>(null)
  const today = istToday()
  const since = periodStart(period, today)
  const journal = usePolling(() => getJournal(since, today, mode), { intervalMs: 30_000 })
  const reports = usePolling(() => getOrchestratorReports(undefined, 20, mode), { intervalMs: 120_000 })
  const liveOrders = usePolling(() => getLiveOrders(), { intervalMs: 10_000, enabled: mode === 'live' })
  // a new mode or period is asked for at once, not at the next poll
  const refreshJournal = journal.refresh
  const refreshReports = reports.refresh
  useEffect(() => {
    void refreshJournal()
    void refreshReports()
  }, [mode, since, refreshJournal, refreshReports])

  const trades = useMemo(() => journal.data ?? [], [journal.data])
  const tot = useMemo(() => totals(trades), [trades])
  const days = useMemo(() => byDay(trades), [trades])
  const curve = useMemo(() => equityCurve(trades), [trades])
  const playbooks = useMemo(() => split(trades, (t) => t.playbook), [trades])
  const instruments = useMemo(() => split(trades, (t) => t.instrument), [trades])
  const shown = pickedDay ? trades.filter((t) => t.day === pickedDay) : trades

  return (
    <div className="journal">
      <PageHeader
        title="Trades"
        actions={<>
        <div className="journal-periods journal-mode" role="group" aria-label="Paper or live">
          {(['paper', 'live'] as const).map((m) => (
            <button key={m} type="button" aria-pressed={mode === m} onClick={() => { setMode(m); setPickedDay(null); setOpen(null) }}>
              {m === 'paper' ? 'Paper' : 'Live'}
            </button>
          ))}
        </div>
        <div className="journal-periods" role="group" aria-label="Period">
          {PERIODS.map((p) => (
            <button key={p.id} type="button" aria-pressed={period === p.id} onClick={() => { setPeriod(p.id); setPickedDay(null) }}>
              {p.label}
            </button>
          ))}
        </div>
        </>}
      >
        The orchestrator&apos;s trades, paper or live: what each playbook made after costs, day by day, and why each trade was taken. Replays are never counted here.
      </PageHeader>

      {journal.error && <ErrorNotice message={`The trades are not loading: ${journal.error}`} onRetry={() => void journal.refresh()} />}

      {mode === 'live' && (
        <section aria-labelledby="live-orders-title" className="today-live-orders">
          <h2 id="live-orders-title">Today&apos;s live orders</h2>
          {liveOrders.error && <ErrorNotice message={`The live orders are not loading: ${liveOrders.error}`} onRetry={() => void liveOrders.refresh()} />}
          <LiveOrders orders={liveOrders.data ?? []} mayDecide={mayDecideLive} onChanged={() => void liveOrders.refresh()} />
        </section>
      )}

      <dl className="journal-totals" aria-label="Totals for the period">
        <div><dt>Net P&amp;L after costs</dt><dd className={tone(tot.net)}>{journal.data ? rupees(tot.net) : '—'}</dd></div>
        <div><dt>Trades closed{tot.open ? `, ${tot.open} open` : ''}</dt><dd>{tot.trades}</dd></div>
        <div><dt>Won</dt><dd>{tot.winRate === null ? '—' : `${Math.round(tot.winRate * 100)}%`}</dd></div>
        <div><dt>Average R</dt><dd className={tone(tot.avgR)}>{tot.avgR === null ? '—' : `${tot.avgR >= 0 ? '+' : ''}${tot.avgR.toFixed(2)}R`}</dd></div>
        <div><dt>A trade, on average</dt><dd className={tone(tot.expectancy)}>{tot.expectancy === null ? '—' : rupees(tot.expectancy)}</dd></div>
        <div><dt>Costs paid</dt><dd>{rupees(-tot.costs).replace('−', '')}</dd></div>
      </dl>

      <div className="journal-grid">
        <section aria-labelledby="calendar-title">
          <h2 id="calendar-title">Day by day</h2>
          <p className="today-sub">Each trading day&apos;s P&amp;L after costs. Pick a day to see its trades.</p>
          <PnlCalendar days={days} from={since} to={today} picked={pickedDay} onPick={setPickedDay} />
        </section>
        <section aria-labelledby="curve-title">
          <h2 id="curve-title">Equity curve</h2>
          <p className="today-sub">The running P&amp;L after costs, trade after trade.</p>
          <EquityCurve points={curve} />
        </section>
      </div>

      <div className="journal-grid">
        <section aria-labelledby="playbooks-title">
          <h2 id="playbooks-title">By playbook</h2>
          <SplitTable rows={playbooks} label={(k) => PLAYBOOK_LABEL[k as keyof typeof PLAYBOOK_LABEL] ?? k} />
        </section>
        <section aria-labelledby="instruments-title">
          <h2 id="instruments-title">By instrument</h2>
          <SplitTable rows={instruments} label={(k) => INSTRUMENT_LABEL[k] ?? k} />
        </section>
      </div>

      <section aria-labelledby="journal-title">
        <h2 id="journal-title">
          Journal{pickedDay ? `, ${new Date(`${pickedDay}T00:00:00`).toLocaleDateString('en-IN', { weekday: 'long', day: 'numeric', month: 'long' })}` : ''}
          {pickedDay && <button type="button" className="today-button journal-clear" onClick={() => setPickedDay(null)}>Every day</button>}
        </h2>
        {shown.length === 0 ? (
          <p className="chatter-empty">{!journal.data ? 'Loading…' : mode === 'paper' ? 'No paper trade in this period. The playbooks trade only while "Trade the playbooks on paper" is on.' : 'No live trade in this period. Live trading starts when "Trade on" is set to live.'}</p>
        ) : (
          <JournalTable trades={shown} open={open} onOpen={(t) => setOpen(open?.id === t.id ? null : t)} />
        )}
      </section>

      <section aria-labelledby="reports-title">
        <h2 id="reports-title">Reports</h2>
        <p className="today-sub">Written after each session (3:45 PM) and each Saturday morning, and sent to the channels subscribed to reports.</p>
        {reports.error && <ErrorNotice message={`The reports are not loading: ${reports.error}`} onRetry={() => void reports.refresh()} />}
        {reports.data && reports.data.length === 0 && <p className="chatter-empty">No report yet: the first comes after the next session.</p>}
        <ol className="journal-reports">
          {(reports.data ?? []).map((r) => (
            <li key={r.id}>
              <h3>{r.title}</h3>
              {r.body.split('\n').map((line, i) => <p key={i}>{line}</p>)}
            </li>
          ))}
        </ol>
      </section>
    </div>
  )
}

function PnlCalendar({ days, from, to, picked, onPick }: { days: Map<string, { net: number; trades: number }>; from: string; to: string; picked: string | null; onPick: (d: string | null) => void }) {
  const shownMonths = calendarMonths(from, to).slice(-2) // the last two months of the period
  const largest = Math.max(0, ...[...days.values()].map((d) => Math.abs(d.net)))
  return (
    <div className="pnl-calendar">
      {shownMonths.map((m) => (
        <div key={m.label} className="pnl-month">
          <h3>{m.label}</h3>
          <div className="pnl-weekdays" aria-hidden="true"><span>Mon</span><span>Tue</span><span>Wed</span><span>Thu</span><span>Fri</span></div>
          {m.weeks.map((week, i) => (
            <div key={i} className="pnl-week">
              {week.map((day, j) => {
                if (!day) return <span key={j} className="pnl-day pnl-out" />
                const d = days.get(day)
                const label = `${new Date(`${day}T00:00:00`).toLocaleDateString('en-IN', { day: 'numeric', month: 'short' })}: ${d ? `${rupees(d.net)} from ${d.trades} trade${d.trades === 1 ? '' : 's'}` : 'no trade'}`
                return (
                  <button
                    key={j}
                    type="button"
                    className={`pnl-day ${d ? (d.net >= 0 ? 'pnl-up' : 'pnl-down') : ''} ${picked === day ? 'pnl-picked' : ''}`}
                    style={d ? ({ '--pnl': intensity(d.net, largest).toFixed(2) } as React.CSSProperties) : undefined}
                    aria-label={label}
                    aria-pressed={picked === day}
                    disabled={!d}
                    onClick={() => onPick(picked === day ? null : day)}
                  >
                    <span className="pnl-date">{Number(day.slice(8))}</span>
                    {d && <span className="pnl-net">{rupees(d.net)}</span>}
                  </button>
                )
              })}
            </div>
          ))}
        </div>
      ))}
    </div>
  )
}

export function EquityCurve({ points }: { points: { at: string; symbol: string; equity: number }[] }) {
  if (points.length < 2) return <p className="chatter-empty">The curve draws once two trades have closed.</p>
  const W = 640
  const H = 220
  const pad = { l: 64, r: 12, t: 12, b: 26 }
  const values = [0, ...points.map((p) => p.equity)]
  const lo = Math.min(...values)
  const hi = Math.max(...values)
  const span = hi - lo || 1
  const x = (i: number) => pad.l + (i / points.length) * (W - pad.l - pad.r)
  const y = (v: number) => pad.t + (1 - (v - lo) / span) * (H - pad.t - pad.b)
  const path = [`M${x(0)},${y(0)}`, ...points.map((p, i) => `L${x(i + 1).toFixed(1)},${y(p.equity).toFixed(1)}`)].join(' ')
  const last = points[points.length - 1]
  return (
    <svg className="equity-curve" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Running P&L after costs over ${points.length} trades, ending at ${rupees(last.equity)}`}>
      <line className="equity-zero" x1={pad.l} x2={W - pad.r} y1={y(0)} y2={y(0)} />
      <text className="lanes-axis" x={pad.l - 8} y={y(hi) + 4} textAnchor="end">{rupees(hi)}</text>
      <text className="lanes-axis" x={pad.l - 8} y={y(0) + 4} textAnchor="end">₹0</text>
      {lo < 0 && <text className="lanes-axis" x={pad.l - 8} y={y(lo) + 4} textAnchor="end">{rupees(lo)}</text>}
      <path className={`equity-line ${last.equity >= 0 ? 'equity-up' : 'equity-down'}`} d={path} />
      <circle className={last.equity >= 0 ? 'lanes-dot-up' : 'lanes-dot-down'} cx={x(points.length)} cy={y(last.equity)} r={4} />
      <text className="lanes-axis" x={pad.l} y={H - 6}>{new Date(points[0].at).toLocaleDateString('en-IN', { day: 'numeric', month: 'short' })}</text>
      <text className="lanes-axis" x={W - pad.r} y={H - 6} textAnchor="end">{new Date(last.at).toLocaleDateString('en-IN', { day: 'numeric', month: 'short' })}</text>
    </svg>
  )
}

function SplitTable({ rows, label }: { rows: ReturnType<typeof split>; label: (k: string) => string }) {
  if (!rows.length) return <p className="chatter-empty">Nothing closed in this period.</p>
  return (
    <table className="journal-table">
      <thead><tr><th scope="col">Playbook</th><th scope="col">Trades</th><th scope="col">Won</th><th scope="col">Average R</th><th scope="col">Net</th></tr></thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.key}>
            <th scope="row">{label(r.key)}</th>
            <td>{r.trades}</td>
            <td>{r.won}</td>
            <td className={tone(r.avgR)}>{r.avgR === null ? '—' : `${r.avgR >= 0 ? '+' : ''}${r.avgR.toFixed(2)}R`}</td>
            <td className={tone(r.net)}>{rupees(r.net)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function JournalTable({ trades, open, onOpen }: { trades: OrchestratorTrade[]; open: OrchestratorTrade | null; onOpen: (t: OrchestratorTrade) => void }) {
  return (
    <ol className="journal-list">
      {trades.map((t) => {
        const r = rMultiple(t)
        const now = tradeAt(t, null)
        return (
          <li key={t.id} className={open?.id === t.id ? 'journal-open' : ''}>
            <button type="button" className="journal-row" aria-expanded={open?.id === t.id} onClick={() => onOpen(t)}>
              <span className="journal-when">{new Date(`${t.day}T00:00:00`).toLocaleDateString('en-IN', { day: 'numeric', month: 'short' })}, {clock12(t.entry_at)}</span>
              <span className="journal-sym">{t.symbol}</span>
              <span className={`trades-side ${t.side === 'buy' ? 'trades-long' : 'trades-short'}`}>{t.side === 'buy' ? 'Long' : 'Short'}</span>
              <span className="journal-what">{PLAYBOOK_LABEL[t.playbook]} · {tradeWhat(t)}</span>
              <span className="journal-out">{t.status === 'open' ? 'open' : EXIT_WORDS[t.exit_reason ?? 'session_end']}</span>
              <span className={`journal-net ${tone(now?.pnl ?? null)}`}>{now?.pnl === null || now === null ? '—' : rupees(now.pnl)}</span>
              <span className="journal-r">{r === null ? '' : `${r >= 0 ? '+' : ''}${r.toFixed(2)}R`}</span>
            </button>
            {open?.id === t.id && <TradeDetail trade={t} />}
          </li>
        )
      })}
    </ol>
  )
}

function TradeDetail({ trade }: { trade: OrchestratorTrade }) {
  const lane = usePolling(() => getLanes([trade.symbol], trade.day), { intervalMs: 600_000 })
  const decisions = usePolling(() => getOrchestratorDecisions({ day: trade.day, limit: 1000 }), { intervalMs: 600_000 })
  const trail: OrchestratorDecision[] = (decisions.data ?? [])
    .filter((d) => d.symbol === trade.symbol && minutesOf(d.at) >= minutesOf(trade.entry_at) - 1 && minutesOf(d.at) <= (trade.exit_at ? minutesOf(trade.exit_at) + 1 : 24 * 60))
    .reverse()
  const lanes: Lane[] = lane.data?.lanes ?? []
  const now = tradeAt(trade, null)
  return (
    <div className="journal-detail">
      {lane.error && <ErrorNotice message={`The chart is not available: ${lane.error}`} />}
      {lanes.length > 0 && lanes[0].bars.length > 0 ? (
        <LiveLanes lanes={lanes} uptoMinute={minutesOf('15:30')} breakouts={[]} trades={now ? [now] : []} />
      ) : (
        !lane.error && <p className="chatter-empty">{lane.data ? 'No bars kept for this day.' : 'Loading the chart…'}</p>
      )}
      <dl className="journal-facts">
        <div><dt>Entry</dt><dd>₹{inr(trade.entry_price)} at {clock12(trade.entry_at)}</dd></div>
        <div><dt>Stop · target</dt><dd>₹{inr(trade.stop)} · ₹{inr(trade.target)}</dd></div>
        <div><dt>Exit</dt><dd>{trade.exit_price === null ? 'open' : `₹${inr(trade.exit_price)} at ${clock12(trade.exit_at as string)}`}</dd></div>
        <div><dt>Costs</dt><dd>₹{inr(trade.costs)}</dd></div>
        {trade.odds.p_target !== undefined && (
          <div><dt>Odds before it</dt><dd>{Math.round((trade.odds.p_target ?? 0) * 100)}% target first, {Math.round((trade.odds.p_stop ?? 0) * 100)}% stop first (seed {trade.odds.seed})</dd></div>
        )}
        {trade.modelled && <div><dt>Prices</dt><dd>{trade.price_source}</dd></div>}
      </dl>
      {trail.length > 0 && (
        <ol className="journal-trail" aria-label="The decisions behind it">
          {trail.map((d) => (
            <li key={d.id}><span className="chatter-who"><b>{d.agent}</b> · {clock12(d.at)}</span><p>{d.reason}</p></li>
          ))}
        </ol>
      )}
    </div>
  )
}
