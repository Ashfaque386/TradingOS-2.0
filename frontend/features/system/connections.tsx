'use client'

import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel } from '@/components/ui/panel'
import { type BrokerCircuitBreakerStatus, type BrokerCredentialStatus, LLM_PROVIDER_LABELS, getSystemVitals, listBrokerCircuitBreakerStatus, listBrokerCredentialStatus, listLlmProviderStatus } from '@/lib/api'
import { describeQuoteRefusals } from '@/lib/broker-quotes'
import { section } from '@/lib/errors'
import { many, momentShort } from '@/lib/format'
import { usePolling } from '@/lib/use-polling'

/** What the app is connected to, read once for the two panels that show it. */
export function useConnections() {
  const statuses = usePolling(
    async () => {
      const [providers, brokers] = await Promise.all([listLlmProviderStatus(), listBrokerCredentialStatus()])
      return { providers, brokers }
    },
    { intervalMs: 60_000 },
  )
  const circuit = usePolling(listBrokerCircuitBreakerStatus, { intervalMs: 10_000 })
  // Whether a model has answered lately is the vitals' to say; a saved key says only that a key exists.
  const health = usePolling(() => section(getSystemVitals, 'the provider health'), { intervalMs: 60_000 })
  return {
    providers: statuses.data?.providers ?? null,
    brokers: statuses.data?.brokers ?? null,
    breakers: new Map((circuit.data ?? []).map((b) => [b.broker, b])),
    llm: health.data?.data?.llm ?? null,
    error: statuses.error ?? circuit.error,
    healthError: health.error ?? health.data?.error ?? null,
    refresh: () => Promise.all([statuses.refresh(), circuit.refresh(), health.refresh()]),
  }
}
type Connections = ReturnType<typeof useConnections>

/** The brokers: whether each is signed in, and whether it is answering. */
export function Brokers({ links }: { links: Connections }) {
  return (
    <Panel title="Brokers" note="Whether each is signed in and answering.">
      {links.brokers ? <ul className="state-list">{links.brokers.map((b) => <Broker key={b.broker} broker={b} breaker={links.breakers.get(b.broker)} />)}</ul> : !links.error && <Empty role="status">Loading…</Empty>}
    </Panel>
  )
}

/** The AI models: whether each has a key, and whether it is answering. */
export function Models({ links }: { links: Connections }) {
  const answers = new Map((links.llm?.provider_health ?? []).map((h) => [h.provider, h]))
  return (
    <Panel title="AI models" note="Whether each has a key, whether it is used, and when it last answered.">
      {links.healthError && <ErrorNotice message={links.healthError} onRetry={() => void links.refresh()} />}
      {!links.providers && !links.error && <Empty role="status">Loading…</Empty>}
      {links.providers && (
        <ul className="state-list">
          {links.providers.map((p) => {
            const answered = answers.get(p.provider)
            const failing = Boolean(answered?.last_failure_at && (!answered.last_success_at || answered.last_failure_at > answered.last_success_at))
            return (
              <li key={p.provider} data-light={!p.configured ? 'gray' : failing ? 'red' : p.in_fallback_order ? 'green' : 'amber'}>
                <b>{LLM_PROVIDER_LABELS[p.provider as keyof typeof LLM_PROVIDER_LABELS] ?? p.provider}</b>
                <span>
                  {!p.configured ? 'No key' : links.llm?.active_provider === p.provider ? 'In use' : p.in_fallback_order ? 'Ready to take over' : 'Has a key, not used'}
                  {p.configured && links.llm && (
                    <small data-testid={`llm-health-${p.provider}`}>
                      {answered?.last_success_at ? `Last answered ${momentShort(answered.last_success_at)}` : 'Has not answered since the app started'}
                      {answered?.last_failure_at && `; last failed ${momentShort(answered.last_failure_at)}`}
                      {answered?.served_as_fallback && '; has taken over before'}
                    </small>
                  )}
                </span>
              </li>
            )
          })}
        </ul>
      )}
    </Panel>
  )
}

function Broker({ broker: b, breaker }: { broker: BrokerCredentialStatus; breaker?: BrokerCircuitBreakerStatus }) {
  const tripped = breaker?.state === 'open'
  const rejected = Boolean(b.feed_rejected_at) // the broker refused the token: the clock says valid, the broker says no
  const quotes = describeQuoteRefusals(b)
  return (
    <li data-light={tripped || rejected ? 'red' : b.token_status === 'valid' ? 'green' : b.token_status === 'expired' ? 'amber' : 'gray'}>
      <b className="capitalize">{b.broker}</b>
      <span>
        {rejected
          ? `Refused the stored sign-in${b.feed_rejection_status ? ` (HTTP ${b.feed_rejection_status})` : ''}, so live prices are not flowing. Connect again in Settings.`
          : b.token_status === 'valid' ? 'Signed in' : b.token_status === 'expired' ? 'Sign-in expired. Connect again in Settings.' : 'Not connected'}
        {quotes && <small data-testid={`quote-refusals-${b.broker}`}>{quotes}</small>}
        <small>
          {tripped
            ? `Orders paused after ${breaker.consecutive_failures} failures in a row${breaker.cooldown_remaining_seconds != null ? `; tried again in ${Math.ceil(breaker.cooldown_remaining_seconds)} s` : ''}`
            : breaker?.consecutive_failures ? `Orders can be sent; ${many(breaker.consecutive_failures, 'failure')} in a row, and ${breaker.failure_threshold} pause them` : 'Orders can be sent'}
        </small>
      </span>
    </li>
  )
}
