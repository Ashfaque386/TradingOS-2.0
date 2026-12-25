/**
 * How the console names an audit row's entity, and which rows are routine.
 *
 * The audit trail has two vocabularies for the same things: rows the audit middleware writes for
 * every mutating request take the URL segment (`broker-credentials`, `paper-trading`), and rows the
 * domain code writes itself take its own name (`broker_credentials`, `paper_trading_subscription`).
 * Both are permanent (the log is append-only), so they are joined here, for display, under one label.
 * The Audit log page shows the stored value in its table; its filter offers these labels and asks for
 * every spelling behind one.
 *
 * Routine rows are sign-ins and inbound webhook deliveries (Telegram, Discord...): real, kept in
 * the Audit log, but on 2026-11-21 they were most of what the activity feed showed.
 */

/** The fields of an audit row these helpers read. The columns are nullable in the database. */
export interface FeedRow {
  actor: string
  action: string
  entity_type: string | null
  entity_id: string | null
}

const ENTITY_LABELS: Record<string, string> = {
  'broker-credentials': 'Broker credentials',
  broker_credentials: 'Broker credentials',
  'notification-channels': 'Notification channels',
  notification_channel: 'Notification channels',
  'paper-trading': 'Paper trading',
  paper_trading_subscription: 'Paper trading',
  'live-trading': 'Live trading',
  live_trading_subscription: 'Live trading',
  live_order_intent: 'Live trading',
  trade: 'Live trading',
  'risk-limits': 'Risk limits',
  'risk-limit': 'Risk limits',
  risk: 'Risk limits',
  strategies: 'Strategies',
  strategy: 'Strategies',
  'kill-switch': 'Kill switch',
  gateway: 'Agent setup',
  agent_config_version: 'Agent setup',
  agents: 'Agents',
  prompt_version: 'Agents',
  settings: 'Settings',
  operator_setting: 'Settings',
  llm_provider_credentials: 'AI models',
  fo_universe: 'F&O stocks',
  nse_holiday: 'NSE calendar',
  nse_special_session: 'NSE calendar',
  macro_event: 'Economic calendar',
  backup: 'Backups',
  system: 'System',
  scheduled_job: 'Scheduled jobs',
  jwt_signing_key: 'Signing key',
  auth: 'Sign-ins',
  admin: 'Users',
  user: 'Users',
  audit: 'Audit',
  audit_log: 'Audit',
  webhooks: 'Webhooks',
  'operator-guidance': 'Operator guidance',
  operator_guidance: 'Operator guidance',
  'shadow-mode': 'Shadow mode',
  broker_adapter: 'Shadow mode',
  'engine-alerts': 'Engine alerts',
  'investor-reports': 'Investor reports',
  orchestration: 'Runs',
  'market-data': 'Market data',
}

/** The console's name for an entity type, whichever spelling the row was written with. */
export function entityLabel(entityType: string | null | undefined): string {
  if (!entityType) return 'Other'
  const known = ENTITY_LABELS[entityType]
  if (known) return known
  const words = entityType.replace(/[-_]+/g, ' ').trim()
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : 'Other'
}

/** One option per label, standing for every stored spelling behind it (sorted by label). */
export function entityOptions(entityTypes: string[]): { label: string; values: string[] }[] {
  const byLabel = new Map<string, string[]>()
  for (const type of entityTypes) {
    const label = entityLabel(type)
    byLabel.set(label, [...(byLabel.get(label) ?? []), type])
  }
  return [...byLabel.entries()]
    .map(([label, values]) => ({ label, values: [...values].sort() }))
    .sort((a, b) => a.label.localeCompare(b.label))
}

const ROUTINE_ENTITIES = new Set(['auth', 'webhooks'])

/** A sign-in, sign-out, registration or inbound webhook delivery. */
export function isRoutineEvent(event: Pick<FeedRow, 'entity_type' | 'action'>): boolean {
  if (event.entity_type && ROUTINE_ENTITIES.has(event.entity_type)) return true
  return /^POST \/api\/v1\/(auth\/(login|logout|register)|webhooks\/)/.test(event.action)
}

// What was asked of the server, by its method and address as the log stores them.
const REQUESTS: Record<string, string> = {
  'DELETE /broker-credentials/{broker}': 'Disconnected a broker',
  'DELETE /chat/sessions/{session_id}': 'Deleted a chat',
  'DELETE /gateway/config/versions/{version_id}': 'Deleted an earlier configuration',
  'DELETE /settings/llm-providers/{provider}': 'Removed an AI model’s key',
  'DELETE /settings/macro-events/{event_id}': 'Took out an economic date',
  'DELETE /settings/nse-holidays/{day}': 'Took out an NSE holiday',
  'DELETE /settings/nse-special-sessions/{day}/{opens}': 'Took out a special session',
  'DELETE /settings/operating-values/{key}': 'Put a setting back',
  'DELETE /system/backups/{kind}/{backup_id}': 'Deleted a backup',
  'DELETE /system/scheduled-jobs/{scheduler_name}/{job_id}/schedule': 'Put a job back to its own time',
  'PATCH /agents/{agent_id}': 'Changed an agent',
  'PATCH /notification-channels/{channel}': 'Changed an alert channel',
  'POST /admin/users': 'Added a person',
  'POST /admin/users/{user_id}/deactivate': 'Switched off an account',
  'POST /admin/users/{user_id}/revoke-sessions': 'Signed a person out everywhere',
  'POST /approvals/{approval_id}/decide': 'Decided a sign-off',
  'POST /audit/verify': 'Checked the audit log',
  'POST /auth/login': 'Signed in',
  'POST /auth/logout': 'Signed out',
  'POST /auth/refresh': 'Stayed signed in',
  'POST /auth/register': 'Created an account',
  'POST /broker-credentials/{broker}': 'Saved a broker’s key',
  'POST /chat/sessions': 'Started a chat',
  'POST /chat/sessions/{session_id}/messages': 'Asked in the chat',
  'POST /gateway/config/validate': 'Checked a configuration',
  'POST /gateway/config/versions/remove-repeats': 'Removed repeated configurations',
  'POST /investor-reports/generate': 'Asked for a report',
  'POST /kill-switch/{mode}/check': 'Checked the kill switch',
  'POST /kill-switch/{mode}/evaluate': 'Checked the kill switch',
  'POST /kill-switch/{mode}/reset': 'Reset the kill switch',
  'POST /notification-channels/{channel}': 'Saved an alert channel',
  'POST /notification-channels/{channel}/test': 'Tested an alert channel',
  'POST /orchestrator/go-live/sign-off': 'Asked for the go-live sign-off',
  'POST /orchestrator/replays': 'Replayed a day',
  'POST /research/backtests': 'Ran a backtest',
  'POST /research/studies': 'Started a study',
  'POST /settings/fo-universe/refresh': 'Refreshed the F&O stock list',
  'POST /settings/llm-providers/{provider}': 'Saved an AI model’s key',
  'POST /settings/llm-providers/{provider}/test': 'Tested an AI model',
  'POST /settings/macro-events': 'Added an economic date',
  'POST /settings/macro-events/check': 'Checked RBI and MOSPI for dates',
  'POST /settings/nse-holidays': 'Added an NSE holiday',
  'POST /settings/nse-holidays/check': 'Checked NSE’s holiday list',
  'POST /settings/nse-special-sessions': 'Added a special session',
  'POST /system/backups/{kind}/prune': 'Deleted old backups',
  'POST /system/encryption-key/custody': 'Confirmed the encryption key is kept elsewhere',
  'POST /system/postgres-backup': 'Backed up the database',
  'POST /system/scheduled-jobs/{scheduler_name}/{job_id}/run-now': 'Ran a job now',
  'PUT /agents/{agent_id}/identity': 'Changed how an agent is shown',
  'PUT /gateway/config': 'Saved the configuration',
  'PUT /gateway/llm-provider-order': 'Changed the order of the AI models',
  'PUT /orchestrator/control': 'Changed the desk’s controls',
  'PUT /settings/macro-events/{event_id}': 'Changed an economic date',
  'PUT /settings/nse-holidays/{day}': 'Changed an NSE holiday',
  'PUT /settings/operating-values/{key}': 'Changed a setting',
  'PUT /settings/llm-providers/{provider}/default-model': 'Chose an AI model',
  'PUT /system/scheduled-jobs/{scheduler_name}/{job_id}/schedule': 'Changed when a job runs',
}

// What the app's own code recorded, where the plain reading of its name is not enough.
const EVENTS: Record<string, string> = {
  'agent_gateway.config_applied': 'Configuration applied',
  'agent_gateway.config_history_repeats_removed': 'Repeated configurations removed',
  'agent_gateway.config_version_deleted': 'Earlier configuration deleted',
  'auth.refresh_token_retried': 'Sign-in renewed twice at once',
  'broker_oauth.connected': 'Broker signed in',
  'engine_alerts.test_alert_sent': 'Test alert sent',
  'notification_channels.settings_changed': 'Alert channel changed',
  'notification_channels.tested': 'Alert channel tested',
  'notification_channels.updated': 'Alert channel saved',
  'operator_setting.changed': 'Setting changed',
  'orchestrator.replayed': 'Day replayed',
  'scheduled_job.run_now': 'Job run now',
  'system.encryption_key_custody_confirmed': 'Encryption key kept elsewhere, confirmed',
  'system.jwt_signing_key_rotated': 'Sign-in key replaced',
}

const DID: Record<string, string> = { POST: 'Sent', PUT: 'Changed', PATCH: 'Changed', DELETE: 'Deleted' }
const CAPITALS = /\b(ai|cpi|fo|id|jwt|llm|nse|rbi|url|wal)\b/gi

const spoken = (words: string) => {
  const text = words.replace(/[-_.]+/g, ' ').trim().replace(CAPITALS, (w) => (w.toLowerCase() === 'fo' ? 'F&O' : w.toUpperCase()))
  return text.charAt(0).toUpperCase() + text.slice(1)
}

/** What an action was, in words: a request by what it asked for, an event by what happened. One this
 * does not know is spelled out from its own name, never hidden. The log keeps the code it was stored with. */
export function actionWords(action: string): string {
  const request = /^(POST|PUT|PATCH|DELETE) (\/\S+)$/.exec(action)
  if (!request) return EVENTS[action] ?? (/^[\w.-]+$/.test(action) ? spoken(action) : action)
  const [, method, path] = request
  const address = path.replace(/^\/api\/v1/, '')
  if (address.startsWith('/webhooks/')) return `Message from ${spoken(address.split('/')[2])}`
  const known = REQUESTS[`${method} ${address}`]
  if (known) return known
  return `${DID[method]}: ${spoken(address.split('/').filter((part) => part && !part.startsWith('{')).join(' ')).toLowerCase()}`
}

const ACTORS: Record<string, string> = {
  alertmanager: 'The old alert service',
  anonymous: 'Someone not signed in',
  'hot-reload': 'A change to the configuration file',
  orchestrator: 'The desk',
  'orchestrator (live autonomy)': 'The desk, by itself',
  startup: 'The app, starting',
  system: 'The app',
  'system:drawdown-monitor': 'The drawdown watch',
  'system:startup': 'The app, starting',
}

/** Who did it: a person by their email, and the app's own parts by what they are. */
export function actorWords(actor: string): string {
  const broker = /^broker_oauth:(\w+)$/.exec(actor)
  if (broker) return `${spoken(broker[1])} sign-in`
  // A few entries were written with the account's number instead of its email.
  if (/^[0-9a-f]{8}-[0-9a-f-]{27}$/.test(actor)) return 'Someone signed in'
  return ACTORS[actor] ?? actor
}

/** The rows a person wants to see: sign-ins and webhook deliveries are left to the Audit log, and so is
 * the request behind an event that says the same thing better (both are written, moments apart). */
export function newsworthy<T extends FeedRow & { created_at: string }>(events: T[]): T[] {
  const isRequest = (e: T) => /^(POST|PUT|PATCH|DELETE) \//.test(e.action)
  const told = events.filter((e) => !isRequest(e)).map((e) => new Date(e.created_at).getTime())
  return events.filter((e) => !isRoutineEvent(e) && !(isRequest(e) && told.some((at) => Math.abs(at - new Date(e.created_at).getTime()) < 2_000)))
}

/** The actions a filter offers, in words; two that read the same are told apart by their stored code. */
export function actionOptions(actions: string[]): { value: string; label: string }[] {
  const words = actions.map((action) => ({ value: action, label: actionWords(action) }))
  return words
    .map((o) => (words.filter((other) => other.label === o.label).length > 1 ? { ...o, label: `${o.label} (${o.value})` } : o))
    .sort((a, b) => a.label.localeCompare(b.label))
}
