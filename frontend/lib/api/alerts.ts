// Alert channels and engine alerts.
import { apiDelete, apiGet, apiPatch, apiPost } from './client'

// ---- Notification channels (write-only secrets) ----
export type NotificationChannelName = 'telegram' | 'discord' | 'slack'
export type AlertLevel = 'kill-switch' | 'sign-off' | 'go-live' | 'daily' | 'engine' | 'scanner' | 'plan' | 'trade' | 'approval' | 'report'
export const NOTIFICATION_CHANNELS: NotificationChannelName[] = ['telegram', 'discord', 'slack']
export const ALERT_LEVELS: AlertLevel[] = ['kill-switch', 'sign-off', 'go-live', 'daily', 'engine', 'plan', 'trade', 'approval', 'report', 'scanner']
/** What a channel saved for the first time receives. The Screener's `scanner` alerts are analytics,
 * not something the system needs a person for: a channel gets them only once they are ticked. */
export const DEFAULT_ALERT_LEVELS: AlertLevel[] = ALERT_LEVELS.filter((level) => level !== 'scanner')
export type NotificationChannelStatus = {
  channel: string
  configured: boolean
  enabled: boolean
  allowed_sender_ids: string[]
  alert_levels: string[]
}
export type WriteNotificationChannelInput = {
  enabled: boolean
  bot_token?: string | null
  chat_id?: string | null
  webhook_url?: string | null
  webhook_secret_token?: string | null
  public_key?: string | null
  signing_secret?: string | null
  allowed_sender_ids?: string[]
  alert_levels: string[]
}
export const listNotificationChannels = () => apiGet<NotificationChannelStatus[]>('/api/v1/notification-channels')
export const writeNotificationChannel = (channel: string, body: WriteNotificationChannelInput) =>
  apiPost<void>(`/api/v1/notification-channels/${channel}`, body)
// Non-secret settings only (no token can travel here): what the alert-level toggles use.
export type UpdateNotificationChannelInput = {
  enabled?: boolean
  alert_levels?: string[]
  allowed_sender_ids?: string[]
}
export const updateNotificationChannel = (channel: string, body: UpdateNotificationChannelInput) =>
  apiPatch<void>(`/api/v1/notification-channels/${channel}`, body)
export const deleteNotificationChannel = (channel: string) => apiDelete<void>(`/api/v1/notification-channels/${channel}`)
export type TestNotificationChannelResult = {
  channel: string
  ok: boolean
  status_code: number | null
  error: string | null
  tested_at: string
}
export const testNotificationChannel = (
  channel: string,
  overrides?: { bot_token?: string; chat_id?: string; webhook_url?: string }
) =>
  apiPost<TestNotificationChannelResult>(`/api/v1/notification-channels/${channel}/test`, {
    bot_token: overrides?.bot_token || null,
    chat_id: overrides?.chat_id || null,
    webhook_url: overrides?.webhook_url || null,
  })
export type DetectTelegramChatIdResult = {
  ok: boolean
  chat_id: string | null
  chat_label: string | null
  detail: string
}
export const detectTelegramChatId = (botToken: string) =>
  apiPost<DetectTelegramChatIdResult>('/api/v1/notification-channels/telegram/detect-chat-id', {
    bot_token: botToken,
  })

// ---- Engine alerts: what the trading engine needed a person for ----
/** `alertmanager`: raised by a Prometheus rule, before December 2026 (old rows only). */
export type EngineAlertSource = 'watcher' | 'event' | 'alertmanager'
export type EngineAlertSeverity = 'critical' | 'warning' | 'info'
export type EngineAlert = {
  id: string
  key: string
  source: EngineAlertSource
  kind: string
  severity: EngineAlertSeverity
  title: string
  detail: string
  subscription_id: string | null
  opened_at: string
  last_seen_at: string
  /** Null while it is still happening. */
  resolved_at: string | null
  /** When the opening notice went out; null if it cleared before it had lasted long enough to announce. */
  notified_at: string | null
}
export type EngineAlertList = {
  /** Across everything, whatever `limit` cut the list to. */
  open_count: number
  critical_open_count: number
  alerts: EngineAlert[]
}
export const listEngineAlerts = (state: 'open' | 'resolved' | 'all' = 'all', limit = 100) =>
  apiGet<EngineAlertList>(`/api/v1/engine-alerts?state=${state}&limit=${limit}`)
export type TestAlertStatus = {
  /** The channels set to receive engine alerts. */
  engine_channels: string[]
  /** When a test alert last went out to them. */
  last_test_delivered_at: string | null
}
export const getTestAlertStatus = () => apiGet<TestAlertStatus>('/api/v1/engine-alerts/test')
export type TestAlertSent = { sent_at: string; channels: string[] }
/** Sends a test engine alert to the channels that take engine alerts (SystemAdministrator). */
export const sendTestAlert = () => apiPost<TestAlertSent>('/api/v1/engine-alerts/test')
