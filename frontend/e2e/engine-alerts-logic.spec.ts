import { expect, test } from '@playwright/test'
import {
  alertFacts,
  chipLabel,
  engineChannelsSummary,
  formatDuration,
  splitAlerts,
  testAlertSummary,
} from '../lib/engine-alerts'
import type { EngineAlert, TestAlertStatus } from '../lib/api'

// The wording of the engine-alert panel, the top-bar count and Settings' engine alert line.
// No browser, no backend: each case states the answer worked out by hand.

function alert(overrides: Partial<EngineAlert> = {}): EngineAlert {
  return {
    id: 'a1', key: 'k', source: 'watcher', kind: 'halted', severity: 'warning', title: 'T is not trading', detail: 'why',
    subscription_id: null, opened_at: '2026-11-02T04:00:00Z', last_seen_at: '2026-11-02T04:00:00Z', resolved_at: null, notified_at: null,
    ...overrides,
  }
}

test.describe('how long it lasted', () => {
  test('seconds, minutes, hours, days', () => {
    expect(formatDuration(0)).toBe('0 seconds')
    expect(formatDuration(44.6)).toBe('45 seconds')
    expect(formatDuration(59.4)).toBe('59 seconds')
    expect(formatDuration(60)).toBe('1 minute')
    expect(formatDuration(1860)).toBe('31 minutes')
    expect(formatDuration(3599)).toBe('1 hour')
    expect(formatDuration(3600)).toBe('1 hour')
    expect(formatDuration(9000)).toBe('2.5 hours')
    expect(formatDuration(86_400)).toBe('1 day')
    expect(formatDuration(3 * 86_400)).toBe('3 days')
  })

  test('a clock that is a little behind never shows a negative time', () => {
    expect(formatDuration(-5)).toBe('0 seconds')
  })
})

test.describe('what an alert says about itself', () => {
  const now = new Date('2026-11-02T04:31:00Z')

  test('an open one says who raised it, how long, and that the channels have not been told', () => {
    expect(alertFacts(alert(), now)).toEqual(['Raised by the broker check', 'open for 31 minutes', 'not sent to the alert channels yet'])
  })

  test('an open one that was announced says so', () => {
    expect(alertFacts(alert({ source: 'alertmanager', notified_at: '2026-11-02T04:02:00Z' }), now)).toEqual([
      'Raised by the old alert service',
      'open for 31 minutes',
      'sent to the alert channels',
    ])
  })

  test('a cleared one says how long it lasted', () => {
    expect(alertFacts(alert({ resolved_at: '2026-11-02T04:12:00Z', notified_at: '2026-11-02T04:02:00Z' }), now)).toEqual([
      'Raised by the broker check',
      'lasted 12 minutes',
      'sent to the alert channels',
    ])
  })

  test('one that cleared before it was announced says that', () => {
    expect(alertFacts(alert({ resolved_at: '2026-11-02T04:01:00Z' }), now)).toEqual([
      'Raised by the broker check',
      'lasted 1 minute',
      'cleared before it was sent',
    ])
  })

  test('something that happened at a moment (a stop-loss exit) has no duration', () => {
    const stop = alert({ source: 'event', resolved_at: '2026-11-02T04:00:00Z', notified_at: '2026-11-02T04:00:00Z' })
    expect(alertFacts(stop, now)).toEqual(['Raised by the desk', 'it happened once', 'sent to the alert channels'])
  })
})

test.describe('open and cleared', () => {
  test('open ones come most serious first, newest first within a severity; cleared ones newest first', () => {
    const list = [
      alert({ id: 'w-old', severity: 'warning', opened_at: '2026-11-02T04:00:00Z' }),
      alert({ id: 'c-old', severity: 'critical', opened_at: '2026-11-02T03:00:00Z' }),
      alert({ id: 'w-new', severity: 'warning', opened_at: '2026-11-02T05:00:00Z' }),
      alert({ id: 'done-1', resolved_at: '2026-11-02T06:00:00Z' }),
      alert({ id: 'done-2', resolved_at: '2026-11-02T07:00:00Z' }),
    ]
    const { open, cleared } = splitAlerts(list)
    expect(open.map((a) => a.id)).toEqual(['c-old', 'w-new', 'w-old'])
    expect(cleared.map((a) => a.id)).toEqual(['done-2', 'done-1'])
  })

  test('nothing in, nothing out', () => {
    expect(splitAlerts([])).toEqual({ open: [], cleared: [] })
  })
})

test.describe('the count in the top bar', () => {
  test('nothing open shows nothing', () => {
    expect(chipLabel(0, 0)).toBeNull()
  })

  test('one warning', () => {
    expect(chipLabel(1, 0)).toEqual({ text: '1 alert', title: '1 open engine alert. Open System to read them.' })
  })

  test('several, some critical', () => {
    expect(chipLabel(3, 2)).toEqual({ text: '3 alerts', title: '3 open engine alerts, 2 critical. Open System to read them.' })
  })
})

test.describe('the engine alert line in Settings', () => {
  const status = (overrides: Partial<TestAlertStatus> = {}): TestAlertStatus => ({
    engine_channels: [], last_test_delivered_at: null, ...overrides,
  })

  test('no channel taking engine alerts is a warning that says how to fix it', () => {
    const line = engineChannelsSummary(status())
    expect(line.tone).toBe('warn')
    expect(line.text).toBe('Nobody is told. Set up a channel below and tick “Something in the app needs you”.')
  })

  test('the channels that take them are named', () => {
    expect(engineChannelsSummary(status({ engine_channels: ['discord'] }))).toEqual({
      tone: 'ok',
      text: 'It tells Discord.',
    })
    expect(engineChannelsSummary(status({ engine_channels: ['discord', 'slack', 'telegram'] })).text).toBe(
      'It tells Discord, Slack and Telegram.',
    )
  })

  test('a test that went out says when, in India time', () => {
    expect(testAlertSummary(status())).toBe('No test alert has been sent yet.')
    expect(testAlertSummary(status({ last_test_delivered_at: '2026-12-04T06:00:00Z' }))).toBe(
      'The last test alert went out on 4 Dec 2026, 11:30 AM.',
    )
  })
})
