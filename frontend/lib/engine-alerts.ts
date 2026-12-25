// The words for an engine alert, and how the list is split: open ones, and the ones that cleared.
// Nothing here touches React, the network or the clock (`now` is passed in), so it is tested
// directly (e2e/engine-alerts-logic.spec.ts).

import type { EngineAlert, EngineAlertSource, TestAlertStatus } from './api'
import { many } from './format'
import { indiaStamp } from './time'

export const SOURCE_LABEL: Record<EngineAlertSource, string> = {
  watcher: 'the broker check',
  event: 'the desk',
  alertmanager: 'the old alert service',
}

/** `45 seconds`, `31 minutes`, `2.5 hours`, `3 days`: how long a thing lasted. */
export function formatDuration(seconds: number): string {
  const s = Math.max(0, seconds)
  if (s < 59.5) return many(Math.round(s), 'second')
  if (s < 3570) return many(Math.round(s / 60), 'minute')
  if (s < 86_400) {
    const hours = Math.round(s / 360) / 10
    return `${hours} ${hours === 1 ? 'hour' : 'hours'}`
  }
  return many(Math.round(s / 86_400), 'day')
}

const seconds = (from: string, to: string | Date) => (new Date(to).getTime() - new Date(from).getTime()) / 1000

/** What an alert says about itself under its title, in the order a person reads it. */
export function alertFacts(alert: EngineAlert, now: Date): string[] {
  const facts = [`Raised by ${SOURCE_LABEL[alert.source]}`]
  if (alert.resolved_at === null) {
    facts.push(`open for ${formatDuration(seconds(alert.opened_at, now))}`)
  } else if (alert.resolved_at === alert.opened_at) {
    facts.push('it happened once')
  } else {
    facts.push(`lasted ${formatDuration(seconds(alert.opened_at, alert.resolved_at))}`)
  }
  if (alert.notified_at !== null) facts.push('sent to the alert channels')
  else if (alert.resolved_at !== null) facts.push('cleared before it was sent')
  else facts.push('not sent to the alert channels yet')
  return facts
}

/** Open alerts, most serious first and newest first within a severity; and the cleared ones, newest first. */
export function splitAlerts(alerts: EngineAlert[]): { open: EngineAlert[]; cleared: EngineAlert[] } {
  const rank = { critical: 0, warning: 1, info: 2 } as const
  const open = alerts
    .filter((a) => a.resolved_at === null)
    .sort((a, b) => rank[a.severity] - rank[b.severity] || (a.opened_at < b.opened_at ? 1 : a.opened_at > b.opened_at ? -1 : 0))
  const cleared = alerts
    .filter((a) => a.resolved_at !== null)
    .sort((a, b) => (a.resolved_at! < b.resolved_at! ? 1 : a.resolved_at! > b.resolved_at! ? -1 : 0))
  return { open, cleared }
}

/** The top-bar chip's words: nothing when nothing is open, otherwise how many and whether any is critical. */
export function chipLabel(open: number, critical: number): { text: string; title: string } | null {
  if (open <= 0) return null
  const noun = open === 1 ? 'alert' : 'alerts'
  return {
    text: `${open} ${noun}`,
    title:
      critical > 0
        ? `${open} open engine ${noun}, ${critical} critical. Open System to read them.`
        : `${open} open engine ${noun}. Open System to read them.`,
  }
}

const CHANNEL_NAMES: Record<string, string> = { discord: 'Discord', slack: 'Slack', telegram: 'Telegram' }

function joinNames(names: string[]): string {
  if (names.length <= 1) return names.join('')
  return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`
}

/** Settings' line about who hears engine alerts. */
export function engineChannelsSummary(status: TestAlertStatus): { tone: 'ok' | 'warn'; text: string } {
  if (status.engine_channels.length === 0) {
    return {
      tone: 'warn',
      text: 'No channel takes engine alerts, so a backup that failed or a broker refusing the credentials reaches nobody. Turn on “Engine alerts” for Discord, Slack or Telegram above.',
    }
  }
  const names = joinNames(status.engine_channels.map((c) => CHANNEL_NAMES[c] ?? c))
  return { tone: 'ok', text: `Engine alerts go to ${names}.` }
}

/** When a test alert last went out. */
export function testAlertSummary(status: TestAlertStatus): string {
  return status.last_test_delivered_at
    ? `The last test alert went out on ${indiaStamp(status.last_test_delivered_at)} IST.`
    : 'No test alert has been sent yet.'
}
