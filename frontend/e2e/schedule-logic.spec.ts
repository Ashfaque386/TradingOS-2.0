import { readFileSync, readdirSync } from 'node:fs'
import path from 'node:path'
import { expect, test } from '@playwright/test'
import type { ScheduledJob } from '../lib/api'
import { actionOptions, actionWords, actorWords, entityLabel, entityOptions, isRoutineEvent, newsworthy } from '../lib/activity-feed'
import { describeTrigger, jobName, nextRun, secondsBetween, splitJobs, timeOfDay } from '../lib/schedule-format'

// The schedule on the Health page and the activity feeds, after the 2026-11-21 review found the first
// showing APScheduler's raw text and the second mostly sign-ins and webhooks under two spellings.

test.describe('when a job runs, in words', () => {
  test('an interval reads as how often', () => {
    const words = (trigger: string) => describeTrigger(`interval[${trigger}]`)
    expect(['0:00:03', '0:01:00', '0:05:00', '1:00:00', '6:00:00', '1 day, 0:00:00', '0:01:30'].map(words)).toEqual([
      'Every 3 seconds', 'Every minute', 'Every 5 minutes', 'Every hour', 'Every 6 hours', 'Every day', 'Every 90 seconds',
    ])
  })

  test('a time of day reads as a person says it, with its days', () => {
    expect(describeTrigger("cron[hour='7', minute='30']")).toBe('Daily at 7:30 AM')
    expect(describeTrigger("cron[hour='22', minute='45']")).toBe('Daily at 10:45 PM')
    expect(describeTrigger("cron[hour='0', minute='5']")).toBe('Daily at 12:05 AM')
    expect(describeTrigger("cron[hour='12']")).toBe('Daily at 12:00 PM')
    expect(describeTrigger("cron[day_of_week='mon-fri', hour='8', minute='30']")).toBe('Monday to Friday at 8:30 AM')
    expect(describeTrigger("cron[day_of_week='mon', hour='7', minute='0']")).toBe('Mondays at 7:00 AM')
    expect(describeTrigger("cron[day_of_week='mon,wed', hour='9', minute='5']")).toBe('Monday and Wednesday at 9:05 AM')
  })

  test('one that runs by the minute or the second reads as how often', () => {
    expect(describeTrigger("cron[minute='*/5']")).toBe('Every 5 minutes')
    expect(describeTrigger("cron[second='5']")).toBe('Every minute')
  })

  test('anything it does not recognise is shown as sent', () => {
    for (const raw of [
      "cron[hour='*/2', minute='0']",
      "cron[day='1', hour='7', minute='0']",
      "cron[hour='7', minute='0', second='30']",
      "cron[day_of_week='weekday', hour='7', minute='0']",
      'interval[0:00:00]',
      'date[2026-11-21 10:00:00 IST]',
      'something else',
    ]) {
      expect(describeTrigger(raw)).toBe(raw)
    }
  })
})

test('what can be changed about a job: the time of one that has it, the gap of one that repeats', () => {
  expect([timeOfDay("cron[day_of_week='mon-fri', hour='8', minute='5']"), timeOfDay("cron[minute='*/5']"), timeOfDay('interval[0:05:00]')]).toEqual(['08:05', null, null])
  expect([secondsBetween('interval[0:05:00]'), secondsBetween("cron[minute='*/5']")]).toEqual([300, null])
})

test('when a job runs next, in India time', () => {
  const now = new Date('2026-12-25T06:30:00Z') // 12:00 noon, a Friday
  expect(['2026-12-25T06:30:20Z', '2026-12-25T06:42:00Z', '2026-12-25T12:30:00Z', '2026-12-25T18:35:00Z', '2026-12-28T02:00:00Z'].map((at) => nextRun(at, now))).toEqual([
    'now', 'in 12 min', 'today, 6:00 PM', 'tomorrow, 12:05 AM', 'Mon 28 Dec, 7:30 AM',
  ])
  expect(nextRun(null, now)).toBe('Not planned')
})

test('jobs with a time of day come first, soonest first; the ones around the clock are listed apart', () => {
  const job = (job_id: string, trigger: string, next_run_time: string | null = null) => ({ job_id, trigger, next_run_time }) as ScheduledJob
  const { timed, always } = splitJobs([
    job('postgres_backup', "cron[hour='18', minute='0']", '2026-12-25T12:30:00Z'),
    job('orchestrator_tick', 'interval[0:00:15]'),
    job('macro_refresh', "cron[hour='17', minute='0']", '2026-12-25T11:30:00Z'),
    job('backup_copy', "cron[minute='*/5']"),
    job('paused_one', "cron[hour='6', minute='0']"),
  ])
  expect(timed.map((j) => j.job_id)).toEqual(['macro_refresh', 'postgres_backup', 'paused_one'])
  expect(always.map((j) => jobName(j.job_id))).toEqual(['Copy the backups off this machine', 'Run the trading desk'])
  expect(jobName('some_new_job')).toBe('Some new job')
})

test('every job the backend schedules has a name in words', () => {
  const walk = (folder: string): string[] => readdirSync(folder, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? walk(path.join(folder, e.name)) : e.name.endsWith('.py') ? [path.join(folder, e.name)] : []))
  const ids = new Set(walk(path.resolve(__dirname, '../../backend/src')).flatMap((file) => [...readFileSync(file, 'utf8').matchAll(/^[A-Z_]*JOB_ID = "([a-z0-9_]+)"/gm)].map((m) => m[1])))
  ids.delete('broker_quote_recording') // two jobs, each with its time behind it
  for (const id of ['broker_quote_recording_1030', 'broker_quote_recording_1550', 'notifications_broker_reconnect_0830', 'notifications_broker_reconnect_0900']) ids.add(id)
  expect(ids.size).toBeGreaterThan(30)
  const spelled = (id: string) => id.charAt(0).toUpperCase() + id.slice(1).replaceAll('_', ' ')
  expect([...ids].filter((id) => jobName(id) === spelled(id))).toEqual([])
})

test.describe('activity feed labels', () => {
  test('the two spellings of one thing get one label', () => {
    expect(entityLabel('broker-credentials')).toBe(entityLabel('broker_credentials'))
    expect(entityLabel('notification-channels')).toBe(entityLabel('notification_channel'))
    expect(entityLabel('paper-trading')).toBe(entityLabel('paper_trading_subscription'))
    expect(entityLabel('risk-limits')).toBe(entityLabel('risk-limit'))
    expect(entityLabel('strategies')).toBe(entityLabel('strategy'))
    expect(entityLabel('webhooks')).toBe('Webhooks')
  })

  test('an unknown type is spelled out rather than dropped', () => {
    expect(entityLabel('new_thing-here')).toBe('New thing here')
    expect(entityLabel(null)).toBe('Other')
  })

  test('the filter offers one option per label, standing for every spelling', () => {
    expect(entityOptions(['strategy', 'broker_credentials', 'strategies', 'broker-credentials'])).toEqual([
      { label: 'Broker credentials', values: ['broker-credentials', 'broker_credentials'] },
      { label: 'Strategies', values: ['strategies', 'strategy'] },
    ])
  })

  test('sign-ins and webhook deliveries are routine; everything else is not', () => {
    expect(isRoutineEvent({ entity_type: 'auth', action: 'POST /api/v1/auth/login' })).toBe(true)
    expect(isRoutineEvent({ entity_type: 'webhooks', action: 'POST /api/v1/webhooks/telegram' })).toBe(true)
    expect(isRoutineEvent({ entity_type: null, action: 'POST /api/v1/auth/logout' })).toBe(true)
    expect(isRoutineEvent({ entity_type: 'kill-switch', action: 'POST /api/v1/kill-switch/{mode}/reset' })).toBe(false)
    expect(isRoutineEvent({ entity_type: 'user', action: 'auth.account_locked' })).toBe(false)
  })

  test('what was done reads in words, and one it does not know is spelled out', () => {
    expect([
      'PUT /api/v1/settings/operating-values/{key}', 'POST /api/v1/webhooks/telegram', 'operator_setting.changed',
      'PATCH /api/v1/new-things/{id}', 'nse_lists.refreshed', 'something odd (raw)',
    ].map(actionWords)).toEqual(['Changed a setting', 'Message from Telegram', 'Setting changed', 'Changed: new things', 'NSE lists refreshed', 'something odd (raw)'])
    expect(['startup', 'broker_oauth:upstox', 'orchestrator', 'pm@example.com', '0b9f6a52-6f0e-4b55-9d0b-7f3a1c2d4e5f'].map(actorWords)).toEqual(['The app, starting', 'Upstox sign-in', 'The desk', 'pm@example.com', 'Someone signed in'])
  })

  test('the news leaves out sign-ins, and the request behind an event that says it better', () => {
    const row = (id: string, action: string, at: string, entity_type = 'settings') => ({ id, actor: 'a', action, entity_type, entity_id: null, created_at: `2026-12-25T06:00:${at}Z` })
    const events = [
      row('login', 'POST /api/v1/auth/login', '00', 'auth'),
      row('event', 'operator_setting.changed', '10.1'),
      row('its-request', 'PUT /api/v1/settings/operating-values/{key}', '10.3'),
      row('other-request', 'POST /api/v1/research/studies', '40'),
    ]
    expect(newsworthy(events).map((e) => e.id)).toEqual(['event', 'other-request'])
  })

  test('two actions that read the same are told apart in the filter', () => {
    expect(actionOptions(['POST /api/v1/kill-switch/{mode}/check', 'POST /api/v1/kill-switch/{mode}/evaluate', 'POST /api/v1/admin/users'])).toEqual([
      { value: 'POST /api/v1/admin/users', label: 'Added a person' },
      { value: 'POST /api/v1/kill-switch/{mode}/check', label: 'Checked the kill switch (POST /api/v1/kill-switch/{mode}/check)' },
      { value: 'POST /api/v1/kill-switch/{mode}/evaluate', label: 'Checked the kill switch (POST /api/v1/kill-switch/{mode}/evaluate)' },
    ])
  })
})
