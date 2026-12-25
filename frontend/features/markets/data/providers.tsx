'use client'

import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel } from '@/components/ui/panel'
import { type BrokerCircuitBreakerStatus, type BrokerCredentialStatus, LLM_PROVIDER_LABELS, getSystemVitals, listBrokerCircuitBreakerStatus, listBrokerCredentialStatus, listLlmProviderStatus } from '@/lib/api'
import { describeQuoteRefusals } from '@/lib/broker-quotes'
import { section } from '@/lib/errors'
import { momentShort } from '@/lib/format'
import { usePolling } from '@/lib/use-polling'

/** The brokers and the AI models: whether each is signed in, and whether it is answering. */
export function Providers() {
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
  const vitals = health.data?.data ?? null
  const loadError = statuses.error ?? circuit.error
  const healthError = health.error ?? health.data?.error ?? null
  const breakers = new Map((circuit.data ?? []).map((b) => [b.broker, b]))
  const answers = new Map((vitals?.llm.provider_health ?? []).map((h) => [h.provider, h]))

  return (
    <>
      {loadError && <ErrorNotice message={`Could not load the provider status: ${loadError}`} onRetry={() => void Promise.all([statuses.refresh(), circuit.refresh()])} />}
      {statuses.data && <div className="cols cols-half">
        <Panel title="Brokers" note="Whether each is signed in and answering.">
          <ul className="state-list">
            {(statuses.data?.brokers ?? []).map((b) => <Broker key={b.broker} broker={b} breaker={breakers.get(b.broker)} />)}
          </ul>
        </Panel>
        <Panel title="AI models" note="Whether each has a key, whether it is used, and when it last answered.">
          {healthError && <ErrorNotice message={healthError} onRetry={() => void health.refresh()} />}
          <ul className="state-list">
            {(statuses.data?.providers ?? []).map((p) => {
              const answered = answers.get(p.provider)
              const failing = Boolean(answered?.last_failure_at && (!answered.last_success_at || answered.last_failure_at > answered.last_success_at))
              return (
                <li key={p.provider} data-light={!p.configured ? 'gray' : failing ? 'red' : p.in_fallback_order ? 'green' : 'amber'}>
                  <b>{LLM_PROVIDER_LABELS[p.provider as keyof typeof LLM_PROVIDER_LABELS] ?? p.provider}</b>
                  <span>
                    {!p.configured ? 'No key' : vitals?.llm.active_provider === p.provider ? 'In use' : p.in_fallback_order ? 'Ready to take over' : 'Has a key, not used'}
                    {p.configured && vitals && (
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
        </Panel>
      </div>}
      {!statuses.data && !loadError && <Empty role="status">Loading…</Empty>}
    </>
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
            : breaker ? `Orders can be sent; ${breaker.consecutive_failures} of ${breaker.failure_threshold} failures in a row before they pause` : 'Orders can be sent; none tried yet'}
        </small>
      </span>
    </li>
  )
}
