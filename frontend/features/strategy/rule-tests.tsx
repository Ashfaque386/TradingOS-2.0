'use client'

import { ErrorNotice } from '@/components/ui/error-notice'
import { Empty, Panel, ScrollBox } from '@/components/ui/panel'
import { type RuleTest, getRuleTests } from '@/lib/api'
import { many, results, tone } from '@/lib/format'
import { historyWords, rankedRules, ruleHeadline, ruleOutcome, ruleSettings } from '@/lib/rule-tests'
import { usePolling } from '@/lib/use-polling'

/** Every new trading rule tried on years of prices, the failures too, and how far those prices have come. */
export function RuleTests() {
  const { data, error, refresh } = usePolling(getRuleTests, { intervalMs: 60_000 })
  if (error && !data) return <ErrorNotice message={`The rule tests are not loading: ${error}`} onRetry={() => void refresh()} />
  if (!data) return null
  const rows = rankedRules(data.tests)
  const waiting = data.tests.filter((t) => t.status === 'waiting').length
  return (
    <Panel
      title={ruleHeadline(data.tests)}
      note={`New trading rules, each played on ${many(data.history.years, 'year')} of one-minute prices with every cost. To pass, a rule must make money in at least four of five years, by more than luck explains. The last year stays hidden until the first four hold up.`}
    >
      <p role="status" className="rule-state">{historyWords(data)}{waiting > 0 && rows.length > 0 ? ` ${many(waiting, 'test')} still to run.` : ''}</p>
      {rows.length === 0 ? (
        <Empty>No rule is tested yet. The tests run in the evening once the prices are here.</Empty>
      ) : (
        <ScrollBox label="Every rule tested" tall>
          <table className="data-table rule-table">
            <thead>
              <tr>
                <th scope="col">Rule</th>
                <th scope="col" className="num">A trade</th>
                <th scope="col" className="num wide-only">Before costs</th>
                <th scope="col" className="num">Good years</th>
              </tr>
            </thead>
            <tbody>{rows.map((t) => <Row key={t.id} test={t} />)}</tbody>
          </table>
        </ScrollBox>
      )}
      <p className="note">These are the first four years; a rule that passes changes nothing until you decide to add it. Index results use modelled option prices.</p>
    </Panel>
  )
}

function Row({ test: t }: { test: RuleTest }) {
  const shown = t.results.shown
  const years = t.results.years ?? []
  return (
    <tr data-passed={t.passed || undefined}>
      <th scope="row">
        {t.name}
        <b className={t.passed ? 'up' : undefined}>{ruleOutcome(t)}</b>
        <small className="cell-note">On {t.traded_on}. {ruleSettings(t)}</small>
        {t.source === 'agent' && t.why && <small className="cell-note">The AI asked for it: {t.why}</small>}
      </th>
      <td className={`num ${tone(shown?.avg_r)}`}><b>{results(shown?.avg_r)}</b><small className="cell-note">{many(shown?.trades ?? 0, 'trade')}</small></td>
      <td className={`num wide-only ${tone(shown?.gross_r)}`}>{results(shown?.gross_r)}</td>
      <td className="num">{years.length ? `${years.filter((y) => y.net > 0).length} of ${years.length}` : '—'}</td>
    </tr>
  )
}
