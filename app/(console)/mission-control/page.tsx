'use client'

import { useState } from 'react'
import {
  Activity,
  AlertCircle,
  CalendarClock,
  Check,
  CheckCircle2,
  Clock3,
  Play,
  RotateCcw,
  TimerReset,
  X,
} from 'lucide-react'
import { AgentMemoryPanel } from '@/components/mission-control/agent-memory-panel'
import { EngineAlertsPanel } from '@/components/mission-control/engine-alerts'
import { useAuth } from '@/components/auth/auth-provider'
import {
  type ActivityEvent,
  type ActivityFeedMessage,
  type ApprovalRequestDto,
  type ScheduledJob,
  type ScheduledJobRunHistoryEntry,
  type SignoffSnapshot,
  ApiError,
  decideApproval,
  listApprovals,
  getScheduledJobHistory,
  getScheduledJobs,
  restoreScheduledJobSchedule,
  runScheduledJobNow,
  updateScheduledJobSchedule,
} from '@/lib/api'
import { useWebSocketChannel } from '@/lib/ws'
import { ApprovalsHistory, describeApproval } from '@/components/mission-control/approvals-history'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { can } from '@/lib/permissions'
import { usePolling } from '@/lib/use-polling'
import { entityLabel, isRoutineEvent } from '@/lib/activity-feed'
import { describeTrigger } from '@/lib/schedule-format'

// The activity feed reads the /ws/activity-feed channel, backed by the hash-chained audit log
// (src/observability/audit_middleware.py): never fabricated events.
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

// Scheduler names as src/main.py's lifespan registers them, in words.
const SCHEDULER_LABELS: Record<string, string> = {
  market_data: 'Market Data',
  audit: 'Audit',
  notification: 'Notifications',
  investor_reporting: 'Investor Reporting',
  backups: 'Backups',
  risk_monitor: 'Risk Monitor',
  engine_alerts: 'Engine Alerts',
  screener_minute: 'Screener',
  orchestrator: 'Orchestrator',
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

function MissionControl() {
  const { role } = useAuth()
  const isSystemAdmin = role === 'SystemAdministrator'
  // Agent memory may be written by those who could start agent work before (administrator and
  // portfolio manager); deciding a sign-off is held to administrators and risk managers.
  const canWriteMemory = can(role, 'POST /api/v1/memory/{kind}')
  const canDecide = can(role, 'POST /api/v1/approvals/{approval_id}/decide')
  const [signoff, setSignoff] = useState<SignoffSnapshot | null>(null)
  const [decisionError, setDecisionError] = useState<string | null>(null)
  const [activities, setActivities] = useState<ActivityEvent[]>([])

  const schedulePoll = usePolling(getScheduledJobs, { intervalMs: 30_000 })
  const scheduledJobs: ScheduledJob[] = schedulePoll.data?.jobs ?? []
  const heartbeatSeconds: number | null = schedulePoll.data?.heartbeat_interval_seconds ?? null

  useWebSocketChannel<ActivityFeedMessage>('/ws/activity-feed', {}, (message) => {
    if (message.type === 'backfill') {
      // The backfill arrives oldest first: keep the newest 30, newest first, like the live events.
      setActivities(message.events.slice(-30).reverse())
    } else if (message.type === 'event') {
      setActivities((prev) => [message.event, ...prev].slice(0, 30))
    }
  })
  useWebSocketChannel<SignoffSnapshot>('/ws/sign-off-queue', {}, setSignoff)
  const pendingCount = signoff?.approvals.length ?? 0

  async function handleDecideApproval(approval: ApprovalRequestDto, approve: boolean, reason?: string) {
    setDecisionError(null)
    try {
      await decideApproval(approval.id, approve, reason)
    } catch (err) {
      throw new Error(err instanceof ApiError ? err.message : 'Failed to record decision')
    }
  }

  return (
    <div className="mx-auto flex w-full max-w-[1700px] flex-col gap-5">
      {schedulePoll.error && <ErrorNotice message={`Not updating: the schedule (${schedulePoll.error}). What you see may be out of date.`} onRetry={() => void schedulePoll.refresh()} />}
      <header className="mission-hero">
        <div>
          <h1 className="text-3xl font-semibold tracking-[-.04em]">Mission Control</h1>
          <p className="mt-2 max-w-2xl text-sm text-muted-foreground">What needs a person: engine alerts, sign-offs waiting for a decision, and the scheduled jobs that keep the app running.</p>
        </div>
        <div className="flex items-center gap-2 rounded-xl border border-amber-300/20 bg-amber-300/[.06] px-3 py-2 text-xs text-amber-100"><AlertCircle className="size-4" />{pendingCount ? `${pendingCount} sign-off${pendingCount === 1 ? '' : 's'} waiting` : 'No sign-off waiting'}</div>
      </header>
      <EngineAlertsPanel />
      <SignoffQueue signoff={signoff} canDecide={canDecide} decisionError={decisionError} onDecideApproval={handleDecideApproval} />
      <div className="grid gap-4 xl:grid-cols-2">
        <LiveActivityPanel activities={activities} />
        <AutomationSchedulePanel jobs={scheduledJobs} heartbeatSeconds={heartbeatSeconds} canManage={isSystemAdmin} onChanged={() => void schedulePoll.refresh()} />
      </div>
      <AgentMemoryPanel canWrite={canWriteMemory} canDelete={isSystemAdmin} canConfigure={isSystemAdmin} />
    </div>
  )
}

function SignoffQueue({ signoff, canDecide, decisionError, onDecideApproval }: { signoff: SignoffSnapshot | null; canDecide: boolean; decisionError: string | null; onDecideApproval: (approval: ApprovalRequestDto, approve: boolean, reason?: string) => Promise<void> }) {
  const approvals = signoff?.approvals ?? []
  // The live queue carries ids only: the labelled list says what each is for, and who asked.
  const labelled = usePolling(() => listApprovals(), { intervalMs: 15_000 })
  const labels = new Map((labelled.data ?? []).map((a) => [a.id, a]))
  const [deciding, setDeciding] = useState<{ approval: ApprovalRequestDto; approve: boolean } | null>(null)
  return <section aria-labelledby="signoff-title" className="grid gap-5 xl:grid-cols-[1fr_1.25fr]">
    {decisionError && <div className="xl:col-span-2 rounded-lg border border-rose-400/30 bg-rose-400/10 p-3 text-xs text-rose-200">{decisionError}</div>}
    {!canDecide && <div className="xl:col-span-2 rounded-lg border border-amber-300/20 bg-amber-300/[.06] p-3 text-xs text-amber-100">Your role can see the sign-off queue; only an administrator or a risk manager can approve or reject.</div>}
    <div className="pulse-panel p-5"><div className="flex items-start justify-between"><div><h2 id="signoff-title" className="text-sm font-semibold">Sign-off queue</h2><p className="mt-1 text-xs text-muted-foreground">Decisions a second person makes: the orchestrator going live (Settings &gt; Operating values asks for it once the go-live gate passes).</p></div><TimerReset className="size-4 text-violet-300" /></div><div className="mt-5 flex flex-col gap-3">
      {approvals.length === 0 && <p className="text-xs text-muted-foreground">Nothing waiting. A decided request moves to the history beside this.</p>}
      {approvals.map((approval) => <div key={approval.id} className="queue-card"><div className="flex items-start justify-between"><div><h3 className="text-sm font-semibold">{describeApproval(labels.get(approval.id) ?? approval)}</h3><p className="mt-1 text-xs text-muted-foreground">asked for by {labels.get(approval.id)?.requested_by_label ?? approval.requested_by ?? 'unknown'}, {new Date(approval.created_at).toLocaleString()}</p></div><span className="status-chip status-amber">Waiting</span></div><div className="mt-4 flex flex-wrap gap-2"><button disabled={!canDecide} onClick={() => setDeciding({ approval, approve: true })} className="button-primary"><Check className="size-3" />Approve</button><button disabled={!canDecide} onClick={() => setDeciding({ approval, approve: false })} className="button-danger"><X className="size-3" />Reject</button></div></div>)}
    </div></div>
    {deciding && (
      <ConfirmDialog
        title={`${deciding.approve ? 'Approve' : 'Reject'}: ${describeApproval(labels.get(deciding.approval.id) ?? deciding.approval)}`}
        description={deciding.approve ? 'What was asked for may then go ahead. A reason helps whoever reads the history.' : 'The request is closed and nothing changes. Say why, so the person who asked knows what to fix.'}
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
  </section>
}

export default function MissionControlPage() {
  return <MissionControl />
}
