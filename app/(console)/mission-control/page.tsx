'use client'

import { AnimatePresence, motion } from 'framer-motion'
import { FormEvent, ReactNode, Suspense, useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'next/navigation'
import { Area, AreaChart, CartesianGrid, Tooltip, XAxis, YAxis } from 'recharts'
import { Activity, AlertCircle, ArrowRight, Ban, BarChart3, Beaker, CalendarClock, Check, CheckCircle2, ChevronRight, Clock3, Inbox, Layers3, MessageSquarePlus, Pause, Play, RefreshCw, RotateCcw, ShieldCheck, Sparkles, TimerReset, Trash2, X } from 'lucide-react'
import { AgentPipelinePanel } from '@/components/mission-control/agent-pipeline-panel'
import { AgentMemoryPanel } from '@/components/mission-control/agent-memory-panel'
import { EngineAlertsPanel } from '@/components/mission-control/engine-alerts'
import { useAuth } from '@/components/auth/auth-provider'
import { ChartContainer } from '@/components/ui/chart'
import {
  type ActivityEvent,
  type ActivityFeedMessage,
  type AgentAnalyticsSummaryRow,
  type AgentAnalyticsTrendPoint,
  type CanvasState,
  type ApprovalRequestDto,
  type OperatorGuidanceDto,
  type OrganizationEventMessage,
  type OrganizationRun,
  type ScheduledJob,
  type ScheduledJobRunHistoryEntry,
  type SignoffSnapshot,
  ApiError,
  cancelRun,
  continueRun,
  createOperatorGuidance,
  createRun,
  deactivateOperatorGuidance,
  decideApproval,
  listApprovals,
  getAgentAnalyticsSummary,
  getAgentAnalyticsTrend,
  getCanvasState,
  getScheduledJobHistory,
  getScheduledJobs,
  listOperatorGuidance,
  listRuns,
  listRunsPage,
  pauseRun,
  retryRun,
  rerunRun,
  restoreScheduledJobSchedule,
  runScheduledJobNow,
  updateScheduledJobSchedule,
} from '@/lib/api'
import { useWebSocketChannel } from '@/lib/ws'
import { ApprovalsHistory, describeApproval } from '@/components/mission-control/approvals-history'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { Pager } from '@/components/ui/pager'
import { ErrorNotice } from '@/components/ui/error-notice'
import { TabList } from '@/components/ui/tab-list'
import { can } from '@/lib/permissions'
import { useFocusTrap } from '@/lib/use-focus-trap'
import { usePolling } from '@/lib/use-polling'
import { entityLabel, isRoutineEvent } from '@/lib/activity-feed'
import { describeTrigger } from '@/lib/schedule-format'

// Same severity/relative-time/initials conventions as the Overview page's
// LIVE ACTIVITY FEED panel (app/page.tsx) -- both read the identical real
// /ws/activity-feed channel backed by the hash-chained audit log
// (src/observability/audit_middleware.py), never fabricated events. Kept
// as a local copy rather than a shared import since each page's feed is
// independently filtered and neither page depends on the other.
const CRITICAL_ACTIONS = /reject|trip|breach|fail/i
const WARNING_ACTIONS = /pause|reduce|degrade/i

function severityFor(event: ActivityEvent): 'critical' | 'warning' | 'success' | 'info' {
  if (CRITICAL_ACTIONS.test(event.action)) return 'critical'
  if (WARNING_ACTIONS.test(event.action)) return 'warning'
  if (/approve|fill|complete|pass/i.test(event.action)) return 'success'
  return 'info'
}

function initialsFor(actor: string): string {
  const cleaned = actor.replace(/[^a-zA-Z0-9 ]/g, ' ').trim()
  if (!cleaned) return '??'
  const parts = cleaned.split(/\s+/)
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase()
  return (parts[0][0] + parts[1][0]).toUpperCase()
}

function relativeTime(iso: string): string {
  const deltaMs = Date.now() - new Date(iso).getTime()
  const seconds = Math.max(0, Math.round(deltaMs / 1000))
  if (seconds < 60) return `${seconds}s ago`
  const minutes = Math.round(seconds / 60)
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.round(minutes / 60)
  return `${hours}h ago`
}

// Scheduler names as src/main.py's lifespan registers them ->
// plain-language labels for the panel (docs/phase19-audit.md Part 1.1's
// finding: 15 real jobs across 6 schedulers existed with zero UI surface).
// Runs on the board at once; the rest are a page away
const RUN_PAGE = 50

const SCHEDULER_LABELS: Record<string, string> = {
  market_data: 'Market Data',
  paper_trading: 'Paper Trading',
  live_trading: 'Live Trading',
  audit: 'Audit',
  notification: 'Notifications',
  screener: 'Screener',
  post_trade_review: 'Post-Trade Review',
  investor_reporting: 'Investor Reporting',
  backups: 'Backups',
  risk_monitor: 'Risk Monitor',
  shadow_mode: 'Shadow Mode',
  engine_alerts: 'Engine Alerts',
}

function schedulerLabel(name: string): string {
  return SCHEDULER_LABELS[name] ?? name
}

function nextRunLabel(iso: string | null): string {
  if (!iso) return 'not scheduled'
  const deltaMs = new Date(iso).getTime() - Date.now()
  if (deltaMs <= 0) return 'due now'
  const minutes = Math.round(deltaMs / 60000)
  if (minutes < 60) return `in ${minutes}m`
  const hours = Math.round(minutes / 60)
  if (hours < 48) return `in ${hours}h`
  const days = Math.round(hours / 24)
  return `in ${days}d`
}

function LiveActivityPanel({ activities }: { activities: ActivityEvent[] }) {
  // Sign-ins and webhook deliveries stay in the Audit Log; here they would crowd out the six slots.
  const recent = activities.filter((event) => !isRoutineEvent(event)).slice(0, 6)
  return (
    <section className="pulse-panel flex flex-col overflow-hidden">
      <div className="flex items-center justify-between border-b border-white/8 p-4">
        <div>
          <p className="eyebrow flex items-center gap-2"><Activity className="size-3 text-cyan-300" />LIVE ACTIVITY FEED</p>
          <p className="mt-1 text-xs text-muted-foreground">Real-time agent &amp; operator events, newest first</p>
        </div>
      </div>
      <div className="activity-list max-h-[280px] overflow-y-auto">
        {recent.length === 0 && <div className="p-4 text-xs text-muted-foreground">No activity yet. Actions taken across the organization will appear here in real time.</div>}
        {recent.map((event) => (
          <div key={event.id} className={`activity-row severity-${severityFor(event)}`}>
            <span className="activity-avatar">{initialsFor(event.actor)}</span>
            <div className="min-w-0 flex-1">
              <p className="truncate text-xs text-foreground">{event.actor} · {event.action} {entityLabel(event.entity_type)}</p>
              <p className="mt-1 font-mono text-[9px] uppercase tracking-wider text-muted-foreground">{relativeTime(event.created_at)}</p>
            </div>
            <CheckCircle2 className="size-3 shrink-0 text-emerald-300/70" />
          </div>
        ))}
      </div>
    </section>
  )
}

function ScheduledJobRow({
  job,
  canManage,
  onChanged,
}: {
  job: ScheduledJob
  canManage: boolean
  onChanged: () => void
}) {
  const key = `${job.scheduler}-${job.job_id}`
  const isInterval = job.trigger.startsWith('interval[')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [editing, setEditing] = useState(false)
  const [seconds, setSeconds] = useState('')
  const [hour, setHour] = useState('')
  const [minute, setMinute] = useState('')
  const [historyOpen, setHistoryOpen] = useState(false)
  const [history, setHistory] = useState<ScheduledJobRunHistoryEntry[] | null>(null)
  const [restoring, setRestoring] = useState(false)

  const handleRunNow = async () => {
    setBusy(true)
    setError(null)
    try {
      await runScheduledJobNow(job.scheduler, job.job_id)
      onChanged()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Failed to trigger run')
    } finally {
      setBusy(false)
    }
  }

  const handleSaveSchedule = async () => {
    setBusy(true)
    setError(null)
    try {
      if (isInterval) {
        const s = Number(seconds)
        if (!Number.isFinite(s) || s < 1) throw new Error('seconds must be a positive integer')
        await updateScheduledJobSchedule(job.scheduler, job.job_id, { seconds: s })
      } else {
        const h = Number(hour)
        const m = Number(minute)
        if (!Number.isInteger(h) || h < 0 || h > 23) throw new Error('hour must be 0-23')
        if (!Number.isInteger(m) || m < 0 || m > 59) throw new Error('minute must be 0-59')
        await updateScheduledJobSchedule(job.scheduler, job.job_id, { hour: h, minute: m })
      }
      setEditing(false)
      onChanged()
    } catch (err) {
      setError(err instanceof ApiError || err instanceof Error ? err.message : 'Failed to reschedule')
    } finally {
      setBusy(false)
    }
  }

  const toggleHistory = async () => {
    if (historyOpen) {
      setHistoryOpen(false)
      return
    }
    setHistoryOpen(true)
    if (history === null) {
      try {
        const data = await getScheduledJobHistory(job.scheduler, job.job_id)
        setHistory(data.runs)
      } catch {
        setHistory([])
      }
    }
  }

  return (
    <div key={key} className="rounded-lg px-2 py-2 text-xs hover:bg-white/[.03]">
      <div className="flex items-center justify-between gap-2">
        <div className="min-w-0">
          <p className="truncate text-foreground">{schedulerLabel(job.scheduler)} <span className="text-muted-foreground">· {job.job_id}</span></p>
          <p className="mt-0.5 truncate text-[10px] text-muted-foreground" title={job.trigger}>{describeTrigger(job.trigger)}</p>
          {job.overridden && (
            <p className="mt-0.5 text-[10px] text-amber-200" data-testid={`customised-${key}`}>
              Chosen by an administrator and kept across restarts. The code&apos;s own schedule is <span title={job.default_trigger ?? undefined}>{job.default_trigger ? describeTrigger(job.default_trigger) : 'unknown'}</span>.
            </p>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <span className="font-mono text-[10px] text-cyan-200">{nextRunLabel(job.next_run_time)}</span>
          <button type="button" onClick={toggleHistory} title="Run history" className="rounded p-1 text-muted-foreground hover:bg-white/10 hover:text-foreground">
            <Clock3 className="size-3" />
          </button>
          {canManage && (
            <>
              <button type="button" onClick={handleRunNow} disabled={busy} title="Run now" className="rounded p-1 text-muted-foreground hover:bg-white/10 hover:text-foreground disabled:opacity-40">
                <Play className="size-3" />
              </button>
              <button type="button" onClick={() => setEditing((v) => !v)} title="Edit schedule" aria-label={`Edit schedule of ${job.job_id}`} className="rounded p-1 text-muted-foreground hover:bg-white/10 hover:text-foreground">
                <TimerReset className="size-3" />
              </button>
              {job.overridden && (
                <button type="button" onClick={() => setRestoring(true)} title="Restore the code's schedule" aria-label={`Restore the default schedule of ${job.job_id}`} className="rounded p-1 text-amber-200 hover:bg-white/10">
                  <RotateCcw className="size-3" />
                </button>
              )}
            </>
          )}
        </div>
      </div>
      {error && <p className="mt-1 text-[10px] text-rose-300">{error}</p>}
      {restoring && (
        <ConfirmDialog
          title={`Restore the default schedule of ${job.job_id}?`}
          description={`The schedule an administrator chose is forgotten and the job goes back to the one the code gave it: ${job.default_trigger ? describeTrigger(job.default_trigger) : 'its own'}. This applies at once and after every restart.`}
          confirmLabel="Restore default"
          busyLabel="Restoring…"
          onConfirm={async () => { await restoreScheduledJobSchedule(job.scheduler, job.job_id); onChanged() }}
          onClose={() => setRestoring(false)}
        />
      )}
      {editing && (
        <div className="mt-2 flex flex-wrap items-center gap-2 rounded-md border border-white/8 bg-black/20 p-2">
          {isInterval ? (
            <label className="flex items-center gap-1 text-[10px] text-muted-foreground">
              seconds
              <input value={seconds} onChange={(e) => setSeconds(e.target.value)} placeholder="e.g. 60" className="w-20 rounded border border-white/10 bg-black/30 px-1.5 py-0.5 text-foreground outline-none" />
            </label>
          ) : (
            <>
              <label className="flex items-center gap-1 text-[10px] text-muted-foreground">
                hour (IST)
                <input value={hour} onChange={(e) => setHour(e.target.value)} placeholder="0-23" className="w-14 rounded border border-white/10 bg-black/30 px-1.5 py-0.5 text-foreground outline-none" />
              </label>
              <label className="flex items-center gap-1 text-[10px] text-muted-foreground">
                minute
                <input value={minute} onChange={(e) => setMinute(e.target.value)} placeholder="0-59" className="w-14 rounded border border-white/10 bg-black/30 px-1.5 py-0.5 text-foreground outline-none" />
              </label>
            </>
          )}
          <button type="button" onClick={handleSaveSchedule} disabled={busy} className="button-primary px-2 py-1 text-[10px]">Save</button>
          <span className="text-[10px] text-muted-foreground">Kept across restarts.</span>
          <button type="button" onClick={() => setEditing(false)} className="button-secondary px-2 py-1 text-[10px]">Cancel</button>
        </div>
      )}
      {historyOpen && (
        <div className="mt-2 rounded-md border border-white/8 bg-black/20 p-2">
          {history === null && <p className="text-[10px] text-muted-foreground">Loading…</p>}
          {history !== null && history.length === 0 && <p className="text-[10px] text-muted-foreground">No recorded firings yet.</p>}
          {history !== null && history.length > 0 && (
            <ul className="flex flex-col gap-1">
              {history.map((run, i) => (
                <li key={i} className="flex items-center justify-between gap-2 font-mono text-[9px]">
                  <span className={run.status === 'succeeded' ? 'text-emerald-300' : 'text-rose-300'}>
                    {run.status === 'succeeded' ? '✓' : '✗'} {relativeTime(run.finished_at)}
                  </span>
                  {run.error && <span className="truncate text-rose-300/80">{run.error}</span>}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  )
}

function AutomationSchedulePanel({
  jobs,
  heartbeatSeconds,
  canManage,
  onChanged,
}: {
  jobs: ScheduledJob[]
  heartbeatSeconds: number | null
  canManage: boolean
  onChanged: () => void
}) {
  const sorted = [...jobs].sort((a, b) => {
    if (!a.next_run_time) return 1
    if (!b.next_run_time) return -1
    return new Date(a.next_run_time).getTime() - new Date(b.next_run_time).getTime()
  })
  return (
    <section className="pulse-panel flex flex-col overflow-hidden">
      <div className="flex items-center justify-between border-b border-white/8 p-4">
        <div>
          <p className="eyebrow flex items-center gap-2"><CalendarClock className="size-3 text-cyan-300" />AUTOMATION SCHEDULE</p>
          <p className="mt-1 text-xs text-muted-foreground">Every real scheduled job, read live off the running scheduler</p>
        </div>
      </div>
      <div className="max-h-[340px] overflow-y-auto p-2">
        {sorted.length === 0 && <p className="p-2 text-xs text-muted-foreground">No scheduled jobs reported yet.</p>}
        {sorted.map((job) => (
          <ScheduledJobRow key={`${job.scheduler}-${job.job_id}`} job={job} canManage={canManage} onChanged={onChanged} />
        ))}
        {heartbeatSeconds !== null && (
          <div className="flex items-center justify-between gap-2 rounded-lg px-2 py-2 text-xs hover:bg-white/[.03]">
            <div className="min-w-0">
              <p className="truncate text-foreground">Heartbeat <span className="text-muted-foreground">· fixed interval, not an APScheduler job</span></p>
            </div>
            <span className="shrink-0 font-mono text-[10px] text-cyan-200">every {heartbeatSeconds}s</span>
          </div>
        )}
      </div>
    </section>
  )
}

function CanvasCard({
  eyebrow,
  icon: Icon,
  timestamp,
  children,
}: {
  eyebrow: string
  icon: typeof Activity
  timestamp: string | null
  children: ReactNode
}) {
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-white/8 bg-black/20 p-3">
      <div className="flex items-center justify-between">
        <p className="flex items-center gap-1.5 font-mono text-[9px] uppercase tracking-wider text-cyan-200">
          <Icon className="size-3" />
          {eyebrow}
        </p>
        {timestamp && (
          <span className="font-mono text-[9px] text-muted-foreground">
            {relativeTime(timestamp)}
          </span>
        )}
      </div>
      {children}
    </div>
  )
}

function LiveCanvasPanel({ state }: { state: CanvasState | null }) {
  return (
    <section className="pulse-panel flex flex-col overflow-hidden">
      <div className="border-b border-white/8 p-4">
        <p className="eyebrow flex items-center gap-2">
          <Layers3 className="size-3 text-cyan-300" />
          LIVE CANVAS
        </p>
        <p className="mt-1 text-xs text-muted-foreground">
          The newest real strategy code, backtest result, and organizational event -- across every
          strategy/run, not a per-item polling loop
        </p>
      </div>
      <div className="flex max-h-[340px] flex-col gap-3 overflow-y-auto p-3">
        <CanvasCard
          eyebrow="Latest strategy code"
          icon={Beaker}
          timestamp={state?.latest_strategy_code?.created_at ?? null}
        >
          {state?.latest_strategy_code ? (
            <>
              <p className="truncate text-xs text-foreground">
                {state.latest_strategy_code.strategy_name}{' '}
                <span className="text-muted-foreground">
                  · v{state.latest_strategy_code.version_number}
                </span>
              </p>
              <pre className="mt-1 max-h-24 overflow-y-auto whitespace-pre-wrap break-words rounded bg-black/30 p-2 font-mono text-[10px] leading-relaxed text-cyan-100/80">
                {state.latest_strategy_code.code.slice(0, 600)}
              </pre>
            </>
          ) : (
            <p className="text-xs text-muted-foreground">No strategy code generated yet.</p>
          )}
        </CanvasCard>

        <CanvasCard
          eyebrow="Latest backtest result"
          icon={BarChart3}
          timestamp={state?.latest_backtest_result?.created_at ?? null}
        >
          {state?.latest_backtest_result ? (
            <>
              <p className="truncate text-xs text-foreground">
                {state.latest_backtest_result.strategy_name}{' '}
                <span className="text-muted-foreground">
                  · {state.latest_backtest_result.symbol}
                </span>
              </p>
              <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 font-mono text-[10px] text-muted-foreground">
                {state.latest_backtest_result.metrics &&
                  Object.entries(state.latest_backtest_result.metrics)
                    .slice(0, 4)
                    .map(([k, v]) => (
                      <span key={k}>
                        {k}: <span className="text-cyan-100/90">{Number(v).toFixed(2)}</span>
                      </span>
                    ))}
              </div>
            </>
          ) : (
            <p className="text-xs text-muted-foreground">No completed backtest yet.</p>
          )}
        </CanvasCard>

        <CanvasCard
          eyebrow="Latest organizational event"
          icon={Activity}
          timestamp={state?.latest_agent_log?.created_at ?? null}
        >
          {state?.latest_agent_log ? (
            <p className="truncate text-xs text-foreground">
              {state.latest_agent_log.actor} · {state.latest_agent_log.action}{' '}
              {state.latest_agent_log.entity_type && (
                <span className="text-muted-foreground">
                  ({state.latest_agent_log.entity_type})
                </span>
              )}
            </p>
          ) : (
            <p className="text-xs text-muted-foreground">No events recorded yet.</p>
          )}
        </CanvasCard>
      </div>
    </section>
  )
}

function AgentAnalyticsPanel({
  trend,
  summary,
}: {
  trend: AgentAnalyticsTrendPoint[]
  summary: AgentAnalyticsSummaryRow[]
}) {
  const active = summary
    .filter((r) => r.tasks_total > 0)
    .sort((a, b) => b.tasks_total - a.tasks_total)
    .slice(0, 6)

  return (
    <section className="pulse-panel flex flex-col overflow-hidden">
      <div className="border-b border-white/8 p-4">
        <p className="eyebrow flex items-center gap-2">
          <BarChart3 className="size-3 text-cyan-300" />
          AGENT RUN ANALYTICS
        </p>
        <p className="mt-1 text-xs text-muted-foreground">
          Real task outcomes, last 14 days, joined by capability (Task has no agent_id column)
        </p>
      </div>
      <div className="p-3">
        {trend.every((p) => p.tasks_succeeded === 0 && p.tasks_failed === 0) ? (
          <p className="p-2 text-xs text-muted-foreground">
            No task outcomes recorded in this window yet.
          </p>
        ) : (
          <ChartContainer
            config={{
              tasks_succeeded: { label: 'Succeeded', color: 'var(--chart-1)' },
              tasks_failed: { label: 'Failed', color: 'var(--chart-2)' },
            }}
            className="h-[160px] w-full px-1"
          >
            <AreaChart data={trend} margin={{ left: 0, right: 8, top: 8, bottom: 0 }}>
              <CartesianGrid stroke="rgba(148,163,184,.1)" vertical={false} />
              <XAxis
                dataKey="date"
                tick={{ fill: 'var(--subtle-foreground)', fontSize: 9 }}
                axisLine={false}
                tickLine={false}
              />
              <YAxis
                tick={{ fill: 'var(--subtle-foreground)', fontSize: 9 }}
                axisLine={false}
                tickLine={false}
                allowDecimals={false}
              />
              <Tooltip />
              <Area
                type="monotone"
                dataKey="tasks_succeeded"
                stroke="var(--color-tasks_succeeded)"
                fill="var(--color-tasks_succeeded)"
                fillOpacity={0.18}
              />
              <Area
                type="monotone"
                dataKey="tasks_failed"
                stroke="var(--color-tasks_failed)"
                fill="var(--color-tasks_failed)"
                fillOpacity={0.18}
              />
            </AreaChart>
          </ChartContainer>
        )}
        <div className="mt-2 flex flex-col gap-1">
          {active.length === 0 && (
            <p className="p-2 text-xs text-muted-foreground">
              No agent has claimed a real task yet.
            </p>
          )}
          {active.map((row) => (
            <div
              key={row.agent_id}
              className="flex items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-xs hover:bg-white/[.03]"
            >
              <span className="truncate text-foreground">{row.display_name}</span>
              <span className="shrink-0 font-mono text-[10px] text-muted-foreground">
                {row.tasks_total} tasks ·{' '}
                {row.success_rate !== null ? `${Math.round(row.success_rate * 100)}%` : '—'}
              </span>
            </div>
          ))}
        </div>
      </div>
    </section>
  )
}

function OperatorGuidancePanel({
  guidance,
  canSubmit,
  message,
  setMessage,
  submitting,
  error,
  onSubmit,
  onDeactivate,
}: {
  guidance: OperatorGuidanceDto[]
  canSubmit: boolean
  message: string
  setMessage: (v: string) => void
  submitting: boolean
  error: string | null
  onSubmit: (event: FormEvent<HTMLFormElement>) => void
  onDeactivate: (id: string) => void
}) {
  const active = guidance.filter((g) => g.is_active)
  return (
    <section className="pulse-panel flex flex-col overflow-hidden">
      <div className="border-b border-white/8 p-4">
        <p className="eyebrow flex items-center gap-2"><MessageSquarePlus className="size-3 text-cyan-300" />OPERATOR GUIDANCE</p>
        <p className="mt-1 text-xs text-muted-foreground">Notes the CEO Agent folds into its next planning cycle objective</p>
      </div>
      {canSubmit && (
        <form onSubmit={onSubmit} className="flex flex-wrap items-center gap-2 border-b border-white/8 p-3">
          <input
            value={message}
            onChange={(e) => setMessage(e.target.value)}
            placeholder="e.g. Favor low-volatility instruments this week..."
            className="min-w-0 flex-1 rounded-lg border border-white/10 bg-white/[.02] px-3 py-2 text-xs text-foreground outline-none placeholder:text-muted-foreground"
          />
          <button type="submit" disabled={submitting || !message.trim()} className="button-primary">
            {submitting ? <RefreshCw className="size-3 animate-spin" /> : <ArrowRight className="size-3" />}Add
          </button>
        </form>
      )}
      {error && <div className="border-b border-rose-400/30 bg-rose-400/10 p-2 text-xs text-rose-200">{error}</div>}
      <div className="max-h-[220px] overflow-y-auto p-2">
        {active.length === 0 && <p className="p-2 text-xs text-muted-foreground">No active guidance. The next planning cycle uses the operator&apos;s objective as-is.</p>}
        {active.map((g) => (
          <div key={g.id} className="flex items-start justify-between gap-2 rounded-lg px-2 py-2 text-xs hover:bg-white/[.03]">
            <div className="min-w-0 flex-1">
              <p className="text-foreground">{g.message}</p>
              <p className="mt-1 font-mono text-[9px] text-muted-foreground">{g.created_by} · {relativeTime(g.created_at)}</p>
            </div>
            {canSubmit && (
              <button onClick={() => onDeactivate(g.id)} aria-label="Deactivate guidance note" className="icon-button shrink-0">
                <Trash2 className="size-3" />
              </button>
            )}
          </div>
        ))}
      </div>
    </section>
  )
}

type Column = 'Inbox' | 'Planning' | 'In Progress' | 'Backtesting / Review' | 'Sign-off' | 'Live / Done'
const columns: Column[] = ['Inbox', 'Planning', 'In Progress', 'Backtesting / Review', 'Sign-off', 'Live / Done']

// RunStatus (pending/planning/running/paused/cannot_plan/completed/failed/cancelled)
// doesn't map 1:1 onto this board's 6 columns -- "Backtesting / Review" has
// no corresponding run status (real backtesting is its own subsystem, see
// the Backtests page) and is intentionally always empty here; a paused run
// is a human decision point, the closest real fit for "Sign-off".
function columnForRun(run: OrganizationRun): Column {
  switch (run.status) {
    case 'pending':
      return 'Inbox'
    case 'planning':
      return 'Planning'
    case 'running':
      return 'In Progress'
    case 'paused':
      return 'Sign-off'
    default:
      return 'Live / Done' // cannot_plan, completed, failed, cancelled -- all terminal
  }
}

function runProgress(run: OrganizationRun): number {
  if (run.tasks.length === 0) return run.status === 'completed' ? 100 : 0
  const succeeded = run.tasks.filter((t) => t.status === 'succeeded').length
  return Math.round((succeeded / run.tasks.length) * 100)
}

function runElapsed(run: OrganizationRun): string {
  const start = run.started_at ? new Date(run.started_at) : new Date(run.created_at)
  const end = run.completed_at ? new Date(run.completed_at) : new Date()
  const totalSeconds = Math.max(0, Math.round((end.getTime() - start.getTime()) / 1000))
  const minutes = Math.floor(totalSeconds / 60)
  const seconds = totalSeconds % 60
  return `${minutes.toString().padStart(2, '0')}m ${seconds.toString().padStart(2, '0')}s`
}

function agentInitials(run: OrganizationRun): string[] {
  const capabilities = Array.from(new Set(run.tasks.map((t) => t.capability)))
  return capabilities.slice(0, 4).map((c) => c.slice(0, 2).toUpperCase())
}

function accentFor(run: OrganizationRun): string {
  // Palette tokens, so the colours read in light mode too (scripts/build-light-palette.mjs).
  if (run.status === 'failed' || run.status === 'cannot_plan') return 'var(--ink-red)'
  if (run.status === 'completed') return 'var(--ink-green)'
  if (run.status === 'paused') return 'var(--ink-amber)'
  if (run.status === 'cancelled') return 'var(--ink-slate)'
  return 'var(--ink-cyan)'
}

// Text label for the same run states accentFor() colors -- several terminal
// statuses (completed / failed / cannot_plan / cancelled) land in the same "Live / Done"
// kanban column, so the card needs a status word, not just an accent color,
// to stay legible for colorblind users / forced-grayscale displays (WCAG 1.4.1).
function runStatusLabel(run: OrganizationRun): string {
  switch (run.status) {
    case 'pending': return 'Pending'
    case 'planning': return 'Planning'
    case 'running': return 'Running'
    case 'paused': return 'Paused'
    case 'cannot_plan': return 'Cannot plan'
    case 'completed': return 'Completed'
    case 'failed': return 'Failed'
    case 'cancelled': return 'Cancelled'
    default: return run.status
  }
}

type RunAction = 'pause' | 'continue' | 'retry' | 'rerun' | 'cancel'

function TaskDrawer({ run, onClose, onAction, canAct, actionError }: { run: OrganizationRun; onClose: () => void; onAction: (action: RunAction) => void; canAct: boolean; actionError: string | null }) {
  const drawerRef = useRef<HTMLElement>(null)
  useFocusTrap(drawerRef, onClose)
  const [confirmingCancel, setConfirmingCancel] = useState(false)
  const canCancel = ['pending', 'planning', 'running', 'paused'].includes(run.status)
  return <AnimatePresence><motion.aside ref={drawerRef} role="dialog" aria-modal="true" aria-label={`Run inspector: ${run.objective}`} tabIndex={-1} initial={{ x: 440 }} animate={{ x: 0 }} exit={{ x: 440 }} className="fixed right-0 top-0 z-[60] flex outline-none h-full w-full max-w-[440px] flex-col border-l border-cyan-300/15 bg-[#080b1b]/95 p-6 shadow-2xl shadow-cyan-950/30 backdrop-blur-2xl"><div className="flex items-start justify-between"><div><p className="eyebrow">RUN INSPECTOR</p><h2 className="mt-2 text-xl font-semibold">{run.objective}</h2><p className="mt-1 font-mono text-xs text-cyan-200">RUN-{run.id.slice(0, 8).toUpperCase()} · {runElapsed(run)} · {run.status}</p></div><button onClick={onClose} aria-label="Close task inspector" className="icon-button"><X className="size-4" /></button></div>
    {run.error && <div className="mt-4 rounded-lg border border-rose-400/30 bg-rose-400/10 p-3 text-xs text-rose-200">{run.error}</div>}
    <div className="mt-6"><p className="eyebrow">TASK GRAPH ({run.tasks.length})</p><div className="mt-3 flex flex-col gap-3">{run.tasks.length === 0 && <p className="text-xs text-muted-foreground">No tasks planned yet.</p>}{run.tasks.map((task) => <div key={task.id} className="flex gap-3 text-xs"><span className={`mt-1 size-1.5 shrink-0 rounded-full ${task.status === 'succeeded' ? 'bg-emerald-300' : task.status === 'failed' ? 'bg-rose-400' : task.status === 'running' ? 'bg-cyan-300' : task.status === 'cancelled' ? 'bg-slate-500' : 'bg-white/30'}`} /><span className="text-muted-foreground">{task.name} <small className="ml-2 font-mono text-[9px] text-cyan-200/60">{task.status}</small>{task.last_error && <span className="mt-1 block text-rose-300">{task.last_error}</span>}</span></div>)}</div></div>
    {canAct && <div className="mt-6 flex flex-wrap gap-2">
      {run.status === 'running' && <button onClick={() => onAction('pause')} className="button-secondary"><Pause className="size-3" />Pause</button>}
      {run.status === 'paused' && <button onClick={() => onAction('continue')} className="button-primary"><Play className="size-3" />Continue</button>}
      {run.status === 'failed' && run.failure_class === 'transient' && <button onClick={() => onAction('retry')} className="button-secondary"><RotateCcw className="size-3" />Retry</button>}
      {(run.status === 'completed' || run.status === 'failed' || run.status === 'cancelled') && <button onClick={() => onAction('rerun')} className="button-secondary"><RefreshCw className="size-3" />Rerun</button>}
      {canCancel && !confirmingCancel && <button onClick={() => setConfirmingCancel(true)} aria-label="Cancel run" className="button-secondary"><Ban className="size-3" />Cancel run</button>}
    </div>}
    {canAct && confirmingCancel && <div role="alertdialog" aria-label="Confirm cancelling this run" className="mt-3 rounded-lg border border-rose-400/30 bg-rose-400/10 p-3 text-xs text-rose-100"><p>Cancel this run? Its unfinished tasks are cancelled and it cannot be resumed -- use Rerun to start over. A task that is already executing cannot be interrupted: it finishes, but its result is discarded.</p><div className="mt-3 flex gap-2"><button onClick={() => { setConfirmingCancel(false); onAction('cancel') }} className="button-primary"><Ban className="size-3" />Yes, cancel run</button><button onClick={() => setConfirmingCancel(false)} className="button-secondary">Keep it</button></div></div>}
    {actionError && <p role="alert" className="mt-3 text-xs text-rose-300">{actionError}</p>}
  </motion.aside></AnimatePresence>
}

function MissionControl() {
  const { role } = useAuth()
  const readOnly = role === 'ReadOnlyAuditor'
  const isSystemAdmin = role === 'SystemAdministrator'
  const canCreateRun = can(role, 'POST /api/v1/orchestration/runs')
  // Strategy-promotion approvals (POST /approvals/{id}/decide) are
  // SystemAdministrator/RiskManager-only server-side -- narrower than
  // "not ReadOnlyAuditor". A PortfolioManager must see this disabled,
  // not a button that 403s silently. (Live order intents no longer go
  // through a sign-off step at all -- Phase 18, Non-Negotiable Rule #1 --
  // see the Strategies page's per-strategy autonomy switch instead.)
  const canDecide = can(role, 'POST /api/v1/approvals/{approval_id}/decide')
  // The command palette links to /mission-control?view=queue.
  const searchParams = useSearchParams()
  const [view, setView] = useState<'kanban' | 'queue'>(() => (searchParams.get('view') === 'queue' ? 'queue' : 'kanban'))
  const [runPage, setRunPage] = useState(1)
  const [runTotal, setRunTotal] = useState(0)
  const [runs, setRuns] = useState<OrganizationRun[]>([])
  const [selected, setSelected] = useState<OrganizationRun | null>(null)
  const [runActionError, setRunActionError] = useState<string | null>(null)
  const [signoff, setSignoff] = useState<SignoffSnapshot | null>(null)
  const [objective, setObjective] = useState('')
  const [creating, setCreating] = useState(false)
  const [createError, setCreateError] = useState<string | null>(null)
  const [decisionError, setDecisionError] = useState<string | null>(null)
  const canGuide = !readOnly

  const [activities, setActivities] = useState<ActivityEvent[]>([])
  const [guidanceMessage, setGuidanceMessage] = useState('')
  const [guidanceSubmitting, setGuidanceSubmitting] = useState(false)
  const [guidanceError, setGuidanceError] = useState<string | null>(null)

  // Each panel polls on its own rhythm; one that cannot be read says so (below) instead of freezing quietly.
  const schedulePoll = usePolling(getScheduledJobs, { intervalMs: 30_000 })
  const canvasPoll = usePolling(getCanvasState, { intervalMs: 15_000 })
  const analyticsPoll = usePolling(
    async () => {
      const [trend, summary] = await Promise.all([getAgentAnalyticsTrend(), getAgentAnalyticsSummary()])
      return { trend, summary }
    },
    { intervalMs: 60_000 },
  )
  const guidancePoll = usePolling(listOperatorGuidance, { intervalMs: 60_000 })
  const scheduledJobs: ScheduledJob[] = schedulePoll.data?.jobs ?? []
  const heartbeatSeconds: number | null = schedulePoll.data?.heartbeat_interval_seconds ?? null
  const canvasState: CanvasState | null = canvasPoll.data
  const analyticsTrend: AgentAnalyticsTrendPoint[] = analyticsPoll.data?.trend ?? []
  const analyticsSummary: AgentAnalyticsSummaryRow[] = analyticsPoll.data?.summary ?? []
  const guidance: OperatorGuidanceDto[] = guidancePoll.data ?? []
  const refreshGuidance = guidancePoll.refresh

  useWebSocketChannel<ActivityFeedMessage>('/ws/activity-feed', {}, (message) => {
    if (message.type === 'backfill') {
      // The backfill arrives oldest first: keep the newest 30, newest first, like the live events.
      setActivities(message.events.slice(-30).reverse())
    } else if (message.type === 'event') {
      setActivities((prev) => [message.event, ...prev].slice(0, 30))
    }
  })

  async function handleGuidanceSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!guidanceMessage.trim()) return
    setGuidanceSubmitting(true)
    setGuidanceError(null)
    try {
      await createOperatorGuidance(guidanceMessage.trim())
      setGuidanceMessage('')
      await refreshGuidance()
    } catch (err) {
      setGuidanceError(err instanceof ApiError ? err.message : 'Failed to add guidance')
    } finally {
      setGuidanceSubmitting(false)
    }
  }

  async function handleGuidanceDeactivate(id: string) {
    setGuidanceError(null)
    try {
      await deactivateOperatorGuidance(id)
      await refreshGuidance()
    } catch (err) {
      setGuidanceError(err instanceof ApiError ? err.message : 'Failed to deactivate guidance')
    }
  }

  const runsPoll = usePolling(
    async () => {
      // Every run still open (waiting for a person, planning, running), however old: work that needs
      // someone must not drop off the board behind newer runs that have finished. The history, the
      // finished runs, is a page of the newest first, and the older ones are on the pages after it.
      const [open, history] = await Promise.all([
        listRuns({ active: true, limit: 200 }),
        listRunsPage({ limit: RUN_PAGE, offset: (runPage - 1) * RUN_PAGE }),
      ])
      const openIds = new Set(open.map((r) => r.id))
      const board = [...open, ...history.items.filter((r) => !openIds.has(r.id))]
      setRuns(board)
      setRunTotal(history.total)
      // An open run that is on neither stays open as it was rather than closing under the reader.
      setSelected((prev) => (prev ? (board.find((r) => r.id === prev.id) ?? prev) : null))
    },
    { intervalMs: 8_000 },
  )
  const refreshRuns = runsPoll.refresh
  const firstRunPage = useRef(true)
  useEffect(() => {
    if (firstRunPage.current) {
      firstRunPage.current = false
      return
    }
    void runsPoll.refresh()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runPage])

  const feedProblems = [
    runsPoll.error && `the runs (${runsPoll.error})`,
    schedulePoll.error && `the schedule (${schedulePoll.error})`,
    canvasPoll.error && `the pipeline canvas (${canvasPoll.error})`,
    analyticsPoll.error && `the agent analytics (${analyticsPoll.error})`,
    guidancePoll.error && `the operator guidance (${guidancePoll.error})`,
  ].filter((problem): problem is string => Boolean(problem))

  useWebSocketChannel<OrganizationEventMessage>('/ws/organization-events', {}, () => {
    refreshRuns()
  })

  useWebSocketChannel<SignoffSnapshot>('/ws/sign-off-queue', {}, setSignoff)

  // signoff.intents is always [] since Phase 18 -- no LiveOrderIntent is
  // ever pending_approval anymore, see SignoffSnapshot's own type comment.
  const pendingCount = signoff?.approvals.length ?? 0

  async function handleCreateRun(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!objective.trim()) return
    setCreating(true)
    setCreateError(null)
    try {
      await createRun(objective.trim())
      setObjective('')
      await refreshRuns()
    } catch (err) {
      setCreateError(err instanceof ApiError ? err.message : 'Failed to create run')
    } finally {
      setCreating(false)
    }
  }

  async function handleRunAction(run: OrganizationRun, action: RunAction) {
    const fn = { pause: pauseRun, continue: continueRun, retry: retryRun, rerun: rerunRun, cancel: cancelRun }[action]
    setRunActionError(null)
    try {
      await fn(run.id)
    } catch (err) {
      // e.g. cancel -> 409 when the run finished a moment ago; say so, then
      // refresh below so the drawer shows the run's real state.
      setRunActionError(err instanceof ApiError ? err.message : `Could not ${action} the run`)
    }
    await refreshRuns()
  }

  async function handleDecideApproval(approval: ApprovalRequestDto, approve: boolean, reason?: string) {
    setDecisionError(null)
    try {
      await decideApproval(approval.id, approve, reason)
    } catch (err) {
      throw new Error(err instanceof ApiError ? err.message : 'Failed to record decision')
    }
  }

  return <><div className="mx-auto flex w-full max-w-[1700px] flex-col gap-5">{feedProblems.length > 0 && <ErrorNotice message={`Not updating: ${feedProblems.join('; ')}. What you see may be out of date.`} onRetry={() => void Promise.all([runsPoll.refresh(), schedulePoll.refresh(), canvasPoll.refresh(), analyticsPoll.refresh(), guidancePoll.refresh()])} />}<header className="mission-hero"><div><p className="eyebrow flex items-center gap-2"><Sparkles className="size-3 text-cyan-300" />CONTROL PLANE // MISSION CONTROL</p><h1 className="mt-2 text-3xl font-semibold tracking-[-.04em]">Operator command center</h1><p className="mt-2 max-w-2xl text-sm text-muted-foreground">Coordinate the agent organization and review strategy promotions -- live order intents now execute autonomously per strategy, see the Strategies page.</p></div><div className="flex items-center gap-2 rounded-xl border border-amber-300/20 bg-amber-300/[.06] px-3 py-2 text-xs text-amber-100"><AlertCircle className="size-4" />{pendingCount ? `${pendingCount} item${pendingCount === 1 ? '' : 's'} pending sign-off` : 'No approvals waiting'}</div></header><EngineAlertsPanel />
    {canCreateRun && <form onSubmit={handleCreateRun} className="flex flex-wrap items-center gap-2 rounded-xl border border-white/10 bg-white/[.02] p-3"><Inbox className="size-4 shrink-0 text-cyan-300" /><input value={objective} onChange={(e) => setObjective(e.target.value)} placeholder="Give the organization a new objective..." className="min-w-0 flex-1 bg-transparent text-sm text-foreground outline-none placeholder:text-muted-foreground" /><button type="submit" disabled={creating || !objective.trim()} className="button-primary">{creating ? <RefreshCw className="size-3 animate-spin" /> : <ArrowRight className="size-3" />}Dispatch</button>{createError && <span className="text-xs text-rose-300">{createError}</span>}</form>}
    <AgentPipelinePanel canRun={canCreateRun} />
    <AgentMemoryPanel canWrite={canCreateRun} canDelete={isSystemAdmin} canConfigure={isSystemAdmin} />
    <div className="grid gap-4 xl:grid-cols-3">
      <LiveActivityPanel activities={activities} />
      <AutomationSchedulePanel jobs={scheduledJobs} heartbeatSeconds={heartbeatSeconds} canManage={isSystemAdmin} onChanged={() => void schedulePoll.refresh()} />
      <OperatorGuidancePanel
        guidance={guidance}
        canSubmit={canGuide}
        message={guidanceMessage}
        setMessage={setGuidanceMessage}
        submitting={guidanceSubmitting}
        error={guidanceError}
        onSubmit={handleGuidanceSubmit}
        onDeactivate={handleGuidanceDeactivate}
      />
    </div>
    <div className="grid gap-4 xl:grid-cols-2">
      <LiveCanvasPanel state={canvasState} />
      <AgentAnalyticsPanel trend={analyticsTrend} summary={analyticsSummary} />
    </div>
    <div className="flex items-center justify-between border-b border-white/10"><TabList label="Mission Control views" className="flex gap-1"><button role="tab" aria-selected={view === 'kanban'} tabIndex={view === 'kanban' ? 0 : -1} className={`mission-tab ${view === 'kanban' ? 'mission-tab-active' : ''}`} onClick={() => setView('kanban')}><Layers3 className="size-4" />Kanban board</button><button role="tab" aria-selected={view === 'queue'} tabIndex={view === 'queue' ? 0 : -1} className={`mission-tab ${view === 'queue' ? 'mission-tab-active' : ''}`} onClick={() => setView('queue')}><ShieldCheck className="size-4" />Sign-off queue <span className="badge-count">{pendingCount}</span></button></TabList><span className="hidden font-mono text-[10px] uppercase tracking-widest text-muted-foreground md:block">approvals and run control</span></div>
    {view === 'kanban' ? <div className="flex gap-3 overflow-x-auto pb-3">{columns.map((column) => { const columnRuns = runs.filter((run) => columnForRun(run) === column); return <section key={column} className="kanban-column"><div className="mb-3 flex items-center justify-between"><div className="flex items-center gap-2"><span className="size-2 rounded-full bg-cyan-300 shadow-[0_0_12px_currentColor]" /><h2 className="text-xs font-semibold uppercase tracking-wider">{column}</h2></div><span className="font-mono text-[10px] text-muted-foreground">{columnRuns.length.toString().padStart(2, '0')}</span></div><div className="flex min-h-40 flex-col gap-3">{columnRuns.map((run) => <motion.article layoutId={run.id} onClick={() => setSelected(run)} onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); setSelected(run) } }} role="button" tabIndex={0} aria-label={`Open run: ${run.objective}`} key={run.id} className="task-card"><div className="flex items-start gap-2"><h3 className="flex-1 text-xs font-medium leading-relaxed">{run.objective}</h3><ChevronRight className="size-3 text-muted-foreground" /></div><div className="mt-4 flex items-center justify-between"><div className="avatar-stack">{agentInitials(run).map((agent, i) => <span key={`${run.id}-${agent}-${i}`}>{agent}</span>)}</div><span className="font-mono text-[10px] text-muted-foreground"><Clock3 className="mr-1 inline size-3" />{runElapsed(run)}</span></div><div className="mt-3 flex items-center gap-2"><span className="font-mono text-[9px] uppercase tracking-wide shrink-0" style={{ color: accentFor(run) }}>{runStatusLabel(run)}</span><div className="progress-track flex-1"><span style={{ width: `${runProgress(run)}%`, background: accentFor(run) }} /></div><span className="font-mono text-[9px]" style={{ color: accentFor(run) }}>{runProgress(run)}%</span></div></motion.article>)}</div></section> })}</div> : <SignoffQueue signoff={signoff} canDecide={canDecide} decisionError={decisionError} onDecideApproval={handleDecideApproval} />}
    {view === 'kanban' && runTotal > RUN_PAGE && <Pager total={runTotal} page={runPage} size={RUN_PAGE} noun="runs" onPage={setRunPage} note="Open runs are always on the board; the pages are the history." />}
  </div>{selected && <TaskDrawer key={selected.id} run={selected} onClose={() => { setSelected(null); setRunActionError(null) }} onAction={(action) => handleRunAction(selected, action)} canAct={!readOnly} actionError={runActionError} />}</>
}

function SignoffQueue({ signoff, canDecide, decisionError, onDecideApproval }: { signoff: SignoffSnapshot | null; canDecide: boolean; decisionError: string | null; onDecideApproval: (approval: ApprovalRequestDto, approve: boolean, reason?: string) => Promise<void> }) {
  const approvals = signoff?.approvals ?? []
  // The live queue carries ids only: the labelled list says which strategy, and who asked.
  const labelled = usePolling(() => listApprovals(), { intervalMs: 15_000 })
  const labels = new Map((labelled.data ?? []).map((a) => [a.id, a]))
  const [deciding, setDeciding] = useState<{ approval: ApprovalRequestDto; approve: boolean } | null>(null)
  return <div className="grid gap-5 xl:grid-cols-[1fr_1.25fr]">
    {decisionError && <div className="xl:col-span-2 rounded-lg border border-rose-400/30 bg-rose-400/10 p-3 text-xs text-rose-200">{decisionError}</div>}
    {!canDecide && <div className="xl:col-span-2 rounded-lg border border-amber-300/20 bg-amber-300/[.06] p-3 text-xs text-amber-100">Your role can view the sign-off queue but only SystemAdministrator/RiskManager can approve or reject.</div>}
    <section className="pulse-panel p-5"><div className="flex items-start justify-between"><div><p className="eyebrow">STRATEGY PROMOTIONS</p><p className="mt-1 text-xs text-muted-foreground">Human review before a strategy advances (promotion, live-eligibility).</p></div><TimerReset className="size-4 text-violet-300" /></div><div className="mt-5 flex flex-col gap-3">
      {approvals.length === 0 && <p className="text-xs text-muted-foreground">Nothing pending. Approved and rejected requests drop off this list.</p>}
      {approvals.map((approval) => <div key={approval.id} className="queue-card"><div className="flex items-start justify-between"><div><h3 className="text-sm font-semibold">{describeApproval(labels.get(approval.id) ?? approval)}</h3><p className="mt-1 text-xs text-muted-foreground">requested by {labels.get(approval.id)?.requested_by_label ?? approval.requested_by ?? 'unknown'} · {new Date(approval.created_at).toLocaleString()}</p></div><span className="status-chip status-amber">REVIEW</span></div><div className="mt-4 flex flex-wrap gap-2"><button disabled={!canDecide} onClick={() => setDeciding({ approval, approve: true })} className="button-primary"><Check className="size-3" />Approve</button><button disabled={!canDecide} onClick={() => setDeciding({ approval, approve: false })} className="button-danger"><X className="size-3" />Reject</button></div></div>)}
    </div></section>
    <section className="pulse-panel p-5"><div className="flex items-start justify-between"><div><p className="eyebrow">LIVE ORDER INTENTS</p><p className="mt-1 text-xs text-muted-foreground">Phase 18: no per-order sign-off exists anymore. Once a strategy&apos;s autonomy switch is on (Strategies page), every real signal submits straight to the broker -- only the Kill Switch, Compliance Checker, Correlation Constraint, and that subscription&apos;s own standing rate/notional caps can stop it.</p></div><Play className="size-4 text-cyan-300" /></div><div className="mt-5 flex flex-col gap-2 text-xs text-muted-foreground"><span>See the Strategies page to enroll a subscription and flip its autonomy switch.</span><span>See Orders &amp; Trades for the full, real-time history of every autonomously-resolved intent.</span></div></section>
    {deciding && (
      <ConfirmDialog
        title={`${deciding.approve ? 'Approve' : 'Reject'}: ${describeApproval(labels.get(deciding.approval.id) ?? deciding.approval)}`}
        description={deciding.approve ? 'The strategy may then move to the next stage. A reason helps whoever reads the history.' : 'The request is closed and the strategy stays where it is. Say why, so the person who asked knows what to fix.'}
        confirmLabel={deciding.approve ? 'Approve' : 'Reject'}
        tone={deciding.approve ? 'default' : 'danger'}
        reason={{ label: 'Reason (optional)', minLength: 0 }}
        onConfirm={async (reason) => {
          await onDecideApproval(deciding.approval, deciding.approve, reason || undefined)
          await labelled.refresh()
        }}
        onClose={() => setDeciding(null)}
      />
    )}
    <ApprovalsHistory approvals={labelled.data} error={labelled.error} onRetry={() => void labelled.refresh()} />
  </div>
}

// The view is read from the address (useSearchParams), which needs a Suspense boundary for the build.
export default function MissionControlPage() {
  return (
    <Suspense fallback={<main className="mx-auto w-full max-w-[1800px] p-8 text-sm text-muted-foreground">Loading Mission Control…</main>}>
      <MissionControl />
    </Suspense>
  )
}
