'use client'

import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Pair, Pairs } from '@/components/ui/figures'
import { Modal } from '@/components/ui/modal'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { type ScheduledJob, getScheduledJobHistory, getScheduledJobs, restoreScheduledJobSchedule, runScheduledJobNow, updateScheduledJobSchedule } from '@/lib/api'
import { messageOf } from '@/lib/errors'
import { momentShort } from '@/lib/format'
import { can } from '@/lib/permissions'
import { describeTrigger, jobName, nextRun, secondsBetween, splitJobs, timeOfDay } from '@/lib/schedule-format'
import { usePolling } from '@/lib/use-polling'
import { useQuery } from '@/lib/use-query'

/** Everything the app does by itself, in the order it comes round next; one opens with its past runs and,
 * for an administrator, a way to run it now or move it. */
export function Schedule() {
  const schedule = usePolling(getScheduledJobs, { intervalMs: 30_000 })
  const [open, setOpen] = useState<string | null>(null)
  const jobs = schedule.data?.jobs ?? []
  const { timed, always } = splitJobs(jobs)
  const now = schedule.lastUpdated ?? new Date()
  const keyOf = (job: ScheduledJob) => `${job.scheduler}-${job.job_id}`
  const shown = jobs.find((job) => keyOf(job) === open)

  return (
    <Panel title="What it does by itself" note="India time. Choose one to see its past runs.">
      {schedule.error && <ErrorNotice message={`Not updating: the schedule (${schedule.error}). What you see may be out of date.`} onRetry={() => void schedule.refresh()} />}
      {!schedule.data && !schedule.error && <Empty role="status">Loading…</Empty>}
      {timed.length > 0 && (
        <div className="table-wrap">
          <table className="data-table">
            <thead><tr><th scope="col">Job</th><th scope="col" className="wide-only">When</th><th scope="col">Next</th></tr></thead>
            <tbody>
              {timed.map((job) => (
                <tr key={keyOf(job)}>
                  <th scope="row">
                    <button type="button" className="name-btn" onClick={() => setOpen(keyOf(job))}>{jobName(job.job_id)}</button>
                    {job.overridden && <span className="tag tag-small tag-warn" data-testid={`customised-${keyOf(job)}`}>Time changed</span>}
                    <small className="cell-note narrow-only">{describeTrigger(job.trigger)}</small>
                  </th>
                  <td className="wide-only">{describeTrigger(job.trigger)}</td>
                  <td className="nowrap cap">{nextRun(job.next_run_time, now)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {schedule.data && (
        <details className="more">
          <summary>Around the clock ({always.length + 1})</summary>
          <Pairs label="Jobs that run around the clock">
            {always.map((job) => (
              <Pair key={keyOf(job)} name={<button type="button" className="name-btn" onClick={() => setOpen(keyOf(job))}>{jobName(job.job_id)}</button>}>{describeTrigger(job.trigger)}</Pair>
            ))}
            <Pair name="The agents’ self-checks">{describeTrigger(`interval[${clock(schedule.data.heartbeat_interval_seconds)}]`)}</Pair>
          </Pairs>
        </details>
      )}
      {shown && <Job key={open} job={shown} now={now} onChanged={() => schedule.refresh()} onClose={() => setOpen(null)} />}
    </Panel>
  )
}

const clock = (seconds: number) => `${Math.floor(seconds / 3600)}:${String(Math.floor(seconds / 60) % 60).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`

function Job({ job, now, onChanged, onClose }: { job: ScheduledJob; now: Date; onChanged: () => Promise<void>; onClose: () => void }) {
  const { role } = useAuth()
  const canManage = can(role, 'POST /api/v1/system/scheduled-jobs/{scheduler_name}/{job_id}/run-now')
  const history = useQuery(`job:${job.scheduler}/${job.job_id}`, () => getScheduledJobHistory(job.scheduler, job.job_id))
  const at = timeOfDay(job.trigger)
  const every = secondsBetween(job.trigger)
  const [time, setTime] = useState(at ?? '')
  const [gap, setGap] = useState(every === null ? '' : String(every))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<string | null>(null)
  const [restoring, setRestoring] = useState(false)
  const name = jobName(job.job_id)
  const own = job.default_trigger ? describeTrigger(job.default_trigger) : 'not recorded'

  async function attempt(run: () => Promise<unknown>, said: string, failed: string) {
    setBusy(true)
    setError(null)
    setDone(null)
    try {
      await run()
      await onChanged()
      setDone(said)
    } catch (err) {
      setError(messageOf(err, failed))
    } finally {
      setBusy(false)
    }
  }

  if (restoring) {
    return (
      <ConfirmDialog
        title={`Put “${name}” back to its own time?`}
        description={`The time an administrator chose is forgotten and it runs again at the app’s own: ${own}. This applies at once and after every restart.`}
        confirmLabel="Put it back"
        busyLabel="Putting it back…"
        onConfirm={async () => { await restoreScheduledJobSchedule(job.scheduler, job.job_id); await onChanged() }}
        onClose={() => setRestoring(false)}
      />
    )
  }

  return (
    <Modal title={name} description={`${describeTrigger(job.trigger)}. Next: ${nextRun(job.next_run_time, now)}.`} onClose={onClose}>
      <div className="bits">
        {job.overridden && <p className="notice-warn">An administrator chose this time, and it is kept across restarts. The app&apos;s own is {own}.</p>}
        {error && <ErrorNotice message={error} />}
        {done && <p role="status" className="saved">{done}</p>}
        {canManage && (
          <div className="fields">
            {at !== null && (
              <form className="fields" onSubmit={(event) => {
                event.preventDefault()
                const [hour, minute] = time.split(':').map(Number)
                void attempt(() => updateScheduledJobSchedule(job.scheduler, job.job_id, { hour, minute }), 'Saved. It is kept across restarts.', 'The time was not changed. Try again.')
              }}>
                <label>Time, India<input type="time" className="field-box" required value={time} onChange={(e) => setTime(e.target.value)} /></label>
                <button type="submit" className="btn" disabled={busy || !time || time === at}>Change the time</button>
              </form>
            )}
            {every !== null && (
              <form className="fields" onSubmit={(event) => {
                event.preventDefault()
                void attempt(() => updateScheduledJobSchedule(job.scheduler, job.job_id, { seconds: Number(gap) }), 'Saved. It is kept across restarts.', 'It was not changed. Try again.')
              }}>
                <label>Every, in seconds<input type="number" min={1} step={1} className="field-box" required value={gap} onChange={(e) => setGap(e.target.value)} /></label>
                <button type="submit" className="btn" disabled={busy || !gap || Number(gap) === every}>Change how often</button>
              </form>
            )}
            {job.overridden && <button type="button" className="btn" disabled={busy} onClick={() => setRestoring(true)}>Put back its own time</button>}
            <button type="button" className="btn" disabled={busy} onClick={() => void attempt(async () => { await runScheduledJobNow(job.scheduler, job.job_id); await history.refresh() }, 'Started. Its result shows below once it ends.', 'It was not started. Try again.')}>Run it now</button>
          </div>
        )}
        <section aria-label="Past runs">
          <h3>Past runs</h3>
          <p className="note">The newest 50, and every failed one from the last 14 days.</p>
          {history.error && <ErrorNotice message={`Could not load the past runs: ${history.error}`} onRetry={() => void history.refresh()} />}
          {history.data?.runs.length === 0 && <Empty>None recorded. The jobs that run around the clock keep no list.</Empty>}
          {(history.data?.runs.length ?? 0) > 0 && (
            <ScrollBox label="Past runs">
              <ul className="state-list">
                {history.data!.runs.map((run) => (
                  <li key={run.finished_at} data-light={run.status === 'succeeded' ? 'green' : 'red'}>
                    <b>{momentShort(run.finished_at)}</b>
                    <span>{run.status === 'succeeded' ? 'Done' : 'Failed'}{run.error && <small>{run.error}</small>}</span>
                  </li>
                ))}
              </ul>
            </ScrollBox>
          )}
        </section>
        <p className="note">Its name in the code is <code>{job.job_id}</code>.</p>
      </div>
      <div className="ui-modal-foot"><button type="button" className="btn" onClick={onClose}>Close</button></div>
    </Modal>
  )
}
