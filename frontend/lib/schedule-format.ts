import type { ScheduledJob } from './api'
import { clockOf, dayNamed } from './format'

/**
 * The scheduled jobs as a person reads them: what each does, when, and when next.
 *
 * The backend sends APScheduler's own text for a trigger (`interval[0:00:03]`,
 * `cron[day_of_week='mon-fri', hour='8', minute='30']`). Every scheduler in the backend runs on India
 * time. Anything this does not recognise is shown exactly as sent: a wrong guess would be worse.
 */

const DAYS: Record<string, string> = { mon: 'Monday', tue: 'Tuesday', wed: 'Wednesday', thu: 'Thursday', fri: 'Friday', sat: 'Saturday', sun: 'Sunday' }

function everySeconds(total: number): string | null {
  if (total <= 0) return null
  for (const [size, one] of [[86_400, 'day'], [3600, 'hour'], [60, 'minute'], [1, 'second']] as const) {
    if (total % size === 0) return total === size ? `Every ${one}` : `Every ${total / size} ${one}s`
  }
  return null
}

function intervalSeconds(body: string): number | null {
  // "0:00:03", "1:00:00", "1 day, 0:00:00"
  const match = /^(?:(\d+) days?, )?(\d+):(\d{2}):(\d{2})$/.exec(body.trim())
  if (!match) return null
  const [, days, hours, minutes, seconds] = match
  return Number(days ?? 0) * 86_400 + Number(hours) * 3600 + Number(minutes) * 60 + Number(seconds)
}

/** The seconds between two runs of a job that repeats; null for one that runs by the clock. */
export function secondsBetween(trigger: string): number | null {
  const match = parsed(trigger)
  return match?.[1] === 'interval' ? intervalSeconds(match[2]) : null
}

function describeDays(spec: string): string | null {
  if (spec in DAYS) return `${DAYS[spec]}s`
  const range = /^([a-z]{3})-([a-z]{3})$/.exec(spec)
  if (range && range[1] in DAYS && range[2] in DAYS) return `${DAYS[range[1]]} to ${DAYS[range[2]]}`
  const list = spec.split(',')
  if (list.length > 1 && list.every((day) => day in DAYS)) return `${list.slice(0, -1).map((day) => DAYS[day]).join(', ')} and ${DAYS[list[list.length - 1]]}`
  return null
}

function cronFields(body: string): Record<string, string> | null {
  const pairs = [...body.matchAll(/(\w+)='([^']*)'/g)]
  // Every character must belong to a pair or the ", " between them: otherwise it is a shape this
  // does not know, and the raw text is safer.
  if (pairs.map((p) => p[0]).join(', ') !== body.trim()) return null
  return Object.fromEntries(pairs.map(([, key, value]) => [key, value]))
}

const NUMBER = /^\d{1,2}$/

function describeCron(body: string): string | null {
  const fields = cronFields(body)
  if (!fields) return null
  const { hour, minute, day_of_week: dayOfWeek, second, ...rest } = fields
  if (Object.keys(rest).length > 0) return null
  if (hour === undefined && dayOfWeek === undefined) {
    // Around the clock: `minute='*/5'`, or `second='5'` (once in every minute).
    const step = second === undefined ? /^\*\/(\d{1,2})$/.exec(minute ?? '') : null
    if (step) return everySeconds(Number(step[1]) * 60)
    return minute === undefined && NUMBER.test(second ?? '') ? 'Every minute' : null
  }
  if (second !== undefined && second !== '0') return null
  // An hour with no minute runs on the hour: APScheduler gives the finer fields their lowest value.
  if (!NUMBER.test(hour ?? '') || !NUMBER.test(minute ?? '0')) return null
  const time = clockWords(Number(hour), Number(minute ?? '0'))
  if (dayOfWeek === undefined || dayOfWeek === '*') return `Daily at ${time}`
  const days = describeDays(dayOfWeek)
  return days ? `${days} at ${time}` : null
}

const clockWords = (hour: number, minute: number) => `${hour % 12 === 0 ? 12 : hour % 12}:${String(minute).padStart(2, '0')} ${hour < 12 ? 'AM' : 'PM'}`

const parsed = (trigger: string) => /^(interval|cron)\[(.*)\]$/.exec(trigger.trim())

export function describeTrigger(trigger: string): string {
  const match = parsed(trigger)
  if (!match) return trigger
  return (match[1] === 'interval' ? everySeconds(intervalSeconds(match[2]) ?? 0) : describeCron(match[2])) ?? trigger
}

/** The time of day a job runs at, as a time box holds it (`08:20`); null for one that runs around the clock. */
export function timeOfDay(trigger: string): string | null {
  const match = parsed(trigger)
  const fields = match?.[1] === 'cron' ? cronFields(match[2]) : null
  if (!fields || !NUMBER.test(fields.hour ?? '') || !NUMBER.test(fields.minute ?? '0')) return null
  return `${fields.hour.padStart(2, '0')}:${(fields.minute ?? '0').padStart(2, '0')}`
}

const JOBS: Record<string, string> = {
  audit_archival_sweep: 'Copy the audit log to its archive',
  audit_divergence_check: 'Check the audit log against its archive',
  backup_copy: 'Copy the backups off this machine',
  broker_quote_recording_1030: 'Record broker quotes, morning',
  broker_quote_recording_1550: 'Record broker quotes, after the close',
  encryption_key_custody_check: 'Check the encryption key is kept elsewhere too',
  engine_alert_watch: 'Watch the brokers for trouble',
  fo_prices: 'Keep the day’s F&O prices',
  fo_prices_morning: 'Fetch any F&O prices that were missed',
  fo_universe_refresh: 'Refresh the F&O stock list',
  fundamentals_refresh: 'Fetch company results',
  investor_report_weekly_run: 'Write the investor report',
  macro_refresh: 'Fetch released economic figures',
  market_data_backup: 'Back up the price history',
  market_data_catalog_refresh: 'Refresh the price history’s index',
  market_data_corporate_actions: 'Fetch splits, bonuses and dividends',
  market_data_history_gap_repair: 'Fill gaps in the price history',
  market_data_history_gap_repair_retry: 'Fill the gaps that were left',
  market_data_incremental_daily: 'Keep the day’s prices',
  market_data_instrument_master: 'Refresh the list of instruments',
  market_data_intraday_ingestion: 'Keep the minute prices',
  minute_history: 'Fetch years of prices for testing rules',
  nse_calendar_refresh: 'Check NSE, RBI and MOSPI for new dates',
  notifications_broker_reconnect_0830: 'Remind about the broker sign-in, 8:30',
  notifications_broker_reconnect_0900: 'Remind about the broker sign-in, 9:00',
  notifications_daily_summary: 'Send the day’s summary',
  nse_holiday_reminder: 'Check next year’s holidays are in',
  nse_lists_refresh: 'Fetch NSE’s daily lists',
  orchestrator_daily_report: 'Write the day’s report',
  orchestrator_news: 'Read NSE’s announcements',
  orchestrator_research: 'Start the evening study when it is time',
  orchestrator_rule_tests: 'Test new trading rules on years of prices',
  orchestrator_tick: 'Run the trading desk',
  orchestrator_weekly_report: 'Write the week’s report',
  postgres_backup: 'Back up the database',
  risk_monitor_end_of_day: 'Measure the day’s closing equity',
  risk_monitor_equity_reading: 'Measure equity against the drawdown limit',
  screener_minute_board: 'Work out the minute boards',
  screener_minute_close: 'Keep the session’s minute bars',
  screener_minute_sweep: 'Sweep live prices for the boards',
  screener_snapshot_prune: 'Clear old board snapshots',
  wal_archive_check: 'Check the running backup',
}

/** What a job does; one added since this was written is its own name in words. */
export function jobName(id: string): string {
  const words = id.replaceAll('_', ' ')
  return JOBS[id] ?? words.charAt(0).toUpperCase() + words.slice(1)
}

/** `in 12 min`, `today, 6:00 PM`, `tomorrow, 7:45 AM` or `Mon 28 Dec, 7:30 AM`, in India time. */
export function nextRun(iso: string | null, now: Date): string {
  const at = iso ? new Date(iso) : null
  if (!at || Number.isNaN(at.getTime())) return 'Not planned'
  const seconds = (at.getTime() - now.getTime()) / 1000
  if (seconds < 60) return 'now'
  if (seconds < 3600) return `in ${Math.round(seconds / 60)} min`
  const day = (moment: Date) => Math.floor((moment.getTime() + 5.5 * 3_600_000) / 86_400_000)
  const ahead = day(at) - day(now)
  const named = ahead === 0 ? 'today' : ahead === 1 ? 'tomorrow' : dayNamed(new Date(at.getTime() + 5.5 * 3_600_000).toISOString())
  return `${named}, ${clockOf(at)}`
}

/** The jobs with a time of day, soonest first; and the ones that run around the clock, by name. */
export function splitJobs(jobs: ScheduledJob[]): { timed: ScheduledJob[]; always: ScheduledJob[] } {
  const next = (job: ScheduledJob) => (job.next_run_time ? new Date(job.next_run_time).getTime() : Infinity)
  return {
    timed: jobs.filter((j) => timeOfDay(j.trigger) !== null).sort((a, b) => next(a) - next(b)),
    always: jobs.filter((j) => timeOfDay(j.trigger) === null).sort((a, b) => jobName(a.job_id).localeCompare(jobName(b.job_id))),
  }
}
