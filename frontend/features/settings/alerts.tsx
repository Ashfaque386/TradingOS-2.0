'use client'

import { useState } from 'react'
import { useAuth } from '@/components/shell/auth-provider'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel } from '@/components/ui/panel'
import { Switch } from '@/components/ui/switch'
import { OutcomeLine, StatusPanel, TextBox, useWork } from '@/features/settings/parts'
import { ValuePanels } from '@/features/settings/value-panels'
import {
  ALERT_LEVELS,
  type AlertLevel,
  DEFAULT_ALERT_LEVELS,
  NOTIFICATION_CHANNELS,
  type NotificationChannelName,
  type NotificationChannelStatus,
  type WriteNotificationChannelInput,
  deleteNotificationChannel,
  detectTelegramChatId,
  getTestAlertStatus,
  listNotificationChannels,
  sendTestAlert,
  testNotificationChannel,
  updateNotificationChannel,
  writeNotificationChannel,
} from '@/lib/api'
import { engineChannelsSummary, testAlertSummary } from '@/lib/engine-alerts'
import { many, momentShort } from '@/lib/format'
import { parseSenderIds } from '@/lib/notification-senders'
import { can } from '@/lib/permissions'
import { usePolling } from '@/lib/use-polling'

const NAMES: Record<NotificationChannelName, string> = { telegram: 'Telegram', discord: 'Discord', slack: 'Slack' }

/** What a channel can be told, as a person would ask for it. */
const TOLD: Record<AlertLevel, string> = {
  trade: 'Trades: entries, exits and big moves',
  plan: 'The day’s plan and news',
  daily: 'The day’s summary',
  report: 'Daily and weekly reports',
  approval: 'A live trade waiting for your yes',
  engine: 'Something in the app needs you',
  'kill-switch': 'The kill switch trips',
  'sign-off': 'Something waits for a sign-off',
  'go-live': 'A go-live check passes',
  scanner: 'Screener alerts',
}
const IN_ORDER = Object.keys(TOLD) as AlertLevel[]

/** Where the app writes to you, and what each place is told. */
export function Alerts() {
  const { role } = useAuth()
  const canEdit = can(role, 'POST /api/v1/notification-channels/{channel}')
  const { data, error, refresh } = usePolling(listNotificationChannels, { intervalMs: 60_000 })
  const statusOf = (channel: NotificationChannelName): NotificationChannelStatus =>
    data?.find((s) => s.channel === channel) ?? { channel, configured: false, enabled: false, allowed_sender_ids: [], alert_levels: [] }

  return (
    <>
      <WhoIsTold key={data?.map((s) => `${s.channel}${s.enabled}${s.alert_levels.includes('engine')}`).join() ?? ''} />
      {error && !data && <ErrorNotice message={`Could not read the channels: ${error}`} onRetry={() => void refresh()} />}
      {!data && !error && <Empty role="status">Loading the channels…</Empty>}
      {data && NOTIFICATION_CHANNELS.map((channel) => <Channel key={channel} channel={channel} status={statusOf(channel)} canEdit={canEdit} onChanged={refresh} />)}
      <ValuePanels page="alerts" />
    </>
  )
}

/** Whether anyone hears it when the app needs a person, and a test that takes the real alert's path. */
function WhoIsTold() {
  const { role } = useAuth()
  const { data, error, refresh } = usePolling(getTestAlertStatus, { intervalMs: 60_000 })
  const { busy, outcome, run } = useWork()
  const test = () =>
    run(async () => {
      const sent = await sendTestAlert()
      void refresh()
      return `Sent to ${sent.channels.length === 1 ? 'one channel' : many(sent.channels.length, 'channel')}. Check that it arrived.`
    }, 'The test was not sent.')

  if (!data) return error ? <ErrorNotice message={`Could not read who is told: ${error}`} onRetry={() => void refresh()} /> : null
  const summary = engineChannelsSummary(data)
  return (
    <StatusPanel
      tone={summary.tone}
      title="When the app needs you"
      action={can(role, 'POST /api/v1/engine-alerts/test') && <button type="button" className="btn" disabled={busy || data.engine_channels.length === 0} onClick={() => void test()}>{busy ? 'Sending…' : 'Send a test'}</button>}
    >
      <p data-testid="engine-alert-channels" data-tone={summary.tone}>{summary.text}</p>
      <p>A failed backup, a broker refusing the sign-in, slow orders. It cannot send anything while the whole app is down, so open it if it goes quiet for a day.</p>
      <p data-testid="engine-alert-test">{testAlertSummary(data)}</p>
      <OutcomeLine outcome={outcome} />
    </StatusPanel>
  )
}

type ChannelProps = { channel: NotificationChannelName; status: NotificationChannelStatus; canEdit: boolean; onChanged: () => Promise<void> }

function Channel({ channel, status, canEdit, onChanged }: ChannelProps) {
  const name = NAMES[channel]
  const [opening, setOpening] = useState(false)
  const [removing, setRemoving] = useState(false)
  const { busy, outcome, run } = useWork()

  const pause = (on: boolean) =>
    run(async () => {
      await updateNotificationChannel(channel, { enabled: on })
      await onChanged()
      return on ? `${name} is told again.` : `${name} is told nothing until you turn it back on.`
    }, 'That was not saved.')

  if (!status.configured) {
    return (
      <Panel
        title={name}
        note="Not set up."
        className={opening ? undefined : 'panel-shut'}
        actions={canEdit && <button type="button" className="btn" aria-expanded={opening} aria-label={opening ? `Hide: set up ${name}` : `Set up ${name}`} onClick={() => setOpening((is) => !is)}>{opening ? 'Hide' : 'Set up'}</button>}
      >
        {opening && <SetUp channel={channel} status={status} canEdit={canEdit} onChanged={onChanged} />}
      </Panel>
    )
  }
  return (
    <Panel
      title={name}
      note={status.enabled ? 'It is told what is ticked below.' : 'Paused: it is told nothing.'}
      actions={canEdit && <Switch label={`Send alerts to ${name}`} checked={status.enabled} busy={busy} onChange={(on) => void pause(on)} />}
    >
      <div className="bits" data-testid={`channel-${channel}`}>
        <OutcomeLine outcome={outcome} />
        <Told channel={channel} status={status} canEdit={canEdit} onChanged={onChanged} />
        <details className="set-details">
          <summary>Answering back from {name}</summary>
          <Replies channel={channel} status={status} canEdit={canEdit} onChanged={onChanged} />
        </details>
        {canEdit && (
          <details className="set-details">
            <summary>Connect it again, or remove it</summary>
            <div className="bits">
              <SetUp channel={channel} status={status} canEdit={canEdit} onChanged={onChanged} />
              <div className="set-actions">
                <button type="button" className="btn btn-danger" disabled={busy} onClick={() => setRemoving(true)}>Disconnect {name}</button>
              </div>
            </div>
          </details>
        )}
      </div>
      {removing && (
        <ConfirmDialog
          title={`Disconnect ${name}?`}
          description={`Its saved details are deleted. Alerts stop going to ${name}, the kill switch’s included, until it is set up again.`}
          tone="danger"
          confirmLabel="Disconnect"
          busyLabel="Disconnecting…"
          onConfirm={async () => {
            try {
              await deleteNotificationChannel(channel)
            } finally {
              await onChanged() // refused because it is already gone: show what is there now
            }
          }}
          onClose={() => setRemoving(false)}
        />
      )}
    </Panel>
  )
}

/** What a channel is told: a tick saves at once, and goes back when it could not be saved. */
function Told({ channel, status, canEdit, onChanged }: ChannelProps) {
  const [levels, setLevels] = useState<readonly string[]>(status.alert_levels)
  const { busy, outcome, run } = useWork()

  async function tick(level: AlertLevel, on: boolean) {
    const before = levels
    const next = ALERT_LEVELS.filter((l) => (l === level ? on : before.includes(l)))
    setLevels(next)
    const saved = await run(async () => {
      await updateNotificationChannel(channel, { alert_levels: next })
      await onChanged()
    }, 'That was not saved.')
    if (!saved) setLevels(before)
  }

  return (
    <fieldset className="set-ticks" disabled={!canEdit || busy}>
      <legend>What it is told</legend>
      {IN_ORDER.map((level) => (
        <label key={level}>
          <input type="checkbox" checked={levels.includes(level)} onChange={(event) => void tick(level, event.target.checked)} />
          {TOLD[level]}
        </label>
      ))}
      <OutcomeLine outcome={outcome} />
    </fieldset>
  )
}

/** Connecting a channel, a step at a time, ending in a message you can watch arrive. */
function SetUp({ channel, status, onChanged }: ChannelProps) {
  const [token, setToken] = useState('')
  const [chat, setChat] = useState('')
  const [hook, setHook] = useState('')
  const saving = useWork()
  const finding = useWork()
  const telegram = channel === 'telegram'
  const busy = saving.busy || finding.busy
  const ready = telegram ? token !== '' && chat !== '' : hook !== ''
  const typed: { bot_token?: string; chat_id?: string; webhook_url?: string } = telegram ? { bot_token: token || undefined, chat_id: chat || undefined } : { webhook_url: hook || undefined }

  const findChat = () =>
    finding.run(async () => {
      const found = await detectTelegramChatId(token)
      if (!found.ok || !found.chat_id) return { ok: false, text: found.detail }
      setChat(found.chat_id)
      return `Found ${found.chat_label ?? found.chat_id}.`
    }, 'Telegram did not say.')
  const save = () =>
    saving.run(async () => {
      await writeNotificationChannel(channel, { enabled: true, ...typed, alert_levels: status.alert_levels.length ? status.alert_levels : DEFAULT_ALERT_LEVELS })
      await onChanged()
      return 'Saved.'
    }, 'That was not saved.')
  const test = () =>
    saving.run(async () => {
      const sent = await testNotificationChannel(channel, token || chat || hook ? typed : undefined)
      return sent.ok ? `Delivered on ${momentShort(sent.tested_at)}.` : { ok: false, text: sent.error ?? 'The message was not delivered.' }
    }, 'The message was not sent.')

  return (
    <ol className="set-steps">
      {telegram ? (
        <>
          <li>
            <p>Make a bot with <a className="more-link" href="https://t.me/BotFather" target="_blank" rel="noreferrer">@BotFather</a> in Telegram and copy the token it gives you.</p>
            <TextBox secret label="Bot token" value={token} onChange={setToken} disabled={busy} placeholder="123456:ABC-DEF…" />
          </li>
          <li>
            <p>Send your bot any message, or add it to a group. Then find the chat it should write to.</p>
            <div className="set-actions">
              <button type="button" className="btn" disabled={!token || busy} onClick={() => void findChat()}>{finding.busy ? 'Looking…' : 'Find the chat'}</button>
            </div>
            <OutcomeLine outcome={finding.outcome} />
            <TextBox label="Chat ID" value={chat} onChange={setChat} disabled={busy} />
          </li>
        </>
      ) : (
        <li>
          <p>
            Make an incoming webhook for {channel === 'discord' ? 'a Discord channel' : 'your Slack app'} and copy its address.{' '}
            <a className="more-link" href={channel === 'discord' ? 'https://support.discord.com/hc/en-us/articles/228383668-Intro-to-Webhooks' : 'https://api.slack.com/messaging/webhooks'} target="_blank" rel="noreferrer">How to make one</a>
          </p>
          <TextBox secret label="Webhook address" value={hook} onChange={setHook} disabled={busy} placeholder="https://…" />
        </li>
      )}
      <li>
        <p>Save it, then send yourself a test.{!status.configured && ' It is told everything but Screener alerts until you change that.'}</p>
        <div className="set-actions">
          <button type="button" className="btn btn-primary" disabled={busy || !ready} onClick={() => void save()}>Save</button>
          <button type="button" className="btn" disabled={busy || (!ready && !status.configured)} onClick={() => void test()}>Send a test message</button>
        </div>
        <OutcomeLine outcome={saving.outcome} />
      </li>
    </ol>
  )
}

// What proves a message came from the channel itself. Written, never read back.
const PROOF: Record<NotificationChannelName, { field: keyof WriteNotificationChannelInput; label: string; help: string }> = {
  telegram: { field: 'webhook_secret_token', label: 'Webhook secret token', help: 'The secret_token you gave Telegram when you set the bot’s webhook.' },
  discord: { field: 'public_key', label: 'Application public key', help: 'On your Discord application’s General Information page.' },
  slack: { field: 'signing_secret', label: 'Signing secret', help: 'On your Slack app’s Basic Information page.' },
}

/** Who may ask questions or start a run from the channel. Nobody, until they are listed and the message
 * proves it came from the channel. */
function Replies({ channel, status, canEdit, onChanged }: ChannelProps) {
  const [senders, setSenders] = useState(status.allowed_sender_ids.join(', '))
  const [secret, setSecret] = useState('')
  const { busy, outcome, run } = useWork()
  const ids = parseSenderIds(senders)
  const proof = PROOF[channel]
  const allowed = status.allowed_sender_ids.length

  return (
    <div className="bits">
      <p className="note">Someone may ask a question or start a run from here only if their ID is on this list. {allowed === 0 ? 'It is empty, so nobody can.' : `${many(allowed, 'person', 'people')} can.`}</p>
      <TextBox label="Who may answer back" value={senders} onChange={setSenders} disabled={!canEdit || busy} placeholder="IDs with commas between them" />
      {canEdit && (
        <>
          <div className="set-actions">
            <button
              type="button"
              className="btn"
              disabled={busy || ids.join() === status.allowed_sender_ids.join()}
              onClick={() => void run(async () => {
                await updateNotificationChannel(channel, { allowed_sender_ids: ids })
                await onChanged()
                return 'The list is saved.'
              }, 'The list was not saved.')}
            >
              Save the list
            </button>
          </div>
          <TextBox secret label={proof.label} value={secret} onChange={setSecret} disabled={busy} placeholder="Leave empty to keep the saved one" hint={`${proof.help} Never shown again.`} />
          <div className="set-actions">
            <button
              type="button"
              className="btn"
              disabled={busy || !secret}
              onClick={() => void run(async () => {
                await writeNotificationChannel(channel, { enabled: status.enabled, alert_levels: status.alert_levels, [proof.field]: secret })
                setSecret('')
                await onChanged()
                return `${proof.label} saved.`
              }, 'That was not saved.')}
            >
              Save it
            </button>
          </div>
        </>
      )}
      <OutcomeLine outcome={outcome} />
    </div>
  )
}
